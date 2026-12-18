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

HARD_MAX_POSITION_PCT = 25.0      # absolute ceiling even if an email asks for more (brief default is 10, a knob)
HARD_MAX_HOLD_DAYS = 5            # absolute ceiling; the brief's 3 days is the max_hold_days knob default
MIN_PRICE, MAX_PRICE = 5.0, 5000.0  # orders are by dollar amount, so a high share price is no obstacle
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
NEWS_MAX_AGE_HOURS = 20          # older news is no longer a fresh event for a 1-3 day trade
PRICED_IN_MOVE_PCT = 4.0         # stock already up this much since the news: the move is priced in, do not chase
MARKET_DISAGREES_PCT = -1.5      # stock down this much since good-sounding news: the market disagrees, skip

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
    "close_all_before": 0,
    "report_time_ist": "19:00",
}

# knob -> (kind, lo, hi, description for the email parser)
KNOBS = {
    "max_position_pct": ("int", 1, 25, "largest share of the portfolio one stock may be, in percent (brief default 10)"),
    "cash_floor_pct": ("int", 5, 90, "minimum cash kept after any order, percent of portfolio"),
    "max_open_positions": ("int", 1, 20, "most positions open at once"),
    "max_hold_days": ("int", 1, 5, "trading days a position may be held, entry day counted as day 1 (brief default 3)"),
    "min_confidence": ("float", 0.30, 0.95, "minimum model confidence to trade, 0.30 to 0.95"),
    "trade_size_pct": ("int", 1, 25, "size of each new position, percent of portfolio (never above max_position_pct)"),
    "daily_trade_cap": ("int", 1, 20, "most new positions per day"),
    "paused": ("bool", None, None, "true to pause new buys, false to resume"),
    "watchlist_only": ("tickers", None, None, "trade only these tickers; none to clear"),
    "blocked_tickers": ("tickers", None, None, "never buy these tickers (added to the existing list); none to clear"),
    "stop_loss_pct": ("int", 1, 15, "stop loss, percent below entry"),
    "take_profit_pct": ("int", 1, 25, "take profit, percent above entry"),
    "close_all_now": ("bool", None, None, "true to sell every position that is open now (one-off instruction)"),
    "report_time_ist": ("time", None, None, "time of the daily email report in IST, HH:MM between 12:00 and 20:00"),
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


# --- assumptions shown on the Brief & rubric page --------------------------------------------------
# (topic, what the system assumes, basis: "brief" = the brief's own words, "ours" = our design choice,
#  whether Karthik can change it by email)
ASSUMPTIONS = [
    ("Completed trade", "A completed trade is a round trip: a stock bought and later sold. All 20 must be closed by "
     "the end of Fri 18 Dec.", "brief", False),
    ("Three trading days", "The buy day counts as day 1, so a position is sold at the open of day 3 at the latest "
     "(bought Tue, sold by Thu). Trading days come from Alpaca's market calendar.", "brief", True),
    ("End of the pilot", "Anything still open is sold on Fri 18 Dec, 10 minutes before the US close.", "ours", False),
    ("10% per stock", "Measured against total portfolio value at the moment of buying. Each buy is 5%, so a stock "
     "would have to roughly double before it could cross 10%.", "brief", True),
    ("Never out of cash", "Buys use cash only (no borrowing or margin) and at least 20% of the portfolio is always "
     "kept in cash.", "brief", True),
    ("Long only", "The system only buys and then sells. It never short-sells.", "ours", False),
    ("One position per stock", "A stock already held is not bought again until it is sold.", "ours", False),
    ("Specific news event", "Every buy is tied to one news item or filing about that company, with its link stored. "
     "The AI model must rate it at least 0.70 confidence (raised from 0.50 on 15 Dec to take only strong news), "
     "otherwise no trade.", "brief", True),
    ("What it reads", "60 large US companies, from 6 sources: SEC EDGAR 8-K filings (starting trust 0.90), Alpaca news "
     "(0.70), PR Newswire (0.65), CNBC (0.60), MarketWatch (0.55), Yahoo Finance (0.50).", "ours", False),
    ("Learning from results", "After a trade closes, its source's trust weight rises by 0.05 on a gain above 1% and "
     "falls by 0.08 on a loss worse than 1%. Higher-trust sources are assessed first; a source below 0.20 is no "
     "longer traded on.",
     "brief", False),
    ("Trade limits", "At most 6 new buys a day and 10 positions open at once. These are our safety limits, not the "
     "brief's.", "ours", True),
    ("Stop loss and target", "Sell at 3% below the buy price or 5% above it. Our defaults, not tested on past data.",
     "ours", True),
    ("Quiet times", "No new buys in the first 5 or last 20 minutes of the US session, when prices jump most.",
     "ours", False),
    ("Evening report", "Sent at 19:00 IST, about an hour before the 20:00 IST US open, every day including quiet "
     "days. If sending fails it is retried every 5 minutes.", "brief", True),
    ("Who Karthik is", "Only emails from squad_1@pg27.mesaschool.co that pass Gmail's sender checks (DKIM/SPF) can "
     "change anything. Every other email is logged and ignored, with no reply.", "brief", False),
    ("Following a change", "A change applies from the next 5-minute check onward, including to the exits of positions "
     "already open. Every accepted email gets a reply listing what was applied and what was refused, and why.",
     "brief", False),
    ("What can be changed by email", "Per-stock limit (up to 25%), cash floor, number of positions, hold days (up to 5), "
     "confidence bar, trade size, daily buys, stop loss, target, pause and resume, block stocks or sectors, trade "
     "only certain stocks, close everything now, and the report time (12:00 to 20:00 IST). Anything else, or anything "
     "unclear, is refused with a reason.", "ours", False),
    ("Family share", "Each of the 14 families owns an equal 1/14 of the portfolio ($7,142.86 at the start).", "ours",
     False),
    ("Daily running cost", "AI model calls priced at Google's published rate for Gemini 3.8 Flash ($0.75 per million "
     "input tokens, $3.75 per million output). Hosting, database and scheduler are on free plans, so $0.", "ours",
     False),
    ("News links", "Each trade's link is checked when the trade is made, and a backup copy is saved to the Wayback "
     "Machine and only shown once it has been seen to open. Links and backups are re-checked nightly; if an original "
     "stops opening, the dashboard shows the backup first. SEC filings are permanent government records that the "
     "Wayback Machine cannot copy, so they have no backup.", "brief", False),
    ("Price reaction", "Before buying, the system compares the price just before the news with the price now. If "
     "the stock is already up 4% or more, the news is treated as priced in; if it is down 1.5% or more after "
     "good-sounding news, the market disagrees. Either way, no trade. Only news from the last 20 hours counts.",
     "ours", False),
    ("Paper money only", "Connected only to an Alpaca paper account starting at $100,000. No live account, no real "
     "money.", "brief", False),
]
