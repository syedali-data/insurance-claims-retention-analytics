#!/usr/bin/env python3
"""
ETL pipeline: raw source extracts -> profiled, cleaned staging tables -> DuckDB warehouse.

    1. Extract   read the 8 source systems exactly as delivered (everything as text)
    2. Profile   run record-level data-quality rules on the raw data
    3. Clean     standardise formats, de-duplicate people, fix or flag bad records
    4. Re-check  run the same rules on the cleaned data (before/after scorecard)
    5. Load      write raw.* and stg.* tables to DuckDB, then build core.* and mart.* with SQL

Outputs
    warehouse/insurance.duckdb
    reports/data_quality_report.md
    reports/data_quality_rules.csv

Usage:  python src/etl_pipeline.py
"""
from __future__ import annotations

import re
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
DB_PATH = ROOT / "warehouse" / "insurance.duckdb"
SQL_DIR = ROOT / "sql"
REPORTS = ROOT / "reports"

SOURCES = {
    "customers": "crm/customers.csv",
    "policies": "policy_admin/policies.csv",
    "renewals": "policy_admin/policy_renewals.csv",
    "products": "product_catalog/products.csv",
    "agents": "distribution/agents.csv",
    "invoices": "billing/invoices.csv",
    "payments": "payments/payments.csv",
    "claims": "claims/claims.csv",
    "interactions": "contact_centre/interactions.csv",
}

PROVINCE_MAP = {
    "ON": ["on", "ontario", "ont."], "QC": ["qc", "quebec", "québec", "que."], "BC": ["bc", "british columbia", "b.c."],
    "AB": ["ab", "alberta", "alta."], "MB": ["mb", "manitoba", "man."], "SK": ["sk", "saskatchewan", "sask."],
    "NS": ["ns", "nova scotia", "n.s."], "NB": ["nb", "new brunswick", "n.b."],
    "NL": ["nl", "newfoundland and labrador", "nfld."], "PE": ["pe", "prince edward island", "p.e.i."],
}
PROVINCE_LOOKUP = {alias: code for code, aliases in PROVINCE_MAP.items() for alias in aliases}
VALID_PROV = set(PROVINCE_MAP)
CLAIM_STATUS_MAP = {
    "approved": "Approved", "appr": "Approved",
    "denied": "Denied", "den": "Denied", "declined": "Denied",
    "pending": "Pending", "pend": "Pending",
    "under review": "Under Review", "in review": "Under Review", "under_review": "Under Review",
}
CHANNEL_MAP = {"phone": "Phone", "phone call": "Phone", "email": "Email", "e-mail": "Email", "chat": "Chat",
               "live chat": "Chat", "advisor/branch": "Advisor/Branch", "branch": "Advisor/Branch"}
FREQ_MAP = {"monthly": "Monthly", "m": "Monthly", "annual": "Annual", "a": "Annual", "annually": "Annual"}
GENDER_MAP = {"f": "F", "female": "F", "m": "M", "male": "M", "x": "X"}
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ----------------------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------------------
def read_raw(name: str) -> pd.DataFrame:
    return pd.read_csv(RAW / SOURCES[name], dtype=str, keep_default_na=False)


def parse_dates(s: pd.Series, *formats: str) -> pd.Series:
    """Try several explicit formats in order; anything unparseable becomes NaT (never guessed)."""
    s = s.str.strip()
    out = pd.Series(pd.NaT, index=s.index, dtype="datetime64[s]")
    for fmt in formats:
        todo = out.isna() & (s != "")
        if not todo.any():
            break
        out.loc[todo] = pd.to_datetime(s[todo], format=fmt, errors="coerce")
    return out


def to_money(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.str.replace(r"[$,\s]", "", regex=True).replace("", np.nan), errors="coerce")


def smart_title(name: str) -> str:
    """Fix names typed in ALL CAPS / all lower; leave already-mixed-case names alone (McDonald, DeSouza)."""
    name = re.sub(r"\s+", " ", name.strip())
    if name and (name.isupper() or name.islower()):
        return " ".join(w.capitalize() if "-" not in w else "-".join(p.capitalize() for p in w.split("-"))
                        for w in name.split(" "))
    return name


def norm_phone(p: str) -> str | None:
    d = re.sub(r"\D", "", p)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"+1{d}" if len(d) == 10 else None


