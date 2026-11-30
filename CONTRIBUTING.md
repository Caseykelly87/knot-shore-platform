# Contributing

This repository holds the compose stack, the Dockerfiles, the check scripts
and the submodule pins. The service code lives in the four repositories
listed in the README; changes to a service belong in that service's
repository.

## Branches

Branch from `main` and name the branch for the work, with a type prefix:
`feat/`, `fix/`, `docs/`, `chore/`, `ci/` or `test/`, for example
`docs/decision-records` or `fix/portal-healthcheck`.

## Commits

Use the conventional format `type(scope): subject`, for example
`fix(compose): wait for the API healthcheck before starting the portal`.
Write the subject in the imperative, keep it short, and use the body to say
why when the reason is not obvious. Keep each commit to one logical change.

## Moving a submodule pin

Merge the change in the service's repository first, with a merge that keeps
the commit on its `main` branch. Then move the pin here and commit it alone.
If the change alters the CSV layout between the simulator and the ETL, or the
canonical files between the ETL and the API, move those pins in one commit.

## Running the checks

From the repository root, with submodules checked out. A change to a pin or
to data needs `docker compose down -v` first so old volumes do not serve old
data.

```bash
python3 scripts/check_platform_readme.py
bash scripts/check_byte_identity.sh
python3 services/api/scripts/check_etl_contract.py services/etl
bash scripts/acceptance.sh
```

The last command needs Docker with Compose v2 and takes several minutes. It
removes this project's containers and volumes when it starts and when it
finishes.

## Pull requests

Fill in the pull request template. The workflows in `.github/workflows` must
pass before a merge. Documentation-only changes run the README guard alone.
