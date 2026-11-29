-- =====================================================================================
-- 03_analysis_queries.sql  -  Business questions answered in SQL.
-- Each query starts with "-- name:" so src/run_sql_analysis.py can run them one by one
-- and save the results to reports/sql_analysis_results.md.
-- Techniques used: CTEs, window functions (LAG, running SUM, ROW_NUMBER, NTILE,
-- PERCENTILE_CONT), QUALIFY, gaps-and-islands, EXISTS, conditional aggregation.
-- =====================================================================================

-- name: premium_growth_mom
-- Q: How is billed premium trending month over month, and where are we year-to-date?
WITH monthly AS (
    SELECT billing_month, sum(amount_due) AS premium_billed
    FROM core.fact_premium
    GROUP BY billing_month
)
SELECT
    billing_month,
    round(premium_billed, 0)                                                         AS premium_billed,
    round(100.0 * (premium_billed / lag(premium_billed) OVER (ORDER BY billing_month) - 1), 1) AS mom_change_pct,
    round(100.0 * (premium_billed / lag(premium_billed, 12) OVER (ORDER BY billing_month) - 1), 1) AS yoy_change_pct,
    round(sum(premium_billed) OVER (PARTITION BY year(billing_month) ORDER BY billing_month), 0) AS ytd_premium
FROM monthly
ORDER BY billing_month;

-- name: top3_agents_per_channel_2025
-- Q: Who are the top three advisors in each channel by premium billed in 2025?
SELECT
    a.channel,
    a.agent_id,
    a.agent_name,
    round(sum(f.amount_due), 0)                                                       AS premium_billed_2025,
    row_number() OVER (PARTITION BY a.channel ORDER BY sum(f.amount_due) DESC)        AS rank_in_channel
FROM core.fact_premium f
JOIN core.dim_agent a USING (agent_id)
WHERE year(f.billing_month) = 2025 AND a.channel NOT IN ('Direct', 'Unknown')
GROUP BY a.channel, a.agent_id, a.agent_name
QUALIFY rank_in_channel <= 3
ORDER BY a.channel, rank_in_channel;

-- name: missed_payment_runs
-- Q: After a customer misses a monthly payment, how often does it turn into a lapse?
--    Gaps-and-islands: consecutive unpaid invoices share the same (row_number - unpaid_row_number).
WITH inv AS (
    SELECT f.policy_id, f.due_date, f.payment_status = 'Unpaid' AS is_unpaid,
           row_number() OVER (PARTITION BY f.policy_id ORDER BY f.due_date) AS rn
    FROM core.fact_premium f
    JOIN core.dim_policy p USING (policy_id)
    WHERE p.payment_frequency = 'Monthly' AND f.due_date <= DATE '2025-10-31'   -- allow time to pay
), islands AS (
    SELECT policy_id,
           rn - row_number() OVER (PARTITION BY policy_id ORDER BY due_date) AS island
    FROM inv
    WHERE is_unpaid
), runs AS (
    SELECT policy_id, island, count(*) AS run_length
    FROM islands
    GROUP BY policy_id, island
), per_policy AS (
    SELECT policy_id, max(run_length) AS longest_run
    FROM runs
    GROUP BY policy_id
)
SELECT
    CASE WHEN longest_run = 1 THEN '1) Missed one, then paid again' ELSE '2) Missed 2+ in a row' END AS pattern,
    count(*)                                                                          AS policies,
    round(100.0 * count(*) / sum(count(*)) OVER (), 1)                                AS pct_of_policies_that_missed,
    round(100.0 * count_if(p.policy_status = 'Lapsed') / count(*), 1)                 AS pct_lapsed,
    round(100.0 * count_if(p.payment_method = 'Credit Card') / count(*), 1)           AS pct_paying_by_card
FROM per_policy
JOIN core.dim_policy p USING (policy_id)
GROUP BY ALL
ORDER BY pattern;

-- name: claims_turnaround_percentiles
-- Q: How long do health claims take by adjuster team (median and 90th percentile), by half-year?
SELECT
    adjuster_team,
    year(reported_date) || '-H' || CASE WHEN month(reported_date) <= 6 THEN 1 ELSE 2 END AS half_year,
    count(*)                                                                          AS claims_decided,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY turnaround_days)                      AS p50_days,
    percentile_cont(0.9) WITHIN GROUP (ORDER BY turnaround_days)                      AS p90_days,
    round(100.0 * avg(within_sla::INT), 1)                                            AS pct_within_7_day_sla
FROM core.fact_claims
WHERE claim_category = 'Health' AND turnaround_days IS NOT NULL
GROUP BY ALL
ORDER BY adjuster_team, half_year;

