# Submission pack

Judges score only what you submit: **a public repository, a demo video of up to 3 minutes, and a short writeup**. There is no live demo and no call, so anything not visible in the video does not count, and a feature that exists only in the writeup does not count either.

## 1. Checklist

| Item | Done when |
|---|---|
| Public repo | opens in a **signed-out** browser; README has a quick start; no secrets (see 2) |
| Video | on YouTube, **public or unlisted**, **under 3:00**, opens in a signed-out/incognito window |
| Writeup | pasted into the form (section 3): problem, the build, where AWS fits |
| Form | submitted **once per team**, **before the deadline on your hackathon page**. The form closes at the deadline and nothing can be entered after it. Submit hours early |

## 2. Public repository
```bash
cd rail-sarthi
git init -b main
git add .
git status                      # must NOT list .venv, captured/, samconfig.toml, .aws-sam, *.zip
grep -rn "$RAILKIT_API_KEY" . --exclude-dir=.git --exclude-dir=.venv || echo "no key found"   # RAILKIT_API_KEY still exported
git commit -m "RailSarthi: connection alerts for Indian trains"
```
On GitHub create an **empty public** repository (no README), then:
```bash
git remote add origin https://github.com/<you>/rail-sarthi.git
git push -u origin main
```
Open the repo in a private window and check the README renders. Add the live site link and the YouTube link near the top of the README. Judges may read the code, so keep `docs/` in the repo.

## 3. Writeup (paste into the form; about 330 words)

**Problem.** You are taking two trains home, your first train is running late, and you cannot tell whether you will make the connection. Official apps show a delay, not what it means for *your* change. Updates are patchy, and the time you need to change platforms varies. RailSarthi answers one question: will I make my connection, and if not, what is the next service I can take?

**What it does.** You enter both legs and how long you need to change trains (same platform, other platform, large station). RailSarthi compares when your first train is expected to arrive, using its live delay and how that train has behaved on past runs, with when the second leaves. It reports spare time or shortfall and the share of similar past runs that missed the connection. If the connection is at risk or broken, or a train is cancelled, it emails you with the next services you could take from the change station. It also ranks trains by expected delay or predicted arrival before you travel, and stops alerting when you arrive.

**The hard part: when to alert.** We alert when a problem gets *worse* or changes materially (20 minutes), then wait a cooling-off period before repeating, so a jittery feed does not flood you. An optional debounce waits for the problem to persist across checks. Data older than 30 minutes or low-confidence estimates are flagged in the email, and recovery sends an all-clear. The probability of missing comes from the real spread of that train's past delays rather than a fixed rule, and when there is too little history the app says so instead of guessing.

**AWS.** Amazon API Gateway (HTTP API) and AWS Lambda serve the API; Amazon DynamoDB stores run history, journeys, caches and the learned model; Amazon EventBridge schedules the 15-minute checker and poller and the nightly learning jobs; Amazon SNS delivers per-journey email alerts; AWS Systems Manager Parameter Store holds the data-provider key; AWS Amplify hosts the site; all defined as code with AWS SAM. Each night Lambda scores its own forecasts against what really happened and re-tunes itself. Live data comes from the RailKit API.

**Limits.** Estimates, not guarantees. Next steps are in the video.

## 4. Demo video script (target 2:50, hard limit 3:00)

Record at 1080p, narrate over the screen, have the email already confirmed and one journey already in progress. Do a dry run with a timer.

| Time | On screen | Say |
|---|---|---|
| 0:00-0:12 | App header | "Two trains home, the first one is late. Will you make the connection? RailSarthi tells you, and what to take instead." |
| 0:12-0:27 | AWS console tabs, 3 s each: Lambda, DynamoDB, SNS topics, EventBridge rules (or the README diagram) | "API Gateway and Lambda, DynamoDB for history, EventBridge schedules, SNS for alerts, SSM for the key, Amplify hosting, all defined with SAM." |
| 0:27-0:50 | Search for tomorrow: ranked table; switch sort to predicted arrival; point at "Based on N runs" | "Trains ranked by expected delay or predicted arrival, from each train's real past runs. Not enough data is shown, never guessed." |
| 0:50-1:20 | Today: first leg, click **I'm on this train** (running +X min); set change time; pick second train; subscribe | "I'm already on a late train. I enter both legs and tell it I need 25 minutes to change." |
| 1:20-1:50 | Journey page: spare time or "short by", miss probability, **Better plans** with the next services; then the alert email | "It compares my train's expected arrival with the connection, using the real spread of past delays. Here is the heads-up, with the next services I could take." |
| 1:50-2:10 | Email footer about data age; mention de-duplication; `curl /health` or the cooling-off setting | "The hard part is when to alert. Only when it gets worse or changes materially, with a cooling-off period, flagged when data is stale, and an all-clear on recovery." |
| 2:10-2:22 | "You have arrived, alerts stopped" email or Journey complete; the unsubscribe link at the bottom of an email | "Alerts stop when I arrive, and every email has an unsubscribe link." |
| 2:22-2:50 | Slide or README "Next steps" | Improvements, below. |
| 2:50-2:55 | Live link on screen | "Try it at the link in the submission." |

### Improvements segment (about 28 s)
"Four things I'd add, and why they aren't here yet."
1. **Station-specific change times.** Today you choose it. Per-platform data needs station layouts, which no open dataset gives us; we'd store it per station in DynamoDB and feed it into the same connection maths.
2. **A learned model.** A random forest or gradient-boosted model needs months of history, and our data source allows 20,000 calls a month. We would train nightly and use it only if it beats today's method in the nightly backtest.
3. **SMS and WhatsApp.** India needs sender registration (DLT), which takes longer than the build; email through SNS works with no setup. Next would be SNS SMS or Amazon SES for branded email.
4. **Real-time instead of polling, plus logins.** The data source has no push feed, so we poll within its quota; with a push feed we'd use EventBridge and SQS, and add Cognito and WAF to protect public use.

## 5. Final checks before you press submit
- [ ] Video plays signed-out, length under 3:00, link is Public or Unlisted
- [ ] Both legs, the at-risk alert email with next services, and the alert rule appear **in the video**
- [ ] Live site link works in a private window; repo is public and has the live link
- [ ] No API key or account details in the repo or on screen (blur the AWS account ID if shown)
- [ ] Form submitted once, before the deadline shown on your hackathon page
