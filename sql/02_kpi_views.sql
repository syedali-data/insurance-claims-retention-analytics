-- =====================================================================================
-- 02_kpi_views.sql  -  Reporting layer (mart schema): one view per KPI family.
-- Definitions for every KPI are in docs/kpi_dictionary.md. These views feed the
-- notebooks, the automated Excel report and the Power BI model.
-- =====================================================================================
CREATE SCHEMA IF NOT EXISTS mart;

-- Policy x month in-force grid: the base for retention, churn and exposure maths --------
CREATE OR REPLACE TABLE mart.policy_month AS
WITH months AS (
    SELECT DISTINCT month_start
    FROM core.dim_date
    WHERE date_key BETWEEN DATE '2023-01-01' AND DATE '2025-12-31'
)
SELECT
    p.policy_id, p.customer_id, p.agent_id, p.product_code, p.product_line, p.channel, p.region,
    p.payment_frequency, p.payment_method, p.age_band,
    m.month_start,
    p.issue_date < m.month_start                                                    AS in_force_at_start,
    date_trunc('month', p.issue_date) = m.month_start                               AS is_new_in_month,
    coalesce(date_trunc('month', p.termination_date) = m.month_start
             AND p.policy_status = 'Cancelled', FALSE)                              AS cancelled_in_month,
    coalesce(date_trunc('month', p.termination_date) = m.month_start
             AND p.policy_status = 'Lapsed', FALSE)                                 AS lapsed_in_month,
    coalesce(date_trunc('month', p.termination_date) = m.month_start
             AND p.policy_status = 'Terminated', FALSE)                             AS death_in_month
FROM core.dim_policy p
JOIN months m
  ON m.month_start >= date_trunc('month', p.issue_date)
 AND (p.termination_date IS NULL OR m.month_start <= date_trunc('month', p.termination_date));

-- KPIs 19-22: in-force, new business, cancellation & lapse rates ------------------------
CREATE OR REPLACE VIEW mart.kpi_retention_monthly AS
WITH m AS (
    SELECT month_start,
           count_if(in_force_at_start)   AS opening_policies,
           count_if(is_new_in_month)     AS new_policies,
           count_if(cancelled_in_month)  AS cancellations,
           count_if(lapsed_in_month)     AS lapses,
           count_if(death_in_month)      AS death_terminations
    FROM mart.policy_month
    GROUP BY month_start
)
SELECT *,
       opening_policies + new_policies - cancellations - lapses - death_terminations AS closing_policies,
       round(cancellations / opening_policies, 5)                                    AS cancellation_rate,
       round(lapses / opening_policies, 5)                                           AS lapse_rate
FROM m
ORDER BY month_start;

-- Annualised cancellation rate by segment (exposure-based, so segments of different size compare fairly)
CREATE OR REPLACE VIEW mart.retention_by_segment AS
SELECT 'Channel' AS dimension, channel AS segment, year(month_start) AS year,
       count(*) AS policy_months, count_if(cancelled_in_month) AS cancellations, count_if(lapsed_in_month) AS lapses,
       round(12.0 * count_if(cancelled_in_month) / count(*), 4) AS annual_cancellation_rate,
       round(12.0 * count_if(lapsed_in_month) / count(*), 4)    AS annual_lapse_rate
FROM mart.policy_month GROUP BY ALL
UNION ALL
SELECT 'Product line', product_line, year(month_start), count(*), count_if(cancelled_in_month), count_if(lapsed_in_month),
       round(12.0 * count_if(cancelled_in_month) / count(*), 4), round(12.0 * count_if(lapsed_in_month) / count(*), 4)
FROM mart.policy_month GROUP BY ALL
UNION ALL
SELECT 'Payment frequency', payment_frequency, year(month_start), count(*), count_if(cancelled_in_month), count_if(lapsed_in_month),
       round(12.0 * count_if(cancelled_in_month) / count(*), 4), round(12.0 * count_if(lapsed_in_month) / count(*), 4)
FROM mart.policy_month GROUP BY ALL
UNION ALL
SELECT 'Payment method', payment_method, year(month_start), count(*), count_if(cancelled_in_month), count_if(lapsed_in_month),
       round(12.0 * count_if(cancelled_in_month) / count(*), 4), round(12.0 * count_if(lapsed_in_month) / count(*), 4)
FROM mart.policy_month GROUP BY ALL
UNION ALL
SELECT 'Age band', age_band, year(month_start), count(*), count_if(cancelled_in_month), count_if(lapsed_in_month),
       round(12.0 * count_if(cancelled_in_month) / count(*), 4), round(12.0 * count_if(lapsed_in_month) / count(*), 4)
