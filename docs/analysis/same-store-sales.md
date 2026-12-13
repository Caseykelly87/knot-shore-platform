# Same-store sales, FY2025 to FY2026

Where the chain's sales growth comes from: stores open a full year
against stores opened since, and comparable sales growth against
food-at-home prices. The tables are built in BigQuery by the dbt project
in `bigquery/` from the nightly copy described in
[docs/bigquery.md](../bigquery.md); the rules are in
[decision 0018](../decisions/0018-nightly-bigquery-export.md).

The figures below were computed on 2026-12-13 from the live database
with the same definitions as the models, through business date
2026-12-12, before the export's first run. After the first run they come
from these tables, with Preview or with the `adhoc` target:

| Section | BigQuery table |
|---|---|
| Fiscal years | `ks_analytics.sss_by_fiscal_year` |
| Fiscal periods | `ks_analytics.sss_by_fiscal_period` |
| Departments | `ks_analytics.sss_by_department_period` |
| Food-at-home prices | `ks_analytics.comp_vs_food_cpi_by_month` |
| New stores | `ks_analytics.new_store_first_weeks` |

## Before reading the numbers

- The data is simulated. The chain, its stores and their sales come from
  the seeded simulator ([decision 0001](../decisions/0001-seeded-simulator-as-data-source.md)).
- Simulated stores open at full volume with no ramp-up. A new store
  sells at its long-run level from its first day, so new stores add
  sales at once and the gap between all-store and same-store growth is
  larger than a real chain's would be in a store's first months.
- The simulator reads its bundled economic fixture, not live data, and
  the fixture's effect is flat after April 2026
  ([decision 0010](../decisions/0010-sim-on-bundled-economic-fixture.md)).
  The food-at-home index below is the live BLS series. Any match or gap
  between it and comparable sales after April 2026 is not a finding
  about prices.
- No store has closed or been remodelled, so the rules for those cases
  are written but untested.

## How same-store sales are counted

- The year is the 4-4-5 fiscal calendar in `marts.dim_fiscal_date`:
  twelve periods of 28, 28 and 35 days. FY2025 began 2024-12-30 and
  FY2026 began 2025-12-29.
- A store counts for a whole fiscal period when it opened at least 364
  days before the period starts and has no close date. Deciding per
  period keeps a store from joining the comparable set halfway through
  one.
- Each day is compared with the same store's sales 364 days earlier, the
  same weekday a year before. A day with no prior-year day drops out of
  both years. Holidays move by a weekday under this lag.
- Same-store growth is comparable sales over the same stores' prior-year
  sales, minus 1. All-store growth is every store's sales over the
  prior-year sales of the same store-days, minus 1, so a store that
  opened within the year adds sales with little or nothing to compare
  against.
- FY2024 has no prior year in the data, so it has no growth figures.

## The fiscal years

| Fiscal year | Days | Comparable stores | Stores with sales | Same-store growth | All-store growth |
|---|---|---|---|---|---|
| FY2025 | 364 | 22 | 24 | 2.73% | 13.08% |
| FY2026, through 2026-12-12 | 349 | 24 | 26 | 3.26% | 11.31% |

The store counts are the stores comparable, or with sales, in any period
of the year. Comparable stores account for about a fifth of the chain's
growth in FY2025 and under a third in FY2026; the rest comes from stores
opened in the year before.

## The fiscal periods

Growth is in percent. The comparable and new-store columns split
all-store growth into percentage points: the comparable stores' change
in sales, and what is left, which is mostly stores opened within the
year.

