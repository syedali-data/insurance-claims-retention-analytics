# Power BI dashboard build guide

Build the report yourself from the exported star schema. It takes an afternoon, and building it
(rather than downloading a finished `.pbix`) is what lets you explain every relationship and measure in an interview.

**Before you start:** run `python run_all.py --no-notebooks` (or the full run). This writes the CSVs to `powerbi/data/`.

**Using the Azure version?** Connect to Snowflake instead of the CSVs (azure/README.md, step 10): the `MART` views
have the same tables and columns, so every step below from section 2 onwards applies unchanged. The only
differences: `fact_policy_month` and `security_user_region` come from `MART` too, and the model refreshes from
Snowflake rather than from files.

---

## 1. Load the data (Power Query)

1. **Get Data → Text/CSV**, load each file in `powerbi/data/` (or **Get Data → Folder** and keep the files you need).
2. In Power Query, check the column types:
   - date columns (`date_key`, `due_date`, `reported_date`, `decision_date`, `paid_date`, `month_start`, …) → **Date**
   - `interaction_ts` → **Date/Time**
   - `in_force_at_start`, `is_new_in_month`, `cancelled_in_month`, `lapsed_in_month`, `death_in_month`, `is_open`,
     `within_sla`, `is_complaint`, `resolved_first_contact`, `reprices_annually`, `is_weekend` → **True/False**
   - money columns → **Fixed decimal number**
3. Rename queries to match the file names (`fact_premium`, `dim_customer`, …) so the DAX in `DAX_measures.md` works as written.
4. **Close & Apply.**
5. Select `dim_date` → **Table tools → Mark as date table** → `date_key`.

## 2. Relationships (Model view)

A pure star: every dimension filters every fact directly, single direction, one-to-many.

| From (one side) | To (many side) | Active |
|---|---|---|
| `dim_date[date_key]` | `fact_premium[due_date]` | Yes |
| `dim_date[date_key]` | `fact_claims[reported_date]` | Yes |
| `dim_date[date_key]` | `fact_claims[paid_date]` | **No** (used by `USERELATIONSHIP` in *Claims Paid*) |
| `dim_date[date_key]` | `fact_interactions[interaction_date]` | Yes |
| `dim_date[date_key]` | `fact_renewals[renewal_date]` | Yes |
| `dim_date[date_key]` | `fact_policy_month[month_start]` | Yes |
| `dim_date[date_key]` | `fact_duplicate_charges[payment_date]` | Yes |
| `dim_customer[customer_id]` | every fact's `customer_id` | Yes |
| `dim_policy[policy_id]` | `fact_premium`, `fact_claims`, `fact_renewals`, `fact_policy_month`, `fact_duplicate_charges` | Yes |
| `dim_product[product_code]` | `fact_premium`, `fact_claims`, `fact_renewals`, `fact_policy_month` | Yes |
| `dim_agent[agent_id]` | `fact_premium`, `fact_claims`, `fact_renewals`, `fact_policy_month` | Yes |
| `dim_claim_type[claim_type]` | `fact_claims[claim_type]` | Yes |

- **Do not** relate `dim_customer` to `dim_policy` - that would create two filter paths to the facts.
- `fact_interactions[policy_id]` is often blank (general enquiries); leave it unrelated.
- `security_user_region` has **no relationships**; hide it.
- Hide every key column on the fact side and set `Summarize by: None` on IDs.

## 3. Measures

Create the `_Measures` table and add everything in [`DAX_measures.md`](DAX_measures.md).

## 4. Report pages

Use one theme for every page: the four series colours `#257de0`, `#f47230`, `#00b894`, `#f2a600` in that order,
grey `#b8b8b8` for context series, light gridlines. One y-axis per chart - never a dual axis.
Put the slicers in one row across the top of each page: **Year**, **Region** (`dim_customer`), **Product line**
(`dim_product`), **Channel** (`dim_agent`).

