# Go live: a public link anyone can use

Everything below uses your stack name `railSarthi` and region `ap-southeast-2`. Replace them if yours differ. Run each block **one at a time**.
Nothing here uses mocks: it is your real AWS account and the real RailKit API. I could not run these steps against your account myself, so each one ends with a check.

```bash
export AWS_PAGER="" AWS_DEFAULT_REGION=ap-southeast-2 STACK=railSarthi
export API=$(aws cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
echo $API          # must print https://....execute-api.ap-southeast-2.amazonaws.com
```

## A. Deploy the backend (repeat after any code change)
```bash
sam build && sam deploy
curl $API/health   # ok:true once the poller has run (up to 15 min after the first deploy)
```
Check the key is stored without printing it: `aws ssm get-parameter --name /railsarthi/railkit_api_key --query Parameter.Name`.

## B. Load real history for the trains you will show
A forecast needs at least 15 past runs in the last 30 days, so seed 20 days. One call per train per day (about 20 calls per train; the quota guard and rate limiter are on).
```bash
export RAILKIT_API_KEY=...            # only in this terminal
export OBS_TABLE=$(aws cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='ObservationsTable'].OutputValue" --output text)
export META_TABLE=$(aws cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='MetaTable'].OutputValue" --output text)
python -u scripts/seed.py --frm NDLS --to CNB --date $(date +%F) --days 20 --budget 600
```
It prints a dot per call and can take several minutes; re-run it to continue (stored days are skipped). Stop with Ctrl+C any time.
**Check:** `curl "$API/forecast?train=12302&date=$(date -d tomorrow +%F)"` returns 200 for a daily train (macOS: `date -v+1d +%F`).

## C. Publish the website (public HTTPS link)
**Option 1, one command** (creates an AWS Amplify app and uploads the site with your real API URL baked in):
```bash
bash scripts/deploy_frontend.sh
```
It prints `LIVE URL: https://main.<id>.amplifyapp.com`.

**Option 2, console (if the script fails):**
1. Put your API URL in `frontend/config.js`: `window.RAILSARTHI_API = "https://....amazonaws.com";`
2. Zip the **contents** of the `frontend` folder (so `index.html` is at the top level of the zip, not inside a subfolder):
   `cd frontend && zip -r ../site.zip . && cd ..` (Windows: open the folder, select the files, right-click, Send to, Compressed folder).
3. AWS Console, region `ap-southeast-2`, **AWS Amplify**, **Create new app**, **Deploy without Git**, name `railsarthi-web`, branch `main`, drag in `site.zip`, **Save and deploy**.
4. Copy the `https://main.xxxx.amplifyapp.com` link when it turns green.

## D. Lock the API to your site and put the link in alert emails
Use the exact origin (no trailing slash):
```bash
sam deploy --parameter-overrides AppUrl=https://main.xxxx.amplifyapp.com AllowedOrigin=https://main.xxxx.amplifyapp.com
```
**Check:** open the link in a **private/incognito window**. The search tab loads and a search returns trains. If the browser console shows a CORS error, the origin in the command does not match the address bar exactly.

## E. Verify every feature on real data
Do these once each. They use the live app, a real email address, and real RailKit data. Note that lowering a threshold changes a setting, never the data.

**E1. Ranked search.** Search for tomorrow. Trains are ranked; change "Rank trains by" to predicted arrival; delays read as "2 h 15 min".

**E2. Subscribe and confirm.** Select a train, enter your email, **Subscribe and watch**. Open the AWS email (check spam), click **Confirm subscription**. The journey page now says "subscription confirmed".

**E3. Delay alert.** Console, Lambda, `railSarthi-CheckerFunction-...`, Configuration, Environment variables, Edit, add `DELAY_ALERT_MIN` = `1`, Save. Then:
```bash
sam remote invoke CheckerFunction --stack-name $STACK
```
You get "expected N min late" with better options, or "still your best option". Invoke again: no second email (that is the de-duplication). **Delete the variable afterwards.**

**E4. Connection at risk, the main use-case.** On the Search tab with today's date:
1. Search for your first leg (e.g. NDLS to CNB). Find a train in the "Live status" column that is "en route" with "Now +25 min" or similar, and click **I'm on this train**.
2. The From box now shows the change station. Enter your final station, search, and pick a second train that leaves about 30-60 minutes after the first one's scheduled arrival.
3. Choose "Time I need to change trains" (for example Different platform: 25 min), enter your email, **Subscribe and watch**.
4. Open the journey page: you see how much time you have to spare or are short by, and the chance of missing it. If it is AT RISK or BROKEN you also get the email, with "Next services you could take".
If no train happens to be late right now, choose a tighter second train or "Large station: 40 min" (the app uses your real transfer time), then run the checker as in E3.

