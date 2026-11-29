"""
Data-quality scorecard and control totals, in PySpark.

* `scorecard()` runs the same 30 record-level rules as the pandas pipeline on the raw (bronze) data and
  on the cleaned (silver) data, and returns failing counts per rule plus pass-all rates per source.
* `control_totals()` records counts and dollar totals from the raw extracts. They travel to Snowflake
  with the silver tables, and Snowflake's reconciliation procedure checks its models against them.
"""
from __future__ import annotations

from functools import reduce

from pyspark.sql import Column, DataFrame, Window
from pyspark.sql import functions as F

from .transforms import (UNKNOWN_AGENT_ID, VALID_PROVINCES, flag_duplicate_charges, parse_date, to_number)

ISO_DATE = r"^\d{4}-\d{2}-\d{2}$"


def _s(c: str) -> Column:
    """Every rule looks at the value as text, so raw strings and typed silver values are judged alike."""
    return F.coalesce(F.col(c).cast("string"), F.lit(""))


def _first_occurrence(key: Column) -> Column:
    """True for the first row with a given key, False for later repeats (row order = _row_id)."""
    return F.row_number().over(Window.partitionBy(key).orderBy("_row_id")) == 1


def _member(df: DataFrame, col: str, ref: DataFrame, ref_col: str, flag: str) -> DataFrame:
    keys = ref.select(F.col(ref_col).alias(f"__{flag}_key")).distinct().withColumn(flag, F.lit(True))
    return (df.join(F.broadcast(keys), F.col(col) == F.col(f"__{flag}_key"), "left")
              .drop(f"__{flag}_key").fillna({flag: False}))


def evaluate_rules(name: str, df: DataFrame, ctx: dict) -> tuple[DataFrame, list[str]]:
    """Return `df` with one boolean column per rule (True = record passes) and the list of rule names."""
    if "_row_id" not in df.columns:
        df = df.withColumn("_row_id", F.monotonically_increasing_id())

    if name == "customers":
        dob = parse_date(F.col("date_of_birth"), "yyyy-MM-dd", "yyyy/MM/dd", "MMM dd, yyyy")
        key = F.concat_ws("|", F.lower(F.trim(_s("first_name"))), F.lower(F.trim(_s("last_name"))),
                          F.coalesce(F.date_format(dob, "yyyy-MM-dd"), F.lit("")))
        rules = {
            "unique person (no duplicate customer records)": _first_occurrence(key),
            "province is a valid 2-letter code": _s("province").isin(VALID_PROVINCES),
            "phone present, in standard +1XXXXXXXXXX format": _s("phone").rlike(r"^\+1\d{10}$"),
            "email present and lower-case": (_s("email") != "") & (_s("email") == F.lower(_s("email"))),
            "date of birth in ISO format": _s("date_of_birth").rlike(ISO_DATE),
            "names trimmed and properly cased": (_s("first_name") == F.trim(_s("first_name")))
            & ~((_s("last_name") == F.upper(_s("last_name"))) & (_s("last_name") != F.lower(_s("last_name"))))
            & ~((_s("first_name") == F.upper(_s("first_name"))) & (_s("first_name") != F.lower(_s("first_name")))),
            "gender coded F/M/X": _s("gender").isin("F", "M", "X"),
        }
    elif name == "policies":
        df = _member(df, "agent_id", ctx["agents"], "agent_id", "_agent_ok")
        df = _member(df, "customer_id", ctx["xref"], "master_customer_id", "_master_ok")
        rules = {
            "policy_id unique (no double-loaded rows)": _first_occurrence(F.col("policy_id")),
            "issue date in ISO format": _s("issue_date").rlike(ISO_DATE),
            "annual premium is numeric": _s("annual_premium").rlike(r"^-?\d+(\.\d+)?(E-?\d+)?$"),
            "status in controlled list": _s("policy_status").isin("Active", "Cancelled", "Lapsed", "Terminated"),
            "payment frequency in controlled list": _s("payment_frequency").isin("Monthly", "Annual"),
            "agent exists in agent master": F.col("_agent_ok"),
            "customer is a master (not a duplicate) record": F.col("_master_ok"),
        }
    elif name == "agents":
        rules = {
            "agent_id unique": _first_occurrence(F.col("agent_id")),
            "channel in controlled list": _s("channel").isin("Career Advisor", "Broker", "Bank Partner", "Direct"),
        }
    elif name == "invoices":
        rules = {
            "due date in ISO format": _s("due_date").rlike(ISO_DATE),
            "amount due is positive": F.coalesce(to_number(_s("amount_due")), F.lit(0.0)) > 0,
        }
    elif name == "payments":
        df = _member(df, "invoice_id", ctx["invoices"], "invoice_id", "_invoice_ok")
        if "is_duplicate_charge" not in df.columns:      # raw data: work the flag out the same way silver does
            df = df.withColumn("amount_paid", to_number(F.col("amount_paid")))
            df = df.withColumn("payment_date", parse_date(F.col("payment_date"), "yyyy-MM-dd"))
            df = df.withColumn("is_duplicate_charge", flag_duplicate_charges(df))
        rules = {
            "payment references a real invoice": F.col("_invoice_ok"),
            "not a duplicate charge": ~F.col("is_duplicate_charge"),
        }
    elif name == "claims":
        rep = F.try_to_timestamp(_s("reported_date"), F.lit("yyyy-MM-dd"))
        dec = F.try_to_timestamp(_s("decision_date"), F.lit("yyyy-MM-dd"))
        rules = {
            "claim_id unique (no interface re-sends)": _first_occurrence(F.col("claim_id")),
            "status in controlled list": _s("claim_status").isin("Approved", "Denied", "Pending", "Under Review"),
            "adjuster team in standard format": _s("adjuster_team").rlike(r"^Team [A-E]$"),
            "decision date not before reported date": ~F.coalesce(dec < rep, F.lit(False)),
            "claimed amount present": _s("claimed_amount") != "",
        }
    elif name == "interactions":
        cs = to_number(_s("csat_score"))
        rules = {
            "interaction_id unique": _first_occurrence(F.col("interaction_id")),
            "channel in controlled list": _s("channel").isin("Phone", "Email", "Chat", "Advisor/Branch"),
            "CSAT blank or within 1-5": cs.isNull() | cs.between(1, 5),
        }
    elif name == "renewals":
        rules = {"premiums positive": F.coalesce(to_number(_s("new_annual_premium")), F.lit(0.0)) > 0}
    elif name == "products":
        rules = {"product name trimmed": _s("product_name") == F.trim(_s("product_name"))}
    else:
        raise KeyError(name)

    out = df.select(*[F.coalesce(expr, F.lit(False)).alias(rule) for rule, expr in rules.items()])
    return out, list(rules)


