# Azure version: ADF + ADLS Gen2 + Databricks + Snowflake + Power BI

The same project, rebuilt as a cloud data-engineering pipeline. Same data, same rules, same KPIs - but the
work now runs where it would in a bank or insurer:

```mermaid
flowchart LR
    SRC[8 source extracts] -->|upload script| LAND[(ADLS Gen2<br/>lake/landing)]
    subgraph ADF[Azure Data Factory - pl_insurance_daily_refresh]
        direction LR
        B[01 bronze ingest<br/>Databricks] --> S[02 silver transform<br/>Databricks]
        S --> L[SP_LOAD_STAGING<br/>Snowflake]
        L --> C[SP_BUILD_CORE<br/>Snowflake]
        C --> R[SP_RUN_RECONCILIATION<br/>Snowflake]
    end
    LAND --> B
    B --> BR[(bronze Delta<br/>raw + metadata)]
    S --> SI[(silver Delta<br/>clean + DQ scores)]
    S -->|Parquet| EXP[(lake/export)]
    EXP --> L
    R -->|all checks pass| PBI[Power BI<br/>MART views + RLS]
```

| Layer | Where | What happens |
|---|---|---|
| Landing | ADLS Gen2 `lake/landing/` | Each delivery in its own `ingest_date=` folder |
| Bronze | Databricks Delta | Auto Loader loads only new files; every value kept as text; source file + run id recorded |
| Silver | Databricks Delta | 30 data-quality rules, duplicate-customer resolution, duplicate-charge detection; **run fails if fewer than 95% of records pass** |
| Staging | Snowflake `STAGING` | Truncate + `COPY INTO` from Parquet, matched by column name |
| Core | Snowflake `CORE` | Star schema built by a stored procedure (6 dimensions, 4 facts) |
| Mart | Snowflake `MART` | Reporting views + KPI views; the only schema Power BI can read; no customer contact details |
| Audit | Snowflake `AUDIT` | Load log, DQ history, 23 reconciliation checks per run; **procedure raises an error on any failure** |

### What's tested without a cloud account
`python -m pytest azure/tests` (also runs in GitHub Actions on every push):

- **PySpark vs pandas parity** on all 762,931 raw records: same row counts, same customer merges record for
  record, same dollar totals, same failing count for every one of the 30 quality rules.
- **Snowflake SQL**: every statement parses as Snowflake SQL; then the staging DDL, core build, MART views and
  reconciliation view are translated to DuckDB and run against the Databricks Parquet export - all 23
  reconciliation checks pass and every KPI view matches the local warehouse.
- **ADF definitions**: references resolve, activities chain in order, notebook paths and parameters exist,
  every called procedure exists.

What can only be checked in your own accounts: Azure permissions, the Snowflake Scripting control flow inside
the procedures, and the ADF import itself. The steps below say what "working" looks like at each stage.

---

## Before you start

- **Time:** an evening for steps 1-6, another for 7-10.
- **Cost:** the Azure free credit and the Snowflake trial ($400 of credit, 30 days) cover this if you
  shut things down. The Databricks cluster is the main cost: it auto-terminates when idle, and most of each
  pipeline run is the cluster starting up.
- **Region:** use **Canada Central** for everything (Azure resources and the Snowflake account).
- **Tools on your laptop:** Python 3.10+, [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli),
  OpenSSL (comes with Git for Windows: use Git Bash), Power BI Desktop.
- Build the local project first: `python run_all.py --no-notebooks` (creates `data/raw/`).
- Push this repo to **your GitHub** (public): Databricks and ADF both read it from there.

Names used below - pick your own and keep a note of them:

| Thing | Example name |
|---|---|
| Resource group | `rg-insurance-demo` |
| Storage account (lower case, no dashes, globally unique) | `stinsurancedemo01` |
| Databricks workspace | `dbw-insurance-demo` |
| Access connector | `ac-insurance-demo` |
| Key Vault | `kv-insurance-demo01` |
| Data factory | `adf-insurance-demo01` |

---

## 1. Azure account and cost guard-rails

1. Create an Azure account. **Then upgrade the subscription to pay-as-you-go** (Subscriptions → your
   subscription → *Upgrade*). Free-trial subscriptions are capped at 4 vCPUs and can't run Databricks clusters
   reliably; your free credit still applies after upgrading.
2. **Cost Management → Budgets → Add**: monthly budget of e.g. CAD 20 with an email alert at 50% and 90%.
3. Create the resource group `rg-insurance-demo` in Canada Central.

## 2. Storage (ADLS Gen2) and the landing zone

1. Create a **Storage account** in the resource group: Standard, LRS, and on the *Advanced* tab tick
   **Enable hierarchical namespace** (that is what makes it ADLS Gen2).
