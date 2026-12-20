"""All configuration. Everything is overridable by environment variable."""
import os


def _e(k, d=""):
    return os.environ.get(k, d)


def _i(k, d):
    return int(_e(k, str(d)))


def _f(k, d):
    return float(_e(k, str(d)))


# --- AWS resources (injected by template.yaml) ---
OBS_TABLE = _e("OBS_TABLE", "rs-observations")
JOURNEY_TABLE = _e("JOURNEY_TABLE", "rs-journeys")
META_TABLE = _e("META_TABLE", "rs-meta")
TOPIC_PREFIX = _e("TOPIC_PREFIX", "rs-")
APP_URL = _e("APP_URL", "")

# --- RailKit provider (the ONLY external data source) ---
RAILKIT_BASE_URL = _e("RAILKIT_BASE_URL", "https://api.railkit.in").rstrip("/")
RAILKIT_API_KEY = _e("RAILKIT_API_KEY")              # local use
RAILKIT_API_KEY_PARAM = _e("RAILKIT_API_KEY_PARAM")  # SSM SecureString name (deployed)
RAILKIT_AUTH_HEADER = _e("RAILKIT_AUTH_HEADER", "x-api-key")
RAILKIT_DATE_FMT = _e("RAILKIT_DATE_FMT", "%d-%m-%Y")   # RailKit uses DD-MM-YYYY
PATHS = {
    "info": _e("RK_PATH_INFO", "/api/v1/trains/{train}/info"),
    "live": _e("RK_PATH_LIVE", "/api/v1/trains/{train}/live/{date}"),   # v1 (NTES) has per-station delays
    "delays": _e("RK_PATH_DELAYS", "/api/v1/trains/{train}/delays"),
    "cancelled": _e("RK_PATH_CANCELLED", "/api/v1/trains/cancelled"),
    "history": _e("RK_PATH_HISTORY", "/api/v1/trains/{train}/history/{date}"),
    "between": _e("RK_PATH_BETWEEN", "/api/v1/trains/between/{frm}/{to}"),
}

# --- Prediction / alerting tunables ---
MIN_SAMPLES = _i("MIN_SAMPLES", 5)        # below this: "insufficient_data", never a guess
HISTORY_DAYS = _i("HISTORY_DAYS", 30)     # how far back the predictor looks
MIN_TRANSFER = _i("MIN_TRANSFER", 15)     # minutes needed to change trains
BOARD_BUFFER = _i("BOARD_BUFFER", 30)     # minutes to reach the platform
DELAY_ALERT_MIN = _i("DELAY_ALERT_MIN", 30)
P_RISK = _f("P_RISK", 0.35)               # miss probability => AT_RISK
P_BROKEN = _f("P_BROKEN", 0.65)           # miss probability => BROKEN
MIN_GAIN = _i("MIN_GAIN", 5)              # alternative must arrive this much earlier
COOLDOWN_MIN = _i("COOLDOWN_MIN", 30)
MATERIAL_CHANGE_MIN = _i("MATERIAL_CHANGE_MIN", 20)
CHECK_WINDOW_H = _i("CHECK_WINDOW_H", 36)  # only watch journeys this close to departure
ALERT_WHEN_CHOSEN_IS_BEST = _e("ALERT_WHEN_CHOSEN_IS_BEST", "true") == "true"

# --- Caching / polling ---
LIVE_TTL = _i("LIVE_TTL", 600)
INFO_TTL = _i("INFO_TTL", 7 * 86400)
BETWEEN_TTL = _i("BETWEEN_TTL", 3600)
DELAYS_TTL = _i("DELAYS_TTL", 86400)
CANCEL_TTL = _i("CANCEL_TTL", 1800)

# --- Provider quota protection (RailKit plans cap monthly calls and calls per 10 minutes) ---
RATE_PER_10MIN = _i("RATE_PER_10MIN", 500)     # stay under the plan's per-10-minute limit (600 on yours)
RATE_MAX_WAIT = _i("RATE_MAX_WAIT", 20)        # seconds a call may wait for a rate slot before failing
USAGE_TRACKING = _e("USAGE_TRACKING", "true") == "true"
MONTHLY_BUDGET = _i("MONTHLY_BUDGET", 20000)   # your plan's monthly request cap
USER_RESERVE = _i("USER_RESERVE", 4000)        # background jobs stop this far below the cap, saving the rest for users
POLL_ALL_TRACKED = _e("POLL_ALL_TRACKED", "false") == "true"   # false = poll only trains in active journeys
POLL_BEFORE_MIN = _i("POLL_BEFORE_MIN", 120)   # start polling a train this long before it departs
POLL_AFTER_MIN = _i("POLL_AFTER_MIN", 240)     # keep polling this long after its scheduled arrival
MAX_TRACKED = _i("MAX_TRACKED", 60)       # trains the poller/nightly job will cover
CATCHUP_CALLS = _i("CATCHUP_CALLS", 40)   # backfill calls per nightly run
CATCHUP_DAYS = _i("CATCHUP_DAYS", 14)
DEFAULT_ALPHA = _f("DEFAULT_ALPHA", 0.5)  # used until the backtest has enough cases
MIN_BACKTEST_CASES = _i("MIN_BACKTEST_CASES", 10)

# --- Freshness, search and completion ---
LIVE_STALE_MIN = _i("LIVE_STALE_MIN", 30)         # warn if the provider's own last update is older than this
MAX_SEARCH_TRAINS = _i("MAX_SEARCH_TRAINS", 60)   # trains evaluated per search
SEARCH_DEADLINE = _i("SEARCH_DEADLINE", 22)       # seconds; API Gateway cuts off at 30, so stop early and say so
ALTS_TTL = _i("ALTS_TTL", 600)                    # reuse computed alternatives for this long (saves provider calls)
CLEANUP_AFTER_H = _i("CLEANUP_AFTER_H", 24)       # delete a finished journey's SNS topic this long after arrival

# --- Forecast history rule (recent data only, and enough of it) ---
MIN_HISTORY_DAYS = _i("MIN_HISTORY_DAYS", 15)        # a forecast needs at least this many past runs...
FORECAST_WINDOW_DAYS = _i("FORECAST_WINDOW_DAYS", 30)  # ...inside this many most recent days
BACKTEST_MIN_RUNS = _i("BACKTEST_MIN_RUNS", 5)       # alpha tuning replays history, so it may use a lower bar

# --- Alert debounce for patchy updates: a worse level must persist this many checker runs before the first alert ---
CONFIRM_RUNS = _i("CONFIRM_RUNS", 1)                 # 1 = alert immediately (demo); 2 = ignore one-off blips (production)
