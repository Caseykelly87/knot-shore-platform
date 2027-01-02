# 0021. Per-rule detection floors, a time-based holdout, and detecting the live history again on purpose

Status: accepted; the ETL's detection report and build from the pin that adds this record, the API's verdict and the portal's detection-quality page with it. The live flags change only through the `redetect` workflow, after the owner approves its dry run's counts. Adds to [0005](0005-thresholds-from-clean-store-days.md) and [0012](0012-dated-threshold-revision.md); both still hold.

## Context

The detection report had one regression floor: the three scored rules together had to reach a recall of 0.35 and a false-positive rate of at most 0.10, on the training seed only. Both are far below what the rules reach (recall above 0.99, no false positive), so a rule could lose most of its recall, or a band could start flagging many clean store-days, and the floor would still pass. The six unscored rules had no floor at all.

The thresholds are fitted on the same simulated history they are scored on, with the injected days left out. The seed-43 holdout tests them on other instances of the same anomalies, over the same dates. Nothing tested them on a later year, which is what the live site does every day: the thresholds were fitted through 2026-11-30, and the site keeps detecting after that.

`department_reconciliation` summed a store-day's department rows with the sim's exact duplicate rows counted twice, so a duplicated row raised a reconciliation flag on top of the `department_coverage` flag that is meant to catch it: 29 extra flags in the reference set, 90 in the knot-shore set and 135 on the live database on Jan 2, 2027.

## Decision

- **A floor per rule.** The report's `floors` block: `department_coverage` and `department_reconciliation` need a recall of at least 0.99 and a false-positive rate of at most 0.001, `gross_margin_band` a recall of at least 0.95 and the same rate, and each unscored rule may flag at most 6 clean store-days per 1,000.
- **Where a floor blocks.** The ETL's build checks every rule on the training seed and the seed-43 holdout (`floor_checks`) and publishes nothing when a floor breaks there (exit 4). The API's verdict reads those checks.
- **A time-based holdout beside the seed holdout.** A later seed-42 tree, generated from 2025-12-02 so the look-back rules have a year of history, is scored on 2026-12-01 to 2027-11-30 with the thresholds unrefit (`time_holdout`). Its checks are shown as pass or fail and never block the build.
- **The labor band stays as it is.** On that year `labor_pct_band` flags about 13 clean store-days per 1,000, above its ceiling, because the sim raises labor cost 1.5% every January and the band fitted on the year before does not include the step. The rule is left unrefit on purpose until real 2027 data exists to refit it, and the portal's detection-quality page states this as a finding.
- **Duplicates count once.** `department_reconciliation` sums a store-day's department rows after dropping exact duplicates.
- **The live history is detected again only on purpose.** The `redetect` workflow, started by hand on `main` with the production environment's direct database URL, in the daily workflow's concurrency group and under the ETL's run lock. It is a dry run unless unticked; a kept run is followed by the daily workflow, which rebuilds the marts, refreshes the pages and exports to BigQuery.

## Consequences

- The reference set has 447 flags (was 476) and the knot-shore set 1,199 (was 1,289); the reference-8 snapshot manifest, the acceptance figures and the README follow. Recall and false positives on both seeds are unchanged.
- A change to a rule or a band that costs a rule its recall, or makes an unscored rule noisy, now fails the ETL's build instead of passing the old floor.
- `check_byte_identity.sh --rebuild` generates three trees per chain instead of two and takes longer.
- The live flags keep the double-counted reconciliation flags until the owner approves a kept redetect; a dry run shows the change first.
- From January 2027 the live labor band is expected to flag more store-days. The detection page says why, so the rise reads as a known finding, not a fault.
