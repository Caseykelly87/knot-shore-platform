#!/usr/bin/env python3
"""Helpers for the daily rehearsal's checks, standard library only.

The rehearsal loads a date again with one figure changed and expects the
API to notice that its marts are behind: the dashboard must answer from
the landing tables, with the new total, until the marts are built again.
When a store opens inside the rehearsal's dates, it must be absent from
the API and the portal before the load and present after it, and the
trade areas must count only the stores the API lists.

    rehearsal_figures.py bump --output DIR --date D --store N --amount 1000
        raise store N's (default: the lowest id) gross and net sales for
        date D in the sim output folder DIR
        (daily/YYYY/MM/DD/store_summary.csv) by AMOUNT dollars
    rehearsal_figures.py total --api-url URL
        print the dashboard's total sales and the source that answered
    rehearsal_figures.py require --api-url URL --total T --source S [--wait N]
        exit 1 unless the dashboard's total is T and it was served from S;
        with --wait, keep asking every few seconds while only the source is
        wrong (the API keeps a landing answer for a minute after a build)
    rehearsal_figures.py openings --output DIR --start D --end D
        print the ids of the stores whose open_date in the sim's
        dimensions/dim_stores.csv falls in D..D, space-separated
    rehearsal_figures.py trade-areas --api-url URL
        exit 1 unless the trade areas on /summary/dashboard count as many
        stores as /summary/stores lists
    rehearsal_figures.py chain --api-url URL --chain C
        exit 1 unless /health names chain C
    rehearsal_figures.py store --api-url URL --portal-url URL --store N
                         --expect absent|present [--through D]
        absent: N is not in /summary/stores, and /summary/stores/N and the
        portal's /stores/N answer 404; present: N is listed, both answer
        200, and the page was built from the database through D

The amount is added as an exact decimal, so 111015.28 + 1000 is 112015.28.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path

from check_mart_matches_landing import Fetch, _get, _http_get


def bump_store_net_sales(output: Path, day: str, store_id: int | None, amount: str) -> str:
    """Add ``amount`` to one store's gross and net sales on ``day`` (the
    lowest store id in the file when ``store_id`` is None); return the new
    net sales as text."""
    path = output / "daily" / day[:4] / day[5:7] / day[8:10] / "store_summary.csv"
    if not path.is_file():
        raise SystemExit(f"rehearsal_figures: no store_summary.csv for {day} under {output}")
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split(",")
    store_at, gross_at, net_at = (
        header.index(name) for name in ("store_id", "gross_sales_total", "net_sales_total")
    )
    if store_id is None:
        store_id = min(int(line.split(",")[store_at]) for line in lines[1:])
    new_net = ""
    for index, line in enumerate(lines[1:], start=1):
        cells = line.split(",")
        if cells[store_at] != str(store_id):
            continue
        for column in (gross_at, net_at):
            cells[column] = f"{Decimal(cells[column]) + Decimal(amount):.2f}"
        new_net = cells[net_at]
        lines[index] = ",".join(cells)
    if not new_net:
        raise SystemExit(f"rehearsal_figures: store {store_id} is not in {path}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return new_net


def dashboard(fetch: Fetch, base_url: str) -> tuple[str, str]:
    """The dashboard's total sales (as the API wrote it) and its served_from."""
    body, problem = _get(fetch, f"{base_url.rstrip('/')}/summary/dashboard")
    if problem:
        raise SystemExit(f"rehearsal_figures: {problem}")
    return str(body["totals"]["total_sales"]), str(body.get("served_from"))


def require(
    fetch: Fetch, base_url: str, total: str, source: str, wait: float = 0.0,
    interval: float = 5.0,
) -> list[str]:
    """Problems with the dashboard's total or source; empty when it is as
    expected. Waits only while the total is right and the source is not."""
    deadline = time.monotonic() + wait
    while True:
        seen_total, seen_source = dashboard(fetch, base_url)
        problems = []
        if Decimal(seen_total) != Decimal(total):
            problems.append(f"dashboard total is {seen_total}, expected {total}")
        if seen_source != source:
            problems.append(f"dashboard served_from is {seen_source!r}, expected {source!r}")
        waitable = len(problems) == 1 and "served_from" in problems[0]
        if not problems or not waitable or time.monotonic() + interval > deadline:
            return problems
        time.sleep(interval)


def openings(output: Path, start: str, end: str) -> list[int]:
    """Ids of the stores whose open_date is in ``start..end``, from the
    sim's dimension file, which lists every store of the chain."""
    path = output / "dimensions" / "dim_stores.csv"
    if not path.is_file():
        raise SystemExit(f"rehearsal_figures: no dimensions/dim_stores.csv under {output}")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    with path.open(newline="", encoding="utf-8") as handle:
        return sorted(
            int(row["store_id"]) for row in csv.DictReader(handle)
            if first <= date.fromisoformat(row["open_date"]) <= last
        )


def _listed(fetch: Fetch, base_url: str) -> tuple[list[int], str]:
    body, problem = _get(fetch, f"{base_url.rstrip('/')}/summary/stores")
    if problem:
        raise SystemExit(f"rehearsal_figures: {problem}")
    return sorted(int(s["store_id"]) for s in body["stores"]), str(body.get("served_from"))


