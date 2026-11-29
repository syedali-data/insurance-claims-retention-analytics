/* =====================================================================================
   01_staging_and_audit.sql  -  stage, file format, staging tables, audit tables.
   Run as INSURANCE_TRANSFORMER after 00_account_setup.sql.
   Replace <storage_account> first.

   Staging tables mirror the Databricks silver tables column for column (names and types),
   so COPY INTO ... MATCH_BY_COLUMN_NAME can load the Parquet files without a column map.
   ===================================================================================== */
USE ROLE INSURANCE_TRANSFORMER;
USE WAREHOUSE TRANSFORM_WH;
USE DATABASE INSURANCE_DB;

CREATE OR REPLACE FILE FORMAT STAGING.PARQUET_FMT
  TYPE = PARQUET
  USE_LOGICAL_TYPE = TRUE           -- read Parquet DATE / TIMESTAMP as real dates, not integers
  COMMENT = 'Parquet exported by Databricks notebook 02_silver_transform';

CREATE OR REPLACE STAGE STAGING.SILVER_STAGE
  URL = 'azure://<storage_account>.blob.core.windows.net/lake/export/silver/'
  STORAGE_INTEGRATION = AZURE_LAKE_INT
  FILE_FORMAT = STAGING.PARQUET_FMT
  COMMENT = 'One folder per silver table, overwritten by each Databricks run';

-- Quick check once Databricks has exported at least once:
--   LIST @STAGING.SILVER_STAGE;

-- ---------------------------------------------------------------------------------
-- Staging tables (truncated and reloaded by AUDIT.SP_LOAD_STAGING)
-- ---------------------------------------------------------------------------------
CREATE OR REPLACE TABLE STAGING.CUSTOMERS (
    customer_id         VARCHAR(16)  NOT NULL,
    first_name          VARCHAR(100),
    last_name           VARCHAR(100),
    date_of_birth       DATE,
    gender              VARCHAR(1),
    province            VARCHAR(2),
    city                VARCHAR(100),
    postal_code         VARCHAR(7),
    email               VARCHAR(255),
    phone               VARCHAR(12),
    preferred_language  VARCHAR(2),
    customer_since      DATE,
    source_records      INTEGER
);

CREATE OR REPLACE TABLE STAGING.CUSTOMER_XREF (
    source_customer_id  VARCHAR(16) NOT NULL,
    master_customer_id  VARCHAR(16) NOT NULL
);

CREATE OR REPLACE TABLE STAGING.AGENTS (
    agent_id    VARCHAR(10) NOT NULL,
    agent_name  VARCHAR(100),
    channel     VARCHAR(30),
    province    VARCHAR(2),
    hire_date   DATE,
    status      VARCHAR(20)
);

CREATE OR REPLACE TABLE STAGING.PRODUCTS (
    product_code       VARCHAR(10) NOT NULL,
    product_name       VARCHAR(100),
    product_line       VARCHAR(50),
    term_years         INTEGER,
    reprices_annually  VARCHAR(1),
    active_for_sale    VARCHAR(1)
);

CREATE OR REPLACE TABLE STAGING.POLICIES (
    policy_id           VARCHAR(16) NOT NULL,
    customer_id         VARCHAR(16),
    product_code        VARCHAR(10),
    agent_id            VARCHAR(10),
    issue_date          DATE,
    payment_frequency   VARCHAR(10),
    payment_method      VARCHAR(30),
    coverage_amount     NUMBER(14,2),
    annual_premium      NUMBER(12,2),
    policy_status       VARCHAR(20),
    status_date         DATE,
    termination_reason  VARCHAR(50),
    source_customer_id  VARCHAR(16),
    dq_unknown_agent    BOOLEAN
);

CREATE OR REPLACE TABLE STAGING.RENEWALS (
    renewal_id               VARCHAR(16) NOT NULL,
    policy_id                VARCHAR(16),
    renewal_date             DATE,
    previous_annual_premium  NUMBER(12,2),
    new_annual_premium       NUMBER(12,2),
    renewal_type             VARCHAR(30)
);

CREATE OR REPLACE TABLE STAGING.INVOICES (
    invoice_id    VARCHAR(16) NOT NULL,
    policy_id     VARCHAR(16),
    invoice_date  DATE,
    due_date      DATE,
    amount_due    NUMBER(12,2),
    currency      VARCHAR(3)
);

CREATE OR REPLACE TABLE STAGING.PAYMENTS (
    payment_id           VARCHAR(16) NOT NULL,
    invoice_id           VARCHAR(16),
    policy_id            VARCHAR(16),
    payment_date         DATE,
    amount_paid          NUMBER(12,2),
    payment_method       VARCHAR(30),
    processor_ref        VARCHAR(20),
    is_orphan            BOOLEAN,
    is_duplicate_charge  BOOLEAN
);

CREATE OR REPLACE TABLE STAGING.CLAIMS (
    claim_id         VARCHAR(16) NOT NULL,
    policy_id        VARCHAR(16),
    claim_type       VARCHAR(40),
    adjuster_team    VARCHAR(10),
    incident_date    DATE,
    reported_date    DATE,
    decision_date    DATE,
    paid_date        DATE,
    claim_status     VARCHAR(20),
    claimed_amount   NUMBER(14,2),
    approved_amount  NUMBER(14,2),
    paid_amount      NUMBER(14,2),
    dq_issue         VARCHAR(100)
);

CREATE OR REPLACE TABLE STAGING.INTERACTIONS (
    interaction_id          VARCHAR(16) NOT NULL,
    customer_id             VARCHAR(16),
    policy_id               VARCHAR(16),
    interaction_ts          TIMESTAMP_NTZ,
    channel                 VARCHAR(20),
    reason                  VARCHAR(50),
    handle_time_min         NUMBER(8,1),
    csat_score              NUMBER(3,0),
    complaint_flag          VARCHAR(1),
    resolved_first_contact  VARCHAR(1)
);

-- Control totals and DQ results computed by Databricks for this run
CREATE OR REPLACE TABLE STAGING.CONTROL_TOTALS (
    run_id  VARCHAR(100),
    metric  VARCHAR(100),
    value   FLOAT
);

CREATE OR REPLACE TABLE STAGING.DQ_RULE_RESULTS (
    run_id          VARCHAR(100),
    scored_at       TIMESTAMP_NTZ,
    source          VARCHAR(30),
    rule            VARCHAR(100),
    failing_before  INTEGER,
    failing_after   INTEGER
);

-- ---------------------------------------------------------------------------------
-- Audit tables (append-only history across runs)
-- ---------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS AUDIT.LOAD_LOG (
    run_id      VARCHAR(100),
    table_name  VARCHAR(100),
    row_count   NUMBER,
    loaded_at   TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS AUDIT.RECONCILIATION_RESULTS (
    run_id                  VARCHAR(100),
    area                    VARCHAR(30),
    check_name              VARCHAR(200),
    source_value            NUMBER(18,2),
    warehouse_value         NUMBER(18,2),
    explained_difference    NUMBER(18,2),
    unexplained_difference  NUMBER(18,2),
    status                  VARCHAR(4),
    checked_at              TIMESTAMP_LTZ
);

CREATE TABLE IF NOT EXISTS AUDIT.DQ_RULE_HISTORY LIKE STAGING.DQ_RULE_RESULTS;
