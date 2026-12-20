"""Every 15 min: record live delays of all tracked trains -> Observations. (Self-updating step 1)"""
import logging
import time

import config
import data
import railkit
import store
from util import abs_min, add_days, now_abs, now_ist, pmap, today_ist

log = logging.getLogger()
log.setLevel(logging.INFO)


def _in_window(train, start):
    try:
        rt = data.route(train)
    except railkit.ProviderError:
        return True
    first, last = rt["stops"][0], rt["stops"][-1]
    dep = abs_min(start, first["sd"] if first["sd"] is not None else first["sa"] or 0)
    arr = abs_min(start, last["sa"] if last["sa"] is not None else last["sd"] or 0)
    return dep - config.POLL_BEFORE_MIN <= now_abs() <= arr + config.POLL_AFTER_MIN


def targets():
    if config.POLL_ALL_TRACKED:
        today = today_ist()
        dates = [today] + ([add_days(today, -1)] if now_ist().hour < 14 else [])
        return [(t, d) for t in store.tracked_trains()[:config.MAX_TRACKED] for d in dates]
    jobs = {(l["train_no"], l["start_date"]) for j in store.active_journeys() for l in j["legs"]}
    return sorted(job for job in jobs if _in_window(*job))


def handler(event, ctx):
    railkit.set_background(True)
    jobs = targets()

    def one(job):
        t, d = job
        c = store.cache_get("live", f"{t}#{d}", allow_stale=True)
        if c and c["body"].get("status") == "ARRIVED":
            return ("skip", 0)
        try:
            live = data.live(t, d, max_age=0)
            if live["status"] in ("RUNNING", "ARRIVED"):
                return ("ok", store.put_observations(t, d, live["stops"], "live"))
            return ("idle", 0)
        except railkit.ProviderError as e:
            log.info("poll %s %s: %s", t, d, e)
            return ("err", 0)

    res = pmap(one, jobs, workers=4)
    summary = {"at": int(time.time()), "trains": len({t for t, _ in jobs}), "calls": len(jobs),
               "written": sum(n for _, n in res), "errors": sum(1 for s, _ in res if s == "err")}
    store.meta_put("HEARTBEAT", "poller", summary)
    log.info(summary)
    return summary