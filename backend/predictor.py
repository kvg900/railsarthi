"""Pure prediction math: plain dicts in, plain dicts out. No AWS, no HTTP.

predict_at() answers: "how many minutes late will this train be at station X?"
It never returns a number it has no evidence for; with too little data it returns
pred=None and basis='insufficient_data'.

Bases, best to worst:
  actual         train already passed X (real value)
  live+history   current delay + median historical change in delay from here to X
  live_only      train is running but too little history: current delay carried forward
  history_dow    never started yet: median delay at X on the same weekday
  history_only   same, any weekday
  provider_avg   our own history is too thin, so use RailKit's 3-month average delays (real data,
                 lower confidence). Running: current delay + (avg at X - avg at current station).
"""
import config
from util import dow, median, quantile

RANK = {"UNKNOWN": 0, "ON_TRACK": 0, "OK": 0, "DELAYED": 1, "AT_RISK": 2, "BROKEN": 3, "CANCELLED": 4}


def _summarize(dist, basis):
    n = len(dist)
    lo, hi = quantile(dist, 0.2), quantile(dist, 0.8)
    w = {"live+history": 1.0, "history_dow": 0.85, "history_only": 0.8}[basis]
    # Heuristic score in [0, .95]: more samples and a tighter spread => higher. Not a calibrated probability.
    conf = min(0.95, (n / (n + 8)) * (1 / (1 + (hi - lo) / 60)) * w)
    return {"pred": round(median(dist)), "lo": round(lo), "hi": round(hi), "conf": round(conf, 2),
            "n": n, "basis": basis, "dist": list(dist)}


def _none(basis, n=0):
    return {"pred": None, "lo": None, "hi": None, "conf": 0.0, "n": n, "basis": basis, "dist": []}


def _prior_avg(prior, code):
    st = ((prior or {}).get("stations") or {}).get(code)
    if not st:
        return None
    return st["arr"] if st.get("arr") is not None else st.get("dep")


def _prior_result(pred, prior):
    n = prior.get("runs", 0)
    return {"pred": round(pred), "lo": None, "hi": None, "conf": round(min(0.6, 0.7 * n / (n + 8)), 2),
            "n": n, "basis": "provider_avg", "dist": []}


def predict_at(stops, live, runs, code, target_dow, min_samples=None, prior=None):
    ms = min_samples or config.MIN_SAMPLES
    dest = next((s for s in stops if s["code"] == code), None)
    if dest is None:
        return _none("unknown_station")
    live = live or {}
    status = live.get("status")
    if status == "CANCELLED":
        return _none("cancelled")
    l = {s["code"]: s for s in live.get("stops", [])}.get(code)
    if l and l.get("crossed") and l.get("delay") is not None:
        d = l["delay"]
        return {"pred": d, "lo": d, "hi": d, "conf": 0.99, "n": 0, "basis": "actual", "dist": [d]}
    last = live.get("last")
    if status == "RUNNING" and last and last.get("delay") is not None:
        cur = next((s for s in stops if s["code"] == last["code"]), None)
        if cur and cur["seq"] < dest["seq"]:
            ds = [r[code]["delay"] - r[cur["code"]]["delay"] for r in runs.values() if code in r and cur["code"] in r]
            if len(ds) >= ms:
                return _summarize([last["delay"] + x for x in ds], "live+history")
            a, b = _prior_avg(prior, code), _prior_avg(prior, cur["code"])
            if a is not None and b is not None:
                return _prior_result(last["delay"] + (a - b), prior)
            return {"pred": last["delay"], "lo": None, "hi": None, "conf": 0.3, "n": len(ds),
                    "basis": "live_only", "dist": []}
    vals = [(d, r[code]["delay"]) for d, r in runs.items() if code in r]
    same = [v for d, v in vals if dow(d) == target_dow]
    if len(same) >= ms:
        return _summarize(same, "history_dow")
    if len(vals) >= ms:
        return _summarize([v for _, v in vals], "history_only")
    a = _prior_avg(prior, code)
    if a is not None:
        return _prior_result(a, prior)
    return _none("insufficient_data", len(vals))


def classify_connection(c):
    p = c["miss_probability"]
    if p is not None:
        return "BROKEN" if p >= config.P_BROKEN else "AT_RISK" if p >= config.P_RISK else "OK"
    s = c["slack"]
    if s is None:
        return "UNKNOWN"
    return "BROKEN" if s < 0 else "AT_RISK" if s < 10 else "OK"


def connection(arr, nxt_dep, sched_gap, min_transfer):
    """arr: prediction for leg i at the change station; nxt_dep: prediction for leg i+1 there.
    sched_gap: scheduled minutes between leg i arriving and leg i+1 departing."""
    known = bool(nxt_dep and nxt_dep["pred"] is not None)
    nd = nxt_dep["pred"] if known else 0
    out = {"sched_gap": sched_gap, "next_assumed_on_time": not known, "slack": None, "miss_probability": None}
    if arr["pred"] is None:
        out["level"] = "UNKNOWN"
        return out
    allowed = sched_gap + nd - min_transfer          # max tolerable lateness of leg i
    out["slack"] = allowed - arr["pred"]
    dist = arr["dist"]
    if arr["basis"] == "actual" or (arr["basis"] in ("live+history", "history_dow", "history_only") and len(dist) >= 3):
        out["miss_probability"] = round(sum(1 for d in dist if d > allowed) / len(dist), 2)
    out["level"] = classify_connection(out)
    return out