FROM mart.policy_month GROUP BY ALL
UNION ALL
SELECT 'Region', region, year(month_start), count(*), count_if(cancelled_in_month), count_if(lapsed_in_month),
       round(12.0 * count_if(cancelled_in_month) / count(*), 4), round(12.0 * count_if(lapsed_in_month) / count(*), 4)
FROM mart.policy_month GROUP BY ALL;

-- KPIs 1-10: claims performance ----------------------------------------------------------
CREATE OR REPLACE VIEW mart.kpi_claims_monthly AS
SELECT
    reported_month                                                           AS month_start,
    claim_category,
    adjuster_team,
    count(*)                                                                 AS claims_received,
    count_if(decision_date IS NOT NULL)                                      AS claims_decided,
    round(avg(turnaround_days), 1)                                           AS avg_turnaround_days,
    median(turnaround_days)                                                  AS median_turnaround_days,
    round(avg(within_sla::INT), 4)                                           AS pct_within_sla,
    count_if(claim_status = 'Approved')                                      AS approved,
    count_if(claim_status = 'Denied')                                        AS denied,
    round(count_if(claim_status = 'Approved')
          / nullif(count_if(claim_status IN ('Approved', 'Denied')), 0), 4)  AS approval_rate,
    round(sum(claimed_amount), 2)                                            AS amount_claimed,
    round(sum(paid_amount), 2)                                               AS amount_paid
FROM core.fact_claims
GROUP BY ALL
ORDER BY month_start, claim_category, adjuster_team;

-- KPI 10: open-claim backlog at each month end ------------------------------------------
CREATE OR REPLACE VIEW mart.claims_backlog_monthly AS
WITH month_ends AS (
    SELECT DISTINCT month_end FROM core.dim_date WHERE date_key BETWEEN DATE '2023-01-01' AND DATE '2025-12-31'
)
SELECT m.month_end, c.adjuster_team,
       count(*)                                                    AS open_claims,
       count_if(date_diff('day', c.reported_date, m.month_end) > c.sla_days) AS open_past_sla
FROM month_ends m
JOIN core.fact_claims c
  ON c.reported_date <= m.month_end
 AND (c.decision_date IS NULL OR c.decision_date > m.month_end)
 AND c.dq_issue IS DISTINCT FROM 'decision date before reported date (turnaround excluded)'
GROUP BY ALL
ORDER BY m.month_end, c.adjuster_team;

-- KPIs 12-18: premium billing & collections ----------------------------------------------
CREATE OR REPLACE VIEW mart.kpi_collections_monthly AS
SELECT
    billing_month                                                            AS month_start,
    count(*)                                                                 AS invoices,
    round(sum(amount_due), 2)                                                AS premium_billed,
    round(sum(amount_paid), 2)                                               AS premium_collected,
    round(sum(amount_paid) / sum(amount_due), 4)                             AS collection_rate,
    round(count_if(payment_status = 'Paid on time') / count(*), 4)           AS on_time_rate,
    round(avg(CASE WHEN payment_status = 'Paid late' THEN days_from_due END), 1) AS avg_days_late,
    count_if(payment_status = 'Unpaid')                                      AS unpaid_invoices,
    round(sum(amount_outstanding), 2)                                        AS amount_outstanding
FROM core.fact_premium
GROUP BY billing_month
ORDER BY billing_month;

-- KPI 18: customers charged twice -> refund list -----------------------------------------
CREATE OR REPLACE VIEW mart.duplicate_charges AS
SELECT d.payment_id AS duplicate_payment_id, d.invoice_id, d.policy_id, p.customer_id,
       d.payment_date, d.amount_paid AS refund_amount, d.payment_method
FROM stg.payments d
JOIN core.dim_policy p USING (policy_id)
WHERE d.is_duplicate_charge
ORDER BY d.payment_date;

-- KPIs 24-25: renewal rate and price change ---------------------------------------------
CREATE OR REPLACE VIEW mart.kpi_renewals_monthly AS
SELECT
    renewal_month                                                             AS month_start,
    count_if(renewal_outcome IN ('Renewed', 'Not renewed'))                   AS renewals_due,
    count_if(renewal_outcome = 'Renewed')                                     AS renewed,
    round(count_if(renewal_outcome = 'Renewed')
          / nullif(count_if(renewal_outcome IN ('Renewed', 'Not renewed')), 0), 4) AS renewal_rate,
    round(avg(premium_change_pct), 4)                                         AS avg_premium_change
