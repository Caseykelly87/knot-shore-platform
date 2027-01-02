"""Properties of the daily workflow that an edit could lose without any
other check noticing."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def daily() -> str:
    return (WORKFLOWS / "daily-pipeline.yml").read_text(encoding="utf-8")


def test_the_daily_workflow_builds_the_marts_incrementally_under_the_run_lock() -> None:
    """The dbt step builds only what a load changed. A --full-refresh in the
    daily job would rebuild every mart from the whole history each run, which
    is what the incremental models exist to avoid; it is a manual repair.
    It builds through build-marts, which holds the ETL's run lock."""
    lines = daily().splitlines()
    builds = [line for line in lines if "daily_job.py build-marts" in line]
    assert builds, "the daily workflow does not build the marts with build-marts"
    assert all("full-refresh" not in line for line in builds)
    assert not [line for line in lines
                if "run_dbt.py" in line and not line.lstrip().startswith("#")]


def test_every_run_names_its_trigger_and_hands_it_to_the_load() -> None:
    text = daily()
    assert "      trigger:\n" in text and "        default: manual\n" in text
    assert 'daily_job.py trigger --event "$EVENT" --requested "$REQUESTED"' in text
    assert "EVENT: ${{ github.event_name }}" in text
    # The load, the quiet check, the macro check and the failure record.
    assert text.count("KS_RUN_TRIGGER: ${{ steps.trigger.outputs.trigger }}") == 4
    loads = [line for line in text.splitlines()
             if "daily_job.py load " in line or "daily_job.py replace " in line]
    assert len(loads) == 2
    assert all(line.endswith('--trigger "$KS_RUN_TRIGGER"') for line in loads)


def test_the_summary_shows_the_trigger_and_the_revalidation() -> None:
    text = daily()
    assert "RUN_TRIGGER: ${{ steps.status.outputs.run_trigger }}" in text
    assert "RECLEARS: ${{ steps.revalidate.outputs.revalidate_reclears }}" in text
    assert "RETRIES: ${{ steps.revalidate.outputs.revalidate_retries }}" in text
    assert "FELL_BACK: ${{ steps.revalidate.outputs.revalidate_fallback_pages }}" in text
    assert '"| Trigger |' in text and '"| Portal revalidation |' in text


def test_no_workflow_runs_a_full_refresh() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        commands = [
            line for line in path.read_text(encoding="utf-8").splitlines()
            if "--full-refresh" in line and not line.lstrip().startswith("#")
        ]
        assert commands == [], f"{path.name}: {commands}"


def step_block(text: str, name: str) -> str:
    start = text.index(f"- name: {name}")
    end = text.find("\n      - name:", start + 1)
    return text[start:end if end != -1 else len(text)]


def test_the_page_steps_have_their_own_time_limits_within_the_jobs() -> None:
    """A portal that times out page after page must fail the revalidation
    step with its own message, not use up the job's limit."""
    text = daily()
    job = int(text.split("    timeout-minutes: ", 1)[1].split()[0])
    revalidate = step_block(text, "Revalidate the portal and warm its pages")
    verify = step_block(text, "Check that the API and the portal show the new data")
    assert "        timeout-minutes: 30\n" in revalidate
    assert "        timeout-minutes: 10\n" in verify
    assert 30 + 10 < job
    assert "REVALIDATE_OUTCOME: ${{ steps.revalidate.outcome }}" in text


def test_the_chain_comes_from_the_environment_and_is_checked_before_generating() -> None:
    text = daily()
    assert "      KS_CHAIN: ${{ vars.KS_CHAIN || 'knot-shore' }}\n" in text
    chain = step_block(text, "Check the database holds the chain")
    assert 'daily_job.py chain-check' in chain
    assert text.index("- name: Check the database holds the chain") < text.index(
        "- name: Generate the dates with the sim")
    assert "--rules-path" not in text


def test_the_warm_list_comes_from_the_api_and_the_summary_counts_it() -> None:
    text = daily()
    revalidate = step_block(text, "Revalidate the portal and warm its pages")
    assert '--api-url "$API_BASE_URL"' in revalidate
    assert "API_BASE_URL: ${{ vars.API_BASE_URL }}" in revalidate
    assert "PAGES: ${{ steps.revalidate.outputs.revalidate_pages }}" in text
    assert '"| Chain | KS_CHAIN ${KS_CHAIN}; database holds' in text


