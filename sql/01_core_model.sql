-- =====================================================================================
-- 01_core_model.sql  -  Star schema (core layer) built from the cleaned staging tables
--
-- Dimensions : dim_date, dim_customer, dim_policy, dim_product, dim_agent, dim_claim_type
-- Facts      : fact_premium (invoice grain), fact_claims (claim grain),
--              fact_interactions (contact grain), fact_renewals (repricing-event grain)
--
-- As-of / snapshot date for the whole model: 2025-12-31.
-- Written for DuckDB. Syntax is deliberately close to Snowflake; README lists the few swaps
-- needed (date_diff -> DATEDIFF, strftime -> TO_CHAR, generate_series -> GENERATOR).
-- =====================================================================================
CREATE SCHEMA IF NOT EXISTS core;

-- Calendar ------------------------------------------------------------------------------
CREATE OR REPLACE TABLE core.dim_date AS
SELECT
    d::DATE                         AS date_key,
    year(d)                         AS year,
    quarter(d)                      AS quarter,
    'Q' || quarter(d)               AS quarter_label,
    month(d)                        AS month,
    strftime(d, '%b')               AS month_name,
    strftime(d, '%Y-%m')            AS year_month,
    date_trunc('month', d)::DATE    AS month_start,
    last_day(d)                     AS month_end,
    dayofweek(d) IN (0, 6)          AS is_weekend
FROM (SELECT unnest(generate_series(TIMESTAMP '2008-01-01', TIMESTAMP '2026-12-31', INTERVAL 1 DAY)) AS d);

-- Business rule from the claims team: service-level target per claim type ------------
CREATE OR REPLACE TABLE core.dim_claim_type AS
SELECT * FROM (VALUES
    ('Dental',                'Health',            7),
    ('Prescription Drug',     'Health',            7),
    ('Paramedical',           'Health',            7),
    ('Vision',                'Health',            7),
    ('Short-Term Disability', 'Disability',       14),
    ('Long-Term Disability',  'Disability',       45),
    ('Critical Illness',      'Critical Illness', 30),
    ('Death Benefit',         'Life',             30)
) AS t(claim_type, claim_category, sla_days);

CREATE OR REPLACE TABLE core.dim_product AS
SELECT product_code, product_name, product_line, term_years,
       reprices_annually = 'Y' AS reprices_annually
FROM stg.products;

CREATE OR REPLACE TABLE core.dim_agent AS
SELECT
    agent_id, agent_name, channel, province, hire_date, status,
    CASE
        WHEN province = 'ON' THEN 'Ontario'
        WHEN province = 'QC' THEN 'Quebec'
        WHEN province IN ('BC', 'AB', 'MB', 'SK') THEN 'West'
        WHEN province IN ('NS', 'NB', 'NL', 'PE') THEN 'Atlantic'
        ELSE 'Unknown'
    END AS region
FROM stg.agents;

-- Customer: one row per real person (duplicates already merged in staging) --------------
CREATE OR REPLACE TABLE core.dim_customer AS
WITH pol AS (
    SELECT customer_id,
           count(*)                                AS policies_held,
           count_if(policy_status = 'Active')      AS active_policies,
           min(issue_date)                         AS first_policy_date
    FROM stg.policies
    GROUP BY customer_id
)
SELECT
    c.customer_id,
    c.first_name || ' ' || c.last_name                             AS customer_name,
    c.gender,
    c.date_of_birth,
    floor(date_diff('day', c.date_of_birth, DATE '2025-12-31') / 365.25)::INT AS age,
    CASE
        WHEN date_diff('day', c.date_of_birth, DATE '2025-12-31') / 365.25 < 30 THEN '18-29'
        WHEN date_diff('day', c.date_of_birth, DATE '2025-12-31') / 365.25 < 45 THEN '30-44'
        WHEN date_diff('day', c.date_of_birth, DATE '2025-12-31') / 365.25 < 60 THEN '45-59'
        ELSE '60+'
    END                                                            AS age_band,
    c.province,
    CASE
        WHEN c.province = 'ON' THEN 'Ontario'
        WHEN c.province = 'QC' THEN 'Quebec'
        WHEN c.province IN ('BC', 'AB', 'MB', 'SK') THEN 'West'
        ELSE 'Atlantic'
    END                                                            AS region,
    c.city,
    left(c.postal_code, 3)                                         AS postal_fsa,
    c.email,
    c.phone,
    c.preferred_language,
    c.customer_since,
    c.source_records,
    coalesce(p.policies_held, 0)                                   AS policies_held,
    coalesce(p.active_policies, 0)                                 AS active_policies,
    p.first_policy_date
FROM stg.customers c
LEFT JOIN pol p USING (customer_id);

