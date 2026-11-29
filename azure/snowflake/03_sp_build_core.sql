/* =====================================================================================
   03_sp_build_core.sql  -  CORE.SP_BUILD_CORE()

   Builds the curated star schema from the staging tables (the Snowflake version of
   sql/01_core_model.sql). Every statement is CREATE OR REPLACE, so the procedure is
   idempotent: running it twice gives the same result.

   Dimensions: DIM_DATE, DIM_CLAIM_TYPE, DIM_PRODUCT, DIM_AGENT, DIM_CUSTOMER, DIM_POLICY
   Facts:      FACT_PREMIUM, FACT_CLAIMS, FACT_INTERACTIONS, FACT_RENEWALS
   As-of date for the model: 2025-12-31.

   azure/tests/test_snowflake_sql.py runs these statements (translated to DuckDB) against the
   Databricks export and checks the results match the local warehouse exactly.
   ===================================================================================== */
USE ROLE INSURANCE_TRANSFORMER;
USE DATABASE INSURANCE_DB;

CREATE OR REPLACE PROCEDURE CORE.SP_BUILD_CORE()
RETURNS VARCHAR
LANGUAGE SQL
EXECUTE AS CALLER
COMMENT = 'Rebuild the CORE star schema from STAGING'
AS
$$
BEGIN
    -- Calendar, 2008-01-01 to 2026-12-31 ------------------------------------------------
    CREATE OR REPLACE TABLE CORE.DIM_DATE AS
    WITH days AS (
        SELECT DATEADD('day', ROW_NUMBER() OVER (ORDER BY SEQ4()) - 1, '2008-01-01'::DATE) AS d
        FROM TABLE(GENERATOR(ROWCOUNT => 6940))
    )
    SELECT
        d                               AS date_key,
        YEAR(d)                         AS year,
        QUARTER(d)                      AS quarter,
        'Q' || QUARTER(d)               AS quarter_label,
        MONTH(d)                        AS month,
        MONTHNAME(d)                    AS month_name,
        TO_CHAR(d, 'YYYY-MM')           AS year_month,
        DATE_TRUNC('month', d)          AS month_start,
        LAST_DAY(d)                     AS month_end,
        DAYOFWEEKISO(d) IN (6, 7)       AS is_weekend
    FROM days;

    -- Service-level target per claim type (business rule from the claims team) -----
    CREATE OR REPLACE TABLE CORE.DIM_CLAIM_TYPE AS
    SELECT claim_type, claim_category, sla_days
    FROM (VALUES
        ('Dental',                'Health',            7),
        ('Prescription Drug',     'Health',            7),
        ('Paramedical',           'Health',            7),
        ('Vision',                'Health',            7),
        ('Short-Term Disability', 'Disability',       14),
        ('Long-Term Disability',  'Disability',       45),
        ('Critical Illness',      'Critical Illness', 30),
        ('Death Benefit',         'Life',             30)
    ) AS t (claim_type, claim_category, sla_days);

    CREATE OR REPLACE TABLE CORE.DIM_PRODUCT AS
    SELECT product_code, product_name, product_line, term_years,
           reprices_annually = 'Y' AS reprices_annually
    FROM STAGING.PRODUCTS;

    CREATE OR REPLACE TABLE CORE.DIM_AGENT AS
    SELECT
        agent_id, agent_name, channel, province, hire_date, status,
        CASE
            WHEN province = 'ON' THEN 'Ontario'
            WHEN province = 'QC' THEN 'Quebec'
            WHEN province IN ('BC', 'AB', 'MB', 'SK') THEN 'West'
            WHEN province IN ('NS', 'NB', 'NL', 'PE') THEN 'Atlantic'
            ELSE 'Unknown'
        END AS region
    FROM STAGING.AGENTS;

    -- Customer: one row per real person (duplicates merged in Databricks) -------------
    CREATE OR REPLACE TABLE CORE.DIM_CUSTOMER AS
    WITH pol AS (
        SELECT customer_id,
               COUNT(*)                                AS policies_held,
               COUNT_IF(policy_status = 'Active')      AS active_policies,
               MIN(issue_date)                         AS first_policy_date
        FROM STAGING.POLICIES
        GROUP BY customer_id
    )
    SELECT
        c.customer_id,
        c.first_name || ' ' || c.last_name                                         AS customer_name,
        c.gender,
        c.date_of_birth,
        FLOOR(DATEDIFF('day', c.date_of_birth, '2025-12-31'::DATE) / 365.25)::INT  AS age,
        CASE
            WHEN DATEDIFF('day', c.date_of_birth, '2025-12-31'::DATE) / 365.25 < 30 THEN '18-29'
            WHEN DATEDIFF('day', c.date_of_birth, '2025-12-31'::DATE) / 365.25 < 45 THEN '30-44'
            WHEN DATEDIFF('day', c.date_of_birth, '2025-12-31'::DATE) / 365.25 < 60 THEN '45-59'
            ELSE '60+'
        END                                                                        AS age_band,
        c.province,
        CASE
            WHEN c.province = 'ON' THEN 'Ontario'
            WHEN c.province = 'QC' THEN 'Quebec'
            WHEN c.province IN ('BC', 'AB', 'MB', 'SK') THEN 'West'
            ELSE 'Atlantic'
        END                                                                        AS region,
        c.city,
        LEFT(c.postal_code, 3)                                                     AS postal_fsa,
        c.email,
        c.phone,
        c.preferred_language,
        c.customer_since,
        c.source_records,
        COALESCE(p.policies_held, 0)                                               AS policies_held,
        COALESCE(p.active_policies, 0)                                             AS active_policies,
        p.first_policy_date
    FROM STAGING.CUSTOMERS c
    LEFT JOIN pol p ON p.customer_id = c.customer_id;

    -- Policy -----------------------------------------------------------------------------
    CREATE OR REPLACE TABLE CORE.DIM_POLICY AS
    SELECT
        p.policy_id,
        p.customer_id,
        p.product_code,
        pr.product_name,
        pr.product_line,
        p.agent_id,
        a.channel,
        c.region,
        c.age_band,
        p.issue_date,
        YEAR(p.issue_date) || '-Q' || QUARTER(p.issue_date)                         AS issue_cohort,
        p.issue_date >= '2023-01-01'::DATE                                          AS is_new_business,
        p.payment_frequency,
        p.payment_method,
        p.coverage_amount,
        p.annual_premium                                                           AS current_annual_premium,
        p.policy_status,
        IFF(p.policy_status <> 'Active', p.status_date, NULL)                       AS termination_date,
        p.termination_reason,
        p.policy_status = 'Cancelled'                                              AS is_voluntary_cancellation,
        p.policy_status = 'Lapsed'                                                 AS is_lapse,
        DATEDIFF('month', p.issue_date,
                 COALESCE(IFF(p.policy_status <> 'Active', p.status_date, NULL), '2025-12-31'::DATE))
                                                                                   AS tenure_months,
        p.dq_unknown_agent
    FROM STAGING.POLICIES p
    JOIN CORE.DIM_PRODUCT  pr ON pr.product_code = p.product_code
    JOIN CORE.DIM_AGENT    a  ON a.agent_id      = p.agent_id
    JOIN CORE.DIM_CUSTOMER c  ON c.customer_id   = p.customer_id;

    -- Premium billing & collection (one row per invoice) ---------------------------------
    CREATE OR REPLACE TABLE CORE.FACT_PREMIUM AS
    WITH valid_payments AS (           -- duplicate charges and orphan payments are excluded
        SELECT invoice_id,
               SUM(amount_paid)   AS amount_paid,
               MAX(payment_date)  AS payment_date,
               COUNT(*)           AS payment_count
        FROM STAGING.PAYMENTS
        WHERE NOT is_duplicate_charge AND NOT is_orphan
        GROUP BY invoice_id
    )
    SELECT
        i.invoice_id,
        i.policy_id,
        p.customer_id,
        p.product_code,
        p.agent_id,
        i.invoice_date,
        i.due_date,
        DATE_TRUNC('month', i.due_date)                             AS billing_month,
        i.amount_due,
        COALESCE(v.amount_paid, 0)                                  AS amount_paid,
        ROUND(i.amount_due - COALESCE(v.amount_paid, 0), 2)         AS amount_outstanding,
        v.payment_date,
        DATEDIFF('day', i.due_date, v.payment_date)                 AS days_from_due,
        CASE
            WHEN v.invoice_id IS NULL                               THEN 'Unpaid'
            WHEN v.amount_paid < i.amount_due - 0.01                THEN 'Partially paid'
            WHEN DATEDIFF('day', i.due_date, v.payment_date) <= 5   THEN 'Paid on time'
            ELSE 'Paid late'
        END                                                         AS payment_status
    FROM STAGING.INVOICES i
    JOIN CORE.DIM_POLICY p ON p.policy_id = i.policy_id
    LEFT JOIN valid_payments v ON v.invoice_id = i.invoice_id;

    -- Claims (one row per claim) ---------------------------------------------------------
    CREATE OR REPLACE TABLE CORE.FACT_CLAIMS AS
    SELECT
        c.claim_id,
        c.policy_id,
        p.customer_id,
        p.product_code,
        p.agent_id,
        c.claim_type,
        t.claim_category,
        c.adjuster_team,
        c.incident_date,
        c.reported_date,
        c.decision_date,
        c.paid_date,
        DATE_TRUNC('month', c.reported_date)                        AS reported_month,
        c.claim_status,
        c.claim_status IN ('Pending', 'Under Review')               AS is_open,
        c.claimed_amount,
        c.approved_amount,
        c.paid_amount,
        t.sla_days,
        DATEDIFF('day', c.reported_date, c.decision_date)           AS turnaround_days,
        IFF(c.decision_date IS NOT NULL,
            DATEDIFF('day', c.reported_date, c.decision_date) <= t.sla_days, NULL) AS within_sla,
        DATEDIFF('day', c.incident_date, c.reported_date)           AS reporting_lag_days,
        c.dq_issue
    FROM STAGING.CLAIMS c
    JOIN CORE.DIM_POLICY     p ON p.policy_id  = c.policy_id
    JOIN CORE.DIM_CLAIM_TYPE t ON t.claim_type = c.claim_type;

    -- Contact-centre interactions (one row per contact) ---------------------------------
    CREATE OR REPLACE TABLE CORE.FACT_INTERACTIONS AS
    SELECT
        i.interaction_id,
        i.customer_id,
        i.policy_id,
        i.interaction_ts,
        i.interaction_ts::DATE                                      AS interaction_date,
        DATE_TRUNC('month', i.interaction_ts)::DATE                 AS interaction_month,
        i.channel,
        i.reason,
        CASE
            WHEN i.reason IN ('Claim dispute', 'Claim status inquiry') THEN 'Claims'
            WHEN i.reason IN ('Billing inquiry', 'Missed payment / NSF', 'Premium increase inquiry') THEN 'Billing & pricing'
            ELSE 'Policy service'
        END                                                         AS reason_group,
        i.handle_time_min,
        i.csat_score,
        i.complaint_flag = 'Y'                                      AS is_complaint,
        i.resolved_first_contact = 'Y'                              AS resolved_first_contact
    FROM STAGING.INTERACTIONS i;

    -- Renewals / repricing with derived outcome ------------------------------------------
    -- Rule (underwriting): a policy that ends between 30 days before and 60 days after its
    -- renewal date was "Not renewed"; renewals in the last 60 days are still "Pending".
    CREATE OR REPLACE TABLE CORE.FACT_RENEWALS AS
    WITH r AS (
        SELECT r.*, ROUND(r.new_annual_premium / r.previous_annual_premium - 1, 4) AS premium_change_pct
        FROM STAGING.RENEWALS r
    )
    SELECT
        r.renewal_id,
        r.policy_id,
        p.customer_id,
        p.product_code,
        p.agent_id,
        r.renewal_type,
        r.renewal_date,
        DATE_TRUNC('month', r.renewal_date)                         AS renewal_month,
        r.previous_annual_premium,
        r.new_annual_premium,
        r.premium_change_pct,
        CASE
            WHEN r.premium_change_pct <= 0.03 THEN '1) Up to 3%'
            WHEN r.premium_change_pct <= 0.06 THEN '2) 3-6%'
            WHEN r.premium_change_pct <= 0.08 THEN '3) 6-8%'
            WHEN r.premium_change_pct <= 0.12 THEN '4) 8-12%'
            WHEN r.premium_change_pct <= 0.50 THEN '5) 12-50%'
            ELSE '6) Over 50% (term renewal)'
        END                                                         AS change_band,
        CASE
            WHEN p.termination_reason = 'Death claim'
                 AND p.termination_date <= DATEADD('day', 60, r.renewal_date)              THEN 'Closed - death claim'
            WHEN p.termination_date BETWEEN DATEADD('day', -30, r.renewal_date)
                                        AND DATEADD('day', 60, r.renewal_date)             THEN 'Not renewed'
            WHEN DATEADD('day', 60, r.renewal_date) > '2025-12-31'::DATE                   THEN 'Pending'
            ELSE 'Renewed'
        END                                                         AS renewal_outcome
    FROM r
    JOIN CORE.DIM_POLICY p ON p.policy_id = r.policy_id;

    RETURN 'CORE rebuilt: 6 dimensions, 4 facts';
END;
$$;
