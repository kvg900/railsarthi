"""Unit tests for the pure logic. The small data tables here are TEST VECTORS for checking the
code's arithmetic. They are never loaded into the running system."""
import railkit
from predictor import connection, predict_at
import forecast
from util import add_days, median


def test_normalize_midnight_rollover_and_delay():
    raw = [{"stationCode": "ndls", "departure": "23:30", "actualDeparture": "23:55", "crossed": True},
           {"stationCode": "AGC", "arrival": "01:10", "actualArrival": "01:50", "crossed": True}]
    s = railkit.normalize_stops(raw, "2026-12-01")
    assert s[0]["code"] == "NDLS" and s[0]["delay"] == 25
    assert s[1]["sa"] == 1440 + 70 and s[1]["delay"] == 40   # rolled into day 2


def test_normalize_explicit_delay_string():
    s = railkit.normalize_stops([{"code": "CNB", "arrival": "05:00", "delay": "12 min", "crossed": False}], "2026-12-01")
    assert s[0]["delay"] == 12 and s[0]["crossed"] is False


STOPS = [{"code": c, "seq": i + 1} for i, c in enumerate(["X", "A", "C"])]


def _runs(n, delta, base=0):
    return {add_days("2026-11-01", i): {"X": {"delay": base}, "A": {"delay": base + 5}, "C": {"delay": base + delta}}
            for i in range(n)}


def test_predict_live_plus_history():
    live = {"status": "RUNNING", "stops": [], "last": {"code": "X", "delay": 20, "seq": 1}}
    p = predict_at(STOPS, live, _runs(8, 45), "C", 0)
    assert p["pred"] == 65 and p["basis"] == "live+history" and p["n"] == 8


def test_insufficient_data_is_none_never_zero():
    p = predict_at(STOPS, None, _runs(2, 45), "C", 0)
    assert p["pred"] is None and p["basis"] == "insufficient_data"


def test_actual_wins():
    live = {"status": "RUNNING", "stops": [{"code": "C", "crossed": True, "delay": 7}], "last": None}
    assert predict_at(STOPS, live, {}, "C", 0)["basis"] == "actual"


def test_cancelled():
    assert predict_at(STOPS, {"status": "CANCELLED"}, _runs(8, 5), "C", 0)["pred"] is None


def test_connection_miss_probability():
    arr = {"pred": 30, "basis": "history_only", "dist": [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]}
    c = connection(arr, {"pred": 0}, sched_gap=45, min_transfer=15)   # allowed lateness = 30
    assert c["miss_probability"] == 0.7 and c["level"] == "BROKEN"
    c2 = connection({"pred": None, "basis": "insufficient_data", "dist": []}, None, 45, 15)
    assert c2["level"] == "UNKNOWN" and c2["next_assumed_on_time"]


def test_forecast_persistence_learned():
    # synthetic: lateness persists in 3-day blocks; tuning must pick an alpha that beats ignoring yesterday
    runs, lvl = {}, 0
    for i in range(40):
        lvl = 30 if (i // 3) % 2 else 0
        d = add_days("2026-10-01", i)
        runs[d] = {s: {"delay": lvl + k} for k, s in enumerate("ABCD")}
    bt = forecast.backtest({"T": runs}, add_days("2026-10-01", 39))
    alpha, src = forecast.choose_alpha(bt, 0.5, 10)
    assert src == "tuned" and alpha > 0
    assert bt["mae"][str(alpha)] < bt["mae"]["0.0"]


def test_forecast_needs_cases_to_tune():
    assert forecast.choose_alpha({"cases": 2, "mae": {"0.0": 1.0}}, 0.5, 10) == (0.5, "default")


def test_forecast_needs_15_days_of_recent_history():
    mk = lambda n: {add_days("2026-11-01", i): {"A": {"delay": 10}} for i in range(n)}
    short = forecast.forecast_run(mk(14), "2026-11-14", "2026-11-15", 0.5)            # 14 days: not enough
    assert short["stations"] == {}
    ok = forecast.forecast_run(mk(15), "2026-11-15", "2026-11-16", 0.5)               # exactly 15: enough
    assert ok["stations"]["A"] == {"b": 10, "p": 10, "n": 15} and ok["min_history_days"] == 15
    assert median([1, 3]) == 2


def test_forecast_uses_only_the_recent_window_not_old_history():
    old = {add_days("2026-01-01", i): {"A": {"delay": 500}} for i in range(40)}        # long ago and terrible
    new = {add_days("2026-10-01", i): {"A": {"delay": 5}} for i in range(20)}          # recent and fine
    f = forecast.forecast_run({**old, **new}, "2026-10-20", "2026-10-21", 0.0)
    assert f["stations"]["A"]["b"] == 5 and f["stations"]["A"]["n"] == 20