FROM core.fact_renewals
GROUP BY renewal_month
ORDER BY renewal_month;

CREATE OR REPLACE VIEW mart.renewal_by_change_band AS
SELECT
    change_band,
    count_if(renewal_outcome IN ('Renewed', 'Not renewed'))                   AS renewals_due,
    count_if(renewal_outcome = 'Not renewed')                                 AS not_renewed,
    round(count_if(renewal_outcome = 'Renewed')
          / nullif(count_if(renewal_outcome IN ('Renewed', 'Not renewed')), 0), 4) AS renewal_rate,
    round(avg(premium_change_pct), 4)                                         AS avg_premium_change
FROM core.fact_renewals
GROUP BY change_band
ORDER BY change_band;

-- KPIs 26-28: service ---------------------------------------------------------------------
CREATE OR REPLACE VIEW mart.kpi_service_monthly AS
SELECT
    i.interaction_month                                                       AS month_start,
    count(*)                                                                  AS interactions,
    count_if(i.is_complaint)                                                  AS complaints,
    round(1000.0 * count_if(i.is_complaint) / any_value(r.opening_policies), 2) AS complaints_per_1000_policies,
    round(avg(i.csat_score), 2)                                               AS avg_csat,
    round(avg(i.resolved_first_contact::INT), 4)                              AS first_contact_resolution
FROM core.fact_interactions i
JOIN mart.kpi_retention_monthly r ON r.month_start = i.interaction_month
GROUP BY i.interaction_month
ORDER BY i.interaction_month;

-- KPI 11: loss ratio by product line and year --------------------------------------------
CREATE OR REPLACE VIEW mart.loss_ratio_product_year AS
WITH prem AS (
    SELECT pr.product_line, year(f.billing_month) AS year, sum(f.amount_due) AS earned_premium
    FROM core.fact_premium f JOIN core.dim_product pr USING (product_code)
    GROUP BY ALL
), clm AS (
    SELECT pr.product_line, year(c.paid_date) AS year, sum(c.paid_amount) AS claims_paid
    FROM core.fact_claims c JOIN core.dim_product pr USING (product_code)
    WHERE c.paid_date IS NOT NULL
    GROUP BY ALL
)
SELECT p.product_line, p.year,
       round(p.earned_premium, 2)                                AS earned_premium,
       round(coalesce(c.claims_paid, 0), 2)                      AS claims_paid,
       round(coalesce(c.claims_paid, 0) / p.earned_premium, 4)   AS loss_ratio
FROM prem p
LEFT JOIN clm c USING (product_line, year)
ORDER BY p.product_line, p.year;

-- KPI 23: retention curves for new-business cohorts ----------------------------------------
CREATE OR REPLACE VIEW mart.cohort_retention AS
WITH cohort AS (
    SELECT policy_id,
           year(issue_date) || '-Q' || quarter(issue_date)          AS issue_cohort,
           date_trunc('month', issue_date)                          AS issue_month,
           CASE WHEN policy_status IN ('Cancelled', 'Lapsed') THEN date_trunc('month', termination_date) END AS exit_month
    FROM core.dim_policy
    WHERE is_new_business AND policy_status <> 'Terminated'
), grid AS (
    SELECT c.*, k.months_since_issue
    FROM cohort c
    CROSS JOIN (SELECT unnest(range(0, 36)) AS months_since_issue) k
    WHERE c.issue_month + to_months(k.months_since_issue) <= DATE '2025-12-01'   -- observable only
)
SELECT issue_cohort, months_since_issue,
       count(*)                                                                          AS policies_observed,
       round(count_if(exit_month IS NULL
                      OR exit_month > issue_month + to_months(months_since_issue)) / count(*), 4) AS retention_rate
FROM grid
GROUP BY ALL
ORDER BY issue_cohort, months_since_issue;