def test_the_macro_check_is_told_what_started_the_run() -> None:
    """Without the trigger the check can only count every run, and a
    backup run that succeeds hides a refresh that fails each morning."""
    text = daily()
    check = step_block(text, "Check the macro refresh")
    assert "KS_RUN_TRIGGER: ${{ steps.trigger.outputs.trigger }}" in check
    summary = step_block(text, "Write the job summary")
    assert ("MACRO_TRIGGER_STREAK: "
            "${{ steps.macro.outputs.macro_failures_in_a_row_for_trigger }}") in summary
    assert "for this trigger: $MACRO_TRIGGER_STREAK" in summary


def test_a_cutover_run_loads_and_builds_but_touches_nothing_live() -> None:
    text = daily()
    assert "    environment: ${{ inputs.target || 'production' }}\n" in text
    assert "          - production\n          - cutover\n" in text
    for name in ("Wake the API", "Revalidate the portal and warm its pages",
                 "Check that the API and the portal show the new data",
                 "Check the macro refresh"):
        assert "&& env.TARGET == 'production'" in step_block(text, name), name
    load = step_block(text, "Load the grocery data and refresh the macro series")
    assert '[ "$TARGET" = production ] || macro=()' in load


def test_ci_runs_both_acceptance_modes_and_rebuilds_the_canonical_files() -> None:
    e2e = (WORKFLOWS / "e2e-smoke.yml").read_text(encoding="utf-8")
    assert "run: bash scripts/acceptance.sh\n" in e2e
    assert "run: bash scripts/acceptance.sh --chain knot-shore" in e2e
    identity = (WORKFLOWS / "byte-identity.yml").read_text(encoding="utf-8")
    assert "run: bash scripts/check_byte_identity.sh --rebuild" in identity


def test_the_scripts_workflow_runs_when_any_workflow_changes() -> None:
    """This file's tests guard the other workflows, so a change to any of
    them must run it: on a push by its own filter, on a pull request by
    the changes job in ci.yml."""
    text = (WORKFLOWS / "scripts.yml").read_text(encoding="utf-8")
    assert text.count('      - ".github/workflows/*.yml"\n') == 1
    assert '".github/workflows/scripts.yml"' not in text
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "| .github/pip-audit-allowlist.txt | .github/workflows/*.yml) scripts=true ;;" in ci


def test_the_scripts_tests_also_run_on_windows_with_git_bash() -> None:
    text = (WORKFLOWS / "scripts.yml").read_text(encoding="utf-8")
    windows = text[text.index("  windows-tests:"):]
    assert "runs-on: windows-latest" in windows
    assert "python -m pytest -q -rs" in windows
    assert 'grep -q "no usable bash"' in windows


def test_one_backup_cron_and_one_sim_process() -> None:
    text = daily()
    assert [line.strip() for line in text.splitlines()
            if line.strip().startswith("- cron:")] == ['- cron: "23 11 * * *"']
    generate = step_block(text, "Generate the dates with the sim")
    # Every run generates: with nothing to load, the sim's dimension
    # files only, from which the load refreshes the store dimension.
    assert "        if:" not in generate
    assert '[ "$DAYS" != 0 ] || dates=()' in generate


def test_a_quiet_scheduled_run_skips_only_the_build_and_the_warm_up() -> None:
    text = daily()
    quiet = step_block(text, "Decide whether the build and the warm-up can be skipped")
    assert "daily_job.py quiet-check" in quiet and "&& env.TARGET == 'production'" in quiet
    # This run's own row, so the check can look at the run before it.
    assert '--run-id "$JOB_RUN_ID"' in quiet
    assert "JOB_RUN_ID: ${{ steps.status.outputs.run_id }}" in quiet
    skip = "steps.quiet.outputs.skip_build != 'true'"
    assert skip in step_block(text, "Build the dbt marts")
    assert skip in step_block(text, "Revalidate the portal and warm its pages")
    assert skip not in step_block(text, "Check that the API and the portal show the new data")
    assert text.index("- name: Read the run's outcome") < text.index(
        "- name: Decide whether the build and the warm-up can be skipped") < text.index(
        "- name: Build the dbt marts")


def test_the_demo_purge_runs_after_the_build_and_cannot_fail_the_run() -> None:
    """Expired triage demos are purged after the dbt build, on production
    only, with the Clerk key from its own secret; a failure of the step
    is shown but never fails the run (decision 0019)."""
    text = daily()
    purge = step_block(text, "Purge expired triage demos")
    assert "daily_job.py purge-demos" in purge
    assert "        continue-on-error: true\n" in purge
    assert "        if: env.TARGET == 'production'\n" in purge
    assert "CLERK_SECRET_KEY: ${{ secrets.CLERK_SECRET_KEY }}" in purge
    assert "DATABASE_URL: ${{ secrets.DATABASE_URL_DIRECT }}" in purge
    assert text.index("- name: Build the dbt marts") < text.index(
        "- name: Purge expired triage demos") < text.index("- name: Wake the API")
    # The key reaches this step and no other.
    assert text.count("secrets.CLERK_SECRET_KEY") == 1
    assert "PURGE_OUTCOME: ${{ steps.purge.outcome }}" in text
    assert '"| Expired triage demos |' in text