# ----------------------------------------------------------------------------------------
# data-quality rules: each returns a boolean Series (True = record passes)
# ----------------------------------------------------------------------------------------
def dq_rules(name: str, df: pd.DataFrame, ctx: dict) -> dict[str, pd.Series]:
    s = lambda c: df[c].astype("string").fillna("")  # noqa: E731
    if name == "customers":
        key = (s("first_name").str.strip().str.lower() + "|" + s("last_name").str.strip().str.lower() + "|"
               + pd.to_datetime(s("date_of_birth"), errors="coerce", format="mixed").dt.strftime("%Y-%m-%d").fillna(""))
        return {
            "unique person (no duplicate customer records)": ~key.duplicated(keep="first"),
            "province is a valid 2-letter code": s("province").isin(VALID_PROV),
            "phone present, in standard +1XXXXXXXXXX format": s("phone").str.fullmatch(r"\+1\d{10}"),
            "email present and lower-case": (s("email") != "") & (s("email") == s("email").str.lower()),
            "date of birth in ISO format": s("date_of_birth").str.match(ISO),
            "names trimmed and properly cased": (s("first_name") == s("first_name").str.strip())
            & ~s("last_name").str.isupper() & ~s("first_name").str.isupper(),
            "gender coded F/M/X": s("gender").isin(["F", "M", "X"]),
        }
    if name == "policies":
        return {
            "policy_id unique (no double-loaded rows)": ~s("policy_id").duplicated(keep="first"),
            "issue date in ISO format": s("issue_date").str.match(ISO),
            "annual premium is numeric": pd.to_numeric(s("annual_premium"), errors="coerce").notna(),
            "status in controlled list": s("policy_status").isin(["Active", "Cancelled", "Lapsed", "Terminated"]),
            "payment frequency in controlled list": s("payment_frequency").isin(["Monthly", "Annual"]),
            "agent exists in agent master": s("agent_id").isin(ctx["agent_ids"]),
            "customer is a master (not a duplicate) record": s("customer_id").isin(ctx["master_ids"]),
        }
    if name == "agents":
        return {
            "agent_id unique": ~s("agent_id").duplicated(keep="first"),
            "channel in controlled list": s("channel").isin(["Career Advisor", "Broker", "Bank Partner", "Direct"]),
        }
    if name == "invoices":
        return {
            "due date in ISO format": s("due_date").str.match(ISO),
            "amount due is positive": pd.to_numeric(s("amount_due"), errors="coerce").fillna(0) > 0,
        }
    if name == "payments":
        return {
            "payment references a real invoice": s("invoice_id").isin(ctx["invoice_ids"]),
            "not a duplicate charge": ~df.get("is_duplicate_charge", ctx["raw_dup_charge"]).astype(bool),
        }
    if name == "claims":
        rep = pd.to_datetime(s("reported_date"), errors="coerce")
        dec = pd.to_datetime(s("decision_date"), errors="coerce")
        return {
            "claim_id unique (no interface re-sends)": ~s("claim_id").duplicated(keep="first"),
            "status in controlled list": s("claim_status").isin(["Approved", "Denied", "Pending", "Under Review"]),
            "adjuster team in standard format": s("adjuster_team").str.fullmatch(r"Team [A-E]"),
            "decision date not before reported date": ~(dec < rep),
            "claimed amount present": s("claimed_amount") != "",
        }
    if name == "interactions":
        cs = pd.to_numeric(s("csat_score"), errors="coerce")
        return {
            "interaction_id unique": ~s("interaction_id").duplicated(keep="first"),
            "channel in controlled list": s("channel").isin(["Phone", "Email", "Chat", "Advisor/Branch"]),
            "CSAT blank or within 1-5": cs.isna() | cs.between(1, 5),
        }
    if name == "renewals":
        return {"premiums positive": (pd.to_numeric(s("new_annual_premium"), errors="coerce") > 0)}
    if name == "products":
        return {"product name trimmed": s("product_name") == s("product_name").str.strip()}
    raise KeyError(name)


def score(name, df, ctx):
    rules = dq_rules(name, df, ctx)
    res = pd.DataFrame(rules).fillna(False).astype(bool)
    return res


