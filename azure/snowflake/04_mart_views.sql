/* =====================================================================================
   04_mart_views.sql  -  the MART schema: everything Power BI and analysts read.

   * Presentation views over CORE (DIM_* / FACT_*). DIM_CUSTOMER here leaves out email and
     phone: the INSURANCE_REPORTER role can only read MART, so no report can expose them.
   * KPI views (the Snowflake version of sql/02_kpi_views.sql).
   * SECURITY_USER_REGION for Power BI dynamic row-level security.

   Views are created once; they read whatever CORE.SP_BUILD_CORE last built.
   Run as INSURANCE_TRANSFORMER after 03_sp_build_core.sql (and after one CALL of it,
   so the CORE tables exist).
   ===================================================================================== */
USE ROLE INSURANCE_TRANSFORMER;
USE WAREHOUSE TRANSFORM_WH;
USE DATABASE INSURANCE_DB;

-- ---------------------------------------------------------------------------------
-- Presentation layer for Power BI
-- ---------------------------------------------------------------------------------
CREATE OR REPLACE VIEW MART.DIM_DATE AS SELECT * FROM CORE.DIM_DATE;
CREATE OR REPLACE VIEW MART.DIM_PRODUCT AS SELECT * FROM CORE.DIM_PRODUCT;
CREATE OR REPLACE VIEW MART.DIM_AGENT AS SELECT * FROM CORE.DIM_AGENT;
CREATE OR REPLACE VIEW MART.DIM_CLAIM_TYPE AS SELECT * FROM CORE.DIM_CLAIM_TYPE;
CREATE OR REPLACE VIEW MART.DIM_POLICY AS SELECT * EXCLUDE (dq_unknown_agent) FROM CORE.DIM_POLICY;
CREATE OR REPLACE VIEW MART.DIM_CUSTOMER AS
SELECT customer_id, customer_name, gender, age, age_band, province, region, city, postal_fsa,
       preferred_language, customer_since, policies_held, active_policies
FROM CORE.DIM_CUSTOMER;                                   -- no email / phone in the reporting layer
CREATE OR REPLACE VIEW MART.FACT_PREMIUM AS SELECT * FROM CORE.FACT_PREMIUM;
CREATE OR REPLACE VIEW MART.FACT_CLAIMS AS SELECT * EXCLUDE (dq_issue) FROM CORE.FACT_CLAIMS;
CREATE OR REPLACE VIEW MART.FACT_INTERACTIONS AS SELECT * FROM CORE.FACT_INTERACTIONS;
CREATE OR REPLACE VIEW MART.FACT_RENEWALS AS SELECT * FROM CORE.FACT_RENEWALS;

-- Policy x month in-force grid: base for retention, churn and exposure maths
CREATE OR REPLACE VIEW MART.FACT_POLICY_MONTH AS
WITH months AS (
    SELECT DISTINCT month_start
    FROM CORE.DIM_DATE
    WHERE date_key BETWEEN '2023-01-01'::DATE AND '2025-12-31'::DATE
)
SELECT
    p.policy_id, p.customer_id, p.agent_id, p.product_code, p.product_line, p.channel, p.region,
    p.payment_frequency, p.payment_method, p.age_band,
    m.month_start,
    p.issue_date < m.month_start                                                    AS in_force_at_start,
    DATE_TRUNC('month', p.issue_date) = m.month_start                               AS is_new_in_month,
    COALESCE(DATE_TRUNC('month', p.termination_date) = m.month_start
             AND p.policy_status = 'Cancelled', FALSE)                              AS cancelled_in_month,
    COALESCE(DATE_TRUNC('month', p.termination_date) = m.month_start
             AND p.policy_status = 'Lapsed', FALSE)                                 AS lapsed_in_month,
    COALESCE(DATE_TRUNC('month', p.termination_date) = m.month_start
             AND p.policy_status = 'Terminated', FALSE)                             AS death_in_month
FROM CORE.DIM_POLICY p
JOIN months m
  ON m.month_start >= DATE_TRUNC('month', p.issue_date)
 AND (p.termination_date IS NULL OR m.month_start <= DATE_TRUNC('month', p.termination_date));

CREATE OR REPLACE VIEW MART.FACT_DUPLICATE_CHARGES AS
SELECT d.payment_id AS duplicate_payment_id, d.invoice_id, d.policy_id, p.customer_id,
       d.payment_date, d.amount_paid AS refund_amount, d.payment_method
