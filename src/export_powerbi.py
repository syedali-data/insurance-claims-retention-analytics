#!/usr/bin/env python3
"""
Export the star schema to powerbi/data/*.csv so the Power BI model can be built with
Get Data -> Text/CSV (or Folder). See powerbi/dashboard_build_guide.md.

Customer email and phone are deliberately NOT exported: a BI model does not need direct
identifiers, and keeping them out is the easiest privacy control there is.

Usage:  python src/export_powerbi.py
"""
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "powerbi" / "data"

EXPORTS = {
    "dim_date": "SELECT * FROM core.dim_date WHERE date_key BETWEEN DATE '2008-01-01' AND DATE '2026-06-30'",
    "dim_customer": """SELECT customer_id, customer_name, gender, age, age_band, province, region, city, postal_fsa,
                              preferred_language, customer_since, policies_held, active_policies
                       FROM core.dim_customer""",
    "dim_policy": "SELECT * EXCLUDE (dq_unknown_agent) FROM core.dim_policy",
    "dim_product": "SELECT * FROM core.dim_product",
    "dim_agent": "SELECT * FROM core.dim_agent",
    "dim_claim_type": "SELECT * FROM core.dim_claim_type",
    "fact_premium": "SELECT * FROM core.fact_premium",
    "fact_claims": "SELECT * EXCLUDE (dq_issue) FROM core.fact_claims",
    "fact_interactions": "SELECT * FROM core.fact_interactions",
    "fact_renewals": "SELECT * FROM core.fact_renewals",
    # one row per policy per month in force: every key the other facts have, so slicers and
    # row-level security filter it exactly like the rest of the model
    "fact_policy_month": """
        SELECT policy_id, customer_id, agent_id, product_code, month_start,
               in_force_at_start, is_new_in_month, cancelled_in_month, lapsed_in_month, death_in_month
        FROM mart.policy_month""",
    "fact_duplicate_charges": "SELECT * FROM mart.duplicate_charges",
    # demo security table for dynamic row-level security (fictional users)
    "security_user_region": """
        SELECT * FROM (VALUES
            ('ontario.manager@northpeak.example',  'Ontario'),
            ('quebec.manager@northpeak.example',   'Quebec'),
            ('west.manager@northpeak.example',     'West'),
            ('atlantic.manager@northpeak.example', 'Atlantic'),
            ('national.director@northpeak.example','Ontario'),
            ('national.director@northpeak.example','Quebec'),
            ('national.director@northpeak.example','West'),
            ('national.director@northpeak.example','Atlantic')
        ) AS t(user_email, region)""",
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(ROOT / "warehouse" / "insurance.duckdb"), read_only=True)
    for name, sql in EXPORTS.items():
        path = OUT / f"{name}.csv"
        con.execute(f"COPY ({sql}) TO '{path.as_posix()}' (HEADER, DELIMITER ',')")
        n = con.execute(f"SELECT count(*) FROM ({sql})").fetchall()[0][0]
        print(f"  powerbi/data/{name}.csv  {n:>9,} rows")
    con.close()


if __name__ == "__main__":
    main()