def trade_areas(fetch: Fetch, base_url: str) -> tuple[str, list[str]]:
    """A line saying how many stores the API lists and the trade areas
    count, and the problems: the counts must be equal, so a store that has
    not opened is in neither."""
    listed, source = _listed(fetch, base_url)
    body, problem = _get(fetch, f"{base_url.rstrip('/')}/summary/dashboard")
    if problem:
        raise SystemExit(f"rehearsal_figures: {problem}")
    counted = sum(int(area["store_count"]) for area in body["trade_areas"])
    line = f"{len(listed)} stores listed, trade areas count {counted} (served from {source})"
    problems = [] if counted == len(listed) else [
        f"trade areas count {counted} stores, the API lists {len(listed)}"]
    return line, problems


def chain_problems(fetch: Fetch, base_url: str, chain: str) -> list[str]:
    body, problem = _get(fetch, f"{base_url.rstrip('/')}/health")
    if problem:
        return [problem]
    seen = (body.get("grocery_pipeline") or {}).get("chain_id")
    return [] if seen == chain else [f"/health chain_id is {seen!r}, expected {chain!r}"]


PageFetch = Callable[[str], tuple[int, str]]


def _page_get(url: str) -> tuple[int, str]:
    """(status, HTML) for a GET of a portal page; status 0 when nothing answered."""
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, ""
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, ""


FRESHNESS = re.compile(r'<[^>]*\sdata-source="[^"]*"[^>]*>')


def store_problems(fetch: Fetch, page: PageFetch, api_url: str, portal_url: str,
                   store_id: int, *, present: bool, through: str | None = None) -> list[str]:
    """What is wrong with store ``store_id`` in the API and on the portal,
    for a store that should be ``present`` (opened by the last loaded
    date) or absent (not open yet)."""
    problems: list[str] = []
    listed, _ = _listed(fetch, api_url)
    if (store_id in listed) is not present:
        problems.append(f"/summary/stores {'does not list' if present else 'lists'} "
                        f"store {store_id}")
    want = 200 if present else 404
    status, _ = fetch(f"{api_url.rstrip('/')}/summary/stores/{store_id}")
    if status != want:
        problems.append(f"/summary/stores/{store_id} answered {status}, expected {want}")
    status, html = page(f"{portal_url.rstrip('/')}/stores/{store_id}")
    if status != want:
        problems.append(f"portal /stores/{store_id} answered {status}, expected {want}")
    elif present:
        tag = FRESHNESS.search(html)
        attrs = dict(re.findall(r'(data-[a-z-]+)="([^"]*)"', tag.group(0))) if tag else {}
        if attrs.get("data-source") != "database" or attrs.get("data-through") != through:
            problems.append(
                f"portal /stores/{store_id} is not from the database through {through}: "
                f"data-source={attrs.get('data-source')!r} "
                f"data-through={attrs.get('data-through')!r}")
    return problems


def _report(problems: list[str]) -> int:
    for problem in problems:
        print(f"FAIL: {problem}", file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    bump = sub.add_parser("bump")
    bump.add_argument("--output", type=Path, required=True)
    bump.add_argument("--date", required=True)
    bump.add_argument("--store", type=int, help="default: the lowest store id in the file")
    bump.add_argument("--amount", required=True)
    total = sub.add_parser("total")
    total.add_argument("--api-url", required=True)
    need = sub.add_parser("require")
    need.add_argument("--api-url", required=True)
    need.add_argument("--total", required=True)
    need.add_argument("--source", required=True, choices=("mart", "landing"))
    need.add_argument("--wait", type=float, default=0.0)
    opened = sub.add_parser("openings")
    opened.add_argument("--output", type=Path, required=True)
    opened.add_argument("--start", required=True)
    opened.add_argument("--end", required=True)
    areas = sub.add_parser("trade-areas")
    areas.add_argument("--api-url", required=True)
    chain = sub.add_parser("chain")
    chain.add_argument("--api-url", required=True)
    chain.add_argument("--chain", required=True)
    store = sub.add_parser("store")
    store.add_argument("--api-url", required=True)
    store.add_argument("--portal-url", required=True)
    store.add_argument("--store", type=int, required=True)
    store.add_argument("--expect", required=True, choices=("absent", "present"))
    store.add_argument("--through")
    args = parser.parse_args(argv)
    if args.command == "openings":
        print(" ".join(map(str, openings(args.output, args.start, args.end))))
        return 0
    if args.command == "trade-areas":
        line, problems = trade_areas(_http_get, args.api_url)
        print(line)
        return _report(problems)
    if args.command == "chain":
        return _report(chain_problems(_http_get, args.api_url, args.chain))
    if args.command == "store":
        return _report(store_problems(
            _http_get, _page_get, args.api_url, args.portal_url, args.store,
            present=args.expect == "present", through=args.through))
    if args.command == "bump":
        print(bump_store_net_sales(args.output, args.date, args.store, args.amount))
    elif args.command == "total":
        seen: tuple[str, str] = dashboard(_http_get, args.api_url)
        print(seen[0])
    else:
        problems = require(_http_get, args.api_url, args.total, args.source, args.wait)
        for problem in problems:
            print(f"FAIL: {problem}", file=sys.stderr)
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
