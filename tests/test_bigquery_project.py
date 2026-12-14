"""Properties of the dbt project in bigquery/ that keep it inside the free
tier and keyless, checked as text so they run without dbt installed."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent / "bigquery"


def targets() -> dict[str, str]:
    """Each target in profiles.yml, by name, as the text of its block."""
    text = (PROJECT / "profiles.yml").read_text(encoding="utf-8")
    outputs = text.split("\n  outputs:\n", 1)[1]
    found: dict[str, str] = {}
    for block in re.split(r"\n(?=    \w+:\n)", "\n" + outputs):
        match = re.match(r"\s*(\w+):\n", block)
        if match:
            found[match[1]] = block
    return found


def test_every_bigquery_target_caps_the_bytes_a_query_may_bill() -> None:
    """dbt-bigquery sets maximum_bytes_billed on every query job it sends
    when the profile gives a positive value; 0 or no value means no cap.
    A query over the cap fails before it runs and costs nothing."""
    found = targets()
    bigquery = {name: block for name, block in found.items() if "type: bigquery" in block}
    assert set(bigquery) == {"prod", "adhoc"}
    for name, block in bigquery.items():
        match = re.search(r"\n\s+maximum_bytes_billed: (\d+)\n", block + "\n")
        assert match, f"{name} has no maximum_bytes_billed"
        assert 0 < int(match[1]) <= 1_000_000_000, name


def test_bigquery_targets_use_the_keyless_sign_in() -> None:
    for name, block in targets().items():
        if "type: bigquery" in block:
            assert "method: oauth" in block, name
            assert "keyfile" not in block, name


def test_the_ci_target_is_duckdb() -> None:
    assert "type: duckdb" in targets()["ci"]


def test_every_model_is_a_table_rebuilt_whole() -> None:
    """No incremental models: a nightly rebuild has no state to repair."""
    assert "+materialized: table" in (PROJECT / "dbt_project.yml").read_text(encoding="utf-8")
    for model in (PROJECT / "models").rglob("*.sql"):
        assert "materialized" not in model.read_text(encoding="utf-8"), model.name
