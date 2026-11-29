#!/usr/bin/env python3
"""
Upload the generated source extracts (data/raw/) to the ADLS Gen2 landing zone, in the layout
the bronze notebook expects:

    lake/landing/<system>/<table>/ingest_date=YYYY-MM-DD/<file>.csv

Each upload is a new "delivery". Auto Loader picks up only the new files; silver reads the latest one.

Sign in first with the Azure CLI (`az login`); your account needs the "Storage Blob Data Contributor"
role on the storage account (azure/README.md, step 2).

Usage:
    pip install -r azure/requirements-cloud.txt
    python azure/scripts/upload_raw_to_adls.py --account stinsurancedemo01
    python azure/scripts/upload_raw_to_adls.py --account stinsurancedemo01 --date 2026-12-02
    python azure/scripts/upload_raw_to_adls.py --account x --dry-run       # show what would be uploaded
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"

# local extract -> landing folder (must match SOURCES in notebooks/01_bronze_ingest.py)
LANDING = {
    "crm/customers.csv": "crm/customers",
    "policy_admin/policies.csv": "policy_admin/policies",
    "policy_admin/policy_renewals.csv": "policy_admin/policy_renewals",
    "product_catalog/products.csv": "product_catalog/products",
    "distribution/agents.csv": "distribution/agents",
    "billing/invoices.csv": "billing/invoices",
    "payments/payments.csv": "payments/payments",
    "claims/claims.csv": "claims/claims",
    "contact_centre/interactions.csv": "contact_centre/interactions",
}


def plan(ingest_date: str) -> list[tuple[Path, str]]:
    missing = [rel for rel in LANDING if not (RAW / rel).exists()]
    if missing:
        sys.exit(f"Missing local extracts {missing}. Run `python run_all.py --no-notebooks` first.")
    return [(RAW / rel, f"landing/{folder}/ingest_date={ingest_date}/{Path(rel).name}")
            for rel, folder in LANDING.items()]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--account", required=True, help="ADLS Gen2 storage account name")
    ap.add_argument("--container", default="lake")
    ap.add_argument("--date", default=dt.date.today().isoformat(), help="ingest date folder (default: today)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan without uploading")
    args = ap.parse_args()
    dt.date.fromisoformat(args.date)  # validate

    uploads = plan(args.date)
    if args.dry_run:
        for src, dest in uploads:
            print(f"{src.relative_to(ROOT)}  ->  {args.container}/{dest}  ({src.stat().st_size / 1e6:.1f} MB)")
        return

    from azure.identity import DefaultAzureCredential
    from azure.storage.filedatalake import DataLakeServiceClient

    service = DataLakeServiceClient(f"https://{args.account}.dfs.core.windows.net",
                                    credential=DefaultAzureCredential())
    fs = service.get_file_system_client(args.container)
    for src, dest in uploads:
        with src.open("rb") as fh:
            fs.get_file_client(dest).upload_data(fh, overwrite=True)
        print(f"uploaded {dest}")
    print(f"\n{len(uploads)} files delivered to {args.container}/landing for ingest_date={args.date}.")


if __name__ == "__main__":
    main()
