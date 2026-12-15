"""Environment, hard-coded constants, the 60-name allowlist and the keyword to ticker table.

Hard-coded safety limits live here. Nothing that arrives by email can change them.
"""
from __future__ import annotations

import os
import re
from datetime import date

def _load_dotenv() -> None:
    """Local runs only: read .env if present. Real environment variables always win. Skipped in tests."""
    if os.environ.get("ANCHORLINE_TEST") == "1":
        return
    f = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if not os.path.exists(f):
        return
    for line in open(f, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if v and k.strip() not in os.environ:
            os.environ[k.strip()] = v


_load_dotenv()

# --- constants (not env, not changeable by email) -------------------------------------------
REPORT_TO = "squad_1@pg27.mesaschool.co"
ALLOWED_SENDER = "squad_1@pg27.mesaschool.co"

STARTING_EQUITY = 100_000.0
FAMILIES = 14
TARGET_CLOSED_TRADES = 20

PILOT_FIRST_DAY = date(2026, 12, 14)
PILOT_LAST_DAY = date(2026, 12, 18)

HARD_MAX_POSITION_PCT = 10.0      # single-name ceiling
HARD_MAX_HOLD_DAYS = 3            # trading days, entry day counted as day 1
MIN_PRICE, MAX_PRICE = 5.0, 500.0
MIN_AVG_VOLUME = 1_000_000
MIN_SOURCE_WEIGHT = 0.20
OPEN_SKIP_MINUTES = 5             # no new orders in the first 5 minutes after the open
NO_NEW_OPEN_LAST_MINUTES = 20     # no new orders in the last 20 minutes of the session
FRIDAY_FLATTEN_MINUTES_BEFORE_CLOSE = 10   # 15:50 ET on a normal close
HOLD1_EXIT_MINUTES_BEFORE_CLOSE = 15       # 15:45 ET on a normal close

TICK_SECONDS = 300
INGEST_SECONDS = 900
INBOX_SECONDS = 300
REPORT_HOUR_IST = 19

# --- source starting weights ----------------------------------------------------------------
SOURCES: dict[str, dict] = {
    "edgar": {"label": "SEC EDGAR 8-K", "weight": 0.90},
    "alpaca": {"label": "Alpaca news", "weight": 0.70},
    "prnewswire": {"label": "PR Newswire", "weight": 0.65},
    "cnbc": {"label": "CNBC", "weight": 0.60},
    "marketwatch": {"label": "MarketWatch", "weight": 0.55},
    "yahoo": {"label": "Yahoo Finance", "weight": 0.50},
}

RSS_FEEDS = {
    "prnewswire": ["https://www.prnewswire.com/rss/news-releases-list.rss"],
    "cnbc": [
        "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        "https://www.cnbc.com/id/15839135/device/rss/rss.html",
    ],
    "marketwatch": [
        "https://feeds.content.dowjones.io/public/rss/mw_topstories",
        "https://feeds.content.dowjones.io/public/rss/mw_marketpulse",
    ],
    "yahoo": [],  # filled below: ten tickers per feed, the generic index URL no longer exists
}
EDGAR_CURRENT_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&company=&dateb="
    "&owner=include&start=0&count=100&output=atom"
)
EDGAR_TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
ALPACA_DATA_URL = "https://data.alpaca.markets"

# --- the 60-name allowlist: (ticker, display name, keywords) --------------------------------
# Keywords are matched with word boundaries. Single capitalised words are matched case-sensitively
# so "target price" does not map to Target and "meta" does not map to Meta.
_ALLOW = [
    ("AAPL", "Apple", ["Apple Inc", "Apple"]),
    ("MSFT", "Microsoft", ["Microsoft"]),
    ("NVDA", "Nvidia", ["Nvidia", "NVIDIA"]),
    ("GOOGL", "Alphabet", ["Alphabet", "Google"]),
    ("AMZN", "Amazon", ["Amazon"]),
    ("META", "Meta Platforms", ["Meta Platforms", "Facebook", "Instagram", "Meta"]),
    ("TSLA", "Tesla", ["Tesla"]),
    ("AVGO", "Broadcom", ["Broadcom"]),
    ("ORCL", "Oracle", ["Oracle"]),
    ("CRM", "Salesforce", ["Salesforce"]),
    ("ADBE", "Adobe", ["Adobe"]),
    ("AMD", "Advanced Micro Devices", ["Advanced Micro Devices", "AMD"]),
    ("INTC", "Intel", ["Intel Corp", "Intel"]),
    ("CSCO", "Cisco", ["Cisco"]),
    ("QCOM", "Qualcomm", ["Qualcomm"]),
    ("NFLX", "Netflix", ["Netflix"]),
    ("IBM", "IBM", ["IBM", "International Business Machines"]),
    ("TXN", "Texas Instruments", ["Texas Instruments"]),
    ("MU", "Micron", ["Micron"]),
    ("UBER", "Uber", ["Uber"]),
    ("JPM", "JPMorgan Chase", ["JPMorgan", "JP Morgan"]),
    ("BAC", "Bank of America", ["Bank of America"]),
    ("WFC", "Wells Fargo", ["Wells Fargo"]),
    ("CMCSA", "Comcast", ["Comcast"]),
    ("MS", "Morgan Stanley", ["Morgan Stanley"]),
    ("V", "Visa", ["Visa Inc", "Visa"]),
    ("GM", "General Motors", ["General Motors"]),
    ("AXP", "American Express", ["American Express"]),
    ("C", "Citigroup", ["Citigroup", "Citi"]),
    ("PYPL", "PayPal", ["PayPal"]),
    ("JNJ", "Johnson & Johnson", ["Johnson & Johnson", "Johnson and Johnson"]),
    ("UNH", "UnitedHealth", ["UnitedHealth"]),
    ("PFE", "Pfizer", ["Pfizer"]),
    ("MRK", "Merck", ["Merck"]),
    ("ABBV", "AbbVie", ["AbbVie"]),
    ("ABT", "Abbott", ["Abbott Laboratories", "Abbott"]),
    ("BMY", "Bristol Myers Squibb", ["Bristol Myers", "Bristol-Myers"]),
    ("AMGN", "Amgen", ["Amgen"]),
    ("F", "Ford", ["Ford Motor", "Ford"]),
    ("WMT", "Walmart", ["Walmart"]),
    ("HD", "Home Depot", ["Home Depot"]),
    ("MCD", "McDonald's", ["McDonald's", "McDonalds"]),
    ("NKE", "Nike", ["Nike"]),
    ("SBUX", "Starbucks", ["Starbucks"]),
    ("KO", "Coca-Cola", ["Coca-Cola", "Coca Cola"]),
    ("PEP", "PepsiCo", ["PepsiCo", "Pepsi"]),
    ("PG", "Procter & Gamble", ["Procter & Gamble", "Procter and Gamble"]),
    ("DIS", "Disney", ["Walt Disney", "Disney"]),
    ("TGT", "Target", ["Target Corp", "Target Corporation"]),
    ("LOW", "Lowe's", ["Lowe's", "Lowes"]),
    ("XOM", "Exxon Mobil", ["Exxon"]),
    ("CVX", "Chevron", ["Chevron"]),
    ("COP", "ConocoPhillips", ["ConocoPhillips"]),
    ("BA", "Boeing", ["Boeing"]),
    ("CAT", "Caterpillar", ["Caterpillar"]),
    ("GE", "GE Aerospace", ["GE Aerospace", "General Electric"]),
    ("UPS", "UPS", ["United Parcel Service", "UPS"]),
    ("HON", "Honeywell", ["Honeywell"]),
    ("T", "AT&T", ["AT&T"]),
    ("VZ", "Verizon", ["Verizon"]),
]

