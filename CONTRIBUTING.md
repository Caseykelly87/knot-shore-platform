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

Merge the change in the service's repository first, with a merge commit, so
the branch's last commit stays reachable from its `main`. Then pin that
commit here (`git -C services/<name> checkout <commit>`) and commit the pin
alone. If the change alters the CSV layout between the simulator and the ETL,
or the canonical files or the database schema between the ETL and the API,
move those pins in one commit. The same goes for the API's `openapi.json`
and summary responses, which the portal copies (`openapi/` and
`fixtures/api-snapshots/`): move the API and portal pins together, and run
`bash scripts/check_byte_identity.sh`.

## Running the checks

From the repository root, with submodules checked out. A change to a pin or
to data needs `docker compose down -v` first so old volumes do not serve old
data.

```bash
python3 -m pip install -r requirements-dev.txt   # once, on Python 3.12
ruff check .
mypy
python3 -m pytest
python3 scripts/check_platform_readme.py
bash scripts/check_byte_identity.sh
# both chains' canonical files rebuilt from the pins (about two minutes)
SIM_PYTHON=<sim venv>/bin/python ETL_PYTHON=<etl venv>/bin/python bash scripts/check_byte_identity.sh --rebuild
python3 services/api/scripts/check_etl_contract.py services/etl
python3 scripts/check_schema_contract.py
bash scripts/acceptance.sh
bash scripts/acceptance.sh --chain knot-shore
```

The first three cover `scripts/` and its unit tests in `tests/`, with
the settings in `pyproject.toml`; the tests need no network or database.
The setup script's tests run it with bash: on Windows they use Git for
Windows' `usr\bin\bash.exe` (never System32's `bash.exe`) and skip, saying
where they looked, when there is none. They hand the script stand-ins for
curl, gcloud and cygpath through `KS_CURL_BIN`, `KS_GCLOUD_BIN` and
`KS_CYGPATH_BIN`, and give it a PATH with no curl or gcloud on it, so they
cannot reach GitHub or Google.
The last command needs Docker with Compose v2 and takes several minutes. It
removes this project's containers and volumes, the database volume included,
when it starts and when it finishes.

Never commit credentials. `.env` files are ignored; the live system's
settings are named in [docs/runbook.md](docs/runbook.md) and kept in GitHub
and the providers' consoles.

## Pull requests

Fill in the pull request template. Every pull request runs `ci`, which runs
each check workflow whose files changed (a documentation-only change runs
the README guard alone) and ends in the `gate` job. The gate fails when any
check it ran failed or was cancelled, and it is the one check to require
on `main`.