def test_the_environments_come_from_a_cache_keyed_on_what_they_install() -> None:
    text = daily()
    cache = step_block(text, "Restore the sim, ETL and dbt environments")
    for name in ("services/sim-engine/requirements.txt",
                 "services/sim-engine/pyproject.toml", "services/etl/requirements.txt",
                 "services/etl/requirements-warehouse.txt",
                 "steps.python.outputs.python-version"):
        assert name in cache, name
    install = step_block(text, "Install the sim, the ETL and dbt")
    assert 'if [ "$RESTORED" = true ]' in install


def test_a_failed_run_opens_or_updates_an_issue() -> None:
    text = daily()
    alert = text[text.index("\n  alert:\n"):]
    assert "    needs: load\n" in alert
    assert "needs.load.result == 'failure' || needs.load.result == 'cancelled'" in alert
    assert "      issues: write\n" in alert
    assert "gh issue create" in alert and "gh issue comment" in alert


def test_the_knot_shore_acceptance_has_node_and_pnpm_for_the_portal_test() -> None:
    e2e = (WORKFLOWS / "e2e-smoke.yml").read_text(encoding="utf-8")
    assert e2e.index("uses: pnpm/action-setup") < e2e.index(
        "run: bash scripts/acceptance.sh --chain knot-shore")
    assert "node-version: 22" in e2e


