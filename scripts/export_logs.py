"""Export every log table to CSV and one JSON file in ./exports. Uses DATABASE_URL like the app."""
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db  # noqa: E402
from app.main import EXPORT_TABLES  # noqa: E402

out = Path("exports")
out.mkdir(exist_ok=True)
everything = {}
for t in EXPORT_TABLES:
    rows = db.query(f"SELECT * FROM {t} ORDER BY 1")
    everything[t] = rows
    if rows:
        with open(out / f"{t}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
(out / "all_logs.json").write_text(json.dumps(everything, default=str, indent=1))
print("wrote", out.resolve())
