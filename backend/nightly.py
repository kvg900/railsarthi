"""Learning loop. Two schedules, one function:

  phase=settle   02:00 IST  1) fetch yesterday's FINAL delays (truth) for tracked trains
                            2) score the forecasts we made for yesterday (live accuracy metric)
                            3) catch-up backfill of missing past days for newly tracked trains
                            4) backtest + re-choose alpha  5) forecast TODAY from yesterday
  phase=evening  21:00 IST  one live snapshot per tracked train, then forecast TOMORROW from today's (partial) run
"""
import logging
import time

import alerts
import config
import data
import forecast
import railkit
import store
from util import add_days, now_ist, pmap, today_ist

log = logging.getLogger()
log.setLevel(logging.INFO)


def backfill_train(train, upto, days, budget, progress=False):
    """Fetch missing past days from the provider's history endpoint. Returns calls used."""
    have = set(store.get_runs(train, add_days(upto, -days), upto))
    settled_before = add_days(today_ist(), -3)   # long-distance trains may still be finishing; history is
    used = 0                                     # only published for completed journeys, so do not give up early
    for i in range(days + 1):
        d = add_days(upto, -i)
        if d in have or used >= budget or store.meta_get("NORUN", f"{train}#{d}"):
            continue
        used += 1
        if progress:
            print(".", end="", flush=True)
        try:
            h = railkit.get_history(train, d)
            if not store.put_observations(train, d, h["stops"], "history") and d <= settled_before:
                store.meta_put("NORUN", f"{train}#{d}", ttl_days=30)  # ran nothing / no data: don't retry nightly
        except railkit.ProviderError as e:
            if e.status == 404 and d <= settled_before:
                store.meta_put("NORUN", f"{train}#{d}", ttl_days=30)
    return used


def _all_runs(trains, upto):
    return dict(zip(trains, pmap(lambda t: store.get_runs(t, add_days(upto, -45), upto), trains, workers=4)))


def generate_forecasts(trains, prev, target, alpha):
    n = 0
    for t, runs in _all_runs(trains, prev).items():
        f = forecast.forecast_run(runs, prev, target, alpha)
        if f and f["stations"]:
            store.meta_put("FORECAST", f"{t}#{target}", {**f, "alpha": alpha, "prev_date": prev,
                           "generated_at": now_ist().isoformat(timespec="seconds")}, ttl_days=14)
            n += 1
    return n


def evaluate(trains, day):
    em, eb, st, k = 0.0, 0.0, 0, 0
    for t in trains:
        fc, act = store.meta_get("FORECAST", f"{t}#{day}"), store.get_run(t, day)
        s = forecast.score(fc["stations"], act) if fc and act else None
        if s:
            em, eb, st, k = em + s[0], eb + s[1], st + s[2], k + 1
    if k:
        store.meta_put("METRIC", day, {"mae_model": round(em / k, 2), "mae_baseline": round(eb / k, 2),
                                       "trains": k, "stations": st}, ttl_days=400)
    return k


def settle(today):
    y = add_days(today, -1)
    trains = store.tracked_trains()[:config.MAX_TRACKED]

    def truth(t):
        try:
            return store.put_observations(t, y, railkit.get_history(t, y)["stops"], "history")
        except railkit.ProviderError:
            return 0
    written = sum(pmap(truth, trains, workers=4))
    evaluated = evaluate(trains, y)
    budget = config.CATCHUP_CALLS
    for t in trains:
        if budget <= 0:
            break
        budget -= backfill_train(t, y, config.CATCHUP_DAYS, budget)
    bt = forecast.backtest(_all_runs(trains, y), y)
    cur = (store.meta_get("MODEL", "current") or {}).get("alpha", config.DEFAULT_ALPHA)
    alpha, src = forecast.choose_alpha(bt, cur, config.MIN_BACKTEST_CASES)
    store.meta_put("MODEL", "current", {"alpha": alpha, "alpha_source": src, "backtest_cases": bt["cases"],
                                        "mae_by_alpha": bt["mae"], "updated_at": now_ist().isoformat(timespec="seconds")})
    made = generate_forecasts(trains, y, today, alpha)
    cleaned = 0
    for j in store.completed_for_cleanup(int(time.time())):   # finished journeys: drop the SNS topic (ends the subscription)
        alerts.delete_topic(j["topic_arn"])
        j.pop("topic_arn", None)
        j["topic_deleted"] = True
        store.put_journey(j)
        cleaned += 1
    return {"topics_cleaned": cleaned, "truth_rows": written, "forecasts_evaluated": evaluated, "alpha": alpha, "alpha_source": src,
            "backtest_cases": bt["cases"], "forecasts_made": made}


def evening(today):
    trains = store.tracked_trains()[:config.MAX_TRACKED]

    def sweep(t):   # one live snapshot per tracked train, so tomorrow's forecast can use today's partial run
        try:
            live = data.live(t, today, max_age=0)
            return store.put_observations(t, today, live["stops"], "live") if live["status"] in ("RUNNING", "ARRIVED") else 0
        except railkit.ProviderError:
            return 0
    swept = sum(pmap(sweep, trains, workers=4))
    alpha = (store.meta_get("MODEL", "current") or {}).get("alpha", config.DEFAULT_ALPHA)
    return {"alpha": alpha, "live_rows": swept,
            "forecasts_made": generate_forecasts(trains, today, add_days(today, 1), alpha)}


def handler(event, ctx):
    railkit.set_background(True)
    phase = (event or {}).get("phase", "settle")
    out = (settle if phase == "settle" else evening)(today_ist())
    out = {"phase": phase, "at": int(time.time()), **out}
    store.meta_put("HEARTBEAT", "nightly", out)
    log.info(out)
    return out