FROM STAGING.PAYMENTS d
JOIN CORE.DIM_POLICY p ON p.policy_id = d.policy_id
WHERE d.is_duplicate_charge;

-- Fictional users for testing Power BI dynamic RLS ("View as" in Power BI Desktop)
CREATE OR REPLACE TABLE MART.SECURITY_USER_REGION AS
SELECT user_email, region
FROM (VALUES
    ('ontario.manager@northpeak.example',   'Ontario'),
    ('quebec.manager@northpeak.example',    'Quebec'),
    ('west.manager@northpeak.example',      'West'),
    ('atlantic.manager@northpeak.example',  'Atlantic'),
    ('national.director@northpeak.example', 'Ontario'),
    ('national.director@northpeak.example', 'Quebec'),
    ('national.director@northpeak.example', 'West'),
    ('national.director@northpeak.example', 'Atlantic')
) AS t (user_email, region);

-- ---------------------------------------------------------------------------------
-- KPI views (definitions in docs/kpi_dictionary.md)
-- ---------------------------------------------------------------------------------
CREATE OR REPLACE VIEW MART.KPI_RETENTION_MONTHLY AS
WITH m AS (
    SELECT month_start,
           COUNT_IF(in_force_at_start)   AS opening_policies,
           COUNT_IF(is_new_in_month)     AS new_policies,
           COUNT_IF(cancelled_in_month)  AS cancellations,
           COUNT_IF(lapsed_in_month)     AS lapses,
           COUNT_IF(death_in_month)      AS death_terminations
    FROM MART.FACT_POLICY_MONTH
    GROUP BY month_start
)
SELECT *,
       opening_policies + new_policies - cancellations - lapses - death_terminations AS closing_policies,
       ROUND(cancellations / opening_policies, 5)                                    AS cancellation_rate,
       ROUND(lapses / opening_policies, 5)                                           AS lapse_rate
FROM m;

CREATE OR REPLACE VIEW MART.RETENTION_BY_SEGMENT AS
WITH pm AS (SELECT * FROM MART.FACT_POLICY_MONTH),
stacked AS (
    SELECT 'Channel' AS dimension, channel AS segment, month_start, cancelled_in_month, lapsed_in_month FROM pm
    UNION ALL SELECT 'Product line', product_line, month_start, cancelled_in_month, lapsed_in_month FROM pm
    UNION ALL SELECT 'Payment frequency', payment_frequency, month_start, cancelled_in_month, lapsed_in_month FROM pm
    UNION ALL SELECT 'Payment method', payment_method, month_start, cancelled_in_month, lapsed_in_month FROM pm
    UNION ALL SELECT 'Age band', age_band, month_start, cancelled_in_month, lapsed_in_month FROM pm
    UNION ALL SELECT 'Region', region, month_start, cancelled_in_month, lapsed_in_month FROM pm
)
SELECT dimension, segment, YEAR(month_start) AS year,
       COUNT(*)                                             AS policy_months,
       COUNT_IF(cancelled_in_month)                         AS cancellations,
       COUNT_IF(lapsed_in_month)                            AS lapses,
       ROUND(12.0 * COUNT_IF(cancelled_in_month) / COUNT(*), 4) AS annual_cancellation_rate,
       ROUND(12.0 * COUNT_IF(lapsed_in_month) / COUNT(*), 4)    AS annual_lapse_rate
FROM stacked
GROUP BY ALL;

CREATE OR REPLACE VIEW MART.KPI_CLAIMS_MONTHLY AS
SELECT
    reported_month                                                           AS month_start,
    claim_category,
    adjuster_team,
    COUNT(*)                                                                 AS claims_received,
    COUNT_IF(decision_date IS NOT NULL)                                      AS claims_decided,
    ROUND(AVG(turnaround_days), 1)                                           AS avg_turnaround_days,
    MEDIAN(turnaround_days)                                                  AS median_turnaround_days,
    ROUND(AVG(within_sla::INT), 4)                                           AS pct_within_sla,
    COUNT_IF(claim_status = 'Approved')                                      AS approved,
    COUNT_IF(claim_status = 'Denied')                                        AS denied,
    ROUND(COUNT_IF(claim_status = 'Approved')
          / NULLIF(COUNT_IF(claim_status IN ('Approved', 'Denied')), 0), 4)  AS approval_rate,
    ROUND(SUM(claimed_amount), 2)                                            AS amount_claimed,
    ROUND(SUM(paid_amount), 2)                                               AS amount_paid
