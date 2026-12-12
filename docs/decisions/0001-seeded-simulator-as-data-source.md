# 0001. A seeded simulator as the data source

## Context

I wanted a retail dataset with a known answer. Real store data is private, and public retail data has no record of what went wrong on which day. An anomaly detector can only be scored if the anomalies were put there on purpose and written down.

## Decision

The data comes from a simulation engine, not from a feed. Every random draw comes from a numpy generator built from a `SeedSequence` keyed on four non-negative integers: the global seed, the date, a stage id and the store id (`services/sim-engine/src/knot_shore/seeding.py`). Sales, anomaly injection and the promotion schedule each have their own stage id, and the promotion schedule uses 0 for date and store. The default run is seed 42 from 2024-01-01 for 731 days.

The key is hashed as a whole, so seed N on one day shares no draws with seed N+1 on the day before, which plain `seed + day` arithmetic would not guarantee. Each store has its own stream, so adding or reordering a store leaves the other stores' numbers alone. A date's numbers depend only on the seed and the date, so `run` and `backfill` write the same files.

The engine also writes `anomaly_log.csv`, the list of injected anomalies the ETL scores against.

## Consequences

- The platform's headline figures are reproducible: the same seed gives the same CSVs, and the checks in `scripts/acceptance.sh` rely on that.
- Detection can be scored against ground truth, which is the reason for the choice.
- The stage ids are part of the key. Changing one changes every number that stage produces, so they cannot be renumbered casually.
- The data is synthetic. Its patterns are the ones I wrote into the generator, so results on it say little about real stores.
- A new numpy or pandas major version can change output. The sim's own `requirements.txt` pins the library versions the canonical data was made with, and every image and workflow that runs the sim installs that file.
