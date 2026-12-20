"""Journey evaluation and alternatives ranking (orchestrates data + predictor)."""
import hashlib
import json

import config
import data
import railkit
import store
from predictor import RANK, connection, predict_at
from util import abs_date, abs_min, add_days, dow, fmt_abs, now_abs, now_ist, pmap


def predict(train, rt, live, runs, td, code):
    """predict_at with the provider-average fallback, fetched only when our own data is too thin."""
    p = predict_at(rt["stops"], live, runs, code, td)
    if p["basis"] in ("insufficient_data", "live_only"):
        try:
            prior = data.delay_stats(train)
        except railkit.ProviderError:
            prior = None
        if prior and prior["stations"]:
            q = predict_at(rt["stops"], live, runs, code, td, prior=prior)
            if q["pred"] is not None:
                return q
    return p


def partial_hits(rt, pc, frm, to):
    """Does a partial cancellation (segment pc.from..pc.to) cover any part of frm..to?"""
    if not pc:
        return False
    seq = {s["code"]: s["seq"] for s in rt["stops"]}
    a, b, f, t = seq.get(pc.get("from")), seq.get(pc.get("to")), seq.get(frm), seq.get(to)
    if None in (a, b, f, t):
        return True   # cannot tell: assume affected (safer for a traveller than staying silent)
    return a <= t and b >= f


def leg_status(live, rt, frm, to):
    """Status of the train relative to the traveller's own stretch frm -> to:
       YET_TO_ARRIVE (has not reached frm: boardable), EN_ROUTE (left frm, not yet at to),
       ARRIVED (reached to), CANCELLED, NO_DATA."""
    if not live:
        return "NO_DATA"
    if live.get("status") == "CANCELLED" or partial_hits(rt, live.get("partial_cancel"), frm, to):
        return "CANCELLED"
    if live.get("status") == "NO_DATA":
        return "NO_DATA"
    if live.get("status") == "ARRIVED":
        return "ARRIVED"
    by = {s["code"]: s for s in live.get("stops", [])}
    if by.get(to, {}).get("crossed"):
        return "ARRIVED"
    if by.get(frm, {}).get("crossed"):
        return "EN_ROUTE"
    return "YET_TO_ARRIVE"


def freshness(live):
    """-> (provider_last_update 'YYYY-MM-DD HH:MM' or None, minutes_old or None, stale?)"""
    ua = (live or {}).get("updated_abs")
    if not ua:
        return None, None, False
    age = max(0, now_abs() - ua)
    return fmt_abs(ua), age, ((live or {}).get("status") == "RUNNING" and age > config.LIVE_STALE_MIN)


def _leg_eval(leg):
    rt = data.route(leg["train_no"])
    sf, st = data.stop(rt, leg["from"]), data.stop(rt, leg["to"])
    start = leg["start_date"]
    try:
        live = data.live(leg["train_no"], start)
    except railkit.ProviderError:
        live = None
    runs = store.get_runs(leg["train_no"], add_days(start, -config.HISTORY_DAYS), add_days(start, -1))
    td = dow(start)
    pf = predict(leg["train_no"], rt, live, runs, td, leg["from"])
    pt = predict(leg["train_no"], rt, live, runs, td, leg["to"])
    sdep = abs_min(start, sf["sd"] if sf["sd"] is not None else sf["sa"])
    sarr = abs_min(start, st["sa"] if st["sa"] is not None else st["sd"])
    last = (live or {}).get("last") or {}
    updated, age, stale = freshness(live)
    status = (live or {}).get("status", "NO_DATA")
    if status != "CANCELLED" and partial_hits(rt, (live or {}).get("partial_cancel"), leg["from"], leg["to"]):
        status = "CANCELLED"
    return {
        "train_no": leg["train_no"], "name": rt.get("name", ""), "from": leg["from"], "to": leg["to"],
        "start_date": start, "from_is_origin": sf["seq"] == rt["stops"][0]["seq"], "status": status, "leg_status": leg_status(live, rt, leg["from"], leg["to"]),
        "provider_update": updated, "data_age_min": age, "provider_stale": stale,
        "sched_dep": fmt_abs(sdep), "sched_arr": fmt_abs(sarr),
        "sched_dep_abs": sdep, "sched_arr_abs": sarr,
        "live": {"last_station": last.get("code"), "delay": last.get("delay"),
                 "age_sec": (live or {}).get("age_sec"), "stale": (live or {}).get("stale", live is None)},
        "dep": pf, "arr": pt,
        "predicted_arrival": fmt_abs(sarr + pt["pred"]) if pt["pred"] is not None else None,
    }


def _overall(legs, conns):
    if any(l["status"] == "CANCELLED" for l in legs):
        return "CANCELLED"
    level = "ON_TRACK"
    for c in conns:
        if c["level"] in ("BROKEN", "AT_RISK") and RANK[c["level"]] > RANK[level]:
            level = c["level"]
    for l in legs:
        p = l["arr"]["pred"]
        if p is not None and p >= config.DELAY_ALERT_MIN and RANK["DELAYED"] > RANK[level]:
            level = "DELAYED"
    if level == "ON_TRACK" and all(l["arr"]["pred"] is None for l in legs):
        return "UNKNOWN"
    return level