FROM CORE.FACT_CLAIMS
GROUP BY ALL;

CREATE OR REPLACE VIEW MART.CLAIMS_BACKLOG_MONTHLY AS
WITH month_ends AS (
    SELECT DISTINCT month_end FROM CORE.DIM_DATE
    WHERE date_key BETWEEN '2023-01-01'::DATE AND '2025-12-31'::DATE
)
SELECT m.month_end, c.adjuster_team,
       COUNT(*)                                                                 AS open_claims,
       COUNT_IF(DATEDIFF('day', c.reported_date, m.month_end) > c.sla_days)     AS open_past_sla
FROM month_ends m
JOIN CORE.FACT_CLAIMS c
  ON c.reported_date <= m.month_end
 AND (c.decision_date IS NULL OR c.decision_date > m.month_end)
 AND c.dq_issue IS DISTINCT FROM 'decision date before reported date (turnaround excluded)'
GROUP BY ALL;

CREATE OR REPLACE VIEW MART.KPI_COLLECTIONS_MONTHLY AS
SELECT
    billing_month                                                            AS month_start,
    COUNT(*)                                                                 AS invoices,
    ROUND(SUM(amount_due), 2)                                                AS premium_billed,
    ROUND(SUM(amount_paid), 2)                                               AS premium_collected,
    ROUND(SUM(amount_paid) / SUM(amount_due), 4)                             AS collection_rate,
    ROUND(COUNT_IF(payment_status = 'Paid on time') / COUNT(*), 4)           AS on_time_rate,
    ROUND(AVG(IFF(payment_status = 'Paid late', days_from_due, NULL)), 1)    AS avg_days_late,
    COUNT_IF(payment_status = 'Unpaid')                                      AS unpaid_invoices,
    ROUND(SUM(amount_outstanding), 2)                                        AS amount_outstanding
FROM CORE.FACT_PREMIUM
GROUP BY billing_month;

CREATE OR REPLACE VIEW MART.KPI_RENEWALS_MONTHLY AS
SELECT
    renewal_month                                                             AS month_start,
    COUNT_IF(renewal_outcome IN ('Renewed', 'Not renewed'))                   AS renewals_due,
    COUNT_IF(renewal_outcome = 'Renewed')                                     AS renewed,
    ROUND(COUNT_IF(renewal_outcome = 'Renewed')
          / NULLIF(COUNT_IF(renewal_outcome IN ('Renewed', 'Not renewed')), 0), 4) AS renewal_rate,
    ROUND(AVG(premium_change_pct), 4)                                         AS avg_premium_change
FROM CORE.FACT_RENEWALS
GROUP BY renewal_month;

CREATE OR REPLACE VIEW MART.RENEWAL_BY_CHANGE_BAND AS
SELECT
    change_band,
    COUNT_IF(renewal_outcome IN ('Renewed', 'Not renewed'))                   AS renewals_due,
    COUNT_IF(renewal_outcome = 'Not renewed')                                 AS not_renewed,
    ROUND(COUNT_IF(renewal_outcome = 'Renewed')
          / NULLIF(COUNT_IF(renewal_outcome IN ('Renewed', 'Not renewed')), 0), 4) AS renewal_rate,
    ROUND(AVG(premium_change_pct), 4)                                         AS avg_premium_change
FROM CORE.FACT_RENEWALS
GROUP BY change_band;

CREATE OR REPLACE VIEW MART.KPI_SERVICE_MONTHLY AS
SELECT
    i.interaction_month                                                       AS month_start,
    COUNT(*)                                                                  AS interactions,
    COUNT_IF(i.is_complaint)                                                  AS complaints,
    ROUND(1000.0 * COUNT_IF(i.is_complaint) / ANY_VALUE(r.opening_policies), 2) AS complaints_per_1000_policies,
    ROUND(AVG(i.csat_score), 2)                                               AS avg_csat,
    ROUND(AVG(i.resolved_first_contact::INT), 4)                              AS first_contact_resolution
