# Reconciliation Report

_Run 2026-11-28 20:06 by `src/validate.py` using `sql/04_reconciliation.sql`._

**13 of 13 checks passed.** Explained differences are records the pipeline removed on purpose (merged duplicate customers, duplicate card charges, payments against non-existent invoices).

| Area | Check | Source | Warehouse | Explained diff. | Unexplained diff. | Status |
|---|---|---:|---:|---:|---:|---|
| Billing | Invoice count: source vs fact_premium | 324,732.00 | 324,732.00 | 0.00 | 0.00 | PASS |
| Billing | Premium billed ($): source vs fact_premium | 80,056,851.18 | 80,056,851.18 | 0.00 | 0.00 | PASS |
| Payments | Premium collected ($): source less duplicates & orphans vs fact_premium | 78,674,493.72 | 78,368,412.95 | 306,080.77 | 0.00 | PASS |
| Policies | Distinct policies: source vs dim_policy | 16,462.00 | 16,462.00 | 0.00 | 0.00 | PASS |
| Policies | Active policies: snapshot vs Dec-2025 monthly roll-forward | 11,634.00 | 11,634.00 | 0.00 | 0.00 | PASS |
| Customers | Customers: source records less merged duplicates vs dim_customer | 12,360.00 | 12,000.00 | 360.00 | 0.00 | PASS |
| Customers | Policies whose customer is missing from dim_customer | 0.00 | 0.00 | 0.00 | 0.00 | PASS |
| Claims | Distinct claims: source vs fact_claims | 49,923.00 | 49,923.00 | 0.00 | 0.00 | PASS |
| Claims | Claims paid ($): source (re-sends removed) vs fact_claims | 34,063,395.62 | 34,063,395.62 | 0.00 | 0.00 | PASS |
| Claims | Approved claims paid more than approved amount | 0.00 | 0.00 | 0.00 | 0.00 | PASS |
| Service | Distinct interactions: source vs fact_interactions | 22,317.00 | 22,317.00 | 0.00 | 0.00 | PASS |
| Reporting | Premium billed ($): fact_premium vs sum of monthly KPI view | 80,056,851.18 | 80,056,851.18 | 0.00 | 0.00 | PASS |
| Reporting | Claims received: fact_claims vs sum of monthly KPI view | 49,923.00 | 49,923.00 | 0.00 | 0.00 | PASS |