def evaluate_journey(j):
    mt = j.get("min_transfer", config.MIN_TRANSFER)     # the traveller's own time needed to change trains
    legs = pmap(_leg_eval, j["legs"], workers=min(4, len(j["legs"])))
    conns = []
    for i in range(len(legs) - 1):
        a, b = legs[i], legs[i + 1]
        c = connection(a["arr"], b["dep"], b["sched_dep_abs"] - a["sched_arr_abs"], mt)
        c.update({"at": a["to"], "leg_index": i, "next_train": b["train_no"], "min_transfer": mt})
        conns.append(c)
    last = legs[-1]
    fd = last["arr"]["pred"]
    return {"journey_id": j["journey_id"], "overall": _overall(legs, conns), "legs": legs,
            "connections": conns, "final_delay": fd,
            "final_arr_abs": last["sched_arr_abs"] + fd if fd is not None else None,
            "predicted_final_arrival": fmt_abs(last["sched_arr_abs"] + fd) if fd is not None else None,
            "evaluated_at": now_ist().isoformat(timespec="seconds")}


def _candidates(frm, to, search_date, earliest, exclude, limit=10):
    """Trains frm->to that have not left frm, can be boarded by `earliest`, with predictions."""
    def one(t):
        try:
            if t["train_no"] in exclude:
                return None
            rt = data.route(t["train_no"])
            sf, st = data.stop(rt, frm), data.stop(rt, to)
            if not sf or not st or sf["seq"] >= st["seq"]:
                return None
            start = data.start_date_for(rt, frm, search_date)
            sdep = abs_min(start, sf["sd"] if sf["sd"] is not None else sf["sa"])
            if sdep < earliest - 180 or sdep > earliest + 14 * 60:
                return None
            live = data.live(t["train_no"], start)
            if leg_status(live, rt, frm, to) in ("CANCELLED", "ARRIVED", "EN_ROUTE"):
                return None   # cancelled, already reached the destination, or already left the boarding station
            runs = store.get_runs(t["train_no"], add_days(start, -config.HISTORY_DAYS), add_days(start, -1))
            td = dow(start)
            pf = predict(t["train_no"], rt, live, runs, td, frm)
            pt = predict(t["train_no"], rt, live, runs, td, to)
            if pf["basis"] == "actual":
                return None  # already left the boarding station
            dep = sdep + (pf["pred"] or 0)
            if dep < earliest:
                return None
            sarr = abs_min(start, st["sa"] if st["sa"] is not None else st["sd"])
            arr = sarr + pt["pred"] if pt["pred"] is not None else None
            return {"train_no": t["train_no"], "name": rt.get("name", ""), "from": frm, "to": to,
                    "dep_abs": dep, "arr_abs": arr, "dep": fmt_abs(dep), "arr": fmt_abs(arr),
                    "conf": pt["conf"], "basis": pt["basis"], "n": pt["n"], "unrated": arr is None,
                    "legs": [{"train_no": t["train_no"], "from": frm, "to": to, "start_date": start}]}
        except railkit.ProviderError:
            return None
    pool = data.between(frm, to, search_date)[:limit * 2]
    return [c for c in pmap(one, pool, workers=6) if c]


def find_alternatives(j, ev):
    legs, dest = ev["legs"], j["legs"][-1]["to"]
    now, mt = now_abs(), j.get("min_transfer", config.MIN_TRANSFER)
    problem = next((("replace", i) for i, l in enumerate(legs) if l["status"] == "CANCELLED"), None)
    if not problem:
        problem = next((("repair", c["leg_index"]) for c in ev["connections"] if c["level"] == "BROKEN"), None)
    exclude = {l["train_no"] for l in j["legs"]}
    baseline = None
    if problem:
        mode, i = problem
        if mode == "replace":
            frm, idx = legs[i]["from"], i
            prev = legs[i - 1]["arr"]["pred"] if i else None
            earliest = now + config.BOARD_BUFFER if i == 0 or prev is None else \
                max(now, legs[i - 1]["sched_arr_abs"] + prev + mt)
        else:
            frm, idx = legs[i]["to"], i + 1
            p = legs[i]["arr"]["pred"]
            earliest = max(now, legs[i]["sched_arr_abs"] + p + mt) if p is not None \
                else now + config.BOARD_BUFFER
    else:
        mode, idx = "improve", 0
        if legs[0]["dep"]["basis"] == "actual" or legs[0]["leg_status"] in ("EN_ROUTE", "ARRIVED"):
            return {"mode": "none", "chosen_is_best": None, "alternatives": [],
                    "note": "You have passed your boarding station; only breakdowns trigger replans now."}
        if ev["final_arr_abs"] is None:
            return {"mode": mode, "chosen_is_best": None, "alternatives": [],
                    "note": "Not enough data on your train to compare alternatives."}
        frm, earliest, baseline = j["legs"][0]["from"], now + config.BOARD_BUFFER, ev["final_arr_abs"]
    cands = _candidates(frm, dest, abs_date(earliest), earliest, exclude)
    rated = [c for c in cands if c["arr_abs"] is not None]
    if mode == "improve":
        cands = [c for c in rated if c["arr_abs"] <= baseline - config.MIN_GAIN]
        for c in cands:
            c["saves_min"] = baseline - c["arr_abs"]
    cands.sort(key=lambda c: (c["arr_abs"] is None, c["arr_abs"] or 0, -c["conf"]))
    alts = []
    for r, c in enumerate(cands[:5], 1):
        c = {k: v for k, v in c.items() if k not in ("dep_abs", "arr_abs")}
        alts.append({**c, "rank": r, "kind": mode, "replace_from_leg": idx})
    best = None if (mode != "improve" or not rated) else (len(alts) == 0)
    alts_id = hashlib.sha1(json.dumps(alts, sort_keys=True, default=str).encode()).hexdigest()[:10]
    out = {"mode": mode, "chosen_is_best": best, "baseline_arrival": fmt_abs(baseline),
           "alternatives": alts, "alts_id": alts_id}
    if mode == "improve" and not rated:
        out["note"] = "No other train had enough data to compare reliably."
    return out
