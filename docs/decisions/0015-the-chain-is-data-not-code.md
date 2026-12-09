# 0015. The chain is data, not code

Status: accepted and implemented. The pins of the chain-aware release (sim 6cd5cab, ETL 2be6147, API d8f9a77, portal 1093137) carry it; the live database moves to the knot-shore chain as [0017](0017-switch-the-live-chain-through-a-rebuilt-branch.md) describes.

## Context

The simulator generated its stores from store profiles, but the eight stores of the Knot Shore reference data were a hand-written list in its code, and eight stores, their ids and the three profile names appeared as literals across the services. The platform worked for one chain by habit, not by design, and a chain that grows (stores opening over the years) could not be generated at all: the ETL's validation expected every store on every date.

## Decision

The chain is an input.

- A chain file (`chain.yaml`: chain id, seed, calendar window, profiles, and per store its profile, size, base revenue, open date, optional close date and region) is what the simulator reads, with `--chain` on every command. A store generates rows only from its open date to the day before its close date. A generator writes chains of any size from a profile mix.
- Names and places are a separate presentation file (`places.yaml`: names, streets without house numbers, subdivisions, cities), applied when the dimension files are written, so a rename cannot move a number.
- Two chains ship. `reference-8` is the original eight stores, the regression baseline: its daily files are byte-identical to before, and only `dim_stores` changed (the street lines lost their house numbers). `knot-shore` is the live chain: 20 stores on 2024-01-01, two openings a year to 2030.
- Detection thresholds are per profile or chain-wide ratios over each store's base revenue, so a new store has every band from its first day; each chain is judged by bands fitted on it (`config/chains/<chain>/` in the ETL), picked from the sim's manifest.
- Downstream, a store counts from its open date: the ETL validates rows against open dates, the marts count trade-area stores and averages per day over the stores trading, the API lists a store only once the data reaches its open date, and the portal renders a store that opened after its build on the first request.
- In this repository one setting, `KS_CHAIN`, chooses the chain: for the compose stack (default `reference-8`) and for the daily job (each GitHub environment's variable; `knot-shore` when unset). The job checks the database holds that chain before it generates anything. The pages it warms come from the API's store and department lists at run time.

## Consequences

- No service holds a store count, store id list or department id list. The platform's checks take their ids from the API's answers, and the acceptance run's canaries are per mode: the reference chain over its frozen window, and a short knot-shore window that crosses a store's opening.
- Each chain has its own canonical files and snapshots: the ETL commits reference-8's, the API bundles and the portal replays knot-shore's. `scripts/check_byte_identity.sh --rebuild` builds both and compares each with its own copy; the frozen-window check compares the stack's answers with the snapshot manifest of its chain.
- One database holds one chain. Store ids overlap between chains, so the ETL refuses a load of another chain than the database's runs recorded, and the job refuses one before generating; moving the live system to another chain means building that chain's history in another database ([0017](0017-switch-the-live-chain-through-a-rebuilt-branch.md)).
- The warm list grows with the chain (39 pages on the knot-shore frozen window, 49 with all 34 stores), so the job renders four pages at a time after the first.
