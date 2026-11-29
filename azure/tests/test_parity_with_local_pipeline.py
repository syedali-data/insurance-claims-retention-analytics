"""
Parity test: the PySpark silver layer must produce the same results as the pandas pipeline
(src/etl_pipeline.py) on the same raw extracts.

Needs the local build first:  python run_all.py --no-notebooks
"""
import pandas as pd
import pytest
from pyspark.sql import functions as F

from insurance_etl import quality

def test_row_counts_match(silver, stg):
    for name, df in silver.items():
        expected = stg(f"SELECT count(*) AS n FROM stg.{name}").n[0]
        assert df.count() == expected, name


def test_customer_resolution_matches(silver, stg):
    spark_xref = silver["customer_xref"].toPandas().set_index("source_customer_id").master_customer_id.sort_index()
    duck_xref = stg("SELECT * FROM stg.customer_xref").set_index("source_customer_id").master_customer_id.sort_index()
    pd.testing.assert_series_equal(spark_xref, duck_xref, check_names=False)


def test_customer_attributes_match_record_for_record(silver, stg):
    cols = ["customer_id", "first_name", "last_name", "date_of_birth", "gender", "province", "email", "phone",
            "source_records"]
    s = silver["customers"].select(cols).toPandas().sort_values("customer_id").reset_index(drop=True)
    d = stg(f"SELECT {', '.join(cols)} FROM stg.customers ORDER BY customer_id").reset_index(drop=True)
    s["date_of_birth"] = pd.to_datetime(s.date_of_birth)
    d["date_of_birth"] = pd.to_datetime(d.date_of_birth)
    s["source_records"] = s.source_records.astype("int64")
    d["source_records"] = d.source_records.astype("int64")
    mismatch = (s.fillna("<null>").astype(str) != d.fillna("<null>").astype(str)).any(axis=1)
    assert mismatch.sum() == 0, s[mismatch].head().to_string() + "\n" + d[mismatch].head().to_string()


def test_business_totals_match(silver, stg):
    def spark_val(df, expr):
        return df.agg(expr).first()[0]

    checks = [
        ("policies premium", spark_val(silver["policies"], F.sum("annual_premium")),
         stg("SELECT sum(annual_premium) FROM stg.policies").iloc[0, 0]),
        ("policies unknown agent", spark_val(silver["policies"], F.sum(F.col("dq_unknown_agent").cast("int"))),
         stg("SELECT count_if(dq_unknown_agent) FROM stg.policies").iloc[0, 0]),
        ("active policies", silver["policies"].filter("policy_status = 'Active'").count(),
         stg("SELECT count_if(policy_status = 'Active') FROM stg.policies").iloc[0, 0]),
        ("invoices billed", spark_val(silver["invoices"], F.sum("amount_due")),
         stg("SELECT sum(amount_due) FROM stg.invoices").iloc[0, 0]),
        ("invoices with parsed due date", silver["invoices"].filter("due_date IS NOT NULL").count(),
         stg("SELECT count(due_date) FROM stg.invoices").iloc[0, 0]),
        ("duplicate charges", silver["payments"].filter("is_duplicate_charge").count(),
         stg("SELECT count_if(is_duplicate_charge) FROM stg.payments").iloc[0, 0]),
        ("duplicate charge $", spark_val(silver["payments"].filter("is_duplicate_charge"), F.sum("amount_paid")),
         stg("SELECT sum(amount_paid) FROM stg.payments WHERE is_duplicate_charge").iloc[0, 0]),
        ("orphan payments", silver["payments"].filter("is_orphan").count(),
         stg("SELECT count_if(is_orphan) FROM stg.payments").iloc[0, 0]),
        ("claims paid", spark_val(silver["claims"], F.sum("paid_amount")),
         stg("SELECT sum(paid_amount) FROM stg.claims").iloc[0, 0]),
        ("claims with dq issue", silver["claims"].filter("dq_issue IS NOT NULL").count(),
         stg("SELECT count(dq_issue) FROM stg.claims").iloc[0, 0]),
        ("claims with decision", silver["claims"].filter("decision_date IS NOT NULL").count(),
         stg("SELECT count(decision_date) FROM stg.claims").iloc[0, 0]),
        ("csat answered", silver["interactions"].filter("csat_score IS NOT NULL").count(),
         stg("SELECT count(csat_score) FROM stg.interactions").iloc[0, 0]),
        ("csat mean", spark_val(silver["interactions"], F.avg("csat_score")),
         stg("SELECT avg(csat_score) FROM stg.interactions").iloc[0, 0]),
    ]
    for label, got, expected in checks:
        assert got == pytest.approx(float(expected), rel=1e-9), label

    for table, col in (("claims", "claim_status"), ("claims", "adjuster_team"), ("interactions", "channel"),
                       ("policies", "payment_frequency"), ("agents", "channel")):
        s = silver[table].groupBy(col).count().toPandas().set_index(col)["count"].sort_index()
        d = stg(f"SELECT {col}, count(*) AS count FROM stg.{table} GROUP BY 1").set_index(col)["count"].sort_index()
        pd.testing.assert_series_equal(s, d, check_names=False, check_dtype=False, obj=f"{table}.{col}")


def test_quality_scorecard_matches_pandas_report(raw, silver, root):
    rules, summary = quality.scorecard(raw, silver)
    got = rules.toPandas().set_index(["source", "rule"]).sort_index()
    expected = (pd.read_csv(root / "reports" / "data_quality_rules.csv").set_index(["source", "rule"]).sort_index())
    assert got.failing_before.astype(int).to_dict() == expected.failing_before.to_dict()
    assert got.failing_after.astype(int).to_dict() == expected.failing_after.to_dict()
    s = summary.toPandas()
    before = s.pass_all_before.sum() / s.records_before.sum()
    after = s.pass_all_after.sum() / s.records_after.sum()
    assert round(before, 3) == pytest.approx(0.925, abs=0.002) and round(after, 3) == pytest.approx(0.998, abs=0.001)


def test_control_totals_agree_with_local_reconciliation(raw, silver, stg):
    ct = {r.metric: r.value for r in
          quality.control_totals({k: v.drop("_row_id") for k, v in raw.items()}, silver).collect()}
    assert ct["raw.invoice_count"] == stg("SELECT count(*) FROM raw.invoices").iloc[0, 0]
    assert ct["raw.premium_billed"] == pytest.approx(
        stg("SELECT sum(CAST(amount_due AS DOUBLE)) FROM raw.invoices").iloc[0, 0])
    assert ct["raw.amount_paid"] - ct["removed.duplicate_and_orphan_payments"] == pytest.approx(
        stg("SELECT sum(amount_paid) FROM core.fact_premium").iloc[0, 0])
    assert ct["raw.customer_records"] - ct["removed.merged_customer_records"] == \
        stg("SELECT count(*) FROM core.dim_customer").iloc[0, 0]
    assert ct["raw.claims_paid"] == pytest.approx(stg("SELECT sum(paid_amount) FROM core.fact_claims").iloc[0, 0])
    assert ct["silver_rows.claims"] == stg("SELECT count(*) FROM stg.claims").iloc[0, 0]