**E5. Cancellation and replan (real cancelled train).** The UI hides cancelled trains, so create the journey through the API:
```bash
curl -s -H "x-api-key: $RAILKIT_API_KEY" https://api.railkit.in/api/v1/trains/cancelled | python3 -m json.tool | head -60
```
Pick a train from `fullyCancelledTrains` (note its `journeyDate`, DD-MM-YYYY). Get its first and last station codes from `https://api.railkit.in/api/v1/trains/<number>/info` (`stnCode` of the first and last route entries), then:
```bash
curl -s -X POST $API/journeys -H 'content-type: application/json' \
  -d '{"email":"you@example.com","date":"YYYY-MM-DD","legs":[{"train_no":"NNNNN","from":"CODE1","to":"CODE2"}]}'
sam remote invoke CheckerFunction --stack-name $STACK
```
Confirm the SNS email first (E2). You get a CANCELLED alert listing replacement trains; on the journey page choose **Switch**.

**E6. Auto-stop on arrival.** When your train reaches your destination, the next checker run sends "you have arrived, alerts stopped" and the journey page shows "Journey complete". To see it quickly, pick any train that search shows as "Arrived at <station>" today and create a journey on it through the API as in E5 (same `POST /journeys`, today's date, that train and its stations; confirm the SNS email first). The next checker run (`sam remote invoke CheckerFunction --stack-name $STACK`) ends it. A day later the nightly job deletes its notification topic.

**E7. Forecast and learning.** Forecast tab: a seeded train shows its per-station typical delay "from 20 past runs in the last 30 days". `curl $API/model` shows the tuned weight and the error of each option.

## F. How to unsubscribe from emails
1. **From any alert email:** click the link at the bottom, "If you wish to stop receiving notifications from this topic, please click or visit the link below to unsubscribe". It takes effect immediately.
2. **In the app:** My Journey, **Stop watching**. This deletes the journey and its notification topic.
3. **Automatic:** when you arrive, alerts stop, and a day later the topic and subscription are deleted.
4. **As the owner:**
```bash
aws sns list-topics --query "Topics[?contains(TopicArn,':rs-')].TopicArn"
aws sns list-subscriptions-by-topic --topic-arn <topic-arn>
aws sns unsubscribe --subscription-arn <subscription-arn>
```

## G. Monitor and protect your quota
```bash
curl $API/health          # ok, poller/nightly heartbeats, usage.provider_calls vs the 20,000 plan
sam logs --stack-name $STACK --name CheckerFunction     # recent logs once. Do NOT add --tail unless you want an endless stream
```
Background jobs stop automatically when only 4,000 calls remain, so searches and alerts keep working. Optional pause: see `RUNBOOK.md` ("Pause everything").

## H. What other people will experience
- They open your link, search, and subscribe with any email. **AWS sends them a confirmation email first**; alerts begin only after they click it (it may land in spam, and expires after 3 days). This is how Amazon SNS email works.
- There is no login: a journey link is the key, so anyone holding it can view or stop that journey.
- All users share your RailKit quota. Share the link in your submission only, not publicly.
- First search of a route can take up to about 20 seconds; later ones are fast.

## I. Troubleshooting
| Symptom | Fix |
|---|---|
| Site loads but "Cannot reach the service" | wrong API URL in `config.js`: redeploy with `deploy_frontend.sh` |
| CORS error in browser console | `AllowedOrigin` differs from the address bar; re-run the D command with the exact origin |
| Amplify page 404 | the zip had a subfolder; zip the contents of `frontend` |
| Search returns `PROVIDER_UNAVAILABLE` | RailKit key/plan/quota; `curl $API/health` for usage; check the SSM parameter name and region |
| No emails | subscription not confirmed (journey page says so); spam folder; checker only watches journeys within 36 h of departure |
| Forecast says "needs at least 15 past runs" | seed more days (section B) or choose a daily train |
| `sam remote invoke` times out | the Lambda keeps running; check `curl $API/health` instead of re-invoking |

## J. After judging: remove everything
```bash
sam delete --stack-name $STACK
aws amplify delete-app --app-id <appId>        # appId: aws amplify list-apps
aws ssm delete-parameter --name /railsarthi/railkit_api_key
aws sns list-topics --query "Topics[?contains(TopicArn,':rs-')].TopicArn"   # delete leftovers with: aws sns delete-topic --topic-arn <arn>
```
