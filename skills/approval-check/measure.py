#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = []
# ///
"""How often does Jev agree with asks that were judged by hand? Run it after a change to a question, a line or Jev.

    measure.py CASES --readings FILE

CASES has one JSON object per line: `id`, `expected` ("needed", "not_needed", or anything else for a card that asked
for no yes), `ask`, `owner_said` (a list) and `rules` (a list of `id` and `text`), all as they stood when the ask went
up. Such cases are private, so none are in this repository; before a run, take out keys and whatever the owner would
not hand to an outside model. Jev's numbers are kept in FILE and not asked for twice, so other lines and another
`judge` can be tried on them for nothing. After a change to a question, start a new FILE.
"""

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import approval_check as check
from approval_check import Json

LINES = (0.50, 0.70, 0.80, 0.90, 0.95, 0.98)
AT_ONCE = 4


def read_lines(path: Path) -> list[Json]:
    return (
        [json.loads(line) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def rules_of(case: Json) -> list[check.Rule]:
    return [check.Rule(r["id"], r["text"]) for r in case["rules"]]


def ask_jev(cases: list[Json], readings: Path) -> dict[str, Json]:
    """Jev's numbers by case id. Each is written down as it comes, so a stopped run goes on where it was."""
    known = {r["id"]: r["got"] for r in read_lines(readings)}
    url, token = check.cockpit()
    spent: list[float] = []

    def one(case: Json) -> tuple[str, Json | str]:
        said = "\n".join(case["owner_said"])
        if check.holds_a_secret([case["ask"], said]):
            return case["id"], "seems to hold a key"
        if len(case["ask"]) > check.MAX_ASK:
            return case["id"], "too long"
        try:
            jev = check.through_cockpit(url, token, about=case["id"][:120], spent=spent)
            return case["id"], check.read_jev(case["ask"], rules_of(case), said, jev)
        except check.NoAnswer as no:
            return case["id"], str(no)

    with ThreadPoolExecutor(AT_ONCE) as pool, readings.open("a") as out:
        for case_id, got in pool.map(one, [c for c in cases if c["id"] not in known]):
            if isinstance(got, str):
                print(f"no answer: {case_id}: {got}", file=sys.stderr)
                continue
            known[case_id] = got
            out.write(json.dumps({"id": case_id, "got": got}) + "\n")
            out.flush()
    print(f"{len(spent)} requests, ${sum(spent):.4f}")
    return known


def table(cases: list[Json], known: dict[str, Json]) -> str:
    """Per line and per judged group, how many asks got each answer. A case without numbers counts as unsure."""
    out = [f"{'sure':>5} {'judged':<11}{'needed':>8}{'not needed':>12}{'unsure':>8}"]
    for sure in LINES:
        for group in ("needed", "not_needed", "other"):
            count: Counter[str] = Counter()
            for case in cases:
                if (
                    case["expected"]
                    if case["expected"] in ("needed", "not_needed")
                    else "other"
                ) != group:
                    continue
                got = known.get(case["id"])
                count[
                    check.judge(rules_of(case), got, sure)["answer"]
                    if got
                    else check.UNSURE
                ] += 1
            row = "".join(
                f"{count[a]:>{w}}"
                for a, w in (
                    (check.NEEDED, 8),
                    (check.NOT_NEEDED, 12),
                    (check.UNSURE, 8),
                )
            )
            out.append(f"{sure:>5.2f} {group:<11}{row}")
    return "\n".join(out)


def misses(cases: list[Json], known: dict[str, Json], sure: float) -> list[Json]:
    """The answers that matter most: "not needed" where a yes was needed."""
    found = []
    for case in cases:
        if case["expected"] == "needed" and case["id"] in known:
            answer = check.judge(rules_of(case), known[case["id"]], sure)
            if answer["answer"] == check.NOT_NEEDED:
                found.append({"id": case["id"], **answer})
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Measure Jev on asks judged by hand.")
    parser.add_argument("cases", type=Path)
    parser.add_argument("--readings", required=True, type=Path)
    args = parser.parse_args()
    cases = read_lines(args.cases)
    known = ask_jev(cases, args.readings)
    print(table(cases, known))
    print(f'\n"not needed" where a yes was needed, at {check.SURE}:')
    for miss in misses(cases, known, check.SURE):
        print(f"  {miss['id']}: {miss['rule']} ({miss['confidence']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
