"""DynamoDB access. Three tables:
  Observations  pk=train  sk="<start_date>#<station>"      one row per train/day/station
  Journeys      pk=journey_id   (sparse GSI ActiveIndex on attribute `active`)
  Meta          pk,sk          TRACKED / CACHE#* / MODEL / FORECAST / METRIC / HEARTBEAT / NORUN
"""
import json
import threading
import time

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import config
from util import from_ddb, to_ddb

_tl = threading.local()   # boto3 resources are not thread-safe -> one per thread
_tracked_seen = set()


def _t(name):
    if not hasattr(_tl, "res"):
        _tl.res = boto3.session.Session().resource("dynamodb")
        _tl.tabs = {}
    if name not in _tl.tabs:
        _tl.tabs[name] = _tl.res.Table(name)
    return _tl.tabs[name]


def _query(table, cond, **kw):
    items, start = [], None
    while True:
        r = table.query(KeyConditionExpression=cond, **({"ExclusiveStartKey": start} if start else {}), **kw)
        items += r["Items"]
        start = r.get("LastEvaluatedKey")
        if not start:
            return [from_ddb(i) for i in items]


# ---------------- observations ----------------
def get_run(train, start_date):
    out = {}
    for it in _query(_t(config.OBS_TABLE), Key("train").eq(train) & Key("sk").begins_with(f"{start_date}#")):
        out[it["code"]] = {"delay": it["delay"], "seq": it["seq"], "source": it["source"]}
    return out


def get_runs(train, d0, d1):
    runs = {}
    for it in _query(_t(config.OBS_TABLE), Key("train").eq(train) & Key("sk").between(f"{d0}#", f"{d1}#~")):
        runs.setdefault(it["start_date"], {})[it["code"]] = {"delay": it["delay"], "seq": it["seq"]}
    return runs


def put_observations(train, start_date, stops, source):
    """Write passed stations. Truth (history) always wins over live; unchanged rows are skipped."""
    existing = get_run(train, start_date)
    now = int(time.time())
    n = 0
    for s in stops:
        if not s.get("crossed") or s.get("delay") is None:
            continue
        old = existing.get(s["code"])
        if old and old["source"] == "history" and source == "live":
            continue
        if old and old["source"] == source and old["delay"] == s["delay"]:
            continue
        _t(config.OBS_TABLE).put_item(Item=to_ddb({
            "train": train, "sk": f"{start_date}#{s['code']}", "start_date": start_date,
            "code": s["code"], "seq": s["seq"], "delay": s["delay"],
            "sched": s["sa"] if s["sa"] is not None else s["sd"],
            "source": source, "observed_at": now, "ttl": now + 400 * 86400}))
        n += 1
    return n


# ---------------- meta ----------------
def meta_get(pk, sk):
    it = _t(config.META_TABLE).get_item(Key={"pk": pk, "sk": sk}).get("Item")
    return from_ddb(it) if it else None


def meta_put(pk, sk, data=None, ttl_days=None):
    item = {"pk": pk, "sk": sk, **(data or {})}
    if ttl_days:
        item["ttl"] = int(time.time()) + ttl_days * 86400
    _t(config.META_TABLE).put_item(Item=to_ddb(item))


def meta_list(pk):
    return _query(_t(config.META_TABLE), Key("pk").eq(pk))


def tracked_trains():
    return sorted(i["sk"] for i in meta_list("TRACKED"))


def track(train, reason):
    if train in _tracked_seen:
        return
    try:
        _t(config.META_TABLE).put_item(
            Item={"pk": "TRACKED", "sk": train, "added_at": int(time.time()), "reason": reason},
            ConditionExpression="attribute_not_exists(pk)")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
    _tracked_seen.add(train)


def cache_get(kind, key, allow_stale=False):
    it = meta_get(f"CACHE#{kind}", key)
    if not it:
        return None
    fresh = it["expires"] >= time.time()
    if not fresh and not allow_stale:
        return None
    return {"body": json.loads(it["body"]), "fetched_at": it["fetched_at"], "fresh": fresh}


def cache_put(kind, key, obj, ttl_s):
    now = int(time.time())
    _t(config.META_TABLE).put_item(Item={
        "pk": f"CACHE#{kind}", "sk": key, "body": json.dumps(obj), "fetched_at": now,
        "expires": now + ttl_s, "ttl": now + max(ttl_s, 86400)})


# ---------------- journeys ----------------
def put_journey(j):
    _t(config.JOURNEY_TABLE).put_item(Item=to_ddb(j))


def get_journey(jid):
    it = _t(config.JOURNEY_TABLE).get_item(Key={"journey_id": jid}).get("Item")
    return from_ddb(it) if it else None


def delete_journey(jid):
    _t(config.JOURNEY_TABLE).delete_item(Key={"journey_id": jid})


def active_journeys():
    return _query(_t(config.JOURNEY_TABLE), Key("active").eq("Y"), IndexName="ActiveIndex")


# ---------------- provider usage counter ----------------
def _month():
    from util import now_ist
    return now_ist().strftime("%Y-%m")


def usage_incr():
    """Atomically count one provider call for this month; returns the new total."""
    r = _t(config.META_TABLE).update_item(
        Key={"pk": "USAGE", "sk": _month()}, UpdateExpression="ADD n :one SET #t = :ttl",
        ExpressionAttributeNames={"#t": "ttl"},
        ExpressionAttributeValues={":one": 1, ":ttl": int(time.time()) + 90 * 86400}, ReturnValues="UPDATED_NEW")
    return int(r["Attributes"]["n"])


def usage_get():
    it = meta_get("USAGE", _month())
    return {"month": _month(), "provider_calls": (it or {}).get("n", 0), "budget": config.MONTHLY_BUDGET}


def completed_for_cleanup(now):
    """Finished journeys whose SNS topic is due for deletion (small table, so a filtered scan is fine)."""
    from boto3.dynamodb.conditions import Attr
    t, items, kw = _t(config.JOURNEY_TABLE), [], {}
    while True:
        r = t.scan(FilterExpression=Attr("status").eq("COMPLETED") & Attr("topic_arn").exists()
                   & Attr("cleanup_after").lt(now), **kw)
        items += r["Items"]
        if "LastEvaluatedKey" not in r:
            return [from_ddb(i) for i in items]
        kw = {"ExclusiveStartKey": r["LastEvaluatedKey"]}
