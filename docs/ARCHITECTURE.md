# Architecture

## 1. Components

```
                         ┌──────────────────────── AWS ────────────────────────┐
 Browser                 │                                                      │
 (S3/Amplify/local) ───► API Gateway (HTTP API) ──► Lambda: api                 │
                         │                             │  reads/writes          │
                         │                             ▼                        │
                         │   ┌──────────────┐   DynamoDB                        │
 EventBridge             │   │ Observations │  per train/day/station delays      │
  rate(15m) ──► poller ──┼──►│ Journeys     │  watched journeys (+ sparse GSI)   │
  rate(15m) ──► checker ─┼──►│ Meta         │  tracked trains, caches, model,    │
  cron 02:00 IST ─┐      │   └──────────────┘  forecasts, metrics, heartbeats    │
  cron 21:00 IST ─┴► nightly                                                    │
                         │   checker/api ──► SNS (one topic per journey) ──► email
                         │   all Lambdas ──► SSM (RailKit API key)              │
                         └───────────────┬──────────────────────────────────────┘
                                         ▼
                                  RailKit API (external, the only data source)
```

| Lambda | Trigger | Job |
|---|---|---|
| `api` | HTTP API | All user-facing endpoints (see API.md) |
| `poller` | every 15 min | Record live delays of trains in **active journeys** (while running) into Observations |
| `checker` | every 15 min | Evaluate active journeys, send SNS alerts |
| `nightly` | 02:00 IST (`settle`), 21:00 IST (`evening`) | Truth backfill, self-scoring, re-tuning, next-day forecasts |

### RailKit endpoints used (all `GET`, header `x-api-key`, dates `DD-MM-YYYY`)

| Purpose | Endpoint | Notes |
|---|---|---|
| route + schedule | `/api/v1/trains/{no}/info` | cached 7 d |
| live status | `/api/v1/trains/{no}/live/{date}` | v1 (NTES) has per-station actual times; **today back to 5 days only** |
| final truth | `/api/v1/trains/{no}/history/{date}` | **completed** journeys only; use the date the train left its origin |
| find trains | `/api/v1/trains/between/{from}/{to}?date=` | cached 1 h |
| cancellations | `/api/v1/trains/cancelled` | today's snapshot, one call shared by everyone, cached 15 min |
| prior | `/api/v1/trains/{no}/delays` | provider's 3-month average delay per station; fetched only when our own data is thin, cached 24 h |

## 2. Layers (each reads only what the layer below stored)

| Layer | Module | Reads |
|---|---|---|
| L0 provider adapter | `railkit.py` | RailKit |
| L1 cache + storage | `data.py`, `store.py` | L0, DynamoDB |
| L2 history capture | `poller.py`, `nightly.py` | L0 → Observations |
| L3 predictor | `predictor.py` | L1 + live |
| L4 connection engine | `predictor.connection` | L3 |
| L5 alternatives | `engine.find_alternatives` | L3 + L4 + between-stations |
| L6 alerting | `checker.py`, `alerts.py` | L3-L5 |
| L7 forecasting | `forecast.py`, `nightly.py` | Observations |

## 3. Data model

**Observations** (`pk=train`, `sk="<start_date>#<station>"`): `delay` (min, negative = early), `seq`, `sched`,
`source` (`live` or `history`), `observed_at`. One row per train per start date per station. A `history` row (final truth from
the provider) always overwrites a `live` row; a `live` row never overwrites `history`. Rows expire after 400 days (TTL).

**Journeys** (`pk=journey_id`): `email`, `date`, `legs[{train_no, from, to, start_date}]`, `topic_arn`, `alert_state`,
`alts` (last computed alternatives, used by `accept`), `status`. While active it carries `active="Y"`, which puts it in the
sparse GSI `ActiveIndex`, so the checker lists active journeys with one cheap query. It is removed on completion.

**Meta** (`pk`, `sk`):