def test_every_workflow_has_a_read_only_default_token_and_pinned_actions() -> None:
    """Each workflow sets its token's default permissions, and every action
    is pinned to a full commit hash, so a moved tag cannot change what runs
    beside the database URL or the dispatch token. A workflow this
    repository calls is named by its path in the same commit."""
    pinned = re.compile(r"^\s*(?:- )?uses: (?:[\w.-]+/[\w.-]+@[0-9a-f]{40} # v[\d.]+"
                        r"|\./\.github/workflows/[\w-]+\.yml)$")
    for path in sorted(WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert "\npermissions:\n  contents: read\n" in text, path.name
        uses = [line for line in text.splitlines() if "uses:" in line]
        assert uses, path.name
        for line in uses:
            assert pinned.match(line), f"{path.name}: {line.strip()}"


def export_job() -> str:
    text = daily()
    return text[text.index("\n  export:\n"):text.index("\n  alert:\n")]


def test_the_bigquery_export_cannot_fail_or_hold_up_the_daily_run() -> None:
    """The export runs only after a successful production load, never fails
    the run, and the alert job does not wait for it (decision 0018)."""
    job = export_job()
    assert "    name: Export to BigQuery\n" in job
    assert "    needs: load\n" in job and "    continue-on-error: true\n" in job
    assert ("if: needs.load.result == 'success' && vars.BQ_EXPORT_ENABLED == 'true' "
            "&& (inputs.target || 'production') == 'production'") in job
    alert = daily()[daily().index("\n  alert:\n"):]
    assert "export" not in alert.split("    steps:")[0]


def test_only_the_export_job_may_ask_for_a_google_token() -> None:
    text = daily()
    assert text.count("id-token: write") == 1
    assert "      id-token: write\n" in export_job()
    assert "credentials_json" not in text


def test_the_export_installs_only_hashed_pins_and_builds_only_after_a_clean_copy() -> None:
    job = export_job()
    assert "--require-hashes -r requirements-bigquery.txt" in job
    assert "hashFiles('requirements-bigquery.txt')" in job
    build = step_block(job, "Build the same-store sales models")
    assert "if: steps.export.outcome == 'success'" in build
    assert "--target prod" in build


def test_three_failed_exports_in_a_row_open_an_issue_and_a_success_closes_it() -> None:
    job = export_job()
    streak = step_block(job, "Count failed exports in a row")
    assert "if: always()" in streak and "OUTCOME: ${{ job.status }}" in streak
    issue = step_block(job, "Open, update or close the export issue")
    assert 'title="BigQuery export failing"' in issue
    assert "gh issue close" in issue and "gh issue create" in issue


def test_the_export_job_name_matches_what_the_streak_looks_for() -> None:
    import export_bigquery

    assert f"    name: {export_bigquery.EXPORT_JOB_NAME}\n" in export_job()
    assert export_bigquery.ISSUE_AT == 3


def mask_scripts() -> list[tuple[str, str]]:
    """Each workflow script that masks the parts of a database URL, as
    (environment variable it reads, the script)."""
    found = []
    heredoc = re.compile(r"python3 - <<'PY'\n(.*?)\n *PY\n", re.DOTALL)
    for path in sorted(WORKFLOWS.glob("*.yml")):
        for block in heredoc.findall(path.read_text(encoding="utf-8")):
            if "::add-mask::" in block:
                script = textwrap.dedent(block)
                variable = re.search(r'os\.environ\["(\w+)"\]', script)
                assert variable, script
                found.append((variable.group(1), script))
    return found


def masked(script: str, variable: str, url: str) -> set[str]:
    result = subprocess.run(
        [sys.executable, "-c", script], env={**os.environ, variable: url},
        capture_output=True, text=True, check=True,
    )
    return {line.removeprefix("::add-mask::") for line in result.stdout.splitlines()}


def test_both_database_urls_are_masked_in_parts() -> None:
    """The daily workflow masks both URLs; the redetect workflow masks the
    one it uses."""
    assert [variable for variable, _ in mask_scripts()] == [
        "DATABASE_URL_DIRECT", "DATABASE_URL_EXPORT", "DATABASE_URL_DIRECT",
    ]


def test_a_short_password_is_masked_whatever_its_length() -> None:
    for variable, script in mask_scripts():
        values = masked(script, variable, "postgresql://ks:abc@db.example.net/knot_shore")
        assert "abc" in values, variable
        assert {"db.example.net", "knot_shore"} <= values, variable


def test_an_encoded_short_password_is_masked_in_both_spellings() -> None:
    for variable, script in mask_scripts():
        values = masked(script, variable, "postgresql://reader:a%2Fb@db.example.net/knot_shore")
        assert {"a%2Fb", "a/b", "reader"} <= values, variable


def test_other_parts_of_three_characters_or_fewer_stay_unmasked() -> None:
    """Masking a part as short as "ks" would hide every "ks" in the log;
    only the password is masked at any length."""
    for variable, script in mask_scripts():
        values = masked(script, variable, "postgresql://ks:longer-password@db/ks")
        assert values == {"longer-password"}, variable


def redetect_workflow() -> str:
    return (WORKFLOWS / "redetect.yml").read_text(encoding="utf-8")


def test_the_redetect_runs_only_by_hand_on_main_against_production() -> None:
    """A redetect rewrites live flags, so it starts only from a dispatch,
    only on main, with the production environment's direct URL."""
    text = redetect_workflow()
    triggers = text[text.index("\non:\n"):text.index("\npermissions:\n")]
    assert "  workflow_dispatch:\n" in triggers
    assert "schedule" not in triggers and "push" not in triggers
    assert "if: vars.LIVE_PIPELINE_ENABLED == 'true' && github.ref == 'refs/heads/main'" in text
    assert "    environment: production\n" in text
    assert "DATABASE_URL: ${{ secrets.DATABASE_URL_DIRECT }}" in text
    assert "secrets.DATABASE_URL\n" not in text and "DATABASE_URL_EXPORT" not in text


def test_a_redetect_is_a_dry_run_unless_unticked() -> None:
    text = redetect_workflow()
    dry_run = text[text.index("      dry_run:\n"):text.index("\npermissions:\n")]
    assert "        default: true\n" in dry_run and "        type: boolean\n" in dry_run
    step = step_block(text, "Detect the range again")
    assert '[ "$DRY_RUN" != true ] || args+=(--dry-run)' in step
    assert 'daily_job.py redetect "${args[@]}"' in step


def test_a_redetect_waits_for_the_daily_run_and_the_daily_run_for_it() -> None:
    """The same concurrency group, never cancelled, so a redetect and a
    daily load never run at once; the ETL's run lock covers loads started
    anywhere else."""
    for text in (daily(), redetect_workflow()):
        assert "\nconcurrency:\n  group: daily-pipeline\n  cancel-in-progress: false\n" in text


def test_only_a_kept_redetect_dispatches_the_daily_run() -> None:
    """A kept change is followed by the mart rebuild, the page refresh and
    the export, which the daily workflow does; a dry run dispatches
    nothing. Only this job's token may dispatch, and only workflows."""
    text = redetect_workflow()
    step = step_block(text, "Dispatch the daily workflow to rebuild, refresh and export")
    assert "if: steps.redetect.outputs.dry_run == 'false'" in step
    assert "gh workflow run daily-pipeline.yml" in step and "-f trigger=manual" in step
    assert "-f target=production" in step
    assert text.count("actions: write") == 1
    assert "      actions: write\n" in text
    assert "contents: write" not in text
