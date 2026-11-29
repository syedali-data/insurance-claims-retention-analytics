"""
Tests for the Snowflake SQL in azure/snowflake/, without a Snowflake account.

1. Every plain SQL statement parses as Snowflake SQL (sqlglot).
2. End to end: export the PySpark silver tables to Parquet (as Databricks does), load them into the
   Snowflake staging DDL by column name (as COPY ... MATCH_BY_COLUMN_NAME does), run the core build,
   MART views and reconciliation view translated to DuckDB, and check:
     * every reconciliation check passes, and
     * the KPIs match the local DuckDB warehouse built by the pandas pipeline.

Snowflake Scripting (DECLARE / FOR / EXECUTE IMMEDIATE) can't run outside Snowflake, so the
procedures' *bodies* are tested for the SQL statements they contain; the control flow around them
is kept short and reviewed by hand.
"""
import re

import duckdb
import pandas as pd
import pytest
import sqlglot
from pyspark.sql import functions as F
from sqlglot import exp

from insurance_etl import quality

SNOW_TABLES = ["customers", "customer_xref", "agents", "products", "policies", "renewals", "invoices", "payments",
               "claims", "interactions", "control_totals", "dq_rule_results"]


def snow(root, name):
    return (root / "azure" / "snowflake" / name).read_text()


def strip_comments(sql):
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.S)
    return "\n".join(line.split("--")[0] if not line.strip().startswith("'") else line for line in sql.splitlines())


def plain_part(sql):
    """Everything outside CREATE PROCEDURE ... $$ ... $$ blocks."""
    return re.sub(r"CREATE OR REPLACE PROCEDURE.*?\$\$.*?\$\$\s*;", "", sql, flags=re.S)


def procedure_body(sql, name):
    m = re.search(rf"PROCEDURE {re.escape(name)}\(.*?\$\$(.*?)\$\$", sql, flags=re.S)
    assert m, name
    return m.group(1)


def statements(sql):
    return [e for e in sqlglot.parse(strip_comments(sql), read="snowflake") if e is not None]


# ------------------------------------------------------------------------------------------------
def test_every_plain_statement_parses_as_snowflake(root):
    files = ["00_account_setup.sql", "01_staging_and_audit.sql", "04_mart_views.sql", "05_reconciliation.sql",
             "06_daily_refresh.sql", "99_teardown.sql"]
    for f in files:
        statements(plain_part(snow(root, f)))       # raises on a syntax error


def test_build_core_body_parses_and_is_idempotent(root):
    body = procedure_body(snow(root, "03_sp_build_core.sql"), "CORE.SP_BUILD_CORE")
    sql = body.replace("BEGIN", "", 1).rsplit("RETURN", 1)[0]
    stmts = statements(sql)
    assert len(stmts) == 10
    assert all(isinstance(s, exp.Create) and s.args.get("replace") for s in stmts), "every statement must be CREATE OR REPLACE"


def test_procedures_are_well_formed(root):
    for f, name in (("02_sp_load_staging.sql", "AUDIT.SP_LOAD_STAGING"),
                    ("05_reconciliation.sql", "AUDIT.SP_RUN_RECONCILIATION"),
                    ("06_daily_refresh.sql", "AUDIT.SP_DAILY_REFRESH")):
        body = strip_comments(procedure_body(snow(root, f), name)).upper()
        assert body.count("BEGIN") == 1 and body.rstrip().endswith("END;"), name
        assert len(re.findall(r"\bFOR\s+\w+\s+IN\b", body)) == body.count("END FOR"), name
        assert len(re.findall(r"\bIF\s*\(", body)) == body.count("END IF"), name
        assert body.count("'") % 2 == 0, f"unbalanced quotes in {name}"
    load = snow(root, "02_sp_load_staging.sql").upper()
    for t in SNOW_TABLES:
        assert f"('{t.upper()}')" in load, f"{t} missing from SP_LOAD_STAGING"


def test_procedure_headers_follow_snowflake_clause_order(root):
    """CREATE PROCEDURE clauses must appear in the order Snowflake's grammar requires
    (RETURNS, LANGUAGE, ..., COMMENT, EXECUTE AS, AS) or the statement fails to compile."""
    order = [r"\bRETURNS\b", r"\bLANGUAGE\b", r"\b(?:CALLED ON NULL INPUT|RETURNS NULL ON NULL INPUT|STRICT)\b",
             r"\b(?:VOLATILE|IMMUTABLE)\b", r"\bCOMMENT\s*=", r"\bEXECUTE\s+AS\b", r"\bAS\s*\$\$"]
    headers = []
    for f in ("02_sp_load_staging.sql", "03_sp_build_core.sql", "05_reconciliation.sql", "06_daily_refresh.sql"):
        headers += [(f, h) for h in re.findall(r"CREATE OR REPLACE PROCEDURE\s+[\w.]+\(.*?\)(.*?\$\$)",
                                               snow(root, f), flags=re.S)]
    assert len(headers) == 4
    for f, header in headers:
        header = re.sub(r"'[^']*'", "''", header)            # ignore words inside the COMMENT text
        found = [m.start() for m in (re.search(c, header) for c in order) if m]
        assert found == sorted(found), f"{f}: procedure clauses out of order"


