#!/usr/bin/env python3
"""
Run the whole pipeline end to end (about 1-2 minutes on a laptop):

    1. generate synthetic source extracts       src/generate_data.py
    2. ETL into the DuckDB warehouse            src/etl_pipeline.py   (+ sql/01, sql/02)
    3. reconcile source vs warehouse            src/validate.py       (stops here on any FAIL)
    4. answer business questions in SQL         src/run_sql_analysis.py
    5. build the automated Excel KPI pack       src/build_kpi_report.py
    6. export the star schema for Power BI      src/export_powerbi.py
    7. execute the analysis notebooks           notebooks/*.ipynb      (skip with --no-notebooks)

Usage:
    python run_all.py
    python run_all.py --no-notebooks
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STEPS = [
    ("Generate source data", ["src/generate_data.py"]),
    ("ETL + warehouse build", ["src/etl_pipeline.py"]),
    ("Reconciliation", ["src/validate.py"]),
    ("SQL analysis", ["src/run_sql_analysis.py"]),
    ("Excel KPI pack", ["src/build_kpi_report.py"]),
    ("Power BI export", ["src/export_powerbi.py"]),
]
NOTEBOOKS = ["notebooks/01_eda_business_insights.ipynb", "notebooks/02_retention_model.ipynb"]


def run(label, args):
    print(f"\n=== {label} ===", flush=True)
    t = time.time()
    res = subprocess.run([sys.executable, *args], cwd=ROOT)
    if res.returncode != 0:
        sys.exit(f"\n'{label}' failed (exit {res.returncode}). Pipeline stopped.")
    print(f"--- {label}: {time.time() - t:.1f}s")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-notebooks", action="store_true", help="skip executing the Jupyter notebooks")
    a = ap.parse_args()
    for label, args in STEPS:
        run(label, args)
    if not a.no_notebooks:
        for nb in NOTEBOOKS:
            run(f"Execute {nb}", ["-m", "jupyter", "nbconvert", "--to", "notebook", "--execute", "--inplace", nb])
    print("\nDone. Start with README.md, then reports/ and notebooks/.")


if __name__ == "__main__":
    main()
