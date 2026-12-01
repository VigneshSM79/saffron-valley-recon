"""Command line: python run.py [data_dir] -> writes matches.csv, ageing.csv,
friday_payment_run.csv (and customer_summary.csv) to the repo root."""
import json
import sys
from pathlib import Path

from recon.engine import run_all

root = Path(__file__).parent
data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "data"
out = run_all(data_dir)
out["matches"].to_csv(root / "matches.csv", index=False)
out["ageing"].to_csv(root / "ageing.csv", index=False)
out["payment_run"].to_csv(root / "friday_payment_run.csv", index=False)
out["customers"].to_csv(root / "customer_summary.csv", index=False)
print(json.dumps({"headline": out["headline"], "dso": out["dso"],
                  "payment_summary": out["payment_summary"]}, indent=2))
print("\nData issues:")
for i in out["data_issues"]:
    print(" -", i)
