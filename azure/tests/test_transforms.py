"""Unit tests for the PySpark cleaning rules, on small hand-made examples."""
import datetime as dt

from pyspark.sql import functions as F

from insurance_etl import transforms as T


def one_col(spark, values, fn):
    df = spark.createDataFrame([(v,) for v in values], "v string")
    return [r[0] for r in df.select(fn(F.col("v"))).collect()]


def test_smart_title_fixes_caps_and_keeps_mixed_case(spark):
    out = one_col(spark, ["JEAN-PIERRE", "  mary   ann ", "McDonald", "O'BRIEN", "Émilie"], T.smart_title)
    assert out == ["Jean-Pierre", "Mary Ann", "McDonald", "O'brien", "Émilie"]


def test_phone_normalised_or_null(spark):
    out = one_col(spark, ["(519) 555-0123", "519.555.0123", "+1 519 555 0123", "15195550123", "555-0123", None],
                  T.normalise_phone)
    assert out == ["+15195550123"] * 4 + [None, None]


def test_province_aliases(spark):
    out = one_col(spark, ["ON", " Ont. ", "québec", "B.C.", "Narnia"], T.normalise_province)
    assert out == ["ON", "ON", "QC", "BC", None]


def test_parse_date_tries_formats_in_order_and_never_guesses(spark):
    fn = lambda c: T.parse_date(c, "yyyy-MM-dd", "MM/dd/yyyy", "yyyyMMdd")  # noqa: E731
    out = one_col(spark, ["2023-01-05", "01/05/2023", "20230105", "05-01-2023", "", None], fn)
    assert out == [dt.date(2023, 1, 5)] * 3 + [None, None, None]


def test_to_number_handles_currency_text(spark):
    out = one_col(spark, ["$1,234.56", " 99 ", "-5.5", "abc", "", None], T.to_number)
    assert out == [1234.56, 99.0, -5.5, None, None, None]


def test_duplicate_charge_flag(spark):
    rows = [("P1", "INV1", "2025-01-01", "100.00"), ("P2", "INV1", "2025-01-02", "100.00"),   # charged twice
            ("P3", "INV2", "2025-01-01", "50.00"), ("P4", "INV2", "2025-01-20", "50.00"),     # 19 days apart: not a dup
            ("P5", "INV3", "2025-01-01", "10.00"), ("P6", "INV3", "2025-01-01", "15.00")]      # different amounts
    raw = spark.createDataFrame(rows, "payment_id string, invoice_id string, payment_date string, amount_paid string")
    raw = raw.withColumn("policy_id", F.lit("X")).withColumn("payment_method", F.lit("PAD")) \
             .withColumn("processor_ref", F.lit("T"))
    invoices = spark.createDataFrame([("INV1",), ("INV2",)], "invoice_id string")
    out = {r.payment_id: (r.is_duplicate_charge, r.is_orphan)
           for r in T.clean_payments(raw, invoices).collect()}
    assert out == {"P1": (False, False), "P2": (True, False), "P3": (False, False), "P4": (False, False),
                   "P5": (False, True), "P6": (False, True)}


def test_customer_resolution_oldest_record_survives_and_backfills_email(spark):
    cols = ("customer_id string, first_name string, last_name string, date_of_birth string, gender string, "
            "province string, city string, postal_code string, email string, phone string, "
            "preferred_language string, customer_since string")
    rows = [
        ("C2", "ANNA", "lee", "1990/02/03", "f", "ont.", "London", "N6A 1A1", None, "519-555-0101", "EN", "2024-05-01"),
        ("C1", "Anna", "Lee", "1990-02-03", "F", "ON", "London", "N6A 1A1", None, None, "EN", "2020-01-01"),
        ("C3", "Bob", "Ray", "Feb 03, 1980", "M", "AB", "Calgary", "T2P 1A1", "BOB@X.CA", None, "EN", "2021-01-01"),
    ]
    customers, xref = T.clean_customers(spark.createDataFrame(rows, cols))
    got = {r.customer_id: r for r in customers.collect()}
    assert set(got) == {"C1", "C3"}
    assert got["C1"].phone == "+15195550101"           # back-filled from the duplicate
    assert got["C1"].source_records == 2
    assert got["C3"].email == "bob@x.ca"
    assert {r.source_customer_id: r.master_customer_id for r in xref.collect()} == {"C1": "C1", "C2": "C1", "C3": "C3"}


def test_claims_with_impossible_dates_are_kept_but_flagged(spark):
    cols = ("claim_id string, policy_id string, claim_type string, adjuster_team string, incident_date string, "
            "reported_date string, decision_date string, paid_date string, claim_status string, "
            "claimed_amount string, approved_amount string, paid_amount string")
    rows = [("K1", "P", "Dental", "TEAM-A", "2025-01-01", "2025-01-05", "2025-01-02", None, "APPR", "100", "80", "80"),
            ("K2", "P", "Dental", "Team B", "2025-01-01", "2025-01-05", "2025-01-08", None, "den", None, "0", "0")]
    out = {r.claim_id: r for r in T.clean_claims(spark.createDataFrame(rows, cols)).collect()}
    assert out["K1"].decision_date is None and out["K1"].dq_issue == T.BAD_DATES_ISSUE
    assert out["K1"].adjuster_team == "Team A" and out["K1"].claim_status == "Approved"
    assert out["K2"].dq_issue == T.MISSING_AMOUNT_ISSUE and out["K2"].claim_status == "Denied"
