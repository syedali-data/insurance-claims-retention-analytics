"""
Silver-layer transformations in PySpark.

Pure functions - DataFrame in, DataFrame out. Nothing here reads files, writes tables or touches
dbutils, so the same code runs in a Databricks notebook and in a local pytest session
(azure/tests/). The rules are the same as the pandas pipeline (src/etl_pipeline.py), and
azure/tests/test_parity_with_local_pipeline.py checks that both give identical results.

Written for Spark 3.5+ (Databricks Runtime 15.4 LTS and later) with ANSI mode on: every parse
uses a try_* function or a guarded cast, so one bad value becomes NULL instead of failing the job.
"""
from __future__ import annotations

from pyspark.sql import Column, DataFrame, Window
from pyspark.sql import functions as F

# ------------------------------------------------------------------------------------------------
# Reference mappings (one place, shared with quality.py)
# ------------------------------------------------------------------------------------------------
VALID_PROVINCES = ["ON", "QC", "BC", "AB", "MB", "SK", "NS", "NB", "NL", "PE"]
PROVINCE_ALIASES = {
    "on": "ON", "ontario": "ON", "ont.": "ON",
    "qc": "QC", "quebec": "QC", "québec": "QC", "que.": "QC",
    "bc": "BC", "british columbia": "BC", "b.c.": "BC",
    "ab": "AB", "alberta": "AB", "alta.": "AB",
    "mb": "MB", "manitoba": "MB", "man.": "MB",
    "sk": "SK", "saskatchewan": "SK", "sask.": "SK",
    "ns": "NS", "nova scotia": "NS", "n.s.": "NS",
    "nb": "NB", "new brunswick": "NB", "n.b.": "NB",
    "nl": "NL", "newfoundland and labrador": "NL", "nfld.": "NL",
    "pe": "PE", "prince edward island": "PE", "p.e.i.": "PE",
}
CLAIM_STATUS_MAP = {
    "approved": "Approved", "appr": "Approved",
    "denied": "Denied", "den": "Denied", "declined": "Denied",
    "pending": "Pending", "pend": "Pending",
    "under review": "Under Review", "in review": "Under Review", "under_review": "Under Review",
}
CONTACT_CHANNEL_MAP = {"phone": "Phone", "phone call": "Phone", "email": "Email", "e-mail": "Email", "chat": "Chat",
                       "live chat": "Chat", "advisor/branch": "Advisor/Branch", "branch": "Advisor/Branch"}
FREQUENCY_MAP = {"monthly": "Monthly", "m": "Monthly", "annual": "Annual", "a": "Annual", "annually": "Annual"}
GENDER_MAP = {"f": "F", "female": "F", "m": "M", "male": "M", "x": "X"}
AGENT_CHANNEL_MAP = {"career advisor": "Career Advisor", "broker": "Broker", "bank partner": "Bank Partner",
                     "direct": "Direct"}
UNKNOWN_AGENT_ID = "AG0000"
BAD_DATES_ISSUE = "decision date before reported date (turnaround excluded)"
MISSING_AMOUNT_ISSUE = "claimed amount missing"

# Bronze adds these columns to every table; silver works on business columns only
METADATA_COLUMNS = ["_source_file", "_ingest_date", "_ingested_at", "_run_id", "_rescued_data"]


# ------------------------------------------------------------------------------------------------
# Column helpers
# ------------------------------------------------------------------------------------------------
def lookup(col: Column, mapping: dict) -> Column:
    """Map values through a dict; unknown values become NULL (never an error under ANSI mode)."""
    m = F.create_map(*[F.lit(x) for kv in mapping.items() for x in kv])
    return F.try_element_at(m, col)


def parse_date(col: Column, *formats: str) -> Column:
    """Try explicit formats in order. Nothing is guessed: an unparseable value becomes NULL."""
    c = F.trim(col)
    return F.coalesce(*[F.try_to_timestamp(c, F.lit(fmt)) for fmt in formats]).cast("date")


def to_number(col: Column) -> Column:
    """'$1,234.56', ' 1234.5 ' or '1234' -> 1234.56 as double. Anything else -> NULL."""
    cleaned = F.regexp_replace(col, r"[$,\s]", "")
    return F.when(cleaned.rlike(r"^-?\d+(\.\d+)?$"), cleaned.cast("double"))


def blank_to_null(col: Column) -> Column:
    return F.when(F.trim(col) == "", None).otherwise(col)


def smart_title(col: Column) -> Column:
    """Fix names typed in ALL CAPS or all lower case; leave mixed-case names (McDonald) alone."""
    name = F.trim(F.regexp_replace(col, r"\s+", " "))
    # initcap only splits on spaces, so temporarily space out hyphens: jean-pierre -> Jean-Pierre
    titled = F.regexp_replace(F.initcap(F.regexp_replace(name, "-", "- ")), "- ", "-")
    return F.when((name == F.upper(name)) | (name == F.lower(name)), titled).otherwise(name)


def normalise_phone(col: Column) -> Column:
    digits = F.regexp_replace(col, r"\D", "")
    ten = F.when((F.length(digits) == 11) & digits.startswith("1"), F.substring(digits, 2, 10)).otherwise(digits)
    return F.when(F.length(ten) == 10, F.concat(F.lit("+1"), ten))


