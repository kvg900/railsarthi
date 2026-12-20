# RailSarthi

**Will I make my connection?** Enter both legs of a trip and how long you need to change trains. RailSarthi warns you by email when your first train's delay puts the connection at risk, and shows the next services you could take.

Predicts train delays from live status plus real past runs, emails you (AWS SNS) when it matters, and suggests
alternatives ranked best to worst, but only ones that actually beat your plan. If your train is already the best
option it says so and stays quiet about alternatives. Works for a single train or a multi-train journey with
connections.

Everything runs on AWS serverless (Lambda, API Gateway, DynamoDB, SNS, EventBridge, SSM). The only external dependency
is the [RailKit](https://railkit.in/docs) data API (an unofficial Indian Railways data service). **There is no dummy data anywhere in the running system**: if there is too little history to
predict, the API says `insufficient_data` instead of inventing a number.

| Doc | Read it for |
|---|---|
| [docs/DEPLOY_LIVE.md](docs/DEPLOY_LIVE.md) | **Go live**: public link, real end-to-end checks, how to unsubscribe |
| [docs/SUBMISSION.md](docs/SUBMISSION.md) | Hackathon pack: repo steps, writeup, 3-minute video script, checklist |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | First-time setup, configuration, troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, data model, prediction math, how it updates itself and forecasts tomorrow |
| [docs/API.md](docs/API.md) | Every endpoint, with the step-by-step workflow behind it |

## What it does

1. **Search**: trains between two stations on a date, ranked by expected delay, predicted arrival or departure, with live status, a predicted arrival time and delays shown as hours and minutes.
2. **Watch**: pick one train, or chain several into a journey (leg 1 ends where leg 2 starts). Already on a late first train? Choose "I'm on this train". Say how long you need to change (10-40 min). Subscribes your email to a private SNS topic.
3. **Predict**: expected delay at your destination, a likely range, and a confidence score. For connections: slack in minutes and the share of similar past runs that missed it.
4. **Alert**: every 15 minutes a checker re-evaluates your journey. Levels: `DELAYED`, `AT_RISK`, `BROKEN`, `CANCELLED`, then `ALL_CLEAR`. Deduplicated, so you are only emailed when things get worse or change materially.
5. **Suggest**: alternatives sorted best to worst. Only trains predicted to arrive earlier are shown. After a cancellation or broken connection, feasible replacements are shown instead. Accept one and the journey is updated.
6. **Learn**: the system records every watched/searched train, scores its own past forecasts, re-tunes itself nightly, and forecasts delay per station from the most recent runs (at least 15 days of history within the last 30; `GET /forecast`).

## Layout

```
template.yaml            AWS SAM: 3 DynamoDB tables, HTTP API, 4 Lambdas, schedules, IAM
backend/                 Lambda code (stdlib + boto3 only, nothing to pip install)
  railkit.py             the ONLY file that knows RailKit's JSON shape
  data.py  store.py      cached provider access / DynamoDB access
  predictor.py           delay + connection math (pure)
  engine.py              evaluate a journey, rank alternatives
  forecast.py nightly.py next-day forecast, backtesting, self-tuning
  alerts.py checker.py   SNS + the 15-minute alert loop
  poller.py api.py       live data recorder / HTTP handlers
frontend/                static site (index.html + config.js)
scripts/                 capture_payloads.py (verify provider), seed.py (real history backfill)
tests/                   58 tests (parser tests use fixtures shaped like RailKit's published examples)
```

## Quick start

```bash
# 0. sanity-check the adapter against your RailKit key (see RUNBOOK step 2)
export RAILKIT_API_KEY=...
python scripts/capture_payloads.py --train <no> --frm <FROM> --to <TO> --date YYYY-MM-DD   # a date within the last 5 days

# 1. deploy
aws ssm put-parameter --name /railsarthi/railkit_api_key --type SecureString --value "$RAILKIT_API_KEY"
sam build && sam deploy --guided

# 2. seed real history, point the frontend at the API, open it
python scripts/seed.py --frm <FROM> --to <TO> --date YYYY-MM-DD --days 14
```

Full details, in order, with verification at every step: [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Honest limitations

- **RailKit plan:** direct REST access needs RailKit's **Advance or Scale** plan; the free plan is SDK-only (Node.js). This
  backend calls the REST API. On the free plan you would port only `backend/railkit.py` (the single adapter) to a Node Lambda
  that uses the `railkit` SDK.
- **Provider shapes:** `railkit.py` is written to RailKit's published reference (https://railkit.in/llms-full.txt), whose sample
  responses the docs call "illustrative". The parser tests use payloads shaped like those samples; run
  `scripts/capture_payloads.py` once with your key to confirm real responses parse.
- **Tested on mocks only.** 58 automated tests cover the math, the parser, and the full flows (create, predict, alert, dedupe,
  cancel, accept, nightly learning, provider outage) against mocked DynamoDB/SNS with a stand-in provider. It has **not**
  been run against real AWS or the live RailKit API.
- RailKit serves live status only from **today back to 5 days**, and history only for **completed** journeys; the backfill and
  nightly job are built around that.
- Predictions are statistical estimates. `confidence` is a heuristic score, not a calibrated probability.
- "Better alternatives" before departure only; once you have passed your boarding station only cancellations and broken connections trigger replans.
- Diversions in RailKit's cancelled-trains list are ignored; only full and partial cancellations are acted on.
- No login: a journey's unguessable ID is its access key. Email alerts only (SMS to India needs DLT registration).
- Provider quota is the real cost driver. The system rate-limits itself, counts calls, polls only watched journeys and keeps a reserve for
  interactive use; see RUNBOOK "Cost and quotas".
