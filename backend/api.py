"""HTTP API (API Gateway HTTP API -> one Lambda, routed by routeKey)."""
import json
import logging
import re
import time
import traceback
import uuid
from datetime import date

import alerts
import config
import data
import engine
import forecast as fc_math
import railkit
import store
from util import abs_min, add_days, dow, fmt_abs, fmt_hm, now_ist, pmap, resp, strip_internal, today_ist

log = logging.getLogger()
log.setLevel(logging.INFO)
CODE = re.compile(r"^[A-Z0-9]{2,6}$")
TRAIN = re.compile(r"^\d{5}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class HttpError(Exception):
    def __init__(self, code, error, msg=""):
        super().__init__(msg)
        self.code, self.error, self.msg = code, error, msg


def _code(v, name):
    v = (v or "").strip().upper()
    if not CODE.match(v):
        raise HttpError(400, "BAD_REQUEST", f"{name} must be a station code like NDLS")
    return v


def _date(v):
    try:
        date.fromisoformat(v or "")
    except ValueError:
        raise HttpError(400, "BAD_REQUEST", "date must be YYYY-MM-DD")
    return v


def _journey(jid):
    j = store.get_journey(jid or "")
    if not j:
        raise HttpError(404, "NOT_FOUND", "journey not found")
    return j


# ---------------- handlers: (query, path, body) -> (status, json) ----------------
def health(q, p, b):
    hb = store.meta_get("HEARTBEAT", "poller") or {}
    age = int(time.time() - hb["at"]) if hb.get("at") else None
    return 200, {"ok": age is not None and age < 2700, "poller_age_sec": age, "poller": hb,
                 "nightly": store.meta_get("HEARTBEAT", "nightly"), "usage": store.usage_get(), "now_ist": now_ist().isoformat(timespec="seconds")}


BUCKET = {"YET_TO_ARRIVE": 0, "NO_DATA": 1, "EN_ROUTE": 2, "ARRIVED": 3, "CANCELLED": 4}


def rank_rows(rows, sort="delay"):
    """Boardable trains with an estimate first, then boardable ones without, then trains you can no longer take.
    Inside the first group: sort=delay -> lowest expected delay; sort=arrival -> earliest predicted arrival;
    sort=departure -> departure time."""
    for r in rows:
        r["_b"] = BUCKET.get(r["leg_status"], 1)
        if r["_b"] == 0 and r["predicted_delay_at_dest"]["pred"] is None:
            r["_b"] = 1
    if sort == "departure":
        rows.sort(key=lambda r: r["sched_dep"] or "")
    elif sort == "arrival":
        rows.sort(key=lambda r: (r["_b"], r["_pa"] if r["_pa"] is not None else r["_sa"], r["sched_dep"] or ""))
    else:
        rows.sort(key=lambda r: (r["_b"], r["predicted_delay_at_dest"]["pred"] if r["_b"] == 0 else 0,
                                 -(r["predicted_delay_at_dest"]["conf"] or 0), r["sched_dep"] or ""))
    n = 0
    for r in rows:
        b = r.pop("_b")
        r.pop("_pa", None)
        r.pop("_sa", None)
        r["boardable"] = b in (0, 1)
        r["preferred_rank"] = None
        if b == 0:
            n += 1
            r["preferred_rank"] = n
    return rows


def search_trains(q, p, b):
    frm, to, d = _code(q.get("from"), "from"), _code(q.get("to"), "to"), _date(q.get("date"))
    sort = q.get("sort", "delay")
    sort = "delay" if sort not in ("delay", "arrival", "departure") else sort   # "preferred" is an alias of delay
    deadline = time.time() + config.SEARCH_DEADLINE

    def one(t):
        if time.time() > deadline:
            return {"_skipped": True}   # out of time: say so instead of hitting API Gateway's 30 s cut-off
        try:
            rt = data.route(t["train_no"])
            sf, st = data.stop(rt, frm), data.stop(rt, to)
            if not sf or not st or sf["seq"] >= st["seq"]:
                return None
            start = data.start_date_for(rt, frm, d)
            try:
                live = data.live(t["train_no"], start)
            except railkit.ProviderError:
                live = None
            runs = store.get_runs(t["train_no"], add_days(start, -config.HISTORY_DAYS), add_days(start, -1))
            pt = engine.predict(t["train_no"], rt, live, runs, dow(start), to)
            store.track(t["train_no"], "search")
            last = (live or {}).get("last") or {}
            updated, age, stale = engine.freshness(live)
            ls = engine.leg_status(live, rt, frm, to)
            sarr_abs = abs_min(start, st["sa"] if st["sa"] is not None else st["sd"])
            pa_abs = sarr_abs + pt["pred"] if pt["pred"] is not None else None
            return {"_pa": pa_abs, "_sa": sarr_abs, "sched_arr_full": fmt_abs(sarr_abs), "predicted_arrival": fmt_abs(pa_abs),
                    "train_no": t["train_no"], "name": rt.get("name") or t.get("name", ""), "start_date": start,
                    "from": frm, "to": to, "from_is_origin": sf["seq"] == rt["stops"][0]["seq"],
                    "sched_dep": fmt_hm(sf["sd"] if sf["sd"] is not None else sf["sa"]),
                    "sched_arr": fmt_hm(st["sa"] if st["sa"] is not None else st["sd"]),
                    "status": "CANCELLED" if ls == "CANCELLED" else (live or {}).get("status", "NO_DATA"),
                    "leg_status": ls, "current_delay": last.get("delay"), "last_station": last.get("code"),
                    "provider_update": updated, "data_age_min": age, "data_stale": stale or bool((live or {}).get("stale")),
                    "predicted_delay_at_dest": {k: pt[k] for k in ("pred", "lo", "hi", "conf", "basis", "n")}}
        except railkit.ProviderError:
            return None
    items = data.between(frm, to, d)[:config.MAX_SEARCH_TRAINS]
    res = pmap(one, items, workers=8)
    rows = rank_rows([r for r in res if r and not r.get("_skipped")], sort)
    return 200, {"from": frm, "to": to, "date": d, "sort": sort, "trains": rows,
                 "truncated": sum(1 for r in res if r and r.get("_skipped"))}


def create_journey(q, p, b):
    email, d, legs_in = (b.get("email") or "").strip(), _date(b.get("date")), b.get("legs")
    if not EMAIL.match(email):
        raise HttpError(400, "BAD_REQUEST", "valid email required")
    if not isinstance(legs_in, list) or not 1 <= len(legs_in) <= 4:
        raise HttpError(400, "BAD_REQUEST", "legs must contain 1 to 4 trains")
    if not (add_days(today_ist(), -1) <= d <= add_days(today_ist(), 120)):
        raise HttpError(400, "BAD_REQUEST", "date must be within the next 120 days")
    legs, prev_to, prev_arr = [], None, None
    for i, l in enumerate(legs_in):
        no, frm, to = str(l.get("train_no", "")), _code(l.get("from"), "from"), _code(l.get("to"), "to")
        if not TRAIN.match(no):
            raise HttpError(400, "BAD_REQUEST", "train_no must be 5 digits")
        if prev_to and prev_to != frm:
            raise HttpError(422, "LEGS_NOT_CHAINED", f"leg {i + 1} must start where leg {i} ends ({prev_to})")
        try:
            rt = data.route(no)
        except railkit.ProviderError as e:
            raise HttpError(422 if e.status == 404 else 503, "TRAIN_LOOKUP_FAILED", f"train {no}: {e}")
        sf, st = data.stop(rt, frm), data.stop(rt, to)
        if not sf or not st or sf["seq"] >= st["seq"]:
            raise HttpError(422, "BAD_LEG", f"train {no} does not run {frm}->{to} in that order")
        start = data.start_date_for(rt, frm, d if i == 0 else add_days(d, 0))
        if i and prev_arr is not None:  # later legs: pick the start date that departs after previous arrival
            sdm = sf["sd"] if sf["sd"] is not None else sf["sa"]
            for cand in (add_days(prev_arr[0], -(sdm // 1440)), add_days(prev_arr[0], 1 - (sdm // 1440))):
                if date.fromisoformat(cand).toordinal() * 1440 + sdm > prev_arr[1]:
                    start = cand
                    break
            else:
                raise HttpError(422, "NEGATIVE_BUFFER", f"train {no} leaves {frm} before leg {i} arrives")
        arr_m = st["sa"] if st["sa"] is not None else st["sd"]
        prev_arr = (start, date.fromisoformat(start).toordinal() * 1440 + arr_m)
        prev_to = to
        legs.append({"train_no": no, "from": frm, "to": to, "start_date": start})
    try:
        mt = int(b.get("min_transfer", config.MIN_TRANSFER))
    except (TypeError, ValueError):
        raise HttpError(400, "BAD_REQUEST", "min_transfer must be a number of minutes")
    if not 5 <= mt <= 90:
        raise HttpError(400, "BAD_REQUEST", "min_transfer must be between 5 and 90 minutes")
    jid = uuid.uuid4().hex
    arn = alerts.ensure_topic(jid, email)
    j = {"journey_id": jid, "email": email, "date": d, "legs": legs, "status": "ACTIVE", "active": "Y",
         "topic_arn": arn, "alert_state": {}, "sns_confirmed": False, "min_transfer": mt,
         "created_at": now_ist().isoformat(timespec="seconds"),
         "ttl": int(time.time()) + 150 * 86400}
    store.put_journey(j)
    for l in legs:
        store.track(l["train_no"], "journey")
    try:
        ev = strip_internal(engine.evaluate_journey(j))
    except railkit.ProviderError:
        ev = None
    return 201, {"journey_id": jid, "sns": "PENDING_CONFIRMATION", "legs": legs, "evaluation": ev,
                 "message": "Check your inbox and confirm the SNS subscription to receive alerts."}


def get_journey(q, p, b):
    j = _journey(p.get("id"))
    if not j.get("sns_confirmed") and j.get("topic_arn"):
        if alerts.subscription_status(j["topic_arn"], j["email"]) == "CONFIRMED":
            j["sns_confirmed"] = True
            store.put_journey(j)
    ev = strip_internal(engine.evaluate_journey(j))
    name, dom = j["email"].split("@")
    return 200, {"journey_id": j["journey_id"], "status": j["status"], "date": j["date"],
                 "min_transfer": j.get("min_transfer", config.MIN_TRANSFER), "email": f"{name[:1]}***@{dom}", "sns": "CONFIRMED" if j.get("sns_confirmed") else "PENDING_CONFIRMATION",
                 "last_alert": j.get("alert_state") or None, "evaluation": ev}


def delete_journey(q, p, b):
    j = _journey(p.get("id"))
    if j.get("topic_arn"):
        alerts.delete_topic(j["topic_arn"])
    store.delete_journey(j["journey_id"])
    return 204, {}


def journey_alternatives(q, p, b):
    j = _journey(p.get("id"))
    if j.get("status") == "COMPLETED":
        return 200, {"overall": "COMPLETED", "mode": "none", "chosen_is_best": None, "alternatives": [],
                     "note": "This journey is complete."}
    if (j.get("alts") and q.get("refresh") != "1" and time.time() - j.get("alts_at", 0) < config.ALTS_TTL):
        return 200, {"overall": j.get("alts_overall"), **strip_internal(j["alts"]), "cached": True}
    ev = engine.evaluate_journey(j)
    alts = engine.find_alternatives(j, ev)
    j["alts"], j["alts_at"], j["alts_overall"] = alts, int(time.time()), ev["overall"]
    store.put_journey(j)
    return 200, {"overall": ev["overall"], **strip_internal(alts)}


def accept(q, p, b):
    j = _journey(p.get("id"))
    alts = j.get("alts") or {}
    if not alts.get("alts_id") or b.get("alts_id") != alts["alts_id"]:
        raise HttpError(409, "STALE_ALTERNATIVES", "alternatives changed; fetch them again")
    alt = next((a for a in alts["alternatives"] if a["rank"] == b.get("rank")), None)
    if not alt:
        raise HttpError(404, "NO_SUCH_RANK", "no alternative with that rank")
    j["legs"] = j["legs"][:alt["replace_from_leg"]] + alt["legs"]
    j["alert_state"], j["alts"], j["alts_at"] = {}, None, 0
    store.put_journey(j)
    for l in j["legs"]:
        store.track(l["train_no"], "journey")
    ev = engine.evaluate_journey(j)
    subj, body = alerts.compose("REPLAN", j, ev)
    alerts.send(j["topic_arn"], subj, body)
    return 200, {"status": "REPLANNED", "legs": j["legs"], "evaluation": strip_internal(ev)}


def forecast(q, p, b):
    train = q.get("train", "")
    if not TRAIN.match(train):
        raise HttpError(400, "BAD_REQUEST", "train must be 5 digits")
    d = _date(q.get("date") or add_days(today_ist(), 1))
    fc, source = store.meta_get("FORECAST", f"{train}#{d}"), "stored"
    if not fc:
        # Nothing stored for that date: compute it now from the runs we hold (reads our own table, no provider calls).
        runs = store.get_runs(train, add_days(d, -(config.FORECAST_WINDOW_DAYS + 15)), add_days(d, -1))
        prev = max(runs, default=None)
        alpha = (store.meta_get("MODEL", "current") or {}).get("alpha", config.DEFAULT_ALPHA)
        f = fc_math.forecast_run(runs, prev, d, alpha) if prev else None
        if not f or not f["stations"]:
            raise HttpError(404, "NO_FORECAST",
                            f"a forecast needs at least {config.MIN_HISTORY_DAYS} past runs within the last "
                            f"{config.FORECAST_WINDOW_DAYS} days; we hold {len(runs)} for this train")
        fc, source = {**f, "alpha": alpha, "prev_date": prev}, "computed_now"
    try:
        names = {s["code"]: s["name"] for s in data.route(train)["stops"]}
    except railkit.ProviderError:
        names = {}
    order = {c: i for i, c in enumerate(names)}
    rows = [{"station": c, "name": names.get(c, ""), "baseline_delay": v["b"], "forecast_delay": v["p"], "runs_used": v.get("n")}
            for c, v in sorted(fc["stations"].items(), key=lambda kv: (order.get(kv[0], 999), kv[0]))]
    return 200, {"train_no": train, "date": d, "source": source, "based_on": fc.get("prev_date"),
                 "history_days": max((v.get("n") or 0 for v in fc["stations"].values()), default=0),
                 "window_days": fc.get("window"), "min_history_days": fc.get("min_history_days"),
                 "alpha": fc.get("alpha"), "anomaly_min": fc.get("anomaly"), "anomaly_stations": fc.get("anomaly_n"),
                 "runs_on_target": fc.get("runs_on_target"), "generated_at": fc.get("generated_at"), "stations": rows}


def model(q, p, b):
    m = store.meta_get("MODEL", "current") or {"alpha": config.DEFAULT_ALPHA, "alpha_source": "default"}
    metrics = sorted(store.meta_list("METRIC"), key=lambda x: x["sk"])[-14:]
    return 200, {"model": m, "recent_metrics": metrics, "tracked_trains": len(store.tracked_trains())}


ROUTES = {
    "GET /health": health, "GET /trains": search_trains, "POST /journeys": create_journey,
    "GET /journeys/{id}": get_journey, "DELETE /journeys/{id}": delete_journey,
    "GET /journeys/{id}/alternatives": journey_alternatives, "POST /journeys/{id}/accept": accept,
    "GET /forecast": forecast, "GET /model": model,
}


def handler(event, ctx):
    try:
        fn = ROUTES.get(event.get("routeKey"))
        if not fn:
            raise HttpError(404, "NOT_FOUND")
        body = json.loads(event["body"]) if event.get("body") else {}
        code, out = fn(event.get("queryStringParameters") or {}, event.get("pathParameters") or {}, body)
        return resp(code, out) if code != 204 else {"statusCode": 204, "body": ""}
    except HttpError as e:
        return resp(e.code, {"error": e.error, "message": e.msg})
    except json.JSONDecodeError:
        return resp(400, {"error": "BAD_REQUEST", "message": "body must be JSON"})
    except railkit.ProviderError as e:
        return resp(503, {"error": "PROVIDER_UNAVAILABLE", "message": str(e)})
    except Exception:
        log.error(traceback.format_exc())
        return resp(500, {"error": "INTERNAL"})
