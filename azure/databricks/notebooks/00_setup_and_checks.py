# Databricks notebook source
# MAGIC %md
# MAGIC # 00 · One-time setup and connectivity check
# MAGIC
# MAGIC Run this once after following **azure/README.md, steps 1-4**. It creates the `bronze` and `silver` schemas in
# MAGIC your Unity Catalog catalog and confirms Databricks can read the landing folder in ADLS Gen2.
# MAGIC
# MAGIC | Widget | Example |
# MAGIC |---|---|
# MAGIC | `catalog` | leave blank to use the workspace's default catalog |
# MAGIC | `storage_account` | `stinsurancedemo01` |
# MAGIC | `container` | `lake` |

# COMMAND ----------

dbutils.widgets.text("catalog", "", "Catalog (blank = workspace default)")
dbutils.widgets.text("storage_account", "", "ADLS Gen2 storage account")
dbutils.widgets.text("container", "lake", "Container")

catalog = dbutils.widgets.get("catalog") or spark.catalog.currentCatalog()
account = dbutils.widgets.get("storage_account").strip()
container = dbutils.widgets.get("container").strip()
assert account, "Fill in the storage_account widget at the top of the notebook."
lake = f"abfss://{container}@{account}.dfs.core.windows.net"
print(f"catalog = {catalog}\nlake    = {lake}")

# COMMAND ----------

for schema, comment in (("bronze", "Raw extracts exactly as delivered, plus load metadata. Append-only."),
                        ("silver", "Cleaned, standardised, de-duplicated tables and data-quality results.")):
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS `{catalog}`.{schema} COMMENT '{comment}'")
display(spark.sql(f"SHOW SCHEMAS IN `{catalog}`"))

# COMMAND ----------

# MAGIC %md
# MAGIC ### Can Databricks see the landing files?
# MAGIC If this cell fails with a permissions error, revisit README step 4 (access connector, storage credential and
# MAGIC external location).

# COMMAND ----------

landing = dbutils.fs.ls(f"{lake}/landing/")
display(landing)
expected = {"billing/", "claims/", "contact_centre/", "crm/", "distribution/", "payments/", "policy_admin/",
            "product_catalog/"}
missing = expected - {f.name for f in landing}
print("All 8 source folders found." if not missing else f"Missing source folders: {sorted(missing)} - run the upload script.")
