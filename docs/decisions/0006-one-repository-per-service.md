# 0006. One repository per service, joined by submodule pins

## Context

The platform is four services in different languages: two Python batch programs, a FastAPI service and a Next.js app. Each has its own dependencies, tests and release cadence, and the portal is also deployed on its own to Vercel.

## Decision

Each service is its own repository with its own CI, tests and README. This repository holds the compose file, the Dockerfiles in `docker/`, the acceptance and guard scripts, and four submodules under `services/` (`.gitmodules`). Each submodule is pinned to one commit, and the pin moves only when I commit a new one. A pin names the last commit of the service branch that was merged, not the merge commit on the service's `main`; that commit is reachable from `main` because service pull requests are merged with a merge commit. The `branch = main` setting in `.gitmodules` only tells `git submodule update --remote` where to look, and the pins are not moved that way.

A change that crosses a contract, such as the CSV layout between the simulator and the ETL or the canonical files between the ETL and the API, moves the pins together in one commit here.

## Consequences

- Each service can be cloned, tested and deployed alone, and the portal's repository is what Vercel builds.
- The pins record which versions work together, and `e2e-smoke` proves that combination runs.
- For a project this size, the cost is real. A contract change takes a pull request in each affected repository plus one here, and the Dockerfiles are kept apart from the code they build.
- A pin is only usable if its commit is reachable from a branch on the service's GitHub remote. A squash or rebase merge would leave the pinned commit on no branch, and a recursive clone would then fail. So service pull requests are merged with a merge commit, and the change here that moves a pin is pushed only after that merge.
- A single repository would have been simpler to work in. I chose the split because it mirrors how separately owned services are maintained, and I accept the overhead for that.
