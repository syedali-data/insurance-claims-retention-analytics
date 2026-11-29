# DAX measures

Create a blank table called **`_Measures`** (Enter data → one empty column → load, then hide the column) and add the
measures below to it, grouped into display folders. Every measure maps to a KPI in
[`docs/kpi_dictionary.md`](../docs/kpi_dictionary.md); the numbers should match the SQL views in `mart.*`.

Model assumptions: `dim_date` is marked as the date table, relationships are as in
[`dashboard_build_guide.md`](dashboard_build_guide.md), and the true/false columns were loaded as **True/False** type.

---

## Premium & collections

```dax
Premium Billed = SUM ( fact_premium[amount_due] )

Premium Collected = SUM ( fact_premium[amount_paid] )

Collection Rate = DIVIDE ( [Premium Collected], [Premium Billed] )

Outstanding Premium = SUM ( fact_premium[amount_outstanding] )

On-Time Payment Rate =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_premium ), fact_premium[payment_status] = "Paid on time" ),
    COUNTROWS ( fact_premium )
)

Avg Days Late =
CALCULATE ( AVERAGE ( fact_premium[days_from_due] ), fact_premium[payment_status] = "Paid late" )

Refunds Owed (Duplicate Charges) = SUM ( fact_duplicate_charges[refund_amount] )
```

### Time intelligence

```dax
Premium Billed PY = CALCULATE ( [Premium Billed], SAMEPERIODLASTYEAR ( dim_date[date_key] ) )

Premium Billed YoY % = DIVIDE ( [Premium Billed] - [Premium Billed PY], [Premium Billed PY] )

Premium Billed YTD = TOTALYTD ( [Premium Billed], dim_date[date_key] )
```

---

## Claims

```dax
Claims Received = COUNTROWS ( fact_claims )

Claims Decided =
CALCULATE ( COUNTROWS ( fact_claims ), NOT ISBLANK ( fact_claims[decision_date] ) )

Avg Turnaround Days = AVERAGE ( fact_claims[turnaround_days] )

Median Turnaround Days = MEDIAN ( fact_claims[turnaround_days] )

% Within SLA =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_claims ), fact_claims[within_sla] = TRUE () ),
    [Claims Decided]
)

Approval Rate =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_claims ), fact_claims[claim_status] = "Approved" ),
    CALCULATE ( COUNTROWS ( fact_claims ), fact_claims[claim_status] IN { "Approved", "Denied" } )
)

-- Claims are related to dim_date on reported_date (active). Paid amounts belong to the
-- period they were paid in, so switch to the inactive paid_date relationship here.
Claims Paid =
CALCULATE (
    SUM ( fact_claims[paid_amount] ),
    USERELATIONSHIP ( fact_claims[paid_date], dim_date[date_key] )
)

Loss Ratio = DIVIDE ( [Claims Paid], [Premium Billed] )

-- Backlog: claims reported on or before the last date in context and not yet decided on that date
Open Claims at Period End =
VAR PeriodEnd = MAX ( dim_date[date_key] )
RETURN
    CALCULATE (
        COUNTROWS ( fact_claims ),
        REMOVEFILTERS ( dim_date ),
        fact_claims[reported_date] <= PeriodEnd,
        FILTER (
            ALL ( fact_claims[decision_date], fact_claims[is_open] ),
            fact_claims[decision_date] > PeriodEnd
                || ( ISBLANK ( fact_claims[decision_date] ) && fact_claims[is_open] )
        )
    )

-- Traffic-light colour for conditional formatting (Format → Conditional formatting → Field value)
SLA Status Colour =
SWITCH (
    TRUE (),
    ISBLANK ( [% Within SLA] ), BLANK (),
    [% Within SLA] >= 0.85, "#0a8a3a",
    [% Within SLA] >= 0.75, "#d28e05",
    "#c62828"
)
```

---

## Retention & renewals

`fact_policy_month` has one row per policy per month it was in force, so most retention KPIs are simple counts.