| pk | sk | Contents |
|---|---|---|
| `TRACKED` | train | trains the system learns about |
| `CACHE#info/live/between` | key | cached provider payloads + expiry |
| `MODEL` | `current` | `alpha`, `alpha_source`, backtest MAE per alpha |
| `FORECAST` | `train#date` | per-station `b` (baseline) and `p` (forecast) |
| `METRIC` | date | forecast accuracy: model vs baseline MAE |
| `HEARTBEAT` | `poller` / `nightly` | last run summary |
| `NORUN` | `train#date` | days the provider has no data for (not retried) |

A "start date" is the date the train left its origin. An overnight train on the 18th boarding at a station on the 19th
has start date the 18th. `data.start_date_for` derives it from the schedule.

## 4. Prediction (`predictor.predict_at`)

Question: how late will train T be at station X?

| Situation | Method | `basis` |
|---|---|---|
| T already passed X | the real delay | `actual` |
| T is running, before X | `current_delay + median(historical change in delay from the current station to X)` over the last 30 days | `live+history` |
| running, < 5 past runs | current delay carried forward, low confidence | `live_only` |
| not started | median delay at X on the same weekday, else any weekday | `history_dow` / `history_only` |
| own data too thin, provider has 3-month averages | running: `current_delay + (avg at X − avg at current station)`; not started: avg at X. Real data, lower confidence (≤ 0.6), no range | `provider_avg` |
| otherwise | `pred = null` | `insufficient_data` |

The change-in-delay formulation matters: a train that is 45 min late at Agra tells you much more than that train's
average lateness, and the history says how trains on this route typically gain or lose time from there.

Output also has `lo`/`hi` (20th and 80th percentile of the sample) and `conf`: `n/(n+8) × 1/(1+spread/60) × basis weight`,
capped at 0.95. It rises with more samples and tighter spread. It is a heuristic, not a calibrated probability.

## 5. Connections (`predictor.connection`)

For a change at X between leg i and leg i+1:

```
allowed_lateness = scheduled_gap + predicted_departure_delay(next train at X) − MIN_TRANSFER   (default 15)
slack            = allowed_lateness − predicted_arrival_delay(leg i)
miss_probability = share of leg i's historical outcomes with delay > allowed_lateness
```

`miss_probability` comes from the real historical sample, never a formula-made number; with fewer than 3 samples it is
`null` and the level falls back to slack (`<0` BROKEN, `<10` AT_RISK). If the next train's own delay is unknown, it is
assumed on time and the response says so (`next_assumed_on_time`).
Levels: `OK`, `AT_RISK` (≥ 0.35), `BROKEN` (≥ 0.65).

### Status shown to the user

The feed's status describes the whole train, which is misleading for someone travelling part of its route (a train that has already
passed your destination is still "running" towards its last stop). RailSarthi therefore reports `leg_status` relative to your own
stretch. A finished run is also detected from RailKit's `progress` block (`journeyStatus`, `remainingStations`, `percent`) in case
per-stop status strings are unfamiliar, and the provider's `lastUpdate` time is surfaced so outdated data is flagged instead of
presented as current.

### Cancellations

RailKit's cancelled-trains list is authoritative and overrides the live feed. A **full** cancellation marks the train
`CANCELLED`. A **partial** cancellation only counts if its segment overlaps *your* leg (compared by route order); if the
segment's stations cannot be located on the route it is assumed to affect you, which is safer than staying silent.

## 6. Alternatives (`engine.find_alternatives`)

| Mode | When | Candidates | Filter |
|---|---|---|---|
| `improve` | no problem, you have not boarded | trains origin → final destination | predicted arrival ≥ 5 min earlier than your plan, with enough data |
| `repair` | a connection is `BROKEN` | trains from the change station → destination departing after your predicted arrival + 15 min | feasible ones; unrated ones listed last |
| `replace` | a leg is `CANCELLED` | trains from that leg's origin → destination | feasible ones |