# ----------------------------------------------------------------------------------------
# cleaning, one function per source
# ----------------------------------------------------------------------------------------
def clean_customers(df):
    df = df.copy()
    df["first_name"] = df.first_name.map(smart_title)
    df["last_name"] = df.last_name.map(smart_title)
    df["email"] = df.email.str.strip().str.lower().replace("", None)
    df["phone"] = df.phone.map(norm_phone)
    df["province"] = df.province.str.strip().map(lambda p: p if p in VALID_PROV else PROVINCE_LOOKUP.get(p.lower()))
    df["date_of_birth"] = parse_dates(df.date_of_birth, "%Y-%m-%d", "%Y/%m/%d", "%b %d, %Y").dt.date
    df["gender"] = df.gender.str.strip().str.lower().map(GENDER_MAP)
    df["customer_since"] = parse_dates(df.customer_since, "%Y-%m-%d").dt.date

    # ---- entity resolution: same person keyed twice ----
    df["match_key"] = (df.first_name.str.lower() + "|" + df.last_name.str.lower() + "|" + df.date_of_birth.astype(str))
    df = df.sort_values(["match_key", "customer_since", "customer_id"])
    df["master_customer_id"] = df.groupby("match_key").customer_id.transform("first")
    xref = df[["customer_id", "master_customer_id"]].rename(columns={"customer_id": "source_customer_id"})
    # survivorship: keep the master row, back-fill missing contact details from its duplicates
    filled = df.groupby("master_customer_id")[["email", "phone"]].agg(lambda x: x.dropna().iloc[0] if x.notna().any() else None)
    master = df[df.customer_id == df.master_customer_id].drop(columns=["email", "phone"]).merge(
        filled, left_on="customer_id", right_index=True)
    master["source_records"] = master.customer_id.map(xref.master_customer_id.value_counts())
    cols = ["customer_id", "first_name", "last_name", "date_of_birth", "gender", "province", "city", "postal_code",
            "email", "phone", "preferred_language", "customer_since", "source_records"]
    return master[cols].sort_values("customer_id").reset_index(drop=True), xref


def clean_agents(df):
    df = df.drop_duplicates().copy()
    cmap = {"career advisor": "Career Advisor", "broker": "Broker", "bank partner": "Bank Partner", "direct": "Direct"}
    df["channel"] = df.channel.str.strip().str.lower().map(cmap)
    df["hire_date"] = parse_dates(df.hire_date, "%Y-%m-%d").dt.date
    unknown = pd.DataFrame([{"agent_id": "AG0000", "agent_name": "Unknown / not in agent master", "channel": "Unknown",
                             "province": None, "hire_date": None, "status": "Unknown"}])
    return pd.concat([df, unknown], ignore_index=True)


def clean_products(df):
    df = df.copy()
    df["product_name"] = df.product_name.str.strip()
    df["term_years"] = df.term_years.astype(int)
    return df


def clean_policies(df, xref, agent_ids):
    df = df.drop_duplicates().copy()
    df["issue_date"] = parse_dates(df.issue_date, "%Y-%m-%d", "%m/%d/%Y").dt.date
    df["status_date"] = parse_dates(df.status_date, "%Y-%m-%d").dt.date
    df["annual_premium"] = to_money(df.annual_premium)
    df["coverage_amount"] = to_money(df.coverage_amount)
    df["policy_status"] = df.policy_status.str.strip().str.title()
    df["payment_frequency"] = df.payment_frequency.str.strip().str.lower().map(FREQ_MAP)
    df["termination_reason"] = df.termination_reason.replace("", None)
    df["source_customer_id"] = df.customer_id
    df["customer_id"] = df.customer_id.map(xref.set_index("source_customer_id").master_customer_id)
    df["dq_unknown_agent"] = ~df.agent_id.isin(agent_ids)
    df.loc[df.dq_unknown_agent, "agent_id"] = "AG0000"
    return df.reset_index(drop=True)


def clean_renewals(df):
    df = df.copy()
    df["renewal_date"] = parse_dates(df.renewal_date, "%Y-%m-%d").dt.date
    for c in ("previous_annual_premium", "new_annual_premium"):
        df[c] = to_money(df[c])
    return df


def clean_invoices(df):
    df = df.copy()
    df["invoice_date"] = parse_dates(df.invoice_date, "%Y-%m-%d", "%Y%m%d").dt.date
    df["due_date"] = parse_dates(df.due_date, "%Y-%m-%d", "%Y%m%d").dt.date
    df["amount_due"] = to_money(df.amount_due)
    return df


def flag_duplicate_charges(df: pd.DataFrame) -> pd.Series:
    """Same invoice + same amount + paid within 1 day of an earlier payment = customer charged twice."""
    d = df.assign(_dt=pd.to_datetime(df.payment_date, errors="coerce"), _amt=df.amount_paid.astype(str))
    d = d.sort_values(["invoice_id", "_amt", "_dt", "payment_id"])
    gap = d.groupby(["invoice_id", "_amt"])._dt.diff().dt.days
    return (gap <= 1).reindex(df.index).fillna(False)


