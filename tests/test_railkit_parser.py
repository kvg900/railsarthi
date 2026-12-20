"""Parser tests. Fixtures are shaped like the examples in RailKit's published reference."""
import json, os
import pytest
import railkit

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def fx(name):
    return json.load(open(os.path.join(FX, f"{name}.json")))


@pytest.fixture
def provider(monkeypatch):
    def serve(name):
        monkeypatch.setattr(railkit, "_request", lambda url: fx(name))
    return serve


def test_delay_strings():
    d = railkit._delay_min
    assert d("On Time") == 0 and d("16 Min") == 16 and d("00:01") == 1 and d("01:20") == 80 and d("") is None and d(12) == 12


def test_info_route_and_name(provider):
    provider("info")
    r = railkit.get_info("12345")
    assert r["name"] == "SARAIGHAT EXP" and [s["code"] for s in r["stops"]] == ["HWH", "ASN", "GHY"]
    hwh, ghy = r["stops"][0], r["stops"][2]
    assert hwh["sa"] is None and hwh["sd"] == 16 * 60 + 5       # '--' arrival at origin
    assert ghy["sa"] == 1440 + 9 * 60 + 40 and ghy["sd"] is None  # day "2"
    assert [s["seq"] for s in r["stops"]] == [1, 2, 3]


def test_live_skips_intermediate_and_uses_status_not_expected_times(provider, monkeypatch):
    provider("live")
    r = railkit.get_live("12345", "2026-10-17")
    assert [s["code"] for s in r["stops"]] == ["HWH", "ASN", "GHY"]          # 'intermediate' dropped
    by = {s["code"]: s for s in r["stops"]}
    assert by["HWH"]["crossed"] and by["HWH"]["delay"] == 1                   # 16:06 vs 16:05
    assert by["ASN"]["crossed"] and by["ASN"]["delay"] == 20                  # status said 'upcoming' but statusNote: Arrived at ASN
    assert not by["GHY"]["crossed"]
    assert r["status"] == "RUNNING" and r["last"] == {"code": "ASN", "delay": 20, "seq": 2}


def test_live_future_date_makes_no_provider_call(monkeypatch):
    def boom(url): raise AssertionError("must not call the provider")
    monkeypatch.setattr(railkit, "_request", boom)
    r = railkit.get_live("12345", "2999-01-01")
    assert r["status"] == "NOT_STARTED" and r["stops"] == []


def test_live_404_is_no_data(monkeypatch):
    def nf(url): raise railkit.ProviderError("HTTP 404", 404)
    monkeypatch.setattr(railkit, "_request", nf)
    assert railkit.get_live("12345", "2026-10-17")["status"] == "NO_DATA"


def test_history_delays_computed_from_dated_times(provider):
    provider("history")
    r = railkit.get_history("12301", "2026-06-11")
    by = {s["code"]: s for s in r["stops"]}
    assert by["HWH"]["delay"] == 0 and by["ASN"]["delay"] == 16
    assert by["NDLS"]["delay"] == 8 and by["NDLS"]["sa"] == 1440 + 10 * 60 + 5   # next-day arrival, 'DSTN' departure ignored
    assert all(s["crossed"] for s in r["stops"])


def test_very_late_dated_actual_not_mangled_by_day_alignment(provider, monkeypatch):
    raw = [{"stationCode": "AAA", "arrival": {"scheduled": "10:00 11-Jun", "actual": "00:30 12-Jun"}, "departure": {}}]
    assert railkit.normalize_stops(raw, "2026-06-11")[0]["delay"] == 870   # 14.5 h late stays 14.5 h


def test_between_delays_cancelled(provider):
    provider("between")
    assert railkit.get_between("NZM", "BDTS", "2026-12-14") == [{"train_no": "12904", "name": "GOLDEN TEMPLE M"}]
    provider("delays")
    d = railkit.get_delay_stats("12342")
    assert d["runs"] == 92 and d["stations"]["ASN"] == {"arr": None, "dep": 0.6} and d["stations"]["RNG"]["arr"] == 10.2
    provider("cancelled")
    c = railkit.get_cancelled()
    assert c["full"] == ["52451#2026-11-11"] and c["partial"]["11002#2026-11-11"] == {"from": "DR", "to": "CSMT"}


