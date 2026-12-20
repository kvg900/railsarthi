"""Next-day forecasting and self-tuning. Pure functions (no AWS).

runs = {start_date: {station: {"delay": int}}}

Forecast for station s on the target day:   baseline[s] + alpha * anomaly
  baseline[s] = median delay at s over the RECENT window (last FORECAST_WINDOW_DAYS days, default 30),
                and only if at least MIN_HISTORY_DAYS (default 15) runs exist inside that window
  anomaly     = how much worse/better the latest day was than its own baseline (median over stations)
  alpha       = persistence weight in [0,1]; re-chosen nightly by backtesting (see choose_alpha)
"""
import config
from util import add_days, dow, median

ALPHAS = [0.0, 0.25, 0.5, 0.75, 1.0]


def recent_baseline(runs, up_to, code, window, min_n):
    """Median delay at `code` over the `window` days ending `up_to`; None unless >= min_n runs exist."""
    lo = add_days(up_to, -(window - 1))
    vals = [r[code]["delay"] for d, r in runs.items() if lo <= d <= up_to and code in r]
    return (median(vals), len(vals)) if len(vals) >= min_n else (None, len(vals))


def anomaly(runs, prev_date, window, min_n, min_stations=3):
    diffs = []
    for c, v in runs.get(prev_date, {}).items():
        b, _ = recent_baseline(runs, add_days(prev_date, -1), c, window, min_n)
        if b is not None:
            diffs.append(v["delay"] - b)
    return (median(diffs), len(diffs)) if len(diffs) >= min_stations else (0.0, len(diffs))


def forecast_run(runs, prev_date, target_date, alpha, min_n=None, window=None):
    if prev_date not in runs:
        return None
    min_n = config.MIN_HISTORY_DAYS if min_n is None else min_n
    window = max(window or config.FORECAST_WINDOW_DAYS, min_n)
    an, k = anomaly(runs, prev_date, window, min_n)
    st = {}
    for c in {c for r in runs.values() for c in r}:
        b, n = recent_baseline(runs, prev_date, c, window, min_n)
        if b is not None:
            st[c] = {"b": round(b), "p": round(b + alpha * an), "n": n}
    tdow = dow(target_date)
    runs_on = None if len(runs) < 7 else any(dow(d) == tdow for d in runs)
    return {"stations": st, "anomaly": round(an, 1), "anomaly_n": k, "runs_on_target": runs_on,
            "window": window, "min_history_days": min_n}


def score(stations, actual):
    """-> (mae_model, mae_baseline, n_stations) of a stored forecast vs the real run."""
    em, eb = [], []
    for c, v in actual.items():
        if c in stations:
            em.append(abs(stations[c]["p"] - v["delay"]))
            eb.append(abs(stations[c]["b"] - v["delay"]))
    if not em:
        return None
    return sum(em) / len(em), sum(eb) / len(eb), len(em)


def backtest(all_runs, upto, window=21, min_n=None):
    """Replay history: for each (day-1 -> day) pair, forecast `day` with each alpha using only data
    available on day-1, and measure the error against what really happened. Uses a lower history bar
    than live forecasts (BACKTEST_MIN_RUNS) so there are enough cases to tune alpha."""
    min_n = config.BACKTEST_MIN_RUNS if min_n is None else min_n
    errs = {a: [] for a in ALPHAS}
    for runs in all_runs.values():
        for d in sorted(runs):
            if d > upto or d < add_days(upto, -window):
                continue
            p = add_days(d, -1)
            if p not in runs:
                continue
            for a in ALPHAS:
                f = forecast_run(runs, p, d, a, min_n=min_n, window=config.FORECAST_WINDOW_DAYS)
                s = score(f["stations"], runs[d]) if f else None
                if s:
                    errs[a].append(s[0])
    cases = max((len(v) for v in errs.values()), default=0)
    return {"cases": cases, "mae": {str(a): (sum(v) / len(v) if v else None) for a, v in errs.items()}}


def choose_alpha(bt, current, min_cases):
    valid = {float(a): m for a, m in bt["mae"].items() if m is not None}
    if bt["cases"] < min_cases or not valid:
        return current, "default"
    return min(valid, key=lambda a: (valid[a], a)), "tuned"
