#!/usr/bin/env python3
"""Check that the dbt marts give the figures the landing tables give.

The API serves each /summary/* answer from a dbt mart when the mart is
current and computes the same figures from the landing tables when it is
not. Which path answers is not something a request can choose, so the
stack runs two instances of the same API image: one connected as the
read-only role, which can read the marts, and one connected as a role
that cannot (it has the grants on the landing tables and none on the
marts schema, so the API falls back to the landing tables on every
request). This script asks both for every summary request and compares
the payloads, which is the API's own three-way parity test run against
the stack's real database and a real dbt build.

What it checks:

1. /health on the mart instance says ``grocery_pipeline.served_from`` is
   ``mart`` and every mart is readable and current; on the landing
   instance it says ``landing``. A comparison between two instances that
   both read the marts would prove nothing, so this comes first.
2. Both instances report the expected data-through date (``--through``).
3. For /summary/dashboard, /summary/stores and each store in it,
   /summary/departments and each department in it, and four
   /summary/exceptions requests whose dates come from the data: the mart
   instance reports ``served_from: mart``, the landing instance reports
   ``landing``, and the rest of the two payloads is equal, the freshness
   block included. Only the time the answer was made (``as_of``) may
   differ.

``--expect-source landing`` is for the state between a load and the dbt
build that follows it: the API sees that the marts are behind the
landing tables and both instances must answer from landing, with equal
figures. Standard library only. Exits 0 when everything holds, 1 with
the first problems on stderr otherwise.

    python scripts/check_mart_matches_landing.py \\
        --mart-url http://api:8000 --landing-url http://api-landing:8000 \\
        --through 2026-01-03
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

Fetch = Callable[[str], tuple[int, Any]]

ATTEMPTS = 3
RETRY_STATUSES = (0, 502, 503, 504)
WAIT_SECONDS = 2.0
TIMEOUT_SECONDS = 60
# The time an answer was made differs between any two requests.
IGNORED = ("freshness.as_of",)


def _http_get(url: str) -> tuple[int, Any]:
    """(status, parsed JSON) for a GET; status 0 when nothing answered."""
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return 0, None


def _get(fetch: Fetch, url: str) -> tuple[Any, str | None]:
    """The JSON at ``url`` and no problem, or None and what went wrong."""
    status = 0
    for attempt in range(ATTEMPTS):
        status, body = fetch(url)
        if status == 200:
            return body, None
        if status not in RETRY_STATUSES:
            break
        if attempt + 1 < ATTEMPTS:
            time.sleep(WAIT_SECONDS)
    reason = f"status {status}" if status else "no answer"
    return None, f"{url}: {reason}"


def _strip(body: Any) -> Any:
    """The body without ``served_from`` and the ignored fields."""
    if not isinstance(body, dict):
        return body
    stripped = {k: v for k, v in body.items() if k != "served_from"}
    for dotted in IGNORED:
        head, _, tail = dotted.partition(".")
        if isinstance(stripped.get(head), dict):
            stripped[head] = {k: v for k, v in stripped[head].items() if k != tail}
    return stripped


def first_difference(left: Any, right: Any, path: str = "") -> str | None:
    """Where two JSON values first differ, as ``path: left != right``."""
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            here = f"{path}.{key}" if path else key
            if key not in left or key not in right:
                side = "mart" if key in left else "landing"
                return f"{here}: only the {side} answer has it"
            found = first_difference(left[key], right[key], here)
            if found:
                return found
        return None
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return f"{path}: {len(left)} items != {len(right)} items"
        for index, (a, b) in enumerate(zip(left, right, strict=True)):
            found = first_difference(a, b, f"{path}[{index}]")
            if found:
                return found
        return None
    if left != right or type(left) is not type(right):
        return f"{path}: {left!r} != {right!r}"
    return None


def _exception_requests(window: Any) -> list[str]:
    """Four /summary/exceptions requests; the date ranges come from the
    window the API reports for its flags."""
    requests = ["/summary/exceptions", "/summary/exceptions?limit=5&offset=2"]
    if isinstance(window, dict) and window.get("start") and window.get("end"):
        first = date.fromisoformat(window["start"])
        last = date.fromisoformat(window["end"])
        recent = max(first, last - timedelta(days=13))
        early = min(last, first + timedelta(days=27))
        requests.append(f"/summary/exceptions?start_date={recent}&end_date={last}")
        requests.append(
            f"/summary/exceptions?start_date={first}&end_date={early}&limit=3"
        )
    return requests


def _health_problems(
    fetch: Fetch, base: str, role: str, expect_source: str, through: str | None,
    require_current_marts: bool,
) -> list[str]:
    body, problem = _get(fetch, f"{base}/health")
    if problem:
        return [problem]
    pipeline = body.get("grocery_pipeline", {}) if isinstance(body, dict) else {}
    problems = []
    if pipeline.get("mode") != "database":
        problems.append(
            f"{role} API /health: mode is {pipeline.get('mode')!r}, expected 'database'"
        )
    if pipeline.get("served_from") != expect_source:
        problems.append(
            f"{role} API /health: served_from is {pipeline.get('served_from')!r}, "
            f"expected {expect_source!r}"
        )
    if require_current_marts:
        for name, state in sorted((pipeline.get("marts") or {}).items()):
            if not (state.get("readable") and state.get("current")):
                problems.append(
                    f"{role} API /health: mart {name} is not readable and current: {state}"
                )
    if through is not None and pipeline.get("data_through") != through:
        problems.append(
            f"{role} API /health: data_through is {pipeline.get('data_through')!r}, "
            f"expected {through}"
        )
    return problems


def check(
    fetch: Fetch, mart_url: str, landing_url: str, through: str | None = None,
    expect_source: str = "mart", label: str | None = None,
) -> tuple[list[str], list[str]]:
    """Run every comparison; return (problems, lines to print)."""
    mart, landing = mart_url.rstrip("/"), landing_url.rstrip("/")
    problems = _health_problems(
        fetch, mart, "mart", expect_source, through, expect_source == "mart"
    ) + _health_problems(fetch, landing, "landing", "landing", through, False)
    if through is not None:
        for role, base in (("mart", mart), ("landing", landing)):
            body, problem = _get(fetch, f"{base}/freshness")
            if problem:
                problems.append(problem)
            elif body.get("data_through") != through:
                problems.append(
                    f"{role} API /freshness: data_through is {body.get('data_through')!r}, "
                    f"expected {through}"
                )
    if problems:
        # Comparing answers is meaningless if the two instances are not
        # reading what they should.
        return problems, []

    lines: list[str] = []
    compared = 0

    def compare(request: str) -> Any:
        nonlocal compared
        left, problem = _get(fetch, mart + request)
        right, other = _get(fetch, landing + request)
        found = [p for p in (problem, other) if p]
        if found:
            problems.extend(found)
            return left
        for role, body, want in (("mart", left, expect_source), ("landing", right, "landing")):
            if body.get("served_from") != want:
                problems.append(
                    f"{request}: the {role} API answered served_from "
                    f"{body.get('served_from')!r}, expected {want!r}"
                )
        difference = first_difference(_strip(left), _strip(right))
        compared += 1
        if difference:
            problems.append(f"{request}: mart and landing differ at {difference}")
        else:
            lines.append(f"  ok  {request}")
        return left

    compare("/summary/dashboard")
    stores = compare("/summary/stores")
    for entry in (stores or {}).get("stores", []):
        compare(f"/summary/stores/{entry['store_id']}")
    departments = compare("/summary/departments")
    for entry in (departments or {}).get("departments", []):
        compare(f"/summary/departments/{entry['department_id']}")
    exceptions = compare("/summary/exceptions")
    for request in _exception_requests((exceptions or {}).get("window"))[1:]:
        compare(request)

    if problems:
        return problems, lines
    prefix = f"mart check [{label}]" if label else "mart check"
    if expect_source == "mart":
        result = f"mart equals landing for {compared} requests"
    else:
        result = f"both paths answer from landing and agree for {compared} requests"
    lines.append(f"{prefix}: {result}" + (f" through {through}" if through else ""))
    return problems, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mart-url", required=True, help="the API that can read the marts")
    parser.add_argument("--landing-url", required=True, help="the API that cannot")
    parser.add_argument("--through", help="the data-through date both must report, YYYY-MM-DD")
    parser.add_argument(
        "--expect-source", choices=("mart", "landing"), default="mart",
        help="what the mart instance must answer from (landing: marts behind the landing tables)",
    )
    parser.add_argument("--label", help="names the state in the final line")
    args = parser.parse_args(argv)
    problems, lines = check(
        _http_get, args.mart_url, args.landing_url, args.through, args.expect_source, args.label,
    )
    for line in lines:
        print(line)
    for problem in problems:
        print(f"FAIL: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
