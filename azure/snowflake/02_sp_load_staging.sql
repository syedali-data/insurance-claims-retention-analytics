/* =====================================================================================
   02_sp_load_staging.sql  -  AUDIT.SP_LOAD_STAGING(run_id)

   Truncates each staging table and reloads it from the Parquet files Databricks exported
   to @STAGING.SILVER_STAGE/<table>/. Called by Azure Data Factory (Script activity) after
   the Databricks notebooks succeed. Logs row counts to AUDIT.LOAD_LOG.

   FORCE = TRUE reloads files even if Snowflake has loaded a file of the same name before:
   each run is a full snapshot, and the folder is overwritten by every Databricks run.
   ===================================================================================== */
USE ROLE INSURANCE_TRANSFORMER;
USE DATABASE INSURANCE_DB;

CREATE OR REPLACE PROCEDURE AUDIT.SP_LOAD_STAGING(RUN_ID VARCHAR)
RETURNS VARCHAR
LANGUAGE SQL
COMMENT = 'Truncate + COPY INTO every staging table from the Databricks export; log row counts'
EXECUTE AS CALLER
AS
$$
DECLARE
    table_list CURSOR FOR
        SELECT column1 AS table_name
        FROM VALUES ('CUSTOMERS'), ('CUSTOMER_XREF'), ('AGENTS'), ('PRODUCTS'), ('POLICIES'), ('RENEWALS'),
                    ('INVOICES'), ('PAYMENTS'), ('CLAIMS'), ('INTERACTIONS'), ('CONTROL_TOTALS'), ('DQ_RULE_RESULTS');
    tables_loaded INTEGER DEFAULT 0;
BEGIN
    FOR t IN table_list DO
        LET tbl VARCHAR := t.table_name;
        EXECUTE IMMEDIATE 'TRUNCATE TABLE STAGING.' || tbl;
        EXECUTE IMMEDIATE
            'COPY INTO STAGING.' || tbl ||
            ' FROM @STAGING.SILVER_STAGE/' || LOWER(tbl) || '/' ||
            ' FILE_FORMAT = (FORMAT_NAME = ''STAGING.PARQUET_FMT'')' ||
            ' MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE' ||
            ' PATTERN = ''.*[.]parquet''' ||
            ' FORCE = TRUE' ||
            ' ON_ERROR = ABORT_STATEMENT';
        tables_loaded := tables_loaded + 1;
    END FOR;

    INSERT INTO AUDIT.LOAD_LOG (run_id, table_name, row_count, loaded_at)
        SELECT :RUN_ID, table_name, row_count, CURRENT_TIMESTAMP()
        FROM INFORMATION_SCHEMA.TABLES
        WHERE table_schema = 'STAGING' AND table_type = 'BASE TABLE';

    -- keep the data-quality scorecard history across runs
    INSERT INTO AUDIT.DQ_RULE_HISTORY SELECT * FROM STAGING.DQ_RULE_RESULTS;

    RETURN 'Loaded ' || tables_loaded || ' staging tables for run ' || RUN_ID;
END;
$$;