```dax
Policy Months = COUNTROWS ( fact_policy_month )

Opening Policies =
CALCULATE ( COUNTROWS ( fact_policy_month ), fact_policy_month[in_force_at_start] = TRUE () )

New Policies =
CALCULATE ( COUNTROWS ( fact_policy_month ), fact_policy_month[is_new_in_month] = TRUE () )

Cancellations =
CALCULATE ( COUNTROWS ( fact_policy_month ), fact_policy_month[cancelled_in_month] = TRUE () )

Lapses =
CALCULATE ( COUNTROWS ( fact_policy_month ), fact_policy_month[lapsed_in_month] = TRUE () )

-- Exposure-based, so a slicer on a small segment still gives a fair yearly rate
Annualised Cancellation Rate = DIVIDE ( [Cancellations] * 12, [Policy Months] )

Annualised Lapse Rate = DIVIDE ( [Lapses] * 12, [Policy Months] )

-- Policies still in force at the end of the last month in the current filter context
In-Force Policies (End of Period) =
VAR LastMonth = CALCULATE ( MAX ( fact_policy_month[month_start] ) )
RETURN
    CALCULATE (
        COUNTROWS ( fact_policy_month ),
        fact_policy_month[month_start] = LastMonth,
        fact_policy_month[cancelled_in_month] = FALSE (),
        fact_policy_month[lapsed_in_month] = FALSE (),
        fact_policy_month[death_in_month] = FALSE ()
    )

Renewals Due =
CALCULATE ( COUNTROWS ( fact_renewals ), fact_renewals[renewal_outcome] IN { "Renewed", "Not renewed" } )

Renewal Rate =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_renewals ), fact_renewals[renewal_outcome] = "Renewed" ),
    [Renewals Due]
)

Avg Renewal Increase = AVERAGE ( fact_renewals[premium_change_pct] )
```

---

## Service

```dax
Interactions = COUNTROWS ( fact_interactions )

Complaints =
CALCULATE ( COUNTROWS ( fact_interactions ), fact_interactions[is_complaint] = TRUE () )

-- Complaints per 1,000 policies per year (policy-months / 12 = policy-years of exposure)
Complaints per 1,000 Policy-Years = DIVIDE ( [Complaints] * 1000, [Policy Months] / 12 )

Avg CSAT = AVERAGE ( fact_interactions[csat_score] )

First Contact Resolution =
DIVIDE (
    CALCULATE ( COUNTROWS ( fact_interactions ), fact_interactions[resolved_first_contact] = TRUE () ),
    [Interactions]
)
```

---

## Agent scorecard

```dax
-- Rank of each agent within their own channel, respecting slicers on the page
Premium Rank in Channel =
VAR CurrentChannel = SELECTEDVALUE ( dim_agent[channel] )
RETURN
    IF (
        HASONEVALUE ( dim_agent[agent_id] ),
        RANKX (
            FILTER (
                ALLSELECTED ( dim_agent[agent_id], dim_agent[channel] ),
                dim_agent[channel] = CurrentChannel
            ),
            [Premium Billed], , DESC, DENSE
        )
    )

Exit Rate vs Channel Avg =
VAR AgentRate = [Annualised Cancellation Rate] + [Annualised Lapse Rate]
VAR ChannelRate =
    CALCULATE (
        [Annualised Cancellation Rate] + [Annualised Lapse Rate],
        REMOVEFILTERS ( dim_agent[agent_id], dim_agent[agent_name] )
    )
RETURN
    AgentRate - ChannelRate
```

---

## Checking your measures against SQL

With no slicers applied and the year set to 2025, these cards should match `mart.exec_summary_yearly`:

| Measure | SQL column |
|---|---|
| Premium Billed | `premium_billed` |
| Collection Rate | `collection_rate` |
| % Within SLA (filter dim_date to 2025 on reported date) | `pct_within_sla` |
| Approval Rate | `approval_rate` |
| Renewal Rate | `renewal_rate` |
| New Policies | `new_policies` |
| Cancellations | `cancellations` |

Annualised Cancellation Rate is exposure-based, so it will differ slightly from `cancellation_rate` in the summary
(which divides by the average opening count). Both are documented in the KPI dictionary.
