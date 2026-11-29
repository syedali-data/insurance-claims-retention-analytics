# Databricks notebook source
# MAGIC %md
# MAGIC # 01 · Bronze: land the raw extracts as Delta tables
# MAGIC
# MAGIC **Incremental.** Auto Loader keeps a checkpoint per table, so each run loads only the files that arrived since the
# MAGIC last run. Re-running the notebook never loads a file twice.
# MAGIC
# MAGIC **Untouched.** Every column is kept as text, exactly as the source system sent it. Bronze is the audit trail:
# MAGIC if a cleaning rule is ever questioned, the original value is here. Four columns are added:
# MAGIC `_source_file`, `_ingest_date` (from the landing folder name), `_ingested_at` and `_run_id`.
# MAGIC
# MAGIC Landing layout: `lake/landing/<system>/<table>/ingest_date=YYYY-MM-DD/<file>.csv`

# COMMAND ----------

dbutils.widgets.text("catalog", "", "Catalog (blank = workspace default)")
dbutils.widgets.text("storage_account", "", "ADLS Gen2 storage account")
dbutils.widgets.text("container", "lake", "Container")
dbutils.widgets.text("run_id", "manual", "Run id (ADF passes its pipeline RunId)")

# COMMAND ----------

from pyspark.sql import functions as F

catalog = dbutils.widgets.get("catalog") or spark.catalog.currentCatalog()
account = dbutils.widgets.get("storage_account").strip()
container = dbutils.widgets.get("container").strip()
run_id = dbutils.widgets.get("run_id")
assert account, "Fill in the storage_account widget (or pass it from ADF)."
lake = f"abfss://{container}@{account}.dfs.core.windows.net"
spark.sql(f"CREATE SCHEMA IF NOT EXISTS `{catalog}`.bronze")

# bronze table -> landing folder
SOURCES = {
    "customers": "crm/customers",
    "policies": "policy_admin/policies",
    "renewals": "policy_admin/policy_renewals",
    "products": "product_catalog/products",
    "agents": "distribution/agents",
    "invoices": "billing/invoices",
    "payments": "payments/payments",
    "claims": "claims/claims",
    "interactions": "contact_centre/interactions",
}

# COMMAND ----------


def ingest(table: str, folder: str) -> int:
    checkpoints = f"{lake}/_checkpoints/bronze/{table}"
    stream = (spark.readStream.format("cloudFiles")
              .option("cloudFiles.format", "csv")
              .option("cloudFiles.schemaLocation", f"{checkpoints}/schema")
              .option("cloudFiles.inferColumnTypes", "false")      # keep everything as text in bronze
              .option("cloudFiles.partitionColumns", "ingest_date")
              .option("header", "true")
              .load(f"{lake}/landing/{folder}/")
              .withColumnRenamed("ingest_date", "_ingest_date")
              .withColumn("_source_file", F.col("_metadata.file_path"))
              .withColumn("_ingested_at", F.current_timestamp())
              .withColumn("_run_id", F.lit(run_id)))
    query = (stream.writeStream
             .option("checkpointLocation", f"{checkpoints}/checkpoint")
             .option("mergeSchema", "true")
             .trigger(availableNow=True)                        # process what's there, then stop (batch-style)
             .toTable(f"`{catalog}`.bronze.{table}"))
    query.awaitTermination()
    return spark.table(f"`{catalog}`.bronze.{table}").filter(F.col("_run_id") == run_id).count()


loaded = {table: ingest(table, folder) for table, folder in SOURCES.items()}

# COMMAND ----------

summary = spark.createDataFrame(sorted(loaded.items()), "table string, rows_loaded_this_run long")
display(summary)
print(f"Loaded {sum(loaded.values()):,} new rows into {catalog}.bronze in run {run_id}.")

# COMMAND ----------

import json

dbutils.notebook.exit(json.dumps({"run_id": run_id, "rows_loaded": loaded}))
