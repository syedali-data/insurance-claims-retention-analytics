# Databricks notebook source
# MAGIC %md
# MAGIC # 02 · Silver: clean, standardise, de-duplicate, score quality, export for Snowflake
# MAGIC
# MAGIC 1. Read the **latest delivery** of each bronze table (the sources send full extracts, so the newest batch is the
# MAGIC    current truth; older batches stay in bronze as history).
# MAGIC 2. Apply the cleaning rules in `insurance_etl/transforms.py` - the same code the unit and parity tests run.
# MAGIC 3. Write the silver Delta tables.
# MAGIC 4. Score data quality before and after (30 rules) and **stop the run** if quality falls below the gate.
# MAGIC 5. Record control totals for Snowflake's reconciliation.
# MAGIC 6. Export silver + controls as Parquet to `lake/export/silver/`, where Snowflake's stage picks them up.

# COMMAND ----------

dbutils.widgets.text("catalog", "", "Catalog (blank = workspace default)")
dbutils.widgets.text("storage_account", "", "ADLS Gen2 storage account")
dbutils.widgets.text("container", "lake", "Container")
dbutils.widgets.text("run_id", "manual", "Run id (ADF passes its pipeline RunId)")
dbutils.widgets.text("min_pass_rate", "0.95", "Quality gate: minimum share of silver records passing every rule")

# COMMAND ----------

import json
import os
import sys

from pyspark.sql import functions as F

# the notebook lives in azure/databricks/notebooks; the shared package is one folder up
sys.path.insert(0, os.path.abspath(".."))
from insurance_etl import quality as Q  # noqa: E402
from insurance_etl import transforms as T  # noqa: E402

catalog = dbutils.widgets.get("catalog") or spark.catalog.currentCatalog()
account = dbutils.widgets.get("storage_account").strip()
container = dbutils.widgets.get("container").strip()
run_id = dbutils.widgets.get("run_id")
min_pass_rate = float(dbutils.widgets.get("min_pass_rate"))
assert account, "Fill in the storage_account widget (or pass it from ADF)."
lake = f"abfss://{container}@{account}.dfs.core.windows.net"
export_root = f"{lake}/export/silver"

spark.conf.set("spark.sql.session.timeZone", "UTC")
spark.conf.set("spark.sql.parquet.outputTimestampType", "TIMESTAMP_MICROS")   # plain timestamps Snowflake reads cleanly
spark.sql(f"CREATE SCHEMA IF NOT EXISTS `{catalog}`.silver")

TABLES = ["customers", "policies", "renewals", "products", "agents", "invoices", "payments", "claims", "interactions"]

# COMMAND ----------

# MAGIC %md
# MAGIC ### 1 · Latest delivery of each source

# COMMAND ----------

raw, batches = {}, {}
for t in TABLES:
    bronze = spark.table(f"`{catalog}`.bronze.{t}")
    latest = bronze.agg(F.max("_ingest_date")).first()[0]
    assert latest is not None, f"bronze.{t} is empty - run 01_bronze_ingest first"
    raw[t] = T.business_columns(bronze.filter(F.col("_ingest_date") == latest)).cache()
    batches[t] = latest
display(spark.createDataFrame([(t, d, raw[t].count()) for t, d in batches.items()],
                              "table string, ingest_date string, rows long"))

# COMMAND ----------

# MAGIC %md
# MAGIC ### 2-3 · Clean and write silver

# COMMAND ----------

silver_frames = T.clean_all(raw)
for name, df in silver_frames.items():
    (df.write.mode("overwrite").option("overwriteSchema", "true")
       .saveAsTable(f"`{catalog}`.silver.{name}"))
silver = {name: spark.table(f"`{catalog}`.silver.{name}") for name in silver_frames}
display(spark.createDataFrame([(n, df.count()) for n, df in silver.items()], "silver_table string, rows long"))

# COMMAND ----------

# MAGIC %md
# MAGIC ### 4 · Data-quality scorecard and quality gate

# COMMAND ----------

rule_results, source_summary = Q.scorecard(raw, silver)
stamp = [F.lit(run_id).alias("run_id"), F.current_timestamp().alias("scored_at")]
rule_results = rule_results.select(*stamp, "*")
source_summary = source_summary.select(*stamp, "*")
rule_results.write.mode("append").option("mergeSchema", "true").saveAsTable(f"`{catalog}`.silver.dq_rule_results")
source_summary.write.mode("append").option("mergeSchema", "true").saveAsTable(f"`{catalog}`.silver.dq_source_summary")

totals = source_summary.agg(F.sum("records_before"), F.sum("pass_all_before"),
                            F.sum("records_after"), F.sum("pass_all_after")).first()
pass_before, pass_after = totals[1] / totals[0], totals[3] / totals[2]
print(f"Records passing every rule: {pass_before:.1%} raw -> {pass_after:.1%} silver")
display(source_summary.orderBy("source"))
display(rule_results.filter("failing_before > 0").orderBy("source", "rule"))

if pass_after < min_pass_rate:
    raise RuntimeError(f"Quality gate failed: {pass_after:.1%} of silver records pass every rule "
                       f"(minimum {min_pass_rate:.0%}). Nothing was exported to Snowflake.")

# COMMAND ----------

# MAGIC %md
# MAGIC ### 5 · Control totals for Snowflake's reconciliation

# COMMAND ----------

controls = Q.control_totals(raw, silver).select(F.lit(run_id).alias("run_id"), "metric", "value")
controls.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"`{catalog}`.silver.control_totals")
display(controls)

# COMMAND ----------

# MAGIC %md
# MAGIC ### 6 · Export to ADLS for Snowflake
# MAGIC One folder per table, overwritten each run. Snowflake's `AUDIT.SP_LOAD_STAGING` truncates and reloads from here.

# COMMAND ----------

exports = dict(silver)
exports["control_totals"] = spark.table(f"`{catalog}`.silver.control_totals")
exports["dq_rule_results"] = rule_results
for name, df in exports.items():
    df.coalesce(1).write.mode("overwrite").parquet(f"{export_root}/{name}/")
print(f"Exported {len(exports)} tables to {export_root}/")

# COMMAND ----------

dbutils.notebook.exit(json.dumps({
    "run_id": run_id,
    "batches": batches,
    "dq_pass_rate_before": round(pass_before, 4),
    "dq_pass_rate_after": round(pass_after, 4),
    "silver_rows": {n: df.count() for n, df in silver.items()},
}))
