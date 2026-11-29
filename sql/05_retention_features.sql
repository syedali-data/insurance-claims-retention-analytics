-- =====================================================================================
-- 05_retention_features.sql  -  Point-in-time feature table for the cancellation model.
--
-- One row per policy that is in force on {as_of}. Every feature uses only information
-- known on {as_of} (no leakage). The label is whether the policy was cancelled or lapsed
-- in the following window ({as_of}, {horizon_end}] (the notebook uses 3 months).
-- {as_of} and {horizon_end} are filled in by Python (see notebooks/02_retention_model).
-- =====================================================================================
WITH base AS (
    SELECT p.*, c.age AS age_at_snapshot, c.date_of_birth
    FROM core.dim_policy p
    JOIN core.dim_customer c USING (customer_id)
    WHERE p.issue_date <= DATE '{as_of}'
      AND (p.termination_date IS NULL OR p.termination_date > DATE '{as_of}')
      -- deaths are neither retention nor churn: leave them out
      AND NOT (p.policy_status = 'Terminated' AND p.termination_date <= DATE '{horizon_end}')
),
premium_at AS (            -- annual premium as it stood on the as-of date
    SELECT b.policy_id,
           coalesce(
               (SELECT r.new_annual_premium FROM core.fact_renewals r
                 WHERE r.policy_id = b.policy_id AND r.renewal_date <= DATE '{as_of}'
                 ORDER BY r.renewal_date DESC LIMIT 1),
               (SELECT r.previous_annual_premium FROM core.fact_renewals r
                 WHERE r.policy_id = b.policy_id AND r.renewal_date > DATE '{as_of}'
                 ORDER BY r.renewal_date LIMIT 1),
               b.current_annual_premium) AS annual_premium
    FROM base b
),
pay AS (                   -- invoices that were overdue (not paid within the 5-day grace) as seen on as-of
    SELECT f.policy_id,
           count_if(f.due_date + INTERVAL 5 DAY <= DATE '{as_of}'
                    AND (f.payment_date IS NULL OR f.payment_date > f.due_date + INTERVAL 5 DAY)) AS overdue_invoices_6m,
           count_if(f.due_date + INTERVAL 5 DAY <= DATE '{as_of}'
                    AND (f.payment_date IS NULL OR f.payment_date > DATE '{as_of}'))              AS unpaid_at_snapshot
    FROM core.fact_premium f
    WHERE f.due_date > DATE '{as_of}' - INTERVAL 6 MONTH AND f.due_date <= DATE '{as_of}'
    GROUP BY f.policy_id
),
clm AS (
    SELECT c.policy_id,
           count(*)                                                                         AS claims_12m,
           count_if(c.claim_status = 'Denied' AND c.decision_date <= DATE '{as_of}')        AS denied_claims_12m,
           count_if(  (c.decision_date <= DATE '{as_of}' AND c.turnaround_days > c.sla_days)
                   OR ((c.decision_date IS NULL OR c.decision_date > DATE '{as_of}')
                       AND c.reported_date + c.sla_days * INTERVAL 1 DAY < DATE '{as_of}'))  AS slow_claims_12m
    FROM core.fact_claims c
    WHERE c.reported_date > DATE '{as_of}' - INTERVAL 12 MONTH AND c.reported_date <= DATE '{as_of}'
    GROUP BY c.policy_id
),
svc AS (                   -- contact-centre activity is customer-level
    SELECT i.customer_id,
           count_if(i.interaction_date > DATE '{as_of}' - INTERVAL 6 MONTH)                   AS contacts_6m,
           count_if(i.is_complaint AND i.interaction_date > DATE '{as_of}' - INTERVAL 6 MONTH) AS complaints_6m,
           count_if(i.reason_group = 'Billing & pricing'
                    AND i.interaction_date > DATE '{as_of}' - INTERVAL 6 MONTH)                AS billing_contacts_6m,
           avg(i.csat_score)                                                                   AS avg_csat_12m
    FROM core.fact_interactions i
    WHERE i.interaction_date > DATE '{as_of}' - INTERVAL 12 MONTH AND i.interaction_date <= DATE '{as_of}'
    GROUP BY i.customer_id
),
ren AS (
    SELECT r.policy_id,
           arg_max(r.premium_change_pct, r.renewal_date)                                      AS last_renewal_change_pct,
           date_diff('month', max(r.renewal_date), DATE '{as_of}')                             AS months_since_renewal
    FROM core.fact_renewals r
    WHERE r.renewal_date <= DATE '{as_of}' AND r.renewal_date > DATE '{as_of}' - INTERVAL 12 MONTH
    GROUP BY r.policy_id
),
holdings AS (
    SELECT customer_id, count(*) AS policies_in_force
    FROM base
    GROUP BY customer_id
)
SELECT
    b.policy_id,
    b.customer_id,
    DATE '{as_of}'                                                                  AS as_of_date,
    -- categorical
    b.product_line, b.product_code, b.channel, b.region, b.payment_frequency, b.payment_method,
    -- numeric
    floor(date_diff('day', b.date_of_birth, DATE '{as_of}') / 365.25)::INT          AS age,
    date_diff('month', b.issue_date, DATE '{as_of}')                                AS tenure_months,
    round(pa.annual_premium, 2)                                                     AS annual_premium,
    h.policies_in_force,
    coalesce(pay.overdue_invoices_6m, 0)                                            AS overdue_invoices_6m,
    coalesce(pay.unpaid_at_snapshot, 0)                                             AS unpaid_at_snapshot,
    coalesce(clm.claims_12m, 0)                                                     AS claims_12m,
    coalesce(clm.denied_claims_12m, 0)                                              AS denied_claims_12m,
    coalesce(clm.slow_claims_12m, 0)                                                AS slow_claims_12m,
    coalesce(svc.contacts_6m, 0)                                                    AS contacts_6m,
    coalesce(svc.complaints_6m, 0)                                                  AS complaints_6m,
    coalesce(svc.billing_contacts_6m, 0)                                            AS billing_contacts_6m,
    svc.avg_csat_12m,
    coalesce(ren.last_renewal_change_pct, 0)                                        AS last_renewal_change_pct,
    coalesce(ren.months_since_renewal, 12)                                          AS months_since_renewal,
    -- label
    (b.policy_status IN ('Cancelled', 'Lapsed')
     AND b.termination_date > DATE '{as_of}'
     AND b.termination_date <= DATE '{horizon_end}')::INT                          AS churned_next_period
FROM base b
JOIN premium_at pa USING (policy_id)
JOIN holdings   h  USING (customer_id)
LEFT JOIN pay  USING (policy_id)
LEFT JOIN clm  USING (policy_id)
LEFT JOIN svc  USING (customer_id)
LEFT JOIN ren  USING (policy_id);
