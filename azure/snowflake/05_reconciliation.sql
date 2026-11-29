/* =====================================================================================
   05_reconciliation.sql  -  AUDIT.V_RECONCILIATION_CHECKS + AUDIT.SP_RUN_RECONCILIATION(run_id)

   Every row of the view is one check: what the source says (control totals computed by
   Databricks from the raw extracts), what Snowflake holds, and whether the difference is
   explained. The procedure stores the results and RAISES AN ERROR if any check fails, so the
   Azure Data Factory run goes red and Power BI is never refreshed with numbers that don't tie.
   ===================================================================================== */
USE ROLE INSURANCE_TRANSFORMER;
USE DATABASE INSURANCE_DB;

CREATE OR REPLACE VIEW AUDIT.V_RECONCILIATION_CHECKS AS
WITH ct AS (
    SELECT metric, value FROM STAGING.CONTROL_TOTALS
), checks AS (
    -- Databricks -> Snowflake: every silver table arrived complete -------------------
    SELECT 'Load' AS area, 'Rows loaded: ' || l.table_name AS check_name,
           ct.value AS source_value,
           l.row_count AS warehouse_value,
           0 AS explained_difference
    FROM (
        SELECT 'CUSTOMERS' AS table_name, COUNT(*) AS row_count FROM STAGING.CUSTOMERS
        UNION ALL SELECT 'CUSTOMER_XREF', COUNT(*) FROM STAGING.CUSTOMER_XREF
        UNION ALL SELECT 'AGENTS', COUNT(*) FROM STAGING.AGENTS
        UNION ALL SELECT 'PRODUCTS', COUNT(*) FROM STAGING.PRODUCTS
        UNION ALL SELECT 'POLICIES', COUNT(*) FROM STAGING.POLICIES
        UNION ALL SELECT 'RENEWALS', COUNT(*) FROM STAGING.RENEWALS
        UNION ALL SELECT 'INVOICES', COUNT(*) FROM STAGING.INVOICES
        UNION ALL SELECT 'PAYMENTS', COUNT(*) FROM STAGING.PAYMENTS
        UNION ALL SELECT 'CLAIMS', COUNT(*) FROM STAGING.CLAIMS
        UNION ALL SELECT 'INTERACTIONS', COUNT(*) FROM STAGING.INTERACTIONS
    ) l
    LEFT JOIN ct ON ct.metric = 'silver_rows.' || LOWER(l.table_name)

    -- Source extracts -> curated model ------------------------------------------------
    UNION ALL
    SELECT 'Billing', 'Invoice count: source vs CORE.FACT_PREMIUM',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.invoice_count'),
           (SELECT COUNT(*) FROM CORE.FACT_PREMIUM), 0
    UNION ALL
    SELECT 'Billing', 'Premium billed ($): source vs CORE.FACT_PREMIUM',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.premium_billed'),
           (SELECT SUM(amount_due) FROM CORE.FACT_PREMIUM), 0
    UNION ALL
    SELECT 'Payments', 'Premium collected ($): source less duplicates & orphans vs CORE.FACT_PREMIUM',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.amount_paid'),
           (SELECT SUM(amount_paid) FROM CORE.FACT_PREMIUM),
           (SELECT MAX(value) FROM ct WHERE metric = 'removed.duplicate_and_orphan_payments')
    UNION ALL
    SELECT 'Policies', 'Distinct policies: source vs CORE.DIM_POLICY',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.distinct_policies'),
           (SELECT COUNT(*) FROM CORE.DIM_POLICY), 0
    UNION ALL
    SELECT 'Policies', 'Active policies: snapshot vs Dec-2025 monthly roll-forward',
           (SELECT COUNT(*) FROM CORE.DIM_POLICY WHERE policy_status = 'Active'),
           (SELECT closing_policies FROM MART.KPI_RETENTION_MONTHLY WHERE month_start = '2025-12-01'::DATE), 0
    UNION ALL
    SELECT 'Customers', 'Customers: source records less merged duplicates vs CORE.DIM_CUSTOMER',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.customer_records'),
           (SELECT COUNT(*) FROM CORE.DIM_CUSTOMER),
           (SELECT MAX(value) FROM ct WHERE metric = 'removed.merged_customer_records')
    UNION ALL
    SELECT 'Customers', 'Policies whose customer is missing from CORE.DIM_CUSTOMER',
           0,
           (SELECT COUNT(*) FROM CORE.DIM_POLICY p LEFT JOIN CORE.DIM_CUSTOMER c ON c.customer_id = p.customer_id
             WHERE c.customer_id IS NULL), 0
    UNION ALL
    SELECT 'Claims', 'Distinct claims: source vs CORE.FACT_CLAIMS',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.distinct_claims'),
           (SELECT COUNT(*) FROM CORE.FACT_CLAIMS), 0
    UNION ALL
    SELECT 'Claims', 'Claims paid ($): source vs CORE.FACT_CLAIMS',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.claims_paid'),
           (SELECT SUM(paid_amount) FROM CORE.FACT_CLAIMS), 0
    UNION ALL
    SELECT 'Claims', 'Claims paid more than approved',
           0, (SELECT COUNT(*) FROM CORE.FACT_CLAIMS WHERE paid_amount > approved_amount + 0.01), 0
    UNION ALL
    SELECT 'Service', 'Distinct interactions: source vs CORE.FACT_INTERACTIONS',
           (SELECT MAX(value) FROM ct WHERE metric = 'raw.distinct_interactions'),
           (SELECT COUNT(*) FROM CORE.FACT_INTERACTIONS), 0

    -- Model -> reporting layer --------------------------------------------------------
    UNION ALL
    SELECT 'Reporting', 'Premium billed ($): CORE.FACT_PREMIUM vs MART.KPI_COLLECTIONS_MONTHLY',
           (SELECT SUM(amount_due) FROM CORE.FACT_PREMIUM),
           (SELECT SUM(premium_billed) FROM MART.KPI_COLLECTIONS_MONTHLY), 0
    UNION ALL
    SELECT 'Reporting', 'Claims received: CORE.FACT_CLAIMS vs MART.KPI_CLAIMS_MONTHLY',
           (SELECT COUNT(*) FROM CORE.FACT_CLAIMS),
           (SELECT SUM(claims_received) FROM MART.KPI_CLAIMS_MONTHLY), 0
)
SELECT
    area,
    check_name,
    ROUND(source_value, 2)                                                    AS source_value,
    ROUND(warehouse_value, 2)                                                 AS warehouse_value,
    ROUND(explained_difference, 2)                                            AS explained_difference,
    ROUND(source_value - explained_difference - warehouse_value, 2)           AS unexplained_difference,
    -- a missing control total (NULL) is a failure, not a pass
    IFF(ABS(source_value - explained_difference - warehouse_value) <= 1.0, 'PASS', 'FAIL') AS status