FROM CORE.FACT_INTERACTIONS i
JOIN MART.KPI_RETENTION_MONTHLY r ON r.month_start = i.interaction_month
GROUP BY i.interaction_month;

CREATE OR REPLACE VIEW MART.LOSS_RATIO_PRODUCT_YEAR AS
WITH prem AS (
    SELECT pr.product_line, YEAR(f.billing_month) AS year, SUM(f.amount_due) AS earned_premium
    FROM CORE.FACT_PREMIUM f JOIN CORE.DIM_PRODUCT pr ON pr.product_code = f.product_code
    GROUP BY ALL
), clm AS (
    SELECT pr.product_line, YEAR(c.paid_date) AS year, SUM(c.paid_amount) AS claims_paid
    FROM CORE.FACT_CLAIMS c JOIN CORE.DIM_PRODUCT pr ON pr.product_code = c.product_code
    WHERE c.paid_date IS NOT NULL
    GROUP BY ALL
)
SELECT p.product_line, p.year,
       ROUND(p.earned_premium, 2)                                AS earned_premium,
       ROUND(COALESCE(c.claims_paid, 0), 2)                      AS claims_paid,
       ROUND(COALESCE(c.claims_paid, 0) / p.earned_premium, 4)   AS loss_ratio
FROM prem p
LEFT JOIN clm c ON c.product_line = p.product_line AND c.year = p.year;

CREATE OR REPLACE VIEW MART.COHORT_RETENTION AS
WITH cohort AS (
    SELECT policy_id,
           YEAR(issue_date) || '-Q' || QUARTER(issue_date)          AS issue_cohort,
           DATE_TRUNC('month', issue_date)                          AS issue_month,
           IFF(policy_status IN ('Cancelled', 'Lapsed'), DATE_TRUNC('month', termination_date), NULL) AS exit_month
    FROM CORE.DIM_POLICY
    WHERE is_new_business AND policy_status <> 'Terminated'
), offsets AS (
    SELECT ROW_NUMBER() OVER (ORDER BY SEQ4()) - 1 AS months_since_issue
    FROM TABLE(GENERATOR(ROWCOUNT => 36))
), grid AS (
    SELECT c.*, k.months_since_issue,
           DATEADD('month', k.months_since_issue, c.issue_month) AS checkpoint_month
    FROM cohort c
    CROSS JOIN offsets k
    WHERE DATEADD('month', k.months_since_issue, c.issue_month) <= '2025-12-01'::DATE   -- observable only
)
SELECT issue_cohort, months_since_issue,
       COUNT(*)                                                                          AS policies_observed,
       ROUND(COUNT_IF(exit_month IS NULL OR exit_month > checkpoint_month) / COUNT(*), 4) AS retention_rate
FROM grid
GROUP BY ALL;

CREATE OR REPLACE VIEW MART.AGENT_SCORECARD_2025 AS
WITH pm AS (
    SELECT agent_id,
           COUNT(*)                                        AS policy_months,
           COUNT_IF(is_new_in_month)                       AS new_policies,
           COUNT_IF(cancelled_in_month OR lapsed_in_month) AS exits
    FROM MART.FACT_POLICY_MONTH
    WHERE YEAR(month_start) = 2025
    GROUP BY agent_id
), prem AS (
    SELECT agent_id, SUM(amount_due) AS premium_billed, SUM(amount_paid) / SUM(amount_due) AS collection_rate
    FROM CORE.FACT_PREMIUM WHERE YEAR(billing_month) = 2025 GROUP BY agent_id
), base AS (
    SELECT a.agent_id, a.agent_name, a.channel, a.region,
           pm.new_policies, pm.exits,
           ROUND(12.0 * pm.exits / pm.policy_months, 4)  AS annual_exit_rate,
           ROUND(prem.premium_billed, 2)                 AS premium_billed,
           ROUND(prem.collection_rate, 4)                AS collection_rate
    FROM CORE.DIM_AGENT a
    JOIN pm   ON pm.agent_id   = a.agent_id
    JOIN prem ON prem.agent_id = a.agent_id
    WHERE a.channel NOT IN ('Direct', 'Unknown') AND pm.policy_months >= 120
)
SELECT *,
       RANK()   OVER (PARTITION BY channel ORDER BY premium_billed DESC)  AS premium_rank_in_channel,
       RANK()   OVER (PARTITION BY channel ORDER BY annual_exit_rate ASC) AS retention_rank_in_channel,
       NTILE(4) OVER (ORDER BY annual_exit_rate)                          AS retention_quartile,
       ROUND(annual_exit_rate - AVG(annual_exit_rate) OVER (PARTITION BY channel), 4) AS exit_rate_vs_channel_avg