-- Agent scorecard 2025 with window-function ranks -------------------------------------
CREATE OR REPLACE VIEW mart.agent_scorecard_2025 AS
WITH pm AS (
    SELECT agent_id,
           count(*)                                       AS policy_months,
           count_if(is_new_in_month)                      AS new_policies,
           count_if(cancelled_in_month OR lapsed_in_month) AS exits
    FROM mart.policy_month
    WHERE year(month_start) = 2025
    GROUP BY agent_id
), prem AS (
    SELECT agent_id, sum(amount_due) AS premium_billed, sum(amount_paid) / sum(amount_due) AS collection_rate
    FROM core.fact_premium WHERE year(billing_month) = 2025 GROUP BY agent_id
), base AS (
    SELECT a.agent_id, a.agent_name, a.channel, a.region,
           pm.new_policies, pm.exits,
           round(12.0 * pm.exits / pm.policy_months, 4)  AS annual_exit_rate,
           round(prem.premium_billed, 2)                 AS premium_billed,
           round(prem.collection_rate, 4)                AS collection_rate
    FROM core.dim_agent a
    JOIN pm   USING (agent_id)
    JOIN prem USING (agent_id)
    WHERE a.channel NOT IN ('Direct', 'Unknown') AND pm.policy_months >= 120   -- enough exposure to be fair
)
SELECT *,
       rank()         OVER (PARTITION BY channel ORDER BY premium_billed DESC)  AS premium_rank_in_channel,
       rank()         OVER (PARTITION BY channel ORDER BY annual_exit_rate ASC) AS retention_rank_in_channel,
       ntile(4)       OVER (ORDER BY annual_exit_rate)                          AS retention_quartile,
       round(annual_exit_rate - avg(annual_exit_rate) OVER (PARTITION BY channel), 4) AS exit_rate_vs_channel_avg
FROM base
ORDER BY channel, premium_rank_in_channel;

-- One-page executive summary by year (feeds the automated report) -------------------
CREATE OR REPLACE VIEW mart.exec_summary_yearly AS
WITH ret AS (
    SELECT year(month_start) AS year,
           sum(new_policies) AS new_policies, sum(cancellations) AS cancellations, sum(lapses) AS lapses,
           avg(opening_policies) AS avg_in_force,
           arg_max(closing_policies, month_start) AS closing_in_force
    FROM mart.kpi_retention_monthly GROUP BY ALL
), clm AS (
    SELECT year(reported_month) AS year, count(*) AS claims_received,
           round(avg(turnaround_days), 1) AS avg_turnaround_days,
           round(avg(within_sla::INT), 4) AS pct_within_sla,
           round(count_if(claim_status = 'Approved') / nullif(count_if(claim_status IN ('Approved','Denied')), 0), 4) AS approval_rate
    FROM core.fact_claims GROUP BY ALL
), paid AS (
    SELECT year(paid_date) AS year, sum(paid_amount) AS claims_paid FROM core.fact_claims WHERE paid_date IS NOT NULL GROUP BY ALL
), col AS (
    SELECT year(billing_month) AS year, sum(amount_due) AS premium_billed, sum(amount_paid) AS premium_collected,
           count_if(payment_status = 'Paid on time') / count(*) AS on_time_rate
    FROM core.fact_premium GROUP BY ALL
), ren AS (
    SELECT year(renewal_month) AS year,
           count_if(renewal_outcome = 'Renewed') / nullif(count_if(renewal_outcome IN ('Renewed','Not renewed')), 0) AS renewal_rate,
           avg(premium_change_pct) AS avg_premium_change
    FROM core.fact_renewals GROUP BY ALL
), svc AS (
    SELECT year(interaction_month) AS year, count_if(is_complaint) AS complaints, avg(csat_score) AS avg_csat
    FROM core.fact_interactions GROUP BY ALL
)
SELECT ret.year,
       round(ret.closing_in_force)                                 AS policies_in_force_year_end,
       ret.new_policies,
       ret.cancellations,
       ret.lapses,
       round(ret.cancellations / ret.avg_in_force, 4)              AS cancellation_rate,
       round(ret.lapses / ret.avg_in_force, 4)                     AS lapse_rate,
       round(col.premium_billed, 0)                                AS premium_billed,
       round(col.premium_collected / col.premium_billed, 4)        AS collection_rate,
       round(col.on_time_rate, 4)                                  AS on_time_payment_rate,
       clm.claims_received,
       clm.avg_turnaround_days,
       clm.pct_within_sla,
       clm.approval_rate,
       round(paid.claims_paid, 0)                                  AS claims_paid,
       round(paid.claims_paid / col.premium_billed, 4)             AS loss_ratio,
       round(ren.renewal_rate, 4)                                  AS renewal_rate,
       round(ren.avg_premium_change, 4)                            AS avg_renewal_increase,
       svc.complaints,
       round(1000.0 * svc.complaints / ret.avg_in_force, 1)        AS complaints_per_1000_policies,
       round(svc.avg_csat, 2)                                      AS avg_csat
FROM ret
JOIN clm  USING (year)
JOIN paid USING (year)
JOIN col  USING (year)
JOIN ren  USING (year)
JOIN svc  USING (year)
ORDER BY ret.year;