def test_success_false_envelope_raises(monkeypatch):
    class R:
        def read(self): return b'{"success": false, "error": "bad key"}'
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(railkit.urllib.request, "urlopen", lambda *a, **k: R())
    with pytest.raises(railkit.ProviderError, match="bad key"):
        railkit._request("http://x")


def test_url_building_uses_documented_paths_and_date_format(monkeypatch):
    import config
    monkeypatch.setattr(config, "RAILKIT_BASE_URL", "https://api.railkit.in")
    assert railkit._url("live", train="12345", date=railkit._fmt_date("2026-12-14")) == "https://api.railkit.in/api/v1/trains/12345/live/14-12-2026"
    assert railkit._url("between", query={"date": "14-12-2026"}, frm="NDLS", to="BCT") == "https://api.railkit.in/api/v1/trains/between/NDLS/BCT?date=14-12-2026"
    assert railkit._url("history", train="12301", date="13-12-2026").endswith("/api/v1/trains/12301/history/13-12-2026")


def test_local_rate_limiter_blocks_before_the_provider_does(monkeypatch):
    import config
    class R:
        def read(self): return b'{"success": true, "data": []}'
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(railkit.urllib.request, "urlopen", lambda *a, **k: R())
    monkeypatch.setattr(config, "RATE_PER_10MIN", 3)
    monkeypatch.setattr(config, "RATE_MAX_WAIT", 0)
    railkit._win.clear()
    for _ in range(3):
        railkit._request("http://x")
    with pytest.raises(railkit.ProviderError) as e:
        railkit._request("http://x")
    assert e.value.status == 429
    railkit._win.clear()


def _live(monkeypatch, **kw):
    body = {"success": True, "data": {"trainNo": "12345", "statusNote": "Arrived at GHY (GHY)", "currentStationCode": "GHY",
        "lastUpdate": "17-Oct-2026 19:19", "progress": kw.get("progress", {}),
        "timeline": [
          {"type": "stoppage", "status": kw.get("st", "passed"), "stationCode": "HWH",
           "arrival": {"scheduled": "SRC", "actual": "SRC", "delay": ""}, "departure": {"scheduled": "16:05 17-Oct", "actual": "16:06 17-Oct", "delay": "00:01"}},
          {"type": "stoppage", "status": kw.get("st", "passed"), "stationCode": "GHY",
           "arrival": {"scheduled": "09:40 18-Oct", "actual": "09:55 18-Oct", "delay": "00:15"}, "departure": {"scheduled": "DSTN", "actual": "DSTN"}}]}}
    monkeypatch.setattr(railkit, "_request", lambda url: body)
    return railkit.get_live("12345", "2026-10-17")


def test_finished_run_is_arrived_even_if_stop_status_strings_are_unfamiliar(monkeypatch):
    r = _live(monkeypatch, st="some-new-word", progress={"journeyStatus": "completed", "remainingStations": 0})
    assert r["status"] == "ARRIVED" and all(s["crossed"] for s in r["stops"]) and r["last"]["delay"] == 15


def test_progress_percent_and_remaining_also_mark_arrival(monkeypatch):
    assert _live(monkeypatch, st="x", progress={"percent": 100})["status"] == "ARRIVED"
    assert _live(monkeypatch, progress={"journeyStatus": "running", "percent": 40, "remainingStations": 9})["status"] == "ARRIVED"  # final stop passed anyway


def test_provider_last_update_is_parsed_for_freshness(monkeypatch):
    from datetime import date
    r = _live(monkeypatch)
    assert r["updated_abs"] == date(2026, 10, 17).toordinal() * 1440 + 19 * 60 + 19
    assert railkit._parse_update("garbage") is None
