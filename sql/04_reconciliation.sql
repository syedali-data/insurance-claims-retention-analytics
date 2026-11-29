-- =====================================================================================
-- 04_reconciliation.sql  -  Source-to-warehouse reconciliation.
-- Every row is one check: what the source says, what the warehouse says, and whether the
-- difference is explained. Run by src/validate.py, which fails the pipeline on any FAIL.
-- Raw tables are loaded as text exactly as received, so values are cast here.
-- =====================================================================================
WITH checks AS (

    -- Billing -------------------------------------------------------------------------
    SELECT 'Billing' AS area, 'Invoice count: source vs fact_premium' AS check_name,
           (SELECT count(*) FROM raw.invoices)::DOUBLE AS source_value,
           (SELECT count(*) FROM core.fact_premium)::DOUBLE AS warehouse_value,
           0.0 AS explained_difference
    UNION ALL
    SELECT 'Billing', 'Premium billed ($): source vs fact_premium',
           (SELECT sum(CAST(amount_due AS DOUBLE)) FROM raw.invoices),
           (SELECT sum(amount_due) FROM core.fact_premium),
           0.0

    -- Payments: raw total minus the duplicate charges and orphan payments we removed ------
    UNION ALL
    SELECT 'Payments', 'Premium collected ($): source less duplicates & orphans vs fact_premium',
           (SELECT sum(CAST(amount_paid AS DOUBLE)) FROM raw.payments),
           (SELECT sum(amount_paid) FROM core.fact_premium),
           (SELECT sum(amount_paid) FROM stg.payments WHERE is_duplicate_charge OR is_orphan)

    -- Policies ------------------------------------------------------------------------
    UNION ALL
    SELECT 'Policies', 'Distinct policies: source vs dim_policy',
           (SELECT count(DISTINCT policy_id) FROM raw.policies),
           (SELECT count(*) FROM core.dim_policy),
           0.0
    UNION ALL
    SELECT 'Policies', 'Active policies: snapshot vs Dec-2025 monthly roll-forward',
           (SELECT count(*) FROM core.dim_policy WHERE policy_status = 'Active'),
           (SELECT closing_policies FROM mart.kpi_retention_monthly WHERE month_start = DATE '2025-12-01'),
           0.0

    -- Customers -----------------------------------------------------------------------
    UNION ALL
    SELECT 'Customers', 'Customers: source records less merged duplicates vs dim_customer',
           (SELECT count(*) FROM raw.customers),
           (SELECT count(*) FROM core.dim_customer),
           (SELECT count(*) FROM stg.customer_xref WHERE source_customer_id <> master_customer_id)
    UNION ALL
    SELECT 'Customers', 'Policies whose customer is missing from dim_customer',
           0.0,
           (SELECT count(*) FROM core.dim_policy p LEFT JOIN core.dim_customer c USING (customer_id)
             WHERE c.customer_id IS NULL),
           0.0

    -- Claims --------------------------------------------------------------------------
    UNION ALL
    SELECT 'Claims', 'Distinct claims: source vs fact_claims',
           (SELECT count(DISTINCT claim_id) FROM raw.claims),
           (SELECT count(*) FROM core.fact_claims),
           0.0
    UNION ALL
    SELECT 'Claims', 'Claims paid ($): source (re-sends removed) vs fact_claims',
           (SELECT sum(TRY_CAST(paid_amount AS DOUBLE)) FROM (SELECT DISTINCT * FROM raw.claims)),
           (SELECT sum(paid_amount) FROM core.fact_claims),
           0.0
    UNION ALL
    SELECT 'Claims', 'Approved claims paid more than approved amount',
           0.0,
           (SELECT count(*) FROM core.fact_claims WHERE paid_amount > approved_amount + 0.01),
           0.0

    -- Contact centre ------------------------------------------------------------------
    UNION ALL
    SELECT 'Service', 'Distinct interactions: source vs fact_interactions',
           (SELECT count(DISTINCT interaction_id) FROM raw.interactions),
           (SELECT count(*) FROM core.fact_interactions),
           0.0

    -- Report layer agrees with the facts ---------------------------------------------
    UNION ALL
    SELECT 'Reporting', 'Premium billed ($): fact_premium vs sum of monthly KPI view',
           (SELECT sum(amount_due) FROM core.fact_premium),
           (SELECT sum(premium_billed) FROM mart.kpi_collections_monthly),
           0.0
    UNION ALL
    SELECT 'Reporting', 'Claims received: fact_claims vs sum of monthly KPI view',
           (SELECT count(*) FROM core.fact_claims),
           (SELECT sum(claims_received) FROM mart.kpi_claims_monthly),
           0.0
)
SELECT
    area,
    check_name,
    round(source_value, 2)                                                   AS source_value,
    round(warehouse_value, 2)                                                AS warehouse_value,
    round(explained_difference, 2)                                           AS explained_difference,
    round(source_value - explained_difference - warehouse_value, 2)          AS unexplained_difference,
    CASE WHEN abs(source_value - explained_difference - warehouse_value) <= 1.0 THEN 'PASS' ELSE 'FAIL' END AS status
FROM checks;