def _summarise(source: str, stage: str, flags: DataFrame, rules: list[str]) -> list[dict]:
    all_pass = reduce(lambda a, b: a & b, [F.col(f"`{r}`") for r in rules])
    aggs = [F.count("*").alias("records"), F.sum(all_pass.cast("int")).alias("pass_all")]
    aggs += [F.sum((~F.col(f"`{r}`")).cast("int")).alias(f"r{i}") for i, r in enumerate(rules)]
    row = flags.agg(*aggs).collect()[0]
    return [{"source": source, "stage": stage, "records": row["records"], "pass_all": row["pass_all"] or 0,
             "rule": r, "failing": row[f"r{i}"] or 0} for i, r in enumerate(rules)]


def scorecard(raw: dict[str, DataFrame], silver: dict[str, DataFrame]) -> tuple[DataFrame, DataFrame]:
    """Before/after scorecard. Returns (rule_results, source_summary) as small Spark DataFrames."""
    ctx = {"agents": raw["agents"], "xref": silver["customer_xref"], "invoices": raw["invoices"]}
    after_inputs = dict(silver)
    # judge silver the way the business sees it: the duplicate charges set aside are not in collected premium,
    # the placeholder agent row is ours, and an unknown agent is still an open issue for the source owner
    after_inputs["payments"] = silver["payments"].filter(~F.col("is_duplicate_charge"))
    after_inputs["agents"] = silver["agents"].filter(F.col("agent_id") != UNKNOWN_AGENT_ID)
    after_inputs["policies"] = silver["policies"].withColumn(
        "agent_id", F.when(F.col("dq_unknown_agent"), F.lit("ORPHAN")).otherwise(F.col("agent_id")))

    rows = []
    for name in ("customers", "policies", "renewals", "products", "agents", "invoices", "payments", "claims",
                 "interactions"):
        for stage, frame in (("before", raw[name]), ("after", after_inputs[name])):
            flags, rules = evaluate_rules(name, frame, ctx)
            rows += _summarise(name, stage, flags, rules)

    spark = raw["customers"].sparkSession
    long = spark.createDataFrame(rows)
    rule_results = (long.groupBy("source", "rule")
                    .pivot("stage", ["before", "after"]).agg(F.first("failing"))
                    .withColumnRenamed("before", "failing_before").withColumnRenamed("after", "failing_after"))
    per_source = (long.select("source", "stage", "records", "pass_all").distinct()
                  .groupBy("source").pivot("stage", ["before", "after"])
                  .agg(F.first("records").alias("records"), F.first("pass_all").alias("pass_all")))
    summary = per_source.select(
        "source",
        F.col("before_records").alias("records_before"), F.col("after_records").alias("records_after"),
        F.col("before_pass_all").alias("pass_all_before"), F.col("after_pass_all").alias("pass_all_after"),
        F.round(100 * F.col("before_pass_all") / F.col("before_records"), 1).alias("pct_before"),
        F.round(100 * F.col("after_pass_all") / F.col("after_records"), 1).alias("pct_after"),
    )
    return rule_results, summary


def control_totals(raw: dict[str, DataFrame], silver: dict[str, DataFrame]) -> DataFrame:
    """Counts and dollar totals from the raw extracts, plus the row count of every silver table.

    Snowflake's AUDIT.SP_RUN_RECONCILIATION compares its staging and model tables against these.
    """
    removed_payments = silver["payments"].filter(F.col("is_duplicate_charge") | F.col("is_orphan"))
    metrics = [
        ("raw.invoice_count", raw["invoices"].count()),
        ("raw.premium_billed", raw["invoices"].agg(F.sum(to_number(F.col("amount_due")))).first()[0]),
        ("raw.amount_paid", raw["payments"].agg(F.sum(to_number(F.col("amount_paid")))).first()[0]),
        ("removed.duplicate_and_orphan_payments", removed_payments.agg(F.sum("amount_paid")).first()[0] or 0.0),
        ("raw.distinct_policies", raw["policies"].select("policy_id").distinct().count()),
        ("raw.customer_records", raw["customers"].count()),
        ("removed.merged_customer_records",
         silver["customer_xref"].filter(F.col("source_customer_id") != F.col("master_customer_id")).count()),
        ("raw.distinct_claims", raw["claims"].select("claim_id").distinct().count()),
        ("raw.claims_paid", raw["claims"].dropDuplicates().agg(F.sum(to_number(F.col("paid_amount")))).first()[0]),
        ("raw.distinct_interactions", raw["interactions"].select("interaction_id").distinct().count()),
    ]
    metrics += [(f"silver_rows.{name}", df.count()) for name, df in silver.items()]
    spark = raw["customers"].sparkSession
    return spark.createDataFrame([(m, float(v)) for m, v in metrics], "metric string, value double")