### Page 1 - Executive overview
- KPI cards: *In-Force Policies (End of Period)*, *Premium Billed YTD* (with *Premium Billed YoY %* as the subtitle),
  *Collection Rate*, *% Within SLA*, *Annualised Cancellation Rate*, *Renewal Rate*.
- Line chart: *New Policies* and *Cancellations* + *Lapses* by `dim_date[year_month]`.
- Bar chart: *Annualised Cancellation Rate* by `dim_agent[channel]`.
- Bar chart: *Loss Ratio* by `dim_product[product_line]`.

### Page 2 - Claims performance
- Line chart: *% Within SLA* by month, legend = `fact_claims[adjuster_team]`. Filter the page to
  `dim_claim_type[claim_category] = Health`.
- Column chart: *Open Claims at Period End* by month and team (shows the Team C backlog in late 2024 - mid 2025).
- Bar chart: *Median Turnaround Days* by `claim_type`, with a constant line per SLA.
- Table: claims still open past their SLA (claim_id, team, reported_date, days open), conditional formatting with *SLA Status Colour*.

### Page 3 - Premium & collections
- Clustered columns: *Premium Billed* and *Premium Collected* by month (same unit, one axis).
- Line: *Collection Rate* by month. Add a note that the last month is not fully collected yet.
- Bar: *On-Time Payment Rate* by `dim_policy[payment_method]`.
- Card + table: *Refunds Owed (Duplicate Charges)* and the list from `fact_duplicate_charges`.

### Page 4 - Retention & renewals
- Bars: *Annualised Cancellation Rate* by channel, by payment method, by payment frequency (small multiples or three visuals).
- Column: *Renewal Rate* by `fact_renewals[change_band]` - the drop after 8% is the headline.
- Bar: count of policies by `dim_policy[termination_reason]` (exclude blank).

### Page 5 - Agent scorecard
- Matrix: rows `dim_agent[channel]` → `dim_agent[agent_name]`; values *Premium Billed*, *New Policies*,
  *Annualised Cancellation Rate*, *Collection Rate*, *Premium Rank in Channel*, *Exit Rate vs Channel Avg*
  (conditional formatting: red above 0, green below).

### Optional page 6 - Retention call list
Load `reports/retention_call_list_2026Q1.csv` (from notebook 02) and show it as a table with slicers on
`primary_reason` and `segment`.

## 5. Row-level security (dynamic)

Regional managers should only see their own region's customers.

1. **Modeling → Manage roles → New role** `Regional manager`.
2. On **`dim_customer`** add the filter:
   ```dax
   [region]
       IN CALCULATETABLE (
           VALUES ( security_user_region[region] ),
           security_user_region[user_email] = USERPRINCIPALNAME ()
       )
   ```
3. Add the same filter on **`dim_policy`** (it has its own `region` column) so the policy slicer list is trimmed too.
4. Because every fact has `customer_id`, the filter flows to premiums, claims, renewals, contacts and the in-force table.
5. Test: **Modeling → View as → Other user** → `ontario.manager@northpeak.example` + role `Regional manager`.
   Only Ontario numbers should appear. `national.director@northpeak.example` sees all four regions.
6. In the Power BI Service: dataset → **Security** → add real users or an Entra ID group to the role.

## 6. Publish and schedule

- **File → Publish** to a workspace.
- For scheduled refresh without an on-premises gateway, put the CSVs in OneDrive/SharePoint and connect with
  *Get Data → SharePoint folder*. Then set a daily refresh in the dataset settings.
- In a production setup the same model would point at the warehouse (Snowflake / Azure SQL / Synapse) instead of CSVs,
  with `run_all.py` (or an Azure Data Factory pipeline) running first and failing the refresh if reconciliation fails.

## 7. Screenshots for the README

Export each page (**File → Export → PDF**, or a screenshot at 1600 px wide) into `reports/figures/powerbi_*.png`
and add them to the README's Power BI section.