2. In the storage account → *Containers* → create a container named **`lake`**.
3. Storage account → *Access control (IAM)* → *Add role assignment* → **Storage Blob Data Contributor** → yourself.
   (Role assignments can take a few minutes to start working.)
4. Upload the source extracts:
   ```bash
   az login
   pip install -r azure/requirements-cloud.txt
   python azure/scripts/upload_raw_to_adls.py --account stinsurancedemo01
   ```
   ✅ In the portal you should see `lake/landing/<system>/<table>/ingest_date=<today>/` with 9 CSV files.

## 3. Databricks workspace and cluster

1. Create an **Azure Databricks** workspace in the resource group, pricing tier **Premium** (or *Trial
   (Premium - 14-Days Free DBUs)*). New workspaces come with Unity Catalog enabled.
2. Launch the workspace → *Compute* → *Create compute*:
   - **Single node**, access mode **Dedicated** (single user: you)
   - Runtime: latest **LTS** (15.4 LTS or newer)
   - Node type: a 4-core VM such as `Standard_D4ds_v5` or `Standard_DS3_v2`
   - **Terminate after 20 minutes** of inactivity
   If creation fails with a quota error, request a vCPU quota increase for that VM family in
   *Subscriptions → Usage + quotas*.
3. Copy the **cluster ID** (cluster page → *More* → *View JSON*, `cluster_id`) - ADF needs it.

## 4. Let Unity Catalog read and write the lake

1. In the Azure portal create an **Access Connector for Azure Databricks** (`ac-insurance-demo`) in the resource
   group. Copy its **Resource ID**.
2. Storage account → *Access control (IAM)* → **Storage Blob Data Contributor** → *Managed identity* →
   the access connector.
3. In Databricks → *Catalog* → *External data* → **Credentials** → *Create credential* → Azure Managed Identity,
   paste the access connector resource ID. Name it `cred_lake`.
4. *External data* → **External locations** → *Create* → name `lake`,
   URL `abfss://lake@stinsurancedemo01.dfs.core.windows.net/`, credential `cred_lake` → **Test connection**.
5. Your workspace has a default catalog named after the workspace (notebook 00 prints it, e.g.
   `dbw_insurance_demo`). You'll use it: leave the `catalog` widget blank when running notebooks by hand, or
   create your own catalog and type its name in the widget. Note the name - ADF needs it in step 9.

## 5. Get the code into Databricks and run the notebooks

1. *Workspace* → *Create* → **Git folder** → paste your GitHub repo URL. It appears under
   `/Workspace/Users/<your email>/insurance-claims-retention-analytics`.
2. Open `azure/databricks/notebooks/00_setup_and_checks`, attach your cluster, fill in the `storage_account`
   widget, *Run all*. ✅ "All 8 source folders found."
3. Run `01_bronze_ingest` with the same widgets. ✅ 9 tables, 762,931 rows loaded.
   Run it again with `run_id` set to `manual-2`: ✅ 0 new rows - Auto Loader remembers what it has loaded.
   (The count only includes rows tagged with the current `run_id`, so rerunning as `manual` shows 762,931
   again even though nothing new was loaded. ADF passes a new run id every time.)
4. Run `02_silver_transform`. ✅ "Records passing every rule: 92.5% raw -> 99.8% silver", and
   `lake/export/silver/` holds 12 folders of Parquet.

## 6. Generate the key pair for the ADF service user

Snowflake is retiring passwords for service accounts, so ADF signs in with a key pair. In Git Bash / a terminal:

```bash
openssl genrsa 2048 | openssl pkcs8 -topk8 -inform PEM -out rsa_key.p8 -nocrypt
openssl rsa -in rsa_key.p8 -pubout -out rsa_key.pub
```

Keep `rsa_key.p8` private (never commit it - `.gitignore` already excludes `*.p8`). The public key goes into
Snowflake in step 7; the private key goes into Key Vault in step 8.

## 7. Snowflake

1. Sign up for a trial: cloud **Microsoft Azure**, region **Canada Central**, edition **Enterprise** or Standard.
2. Open a SQL worksheet and run the files in `azure/snowflake/` **in this order**:

   | Step | Run | Notes |
   |---|---|---|
   | a | `00_account_setup.sql` | Replace `<storage_account>`, `<azure_tenant_id>` (Entra ID → Overview), and `<adf_public_key>` (the text of `rsa_key.pub` between the BEGIN/END lines, on one line) |
   | b | Consent | Open the `AZURE_CONSENT_URL` from the last result and accept. Then in the storage account's IAM, give the app named in `AZURE_MULTI_TENANT_APP_NAME` the **Storage Blob Data Reader** role |
   | c | `01_staging_and_audit.sql` | Replace `<storage_account>`. Then `LIST @STAGING.SILVER_STAGE;` ✅ shows the Parquet files from step 5 |
   | d | `02_sp_load_staging.sql`, `03_sp_build_core.sql` | Creates the procedures |
   | e | `CALL AUDIT.SP_LOAD_STAGING('setup'); CALL CORE.SP_BUILD_CORE();` | The views in the next step need the CORE tables to exist |
   | f | `04_mart_views.sql`, `05_reconciliation.sql`, `06_daily_refresh.sql` | |
   | g | `CALL AUDIT.SP_RUN_RECONCILIATION('setup');` | ✅ "23 of 23 reconciliation checks passed" |

