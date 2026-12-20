#!/usr/bin/env python3
"""STEP 3 - give the system real history on day 1 instead of waiting weeks.
Finds every train on a corridor, registers it for tracking, then backfills past days from
RailKit's history endpoint into your DynamoDB Observations table.

  export RAILKIT_API_KEY=...   # base URL defaults to https://api.railkit.in
  export OBS_TABLE=<from stack output> META_TABLE=<from stack output> AWS_DEFAULT_REGION=ap-south-1
  python scripts/seed.py --frm NDLS --to CNB --date 2026-12-18 --days 20
"""
import argparse, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import config, nightly, railkit, store  # noqa: E402
from util import add_days, today_ist  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--frm", required=True)
ap.add_argument("--to", required=True)
ap.add_argument("--date", required=True)
ap.add_argument("--days", type=int, default=20)
ap.add_argument("--budget", type=int, default=400, help="max provider calls for this run")
a = ap.parse_args()
railkit.set_background(True)        # respects the monthly budget reserve
config.RATE_MAX_WAIT = 700          # a long seed may wait for the 10-minute rate window instead of failing

trains = [t["train_no"] for t in railkit.get_between(a.frm, a.to, a.date)]
print(f"{len(trains)} trains on {a.frm}->{a.to}: {trains}")
budget = a.budget
for t in trains:
    store.track(t, "seed")
    print(f"  {t} ", end="", flush=True)
    used = nightly.backfill_train(t, add_days(today_ist(), -1), a.days, budget, progress=True)
    budget -= used
    print(f" {used} calls, budget left {budget}")
    if budget <= 0:
        print("budget exhausted - rerun to continue (already-stored days are skipped)")
        break