def normalise_province(col: Column) -> Column:
    p = F.trim(col)
    return F.when(p.isin(VALID_PROVINCES), p).otherwise(lookup(F.lower(p), PROVINCE_ALIASES))


def business_columns(df: DataFrame) -> DataFrame:
    return df.drop(*[c for c in METADATA_COLUMNS if c in df.columns])


# ------------------------------------------------------------------------------------------------
# One function per source system
# ------------------------------------------------------------------------------------------------
def clean_customers(raw: DataFrame) -> tuple[DataFrame, DataFrame]:
    """Standardise CRM records, then resolve duplicate people.

    Returns (customers, customer_xref). The oldest record of each person survives; missing email or
    phone on the survivor is back-filled from its duplicates.
    """
    df = raw.select(
        "customer_id",
        smart_title(F.col("first_name")).alias("first_name"),
        smart_title(F.col("last_name")).alias("last_name"),
        parse_date(F.col("date_of_birth"), "yyyy-MM-dd", "yyyy/MM/dd", "MMM dd, yyyy").alias("date_of_birth"),
        lookup(F.lower(F.trim("gender")), GENDER_MAP).alias("gender"),
        normalise_province(F.col("province")).alias("province"),
        "city",
        "postal_code",
        blank_to_null(F.lower(F.trim("email"))).alias("email"),
        normalise_phone(F.col("phone")).alias("phone"),
        "preferred_language",
        parse_date(F.col("customer_since"), "yyyy-MM-dd").alias("customer_since"),
    )
    df = df.withColumn("match_key", F.concat_ws(
        "|", F.lower("first_name"), F.lower("last_name"),
        F.coalesce(F.date_format("date_of_birth", "yyyy-MM-dd"), F.lit("NaT"))))

    ordered = Window.partitionBy("match_key").orderBy(F.col("customer_since").asc_nulls_last(), "customer_id")
    whole = ordered.rowsBetween(Window.unboundedPreceding, Window.unboundedFollowing)
    df = (df
          .withColumn("master_customer_id", F.first("customer_id").over(whole))
          .withColumn("best_email", F.first("email", ignorenulls=True).over(whole))
          .withColumn("best_phone", F.first("phone", ignorenulls=True).over(whole))
          .withColumn("source_records", F.count("*").over(Window.partitionBy("match_key")).cast("int")))

    xref = df.select(F.col("customer_id").alias("source_customer_id"), "master_customer_id")
    customers = (df.filter(F.col("customer_id") == F.col("master_customer_id"))
                 .select("customer_id", "first_name", "last_name", "date_of_birth", "gender", "province", "city",
                         "postal_code", F.col("best_email").alias("email"), F.col("best_phone").alias("phone"),
                         "preferred_language", "customer_since", "source_records"))
    return customers, xref


def clean_agents(raw: DataFrame) -> DataFrame:
    df = raw.dropDuplicates().select(
        "agent_id", "agent_name",
        lookup(F.lower(F.trim("channel")), AGENT_CHANNEL_MAP).alias("channel"),
        "province",
        parse_date(F.col("hire_date"), "yyyy-MM-dd").alias("hire_date"),
        "status",
    )
    unknown = df.sparkSession.createDataFrame(
        [(UNKNOWN_AGENT_ID, "Unknown / not in agent master", "Unknown", None, None, "Unknown")],
        "agent_id string, agent_name string, channel string, province string, hire_date date, status string")
    return df.unionByName(unknown)


def clean_products(raw: DataFrame) -> DataFrame:
    return raw.select(
        "product_code",
        F.trim("product_name").alias("product_name"),
        "product_line",
        to_number(F.col("term_years")).cast("int").alias("term_years"),
        "reprices_annually",
        "active_for_sale",
    )


def clean_policies(raw: DataFrame, xref: DataFrame, raw_agents: DataFrame) -> DataFrame:
    known_agents = raw_agents.select("agent_id").distinct().withColumn("_known_agent", F.lit(True))
    df = (raw.dropDuplicates()
          .join(F.broadcast(known_agents), "agent_id", "left")
          .join(xref, F.col("customer_id") == F.col("source_customer_id"), "left"))
    unknown = F.col("_known_agent").isNull()
    return df.select(
        "policy_id",
        F.col("master_customer_id").alias("customer_id"),
        "product_code",
        F.when(unknown, F.lit(UNKNOWN_AGENT_ID)).otherwise(F.col("agent_id")).alias("agent_id"),
        parse_date(F.col("issue_date"), "yyyy-MM-dd", "MM/dd/yyyy").alias("issue_date"),
        lookup(F.lower(F.trim("payment_frequency")), FREQUENCY_MAP).alias("payment_frequency"),
        "payment_method",
        to_number(F.col("coverage_amount")).alias("coverage_amount"),
        to_number(F.col("annual_premium")).alias("annual_premium"),
        F.initcap(F.trim("policy_status")).alias("policy_status"),
        parse_date(F.col("status_date"), "yyyy-MM-dd").alias("status_date"),
        blank_to_null(F.col("termination_reason")).alias("termination_reason"),
        F.col("customer_id").alias("source_customer_id"),
        unknown.alias("dq_unknown_agent"),
    )


