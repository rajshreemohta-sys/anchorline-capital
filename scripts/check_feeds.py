"""Print which of the six news sources are alive. Alpaca needs ALPACA_KEY/ALPACA_SECRET in the environment."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ANCHORLINE_TEST", "1")

from app import news  # noqa: E402

for name, fn in news.FETCHERS.items():
    try:
        items = fn()
        mapped = sum(1 for i in items if news.map_tickers(i["headline"] + " " + i.get("summary", ""), i.get("carried")))
        print(f"{name:12s} ALIVE  {len(items):3d} items, {mapped:2d} map to the 60-name list")
    except Exception as e:
        print(f"{name:12s} DEAD   {type(e).__name__}: {str(e)[:120]}")
