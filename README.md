# 🚆 RailSarthi
### **Will I make my connection? Real-time connection-risk alerts for Indian trains, on AWS serverless**

[![Built on AWS](https://img.shields.io/badge/Built_on-AWS_Serverless-FF9900?style=for-the-badge&logo=amazonwebservices&logoColor=white)](#-aws-native-architecture)
[![Lambda](https://img.shields.io/badge/AWS_Lambda-4_functions-FF9900?style=for-the-badge&logo=awslambda&logoColor=white)](#-aws-services-matrix)
[![DynamoDB](https://img.shields.io/badge/DynamoDB-3_tables-4053D6?style=for-the-badge&logo=amazondynamodb&logoColor=white)](#-data-model)
[![SNS](https://img.shields.io/badge/Amazon_SNS-email_alerts-E7157B?style=for-the-badge&logo=amazonwebservices&logoColor=white)](#-the-hard-part-when-to-alert)

<br/>

[![Live App](https://img.shields.io/badge/🌐_Live_App-Open_RailSarthi-00C781?style=flat-square)](https://main.d31y3nl2sehup.amplifyapp.com)
[![Video](https://img.shields.io/badge/🎬_Demo_Video-Watch_(under_3_min)-FF0000?style=flat-square&logo=youtube&logoColor=white)](https://youtu.be/utfLdAHcOjA)
[![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](#-tech-stack--repository-map)
[![Tests](https://img.shields.io/badge/tests-50%2B_passing-2EA44F?style=flat-square)](#-testing)
[![IaC](https://img.shields.io/badge/IaC-AWS_SAM-FF9900?style=flat-square&logo=amazonwebservices&logoColor=white)](template.yaml)

<br/>

> **"Your first train is late. Don't guess. Know whether you'll make the connection, and what to take if you won't."**
<!-- ### See live at : https://main.d31y3nl2sehup.amplifyapp.com
### Video Link : https://youtu.be/utfLdAHcOjA -->
**[Open the Live App ↗](https://main.d31y3nl2sehup.amplifyapp.com)** • **[Watch the Demo ↗](https://youtu.be/utfLdAHcOjA)** • **[Architecture ↗](docs/ARCHITECTURE.md)** • **[API Reference ↗](docs/API.md)** • **[Deploy It Yourself ↗](docs/DEPLOY_LIVE.md)**

---

</div>

<br/>

---

## 🏁 Hackathon

<!-- Replace with your event details and result after judging. Do not add a placement until it is announced. -->
Built for **Winter Hacks** (theme: *"You're taking two trains home and your first train is running late. Enter both legs and get a heads-up if your connection is at risk, with the next service you could take."*).

| | |
|---|---|
| **Track / theme** | Connection-risk alerts under patchy data |

---

## 💡 The Problem

You're two trains from home. Train 1 is 25 minutes late. Train 2 leaves from the change station in 40 minutes. **Will you make it?**

Existing apps show a delay number, not what it means for *your* change. Three things make the real answer hard:

1. **Updates are patchy.** Live positions arrive late, go stale, or disappear. Alerting on every wobble creates noise; waiting too long creates missed trains.
2. **Change time varies.** Walking to the next platform at a small halt is not the same as crossing a large station with luggage.
3. **A late train is not a lost connection.** What matters is how late it will be *when it reaches your change*, and how much margin you really have.

<!-- ```mermaid
gantt
    title Illustrative example: a 32-minute delay eats the whole change window
    dateFormat HH:mm
    axisFormat %H:%M
    section Train 1
    Scheduled running time        :done, t1, 16:20, 50m
    Running late (expected)       :crit, t1l, after t1, 32m
    section You
    Need 25 min to change trains  :active, ch, 17:42, 25m
    section Train 2
    Departs 17:40 (scheduled)     :milestone, t2, 17:40, 0m
``` -->

---

## 🚀 The Solution

**RailSarthi** turns two train numbers and one question into a clear answer: *probably fine*, *at risk*, or *likely missed*, with the **next services you could take**.

| Capability | What you get |
| :--- | :--- |
| 🔎 **Ranked search** | Trains between two stations, ranked by expected delay, predicted arrival or departure, with live status, predicted arrival time and delays in plain hours and minutes |
| 🚉 **Both legs, your way** | Chain up to four trains. Already on a late first train? Tap **"I'm on this train"** |
| ⏱️ **Your change time** | Choose 10 / 15 / 25 / 40 minutes (5-90 via API). It drives the margin, the miss probability and the next-service search |
| 📊 **Honest connection risk** | Spare time or shortfall, plus *the share of that train's real past runs that missed this connection* |
| 📧 **Smart alerts** | Delay, at-risk, likely-missed, cancellation, replan and all-clear emails via Amazon SNS, deduplicated and cooled down |
| 🧭 **Next services** | When a connection breaks or a train is cancelled, ranked trains you can still take from the change station |
| 🛑 **Stops by itself** | Alerts end when you arrive, and every email has a one-click unsubscribe |
| 🔮 **Self-tuning forecast** | Nightly jobs score the system's own forecasts against reality and re-tune it, using only recent history (30 days, at least 15 runs) |
| 🛡️ **Quota-aware** | Built-in rate limiter, monthly call counter and a reserve for interactive users |

> **No dummy data anywhere.** With too little history the app says *"Not enough data"* instead of inventing a number.

---

## ☁️ AWS-Native Architecture

<div align="center">

```mermaid
flowchart TD
    USER["👤 Traveller<br/>Phone · Laptop"]:::user

    subgraph PRESENT["🖥️ Presentation"]
        AMP["AWS Amplify Hosting<br/>Static site · HTTPS"]:::web
    end

    subgraph REQ["⚡ Request path"]
        GW["Amazon API Gateway<br/>HTTP API · CORS · throttling"]:::comp
        LAPI["AWS Lambda · api<br/>search · journeys · forecast"]:::comp
    end

    subgraph SCHED["⏰ Scheduled intelligence"]
        EB["Amazon EventBridge<br/>2 × rate(15 min) · 2 × cron"]:::orch
        LPOLL["Lambda · poller<br/>live delays of watched trains"]:::comp
        LCHK["Lambda · checker<br/>evaluate · decide · alert"]:::comp
        LNIGHT["Lambda · nightly<br/>truth · score · tune · forecast"]:::comp
    end

    subgraph DATA["🗄️ Data layer"]
        OBS[("DynamoDB · Observations<br/>delay per train / day / station")]:::store
        JRN[("DynamoDB · Journeys<br/>+ sparse ActiveIndex")]:::store
        META[("DynamoDB · Meta<br/>cache · model · forecasts · quota")]:::store
    end

    SNS["Amazon SNS<br/>one topic per journey"]:::orch
    MAIL["📧 Traveller's inbox<br/>alerts · all-clear · unsubscribe"]:::user
    SSM["SSM Parameter Store<br/>RailKit key (SecureString)"]:::orch
    CW["Amazon CloudWatch<br/>Logs · metrics"]:::orch
    RK["RailKit API (external)<br/>live status · history · cancellations"]:::ext

    USER --> AMP
    AMP -->|"HTTPS · JSON"| GW
    GW --> LAPI
    LAPI --> OBS
    LAPI --> JRN
    LAPI --> META
    LAPI -.->|"cached calls"| RK
    LAPI -->|"subscribe · resend"| SNS

    EB --> LPOLL
    EB --> LCHK
    EB --> LNIGHT
    LPOLL --> RK
    LNIGHT --> RK
    LPOLL --> OBS
    LNIGHT --> OBS
    LNIGHT --> META
    LCHK --> JRN
    LCHK --> META
    LCHK -->|"publish"| SNS
    SNS --> MAIL

    SSM -.->|"key at runtime"| LAPI
    LAPI -.-> CW
    LCHK -.-> CW

    classDef user  fill:#e3f2fd,stroke:#1976d2,stroke-width:2px,color:#0d1b2a
    classDef orch  fill:#fff3e0,stroke:#f57c00,stroke-width:2px,color:#3e2723
    classDef comp  fill:#f3e5f5,stroke:#7b1fa2,stroke-width:2px,color:#311b92
    classDef store fill:#e8f5e9,stroke:#388e3c,stroke-width:2px,color:#1b5e20
    classDef web   fill:#fce4ec,stroke:#c2185b,stroke-width:2px,color:#880e4f
    classDef ext   fill:#f5f5f5,stroke:#757575,stroke-width:2px,stroke-dasharray:5 5,color:#212121
```

<sub>🔵 Traveller &nbsp;·&nbsp; 🟠 AWS orchestration &amp; messaging &nbsp;·&nbsp; 🟣 Compute &nbsp;·&nbsp; 🟢 Data stores &nbsp;·&nbsp; 🩷 Presentation &nbsp;·&nbsp; ⚪ External (dashed)</sub>

</div>

### Request-to-alert sequence

```mermaid
sequenceDiagram
    autonumber
    actor T as Traveller
    participant UI as Amplify site
    participant API as API Gateway + Lambda
    participant DB as DynamoDB
    participant SNS as Amazon SNS
    participant CHK as Checker Lambda
    participant RK as RailKit API

    rect rgb(227,242,253)
    Note over T,SNS: 1 · Enter both legs
    T->>UI: Train 1 (I'm on it) + Train 2 + time I need to change
    UI->>API: POST /journeys
    API->>DB: validate legs · save journey
    API->>SNS: create topic · subscribe email
    SNS-->>T: confirmation email, click Confirm
    end

    rect rgb(255,243,224)
    Note over CHK,RK: 2 · Every 15 minutes (EventBridge)
    CHK->>DB: list active journeys
    CHK->>RK: live status (cached)
    CHK->>DB: past runs → expected arrival · miss probability
    end

    rect rgb(252,228,236)
    Note over CHK,T: 3 · Connection at risk
    CHK->>SNS: publish alert + next services
    SNS-->>T: 📧 "You may miss your connection..."
    T->>UI: open Better plans · Switch
    UI->>API: POST /journeys/{id}/accept
    end
```

### Journey lifecycle

```mermaid
stateDiagram-v2
    [*] --> Created: POST /journeys (email pending)
    Created --> Watching: SNS confirmation clicked
    Watching --> Watching: checker every 15 min, alert only when worse or changed
    Watching --> Replanned: Switch to a better plan
    Replanned --> Watching
    Watching --> Completed: last train reaches its destination
    Watching --> Stopped: Stop watching or unsubscribe link
    Completed --> TopicDeleted: nightly job after 24 h
    Stopped --> [*]
    TopicDeleted --> [*]
```

---

## 🎯 The Hard Part: When to Alert

The brief asked: *"Deciding when to send an alert when train updates are patchy and the time it takes to change platforms varies."* This is the decision the checker makes for every journey, every 15 minutes:

```mermaid
flowchart TD
    S(["⏱️ Every 15 minutes"]):::orch --> A["Evaluate each active journey<br/>live status + past runs"]:::comp
    A --> B{"Last train reached<br/>its destination?"}:::dec
    B -- yes --> Z["✅ Send 'you have arrived'<br/>mark COMPLETED · stop checks<br/>topic deleted after 24 h"]:::good
    B -- no --> C{"Current level?"}:::dec
    C -- "ON_TRACK" --> R{"An alert is<br/>still outstanding?"}:::dec
    R -- yes --> G["💚 Send ALL CLEAR"]:::good
    R -- no --> Q["🤫 Stay quiet"]:::quiet
    C -- "DELAYED · AT_RISK · BROKEN · CANCELLED" --> W{"Worse than<br/>the last alert?"}:::dec
    W -- yes --> P{"Debounce on and<br/>not a cancellation?"}:::dec
    P -- "yes · first sighting" --> H["⏳ Wait one more check<br/>ignore one-off blips"]:::quiet
    P -- "no, or confirmed" --> X["🚨 Send alert<br/>+ next services you could take"]:::bad
    W -- no --> M{"Changed by 20 min or more<br/>and 30 min cooled down?"}:::dec
    M -- yes --> U["📣 Send an update"]:::warn
    M -- no --> Q

    classDef orch  fill:#fff3e0,stroke:#f57c00,stroke-width:2px,color:#3e2723
    classDef comp  fill:#f3e5f5,stroke:#7b1fa2,stroke-width:2px,color:#311b92
    classDef dec   fill:#fffde7,stroke:#f9a825,stroke-width:2px,color:#4e342e
    classDef good  fill:#e8f5e9,stroke:#388e3c,stroke-width:2px,color:#1b5e20
    classDef bad   fill:#ffebee,stroke:#c62828,stroke-width:2px,color:#b71c1c
    classDef warn  fill:#fff3e0,stroke:#ef6c00,stroke-width:2px,color:#e65100
    classDef quiet fill:#eceff1,stroke:#607d8b,stroke-width:2px,color:#263238
```

| Hard part | How RailSarthi handles it |
| :--- | :--- |
| **Patchy updates** | Live status cached 10 min; a running train whose own provider timestamp is older than 30 min is flagged *"may be outdated"* in the app and the email; on an outage the last copy is served and marked stale; every number shows its *basis* and a confidence score |
| **Noisy feeds** | Alerts fire on *worsening* or a material change (20 min), then a 30-minute cool-down; optional **debounce** (`CONFIRM_RUNS=2`) waits for a problem to persist; recovery sends an all-clear. Cancellations are never delayed |
| **Variable change time** | You choose how long you need (10 / 15 / 25 / 40 min). It feeds the margin, the miss probability and the next-service search |
| **Thin history** | Too few past runs → *"Not enough data"*; RailKit's 3-month averages are used as a clearly labelled fallback, never a made-up default |

---

## 🧮 Models & Maths

RailSarthi uses **transparent statistics, not a black box**: every output can be traced to real recorded runs.

### 1. Expected delay at a station
For a running train currently late at station $c$, the delay expected at your station $d$ is its current delay plus the *typical change in delay* between $c$ and $d$, measured from that train's own past runs:

$$\hat{\delta}_d = \delta_c + \operatorname{median}_{r \in \text{past runs}}\left(\delta^{(r)}_d - \delta^{(r)}_c\right)$$

Not started yet → the same-weekday median (≥ 5 runs), else the all-runs median, else RailKit's 3-month average (labelled), else *Not enough data*. The range shown is the 20th-80th percentile of the sample. **Confidence** is a rough heuristic, `n/(n+8) × 1/(1+spread/60) × basis weight`, capped at 0.95. It is *not* a calibrated probability.

### 2. Will I make the connection?
With scheduled gap $g$ between Train 1 arriving and Train 2 leaving, your change time $\tau$, and Train 2's own expected departure lateness $\delta_2$:

$$\text{allowed} = g + \delta_2 - \tau \qquad \text{slack} = \text{allowed} - \hat{\delta}_1$$
$$P(\text{miss}) = \frac{\left|\{\, x \in S_1 : x > \text{allowed} \,\}\right|}{|S_1|} \quad\text{where } S_1 \text{ is the sample of Train 1's outcomes}$$

| $P(\text{miss})$ | Level |
| :-- | :-- |
| < 0.35 | ✅ OK |
| 0.35 - 0.65 | ⚠️ AT_RISK |
| ≥ 0.65 | 🚨 BROKEN |

With fewer than three samples, the level falls back to slack (negative = broken, under 10 min = at risk), and the response says so.

### 3. Next services
| Situation | Candidates |
| :-- | :-- |
| Connection broken | Trains from the change station that leave after you arrive plus your change time |
| A train is cancelled | Replacement trains from that leg's origin |
| Not yet boarded, plan not the best | Trains predicted to arrive at least 5 min earlier |

Cancelled, already-departed and already-arrived trains are never suggested. If nothing beats your plan, the app says **"your plan is already the best option"**, or *"not enough data to compare"* when that is the truth.

### 4. Self-tuning next-day forecast
$$\text{forecast}_s = \text{baseline}_s + \alpha \cdot \text{anomaly}$$

* `baseline` is the median delay at the station over the **latest 30 days**, only when **at least 15 runs** exist in that window
* `anomaly` is how much worse or better the latest day was than its own baseline
* `α` (carry-over weight) is **re-chosen every night** by replaying recent history for α ∈ {0, 0.25, 0.5, 0.75, 1} and keeping the lowest error. If carry-over does not help, α settles at 0 and the forecast is simply the recent typical delay, so the model tests the idea instead of assuming it.

```mermaid
flowchart LR
    A["📥 Observe<br/>poller records live delays<br/>while watched trains run"]:::orch --> B["🧾 Settle · 02:00 IST<br/>fetch yesterday's final delays<br/>overwrite live rows with truth"]:::comp
    B --> C["📏 Score<br/>yesterday's forecast vs reality<br/>model error vs plain baseline"]:::store
    C --> D["🎛️ Tune<br/>backtest carry-over weight α<br/>keep the best candidate"]:::comp
    D --> E["🔮 Forecast<br/>latest 30 days · at least 15 runs<br/>today 02:00 · tomorrow 21:00"]:::web
    E --> A

    classDef orch  fill:#fff3e0,stroke:#f57c00,stroke-width:2px,color:#3e2723
    classDef comp  fill:#f3e5f5,stroke:#7b1fa2,stroke-width:2px,color:#311b92
    classDef store fill:#e8f5e9,stroke:#388e3c,stroke-width:2px,color:#1b5e20
    classDef web   fill:#fce4ec,stroke:#c2185b,stroke-width:2px,color:#880e4f
```

---

## 🧰 AWS Services Matrix

| AWS Service | Role in RailSarthi | Why it fits |
| :--- | :--- | :--- |
| **Amazon API Gateway (HTTP API)** | Public REST entry point: search, journeys, alternatives, forecast, model, health | Cheap, managed, CORS and throttling built in |
| **AWS Lambda** (4 functions) | `api` serves requests; `poller` records live delays; `checker` decides and alerts; `nightly` settles, scores, tunes and forecasts | Pay only when something runs; schedules need no servers |
| **Amazon DynamoDB** (3 tables) | `Observations` run history, `Journeys` (sparse **ActiveIndex** GSI), `Meta` cache / model / forecasts / quota counter; TTL cleans old rows | On-demand scaling; the sparse index makes "list active journeys" one cheap query |
| **Amazon EventBridge** | Four schedules: checker and poller every 15 min, nightly at 02:00 IST and 21:00 IST | Native cron for Lambda, zero infrastructure |
| **Amazon SNS** | One topic per journey; email subscription with confirmation and unsubscribe link | Private per-journey delivery with no mail server |
| **AWS Systems Manager Parameter Store** | Encrypted (`SecureString`) RailKit API key, read at runtime | Key never appears in code, template or logs |
| **AWS Amplify Hosting** | HTTPS static front end with a public link | One-command publish |
| **Amazon CloudWatch** | Lambda logs and metrics | Built-in observability |
| **AWS SAM / CloudFormation + IAM** | Whole backend as code (`template.yaml`); least-privilege role per function | Reproducible deploy; a judge can run it |

External data: **[RailKit](https://railkit.in/docs)** (unofficial Indian Railways API) supplies live status, completed-run history, cancellations and 3-month delay averages.

---

## 🗄️ Data Model

| Table | Key | Holds |
| :--- | :--- | :--- |
| **Observations** | `train` + `start_date#station` | Delay (minutes), source (`live` or `history`). Final history always overwrites live rows. TTL 400 days |
| **Journeys** | `journey_id` (+ sparse GSI `ActiveIndex`) | Legs, change time, alert state, last alternatives. Leaves the index on completion |
| **Meta** | `pk` + `sk` | Tracked trains, cached provider calls, tuned model, forecasts, accuracy metrics, heartbeats, monthly call counter |

---

## 🛡️ Built for a Metered Data Source

| Protection | How |
| :--- | :--- |
| Per-10-minute limit | Sliding-window limiter (default 500 per 10 min) |
| Monthly cap | Every provider call counted in DynamoDB; background jobs stop with a **4,000-call reserve** left for users |
| Polling | Only trains in **active journeys**, only while running |
| Learning | One history call per tracked train per day, not continuous polling |
| Caching | Route 7 d · live 10 min · cancellations 30 min · trains-between 1 h · delay averages 24 h |

`GET /health` shows heartbeats and `usage.provider_calls` against the plan.

---

## 💻 Tech Stack & Repository Map

**Backend:** Python 3.12 (standard library plus boto3, zero packaged dependencies) · **Frontend:** a single accessible HTML/JS page, no build step · **IaC:** AWS SAM

```
rail-sarthi/
├── template.yaml              # AWS SAM: 3 tables, HTTP API, 4 Lambdas, 4 schedules, IAM
├── backend/                   # Lambda code
│   ├── railkit.py             #   the only file that knows RailKit's JSON shape
│   ├── predictor.py           #   delay and connection maths (pure functions)
│   ├── engine.py              #   evaluate a journey · rank next services
│   ├── forecast.py nightly.py #   recent-history forecast · backtest · self-tuning
│   ├── checker.py alerts.py   #   the alert decision loop · SNS email
│   ├── poller.py api.py       #   live recorder · HTTP handlers
│   └── store.py data.py       #   DynamoDB access · cached provider access
├── frontend/                  # static site (index.html + config.js)
├── scripts/                   # capture_payloads.py · seed.py · deploy_frontend.sh
├── tests/                     # math, parser and full-flow tests
└── docs/                      # ARCHITECTURE · API · RUNBOOK · DEPLOY_LIVE · SUBMISSION
```

---

## 🛠️ Quickstart

### Run the tests locally
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install pytest "moto[dynamodb,sns]" boto3
python -m pytest tests -q
```

### Deploy to your own AWS account
```bash
# 1. Store your RailKit key securely (never in code)
aws ssm put-parameter --name /railsarthi/railkit_api_key --type SecureString --value "$RAILKIT_API_KEY"

# 2. Deploy the backend
sam build && sam deploy --guided           # stack name e.g. railSarthi; answer y to the open-API prompts

# 3. Load 20 days of real history for your corridor (a forecast needs at least 15)
python -u scripts/seed.py --frm NDLS --to CNB --date "$(date +%F)" --days 20 --budget 600

# 4. Publish the site and get a public HTTPS link
bash scripts/deploy_frontend.sh
```
Full walkthrough with a check after every step, real end-to-end tests, and unsubscribe instructions: **[docs/DEPLOY_LIVE.md](docs/DEPLOY_LIVE.md)**.

---

## ✅ Testing

* **Unit and flow tests (50+)** cover the delay maths, the connection maths, the RailKit parser (using payloads shaped like the provider's published examples), search ranking, alerts and de-duplication, cancellation and replan, auto-stop on arrival, topic cleanup, the forecast rules and quota protection. They run against mocked AWS, so they prove the logic, not your account.
* **Deployed on real AWS** (region `ap-southeast-2`), with the end-to-end checklist in [docs/DEPLOY_LIVE.md](docs/DEPLOY_LIVE.md).

---

## 🔭 Limitations & Roadmap

| Improvement | Why it is not built yet | How it would be added |
| :--- | :--- | :--- |
| **Station-specific change times** | No open dataset of platform layouts; today you choose the time | Store per-station values in DynamoDB and feed the same connection formula |
| **Learned model (random forest / gradient boosting)** | Needs months of history, and the data plan allows 20,000 calls a month | Train nightly on Observations; adopt only if it beats today's method in the nightly backtest |
| **SMS / WhatsApp** | India requires sender registration (DLT); SNS email needs no setup | SNS SMS with a registered sender, or Amazon SES for branded email |
| **Event-driven instead of polling** | The data source has no push feed | EventBridge + SQS if a webhook or stream becomes available |
| **Login and abuse protection** | A journey link is the key today | Amazon Cognito, AWS WAF, and double opt-in email |
| **Weather and fog features** | Needs a second data source | Add as inputs to the nightly model once history exists |

**Honest notes:** predictions are statistical estimates, not guarantees. Live data comes from an unofficial provider and can lag. RailSarthi is an independent project, not affiliated with Indian Railways or IRCTC.

---

## 👥 Team

| Member | Role | GitHub |
| :--- | :--- | :--- |
| **YOUR_NAME** | Architecture, backend, AWS deployment | [@YOUR_USERNAME](https://github.com/kvg900) |

Thanks to **[RailKit](https://railkit.in)** for the data API and to **Winter Hacks** for the challenge.

---