-- Policy -----------------------------------------------------------------------------------
CREATE OR REPLACE TABLE core.dim_policy AS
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
    year(p.issue_date) || '-Q' || quarter(p.issue_date)            AS issue_cohort,
    p.issue_date >= DATE '2023-01-01'                               AS is_new_business,
    p.payment_frequency,
    p.payment_method,
    p.coverage_amount,
    p.annual_premium                                               AS current_annual_premium,
    p.policy_status,
    CASE WHEN p.policy_status <> 'Active' THEN p.status_date END   AS termination_date,
    p.termination_reason,
    p.policy_status = 'Cancelled'                                  AS is_voluntary_cancellation,
    p.policy_status = 'Lapsed'                                     AS is_lapse,
    date_diff('month', p.issue_date,
              coalesce(CASE WHEN p.policy_status <> 'Active' THEN p.status_date END, DATE '2025-12-31'))
                                                                   AS tenure_months,
    p.dq_unknown_agent
FROM stg.policies p
JOIN core.dim_product  pr USING (product_code)
JOIN core.dim_agent    a  USING (agent_id)
JOIN core.dim_customer c  USING (customer_id);

-- Premium billing & collection (one row per invoice) ----------------------------------------
CREATE OR REPLACE TABLE core.fact_premium AS
WITH valid_payments AS (           -- duplicate charges and orphan payments are excluded
    SELECT invoice_id,
           sum(amount_paid)   AS amount_paid,
           max(payment_date)  AS payment_date,
           count(*)           AS payment_count
    FROM stg.payments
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
    date_trunc('month', i.due_date)::DATE                       AS billing_month,
    i.amount_due,
    coalesce(v.amount_paid, 0)                                  AS amount_paid,
    round(i.amount_due - coalesce(v.amount_paid, 0), 2)         AS amount_outstanding,
    v.payment_date,
    date_diff('day', i.due_date, v.payment_date)                AS days_from_due,   -- negative = paid early
    CASE
        WHEN v.invoice_id IS NULL                               THEN 'Unpaid'
        WHEN v.amount_paid < i.amount_due - 0.01                THEN 'Partially paid'
        WHEN date_diff('day', i.due_date, v.payment_date) <= 5  THEN 'Paid on time'   -- 5-day grace period
        ELSE 'Paid late'
    END                                                         AS payment_status
FROM stg.invoices i
JOIN core.dim_policy p USING (policy_id)
LEFT JOIN valid_payments v USING (invoice_id);

-- Claims (one row per claim) -------------------------------------------------------------
CREATE OR REPLACE TABLE core.fact_claims AS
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
    date_trunc('month', c.reported_date)::DATE                  AS reported_month,
    c.claim_status,
    c.claim_status IN ('Pending', 'Under Review')               AS is_open,
    c.claimed_amount,
    c.approved_amount,
    c.paid_amount,
    t.sla_days,
    date_diff('day', c.reported_date, c.decision_date)          AS turnaround_days,
    CASE WHEN c.decision_date IS NOT NULL
         THEN date_diff('day', c.reported_date, c.decision_date) <= t.sla_days END AS within_sla,
    date_diff('day', c.incident_date, c.reported_date)          AS reporting_lag_days,
    c.dq_issue
FROM stg.claims c
JOIN core.dim_policy     p USING (policy_id)
JOIN core.dim_claim_type t USING (claim_type);

-- Contact-centre interactions (one row per contact) --------------------------------------
CREATE OR REPLACE TABLE core.fact_interactions AS
SELECT
    i.interaction_id,
    i.customer_id,
    i.policy_id,
    i.interaction_ts,
    i.interaction_ts::DATE                                      AS interaction_date,
    date_trunc('month', i.interaction_ts)::DATE                 AS interaction_month,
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
FROM stg.interactions i;

-- Renewals / repricing events with derived outcome ---------------------------------------
-- Outcome rule (agreed with underwriting): a policy that ends between 30 days before and
-- 60 days after its renewal date was "Not renewed". Renewals less than 60 days before the
-- snapshot are still "Pending".
CREATE OR REPLACE TABLE core.fact_renewals AS
WITH r AS (
    SELECT r.*, round(r.new_annual_premium / r.previous_annual_premium - 1, 4) AS premium_change_pct
    FROM stg.renewals r
)
SELECT
    r.renewal_id,
    r.policy_id,
    p.customer_id,
    p.product_code,
    p.agent_id,
    r.renewal_type,
    r.renewal_date,
    date_trunc('month', r.renewal_date)::DATE                   AS renewal_month,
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
             AND p.termination_date <= r.renewal_date + INTERVAL 60 DAY            THEN 'Closed - death claim'
        WHEN p.termination_date BETWEEN r.renewal_date - INTERVAL 30 DAY
                                    AND r.renewal_date + INTERVAL 60 DAY            THEN 'Not renewed'
        WHEN r.renewal_date + INTERVAL 60 DAY > DATE '2025-12-31'                   THEN 'Pending'
        ELSE 'Renewed'
    END                                                         AS renewal_outcome
FROM r
JOIN core.dim_policy p USING (policy_id);