| Period | Comparable stores | Stores with sales | Same-store growth | All-store growth | From comparable stores | From other stores |
|---|---|---|---|---|---|---|
| FY2025 P1 | 20 | 22 | 2.97 | 13.55 | 2.97 | 10.59 |
| FY2025 P2 | 20 | 22 | 3.70 | 14.41 | 3.70 | 10.71 |
| FY2025 P3 | 20 | 23 | 1.20 | 12.93 | 1.20 | 11.73 |
| FY2025 P4 | 20 | 23 | -0.25 | 14.37 | -0.24 | 14.62 |
| FY2025 P5 | 21 | 23 | 2.59 | 12.19 | 2.59 | 9.61 |
| FY2025 P6 | 21 | 23 | 2.37 | 11.92 | 2.37 | 9.56 |
| FY2025 P7 | 21 | 23 | 3.26 | 12.90 | 3.26 | 9.64 |
| FY2025 P8 | 21 | 23 | 4.25 | 14.01 | 4.25 | 9.76 |
| FY2025 P9 | 21 | 24 | 1.99 | 12.87 | 1.99 | 10.88 |
| FY2025 P10 | 21 | 24 | 4.76 | 14.87 | 4.64 | 10.24 |
| FY2025 P11 | 22 | 24 | 4.94 | 14.07 | 4.94 | 9.13 |
| FY2025 P12 | 22 | 24 | 1.80 | 10.61 | 1.80 | 8.82 |
| FY2026 P1 | 22 | 24 | 1.20 | 9.98 | 1.20 | 8.79 |
| FY2026 P2 | 22 | 24 | 2.74 | 11.68 | 2.74 | 8.94 |
| FY2026 P3 | 22 | 24 | 3.46 | 11.09 | 3.42 | 7.67 |
| FY2026 P4 | 23 | 25 | 5.47 | 11.44 | 5.47 | 5.98 |
| FY2026 P5 | 23 | 25 | 3.31 | 11.96 | 3.31 | 8.65 |
| FY2026 P6 | 23 | 25 | 4.35 | 13.06 | 4.35 | 8.71 |
| FY2026 P7 | 23 | 25 | 3.11 | 11.71 | 3.11 | 8.61 |
| FY2026 P8 | 23 | 25 | 3.44 | 12.04 | 3.44 | 8.60 |
| FY2026 P9 | 23 | 25 | 3.39 | 10.74 | 3.35 | 7.39 |
| FY2026 P10 | 24 | 26 | 2.21 | 8.39 | 2.21 | 6.18 |
| FY2026 P11 | 24 | 26 | 3.88 | 12.74 | 3.88 | 8.86 |
| FY2026 P12 (20 of 35 days) | 24 | 26 | 1.73 | 10.38 | 1.73 | 8.66 |

- Same-store growth ran from -0.25% (FY2025 P4) to 5.47% (FY2026 P4).
- All-store growth stayed between 8.4% and 14.9% in every period. Other
  stores added 6.0 to 14.6 points a period; comparable stores added
  -0.24 to 5.47.
- The comparable set grew by about one store every six months, as each
  store reached a year open: 20 stores in FY2025 P1 to P4, 24 from
  FY2026 P10.

## Departments

Same-store growth for each department over the fiscal year, from the
comparable stores only, and the department's share of the chain's
same-store growth in percentage points. Departments are shown by id;
department 1 is Produce.

| Department | FY2025 same-store growth | FY2025 points | FY2026 same-store growth | FY2026 points |
|---|---|---|---|---|
| 1 | 1.32% | 0.15 | 6.22% | 0.71 |
| 2 | 2.81% | 0.38 | 3.54% | 0.47 |
| 3 | 3.33% | 0.33 | 1.59% | 0.16 |
| 4 | 1.14% | 0.05 | 5.83% | 0.24 |
| 5 | 4.05% | 0.27 | 3.40% | 0.23 |
| 6 | 0.86% | 0.06 | 3.50% | 0.23 |
| 7 | 3.02% | 0.76 | 2.54% | 0.63 |
| 8 | 3.56% | 0.33 | 3.12% | 0.29 |
| 9 | 1.73% | 0.09 | 3.65% | 0.19 |
| 10 | 3.96% | 0.32 | 1.31% | 0.11 |

- Department 7, the largest by sales, carries the most comparable growth
  in both years (0.76 and 0.63 points) at close to the chain's own rate.