3. Compare `SELECT * FROM MART.EXEC_SUMMARY_YEARLY ORDER BY year;` with the local
   `reports/kpi_report.xlsx` → *Executive summary*. They should match.
4. Note your **account identifier** (format `ORGNAME-ACCOUNTNAME`). The surest way to get it:
   `SELECT CURRENT_ORGANIZATION_NAME() || '-' || CURRENT_ACCOUNT_NAME();` - don't confuse the account name
   with your login username, which the account menu also shows.

## 8. Key Vault

1. Create a **Key Vault** (`kv-insurance-demo01`), permission model **Azure role-based access control**.
2. Give yourself **Key Vault Secrets Officer** on it.
3. Add two secrets:
   - `databricks-pat`: in Databricks → your profile → *Settings* → *Developer* → *Access tokens* → generate one
     (90-day lifetime is fine).
   - `snowflake-svc-adf-private-key`: the `rsa_key.p8` file **as it is, with its real line breaks**:
     ```bash
     az keyvault secret set --vault-name kv-insurance-demo01 --name snowflake-svc-adf-private-key --file rsa_key.p8 --query name -o tsv
     ```
     (`--query name` stops the CLI from printing the key.) The "write `\n` for each line break" rule in
     Microsoft's docs is only for pasting the key *inline* into the linked-service JSON, where JSON turns `\n`
     into a line break. A Key Vault secret is passed through as stored, so it must hold the real PEM text.

## 9. Azure Data Factory

1. Create a **Data Factory** (V2) in the resource group. It gets a system-assigned managed identity.
2. Key Vault → *Access control (IAM)* → **Key Vault Secrets User** → the data factory's managed identity.
3. Load the definitions - either way works:
   - **Git integration (recommended, and worth mentioning in interviews):** ADF Studio → *Manage* →
     *Git configuration* → GitHub → your repo, collaboration branch `main`, **root folder `/azure/adf/`**.
     The linked services, pipeline and trigger appear in ADF Studio.
   - **Or paste:** create each linked service / the pipeline / the trigger in ADF Studio, open its code view
     (`{}`), and paste the matching JSON file from `azure/adf/`.
4. Open each linked service, replace the `<placeholders>`, and press **Test connection**:
   - `ls_keyvault`: your vault URL.
   - `ls_databricks`: workspace URL (e.g. `adb-1234567890123456.7.azuredatabricks.net`) and cluster ID.
   - `ls_snowflake`: account identifier. If the private-key field offers *Azure Key Vault*, keep it pointed at
     `snowflake-svc-adf-private-key`.
5. Open `pl_insurance_daily_refresh` → *Parameters*: set `repoPath` to
   `/Users/<your Databricks login email>/insurance-claims-retention-analytics`, `storageAccount`, and
   `catalog` to your catalog's name (step 4.5). ADF can't send an empty notebook parameter to Databricks.
6. **Debug**. ✅ Five green activities. Open the output of `nb_02_silver_transform` to see the notebook's
   exit value (DQ pass rates, row counts) and a link to the Databricks run. In Snowflake: `SELECT * FROM AUDIT.RECONCILIATION_RESULTS ORDER BY checked_at DESC;`
7. **Publish all.** Start `tr_daily_0600` only if you want daily runs (it is created stopped).
8. Optional alerting: *Monitor* → *Alerts & metrics* → new alert rule on **Failed pipeline runs** → email.

**Prove the safety nets work** (good interview story):
- *Quality gate:* debug the pipeline with `minPassRate` = `0.999`. Silver is 99.8% clean, so
  `nb_02_silver_transform` stops with "Quality gate failed" and nothing reaches Snowflake.
- *Reconciliation:* simulate a broken load in Snowflake, then reconcile:
  ```sql
  DELETE FROM STAGING.CLAIMS WHERE claim_status = 'Denied';
  CALL CORE.SP_BUILD_CORE();
  CALL AUDIT.SP_RUN_RECONCILIATION('tamper-test');   -- raises "Reconciliation failed"
  SELECT check_name, source_value, warehouse_value FROM AUDIT.RECONCILIATION_RESULTS
  WHERE run_id = 'tamper-test' AND status = 'FAIL';   -- names the claims checks that broke
  ```
  Then run the pipeline again (or `CALL AUDIT.SP_DAILY_REFRESH('repair-1');`) to restore everything.

