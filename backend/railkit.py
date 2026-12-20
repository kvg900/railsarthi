"""RailKit adapter: the ONLY file that knows what the provider's JSON looks like.

Written against RailKit's published reference (https://railkit.in/llms-full.txt):
  base https://api.railkit.in, header x-api-key, dates DD-MM-YYYY, envelope {success, data|error}.
The docs' sample responses are "illustrative (fields and values vary)", so still run
scripts/capture_payloads.py once against your key to confirm real payloads parse.

Normalised stop:  {code, name, seq, sa, sd, aa, ad, delay, crossed}
  sa/sd = scheduled arrival/departure, aa/ad = actual, in MINUTES since 00:00 of the train's
  START date (day-2 times are >= 1440). delay = minutes late (negative = early), computed from
  the times when possible, else parsed from the provider's delay string.
"""
import json
import collections
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

import config
from util import abs_min, now_abs, today_ist


class ProviderError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


KEYS = {
    "code": ["stationCode", "stnCode", "station_code", "code"],
    "name": ["stationName", "stnName", "station_name"],
    "arr": ["arrival", "scheduledArrival", "sta"],
    "dep": ["departure", "scheduledDeparture", "std"],
    "aarr": ["actualArrival", "ata"],
    "adep": ["actualDeparture", "atd"],
    "delay": ["delay", "delayMinutes", "delay_minutes"],
    "day": ["day", "dayCount"],
    "seq": ["seq", "stopNumber", "sno"],
    "crossed": ["crossed", "departed", "hasDeparted", "passed", "reached"],
    "tno": ["train_no", "trainNo", "trainNumber"],
    "tname": ["train_name", "trainName"],
}
LIST_KEYS = ["timeline", "stations", "route", "stops", "schedule"]
PASSED = {"passed", "departed", "crossed", "arrived", "completed", "reached"}
FINISHED = {"completed", "complete", "arrived", "ended", "finished", "terminated", "reached", "done"}
ROUTE_DATE = "2000-01-01"  # route (info) has no date; only minute-of-day matters
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

_key_cache = {}
_win, _win_lock = collections.deque(), threading.Lock()
_background = False


def set_background(v=True):
    """Background jobs (poller, nightly, seed) stop early to leave quota for interactive users."""
    global _background
    _background = v


def _throttle():
    """Sliding 10-minute window so we never exceed the plan's rate limit (shared by this process's threads)."""
    deadline = time.time() + config.RATE_MAX_WAIT
    while True:
        with _win_lock:
            now = time.time()
            while _win and now - _win[0] > 600:
                _win.popleft()
            if len(_win) < config.RATE_PER_10MIN:
                _win.append(now)
                return
            wait = 600 - (now - _win[0])
        if time.time() + min(wait, 30) > deadline:
            raise ProviderError("local rate limit (10-minute window) reached", 429)
        time.sleep(min(max(wait, 1), 30))


def _count():
    """Count this call against the monthly budget; background jobs refuse once only the reserve is left."""
    if not config.USAGE_TRACKING:
        return
    import store
    try:
        used = store.usage_incr()
    except Exception:
        return
    if _background and used > config.MONTHLY_BUDGET - config.USER_RESERVE:
        raise ProviderError("monthly provider budget is reserved for interactive requests", 429)


def _api_key():
    if "k" not in _key_cache:
        k = config.RAILKIT_API_KEY
        if not k and config.RAILKIT_API_KEY_PARAM:
            import boto3
            k = boto3.client("ssm").get_parameter(
                Name=config.RAILKIT_API_KEY_PARAM, WithDecryption=True)["Parameter"]["Value"]
        _key_cache["k"] = k
    return _key_cache["k"]


