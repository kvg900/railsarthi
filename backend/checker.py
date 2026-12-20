"""Every 15 min: evaluate active journeys, decide whether to alert, send via SNS. (dedupe in alert_state)"""
import logging
import time

import alerts
import config
import engine
import store
from predictor import RANK
from util import now_abs

log = logging.getLogger()
log.setLevel(logging.INFO)


def process(j, now=None):
    now = now or now_abs()
    ev = engine.evaluate_journey(j)
    first, last = ev["legs"][0], ev["legs"][-1]
    if now < first["sched_dep_abs"] - config.CHECK_WINDOW_H * 60:
        return "too_early"
    arrived = last["leg_status"] == "ARRIVED" or last["arr"]["basis"] == "actual"
    if arrived or now > last["sched_arr_abs"] + 24 * 60 + (last["arr"]["pred"] or 0):
        j["status"] = "COMPLETED"
        j.pop("active", None)                       # leaves the ActiveIndex: no more checks, polls or alerts
        j["completed_at"] = int(time.time())
        j["cleanup_after"] = j["completed_at"] + config.CLEANUP_AFTER_H * 3600   # nightly job then deletes the SNS topic
        if arrived:
            subj, body = alerts.compose("COMPLETED", j, ev)
            alerts.send(j["topic_arn"], subj, body)
        store.put_journey(j)
        return "completed"
    level, st = ev["overall"], j.get("alert_state") or {}
    prev_rank = RANK.get(st.get("level", "ON_TRACK"), 0)
    sent = "none"
    if RANK[level] == 0:
        if st.get("pending"):
            j["alert_state"] = {k: v for k, v in st.items() if k != "pending"}   # a blip that cleared: forget it
        if prev_rank > 0:
            subj, body = alerts.compose("ALL_CLEAR", j, ev)
            alerts.send(j["topic_arn"], subj, body)
            j["alert_state"], sent = {}, "ALL_CLEAR"
    else:
        pred = ev["final_delay"] if ev["final_delay"] is not None else 0
        worse = RANK[level] > prev_rank
        changed = abs(pred - st.get("pred", 0)) >= config.MATERIAL_CHANGE_MIN
        cooled = time.time() - st.get("sent_at", 0) >= config.COOLDOWN_MIN * 60
        if worse and level != "CANCELLED" and config.CONFIRM_RUNS > 1:
            pend = st.get("pending") or {}
            count = pend["count"] + 1 if pend.get("level") == level else 1
            if count < config.CONFIRM_RUNS:      # patchy feeds: wait for the problem to persist before the first alert
                j["alert_state"] = {**st, "pending": {"level": level, "count": count}}
                store.put_journey(j)
                return "pending"
        if worse or (RANK[level] == prev_rank and changed and cooled):
            alts = engine.find_alternatives(j, ev)
            j["alts"], j["alts_at"], j["alts_overall"] = alts, int(time.time()), level
            if level != "DELAYED" or alts["alternatives"] or config.ALERT_WHEN_CHOSEN_IS_BEST:
                subj, body = alerts.compose(level, j, ev, alts)
                alerts.send(j["topic_arn"], subj, body)
                j["alert_state"] = {"level": level, "pred": pred, "sent_at": int(time.time())}
                sent = level
    store.put_journey(j)
    return sent


def handler(event, ctx):
    stats = {}
    for j in store.active_journeys():
        try:
            r = process(j)
        except Exception:
            log.exception("journey %s failed", j.get("journey_id"))
            r = "error"
        stats[r] = stats.get(r, 0) + 1
    log.info(stats)
    return stats
