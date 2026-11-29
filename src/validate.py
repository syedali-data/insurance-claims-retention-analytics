#!/usr/bin/env python3
"""
Run the source-to-warehouse reconciliation (sql/04_reconciliation.sql) and write
reports/reconciliation_report.md. Exits with code 1 if any check fails, so a scheduler
(cron, Airflow, ADF, Power Automate) can stop the refresh before bad numbers reach a report.

Usage:  python src/validate.py
"""
import sys
from datetime import datetime
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    con = duckdb.connect(str(ROOT / "warehouse" / "insurance.duckdb"), read_only=True)
    df = con.sql((ROOT / "sql" / "04_reconciliation.sql").read_text()).df()
    con.close()
    passed = (df.status == "PASS").sum()
    lines = [
        "# Reconciliation Report",
        "",
        f"_Run {datetime.now():%Y-%m-%d %H:%M} by `src/validate.py` using `sql/04_reconciliation.sql`._",
        "",
        f"**{passed} of {len(df)} checks passed.** Explained differences are records the pipeline removed on purpose "
        "(merged duplicate customers, duplicate card charges, payments against non-existent invoices).",
        "",
        "| Area | Check | Source | Warehouse | Explained diff. | Unexplained diff. | Status |",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for r in df.itertuples():
        lines.append(f"| {r.area} | {r.check_name} | {r.source_value:,.2f} | {r.warehouse_value:,.2f} | "
                     f"{r.explained_difference:,.2f} | {r.unexplained_difference:,.2f} | {r.status} |")
    (ROOT / "reports" / "reconciliation_report.md").write_text("\n".join(lines) + "\n")
    print(df[["area", "check_name", "unexplained_difference", "status"]].to_string(index=False))
    print(f"\n{passed}/{len(df)} reconciliation checks passed")
    return 0 if passed == len(df) else 1


if __name__ == "__main__":
    sys.exit(main())
