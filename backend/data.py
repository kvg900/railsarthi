"""Cached provider access. Every provider call in the system goes through here."""
import time

import config
import railkit
import store
from util import add_days


def route(train):
    c = store.cache_get("info", train)
    if c:
        return c["body"]
    r = railkit.get_info(train)
    store.cache_put("info", train, r, config.INFO_TTL)
    return r


def stop(rt, code):
    return next((s for s in rt["stops"] if s["code"] == code), None)


def start_date_for(rt, code, travel_date):
    """Train start date such that it is at `code` on `travel_date` (handles overnight trains)."""
    s = stop(rt, code)
    m = s["sd"] if s["sd"] is not None else s["sa"]
    return add_days(travel_date, -((m or 0) // 1440))


def cancelled():
    """Today's cancellation snapshot (one provider call shared by everyone, cached 15 min)."""
    c = store.cache_get("cancelled", "today")
    if c:
        return c["body"]
    try:
        r = railkit.get_cancelled()
    except railkit.ProviderError:
        # optional lookup: during an outage remember the failure for a minute instead of retrying on every call
        stale = store.cache_get("cancelled", "today", allow_stale=True)
        r = stale["body"] if stale else {"full": [], "partial": {}}
        store.cache_put("cancelled", "today", r, 60)
        return r
    store.cache_put("cancelled", "today", r, config.CANCEL_TTL)
    return r


def _overlay(l, train, start):
    """The cancellation list is authoritative: it overrides whatever the live feed says."""
    c, k = cancelled(), f"{train}#{start}"
    if k in c.get("full", []):
        return {**l, "status": "CANCELLED"}
    if k in c.get("partial", {}):
        return {**l, "partial_cancel": c["partial"][k]}
    return l


def delay_stats(train):
    """Provider's 3-month average delay per station; used only when our own history is too thin."""
    c = store.cache_get("delays", train)
    if c:
        return c["body"]
    ttl = config.DELAYS_TTL
    try:
        r = railkit.get_delay_stats(train)
    except railkit.ProviderError as e:
        r = {"runs": 0, "stations": {}}      # 404 = no completed runs; cache that so we stop asking
        if e.status != 404:
            ttl = 60                          # outage: remember briefly, do not hammer the provider
    store.cache_put("delays", train, r, ttl)
    return r


def live(train, start_date, max_age=None):
    """Fresh live status; falls back to stale cache (flagged) if the provider is down."""
    max_age = config.LIVE_TTL if max_age is None else max_age
    key = f"{train}#{start_date}"
    c = store.cache_get("live", key, allow_stale=True)
    now = time.time()
    if c and max_age > 0 and now - c["fetched_at"] <= max_age:
        return _overlay({**c["body"], "stale": False, "age_sec": int(now - c["fetched_at"])}, train, start_date)
    try:
        l = railkit.get_live(train, start_date)
    except railkit.ProviderError:
        if c:
            return _overlay({**c["body"], "stale": True, "age_sec": int(now - c["fetched_at"])}, train, start_date)
        raise
    store.cache_put("live", key, l, config.LIVE_TTL)
    return _overlay({**l, "stale": False, "age_sec": 0}, train, start_date)


def between(frm, to, travel_date):
    key = f"{frm}#{to}#{travel_date}"
    c = store.cache_get("between", key)
    if c:
        return c["body"]
    r = railkit.get_between(frm, to, travel_date)
    store.cache_put("between", key, r, config.BETWEEN_TTL)
    return r
