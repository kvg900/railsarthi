"""Small helpers: IST time, absolute-minute arithmetic, stats, DynamoDB conversion."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

IST = timezone(timedelta(hours=5, minutes=30))  # India has no DST


def now_ist():
    return datetime.now(IST)


def today_ist():
    return now_ist().date().isoformat()


def add_days(d, n):
    return (date.fromisoformat(d) + timedelta(days=n)).isoformat()


def dow(d):
    return date.fromisoformat(d).weekday()


# "Absolute minutes" = days since year 1 * 1440 + minute of day (IST). Lets us compare
# times of different trains that started on different dates.
def abs_min(d, minutes):
    return date.fromisoformat(d).toordinal() * 1440 + int(minutes)


def now_abs():
    n = now_ist()
    return n.date().toordinal() * 1440 + n.hour * 60 + n.minute


def abs_date(a):
    return date.fromordinal(int(a) // 1440).isoformat()


def fmt_abs(a):
    if a is None:
        return None
    d, m = divmod(int(a), 1440)
    return f"{date.fromordinal(d).isoformat()} {m // 60:02d}:{m % 60:02d}"


def fmt_hm(minutes):
    if minutes is None:
        return None
    return f"{(int(minutes) % 1440) // 60:02d}:{int(minutes) % 60:02d}"


def median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    m = n // 2
    return xs[m] if n % 2 else (xs[m - 1] + xs[m]) / 2


def quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    i = (len(xs) - 1) * q
    lo = int(i)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)


def pmap(fn, items, workers=6):
    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fn, items))


def to_ddb(o):
    if isinstance(o, float):
        return Decimal(str(o))
    if isinstance(o, dict):
        return {k: to_ddb(v) for k, v in o.items() if v is not None}
    if isinstance(o, (list, tuple)):
        return [to_ddb(v) for v in o]
    return o


def from_ddb(o):
    if isinstance(o, Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    if isinstance(o, dict):
        return {k: from_ddb(v) for k, v in o.items()}
    if isinstance(o, list):
        return [from_ddb(v) for v in o]
    return o


def resp(code, body):
    return {"statusCode": code,
            "headers": {"content-type": "application/json"},
            "body": json.dumps(body, default=str)}


def strip_internal(o):
    """Remove raw sample arrays (key 'dist') before returning data to clients."""
    if isinstance(o, dict):
        return {k: strip_internal(v) for k, v in o.items() if k != "dist"}
    if isinstance(o, list):
        return [strip_internal(v) for v in o]
    return o