def _request(url):
    req = urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": "rail-sarthi/1.0",
        config.RAILKIT_AUTH_HEADER: _api_key()})
    last = None
    for attempt in range(3):
        _throttle()
        _count()
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                p = json.loads(r.read().decode())
            if isinstance(p, dict) and p.get("success") is False:   # docs: "Always check success"
                raise ProviderError(str(p.get("error", "provider error")))
            return p
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                last = e
                time.sleep(0.5 * 2 ** attempt)
                continue
            raise ProviderError(f"provider HTTP {e.code}", e.code) from e
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
            time.sleep(0.5 * 2 ** attempt)
    raise ProviderError(f"provider unreachable: {last}", getattr(last, "code", None))


def _url(kind, query=None, **kw):
    if not config.RAILKIT_BASE_URL:
        raise ProviderError("RAILKIT_BASE_URL is not set")
    path = config.PATHS[kind].format(**{k: urllib.parse.quote(str(v)) for k, v in kw.items()})
    return config.RAILKIT_BASE_URL + path + ("?" + urllib.parse.urlencode(query) if query else "")


def _fmt_date(d):
    return date.fromisoformat(d).strftime(config.RAILKIT_DATE_FMT)


# ---------- parsing helpers ----------
def _pick(d, names, default=None):
    if not isinstance(d, dict):
        return default
    for n in names:
        if n in d and d[n] not in (None, "", "--", "NA", "N/A"):
            return d[n]
    return default


def _unwrap(p):
    while isinstance(p, dict) and isinstance(p.get("data"), (dict, list)) and len(p) <= 3:
        p = p["data"]
    return p


