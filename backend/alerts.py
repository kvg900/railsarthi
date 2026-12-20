"""SNS: one topic per journey (email subscription), so each user only gets their own alerts."""
import boto3

import config

_sns = None


def sns():
    global _sns
    if _sns is None:
        _sns = boto3.client("sns")
    return _sns


def ensure_topic(journey_id, email):
    arn = sns().create_topic(Name=f"{config.TOPIC_PREFIX}{journey_id}")["TopicArn"]
    sns().subscribe(TopicArn=arn, Protocol="email", Endpoint=email)  # user must click the confirm link
    return arn


def subscription_status(arn, email):
    r = sns().list_subscriptions_by_topic(TopicArn=arn)
    for s in r.get("Subscriptions", []):
        if s["Endpoint"] == email and s["SubscriptionArn"].startswith("arn:"):
            return "CONFIRMED"
    return "PENDING_CONFIRMATION"


def delete_topic(arn):
    try:
        sns().delete_topic(TopicArn=arn)
    except Exception:
        pass


def send(arn, subject, body):
    sns().publish(TopicArn=arn, Subject=subject[:100], Message=body)


def _leg_line(l):
    stale = f" [live data is {l['data_age_min']} min old]" if l.get("provider_stale") else ""
    return _leg_core(l) + stale


def _leg_core(l):
    p = l["arr"]
    if p["pred"] is None:
        return f"- {l['train_no']} {l['name']} ({l['from']}->{l['to']}): not enough history to predict a delay"
    return (f"- {l['train_no']} {l['name']} ({l['from']}->{l['to']}): scheduled {l['sched_arr']}, "
            f"expected {l['predicted_arrival']} ({p['pred']:+d} min; confidence {p['conf']}, basis {p['basis']})")


def compose(kind, j, ev, alts=None):
    first = ev["legs"][0]["train_no"]
    subject = {"CANCELLED": "RailSarthi: a train on your journey is CANCELLED",
               "BROKEN": f"RailSarthi: your connection will likely be missed ({first})",
               "AT_RISK": f"RailSarthi: connection at risk ({first})",
               "DELAYED": f"RailSarthi: train {first} expected {ev['final_delay']} min late"
               if ev["final_delay"] is not None else f"RailSarthi: train {first} delayed",
               "ALL_CLEAR": f"RailSarthi: all clear for train {first}",
               "REPLAN": "RailSarthi: your journey was updated",
               "COMPLETED": "RailSarthi: you have arrived - alerts stopped"}[kind]
    if kind == "COMPLETED":
        lines = [f"Journey {j['journey_id'][:8]} on {j['date']} is complete.", ""]
        for l in ev["legs"]:
            d = l["arr"]["pred"]
            lines.append(f"- {l['train_no']} {l['name']}: reached {l['to']} at {l['predicted_arrival']}"
                         + (f" ({d:+d} min vs schedule)" if d is not None else ""))
        return subject, "\n".join(lines + ["", "Alerts for this journey have stopped. Thank you for travelling with RailSarthi."])
    lines = [f"Journey {j['journey_id'][:8]} on {j['date']}", ""] + [_leg_line(l) for l in ev["legs"]]
    for c in ev["connections"]:
        pm = f", miss probability {c['miss_probability']}" if c["miss_probability"] is not None else ""
        lines.append(f"- Change at {c['at']}: {c['slack']} min of slack after allowing {c.get('min_transfer', config.MIN_TRANSFER)} min to change{pm} [{c['level']}]")
    if alts and alts.get("alternatives"):
        mt = j.get("min_transfer", config.MIN_TRANSFER)
        first = alts["alternatives"][0]
        head = {"repair": f"Next services you could take from {first['from']} (they leave after you arrive plus {mt} min to change):",
                "replace": "Replacement services (best first):"}.get(alts.get("mode"), "Better options (best first):")
        lines += ["", head]
        for a in alts["alternatives"][:3]:
            sv = f", saves ~{a['saves_min']} min" if a.get("saves_min") else ""
            lines.append(f"{a['rank']}. {a['train_no']} {a['name']} departs {a['dep']}, arrives {a['arr'] or 'unrated'}{sv}")
        if config.APP_URL:
            lines.append(f"Open {config.APP_URL}/#j={j['journey_id']} to switch.")
    elif alts and alts.get("chosen_is_best"):
        lines += ["", "No other train is predicted to beat yours: it is still your best option."]
    lines += ["", "Predictions are estimates from live status and past runs, not guarantees."]
    return subject, "\n".join(lines)