# ------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def snowflake_like(spark, raw, silver, built, tmp_path_factory, root):
    """DuckDB database laid out like INSURANCE_DB, loaded from a Spark Parquet export."""
    _, local_db = built
    export = tmp_path_factory.mktemp("export")
    spark.conf.set("spark.sql.parquet.outputTimestampType", "TIMESTAMP_MICROS")
    raw_plain = {k: v.drop("_row_id") for k, v in raw.items()}
    exports = dict(silver)
    exports["control_totals"] = quality.control_totals(raw_plain, silver).select(
        F.lit("test").alias("run_id"), "metric", "value")
    rules, _ = quality.scorecard(raw, silver)
    exports["dq_rule_results"] = rules.select(F.lit("test").alias("run_id"),
                                              F.current_timestamp().alias("scored_at"), "*")
    for name, df in exports.items():
        df.coalesce(1).write.mode("overwrite").parquet(str(export / name))

    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    for schema in ("STAGING", "CORE", "MART", "AUDIT"):
        con.execute(f"CREATE SCHEMA {schema}")

    def run(sql_text, keep=lambda e: True):
        for e in statements(sql_text):
            if keep(e):
                con.execute(e.sql(dialect="duckdb"))

    # staging DDL, then load by column name - fails if any exported column has no staging column
    run(plain_part(snow(root, "01_staging_and_audit.sql")),
        keep=lambda e: isinstance(e, exp.Create) and e.args.get("kind") == "TABLE"
        and "STAGING." in e.sql(dialect="snowflake").upper())
    for t in SNOW_TABLES:
        con.execute(f"INSERT INTO STAGING.{t.upper()} BY NAME SELECT * FROM read_parquet('{export / t}/*.parquet')")

    body = procedure_body(snow(root, "03_sp_build_core.sql"), "CORE.SP_BUILD_CORE")
    run(body.replace("BEGIN", "", 1).rsplit("RETURN", 1)[0])
    run(plain_part(snow(root, "04_mart_views.sql")), keep=lambda e: isinstance(e, exp.Create))
    run(plain_part(snow(root, "05_reconciliation.sql")), keep=lambda e: isinstance(e, exp.Create))
    con.execute(f"ATTACH '{local_db}' AS local (READ_ONLY)")
    yield con
    con.close()


def test_staging_loaded_every_silver_row(snowflake_like, silver):
    for name, df in silver.items():
        assert snowflake_like.sql(f"SELECT count(*) FROM STAGING.{name.upper()}").fetchall()[0][0] == df.count(), name


def test_all_reconciliation_checks_pass(snowflake_like):
    res = snowflake_like.sql("SELECT * FROM AUDIT.V_RECONCILIATION_CHECKS").df()
    assert len(res) == 23
    failed = res[res.status != "PASS"]
    assert failed.empty, failed.to_string()


def test_core_tables_match_local_warehouse(snowflake_like):
    for table, key in (("dim_customer", "customer_id"), ("dim_policy", "policy_id"), ("fact_premium", "invoice_id"),
                       ("fact_claims", "claim_id"), ("fact_interactions", "interaction_id"),
                       ("fact_renewals", "renewal_id")):
        n_snow = snowflake_like.sql(f"SELECT count(*) FROM CORE.{table.upper()}").fetchall()[0][0]
        n_local = snowflake_like.sql(f"SELECT count(*) FROM local.core.{table}").fetchall()[0][0]
        assert n_snow == n_local, table
    diff = snowflake_like.sql("""
        SELECT count(*) FROM CORE.FACT_RENEWALS s JOIN local.core.fact_renewals l USING (renewal_id)
        WHERE s.renewal_outcome <> l.renewal_outcome OR s.change_band <> l.change_band""").fetchall()[0][0]
    assert diff == 0
    diff = snowflake_like.sql("""
        SELECT count(*) FROM CORE.FACT_PREMIUM s JOIN local.core.fact_premium l USING (invoice_id)
        WHERE s.payment_status <> l.payment_status""").fetchall()[0][0]
    assert diff == 0


@pytest.mark.parametrize("view", ["exec_summary_yearly", "kpi_retention_monthly", "kpi_collections_monthly",
                                  "renewal_by_change_band", "loss_ratio_product_year", "kpi_service_monthly",
                                  "agent_scorecard_2025", "cohort_retention", "claims_backlog_monthly"])
def test_mart_views_match_local_warehouse(snowflake_like, view):
    s = snowflake_like.sql(f"SELECT * FROM MART.{view.upper()}").df()
    loc = snowflake_like.sql(f"SELECT * FROM local.mart.{view}").df()
    assert len(s) == len(loc), view
    # views have no guaranteed row order: sort both sides on every non-measure column
    key = [c for c in loc.columns
           if not pd.api.types.is_numeric_dtype(loc[c]) or c in ("year", "months_since_issue")]
    s = s[loc.columns].sort_values(key).reset_index(drop=True)
    loc = loc.sort_values(key).reset_index(drop=True)
    for c in loc.columns:
        if pd.api.types.is_numeric_dtype(loc[c]):
            pd.testing.assert_series_equal(s[c].astype(float), loc[c].astype(float), check_names=False,
                                           rtol=1e-6, obj=f"{view}.{c}")
        elif "month" in c or "date" in c:
            assert (pd.to_datetime(s[c]) == pd.to_datetime(loc[c])).all(), f"{view}.{c}"
        else:
            assert (s[c].astype(str) == loc[c].astype(str)).all(), f"{view}.{c}"