def clean_payments(df, invoice_ids):
    df = df.copy()
    df["payment_date"] = parse_dates(df.payment_date, "%Y-%m-%d").dt.date
    df["amount_paid"] = to_money(df.amount_paid)
    df["is_orphan"] = ~df.invoice_id.isin(invoice_ids)
    df["is_duplicate_charge"] = flag_duplicate_charges(df)
    return df


def clean_claims(df):
    df = df.drop_duplicates().copy()
    for c in ("incident_date", "reported_date", "decision_date", "paid_date"):
        df[c] = parse_dates(df[c], "%Y-%m-%d").dt.date
    df["claim_status"] = df.claim_status.str.strip().str.lower().map(CLAIM_STATUS_MAP)
    df["adjuster_team"] = "Team " + df.adjuster_team.str.strip().str[-1].str.upper()
    for c in ("claimed_amount", "approved_amount", "paid_amount"):
        df[c] = to_money(df[c])
    bad = pd.to_datetime(df.decision_date) < pd.to_datetime(df.reported_date)
    df["dq_issue"] = np.select([bad, df.claimed_amount.isna()],
                               ["decision date before reported date (turnaround excluded)", "claimed amount missing"], None)
    df.loc[bad, "decision_date"] = None   # cannot trust it; keep the claim, exclude from turnaround KPIs
    return df.reset_index(drop=True)


def clean_interactions(df, xref):
    df = df.drop_duplicates().copy()
    df["interaction_ts"] = pd.to_datetime(df.interaction_ts, format="%Y-%m-%dT%H:%M:%S", errors="coerce")
    df["channel"] = df.channel.str.strip().str.lower().map(CHANNEL_MAP)
    cs = pd.to_numeric(df.csat_score, errors="coerce")
    df["csat_score"] = cs.where(cs.between(1, 5))
    df["handle_time_min"] = pd.to_numeric(df.handle_time_min, errors="coerce")
    df["policy_id"] = df.policy_id.replace("", None)
    df["customer_id"] = df.customer_id.map(xref.set_index("source_customer_id").master_customer_id)
    return df.reset_index(drop=True)


# ----------------------------------------------------------------------------------------
def run_sql_file(con, path: Path):
    con.execute(path.read_text())


def main():
    REPORTS.mkdir(exist_ok=True)
    DB_PATH.parent.mkdir(exist_ok=True)
    raw = {k: read_raw(k) for k in SOURCES}
    print("Extracted:", ", ".join(f"{k}={len(v):,}" for k, v in raw.items()))

    # ---- clean ----
    customers, xref = clean_customers(raw["customers"])
    agents = clean_agents(raw["agents"])
    products = clean_products(raw["products"])
    policies = clean_policies(raw["policies"], xref, set(raw["agents"].agent_id))
    renewals = clean_renewals(raw["renewals"])
    invoices = clean_invoices(raw["invoices"])
    payments = clean_payments(raw["payments"], set(raw["invoices"].invoice_id))
    claims = clean_claims(raw["claims"])
    interactions = clean_interactions(raw["interactions"], xref)
    clean = dict(customers=customers, agents=agents, products=products, policies=policies, renewals=renewals,
                 invoices=invoices, payments=payments, claims=claims, interactions=interactions)

    # ---- before/after data-quality scorecard ----
    ctx_raw = {"agent_ids": set(raw["agents"].agent_id), "master_ids": set(xref.master_customer_id),
               "invoice_ids": set(raw["invoices"].invoice_id), "raw_dup_charge": flag_duplicate_charges(
                   raw["payments"].assign(amount_paid=to_money(raw["payments"].amount_paid)))}
    ctx_clean = {**ctx_raw, "agent_ids": set(raw["agents"].agent_id)}
    rule_rows, src_rows = [], []
    for name in SOURCES:
        before = score(name, raw[name], ctx_raw)
        # the duplicate-charge rule compares raw payments vs. *valid* cleaned payments
        after_df = clean[name] if name != "payments" else clean[name][~clean[name].is_duplicate_charge]
        if name == "agents":
            after_df = after_df[after_df.agent_id != "AG0000"]  # placeholder row we added ourselves
        if name == "policies":
            after_df = after_df.assign(agent_id=np.where(after_df.dq_unknown_agent, "ORPHAN", after_df.agent_id))
        after = score(name, after_df, ctx_clean)
        for rule in before.columns:
            rule_rows.append({"source": name, "rule": rule,
                              "failing_before": int((~before[rule]).sum()), "failing_after": int((~after[rule]).sum())})
        src_rows.append({"source": name, "records_before": len(before), "records_after": len(after),
                         "pass_all_before": int(before.all(axis=1).sum()), "pass_all_after": int(after.all(axis=1).sum())})
    rules_df = pd.DataFrame(rule_rows)
    src_df = pd.DataFrame(src_rows)
    src_df["pct_before"] = (100 * src_df.pass_all_before / src_df.records_before).round(1)
    src_df["pct_after"] = (100 * src_df.pass_all_after / src_df.records_after).round(1)
    rules_df.to_csv(REPORTS / "data_quality_rules.csv", index=False)

    # ---- load ----
    if DB_PATH.exists():
        DB_PATH.unlink()
    con = duckdb.connect(str(DB_PATH))
    con.execute("CREATE SCHEMA raw; CREATE SCHEMA stg;")
    for name, df in raw.items():
        con.register("df_view", df)
        con.execute(f"CREATE TABLE raw.{name} AS SELECT * FROM df_view")
        con.unregister("df_view")
    for name, df in {**clean, "customer_xref": xref}.items():
        con.register("df_view", df)
        con.execute(f"CREATE TABLE stg.{name} AS SELECT * FROM df_view")
        con.unregister("df_view")
    for f in ("01_core_model.sql", "02_kpi_views.sql"):
        run_sql_file(con, SQL_DIR / f)
        print(f"Ran sql/{f}")
    con.close()

    write_dq_report(src_df, rules_df, xref, policies, payments, claims)
    print(f"Warehouse: {DB_PATH.relative_to(ROOT)}")
    print(f"Records passing all DQ rules: {src_df.pass_all_before.sum() / src_df.records_before.sum():.1%} "
          f"-> {src_df.pass_all_after.sum() / src_df.records_after.sum():.1%}")


