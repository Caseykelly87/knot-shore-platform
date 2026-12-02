# 0012. Detection thresholds revised from 2026-01-01

Extends [0005](0005-thresholds-from-clean-store-days.md), which covers how the 2024 and 2025 bands were derived.

## Context

The bands were fitted on clean store-days of the frozen window. The simulator's realism layer moves prices, margins and labor cost with the economic series in its bundled fixture, which is real BLS data, and from January 2026 three of those series left the range the bands were fitted on: cereals and bakery CPI (center-store margin), food-at-home CPI (basket size) and average hourly earnings (labor share). The drift showed in the clean-day flag rate, how often a rule fires on store-days the simulator did not inject anything into. In 2024 and 2025 that is about half a flag a month per value rule; in 2026, with the original bands, `gross_margin_band` flagged nearly every clean store-day.

Changing the simulator would change the frozen output, and leaving the bands would bury the injected anomalies on the live exceptions page.

## Decision

The rules config holds dated revisions (`revisions` in `services/etl/config/detection_rules.yaml`), and every band rule judges a row by the thresholds in force on its business date. One revision, effective 2026-01-01, refits `gross_margin_band` (regular band), `avg_ticket_band` and `labor_pct_band` with the same clean-day 0.1% tail method, on 2026-01-01 to 2026-11-30 of the seed-42 output with earlier rows as history (`derive_thresholds.py --start --end`). The 2024 and 2025 bands, the canonical files and `detection_quality.json` are unchanged.

## Consequences

- On seed 42 over 2026-01-01 to 2026-11-30, `gross_margin_band` flags no clean store-day after the revision, against 1,914 before; the scored rules still find every injected anomaly in that span. The ETL's README has the full table and the commands.
- In the compose rehearsal (2026-01-01 to 2026-01-03) no flag falls on the 23 clean store-days; the acceptance run checks the margin rule.
- The fit removes injected store-days using the simulator's labels, which real data would not have; the real-world equivalent is a fit on a trailing window. Eleven months is a short window, and on the seed the bands were not fitted on, the ticket band flags more clean days than the method aims for (the ETL's README gives the rate).
- The fixture ends at 2026-04 and later months reuse its last values, so the levels stay flat until the fixture is refreshed. A refresh would need a new revision.
- The revision was fitted on the data it is then scored on, the same caveat 0005 states for the original bands.