ALLOWLIST: list[str] = [t for t, _, _ in _ALLOW]
RSS_FEEDS["yahoo"] = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=" + ",".join(ALLOWLIST[i:i + 10]) + "&region=US&lang=en-US"
    for i in range(0, len(ALLOWLIST), 10)
]
COMPANY_NAMES: dict[str, str] = {t: n for t, n, _ in _ALLOW}
assert len(ALLOWLIST) == 60 and len(set(ALLOWLIST)) == 60, "allowlist must be 60 unique tickers"

KEYWORD_TABLE: list[tuple[re.Pattern, str]] = []
for _t, _n, _kws in _ALLOW:
    for _kw in _kws:
        KEYWORD_TABLE.append((re.compile(r"(?<![\w])" + re.escape(_kw) + r"(?![\w])"), _t))

# --- config knobs ---------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "max_position_pct": 10,
    "cash_floor_pct": 20,
    "max_open_positions": 10,
    "max_hold_days": 3,
    "min_confidence": 0.50,
    "trade_size_pct": 5,
    "daily_trade_cap": 6,
    "paused": False,
    "watchlist_only": None,
    "blocked_tickers": [],
    "stop_loss_pct": 3,
    "take_profit_pct": 5,
}

# knob -> (kind, lo, hi, description for the email parser)
KNOBS = {
    "max_position_pct": ("int", 1, 10, "largest share of the portfolio one stock may be, in percent (1 to 10)"),
    "cash_floor_pct": ("int", 10, 80, "minimum cash kept after any order, percent of portfolio (10 to 80)"),
    "max_open_positions": ("int", 1, 10, "most positions open at once (1 to 10)"),
    "max_hold_days": ("int", 1, 3, "trading days a position may be held (1 to 3)"),
    "min_confidence": ("float", 0.30, 0.90, "minimum model confidence to trade, 0.30 to 0.90"),
    "trade_size_pct": ("int", 1, 5, "size of each new position, percent of portfolio (1 to 5)"),
    "daily_trade_cap": ("int", 1, 6, "most new positions per day (1 to 6)"),
    "paused": ("bool", None, None, "true to pause new trades, false to resume"),
    "watchlist_only": ("tickers", None, None, "trade only these tickers (from the 60-name list); none to clear"),
    "blocked_tickers": ("tickers", None, None, "never trade these tickers (from the 60-name list); none to clear"),
    "stop_loss_pct": ("int", 1, 3, "stop loss, percent below entry (1 to 3, can only tighten)"),
    "take_profit_pct": ("int", 1, 5, "take profit, percent above entry (1 to 5)"),
}


# --- environment ----------------------------------------------------------------------------
def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_float(name: str, default: float = 0.0) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


SECRET_ENV_NAMES = [
    "ALPACA_KEY", "ALPACA_SECRET", "LLM_API_KEY", "MAIL_APP_PASSWORD", "DATABASE_URL", "TICK_TOKEN",
]


def scrub(text: object) -> str:
    """Remove any secret value from a string before it reaches a log, email or exception."""
    s = str(text)
    for n in SECRET_ENV_NAMES:
        v = os.environ.get(n, "")
        if v and len(v) >= 6:
            s = s.replace(v, "***")
    s = re.sub(r"(key=|api_key=|token=)[^&\s]+", r"\1***", s)
    return s
