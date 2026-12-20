"""End-to-end flows on mocked AWS (moto). The fake provider below is a TEST DOUBLE that plays
RailKit's role; its numbers exist only inside this test."""
import json, threading
import boto3, pytest
from moto import mock_aws

import railkit as railkit_mod
from util import abs_min, add_days, today_ist

TODAY = today_ist()
NOW = abs_min(TODAY, 360)  # pretend it is 06:00 today

ROUTES = {  # train -> (name, [(code, seq, sa, sd)])  minutes since start-day midnight
    "11111": ("Slow Express", [("XXX", 1, None, 420), ("AAA", 2, 480, 485), ("BBB", 3, 540, 545), ("CCC", 4, 720, None)]),
    "22222": ("Fast Mail", [("AAA", 1, None, 540), ("CCC", 2, 660, None)]),
    "33333": ("Late Passenger", [("AAA", 1, None, 600), ("CCC", 2, 780, None)]),
    "44444": ("New Link Express", [("AAA", 1, None, 630), ("CCC", 2, 750, None)]),   # no history stored for this one
    "55555": ("Onward Link", [("BBB", 1, None, 660), ("CCC", 2, 780, None)]),        # second leg of a connection at BBB
}
HIST_DELAYS = {"11111": {"XXX": 0, "AAA": 5, "BBB": 20, "CCC": 45}, "22222": {"AAA": 0, "CCC": 0}, "33333": {"AAA": 0, "CCC": 30}}
HAS_HISTORY = ("11111", "22222", "33333")


def stops_for(train, live=None):
    out = []
    for code, seq, sa, sd in ROUTES[train][1]:
        d = (live or {}).get(code)
        out.append({"code": code, "name": code, "seq": seq, "sa": sa, "sd": sd, "aa": None, "ad": None,
                    "delay": d, "crossed": d is not None})
    return out


class FakeRailKit:
    def __init__(self):  # per-test state (a class attribute would leak between tests)
        self.between_list = ["11111", "22222", "33333"]
        self.cancel = {"full": [], "partial": {}}
        self.delay_stats = {}
        self.updated = {}
        self.live_state = {"11111": ("RUNNING", {"XXX": 45}), "22222": ("NOT_STARTED", {}), "33333": ("NOT_STARTED", {}),
                           "44444": ("NOT_STARTED", {}), "55555": ("NOT_STARTED", {})}

    def get_info(self, t):
        return {"train_no": t, "name": ROUTES[t][0], "stops": stops_for(t)}

    def get_live(self, t, start):
        st, d = self.live_state[t]
        stops = stops_for(t, d)
        done = [s for s in stops if s["crossed"]]
        return {"train_no": t, "start_date": start, "status": st, "stops": stops, "updated_abs": self.updated.get(t),
                "last": {"code": done[-1]["code"], "delay": done[-1]["delay"], "seq": done[-1]["seq"]} if done else None}

    def get_between(self, a, b, d):
        return [{"train_no": t, "name": ROUTES[t][0]} for t in self.between_list]

    def get_cancelled(self):
        return self.cancel

    def get_delay_stats(self, t):
        if t in self.delay_stats:
            return self.delay_stats[t]
        raise railkit_mod.ProviderError("HTTP 404", 404)

    def get_history(self, t, d):
        return {"stops": stops_for(t, HIST_DELAYS.get(t))}


