/* =====================================================================================
   00_account_setup.sql  -  one-time setup. Run in a Snowsight worksheet as ACCOUNTADMIN.

   Before running, replace the three placeholders (Ctrl+H in Snowsight):
     <storage_account>   your ADLS Gen2 account name, e.g. stinsurancedemo01
     <azure_tenant_id>   Azure portal -> Microsoft Entra ID -> Overview -> Tenant ID
     <adf_public_key>    the public key you generate in azure/README.md step 7
                         (the text between the BEGIN/END lines, on one line)

   Creates: 2 warehouses with auto-suspend, a resource monitor that stops spending at
   20 credits, the INSURANCE_DB database (STAGING / CORE / MART / AUDIT), two roles,
   a key-pair service user for Azure Data Factory, and the storage integration that lets
   Snowflake read the Parquet files Databricks exports.
   ===================================================================================== */
USE ROLE ACCOUNTADMIN;

-- ---------------------------------------------------------------------------------
-- Cost guard-rails first
-- ---------------------------------------------------------------------------------
CREATE RESOURCE MONITOR IF NOT EXISTS INSURANCE_RM
  WITH CREDIT_QUOTA = 20
  FREQUENCY = MONTHLY
  START_TIMESTAMP = IMMEDIATELY
  TRIGGERS ON 75 PERCENT DO NOTIFY
           ON 100 PERCENT DO SUSPEND;

CREATE WAREHOUSE IF NOT EXISTS TRANSFORM_WH
  WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE
  RESOURCE_MONITOR = INSURANCE_RM
  COMMENT = 'Loads and model builds (Azure Data Factory)';

CREATE WAREHOUSE IF NOT EXISTS REPORTING_WH
  WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE INITIALLY_SUSPENDED = TRUE
  RESOURCE_MONITOR = INSURANCE_RM
  COMMENT = 'Power BI and ad-hoc analysis';

-- ---------------------------------------------------------------------------------
-- Database and layers
-- ---------------------------------------------------------------------------------
CREATE DATABASE IF NOT EXISTS INSURANCE_DB COMMENT = 'Claims & retention analytics (synthetic data)';
CREATE SCHEMA IF NOT EXISTS INSURANCE_DB.STAGING COMMENT = 'Silver tables from Databricks, reloaded each run';
CREATE SCHEMA IF NOT EXISTS INSURANCE_DB.CORE    COMMENT = 'Curated star schema built by CORE.SP_BUILD_CORE';
CREATE SCHEMA IF NOT EXISTS INSURANCE_DB.MART    COMMENT = 'Reporting views: the only schema Power BI can read';
CREATE SCHEMA IF NOT EXISTS INSURANCE_DB.AUDIT   COMMENT = 'Load log, reconciliation results, pipeline procedures';

-- ---------------------------------------------------------------------------------
-- Roles: least privilege
-- ---------------------------------------------------------------------------------
CREATE ROLE IF NOT EXISTS INSURANCE_TRANSFORMER COMMENT = 'Owns and builds everything in INSURANCE_DB';
CREATE ROLE IF NOT EXISTS INSURANCE_REPORTER    COMMENT = 'Read-only on MART views (no customer contact details)';
GRANT ROLE INSURANCE_TRANSFORMER TO ROLE SYSADMIN;
GRANT ROLE INSURANCE_REPORTER    TO ROLE INSURANCE_TRANSFORMER;

GRANT USAGE, OPERATE ON WAREHOUSE TRANSFORM_WH TO ROLE INSURANCE_TRANSFORMER;
GRANT USAGE, OPERATE ON WAREHOUSE REPORTING_WH TO ROLE INSURANCE_REPORTER;
GRANT OWNERSHIP ON DATABASE INSURANCE_DB TO ROLE INSURANCE_TRANSFORMER COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA INSURANCE_DB.PUBLIC  TO ROLE INSURANCE_TRANSFORMER COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA INSURANCE_DB.STAGING TO ROLE INSURANCE_TRANSFORMER COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA INSURANCE_DB.CORE    TO ROLE INSURANCE_TRANSFORMER COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA INSURANCE_DB.MART    TO ROLE INSURANCE_TRANSFORMER COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA INSURANCE_DB.AUDIT   TO ROLE INSURANCE_TRANSFORMER COPY CURRENT GRANTS;

GRANT USAGE ON DATABASE INSURANCE_DB TO ROLE INSURANCE_REPORTER;
GRANT USAGE ON SCHEMA INSURANCE_DB.MART TO ROLE INSURANCE_REPORTER;
GRANT SELECT ON FUTURE VIEWS  IN SCHEMA INSURANCE_DB.MART TO ROLE INSURANCE_REPORTER;
GRANT SELECT ON FUTURE TABLES IN SCHEMA INSURANCE_DB.MART TO ROLE INSURANCE_REPORTER;

-- you (the human user) can use both roles; Power BI signs in as you with INSURANCE_REPORTER
SET my_user = CURRENT_USER();
GRANT ROLE INSURANCE_TRANSFORMER TO USER IDENTIFIER($my_user);
GRANT ROLE INSURANCE_REPORTER    TO USER IDENTIFIER($my_user);

-- ---------------------------------------------------------------------------------
-- Service user for Azure Data Factory: TYPE = SERVICE, key-pair only (no password)
-- ---------------------------------------------------------------------------------
CREATE USER IF NOT EXISTS SVC_ADF
  TYPE = SERVICE
  DEFAULT_ROLE = INSURANCE_TRANSFORMER
  DEFAULT_WAREHOUSE = TRANSFORM_WH
  DEFAULT_NAMESPACE = INSURANCE_DB.AUDIT
  RSA_PUBLIC_KEY = '<adf_public_key>'
  COMMENT = 'Azure Data Factory pipeline runs';
GRANT ROLE INSURANCE_TRANSFORMER TO USER SVC_ADF;

-- ---------------------------------------------------------------------------------
-- Let Snowflake read the export folder in ADLS Gen2
-- ---------------------------------------------------------------------------------
CREATE STORAGE INTEGRATION IF NOT EXISTS AZURE_LAKE_INT
  TYPE = EXTERNAL_STAGE
  STORAGE_PROVIDER = 'AZURE'
  ENABLED = TRUE
  AZURE_TENANT_ID = '<azure_tenant_id>'
  STORAGE_ALLOWED_LOCATIONS = ('azure://<storage_account>.blob.core.windows.net/lake/export/');
GRANT USAGE ON INTEGRATION AZURE_LAKE_INT TO ROLE INSURANCE_TRANSFORMER;

-- Next: open AZURE_CONSENT_URL from the output below in a browser and accept, then give the app named
-- in AZURE_MULTI_TENANT_APP_NAME the "Storage Blob Data Reader" role on the storage account (README step 7).
DESC STORAGE INTEGRATION AZURE_LAKE_INT;