## 10. Power BI on Snowflake

1. Power BI Desktop → *Get data* → **Snowflake**.
   Server `ORGNAME-ACCOUNTNAME.snowflakecomputing.com`, warehouse `REPORTING_WH`, role `INSURANCE_REPORTER`
   (*Advanced options*). Sign in with your Snowflake user (trial accounts still accept a password; recent
   Power BI Desktop versions also offer key-pair sign-in).
2. In the navigator open **INSURANCE_DB → MART** and select: `DIM_DATE`, `DIM_CUSTOMER`, `DIM_POLICY`,
   `DIM_PRODUCT`, `DIM_AGENT`, `DIM_CLAIM_TYPE`, `FACT_PREMIUM`, `FACT_CLAIMS`, `FACT_INTERACTIONS`,
   `FACT_RENEWALS`, `FACT_POLICY_MONTH`, `FACT_DUPLICATE_CHARGES`, `SECURITY_USER_REGION`. Import mode.
3. Follow `powerbi/dashboard_build_guide.md` from section 2. The DAX in `powerbi/DAX_measures.md` works
   unchanged: Snowflake column names are upper case, and DAX names are not case-sensitive.

---

## Shut it down

- ADF: stop the trigger.
- Snowflake: run `azure/snowflake/99_teardown.sql` (or let the trial expire).
- Azure: delete the resource group `rg-insurance-demo` - this removes storage, Databricks, Key Vault and ADF in one go.
  Check *Cost Management* the next day.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Cluster won't start: quota / "QuotaExceeded" | Subscription still on free trial, or no vCPU quota for that VM family. Upgrade to pay-as-you-go; request quota (step 3) |
| `403` / `AuthorizationPermissionMismatch` reading `abfss://` | Access connector missing **Storage Blob Data Contributor**, or role assignment still propagating (wait 5-10 min) |
| `00_setup` can't list landing | External location URL must be `abfss://lake@<account>.dfs.core.windows.net/` (dfs, not blob) |
| `CONFIG_NOT_AVAILABLE` ... `spark.sql.parquet.outputTimestampType` | Notebook is attached to **Serverless**. Switch the compute dropdown to your cluster and *Run all* again |
| `ModuleNotFoundError: insurance_etl` | Run the notebooks from the **Git folder**, not a copied notebook; the code imports from `azure/databricks/` |
| Snowflake `LIST @STAGING.SILVER_STAGE` is empty or denied | Consent URL not accepted, or the Snowflake app lacks **Storage Blob Data Reader**; stage URL uses `blob.core.windows.net` |
| `COPY INTO` column mismatch | A silver column changed: update `01_staging_and_audit.sql`. The local test `test_staging_loaded_every_silver_row` catches this |
| ADF Snowflake test: "Failed to parse PEM block containing the private key" | The Key Vault secret holds literal `\n` text instead of real line breaks: upload `rsa_key.p8` itself (step 8). Also check *Private key passphrase* is empty - browsers sometimes autofill it |
| ADF Snowflake test: `HTTP: 404` on `/session/v1/login-request` | Wrong account identifier (often the username was used as the account name). Run the query in step 7.4 |
| ADF Snowflake test: JWT / authentication error | Public key on `SVC_ADF` doesn't match the private key: `DESC USER SVC_ADF;` and compare `RSA_PUBLIC_KEY_FP` |
| ADF Databricks activity: "Expected both 'key' and 'value' to be set on elements in the field 'base_parameters'" | A pipeline parameter passed to the notebook is empty (usually `catalog`). Set it to your catalog name (step 9.5) |
| ADF Databricks activity: notebook not found | `repoPath` must start with `/Users/<email>/...` and match the Git folder name |
| `sf_reconcile` fails | Working as designed: read `AUDIT.RECONCILIATION_RESULTS` for the run - the failing check names the table |

## Production upgrades you can talk about

- **Managed identities instead of tokens:** ADF → Databricks with its managed identity and a job cluster per
  run (needs Unity Catalog grants for the service principal and a shared-access cluster).
- **Incremental silver with `MERGE`** for sources that send changes (CDC) instead of full extracts.
- **Snowflake Dynamic Tables or Streams + Tasks** to build CORE incrementally.
- **Unity Catalog lineage and Snowflake access history** for audit.
- **Infrastructure as code** (Bicep/Terraform) for the Azure resources, and ADF CI/CD with ARM templates
  from the `adf_publish` branch.
