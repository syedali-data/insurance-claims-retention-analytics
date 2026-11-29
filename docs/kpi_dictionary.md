# KPI dictionary

28 KPIs agreed with the business owners (see [`business_requirements.md`](business_requirements.md)).
Each KPI has **one** definition, implemented once in SQL (`sql/02_kpi_views.sql`) and once in DAX
(`powerbi/DAX_measures.md`); the reconciliation step checks the two layers agree.

As-of date for the model: **31 December 2025**. All money in CAD.

## Claims performance (owner: Claims Operations)

| # | KPI | Definition | Formula | Notes / where |
|---|---|---|---|---|
| 1 | Claims received | Claims reported in the period | `COUNT(claim_id)` by `reported_date` | `mart.kpi_claims_monthly` |
| 2 | Claims decided | Claims with an approve/deny decision | `COUNT(claim_id) WHERE decision_date IS NOT NULL` | Claims with impossible dates are excluded |
| 3 | Average turnaround (days) | Mean days from reported to decision | `AVG(decision_date - reported_date)` | Decided claims only |
| 4 | Median turnaround (days) | Middle value of turnaround | `MEDIAN(turnaround_days)` | Less distorted by complex files than the mean |
| 5 | % within SLA | Decided claims that met their claim-type target | `decided within sla_days / decided` | SLA: health 7, STD 14, CI & death 30, LTD 45 calendar days (`core.dim_claim_type`) |
| 6 | Approval rate | Approved share of decided claims | `approved / (approved + denied)` | Pending and under-review claims excluded |
| 7 | Denial rate | Denied share of decided claims | `1 - approval rate` | |
| 8 | Claims paid ($) | Benefit amounts paid | `SUM(paid_amount)` by `paid_date` | By payment date for financial reporting |
| 9 | Average paid per claim | | `claims paid / approved claims` | |
| 10 | Open claims (backlog) | Claims reported but not decided at period end | reported ≤ period end AND (decision is null OR decision > period end) | `mart.claims_backlog_monthly`; also "open past SLA" |
| 11 | Loss ratio | Claims paid relative to premium | `claims paid (paid_date) / premium billed (due_date)` | Billed premium used as the earned-premium proxy; `mart.loss_ratio_product_year` |

## Premium & collections (owner: Finance - Premium Accounting)

| # | KPI | Definition | Formula | Notes / where |
|---|---|---|---|---|
| 12 | Premium billed ($) | Premium invoiced with a due date in the period | `SUM(amount_due)` | `mart.kpi_collections_monthly` |
| 13 | Premium collected ($) | Valid payments against those invoices | `SUM(amount_paid)` | Duplicate charges and orphan payments excluded |
| 14 | Collection rate | Share of billed premium collected | `collected / billed` | The latest month is immature (customers still paying) |
| 15 | On-time payment rate | Invoices paid in full within the 5-day grace period | `paid on time / invoices` | |
| 16 | Average days late | For late payers, days past the due date | `AVG(payment_date - due_date) WHERE status = 'Paid late'` | |
| 17 | Outstanding premium ($) | Billed but not collected | `SUM(amount_due - amount_paid)` | Includes partial payments |
| 18 | Refunds owed ($) | Customers charged twice for the same invoice | `SUM(amount)` of flagged duplicate charges | `mart.duplicate_charges`; rule: same invoice, same amount, ≤ 1 day apart |

## Retention & renewals (owner: Customer Retention / Underwriting)

| # | KPI | Definition | Formula | Notes / where |
|---|---|---|---|---|
| 19 | Policies in force | Policies active at month end | opening + new − cancellations − lapses − death terminations | Reconciled to the snapshot count; `mart.kpi_retention_monthly` |
| 20 | New policies | Policies issued in the period | `COUNT WHERE issue month = period` | |
| 21 | Cancellation rate | Voluntary cancellations as a share of the book | monthly: `cancellations / opening`; yearly: `cancellations / avg in-force`; segment view: `12 × cancellations / policy-months` | Exposure-based version is used for segment comparisons |
| 22 | Lapse rate | Policies ended for non-payment | same three forms as #21 with lapses | Lapse = 2 consecutive missed monthly invoices (or a missed annual one) |
| 23 | Cohort retention | Share of a new-business cohort still in force *k* months after issue | `still active at k / observable at k` | `mart.cohort_retention`; deaths excluded |
| 24 | Renewal rate | Repriced policies still in force 60 days after the renewal date | `renewed / (renewed + not renewed)` | Not renewed = ended between 30 days before and 60 days after renewal; last 60 days = pending |
| 25 | Average renewal increase | Mean premium change at repricing | `AVG(new / previous − 1)` | Bands: ≤3%, 3–6%, 6–8%, 8–12%, 12–50%, >50% (term renewal) |

## Service (owner: Contact Centre)

| # | KPI | Definition | Formula | Notes / where |
|---|---|---|---|---|
| 26 | Complaints per 1,000 policies | Complaint contacts relative to book size | `1000 × complaints / avg in-force` (yearly) or `/ (policy-months / 12)` in Power BI | `mart.kpi_service_monthly` |
| 27 | Average CSAT | Mean post-contact survey score (1–5) | `AVG(csat_score)` | Out-of-range survey values (0, 6, 9) set to blank in cleaning |
| 28 | First-contact resolution | Contacts resolved without a follow-up | `resolved first contact / contacts` | |

## Model KPI (owner: Customer Retention)

| KPI | Definition |
|---|---|
| Top-decile capture | Share of next-quarter cancellations and lapses found in the 10% of policies the model ranks riskiest (out-of-time test) |
| Lift | Top-decile capture ÷ 10% (how many times better than calling at random) |