def _find_list(p, names):
    p = _unwrap(p)
    if isinstance(p, list):
        return p
    if isinstance(p, dict):
        for n in names:
            if isinstance(p.get(n), list):
                return p[n]
        for v in p.values():
            if isinstance(v, dict):
                try:
                    return _find_list(v, names)
                except ProviderError:
                    pass
    raise ProviderError("no list found in provider payload; adjust railkit.LIST_KEYS")


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    m = re.search(r"-?\d+", str(v))
    return int(m.group()) if m else None


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _delay_min(v):
    """'On Time' -> 0, '16 Min' -> 16, '00:01' (HH:MM) -> 1, '01:20' -> 80, 12 -> 12."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    s = str(v).strip().lower()
    if not s:
        return None
    if "on time" in s or s in ("0", "nil"):
        return 0
    m = re.fullmatch(r"(-?)(\d{1,2}):(\d{2})", s)
    if m:
        t = int(m[2]) * 60 + int(m[3])
        return -t if m[1] else t
    m = re.search(r"-?\d+", s)
    return int(m.group()) if m else None


def _has_date(v):
    return bool(re.search(r"\d{1,2}-[A-Za-z]{3}|\d{4}-\d{2}-\d{2}", str(v or "")))


def _minutes(v, start_date, day=None):
    """'HH:MM' (+ day number), 'HH:MM DD-Mon' or ISO datetime -> minutes since start_date 00:00."""
    if v is None:
        return None
    s = str(v).strip()
    base = date.fromisoformat(start_date)
    m = re.search(r"(\d{4}-\d{2}-\d{2})[T ](\d{1,2}):(\d{2})", s)
    if m:
        return ((date.fromisoformat(m[1]).toordinal() - base.toordinal()) * 1440
                + int(m[2]) * 60 + int(m[3]))
    m = re.fullmatch(r"(\d{1,2}):(\d{2})\s+(\d{1,2})-([A-Za-z]{3})", s)
    if m:
        mon = MONTHS.get(m[4].lower())
        best = None
        for y in (base.year - 1, base.year, base.year + 1):  # no year in the string: pick the closest
            try:
                d = date(y, mon, int(m[3]))
            except (ValueError, TypeError):
                continue
            if best is None or abs((d - base).days) < abs((best - base).days):
                best = d
        if best is None:
            return None
        return (best.toordinal() - base.toordinal()) * 1440 + int(m[1]) * 60 + int(m[2])
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", s)
    if m:
        return ((day or 1) - 1) * 1440 + int(m[1]) * 60 + int(m[2])
    return None   # 'SRC', 'DSTN', '' ...


def _align(v, ref):
    """Shift a date-less actual time by whole days so it sits within +-12h of its scheduled time."""
    if v is None or ref is None:
        return v
    return v + round((ref - v) / 1440) * 1440


def _split(v):
    """RailKit nests times as {scheduled, actual, delay}; the route (info) uses plain strings."""
    if isinstance(v, dict):
        return v.get("scheduled"), v.get("actual"), v.get("delay")
    return v, None, None


def normalize_stops(raw, start_date):
    out, prev = [], -1
    for r in raw:
        if not isinstance(r, dict) or str(r.get("type", "")).lower() == "intermediate":
            continue  # live timeline lists non-stopping pass-through points as 'intermediate'
        code = _pick(r, KEYS["code"])
        if not code:
            continue
        day = _num(_pick(r, KEYS["day"]))
        sa_raw, aa_raw, d_arr = _split(_pick(r, KEYS["arr"]))
        sd_raw, ad_raw, d_dep = _split(_pick(r, KEYS["dep"]))
        aa_raw = aa_raw or _pick(r, KEYS["aarr"])
        ad_raw = ad_raw or _pick(r, KEYS["adep"])
        sa, sd = _minutes(sa_raw, start_date, day), _minutes(sd_raw, start_date, day)
        if day is None:  # no day numbers: infer midnight roll-over from monotonic order
            if sa is not None:
                while sa < prev:
                    sa += 1440
                prev = sa
            if sd is not None:
                while sd < max(prev, sa or 0):
                    sd += 1440
                prev = sd
        ref = sa if sa is not None else sd
        aa, ad = _minutes(aa_raw, start_date, day), _minutes(ad_raw, start_date, day)
        if not _has_date(aa_raw):
            aa = _align(aa, ref)
        if not _has_date(ad_raw):
            ad = _align(ad, ref)
        if aa is not None and sa is not None:
            delay = aa - sa
        elif ad is not None and sd is not None:
            delay = ad - sd
        else:
            delay = next((x for x in (_delay_min(d_arr), _delay_min(d_dep), _delay_min(_pick(r, KEYS["delay"])))
                          if x is not None), None)
        flag, status = _pick(r, KEYS["crossed"]), r.get("status")
        if flag is not None:
            crossed = bool(flag) and str(flag).lower() not in ("false", "0", "no", "n")
        elif isinstance(status, str) and status.strip():
            crossed = status.strip().lower() in PASSED
        else:
            actual = aa if aa is not None else ad
            crossed = actual is not None and abs_min(start_date, actual) <= now_abs()
        out.append({"code": str(code).upper(), "name": _pick(r, KEYS["name"], ""),
                    "seq": _num(_pick(r, KEYS["seq"])) or len(out) + 1,
                    "sa": sa, "sd": sd, "aa": aa, "ad": ad, "delay": delay, "crossed": crossed})
    return out


# ---------- public API ----------
def get_info(train):
    d = _unwrap(_request(_url("info", train=train)))
    ti = d.get("trainInfo") if isinstance(d, dict) else None
    return {"train_no": train, "name": _pick(ti, KEYS["tname"], ""),
            "running_days": (ti or {}).get("running_days"),
            "stops": normalize_stops(_find_list(d, LIST_KEYS), ROUTE_DATE)}


def get_live(train, start_date):
    if start_date > today_ist():  # provider only serves today back to 5 days ago
        return {"train_no": train, "start_date": start_date, "status": "NOT_STARTED", "stops": [], "last": None}
    try:
        p = _request(_url("live", train=train, date=_fmt_date(start_date)))
    except ProviderError as e:
        if e.status == 404:
            return {"train_no": train, "start_date": start_date, "status": "NO_DATA", "stops": [], "last": None}
        raise
    d = _unwrap(p)
    stops = normalize_stops(_find_list(d, LIST_KEYS), start_date)
    note = str(_pick(d, ["statusNote", "statusText"], "")).lower()
    cur = _pick(d, ["currentStationCode"])
    if cur and note.startswith(("arrived", "departed")):  # train is at/just left this station: its delay is real
        for s in stops:
            if s["code"] == str(cur).upper() and s["delay"] is not None:
                s["crossed"] = True
    prog = d.get("progress") or {}
    jstat = str(prog.get("journeyStatus") or "").lower()
    pct = prog.get("percent")
    finished = (jstat in FINISHED or prog.get("remainingStations") == 0
                or (isinstance(pct, (int, float)) and pct >= 100))
    if finished:   # the run is over: every halt is behind the train, whatever per-stop status strings say
        for s in stops:
            if s["delay"] is not None:
                s["crossed"] = True
    done = [s for s in stops if s["crossed"] and s["delay"] is not None]
    if "cancel" in note:
        status = "CANCELLED"
    elif finished:
        status = "ARRIVED"
    elif not done:
        status = "NOT_STARTED"
    elif stops and stops[-1]["crossed"]:
        status = "ARRIVED"
    else:
        status = "RUNNING"
    last = {"code": done[-1]["code"], "delay": done[-1]["delay"], "seq": done[-1]["seq"]} if done else None
    return {"train_no": train, "start_date": start_date, "status": status, "stops": stops, "last": last,
            "updated_abs": _parse_update(d.get("lastUpdate")), "provider_status": jstat or None}


def get_history(train, start_date):
    p = _request(_url("history", train=train, date=_fmt_date(start_date)))
    return {"train_no": train, "start_date": start_date,
            "stops": normalize_stops(_find_list(p, LIST_KEYS), start_date)}


def get_between(frm, to, travel_date):
    p = _request(_url("between", query={"date": _fmt_date(travel_date)}, frm=frm, to=to))
    out = []
    for t in _find_list(p, ["data", "trains", "results"]):
        no = _pick(t, KEYS["tno"])
        if no:
            out.append({"train_no": str(no), "name": _pick(t, KEYS["tname"], "")})
    return out


def get_delay_stats(train):
    """Provider-computed average delay per station over the last 3 months (a real prior)."""
    d = _unwrap(_request(_url("delays", train=train)))
    stations = {}
    for s in (d.get("stations") or []):
        c = _pick(s, KEYS["code"])
        if c:
            stations[str(c).upper()] = {"arr": _f((s.get("arrival") or {}).get("averageDelayMinutes")),
                                        "dep": _f((s.get("departure") or {}).get("averageDelayMinutes"))}
    return {"runs": int((d.get("summary") or {}).get("totalRuns") or 0), "stations": stations}


def _parse_update(v):
    """Provider 'lastUpdate' (e.g. '17-Oct-2026 19:19') -> absolute IST minutes, or None."""
    for fmt in ("%d-%b-%Y %H:%M", "%d-%m-%Y %H:%M:%S IST", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M"):
        try:
            dt = datetime.strptime(str(v).strip(), fmt)
            return dt.date().toordinal() * 1440 + dt.hour * 60 + dt.minute
        except ValueError:
            continue
    return None


def _iso(ddmmyyyy):
    try:
        return datetime.strptime(str(ddmmyyyy), "%d-%m-%Y").date().isoformat()
    except ValueError:
        return None


def get_cancelled():
    """Today's snapshot of cancelled trains. Keys are '<train_no>#<start_date ISO>'."""
    p = _request(_url("cancelled"))
    d = p.get("data") or {}
    full, partial = [], {}
    for t in d.get("fullyCancelledTrains") or []:
        full.append(f"{t.get('trainNo')}#{_iso(t.get('journeyDate'))}")
    for t in d.get("partiallyCancelledTrains") or []:
        seg = t.get("cancelledSegment") or {}
        partial[f"{t.get('trainNo')}#{_iso(t.get('journeyDate'))}"] = {
            "from": (seg.get("from") or {}).get("code"), "to": (seg.get("to") or {}).get("code")}
    return {"full": full, "partial": partial, "complete": bool((p.get("scan") or {}).get("complete", True))}