def write_dq_report(src_df, rules_df, xref, policies, payments, claims):
    tb, ta = src_df.pass_all_before.sum() / src_df.records_before.sum(), src_df.pass_all_after.sum() / src_df.records_after.sum()
    merged = int((xref.source_customer_id != xref.master_customer_id).sum())
    dup = payments[payments.is_duplicate_charge]
    lines = [
        "# Data Quality Report",
        "",
        "_Generated by `src/etl_pipeline.py`. Every rule is evaluated record-by-record on the raw extract (before) "
        "and on the cleaned staging table (after)._",
        "",
        f"**Records passing every rule: {tb:.1%} before cleaning -> {ta:.1%} after cleaning** "
        f"({src_df.records_before.sum():,} raw records across 8 source systems).",
        "",
        "Remaining failures are issues that cannot be fixed downstream (for example a missing email address or a policy sold "
        "by an agent who is not in the agent master). They are kept, flagged, and listed below for the owning team.",
        "",
        "## By source",
        "",
        "| Source | Raw records | Clean records | Pass rate before | Pass rate after |",
        "|---|---:|---:|---:|---:|",
    ]
    for r in src_df.itertuples():
        lines.append(f"| {r.source} | {r.records_before:,} | {r.records_after:,} | {r.pct_before}% | {r.pct_after}% |")
    lines += ["", "## By rule", "", "| Source | Rule | Failing before | Failing after |", "|---|---|---:|---:|"]
    for r in rules_df[rules_df.failing_before > 0].itertuples():
        lines.append(f"| {r.source} | {r.rule} | {r.failing_before:,} | {r.failing_after:,} |")
    lines += [
        "", "## Issues handed back to source-system owners", "",
        f"- **Duplicate customers:** {merged} CRM records merged into existing customers "
        f"(match on name + date of birth); their policies were re-pointed to the surviving record.",
        f"- **Unknown agents:** {int(policies.dq_unknown_agent.sum())} policies reference an agent ID that is not in the "
        "agent master. Mapped to `AG0000 Unknown` so premiums still count; distribution team to correct.",
        f"- **Duplicate charges:** {len(dup)} payments (${dup.amount_paid.sum():,.2f}) look like customers were charged twice "
        "for the same invoice. Excluded from collected premium; listed in `mart.duplicate_charges` for refund.",
        f"- **Orphan payments:** {int(payments.is_orphan.sum())} payments reference invoice numbers that do not exist "
        "(keying errors). Held in suspense for the payments team.",
        f"- **Claims with impossible dates:** {int((claims.dq_issue.fillna('').str.startswith('decision')).sum())} claims "
        "have a decision date before the reported date. Kept, but excluded from turnaround KPIs.",
        f"- **Claims missing claimed amount:** {int((claims.dq_issue == 'claimed amount missing').sum())}.",
    ]
    (REPORTS / "data_quality_report.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