Candidates skip cancelled trains, trains that already left, and trains you are already using. Sorted by predicted
arrival, then confidence. `chosen_is_best: true` means at least one comparable train was evaluated and none beat yours;
`null` means there was not enough data to say, which is reported honestly rather than as "best".

## 7. How the system updates itself

No code or model file is edited; the *data* and one tuned parameter change every day.

| When | Step | Effect |
|---|---|---|
| every 15 min | `poller` reads live status of trains in active journeys (only while they run) and writes passed-station delays | fresh data for the journeys being watched |
| any search / journey | the train is added to `TRACKED` | new trains start accumulating data automatically |
| every prediction | reads Observations fresh | each new day's data improves the next prediction with no retraining step |
| 02:00 IST `settle` | (1) fetch yesterday's **final** delays from the history endpoint and overwrite live rows with truth | clean ground truth |
| | (2) score the forecasts made for yesterday vs reality, store model vs baseline MAE (`METRIC`) | measurable accuracy, visible at `/model` |
| | (3) catch-up backfill (≤ 40 calls, 14 days) for trains with missing days | new trains get history within days |
| | (4) backtest alpha on the last 21 days and store the winner in `MODEL` | the forecaster re-tunes itself |
| | (5) forecast **today** from yesterday | |
| 21:00 IST `evening` | one live snapshot per tracked train, then forecast **tomorrow** from today's observed run so far | next-day prediction from the current day |

### Next-day forecast (recent history only)

```
forecast[station] = baseline[station] + alpha × anomaly
baseline = median delay at that station over the most recent 30 days, required to have at least 15 runs in that window (else no forecast)
anomaly  = median over stations of (latest day's delay − that station's own baseline)
```

"If today ran 25 minutes worse than usual, tomorrow is probably somewhat worse than usual." `alpha` ∈ {0, .25, .5, .75, 1}
says how much of that carries over. It is **not fixed**: each night `forecast.backtest` replays recent history: for every
(day-1 → day) pair it forecasts day using only data available on day-1, for every candidate alpha, measures mean absolute
error against what really happened, and keeps the best. Until 10 such cases exist it uses the default 0.5 and labels it
`alpha_source: "default"`. Trains that never ran on the target weekday in ≥ 7 days of data are flagged `runs_on_target: false`.

## 8. Caching and resilience

| Data | TTL | If provider is down |
|---|---|---|
| train route (`info`) | 7 days | n/a (rarely changes) |
| live status | 10 min | last cached value, flagged `stale: true` |
| cancelled list | 15 min | last cached snapshot; failures are remembered for 1 min so an outage is not retried on every call |
| provider delay averages | 24 h | treated as absent (falls back to `insufficient_data`) |
| trains between stations | 1 hour | error `PROVIDER_UNAVAILABLE` (never an empty or invented list) |

Provider calls: 8 s timeout, 3 attempts with backoff on 429/5xx. Search and alternatives fetch candidates in parallel threads
(each thread gets its own boto3 resource; they are not thread-safe).

## 9. Quota protection

RailKit plans cap calls per month and per 10 minutes. `railkit._request` enforces both: a sliding-window limiter (default 500/10 min)
and a monthly counter in Meta (`USAGE#<month>`). Background jobs call `railkit.set_background(True)` and stop once only
`USER_RESERVE` calls remain, so interactive searches and alerts still work at the end of the month. Learning does not depend on
polling: each tracked train costs one history call per day.

## 10. Security

API key in SSM SecureString (never in the template or logs). IAM is least-privilege per function; SNS limited to topics
named `rs-*`. API throttled at 10 req/s (burst 20). CORS is `*` by default; set `AllowedOrigin` to your site in
production. Journey IDs are random 128-bit values acting as capability tokens, so anyone with the link can view or stop the
journey; the email is masked in responses.