def clean_renewals(raw: DataFrame) -> DataFrame:
    return raw.select(
        "renewal_id", "policy_id",
        parse_date(F.col("renewal_date"), "yyyy-MM-dd").alias("renewal_date"),
        to_number(F.col("previous_annual_premium")).alias("previous_annual_premium"),
        to_number(F.col("new_annual_premium")).alias("new_annual_premium"),
        "renewal_type",
    )


def clean_invoices(raw: DataFrame) -> DataFrame:
    return raw.select(
        "invoice_id", "policy_id",
        parse_date(F.col("invoice_date"), "yyyy-MM-dd", "yyyyMMdd").alias("invoice_date"),
        parse_date(F.col("due_date"), "yyyy-MM-dd", "yyyyMMdd").alias("due_date"),
        to_number(F.col("amount_due")).alias("amount_due"),
        "currency",
    )


def flag_duplicate_charges(payments: DataFrame) -> Column:
    """Same invoice + same amount + paid within one day of an earlier payment = charged twice."""
    w = Window.partitionBy("invoice_id", "amount_paid").orderBy("payment_date", "payment_id")
    gap = F.datediff("payment_date", F.lag("payment_date").over(w))
    return F.coalesce(gap <= 1, F.lit(False))


def clean_payments(raw: DataFrame, raw_invoices: DataFrame) -> DataFrame:
    known = raw_invoices.select("invoice_id").distinct().withColumn("_known_invoice", F.lit(True))
    df = (raw.select(
        "payment_id", "invoice_id", "policy_id",
        parse_date(F.col("payment_date"), "yyyy-MM-dd").alias("payment_date"),
        to_number(F.col("amount_paid")).alias("amount_paid"),
        "payment_method", "processor_ref")
        .join(known, "invoice_id", "left"))
    return df.select(
        "payment_id", "invoice_id", "policy_id", "payment_date", "amount_paid", "payment_method", "processor_ref",
        F.col("_known_invoice").isNull().alias("is_orphan"),
        flag_duplicate_charges(df).alias("is_duplicate_charge"),
    )


def clean_claims(raw: DataFrame) -> DataFrame:
    df = raw.dropDuplicates().select(
        "claim_id", "policy_id", "claim_type",
        F.concat(F.lit("Team "), F.upper(F.substring(F.trim("adjuster_team"), -1, 1))).alias("adjuster_team"),
        *[parse_date(F.col(c), "yyyy-MM-dd").alias(c)
          for c in ("incident_date", "reported_date", "decision_date", "paid_date")],
        lookup(F.lower(F.trim("claim_status")), CLAIM_STATUS_MAP).alias("claim_status"),
        *[to_number(F.col(c)).alias(c) for c in ("claimed_amount", "approved_amount", "paid_amount")],
    )
    bad_dates = F.col("decision_date") < F.col("reported_date")
    return (df
            .withColumn("dq_issue", F.when(bad_dates, F.lit(BAD_DATES_ISSUE))
                        .when(F.col("claimed_amount").isNull(), F.lit(MISSING_AMOUNT_ISSUE)))
            # an impossible decision date is kept out of turnaround maths; the claim itself stays
            .withColumn("decision_date", F.when(bad_dates, F.lit(None).cast("date")).otherwise(F.col("decision_date"))))


def clean_interactions(raw: DataFrame, xref: DataFrame) -> DataFrame:
    csat = to_number(F.col("csat_score"))
    df = raw.dropDuplicates().join(xref, F.col("customer_id") == F.col("source_customer_id"), "left")
    return df.select(
        "interaction_id",
        F.col("master_customer_id").alias("customer_id"),
        blank_to_null(F.col("policy_id")).alias("policy_id"),
        F.try_to_timestamp(F.col("interaction_ts"), F.lit("yyyy-MM-dd'T'HH:mm:ss")).alias("interaction_ts"),
        lookup(F.lower(F.trim("channel")), CONTACT_CHANNEL_MAP).alias("channel"),
        "reason",
        to_number(F.col("handle_time_min")).alias("handle_time_min"),
        F.when(csat.between(1, 5), csat).alias("csat_score"),
        "complaint_flag",
        "resolved_first_contact",
    )


def clean_all(raw: dict[str, DataFrame]) -> dict[str, DataFrame]:
    """Run every source through its cleaning function. `raw` maps table name -> business-column DataFrame."""
    customers, xref = clean_customers(raw["customers"])
    return {
        "customers": customers,
        "customer_xref": xref,
        "agents": clean_agents(raw["agents"]),
        "products": clean_products(raw["products"]),
        "policies": clean_policies(raw["policies"], xref, raw["agents"]),
        "renewals": clean_renewals(raw["renewals"]),
        "invoices": clean_invoices(raw["invoices"]),
        "payments": clean_payments(raw["payments"], raw["invoices"]),
        "claims": clean_claims(raw["claims"]),
        "interactions": clean_interactions(raw["interactions"], xref),
    }
