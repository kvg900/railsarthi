# API reference and workflows

Base URL: the `ApiUrl` stack output (`https://<id>.execute-api.ap-south-1.amazonaws.com`). JSON in, JSON out. No auth
(journey IDs are the access key). Response bodies below show **shapes**, not real data. Times are IST.

Errors are always `{"error": "<CODE>", "message": "..."}`.

| HTTP | `error` | Meaning |
|---|---|---|
| 400 | `BAD_REQUEST` | invalid station code, date, email, train number, or legs |
| 404 | `NOT_FOUND`, `NO_FORECAST`, `NO_SUCH_RANK` | unknown journey / nothing stored yet |
| 409 | `STALE_ALTERNATIVES` | alternatives changed since you fetched them |
| 422 | `LEGS_NOT_CHAINED`, `BAD_LEG`, `NEGATIVE_BUFFER`, `TRAIN_LOOKUP_FAILED` | request is well-formed but impossible |
| 503 | `PROVIDER_UNAVAILABLE` | RailKit down and nothing cached |

---

## GET /health
Is the learning pipeline alive?

**Workflow**: read `HEARTBEAT/poller` and `HEARTBEAT/nightly` from Meta → `ok` is true if the poller ran within 45 min.
```json
{"ok": true, "poller_age_sec": 312, "poller": {"trains": 40, "calls": 40, "written": 17, "errors": 1},
 "nightly": {"phase": "settle", "alpha": 0.5, "forecasts_made": 38},
 "usage": {"month": "2026-12", "provider_calls": 1840, "budget": 20000}, "now_ist": "..."}
```

## GET /trains?from=NDLS&to=CNB&date=2026-12-18&sort=delay
Trains between two stations with live status and a predicted delay at the destination.

**Workflow**
1. Validate `from`/`to` (2-6 letters/digits) and `date`.
2. `data.between` → provider "between stations" (cached 1 h).
3. For up to 25 trains **in parallel**:
   1. `data.route(train)` (provider `info`, cached 7 d). Drop the train if it does not run `from → to` in that order.
   2. `start_date_for` → the date the train left its origin (handles overnight trains).
   3. `data.live` (cached 10 min; stale cache if provider fails, flagged).
   4. `store.get_runs` → last 30 days from Observations.
   5. `predict_at(... destination)` → predicted delay.
   6. `store.track(train)` → the poller will now record it (this is how the system learns new trains).
4. Rank (see below), return.

```json
{"from":"NDLS","to":"CNB","date":"2026-12-18","trains":[
 {"train_no":"12345","name":"...","start_date":"2026-12-18","sched_dep":"16:55","sched_arr":"21:50",
  "status":"RUNNING","current_delay":25,"last_station":"AGC","stale":false,
  "predicted_delay_at_dest":{"pred":40,"lo":28,"hi":55,"conf":0.71,"basis":"live+history","n":11}}]}
```
**Ranking.** `sort=delay` (default; `preferred` is an alias), `sort=arrival` or `sort=departure`. Boardable trains with an estimate come first, lowest expected delay at the destination first
(ties: higher confidence, then earlier departure); with `sort=arrival` the first group is ordered by predicted arrival instead; then boardable trains with no estimate; then trains you can no longer take.
`preferred_rank` is 1, 2, 3... for the first group and `null` otherwise; `boardable` is false for the last group. `sort=departure` orders purely by time. Each row also has `sched_arr_full` and `predicted_arrival` (`YYYY-MM-DD HH:MM`, scheduled arrival plus expected delay; null when there is no estimate).

**`leg_status` is relative to your own stretch `from → to`**, not the whole train: `YET_TO_ARRIVE` (has not reached `from`, so boardable),
`EN_ROUTE` (left `from`, not yet at `to`), `ARRIVED` (has reached `to`, even if it is still running further on), `CANCELLED`, `NO_DATA`.
`status` is the provider-level status of the whole train.

**Freshness.** `provider_update` is RailKit's own last-update time; `data_age_min` how old that is; `data_stale` is true if a running
train's data is older than 30 minutes or we had to serve a cached copy because the provider was down. `truncated` is the number of
trains not evaluated before the 22 s time limit (search again, as cached results make the rerun fast).