-- name: cancellation_by_premium_decile
-- Q: Do higher-premium policies cancel more or less? (NTILE deciles on annual premium)
WITH d AS (
    SELECT policy_id, current_annual_premium, is_voluntary_cancellation,
           ntile(10) OVER (ORDER BY current_annual_premium) AS premium_decile
    FROM core.dim_policy
    WHERE product_line <> 'Life'
)
SELECT
    premium_decile,
    round(min(current_annual_premium), 0)                                             AS min_premium,
    round(max(current_annual_premium), 0)                                             AS max_premium,
    count(*)                                                                          AS policies,
    round(100.0 * avg(is_voluntary_cancellation::INT), 1)                             AS pct_cancelled
FROM d
GROUP BY premium_decile
ORDER BY premium_decile;

-- name: cancel_after_claim_decision
-- Q: Are customers more likely to cancel in the 6 months after a DENIED claim than after an approved one?
WITH decided AS (
    SELECT c.claim_id, c.policy_id, c.claim_status, c.decision_date
    FROM core.fact_claims c
    WHERE c.claim_status IN ('Approved', 'Denied')
      AND c.decision_date <= DATE '2025-06-30'                 -- full 6-month window observable
      AND c.claim_type <> 'Death Benefit'
)
SELECT
    d.claim_status,
    count(*)                                                                          AS claims,
    count_if(EXISTS (
        SELECT 1 FROM core.dim_policy p
        WHERE p.policy_id = d.policy_id
          AND p.policy_status = 'Cancelled'
          AND p.termination_date BETWEEN d.decision_date AND d.decision_date + INTERVAL 6 MONTH
    ))                                                                                AS cancelled_within_6m,
    round(100.0 * cancelled_within_6m / count(*), 2)                                  AS pct_cancelled_within_6m
FROM decided d
GROUP BY d.claim_status
ORDER BY d.claim_status;

-- name: cancel_after_complaint
-- Q: Do customers cancel more often in the 6 months after their first complaint than after a routine contact?
WITH contacts AS (
    SELECT customer_id, interaction_date, is_complaint,
           row_number() OVER (PARTITION BY customer_id, is_complaint ORDER BY interaction_ts) AS nth
    FROM core.fact_interactions
    WHERE interaction_date <= DATE '2025-06-30'                -- full 6-month window observable
)
SELECT
    CASE WHEN is_complaint THEN 'After first complaint' ELSE 'After first routine contact' END AS contact_type,
    count(*)                                                                          AS customers,
    count_if(EXISTS (
        SELECT 1 FROM core.dim_policy p
        WHERE p.customer_id = f.customer_id
          AND p.policy_status = 'Cancelled'
          AND p.termination_date BETWEEN f.interaction_date AND f.interaction_date + INTERVAL 6 MONTH
    ))                                                                                AS cancelled_within_6m,
    round(100.0 * cancelled_within_6m / count(*), 1)                                  AS pct_cancelled_within_6m
FROM contacts f
WHERE nth = 1
GROUP BY ALL
ORDER BY contact_type DESC;

-- name: multi_policy_retention
-- Q: Do customers who hold more than one product stay longer?
SELECT
    CASE WHEN policies_held = 1 THEN '1 policy' ELSE '2+ policies' END                AS holding,
    count(*)                                                                          AS customers,
    round(100.0 * count_if(active_policies > 0) / count(*), 1)                        AS pct_still_customers
FROM core.dim_customer
WHERE policies_held > 0
GROUP BY ALL
ORDER BY holding;

-- name: financial_discrepancies_2025
-- Q: What billing/payment discrepancies need finance follow-up (by month, 2025)?
WITH inv AS (
    SELECT billing_month,
           count_if(payment_status = 'Partially paid')                                AS partial_payments,
           round(sum(CASE WHEN payment_status = 'Partially paid' THEN amount_outstanding END), 2) AS partial_shortfall
    FROM core.fact_premium
    WHERE year(billing_month) = 2025
    GROUP BY billing_month
), dup AS (
    SELECT date_trunc('month', payment_date)::DATE AS billing_month,
           count(*) AS duplicate_charges, round(sum(refund_amount), 2) AS refunds_owed
    FROM mart.duplicate_charges
    WHERE year(payment_date) = 2025
    GROUP BY ALL
)
SELECT inv.billing_month AS month, partial_payments, partial_shortfall,
       coalesce(duplicate_charges, 0) AS duplicate_charges, coalesce(refunds_owed, 0) AS refunds_owed
FROM inv
LEFT JOIN dup USING (billing_month)
ORDER BY inv.billing_month;
