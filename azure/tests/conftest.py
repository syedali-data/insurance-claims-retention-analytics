import sys
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "azure" / "databricks"))   # makes `insurance_etl` importable, as in Databricks


@pytest.fixture(scope="session")
def spark():
    from pyspark.sql import SparkSession

    session = (SparkSession.builder.master("local[2]").appName("insurance-etl-tests")
               .config("spark.ui.enabled", "false")
               .config("spark.sql.shuffle.partitions", "4")
               .config("spark.sql.session.timeZone", "UTC")
               .config("spark.sql.ansi.enabled", "true")      # strictest setting: bad casts would fail loudly
               .getOrCreate())
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


@pytest.fixture(scope="session")
def root():
    return ROOT


# ---- full-data fixtures (need `python run_all.py --no-notebooks` first) ----
SOURCES = {
    "customers": "crm/customers.csv", "policies": "policy_admin/policies.csv",
    "renewals": "policy_admin/policy_renewals.csv", "products": "product_catalog/products.csv",
    "agents": "distribution/agents.csv", "invoices": "billing/invoices.csv", "payments": "payments/payments.csv",
    "claims": "claims/claims.csv", "interactions": "contact_centre/interactions.csv",
}


@pytest.fixture(scope="session")
def built(root):
    raw_dir, db = root / "data" / "raw", root / "warehouse" / "insurance.duckdb"
    if not db.exists() or not raw_dir.exists():
        pytest.skip("run `python run_all.py --no-notebooks` first")
    return raw_dir, db


@pytest.fixture(scope="session")
def raw(spark, built):
    from pyspark.sql import functions as F
    raw_dir, _ = built
    # read every column as text, exactly as Auto Loader lands it in bronze
    return {name: spark.read.option("header", True).option("inferSchema", False).csv(str(raw_dir / rel))
            .withColumn("_row_id", F.monotonically_increasing_id()).cache()
            for name, rel in SOURCES.items()}


@pytest.fixture(scope="session")
def silver(raw):
    from insurance_etl import transforms as T
    return {k: v.cache() for k, v in T.clean_all({k: v.drop("_row_id") for k, v in raw.items()}).items()}


@pytest.fixture(scope="session")
def stg(built):
    _, db = built
    con = duckdb.connect(str(db), read_only=True)
    yield lambda q: con.sql(q).df()
    con.close()