FROM checks;


CREATE OR REPLACE PROCEDURE AUDIT.SP_RUN_RECONCILIATION(RUN_ID VARCHAR)
RETURNS VARCHAR
LANGUAGE SQL
EXECUTE AS CALLER
COMMENT = 'Store reconciliation results for the run; raise an error if any check fails'
AS
$$
DECLARE
    failures INTEGER DEFAULT 0;
    total INTEGER DEFAULT 0;
    reconciliation_failed EXCEPTION (-20001, 'Reconciliation failed - see AUDIT.RECONCILIATION_RESULTS for this run');
BEGIN
    INSERT INTO AUDIT.RECONCILIATION_RESULTS
        (run_id, area, check_name, source_value, warehouse_value, explained_difference,
         unexplained_difference, status, checked_at)
    SELECT :RUN_ID, area, check_name, source_value, warehouse_value, explained_difference,
           unexplained_difference, status, CURRENT_TIMESTAMP()
    FROM AUDIT.V_RECONCILIATION_CHECKS;

    SELECT COUNT_IF(status = 'FAIL'), COUNT(*) INTO :failures, :total
    FROM AUDIT.RECONCILIATION_RESULTS
    WHERE run_id = :RUN_ID;

    IF (failures > 0) THEN
        RAISE reconciliation_failed;
    END IF;

    RETURN total || ' of ' || total || ' reconciliation checks passed for run ' || RUN_ID;
END;
$$;
