# Business requirements

**Project:** Claims & Retention Analytics
**Company:** NorthPeak Life & Health - a *fictional* Canadian life and health insurer (all data synthetic)
**Period analysed:** January 2023 - December 2025

## 1. Background

Reporting at NorthPeak is assembled by hand each month from eight systems. Numbers disagree between teams
(claims counts, premium collected, policies in force), nobody trusts the customer counts because the CRM has
duplicates, and the business only learns that customers are leaving when the cancellation is processed.

## 2. Stakeholders and what they asked for

| Stakeholder | Question in their words | What they need |
|---|---|---|
| Claims Operations Manager | "Are we hitting our turnaround targets, and which team is falling behind?" | SLA %, turnaround, backlog by team and claim type |
| Underwriting & Pricing Lead | "What happens to renewals when we push rates up?" | Renewal rate by size of increase; term-renewal results |
| Finance - Premium Accounting | "Do billed and collected premium tie out, and where is money leaking?" | Collection rate, overdue, partial payments, duplicate charges to refund |
| Customer Retention Lead | "Who is about to leave, and what should my team say to them?" | Cancellation drivers, risk score, call list with reasons |
| Distribution (Advisors & Brokers) | "How do my advisors compare on growth and retention?" | Agent scorecard ranked within channel |
| Regional Managers | "Show me my region only." | Region-filtered dashboard (row-level security) |

## 3. Requirements

| ID | Requirement | Priority | Delivered by |
|---|---|---|---|
| BR-01 | Integrate the 8 source systems into one model with a single customer, policy and agent key | Must | `src/etl_pipeline.py`, `sql/01_core_model.sql` |
| BR-02 | Merge duplicate customer records; re-point their policies | Must | Entity resolution in `clean_customers()` |
| BR-03 | Measure data quality before and after cleaning; list issues for source owners | Must | `reports/data_quality_report.md` |
| BR-04 | Reconcile counts and dollars from source to warehouse to report; stop the refresh if they disagree | Must | `sql/04_reconciliation.sql`, `src/validate.py` |
| BR-05 | One agreed definition per KPI (28 KPIs) | Must | `docs/kpi_dictionary.md`, `sql/02_kpi_views.sql` |
| BR-06 | Monthly claims KPIs by team and claim type incl. backlog | Must | `mart.kpi_claims_monthly`, `mart.claims_backlog_monthly` |
| BR-07 | Premium billed vs collected, on-time rate, outstanding, refund list | Must | `mart.kpi_collections_monthly`, `mart.duplicate_charges` |
| BR-08 | Cancellation and lapse rates by channel, product, payment method, age, region | Must | `mart.retention_by_segment` |
| BR-09 | Renewal rate by size of premium increase | Must | `mart.renewal_by_change_band` |
| BR-10 | Agent scorecard ranked within channel | Should | `mart.agent_scorecard_2025` |
| BR-11 | Interactive dashboard with region-level security | Must | Power BI kit in `powerbi/` |
| BR-12 | Automated monthly KPI pack (no manual copy-paste) | Should | `src/build_kpi_report.py` → `reports/kpi_report.xlsx` |
| BR-13 | Predict which in-force policies will cancel or lapse in the next 3 months | Should | `notebooks/02_retention_model.ipynb` |
| BR-14 | Customer segments with a retention message for each | Could | `notebooks/02_retention_model.ipynb` |
| BR-15 | Weekly call list with a reason and suggested action per policy | Should | `reports/retention_call_list_2026Q1.csv` |

## 4. Source systems

| # | System | Extract | Known problems |
|---|---|---|---|
| 1 | CRM | `crm/customers.csv` | Duplicate people, free-text provinces, 6 phone formats, mixed date formats, missing emails |
| 2 | Policy administration | `policy_admin/policies.csv` | Double-loaded rows, US-format dates from a legacy module, premiums stored as "$1,234.56", inconsistent status codes |
| 3 | Policy administration | `policy_admin/policy_renewals.csv` | Outcome not stored - must be derived |
| 4 | Product catalog | `product_catalog/products.csv` | Trailing spaces |
| 5 | Distribution / agent master | `distribution/agents.csv` | Duplicate rows, channel casing; some policies reference agents not in the master |
| 6 | Billing | `billing/invoices.csv` | Q1-2023 batch from the old platform uses YYYYMMDD dates |
| 7 | Payments | `payments/payments.csv` | Duplicate charges, payments against non-existent invoices, partial payments |
| 8 | Claims | `claims/claims.csv` | 12 status spellings, team-name formats, decision dates before report dates, interface re-sends |
| 9 | Contact centre | `contact_centre/interactions.csv` | Channel labels, CSAT values outside 1–5, duplicate rows |

(Policy administration supplies two extracts, so there are eight systems and nine files.)

## 5. Business rules agreed

- **Grace period:** a payment within 5 days of the due date is on time.
- **Lapse:** two consecutive missed monthly invoices, or a missed annual invoice.
- **Renewal outcome:** "not renewed" if the policy ends between 30 days before and 60 days after its renewal date.
- **Claims SLA (calendar days):** health 7, short-term disability 14, critical illness 30, death benefit 30, long-term disability 45.
- **Duplicate charge:** same invoice, same amount, paid within one day of an earlier payment.
- **Duplicate customer:** same first name, last name and date of birth after standardisation. The oldest record survives.
- Death claims end a policy but are **not** counted as cancellations or lapses.

## 6. Out of scope

Actuarial reserving, commissions, reinsurance, group (employer) plans.

## 7. Acceptance criteria

1. All reconciliation checks pass (13 of 13).
2. KPI values in Power BI match `mart.exec_summary_yearly` for 2025.
3. A regional manager signed in with the test account sees only their region.
4. The retention model beats a random call list by at least 2x on an out-of-time quarter.