`status`: `RUNNING | NOT_STARTED | ARRIVED | CANCELLED | NO_DATA` (`CANCELLED` comes from RailKit's cancelled list, which overrides the live feed).
`basis`: `actual`, `live+history`, `live_only`, `history_dow`, `history_only`, `provider_avg` (RailKit's 3-month averages, used only when our
own history is thin), or `insufficient_data` (`pred: null`). Dates beyond today have no live feed, so those trains show `NOT_STARTED`.

## POST /journeys
Start watching. One leg = single train; 2-4 legs = connections. Optional `min_transfer` (5-90 minutes, default 15) is how long *you* need to change trains; it is used for every connection, for the miss probability and for the next-services search.

```json
{"email":"you@example.com","date":"2026-12-18",
 "legs":[{"train_no":"12345","from":"NDLS","to":"CNB"},{"train_no":"54321","from":"CNB","to":"LKO"}]}
```
**Workflow**
1. Validate email, date (yesterday … +120 days), 1-4 legs, 5-digit trains.
2. Per leg: check `leg.from == previous.to` (else 422 `LEGS_NOT_CHAINED`); load the train's route; both stations must exist with `from` before `to` (else 422 `BAD_LEG`).
3. Compute each leg's start date; for legs 2+ choose the start date whose departure is after the previous leg's scheduled arrival (else 422 `NEGATIVE_BUFFER`).
4. `alerts.ensure_topic`: create SNS topic `rs-<journey_id>` and subscribe the email (AWS sends a confirmation email).
5. Write the journey (`active="Y"`, TTL 150 days); `track` every train.
6. Evaluate once and return it (if the provider is down, `evaluation: null`).

→ `201 {"journey_id":"<32 hex>","sns":"PENDING_CONFIRMATION","legs":[...],"evaluation":{...},"message":"Check your inbox..."}`

**The user must click the SNS confirmation link before any alert is delivered.**

## GET /journeys/{id}
Current status and predictions. Re-evaluates live on every call.

**Workflow**: load journey → if SNS not yet confirmed, ask SNS (`ListSubscriptionsByTopic`) and persist `sns_confirmed` once true →
`evaluate_journey` → return.

`evaluate_journey` per leg: route → live (cached) → history → `predict_at` for boarding and arrival stations. Per connection: `connection()`.
Overall level = worst of: `CANCELLED` > `BROKEN` > `AT_RISK` > `DELAYED` (a leg predicted ≥ 30 min late) > `ON_TRACK` (`UNKNOWN` if nothing is predictable).
```json
{"journey_id":"...","status":"ACTIVE","date":"2026-12-18","email":"y***@example.com","sns":"CONFIRMED",
 "last_alert":{"level":"DELAYED","pred":90,"sent_at":1766000000},
 "evaluation":{"overall":"DELAYED","final_delay":90,"predicted_final_arrival":"2026-12-18 23:20",
  "legs":[{"train_no":"12345","name":"...","from":"NDLS","to":"CNB","status":"RUNNING",
           "sched_arr":"2026-12-18 21:50","predicted_arrival":"2026-12-18 23:20",
           "live":{"last_station":"AGC","delay":45,"age_sec":120,"stale":false},
           "dep":{"pred":5,"basis":"live+history"},
           "arr":{"pred":90,"lo":80,"hi":100,"conf":0.7,"n":12,"basis":"live+history"}}],
  "connections":[{"at":"CNB","next_train":"54321","slack":-30,"miss_probability":0.8,"level":"BROKEN","next_assumed_on_time":false}]}}
```

## GET /journeys/{id}/alternatives
Ranked better options (see ARCHITECTURE §6 for modes).

**Workflow**: evaluate → `find_alternatives`:
1. Choose mode: `replace` (a leg cancelled) → `repair` (a connection BROKEN) → `improve` (otherwise, only if you have not passed your boarding station).
2. Compute the earliest feasible departure (now + 30 min boarding buffer, or predicted arrival + 15 min transfer).
3. `between` + parallel per-candidate: route, live, history, predicted departure/arrival. Skip cancelled, already-left, and your own trains.
4. `improve`: keep only candidates arriving ≥ 5 min earlier than your plan. Sort by predicted arrival, then confidence. Top 5.
5. Save the result (with an `alts_id` fingerprint) on the journey so `accept` can apply it. A result younger than 10 minutes is reused
   (`"cached": true`, saving provider calls); add `?refresh=1` to recompute. A completed journey returns `overall: "COMPLETED"` and no alternatives.
```json
{"overall":"DELAYED","mode":"improve","chosen_is_best":false,"baseline_arrival":"2026-12-18 23:20","alts_id":"a1b2c3d4e5",
 "alternatives":[{"rank":1,"kind":"improve","train_no":"22222","name":"...","from":"NDLS","to":"CNB",
   "dep":"2026-12-18 18:05","arr":"2026-12-18 21:10","saves_min":130,"conf":0.74,"basis":"history_only","n":12,
   "unrated":false,"replace_from_leg":0,"legs":[{"train_no":"22222","from":"NDLS","to":"CNB","start_date":"2026-12-18"}]}]}
```
`chosen_is_best: true` → nothing beats your train (show nothing). `null` → not enough data to compare; `note` explains.

## POST /journeys/{id}/accept
Switch to an alternative. Body: `{"alts_id":"a1b2c3d4e5","rank":1}`.

**Workflow**: check `alts_id` matches the stored set (else 409) → find rank (else 404) → replace `legs[replace_from_leg:]`
with the alternative's legs → clear alert state → track new trains → evaluate → publish a `REPLAN` email → return.
→ `200 {"status":"REPLANNED","legs":[...],"evaluation":{...}}`

## DELETE /journeys/{id}
Stop watching. **Workflow**: delete the SNS topic (which also drops the subscription) → delete the journey row. → `204`.

## GET /forecast?train=12345&date=2026-12-19
Baseline = median delay per station over the **most recent 30 days**, and only when the train has at least **15 past runs** in that window; otherwise 404 `NO_FORECAST` with the reason. The response reports `history_days`, `window_days`, `min_history_days` and per-station `runs_used`.
Forecast of delay at every station. If the overnight job stored one for that date it is returned (`source: "stored"`); otherwise it is **computed on the spot** from the runs already in our database (`source: "computed_now"`, no RailKit calls) using the latest day we hold (`based_on`). `date` defaults to tomorrow.

**Workflow**: read `FORECAST/<train>#<date>` from Meta → join station names from the cached route.
```json
{"train_no":"12345","date":"2026-12-19","alpha":0.5,"anomaly_min":18.0,"anomaly_stations":9,"runs_on_target":true,
 "generated_at":"...","stations":[{"station":"AGC","name":"...","baseline_delay":10,"forecast_delay":19}]}
```
`baseline_delay` = typical for that weekday; `forecast_delay` = baseline shifted by `alpha × anomaly` (how much worse today was).
404 `NO_FORECAST` only when we hold too few past runs of that train.

## GET /model
What the system has learned. **Workflow**: read `MODEL/current`, the last 14 `METRIC` rows, count of tracked trains.
```json
{"model":{"alpha":0.75,"alpha_source":"tuned","backtest_cases":64,"mae_by_alpha":{"0.0":22.5,"0.5":20.1},"updated_at":"..."},
 "recent_metrics":[{"sk":"2026-12-16","mae_model":14.2,"mae_baseline":17.9,"trains":31}],"tracked_trains":40}
```
`mae_model < mae_baseline` means yesterday's day-to-day adjustment beat plain weekday averages.

---

## Internal flows (no HTTP)

### poller (every 15 min)
(`POLL_ALL_TRACKED=true` restores polling every tracked train, at ~96 calls/train/day.)
trains in active journeys (each leg's own start date), only within [departure − 2 h, arrival + 4 h] → skip trains already `ARRIVED` in cache →
`data.live(max_age=0)` (refreshes the shared cache) → if running/arrived, write passed-station delays (only new or changed rows;
never over `history` rows) → write `HEARTBEAT/poller`.

### Subscription ends automatically on arrival
When the checker sees the destination of the last leg reached (`leg_status = ARRIVED`), it sends one "you have arrived, alerts stopped"
email, marks the journey `COMPLETED` and removes it from the active index, so it is no longer checked, polled or alerted. The nightly job
deletes its SNS topic 24 hours later (which removes the email subscription).

### checker (every 15 min)
For each journey in `ActiveIndex`: skip if departure is > 36 h away → evaluate → mark `COMPLETED` once the last leg has arrived →
classify. Send when the level is **worse than last alert**, or the same level and the predicted delay moved ≥ 20 min after a
30 min cooldown. Before sending, compute alternatives and attach the top 3 (or "still your best option"). If it returns to
`ON_TRACK` after an alert, send `ALL_CLEAR`. Alert state lives in `journey.alert_state` (that is the dedupe).

### nightly
See ARCHITECTURE §7.