@pytest.fixture
def world(monkeypatch):
    with mock_aws():
        import config, store, alerts, railkit, engine, checker, poller
        store._tl = threading.local()
        store._tracked_seen.clear()
        alerts._sns = None
        ddb = boto3.client("dynamodb")
        ddb.create_table(TableName=config.OBS_TABLE, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "train", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "train", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
        ddb.create_table(TableName=config.META_TABLE, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
        ddb.create_table(TableName=config.JOURNEY_TABLE, BillingMode="PAY_PER_REQUEST",
                         AttributeDefinitions=[{"AttributeName": "journey_id", "AttributeType": "S"}, {"AttributeName": "active", "AttributeType": "S"}, {"AttributeName": "date", "AttributeType": "S"}],
                         KeySchema=[{"AttributeName": "journey_id", "KeyType": "HASH"}],
                         GlobalSecondaryIndexes=[{"IndexName": "ActiveIndex", "KeySchema": [{"AttributeName": "active", "KeyType": "HASH"}, {"AttributeName": "date", "KeyType": "RANGE"}], "Projection": {"ProjectionType": "ALL"}}])
        fake = FakeRailKit()
        for fn in ("get_info", "get_live", "get_between", "get_history", "get_cancelled", "get_delay_stats"):
            monkeypatch.setattr(railkit, fn, getattr(fake, fn))
        monkeypatch.setattr(engine, "now_abs", lambda: NOW)
        monkeypatch.setattr(checker, "now_abs", lambda: NOW)
        monkeypatch.setattr(poller, "now_abs", lambda: NOW)
        sent = []
        monkeypatch.setattr(alerts, "send", lambda arn, s, b: sent.append((s, b)))
        # real history rows for the previous 12 days (written through the real store code)
        for t in HAS_HISTORY:
            for i in range(1, 17):          # 16 days: meets the 15-day forecast rule
                store.put_observations(t, add_days(TODAY, -i), stops_for(t, HIST_DELAYS[t]), "history")
        yield {"fake": fake, "sent": sent}


def call(route, q=None, p=None, body=None):
    import api
    r = api.handler({"routeKey": route, "queryStringParameters": q, "pathParameters": p,
                     "body": json.dumps(body) if body else None}, None)
    return r["statusCode"], (json.loads(r["body"]) if r.get("body") else {})


def new_journey(train="11111", frm="AAA", to="CCC"):
    code, out = call("POST /journeys", body={"email": "a@b.co", "date": TODAY, "legs": [{"train_no": train, "from": frm, "to": to}]})
    assert code == 201, out
    return out["journey_id"]


def test_health_before_poller_is_not_ok(world):
    code, out = call("GET /health")
    assert code == 200 and out["ok"] is False


def test_search_lists_trains_with_predictions(world):
    code, out = call("GET /trains", {"from": "AAA", "to": "CCC", "date": TODAY})
    assert code == 200 and len(out["trains"]) == 3
    t = {r["train_no"]: r for r in out["trains"]}
    assert t["11111"]["status"] == "RUNNING" and t["11111"]["predicted_delay_at_dest"]["pred"] == 90
    assert t["22222"]["status"] == "NOT_STARTED" and t["22222"]["predicted_delay_at_dest"]["basis"] == "history_only"


def test_create_validates_input(world):
    assert call("POST /journeys", body={"email": "bad", "date": TODAY, "legs": []})[0] == 400
    code, out = call("POST /journeys", body={"email": "a@b.co", "date": TODAY, "legs": [{"train_no": "22222", "from": "CCC", "to": "AAA"}]})
    assert code == 422 and out["error"] == "BAD_LEG"


def test_delay_prediction_and_alternatives_only_better(world):
    jid = new_journey()
    code, j = call("GET /journeys/{id}", p={"id": jid})
    assert code == 200 and j["evaluation"]["overall"] == "DELAYED" and j["evaluation"]["final_delay"] == 90
    code, alts = call("GET /journeys/{id}/alternatives", p={"id": jid})
    nos = [a["train_no"] for a in alts["alternatives"]]
    assert nos == ["22222"]          # 33333 arrives at the same time as the chosen train: not better, so excluded
    assert alts["chosen_is_best"] is False and alts["alternatives"][0]["saves_min"] > 5


def test_chosen_is_best_stays_silent_about_alternatives(world):
    jid = new_journey("22222")
    code, alts = call("GET /journeys/{id}/alternatives", p={"id": jid})
    assert alts["chosen_is_best"] is True and alts["alternatives"] == []


def test_checker_alerts_once_then_dedupes_then_all_clear(world, monkeypatch):
    import checker, store, config
    jid = new_journey()
    j = store.get_journey(jid)
    assert checker.process(j, NOW) == "DELAYED" and len(world["sent"]) == 1
    assert "22222" in world["sent"][0][1]                     # alternative included in the email
    assert checker.process(store.get_journey(jid), NOW) == "none" and len(world["sent"]) == 1
    monkeypatch.setattr(config, "LIVE_TTL", 0)                 # bypass the 10-min live cache
    world["fake"].live_state["11111"] = ("RUNNING", {"XXX": -20})  # runs early: 25 min late predicted at CCC, under the 30 min threshold
    assert checker.process(store.get_journey(jid), NOW) == "ALL_CLEAR"


def test_cancellation_triggers_replace_and_accept_switches_train(world, monkeypatch):
    import checker, store, config
    jid = new_journey()
    monkeypatch.setattr(config, "LIVE_TTL", 0)
    world["fake"].live_state["11111"] = ("CANCELLED", {})
    j = store.get_journey(jid)
    assert checker.process(j, NOW) == "CANCELLED"
    code, alts = call("GET /journeys/{id}/alternatives", p={"id": jid})
    assert alts["mode"] == "replace" and alts["alternatives"][0]["train_no"] == "22222"
    code, out = call("POST /journeys/{id}/accept", p={"id": jid}, body={"alts_id": alts["alts_id"], "rank": 1})
    assert code == 200 and out["legs"][0]["train_no"] == "22222"
    assert call("POST /journeys/{id}/accept", p={"id": jid}, body={"alts_id": "stale", "rank": 1})[0] == 409


def test_delete_removes_journey(world):
    jid = new_journey()
    assert call("DELETE /journeys/{id}", p={"id": jid})[0] == 204
    assert call("GET /journeys/{id}", p={"id": jid})[0] == 404


def test_poller_polls_only_active_journey_trains_in_their_window(world):
    import poller, store
    store.track("22222", "search")                      # tracked, but nobody is travelling on it
    out = poller.handler({}, None)
    assert out["calls"] == 0 and call("GET /health")[1]["ok"] is True   # heartbeat still written
    new_journey()                                       # 11111, running (window 05:00-16:00 around the pretend 06:00)
    out = poller.handler({}, None)
    assert out["trains"] == 1 and out["calls"] == 1 and out["errors"] == 0 and out["written"] >= 1
    assert store.get_run("11111", TODAY)["XXX"]["source"] == "live"


def test_poller_skips_trains_outside_their_running_window(world, monkeypatch):
    import poller
    new_journey()
    monkeypatch.setattr(poller, "now_abs", lambda: NOW + 20 * 60)     # 02:00 next day: long after arrival+4h
    assert poller.handler({}, None)["calls"] == 0


def test_nightly_settle_tunes_model_and_forecasts_today(world):
    import nightly, store
    for t in HAS_HISTORY:
        store.track(t, "test")
    out = nightly.settle(TODAY)
    assert out["alpha_source"] == "tuned" and out["forecasts_made"] == 3
    code, fc = call("GET /forecast", {"train": "11111", "date": TODAY})
    assert code == 200 and {r["station"]: r["forecast_delay"] for r in fc["stations"]}["CCC"] == 45
    code, m = call("GET /model")
    assert m["model"]["alpha_source"] == "tuned" and m["tracked_trains"] == 3
    # evening job: tomorrow's forecast from today's observed run
    for t in HAS_HISTORY:
        store.put_observations(t, TODAY, stops_for(t, HIST_DELAYS[t]), "history")
    assert nightly.evening(TODAY)["forecasts_made"] == 3
    assert call("GET /forecast", {"train": "11111", "date": add_days(TODAY, 1)})[0] == 200


def test_provider_down_serves_stale_and_flags_it(world, monkeypatch):
    import railkit, store
    jid = new_journey()
    call("GET /journeys/{id}", p={"id": jid})  # warms the live cache
    def boom(*a, **k): raise railkit.ProviderError("down")
    monkeypatch.setattr(railkit, "get_live", boom)
    import data, config
    monkeypatch.setattr(config, "LIVE_TTL", 0)  # force a refresh attempt
    code, j = call("GET /journeys/{id}", p={"id": jid})
    assert code == 200 and j["evaluation"]["legs"][0]["live"]["stale"] is True


def test_full_cancellation_from_provider_list_overrides_live_feed(world, monkeypatch):
    import config
    jid = new_journey()
    world["fake"].cancel = {"full": [f"11111#{add_days(TODAY, 0)}"], "partial": {}}   # live feed still says RUNNING
    monkeypatch.setattr(config, "CANCEL_TTL", 0)
    import store; store._tl = threading.local()
    from data import cancelled; store.cache_put("cancelled", "today", {"full": [], "partial": {}}, 0)
    code, j = call("GET /journeys/{id}", p={"id": jid})
    assert j["evaluation"]["overall"] == "CANCELLED" and j["evaluation"]["legs"][0]["status"] == "CANCELLED"
    code, out = call("GET /trains", {"from": "AAA", "to": "CCC", "date": TODAY})
    assert {t["train_no"]: t["status"] for t in out["trains"]}["11111"] == "CANCELLED"


def test_partial_cancellation_only_counts_when_it_overlaps_the_leg(world, monkeypatch):
    import store, config
    jid = new_journey()                                                 # leg AAA -> CCC
    monkeypatch.setattr(config, "CANCEL_TTL", 0)
    world["fake"].cancel = {"full": [], "partial": {f"11111#{TODAY}": {"from": "BBB", "to": "CCC"}}}
    store.cache_put("cancelled", "today", {"full": [], "partial": {}}, 0)
    assert call("GET /journeys/{id}", p={"id": jid})[1]["evaluation"]["legs"][0]["status"] == "CANCELLED"
    world["fake"].cancel = {"full": [], "partial": {f"11111#{TODAY}": {"from": "XXX", "to": "XXX"}}}   # before the user boards
    store.cache_put("cancelled", "today", {"full": [], "partial": {}}, 0)
    assert call("GET /journeys/{id}", p={"id": jid})[1]["evaluation"]["legs"][0]["status"] != "CANCELLED"


def test_provider_average_is_used_only_when_own_history_is_thin(world):
    world["fake"].between_list = ["44444"]
    world["fake"].delay_stats["44444"] = {"runs": 50, "stations": {"AAA": {"arr": None, "dep": 0.0}, "CCC": {"arr": 20.0, "dep": None}}}
    code, out = call("GET /trains", {"from": "AAA", "to": "CCC", "date": TODAY})
    p = out["trains"][0]["predicted_delay_at_dest"]
    assert p["basis"] == "provider_avg" and p["pred"] == 20 and p["lo"] is None and 0 < p["conf"] <= 0.6
    # a train WITH enough own history never asks the provider for averages
    world["fake"].between_list = ["22222"]
    world["fake"].delay_stats["22222"] = {"runs": 99, "stations": {"CCC": {"arr": 500.0, "dep": None}}}
    p2 = call("GET /trains", {"from": "AAA", "to": "CCC", "date": add_days(TODAY, 1)})[1]["trains"][0]["predicted_delay_at_dest"]  # new date: bypass the 1-h between-stations cache
    assert p2["basis"] == "history_only" and p2["pred"] == 0


def test_no_history_and_no_provider_stats_stays_insufficient(world):
    world["fake"].between_list = ["44444"]       # delay_stats raises 404 for it
    p = call("GET /trains", {"from": "AAA", "to": "CCC", "date": TODAY})[1]["trains"][0]["predicted_delay_at_dest"]
    assert p["pred"] is None and p["basis"] == "insufficient_data"


def test_backfill_does_not_write_off_a_day_that_is_still_completing(world, monkeypatch):
    import nightly, store, railkit
    def nf(t, d): raise railkit.ProviderError("HTTP 404", 404)
    monkeypatch.setattr(railkit, "get_history", nf)
    nightly.backfill_train("44444", add_days(TODAY, -1), 6, 20)
    assert store.meta_get("NORUN", f"44444#{add_days(TODAY, -1)}") is None      # yesterday: may still be completing
    assert store.meta_get("NORUN", f"44444#{add_days(TODAY, -6)}") is not None  # old enough: stop retrying


def test_usage_counter_and_background_budget_reserve(world, monkeypatch):
    import config, railkit, store
    class R:
        def read(self): return b'{"success": true, "data": []}'
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(railkit.urllib.request, "urlopen", lambda *a, **k: R())
    monkeypatch.setattr(config, "USAGE_TRACKING", True)
    monkeypatch.setattr(config, "MONTHLY_BUDGET", 10)
    monkeypatch.setattr(config, "USER_RESERVE", 4)
    railkit.set_background(True)
    try:
        for _ in range(6):
            railkit._request("http://x")                 # calls 1-6: allowed (limit for background = 10 - 4)
        import pytest
        with pytest.raises(railkit.ProviderError, match="reserved"):
            railkit._request("http://x")                 # 7th background call refused
        railkit.set_background(False)
        railkit._request("http://x")                     # an interactive user can still use the reserve
    finally:
        railkit.set_background(False)
    assert store.usage_get()["provider_calls"] >= 8
    assert call("GET /health")[1]["usage"]["budget"] == 10


# ---------------- leg-relative status, ranking, freshness ----------------
def search(frm="AAA", to="CCC", date=None, **extra):
    return call("GET /trains", {"from": frm, "to": to, "date": date or TODAY, **extra})[1]


def test_status_is_relative_to_the_travellers_stretch_not_the_whole_train(world, monkeypatch):
    import config
    monkeypatch.setattr(config, "LIVE_TTL", 0)          # always re-read the (fake) live feed
    world["fake"].between_list = ["11111"]
    live = world["fake"].live_state
    live["11111"] = ("RUNNING", {"XXX": 45})                                    # has not reached AAA yet
    assert search()["trains"][0]["leg_status"] == "YET_TO_ARRIVE"
    live["11111"] = ("RUNNING", {"XXX": 45, "AAA": 48})                         # left AAA, heading to CCC
    assert search(date=add_days(TODAY, 0))["trains"][0]["leg_status"] == "EN_ROUTE"
    # the bug: train still RUNNING overall, but it has already passed the traveller's destination BBB
    live["11111"] = ("RUNNING", {"XXX": 45, "AAA": 48, "BBB": 50})
    row = search(frm="AAA", to="BBB")["trains"][0]
    assert row["status"] == "RUNNING" and row["leg_status"] == "ARRIVED"


def test_ranking_most_to_least_preferred_by_expected_delay(world):
    out = search(date=add_days(TODAY, 1))["trains"]            # tomorrow: predictions come from history
    assert [r["train_no"] for r in out] == ["22222", "33333", "11111"]            # 0, 30, 90 min expected
    assert [r["preferred_rank"] for r in out] == [1, 2, 3] and all(r["boardable"] for r in out)
    assert search(date=add_days(TODAY, 1), sort="departure")["trains"][0]["train_no"] == "11111"   # departs first


def test_trains_you_can_no_longer_take_go_last_and_get_no_rank(world):
    world["fake"].live_state["22222"] = ("RUNNING", {"AAA": 2, "CCC": 3})        # best train has already arrived
    world["fake"].live_state["33333"] = ("CANCELLED", {})
    rows = search()["trains"]
    by = {r["train_no"]: r for r in rows}
    assert rows[0]["train_no"] == "11111" and rows[0]["preferred_rank"] == 1       # only boardable one
    assert by["22222"]["leg_status"] == "ARRIVED" and by["22222"]["boardable"] is False and by["22222"]["preferred_rank"] is None
    assert [r["train_no"] for r in rows][-1] == "33333"                            # cancelled is last


def test_stale_provider_data_is_flagged_not_presented_as_current(world, monkeypatch):
    import config
    monkeypatch.setattr(config, "LIVE_TTL", 0)
    world["fake"].between_list = ["11111"]
    assert search()["trains"][0]["data_stale"] is False
    world["fake"].updated["11111"] = NOW - 90                                      # provider last updated 90 min ago
    row = search(frm="AAA", to="CCC")["trains"][0]
    assert row["data_stale"] is True and row["data_age_min"] == 90


# ---------------- subscription stops by itself on arrival ----------------
def test_journey_completes_sends_final_email_and_stops(world, monkeypatch):
    import checker, store, config, poller
    jid = new_journey()
    monkeypatch.setattr(config, "LIVE_TTL", 0)
    world["fake"].live_state["11111"] = ("RUNNING", {"XXX": 45, "AAA": 48, "BBB": 50, "CCC": 52})   # reached CCC
    assert checker.process(store.get_journey(jid), NOW) == "completed"
    j = store.get_journey(jid)
    assert j["status"] == "COMPLETED" and "active" not in j and j["cleanup_after"] > j["completed_at"]
    assert "arrived" in world["sent"][-1][0] and "have stopped" in world["sent"][-1][1].lower()
    assert jid not in [x["journey_id"] for x in store.active_journeys()]               # no more checks
    assert poller.targets() == []                                                      # no more polling
    code, alts = call("GET /journeys/{id}/alternatives", p={"id": jid})
    assert alts["overall"] == "COMPLETED" and alts["alternatives"] == []
    assert call("GET /journeys/{id}", p={"id": jid})[0] == 200


def test_nightly_deletes_the_sns_topic_of_finished_journeys(world, monkeypatch):
    import checker, store, config, nightly, boto3
    jid = new_journey()
    monkeypatch.setattr(config, "LIVE_TTL", 0)
    world["fake"].live_state["11111"] = ("RUNNING", {"XXX": 45, "AAA": 48, "BBB": 50, "CCC": 52})
    checker.process(store.get_journey(jid), NOW)
    assert nightly.settle(TODAY)["topics_cleaned"] == 0                                 # too soon: 24 h grace
    j = store.get_journey(jid); j["cleanup_after"] = 1; store.put_journey(j)
    assert len(boto3.client("sns").list_topics()["Topics"]) == 1
    assert nightly.settle(TODAY)["topics_cleaned"] == 1
    assert boto3.client("sns").list_topics()["Topics"] == []
    assert store.get_journey(jid)["topic_deleted"] is True and call("GET /journeys/{id}", p={"id": jid})[0] == 200


def test_alternatives_are_reused_for_a_few_minutes_to_save_quota(world):
    jid = new_journey()
    first = call("GET /journeys/{id}/alternatives", p={"id": jid})[1]
    second = call("GET /journeys/{id}/alternatives", p={"id": jid})[1]
    assert not first.get("cached") and second["cached"] is True and second["alts_id"] == first["alts_id"]
    assert not call("GET /journeys/{id}/alternatives", {"refresh": "1"}, {"id": jid})[1].get("cached")


def test_forecast_is_computed_on_demand_when_none_is_stored_and_needs_no_provider_calls(world, monkeypatch):
    import railkit
    def boom(*a, **k): raise AssertionError("forecast must not call the provider for history")
    monkeypatch.setattr(railkit, "get_history", boom)
    tomorrow = add_days(TODAY, 1)
    code, out = call("GET /forecast", {"train": "11111", "date": tomorrow})        # nightly jobs never ran: nothing stored
    assert code == 200 and out["source"] == "computed_now" and out["based_on"] == add_days(TODAY, -1)
    assert {r["station"]: r["forecast_delay"] for r in out["stations"]}["CCC"] == 45     # typical delay at CCC (alpha default 0.5, no anomaly)
    assert [r["station"] for r in out["stations"]] == ["XXX", "AAA", "BBB", "CCC"]       # in route order
    code, out = call("GET /forecast", {"train": "44444", "date": tomorrow})             # train with no stored runs
    assert code == 404 and out["error"] == "NO_FORECAST"


def test_origin_station_is_flagged_for_correct_wording(world):
    world["fake"].between_list = ["22222"]                      # AAA is the origin of 22222
    assert search(date=add_days(TODAY, 1))["trains"][0]["from_is_origin"] is True
    jid = new_journey("22222")
    assert call("GET /journeys/{id}", p={"id": jid})[1]["evaluation"]["legs"][0]["from_is_origin"] is True


# ---------------- predicted arrival + sort ----------------
def test_search_returns_predicted_arrival_and_can_sort_by_it(world):
    tomorrow = add_days(TODAY, 1)
    rows = {r["train_no"]: r for r in search(date=tomorrow)["trains"]}
    assert rows["22222"]["predicted_arrival"] == f"{tomorrow} 11:00"                 # scheduled 11:00 + 0 min
    assert rows["33333"]["predicted_arrival"] == f"{tomorrow} 13:30"                 # 13:00 + 30
    assert rows["11111"]["predicted_arrival"] == f"{tomorrow} 13:30" and rows["11111"]["sched_arr_full"] == f"{tomorrow} 12:00"
    by_arrival = [r["train_no"] for r in search(date=tomorrow, sort="arrival")["trains"]]
    assert by_arrival == ["22222", "11111", "33333"]                                 # tie at 13:30 broken by earlier departure
    assert search(date=tomorrow, sort="bogus")["sort"] == "delay"                    # unknown sort falls back safely


# ---------------- change time the traveller needs ----------------
def two_leg(mt):
    code, out = call("POST /journeys", body={"email": "a@b.co", "date": TODAY, "min_transfer": mt,
        "legs": [{"train_no": "11111", "from": "AAA", "to": "BBB"}, {"train_no": "55555", "from": "BBB", "to": "CCC"}]})
    assert code == 201, out
    return out["journey_id"]


def test_connection_slack_depends_on_the_change_time_the_user_needs(world):
    short = call("GET /journeys/{id}", p={"id": two_leg(15)})[1]
    c = short["evaluation"]["connections"][0]
    assert short["min_transfer"] == 15 and c["min_transfer"] == 15 and c["slack"] == 40 and c["level"] == "OK"   # 120 gap - 15 - 65 late
    long = call("GET /journeys/{id}", p={"id": two_leg(90)})[1]["evaluation"]["connections"][0]
    assert long["slack"] == -35 and long["level"] == "BROKEN" and long["miss_probability"] == 1.0                # same trains, slower change
    assert call("POST /journeys", body={"email": "a@b.co", "date": TODAY, "min_transfer": 3, "legs": [{"train_no": "11111", "from": "AAA", "to": "CCC"}]})[0] == 400


def test_broken_connection_email_offers_the_next_services(world, monkeypatch):
    import checker, store, engine
    jid = two_leg(90)
    fake_alts = {"mode": "repair", "chosen_is_best": None, "alts_id": "z", "alternatives": [
        {"rank": 1, "train_no": "66666", "name": "Next Service", "from": "BBB", "to": "CCC", "dep": f"{TODAY} 13:05", "arr": f"{TODAY} 14:00", "conf": 0.7}]}
    monkeypatch.setattr(engine, "find_alternatives", lambda j, ev: fake_alts)
    assert checker.process(store.get_journey(jid), NOW) == "BROKEN"
    body = world["sent"][-1][1]
    assert "Next services you could take from BBB" in body and "66666 Next Service" in body and "allowing 90 min to change" in body


# ---------------- alert debounce for patchy feeds ----------------
def test_debounce_waits_for_the_problem_to_persist(world, monkeypatch):
    import checker, store, config
    monkeypatch.setattr(config, "CONFIRM_RUNS", 2)
    jid = new_journey()                                                  # delayed 90 min => DELAYED
    assert checker.process(store.get_journey(jid), NOW) == "pending" and world["sent"] == []
    assert checker.process(store.get_journey(jid), NOW) == "DELAYED" and len(world["sent"]) == 1


def test_debounce_forgets_a_blip_that_clears(world, monkeypatch):
    import checker, store, config
    monkeypatch.setattr(config, "CONFIRM_RUNS", 2)
    monkeypatch.setattr(config, "LIVE_TTL", 0)
    jid = new_journey()
    assert checker.process(store.get_journey(jid), NOW) == "pending"
    world["fake"].live_state["11111"] = ("RUNNING", {"XXX": -20})        # recovers
    assert checker.process(store.get_journey(jid), NOW) == "none"
    world["fake"].live_state["11111"] = ("RUNNING", {"XXX": 45})         # blips again: counting restarts, still no alert
    assert checker.process(store.get_journey(jid), NOW) == "pending" and world["sent"] == []


def test_forecast_refuses_with_a_clear_reason_when_history_is_short(world):
    import store
    for i in range(1, 11):                                               # only 10 days for this train
        store.put_observations("44444", add_days(TODAY, -i), stops_for("44444", {"AAA": 0, "CCC": 5}), "history")
    code, out = call("GET /forecast", {"train": "44444", "date": add_days(TODAY, 1)})
    assert code == 404 and "at least 15" in out["message"] and "10 for this train" in out["message"]
