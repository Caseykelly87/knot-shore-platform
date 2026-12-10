"""Properties of the daily workflow that an edit could lose without any
other check noticing."""

from __future__ import annotations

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
    assert text.count("KS_RUN_TRIGGER: ${{ steps.trigger.outputs.trigger }}") == 2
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
    assert "        timeout-minutes: 20\n" in revalidate
    assert "        timeout-minutes: 10\n" in verify
    assert 20 + 10 < job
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