FROM base;

CREATE OR REPLACE VIEW MART.EXEC_SUMMARY_YEARLY AS
WITH ret AS (
    SELECT YEAR(month_start) AS year,
           SUM(new_policies) AS new_policies, SUM(cancellations) AS cancellations, SUM(lapses) AS lapses,
           AVG(opening_policies) AS avg_in_force,
           MAX_BY(closing_policies, month_start) AS closing_in_force
    FROM MART.KPI_RETENTION_MONTHLY GROUP BY ALL
), clm AS (
    SELECT YEAR(reported_month) AS year, COUNT(*) AS claims_received,
           ROUND(AVG(turnaround_days), 1) AS avg_turnaround_days,
           ROUND(AVG(within_sla::INT), 4) AS pct_within_sla,
           ROUND(COUNT_IF(claim_status = 'Approved') / NULLIF(COUNT_IF(claim_status IN ('Approved','Denied')), 0), 4) AS approval_rate
    FROM CORE.FACT_CLAIMS GROUP BY ALL
), paid AS (
    SELECT YEAR(paid_date) AS year, SUM(paid_amount) AS claims_paid FROM CORE.FACT_CLAIMS WHERE paid_date IS NOT NULL GROUP BY ALL
), col AS (
    SELECT YEAR(billing_month) AS year, SUM(amount_due) AS premium_billed, SUM(amount_paid) AS premium_collected,
           COUNT_IF(payment_status = 'Paid on time') / COUNT(*) AS on_time_rate
    FROM CORE.FACT_PREMIUM GROUP BY ALL
), ren AS (
    SELECT YEAR(renewal_month) AS year,
           COUNT_IF(renewal_outcome = 'Renewed') / NULLIF(COUNT_IF(renewal_outcome IN ('Renewed','Not renewed')), 0) AS renewal_rate,
           AVG(premium_change_pct) AS avg_premium_change
    FROM CORE.FACT_RENEWALS GROUP BY ALL
), svc AS (
    SELECT YEAR(interaction_month) AS year, COUNT_IF(is_complaint) AS complaints, AVG(csat_score) AS avg_csat
    FROM CORE.FACT_INTERACTIONS GROUP BY ALL
)
SELECT ret.year,
       ROUND(ret.closing_in_force)                                 AS policies_in_force_year_end,
       ret.new_policies,
       ret.cancellations,
       ret.lapses,
       ROUND(ret.cancellations / ret.avg_in_force, 4)              AS cancellation_rate,
       ROUND(ret.lapses / ret.avg_in_force, 4)                     AS lapse_rate,
       ROUND(col.premium_billed, 0)                                AS premium_billed,
       ROUND(col.premium_collected / col.premium_billed, 4)        AS collection_rate,
       ROUND(col.on_time_rate, 4)                                  AS on_time_payment_rate,
       clm.claims_received,
       clm.avg_turnaround_days,
       clm.pct_within_sla,
       clm.approval_rate,
       ROUND(paid.claims_paid, 0)                                  AS claims_paid,
       ROUND(paid.claims_paid / col.premium_billed, 4)             AS loss_ratio,
       ROUND(ren.renewal_rate, 4)                                  AS renewal_rate,
       ROUND(ren.avg_premium_change, 4)                            AS avg_renewal_increase,
       svc.complaints,
       ROUND(1000.0 * svc.complaints / ret.avg_in_force, 1)        AS complaints_per_1000_policies,
       ROUND(svc.avg_csat, 2)                                      AS avg_csat
FROM ret
JOIN clm  ON clm.year  = ret.year
JOIN paid ON paid.year = ret.year
JOIN col  ON col.year  = ret.year
JOIN ren  ON ren.year  = ret.year
JOIN svc  ON svc.year  = ret.year;

-- MART is the reporting contract: let the reporter role read everything in it
GRANT SELECT ON ALL VIEWS  IN SCHEMA MART TO ROLE INSURANCE_REPORTER;
GRANT SELECT ON ALL TABLES IN SCHEMA MART TO ROLE INSURANCE_REPORTER;
