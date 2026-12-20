# RailSarthi

**Will I make my connection?** Enter a single train or a multi-leg journey and how long you need to change trains. RailSarthi ranks trains by expected delay or arrival, blends live status with real past runs, emails you (AWS SNS) when a delay or connection risk shifts materially, and suggests better alternatives only when they actually beat your plan.

[![AWS Serverless](https://img.shields.io/badge/AWS-ap--southeast--2-ff9900?logo=amazonwebservices&logoColor=white)](#aws-services-and-why) [![Stack](https://img.shields.io/badge/SAM%20Stack-railSarthi-232f3e)](#quick-start) [![Runtime](https://img.shields.io/badge/Lambda-Python%203.12-3776ab)](#repo-layout)

### See live at : https://main.d31y3nl2sehup.amplifyapp.com
### Video Link : https://youtu.be/utfLdAHcOjA
Built on AWS serverless in `ap-southeast-2` (stack `railSarthi`).

```mermaid
flowchart LR
  web["Web app (Amplify)"] --> apigw["API Gateway (HTTP API)"] --> api["Lambda: api"]
  eb["EventBridge"] -->|every 15m| poller["Lambda: poller"]
  eb -->|every 15m| checker["Lambda: checker"]
  eb -->|02:00 / 21:00 IST| nightly["Lambda: nightly"]
  api & poller & checker & nightly --> ddb[("DynamoDB<br/>Observations, Journeys, Meta")]
  api & checker --> sns["SNS (rs-<journey_id>)"] --> email["Resident email"]
  api & poller & checker & nightly --> ssm["SSM Parameter Store"]
  poller & nightly & api --> railkit["RailKit API"]
```

Winter fog and peak-season congestion turn multi-leg Indian Railways trips into guesswork: official feeds show a train's delay, not whether *you* will make your transfer or what to take next. **There is no dummy data anywhere in the running system**: if a route or train has too little history to predict, RailSarthi reports `insufficient_data` / `Not enough data` instead of inventing a number.

## Screens & Flows

| Flow | What the UI shows |
| --- | --- |
| **Search & Ranking** | `NDLS → CNB` ranked (`1 Best pick`), expected delays (`3 min early`, `likely -4 to 4 min`, `+412 min`), `Actual` / `Past runs` confidence bars, sort modes (`Lowest expected delay`, `Earliest predicted arrival`, `Departure time`), and transfer buffers (`10` to `40 min`) |
| **My Journey & Replan** | Live status (`On track`), expected vs scheduled arrival (`21:44` vs `21:30`), SNS confirmation status, `Refresh now` / `Stop watching`, and **Better plans** ranked by minutes saved (`12566 BIHAR S KRANTI`, saves `217 min`) with one-click **Switch** |
| **Next-day Forecast** | Station-level lookup (`18310`, `21-12-2026`) with honest empty-state handling when nightly history has not yet reached the threshold |

## How It Works

1. **Ranked search (`GET /trains`)**: Queries candidate trains, checks routes and live status (cached with staleness flags), computes expected destination delay and confidence, and ranks boardable trains.
2. **Journey watching (`POST /journeys`, `GET /journeys/{id}`)**: Supports 1-leg or 2–4 leg chained connections with configurable `min_transfer` (5–90 min), provisions a per-journey SNS topic (`rs-<journey_id>`), and re-evaluates live.
3. **Deduplicated alerting (`checker`, every 15 min)**: Evaluates active journeys within the watch window, classifies `ON_TRACK`, `DELAYED`, `AT_RISK`, `BROKEN`, `CANCELLED`, and `ALL_CLEAR`, and deduplicates alerts via cooldowns and material-change thresholds.
4. **Actionable alternatives (`GET /journeys/{id}/alternatives`, `POST /journeys/{id}/accept`)**: Runs `improve`, `repair`, or `replace` modes; surfaces only trains that beat your plan (or states when yours is best), and swaps legs in place.
5. **Self-scoring & forecasting (`poller` + `nightly`)**: Captures live observations (`history` truth overwrites `live`), backfills history, scores past forecasts against baseline MAE, tunes `alpha`, and auto-stops/cleans up on arrival.
6. **Quota & resilience guards**: Sliding-window rate limiter, monthly usage counter in `Meta`, `USER_RESERVE` protection for interactive searches, and stale-cache fallbacks on upstream outages.

## AWS Services & Why

| Service | Role in `railSarthi` (`ap-southeast-2`) |
| --- | --- |
| **API Gateway (HTTP API) & Lambda (`api`)** | Public REST endpoints for search, journeys, alternatives, forecast, model metrics, and health |
| **Lambda (`poller`, `checker`, `nightly`)** | 15-minute observation capture, deduplicated alert evaluation, truth backfill, backtesting, and forecasting |
| **Amazon DynamoDB** | `Observations`, `Journeys` (with sparse `ActiveIndex` GSI), and `Meta` (caches, tracked trains, model, metrics, heartbeats) |
| **Amazon EventBridge** | Schedules 15-minute `poller` / `checker` runs and `02:00` / `21:00` IST `nightly` phases |
| **Amazon SNS** | Per-journey email topics (`rs-*`) for confirmations, risk alerts, replans, all-clear, and arrival stop notices |
| **AWS Systems Manager (SSM)** | Encrypted `SecureString` storage for the RailKit API key |
| **AWS Amplify Hosting** | Static HTTPS hosting for the web app |
| **AWS SAM** | Infrastructure-as-code definition (`template.yaml`) |

## Repo Layout

```text
template.yaml            AWS SAM: 3 DynamoDB tables, HTTP API, 4 Lambdas, schedules, IAM
backend/                 Lambda code (Python stdlib + boto3)
  railkit.py             RailKit API adapter, rate limiter, quota guards
  data.py  store.py      cached provider access & DynamoDB persistence
  predictor.py           delay & connection-risk math
  engine.py              journey evaluation & ranked alternatives
  forecast.py nightly.py next-day forecasts, backtesting, alpha tuning
  alerts.py checker.py   SNS publishing & 15-minute alert loop
  poller.py api.py       live observation recorder & HTTP handlers
frontend/                static web UI (index.html + config.js)
scripts/                 capture_payloads.py, seed.py, deploy_frontend.sh
tests/                   unit & integration tests against mocked AWS/provider
docs/                    API.md, ARCHITECTURE.md, DEPLOY_LIVE.md, RUNBOOK.md, SUBMISSION.md
```

## Quick Start

```bash
export AWS_PAGER="" AWS_DEFAULT_REGION=ap-southeast-2 STACK=railSarthi
aws ssm put-parameter --region ap-southeast-2 --name /railsarthi/railkit_api_key \
  --type SecureString --value "$RAILKIT_API_KEY"
sam build && sam deploy
API=$(aws cloudformation describe-stacks --stack-name $STACK \
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
curl "$API/health"
```

For history seeding, Amplify deployment, CORS locking, end-to-end checks, and teardown, see [docs/DEPLOY_LIVE.md](docs/DEPLOY_LIVE.md) and [docs/RUNBOOK.md](docs/RUNBOOK.md).

## Honest Limitations & Winter Readiness

* **Forecast & live coverage**: Next-day forecasts require sufficient historical runs (15+ in the last 30 days), and live feeds cover a limited window; unseeded trains show no stored forecast rather than a synthetic curve.
* **Auth & channels**: Uses capability-token journey links (no accounts) and email alerts via SNS (SMS in India requires DLT registration).
* **Single-provider & quota risk**: Depends on RailKit's REST API and quota budget; background jobs pause below `USER_RESERVE` to keep searches and alerts alive.