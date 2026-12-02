# 0005. Detection thresholds derived from clean store-days

Extended by [0012](0012-dated-threshold-revision.md): the band rules use revised thresholds from 2026-01-01. This record covers the 2024 and 2025 bands.

## Context

Nine rules flag unusual store-days. Each needs a threshold, and a threshold picked by feel cannot be defended. The simulator knows which store-days it altered, so it can tell me what ordinary looks like.

## Decision

Every band in `services/etl/config/detection_rules.yaml` is derived by `services/etl/scripts/derive_thresholds.py`. The script takes the store-days the simulator did not inject an anomaly into (5,551 of 5,848 in the canonical data), computes the statistic each rule tests, takes the 0.1st and 99.9th percentiles, and sets the smallest band of the rule's shape that holds that range. For `yoy_comp` the day 364 days earlier must also be clean. The command and the observed ranges are in the comments at the top of the YAML file.

`services/etl/scripts/evaluate_detection.py` then scores the flags against the simulator's anomaly log and writes `detection_quality.json`. Only three rules target an anomaly type the simulator injects, so only those three are scored. The other six are reported as unscored, with their flags counted separately. The compose run also generates a second dataset at seed 43 over the same window, runs the same rules with the same thresholds on it, and scores it into the report's `holdout` block (`docker/etl.Dockerfile`, `compose.yml`).

## Consequences

- The bands are reproducible from data and can be rederived with one command.
- About 0.2% of ordinary store-days fall outside each value band by construction. Those flags are expected, and they are the reason the report counts unlabelled outliers.
- The thresholds were fitted on the same simulated data that the report's top-level figures score, with the injected days left out. The report is a regression check on the simulator, not an estimate of accuracy on real data. A figure such as zero false positives follows partly from how the bands were set.
- The simulator's noise is the ground the bands were fitted to. Real data with weekday or seasonal patterns would need different bands, and the value bands here carry no day-of-week adjustment.
- The holdout scores the thresholds on seed-43 data they were not fitted on, finding 313 of 313 injected store-days with 0 false positives across 5,535 clean store-days, but it does not test other anomaly types, rates or size ranges, because the simulator uses the same ones for both seeds.
- The report's `scope` field states these limits so that a reader of the JSON sees them.
