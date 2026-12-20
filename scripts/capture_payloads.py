#!/usr/bin/env python3
"""STEP 1 - sanity-check the adapter against YOUR key before deploying. Calls every RailKit endpoint
the system uses, saves the RAW responses to ./captured/, then shows what backend/railkit.py parsed.
(railkit.py is written to RailKit's published reference, whose samples are 'illustrative', so this
confirms real payloads parse. If a field prints empty, fix KEYS in backend/railkit.py.)

  export RAILKIT_API_KEY=...            # base URL defaults to https://api.railkit.in
  python scripts/capture_payloads.py --train 12952 --frm NDLS --to CNB --date 2026-12-18
Use a date from today back to 5 days ago (the live endpoint's window); the history endpoint only
has COMPLETED journeys, so pick a date at least 2 days back if you want history to return data.
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import railkit  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--train", required=True)
ap.add_argument("--frm", required=True)
ap.add_argument("--to", required=True)
ap.add_argument("--date", required=True, help="YYYY-MM-DD (train START date for live/history)")
a = ap.parse_args()
os.makedirs("captured", exist_ok=True)

calls = {
    "info": railkit._url("info", train=a.train),
    "live": railkit._url("live", train=a.train, date=railkit._fmt_date(a.date)),
    "history": railkit._url("history", train=a.train, date=railkit._fmt_date(a.date)),
    "between": railkit._url("between", query={"date": railkit._fmt_date(a.date)}, frm=a.frm, to=a.to),
    "delays": railkit._url("delays", train=a.train),
    "cancelled": railkit._url("cancelled"),
}
for name, url in calls.items():
    try:
        raw = railkit._request(url)
        json.dump(raw, open(f"captured/{name}.json", "w"), indent=2)
        top = list(raw.keys()) if isinstance(raw, dict) else f"list[{len(raw)}]"
        print(f"[ok]   {name:8} saved captured/{name}.json  top-level: {top}")
    except Exception as e:
        print(f"[FAIL] {name:8} {e}")

print("\n--- what railkit.py parsed ---")
for label, fn in [("info", lambda: railkit.get_info(a.train)),
                  ("live", lambda: railkit.get_live(a.train, a.date)),
                  ("history", lambda: railkit.get_history(a.train, a.date)),
                  ("between", lambda: railkit.get_between(a.frm, a.to, a.date)),
                  ("delays", lambda: railkit.get_delay_stats(a.train)),
                  ("cancelled", lambda: railkit.get_cancelled())]:
    try:
        r = fn()
        if isinstance(r, dict) and "stops" in r:
            print(f"{label}: status={r.get('status')} stops={len(r['stops'])}")
            for s in r["stops"][:3]:
                print("   ", s)
            if r["stops"] and all(s["delay"] is None for s in r["stops"]) and label != "info":
                print("   WARNING: no delays parsed - check KEYS['delay'], KEYS['aarr'], KEYS['adep']")
        elif label == "delays":
            print(f"delays: runs={r['runs']} stations={len(r['stations'])}")
        elif label == "cancelled":
            print(f"cancelled: full={len(r['full'])} partial={len(r['partial'])} complete={r['complete']}")
        else:
            print(f"{label}: {r[:5]}")
    except Exception as e:
        print(f"{label}: PARSE FAILED -> {e}")
