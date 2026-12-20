# Runbook: deploy, connect, verify

> Going live for the hackathon? Use **[DEPLOY_LIVE.md](DEPLOY_LIVE.md)** (public link, real end-to-end checks, unsubscribe) and **[SUBMISSION.md](SUBMISSION.md)** (writeup and video script).

Region used below: `ap-south-1` (Mumbai). Do the steps in order; each ends with a check.

## 0. Prerequisites
- AWS account + credentials configured (`aws configure`), with rights to create IAM roles, Lambda, DynamoDB, API Gateway, SNS, SSM, EventBridge, CloudFormation.
- [AWS CLI](https://docs.aws.amazon.com/cli/), [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html), Python 3.12.
- A RailKit account on the **Advance or Scale plan** (direct REST access; the free plan is SDK-only) and its **API key**.
  Base URL is `https://api.railkit.in` and the key goes in the `x-api-key` header; both are the defaults.

## 1. Run the tests locally (2 min)
```bash
pip install pytest "moto[dynamodb,sns]" boto3
python -m pytest tests -q          # expect: 58 passed
```
These use mocked AWS and a stand-in provider, so they prove the logic, not your account or RailKit.

## 2. Sanity-check the adapter against your RailKit key
`backend/railkit.py` is written to RailKit's published reference, but the docs describe their samples as "illustrative", so confirm
real responses parse before deploying:
```bash
export RAILKIT_API_KEY=...                 # base URL, header and DD-MM-YYYY dates are already the defaults
python scripts/capture_payloads.py --train <5-digit> --frm <FROM> --to <TO> --date <YYYY-MM-DD>
```
Use a date within the last 5 days (the live endpoint's window); for `history` to return data the journey must be **completed**, so
pick 2+ days back. The script saves raw responses to `captured/` and prints what it parsed.

**Check:** `info` shows your stops with times; `live` reports a status and stops with delays on the stations already passed;
`history` shows `delay` values; `between` lists train numbers; `delays` and `cancelled` print counts. No `WARNING: no delays parsed`.

| Symptom | Fix |
|---|---|
| `HTTP 401/403` | wrong key, or REST access not on your plan (Advance/Scale needed) |
| `HTTP 429` | plan usage/rate limit reached |
| `HTTP 404` on `live` | train not running that date (reported as `NO_DATA`); on `history`, the journey is not completed yet |
| `HTTP 400` | invalid input, or a live date outside today..5 days ago |
| "no list found" or empty fields | RailKit changed a field name: edit `KEYS` / `LIST_KEYS` at the top of `backend/railkit.py` |
| different paths or date format | override with `RK_PATH_*` / `RAILKIT_DATE_FMT` environment variables |

Everything downstream trusts this adapter, so settle any parse problems here first. To pass overrides to the deployed functions,
set them under `Globals: Function: Environment: Variables` in `template.yaml`.

## 3. Store the API key (once)
```bash
aws ssm put-parameter --region ap-south-1 --name /railsarthi/railkit_api_key \
  --type SecureString --value "$RAILKIT_API_KEY"
```
If you pick another name, change `RailKitApiKeyParam` and the `SSMParameterReadPolicy` name in `template.yaml`.
Check: `aws ssm get-parameter --name /railsarthi/railkit_api_key --with-decryption --region ap-south-1`.

## 4. Build and deploy
```bash
sam build
sam deploy --guided
```
Answers: stack name `rail-sarthi`, region `ap-south-1`, `RailKitBaseUrl` default, `RailKitApiKeyParam` default,
`RailKitAuthHeader` default (`x-api-key`), `AppUrl` blank for now, `AllowedOrigin` `*` for now, allow IAM role creation, save to `samconfig.toml`.

This creates: 3 DynamoDB tables, the HTTP API, 4 Lambdas, 4 EventBridge schedules, IAM roles. Check:
```bash
aws cloudformation describe-stacks --stack-name rail-sarthi --region ap-south-1 --query "Stacks[0].Outputs"
```
Note `ApiUrl`, `ObservationsTable`, `JourneysTable`, `MetaTable`.

## 5. Smoke-test the API
```bash
API=<ApiUrl>
curl $API/health                          # ok:false is expected until the poller has run
curl "$API/trains?from=<FROM>&to=<TO>&date=<YYYY-MM-DD>"
```
Check: `/trains` returns trains (this proves SSM key, provider call, DynamoDB writes, IAM). Searching also registers those trains for tracking.
A `503 PROVIDER_UNAVAILABLE` means step 2/3 is wrong; see Troubleshooting.

## 6. Seed real history (so predictions work on day 1)
```bash
export RAILKIT_API_KEY=... AWS_DEFAULT_REGION=ap-south-1
export OBS_TABLE=<ObservationsTable> META_TABLE=<MetaTable> JOURNEY_TABLE=<JourneysTable>
python scripts/seed.py --frm <FROM> --to <TO> --date <YYYY-MM-DD> --days 20 --budget 600
```
It finds every train on the corridor, tracks it, and backfills up to 20 past days (a forecast needs at least 15) from RailKit's history endpoint. `--budget` caps calls per run (default 400; rerun to continue, stored
days are skipped). It prints a dot per call and paces itself under the 10-minute limit, so a big seed can take several minutes. History exists only for **completed** journeys, so the most recent day or two
may be missing for long-distance trains; the nightly job keeps retrying those and fills them in. Check: search again, and trains now show `predicted_delay_at_dest.pred` with a
`basis` instead of `insufficient_data`.

## 7. Check the scheduled jobs (optional; you do NOT need to invoke them by hand)
The jobs run on their own schedules. Running one by hand only helps if you want to see results immediately. **Run these one at a time,
never pasted together:**
```bash
sam remote invoke PollerFunction  --stack-name railSarthi --region ap-southeast-2   # fast; 0 calls if no journeys are active
sam remote invoke CheckerFunction --stack-name railSarthi --region ap-southeast-2   # fast; 0 calls if no journeys are active
```
The nightly job takes a minute or two and `sam remote invoke` gives up waiting after about 60 s (the Lambda keeps running to the end).
Invoke it with no client timeout instead, and only once:
```bash
FN=$(aws cloudformation describe-stack-resource --stack-name railSarthi --logical-resource-id NightlyFunction \
     --region ap-southeast-2 --query StackResourceDetail.PhysicalResourceId --output text)
aws lambda invoke --function-name $FN --region ap-southeast-2 --cli-read-timeout 0 \
     --cli-binary-format raw-in-base64-out --payload '{"phase":"settle"}' /tmp/nightly.json && cat /tmp/nightly.json
```
One nightly run costs roughly 60-100 RailKit calls. Check results without spending any calls: `curl $API/health` (shows `nightly` and `usage`),
`curl $API/model`, `curl "$API/forecast?train=<no>&date=<today>"`.

**Do not paste `sam logs ... --tail`** with other commands: it streams forever by design (press Ctrl+C to stop). To read recent logs once, use
`sam logs --stack-name railSarthi --region ap-southeast-2 --name NightlyFunction` with no `--tail`.

## 8. Frontend
1. Edit `frontend/config.js`: set `RAILSARTHI_API` to `ApiUrl`.
2. Local test: `cd frontend && python3 -m http.server 8080` → open http://localhost:8080.
3. Host it (pick one): **AWS Amplify Hosting** → "Deploy without Git" → upload a zip of `frontend/`; or an **S3 bucket + CloudFront** serving the two files.
4. Re-deploy once with the real URL so alert emails link back and CORS is locked down:
```bash
sam deploy --parameter-overrides AppUrl=https://your-site AllowedOrigin=https://your-site \
  RailKitApiKeyParam=/railsarthi/railkit_api_key
```

## 9. End-to-end alert test
1. In the UI: search → **Add to journey** → enter your email → **Start watching**.
2. Open the SNS confirmation email (sender "AWS Notifications"; check spam) and click **Confirm subscription**.
3. The journey page shows "subscription confirmed" on its next refresh.
4. To see an alert without waiting for a real delay, **lower the threshold, not the data**: set `DELAY_ALERT_MIN=1` in the Lambda environment (a train with any predicted delay then alerts), then `sam remote invoke CheckerFunction ...`. Restore it afterwards.
5. Check: you receive "RailSarthi: train ... expected N min late" with alternatives, or "still your best option". Invoke the checker again: **no** second email (dedupe).

## 10. What to expect over the first days

| When | What improves |
|---|---|
| Day 0 | History from the seed; predictions with `basis` populated; no forecast accuracy numbers yet |
| Next 02:00 IST | first `settle`: truth written, alpha scored (still `default`), forecast for today |
| After ~10 backtest cases | `alpha_source` becomes `tuned` (check `/model`) |
| Day 2+ | `/model` `recent_metrics` shows `mae_model` vs `mae_baseline`: is the daily adjustment helping? |
| Weeks | more same-weekday samples → `history_dow` replaces `history_only` for not-yet-started trains |

## Pause everything to save cost and RailKit quota
The three scheduled Lambdas are the only things that run by themselves. Disabling their EventBridge rules stops them completely
(the API Lambda only runs when someone calls it). Replace the stack and region with yours:
```bash
export AWS_PAGER="" R=ap-southeast-2 STACK=railSarthi
# PAUSE
for r in $(aws events list-rules --region $R --query "Rules[?contains(Name,'$STACK')].Name" --output text); do
  aws events disable-rule --name "$r" --region $R; done
# CHECK (all should say DISABLED)
aws events list-rules --region $R --query "Rules[?contains(Name,'$STACK')].[Name,State]" --output table
# RESUME: run the PAUSE loop again with enable-rule
```
If the list is empty, run `aws events list-rules --region $R --query "Rules[].Name"` and use the four names containing
`PollerFunction`, `CheckerFunction` and `NightlyFunction`. While paused `/health` shows `ok: false` (expected). Redeploying can switch the rules back
on, so pause again afterwards. At this scale AWS charges are typically pennies (on-demand DynamoDB; Lambda, API Gateway, SNS email
and EventBridge mostly inside free tiers), and a console Budget alert is cheap insurance. The quota that really runs out is RailKit's.
To remove everything after your submission: `sam delete --stack-name $STACK --region $R`, then delete the SSM parameter and any leftover `rs-*` SNS topics (see Tear down).

## Before recording a demo
1. Resume the schedules about 20 minutes before (so `/health` is `ok: true`) and confirm your SNS email subscription.
2. Warm the caches: run your route search once or twice (the first search of a route may take about 20 s and report `truncated`; the
   second is fast and complete).
3. For the alert scene, lower `DELAY_ALERT_MIN` to 1 in the CheckerFunction environment (console), then invoke it; restore it afterwards.

## Configuration knobs (Lambda environment variables)
`MIN_SAMPLES` (5) · `HISTORY_DAYS` (30) · `MIN_TRANSFER` (15) · `BOARD_BUFFER` (30) · `DELAY_ALERT_MIN` (30) · `P_RISK` (0.35) ·
`P_BROKEN` (0.65) · `MIN_GAIN` (5) · `COOLDOWN_MIN` (30) · `MATERIAL_CHANGE_MIN` (20) · `CHECK_WINDOW_H` (36) ·
`ALERT_WHEN_CHOSEN_IS_BEST` (true: still send a delay notice, saying no better train exists) · `LIVE_TTL` (600) · `MAX_TRACKED` (60) ·
`CATCHUP_CALLS` (40) · `DEFAULT_ALPHA` (0.5). All defined in `backend/config.py`.

## Cost and quotas (RailKit)
AWS cost is negligible. **The RailKit quota is the real limit**, so the system protects it (defaults match a 20,000 calls/month,
600 calls/10 min plan; change `MONTHLY_BUDGET`, `RATE_PER_10MIN`, `USER_RESERVE` if yours differs):

| Protection | How |
|---|---|
| 10-minute limit | every call passes a sliding-window limiter capped at 500 per 10 min |
| Monthly cap | every provider call is counted in DynamoDB (`GET /health` → `usage`); background jobs (poller, nightly, seed) stop when only `USER_RESERVE` (4,000) calls are left, so searches and alerts keep working |
| Polling | only trains in **active journeys**, only while running (not every tracked train, not 24 h a day) |
| Learning | one **history** call per tracked train per day (nightly), not continuous polling |
| Caching | route 7 d, live 10 min, cancelled list 30 min, trains-between 1 h, provider averages 24 h |

Typical use: seed once (about 14 calls per train: 57 trains is roughly 800 calls, run `seed.py` again to resume), then roughly
150 calls/day for the nightly jobs (about 4,500/month) plus a few per watched journey and about 50 per first-time search.
Watch `curl $API/health` (`usage.provider_calls`) during your demo.

## Troubleshooting
| Symptom | Likely cause / fix |
|---|---|
| `503 PROVIDER_UNAVAILABLE` | wrong key, REST not enabled on your plan, or RailKit down. `sam logs --name ApiFunction`; re-run step 2 |
| `/health` stays `ok:false` | the poller has not run yet (wait up to 15 min) or is failing: `sam logs --name PollerFunction` |
| calls fail with HTTP 429 | the local rate limit or the monthly reserve was hit; check `usage` in `/health` |
| every train `insufficient_data` | no history yet: run step 6; check the history endpoint parsed in step 2 |
| `AccessDeniedException` for SSM | parameter name differs from the template's `SSMParameterReadPolicy` |
| alerts never arrive | SNS subscription unconfirmed (journey page says so); spam folder; checker ignores journeys > 36 h before departure (`CHECK_WINDOW_H`) |
| browser "Cannot reach the API" | wrong `config.js`, or `AllowedOrigin` does not match the site |
| `/forecast` 404 | train not tracked yet, or nightly has not run; invoke it (step 7) |
| `alpha_source` stays `default` | fewer than 10 backtest cases; needs a few days of consecutive history (seed with more days) |
| Lambda timeout in `/trains` | provider slow; narrow the route, or raise `ApiFunction` Timeout (API Gateway caps at 30 s) |

## Tear down
```bash
sam delete --stack-name rail-sarthi --region ap-south-1
# per-journey SNS topics (rs-*) are created by code, not CloudFormation. Delete leftovers:
aws sns list-topics --region ap-south-1 --query "Topics[?contains(TopicArn,':rs-')].TopicArn"
aws sns delete-topic --topic-arn <arn>
aws ssm delete-parameter --name /railsarthi/railkit_api_key --region ap-south-1
```

## Known limitations / next steps
Single provider (an outage serves stale data, flagged); no user accounts; email only; the scheduled checker polls rather than
reacting to events; accept/checker updates a journey with read-modify-write (a simultaneous edit could overwrite one field);
live status is limited by RailKit to today..5 days back; diversions are ignored. Natural extensions: Cognito login, SMS via a DLT-registered sender, a CloudWatch alarm on `/health`,
seat availability in the alternatives list.
