# 0015. The chain is data, not code

Status: accepted. Not implemented; planned for a later release.

## Context

The simulator already generates its stores from store profiles and not from code written for one store. The eight stores of the Knot Shore reference data are one chain made from those profiles, a reference chain. Their names are display text. Today eight stores and ten departments still appear as literals in places, and the dashboard lists the three profile names in a fixed order, so the platform works for one chain only by habit, not by design.

## Decision

The chain will be an input.

- A chain definition (the number of stores, their profiles and the mix of them, regions, opening dates and the seed) is what the simulator reads. Stores are generated from profiles; the simulator emits ids and metrics only.
- Names and identity become a presentation layer, a separate file that maps store ids to names and gives the chain its name, applied at the edge. It defaults to the current Knot Shore names for the reference chain.
- The current eight stores become the reference chain definition. Whether it reproduces today's canonical files byte for byte depends on the random streams being keyed per store, which has to be verified; if they are not, the change is a documented re-baseline of the canonical files, not a silent one.
- The ETL's detection thresholds will be keyed by store profile, not by store id.

## Consequences

- Until this is built, nothing may add a new literal store count, store id list or department id list. The serving-marts release follows that: the portal's `generateStaticParams` and warm list come from a generated file derived from the snapshots of `/summary/stores` and `/summary/departments`, the API's tests take ids from the data, and `scripts/check_mart_matches_landing.py` takes its store and department ids from the API's answers.
- What still pins this chain here: `scripts/daily_job.py` keeps a copy of the portal's 23 warmed paths (the README guard holds it equal to the portal's generated list, so a changed chain fails the guard until the copy is regenerated), `scripts/acceptance.sh` holds canary values for the frozen window, and the compose stack's frozen window and rehearsal dates are literals.
- The reference chain's canonical files stay the regression baseline until the change that moves them. A second, larger demo chain, sized for the free tiers, is what will show the platform is not shaped around eight stores.
