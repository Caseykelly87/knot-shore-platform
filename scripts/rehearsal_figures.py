#!/usr/bin/env python3
"""Helpers for the daily rehearsal's late re-load check.

The rehearsal loads a date again with one figure changed and expects the
API to notice that its marts are behind: the dashboard must answer from
the landing tables, with the new total, until the marts are built again.
This file does the two small things that needs, standard library only:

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

The amount is added as an exact decimal, so 111015.28 + 1000 is 112015.28.
"""

from __future__ import annotations

import argparse
import sys
import time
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
    args = parser.parse_args(argv)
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