- In FY2026, department 1 grew fastest (6.22%) and added 0.71 points,
  more than any other; in FY2025 it was among the slowest.
- The points add up to 2.74 for FY2025 and 3.26 for FY2026, against
  2.73 and 3.26 from store sales: department sales in `marts.department_day`
  do not add up exactly to store sales in `marts.store_day` (the largest
  gap is about 200 on one store-day, the average about 2.7).

## Comparable sales and food-at-home prices

Same-store growth by calendar month next to the year-on-year change in
the BLS consumer price index for food at home (CUUR0000SAF11, not
seasonally adjusted), in percent. October has no index value in the
source for 2025, so October 2025 and October 2026 have no change.

| Month | Same-store growth | Food-at-home CPI change | Difference (points) |
|---|---|---|---|
| 2025-01 | 1.81 | 1.93 | -0.13 |
| 2025-02 | 3.46 | 1.90 | 1.56 |
| 2025-03 | 1.22 | 2.42 | -1.20 |
| 2025-04 | -0.11 | 2.01 | -2.12 |
| 2025-05 | 2.24 | 2.23 | 0.01 |
| 2025-06 | 2.95 | 2.38 | 0.57 |
| 2025-07 | 3.28 | 2.16 | 1.12 |
| 2025-08 | 3.91 | 2.68 | 1.23 |
| 2025-09 | 1.95 | 2.69 | -0.74 |
| 2025-10 | 4.00 | | |
| 2025-11 | 5.08 | 1.94 | 3.14 |
| 2025-12 | 2.02 | 2.36 | -0.34 |
| 2026-01 | 1.11 | 2.09 | -0.98 |
| 2026-02 | 2.72 | 2.45 | 0.28 |
| 2026-03 | 3.49 | 1.90 | 1.59 |
| 2026-04 | 5.57 | 2.89 | 2.68 |
| 2026-05 | 3.58 | 2.74 | 0.85 |
| 2026-06 | 4.09 | 2.75 | 1.35 |
| 2026-07 | 3.14 | 2.68 | 0.47 |
| 2026-08 | 3.72 | 2.19 | 1.53 |
| 2026-09 | 3.04 | 1.81 | 1.23 |
| 2026-10 | 2.48 | | |
| 2026-11 | 3.40 | 3.06 | 0.34 |

- Food-at-home prices rose 1.8% to 3.1% a year over these months.
- Comparable sales grew faster than food-at-home prices in 15 of the 21
  months with an index value: 6 of 11 in 2025 and 9 of 10 in 2026. In
  most months the gap is within 2 points either way.
- December 2024 (two comparable days, 17.90%) and December 2026 (12 days
  so far, 1.68%) are left out of the table; the model keeps them with
  `comp_days` showing how few days they cover.
- Read the 2026 months with decision 0010 in mind: the simulation does
  not see this index, so comparable sales running above it is a property
  of the simulator's settings, not a finding about real prices.

## New stores

Average daily sales of each store that opened inside the data, by week
since opening, divided by the average daily sales of a comparable store
on the same days.

| Store | Opened | Ratio in its first week | Range since |
|---|---|---|---|
| 21 | 2024-04-22 | 1.24 | 1.24 to 1.31 |
| 22 | 2024-10-07 | 0.79 | 0.76 to 0.79 |
| 23 | 2025-03-24 | 1.24 | 1.17 to 1.24 |
| 24 | 2025-09-15 | 0.67 | 0.66 to 0.70 |
| 25 | 2026-04-13 | 1.25 | 1.23 to 1.27 |
| 26 | 2026-10-19 | 0.79 | 0.79 to 0.80 |

Each ratio is flat from the first week: the simulated stores open at
full volume with no ramp-up, as stated above. How long a store has been
open does not change its level: stores 21, 23 and 25 sell about a
quarter more than the average comparable store from their first week,
and stores 22, 24 and 26 about a fifth to a third less.
