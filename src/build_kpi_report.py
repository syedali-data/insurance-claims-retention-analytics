#!/usr/bin/env python3
"""
Automated KPI pack: builds reports/kpi_report.xlsx straight from the warehouse.

This replaces the manual "copy numbers out of five systems into Excel" routine. Schedule it
after the ETL and the reconciliation (run_all.py does exactly that) and the pack is ready
every month with no hand-keying.

Usage:  python src/build_kpi_report.py
"""
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "kpi_report.xlsx"

HEADER_FILL = PatternFill("solid", fgColor="1F3A5F")
HEADER_FONT = Font(color="FFFFFF", bold=True)

SHEETS = {
    "Monthly retention": "SELECT * FROM mart.kpi_retention_monthly",
    "Monthly collections": "SELECT * FROM mart.kpi_collections_monthly",
    "Monthly claims": """
        SELECT month_start, claim_category,
               sum(claims_received) AS claims_received, sum(claims_decided) AS claims_decided,
               round(sum(avg_turnaround_days * claims_decided) / nullif(sum(claims_decided), 0), 1) AS avg_turnaround_days,
               round(sum(pct_within_sla * claims_decided) / nullif(sum(claims_decided), 0), 4) AS pct_within_sla,
               round(sum(approved) / nullif(sum(approved) + sum(denied), 0), 4) AS approval_rate,
               round(sum(amount_paid), 2) AS amount_paid
        FROM mart.kpi_claims_monthly GROUP BY ALL ORDER BY month_start, claim_category""",
    "Claims backlog": "SELECT * FROM mart.claims_backlog_monthly",
    "Renewals by increase": "SELECT * FROM mart.renewal_by_change_band",
    "Loss ratio": "SELECT * FROM mart.loss_ratio_product_year",
    "Agent scorecard 2025": "SELECT * FROM mart.agent_scorecard_2025",
    "Refunds owed": "SELECT * FROM mart.duplicate_charges",
}

PCT_HINTS = ("rate", "pct", "ratio", "resolution", "increase")


def fmt_sheet(ws, df):
    for c, col in enumerate(df.columns, start=1):
        cell = ws.cell(row=1, column=c)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        width = max(12, min(40, len(str(col)) + 2, int(df[col].astype(str).str.len().max() or 0) + 2))
        ws.column_dimensions[get_column_letter(c)].width = width
        is_pct = any(h in col.lower() for h in PCT_HINTS) and pd.api.types.is_float_dtype(df[col])
        is_money = any(h in col.lower() for h in ("premium", "amount", "paid", "claimed", "refund", "outstanding"))
        for r in range(2, len(df) + 2):
            cell = ws.cell(row=r, column=c)
            if is_pct:
                cell.number_format = "0.0%"
            elif is_money and pd.api.types.is_numeric_dtype(df[col]):
                cell.number_format = "#,##0"
            elif pd.api.types.is_datetime64_any_dtype(df[col]):
                cell.number_format = "yyyy-mm-dd"
    ws.freeze_panes = "B2"
    ws.row_dimensions[1].height = 32


def main():
    con = duckdb.connect(str(ROOT / "warehouse" / "insurance.duckdb"), read_only=True)
    summary = con.sql("SELECT * FROM mart.exec_summary_yearly").df().set_index("year").T
    summary.index.name = "KPI"
    summary.columns = [str(c) for c in summary.columns]
    summary = summary.reset_index()
    with pd.ExcelWriter(OUT, engine="openpyxl") as xw:
        summary.to_excel(xw, sheet_name="Executive summary", index=False, startrow=2)
        ws = xw.sheets["Executive summary"]
        ws["A1"] = f"NorthPeak Life & Health (fictional) - KPI pack, generated {datetime.now():%Y-%m-%d %H:%M}"
        ws["A1"].font = Font(bold=True, size=13)
        for c in range(1, summary.shape[1] + 1):
            cell = ws.cell(row=3, column=c)
            cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        ws.column_dimensions["A"].width = 32
        for col in "BCD":
            ws.column_dimensions[col].width = 16
        for r in range(4, len(summary) + 4):
            kpi = ws.cell(row=r, column=1).value
            fmt = "0.0%" if any(h in kpi for h in PCT_HINTS) else "#,##0.0" if kpi in ("avg_turnaround_days", "avg_csat",
                                                                                     "complaints_per_1000_policies") else "#,##0"
            for c in range(2, summary.shape[1] + 1):
                ws.cell(row=r, column=c).number_format = fmt
        for name, sql in SHEETS.items():
            df = con.sql(sql).df()
            df.to_excel(xw, sheet_name=name, index=False)
            fmt_sheet(xw.sheets[name], df)
    con.close()
    print(f"  {OUT.relative_to(ROOT)} ({len(SHEETS) + 1} sheets)")


if __name__ == "__main__":
    main()
