#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["typer>=0.12"]
# ///
"""Median API-equivalent $ cost per task, from Claude Code transcripts.

Kun Chen's agent-codebase health metric: the median $ cost of one consistent
unit of completed work, watched as a 7-day sliding window. Here a task is a
bead (bd issue); the metric counts beads that closed in the window.

    ./dev-setup/tools/cost_per_task.py                 # last 14 days
    ./dev-setup/tools/cost_per_task.py --days 30 --json
    ./dev-setup/tools/cost_per_task.py --repo ~/src/app --repo ~/src/lib

Cost: every assistant message in ~/.claude/projects (main sessions and
subagents), deduped on message.id because Claude Code writes one line per
content block and repeats the usage on each. Each usage iteration is priced
at its own model from prices.toml, so advisor calls, whose tokens are NOT in
the top-level usage totals, are counted. On a subscription these dollars are
what the same tokens would cost on the API, not money spent.

Attribution, most to least trusted. Each dollar lands in exactly one tier:
  task    a `Task: <id>` line in the turn's prompt or the subagent's brief
  brief   any other bead id in that prompt or brief
  branch  a bead id in the git branch the turn ran on
  turn    a bead id the turn's tool calls name (or a tool result naming <= 3)
  parent  a subagent with no bead of its own inherits the turn that spawned it
  none    unattributed
A turn is one user prompt plus everything until the next one; a subagent is
one turn. Candidate ids count only if a bd store knows them.

bd stores come from --repo / $COST_PER_TASK_REPOS (os.pathsep-separated)
plus every store found by walking up from the `cwd` values in the scanned
transcripts. Bead titles are the only text printed; --hide masks them.
"""

import json
import os
import re
import statistics
import subprocess
import time
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TYPE_CHECKING
from collections.abc import Callable, Iterable

if TYPE_CHECKING:
    import typer

PRICES_FILE = Path(__file__).resolve().parent / "prices.toml"
PROJECTS_DIR = Path.home() / ".claude" / "projects"
TIERS = ("task", "brief", "branch", "turn", "parent", "none")
TOKEN_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)
TASK_LINE_RE = re.compile(r"^\s*Task:\s*`?([\w-]+(?:\.\w+)*)", re.M)
REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
CWD_RE = re.compile(r'"cwd":\s*"((?:[^"\\]|\\.)*)"')


# --- pricing -----------------------------------------------------------------


def load_prices(path: Path = PRICES_FILE) -> dict:
    return tomllib.loads(path.read_text())


def normalize_model(model: str) -> str:
    """claude-opus-5-5[1m] and claude-haiku-5-5-20261001 price as their base id."""
    model = re.sub(r"\[.*\]$", "", model or "")
    return re.sub(r"-\d{8}$", "", model)


def price(model: str, usage: dict, prices: dict) -> float | None:
    """$ for one usage block at `model`, or None when the model has no price."""
    p = prices["models"].get(normalize_model(model))
    if p is None:
        return None
    inp = usage.get("input_tokens") or 0
    out = usage.get("output_tokens") or 0
    cr = usage.get("cache_read_input_tokens") or 0
    cw = usage.get("cache_creation_input_tokens") or 0
    cw1h = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    cw5m = max(cw - cw1h, 0)  # the rest of an incomplete split counts as 5m
    if "long" in p and inp + cr + cw > p["long_prompt_tokens"]:
        p = p["long"]
    return (
        inp * p["input"]
        + out * p["output"]
        + cr * p["cache_read"]
        + cw5m * p["cache_write_5m"]
        + cw1h * p["cache_write_1h"]
    ) / 1e6


def message_cost(msg: dict, prices: dict) -> tuple[float, int]:
    """(priced $, tokens with no price) for one assistant message.

    With the advisor tool, usage.iterations[] holds one entry per model call,
    each with its own model; advisor tokens are missing from the top-level
    totals, so price the iterations whenever they are present.
    """
    usage = msg.get("usage") or {}
    iters = usage.get("iterations") or [usage]
    dollars, unpriced = 0.0, 0
    for it in iters:
        c = price(it.get("model") or msg.get("model", ""), it, prices)
        if c is None:
            unpriced += sum(it.get(k) or 0 for k in TOKEN_KEYS)
        else:
            dollars += c
    return dollars, unpriced


# --- bd stores ---------------------------------------------------------------


def find_store(path: str) -> Path | None:
    """The nearest directory at or above `path` holding a .beads store."""
    p = Path(path)
    for d in (p, *p.parents):
        if (d / ".beads").is_dir():
            return d
    return None


def load_beads(
    stores: list[Path],
    run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, dict]:
    """id -> {title, type, status, closed_at, store} from `bd list` in each store.

    Worktrees often resolve to their main checkout's database, so the first
    store to name an id keeps it.
    """
    if run is None:
        run = subprocess.run
    beads: dict[str, dict] = {}
    for store in stores:
        try:
            out = run(
                ["bd", "list", "--status", "all", "--json", "-n", "0", "--brief"],
                cwd=store,
                capture_output=True,
                text=True,
                timeout=120,
            ).stdout
            rows = json.loads(out)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            continue
        if not isinstance(rows, list):  # bd exits 0 with {"error": ...}
            continue
        for b in rows:
            beads.setdefault(
                b["id"],
                {
                    "title": b.get("title", ""),
                    "type": b.get("issue_type", ""),
                    "status": b.get("status", ""),
                    "closed_at": b.get("closed_at") or "",
                    "store": store.name,
                },
            )
    return beads


def bead_regex(bead_ids: Iterable[str]) -> re.Pattern | None:
    prefixes = sorted({b.rsplit("-", 1)[0] for b in bead_ids}, key=len, reverse=True)
    if not prefixes:
        return None
    return re.compile(
        r"(?<![\w-])(?:"
        + "|".join(map(re.escape, prefixes))
        + r")-[0-9a-z]+(?:\.[0-9]+)*(?![\w-])"
    )


# --- transcripts -------------------------------------------------------------


def text_of(content: str | list[Any] | None) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for x in content or []:
        if not isinstance(x, dict):
            continue
        if x.get("type") == "text":
            parts.append(x.get("text", ""))
        elif x.get("type") == "tool_use":
            parts.append(json.dumps(x.get("input", "")))
        elif x.get("type") == "tool_result":
            parts.append(text_of(x.get("content")))
    return "\n".join(parts)


@dataclass
class Turn:
    key: str
    cost: float = 0.0
    last_ts: str = ""
    task_ids: list[str] = field(default_factory=list)
    prompt_ids: list[str] = field(default_factory=list)
    branch_ids: list[str] = field(default_factory=list)
    evidence: Counter = field(default_factory=Counter)
    parent_tool_id: str | None = None  # a subagent's spawning Agent call
    bead: str | None = None
    tier: str = "none"


class Scanner:
    """Splits transcripts into turns, prices them once per message, attributes them."""

    def __init__(self, beads: dict[str, dict], prices: dict, cutoff: str = "") -> None:
        self.beads = beads
        self.prices = prices
        self.cutoff = cutoff
        self.rx = bead_regex(beads)
        self.seen_msgs: dict[str, tuple[Turn, float, int]] = {}
        self.turns: list[Turn] = []
        self.tool_owner: dict[str, Turn] = {}
        self.unpriced_tokens = 0
        self.first_ts = ""

    def ids(self, text: str) -> list[str]:
        if self.rx is None:
            return []
        return [m for m in self.rx.findall(text) if m in self.beads]

    def task_ids(self, text: str) -> list[str]:
        return [m for m in TASK_LINE_RE.findall(text) if m in self.beads]

    def branch_ids(self, branch: str) -> list[str]:
        """Bead ids in a branch name like `feat/app-7.2-fix-login`."""
        for seg in reversed((branch or "").split("/")):
            parts = seg.split("-")
            for i in range(len(parts)):
                for j in range(len(parts), i, -1):
                    if (cand := "-".join(parts[i:j])) in self.beads:
                        return [cand]
        return []

    def _new_turn(
        self,
        key: str,
        content: str | list[Any] | None,
        parent_tool_id: str | None = None,
    ) -> Turn:
        text = REMINDER_RE.sub("", text_of(content))
        t = Turn(key=key, parent_tool_id=parent_tool_id)
        t.task_ids, t.prompt_ids = self.task_ids(text), self.ids(text)
        self.turns.append(t)
        return t

    def scan_file(self, path: Path, subagent_meta: dict | None = None) -> None:
        """Scan one transcript. Pass subagent_meta (its .meta.json, maybe {}) for a subagent."""
        turn: Turn | None = None
        n = 0
        with open(path, errors="replace") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(d, dict):
                    continue
                ts = d.get("timestamp", "")
                msg = d.get("message") if isinstance(d.get("message"), dict) else {}
                if d.get("type") == "user":
                    content = msg.get("content")
                    is_result = isinstance(content, list) and any(
                        isinstance(x, dict) and x.get("type") == "tool_result"
                        for x in content
                    )
                    if subagent_meta is not None:
                        if turn is None:
                            turn = self._new_turn(
                                path.stem, content, subagent_meta.get("toolUseId")
                            )
                    elif not is_result and not d.get("isMeta"):
                        n += 1
                        turn = self._new_turn(f"{path.stem}#{n}", content)
                    if turn is not None and is_result:
                        found = set(self.ids(text_of(content)))
                        if 0 < len(found) <= 3:
                            turn.evidence.update(found)
                elif d.get("type") == "assistant" and turn is not None:
                    if not turn.branch_ids and d.get("gitBranch"):
                        turn.branch_ids = self.branch_ids(d["gitBranch"])
                    for x in msg.get("content") or []:
                        if isinstance(x, dict) and x.get("type") == "tool_use":
                            for b in self.ids(json.dumps(x.get("input", ""))):
                                turn.evidence[b] += 2
                            if x.get("name") in ("Agent", "Task"):
                                self.tool_owner[x.get("id")] = turn
                    self._add_cost(turn, msg, ts)

    def _add_cost(self, turn: Turn, msg: dict, ts: str) -> None:
        mid = msg.get("id")
        if (
            not mid
            or msg.get("model") == "<synthetic>"
            or not msg.get("usage")
            or ts < self.cutoff
        ):
            return
        dollars, unpriced = message_cost(msg, self.prices)
        if prev := self.seen_msgs.get(mid):  # another line of the same message
            prev[0].cost -= prev[1]
            self.unpriced_tokens -= prev[2]
        turn.cost += dollars
        self.unpriced_tokens += unpriced
        self.seen_msgs[mid] = (turn, dollars, unpriced)
        turn.last_ts = max(turn.last_ts, ts)
        self.first_ts = min(self.first_ts or ts, ts)

    def pick(self, cands: list[str] | Counter) -> str | None:
        """The task a candidate list (in text order) or evidence counter points at."""
        if not cands:
            return None
        if isinstance(cands, list):
            # first non-epic id, narrowed to its deepest descendant named alongside
            first = next(
                (b for b in cands if self.beads[b]["type"] != "epic"), cands[0]
            )
            kids = [b for b in cands if b.startswith(first + ".")]
            return max(kids, key=lambda b: b.count(".")) if kids else first
        order = list(cands)
        return max(
            cands,
            key=lambda b: (
                cands[b] * (0.1 if self.beads[b]["type"] == "epic" else 1),
                -order.index(b),
            ),
        )

    def attribute(self) -> None:
        for t in self.turns:
            for tier, cands in (
                ("task", t.task_ids),
                ("brief", t.prompt_ids),
                ("branch", t.branch_ids),
                ("turn", t.evidence),
            ):
                if b := self.pick(cands):
                    t.bead, t.tier = b, tier
                    break
        for t in self.turns:  # nested subagents: walk up until a bead is found
            if t.bead or not t.parent_tool_id:
                continue
            p, hops = self.tool_owner.get(t.parent_tool_id), 0
            while p and not p.bead and p.parent_tool_id and hops < 5:
                p, hops = self.tool_owner.get(p.parent_tool_id), hops + 1
            if p and p.bead:
                t.bead, t.tier = p.bead, "parent"


# --- report ------------------------------------------------------------------


def pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "median": round(statistics.median(xs), 2),
        "p25": round(pct(xs, 0.25), 2),
        "p75": round(pct(xs, 0.75), 2),
        "p90": round(pct(xs, 0.9), 2),
        "mean": round(statistics.fmean(xs), 2),
    }


def summarize(sc: Scanner, now: datetime, days: int, min_cost: float) -> dict:
    """Roll turns up into tasks and compute the metric. Pure: no I/O.

    A task's cost is everything the scanner priced, including the lookback
    before the window, so a task that closed early in the window is not
    clipped. The window only chooses which tasks count.
    """
    ts = lambda d: d.strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
    cutoff, now_s = ts(now - timedelta(days=days)), ts(now)
    by_tier = {tier: 0.0 for tier in TIERS}
    tasks: dict[str, dict] = defaultdict(lambda: {"cost": 0.0, "last": "", "turns": 0})
    for t in sc.turns:
        if t.last_ts >= cutoff:
            by_tier[t.tier] += t.cost
        if t.bead and t.cost > 0:
            k = tasks[t.bead]
            k["cost"] += t.cost
            k["turns"] += 1
            k["last"] = max(k["last"], t.last_ts)
    tasks = {b: v for b, v in tasks.items() if v["cost"] >= min_cost}
    closed, still_open, closed_earlier = {}, {}, 0
    for b, v in tasks.items():
        bead = sc.beads[b]
        if bead["status"] == "closed" and cutoff < bead["closed_at"] <= now_s + "Z":
            closed[b] = v
        elif bead["status"] != "closed" and v["last"] >= cutoff:
            still_open[b] = v
        elif v["last"] >= cutoff:
            closed_earlier += 1
    sliding = []
    for i in range(max(days - 7, 0), -1, -1):
        end = now - timedelta(days=i)
        lo, hi = ts(end - timedelta(days=7)), ts(end) + "Z"
        xs = [
            v["cost"] for b, v in closed.items() if lo < sc.beads[b]["closed_at"] <= hi
        ]
        sliding.append({"date": end.strftime("%Y-%m-%d"), **stats(xs)})
    total = sum(by_tier.values())
    return {
        "since": cutoff + "Z",
        "priced_since": sc.first_ts,
        "total": round(total, 2),
        "by_tier": {k: round(v, 2) for k, v in by_tier.items()},
        "unpriced_tokens": sc.unpriced_tokens,
        "priced_messages": len(sc.seen_msgs),
        "closed": stats([v["cost"] for v in closed.values()]),
        "open": stats([v["cost"] for v in still_open.values()]),
        "closed_before_window": closed_earlier,
        "sliding": sliding,
        "tasks": {
            b: {**v, "cost": round(v["cost"], 2)}
            for b, v in (closed | still_open).items()
        },
    }


def discover_cwds(files: list[Path]) -> set[str]:
    cwds: set[str] = set()
    for p in files:
        with open(p, errors="replace") as fh:
            for line in fh:
                if m := CWD_RE.search(line):
                    cwds.add(json.loads(f'"{m.group(1)}"'))
    return cwds


def _fmt(s: dict) -> str:
    if not s["n"]:
        return "n=  0"
    return (
        f"n={s['n']:3d}  median ${s['median']:.2f}  p25 ${s['p25']:.2f}  "
        f"p75 ${s['p75']:.2f}  p90 ${s['p90']:.2f}"
    )


def run_report(
    days: int,
    lookback: int,
    top: int,
    repos: list[str],
    hide: str,
    min_cost: float,
    as_json: bool,
) -> None:
    t0 = time.time()
    now = datetime.now(timezone.utc)
    floor = now - timedelta(days=days + lookback)
    scan_from = floor.strftime("%Y-%m-%dT%H:%M:%S")
    mtime_floor = floor.timestamp()
    mains = [
        p for p in PROJECTS_DIR.glob("*/*.jsonl") if p.stat().st_mtime >= mtime_floor
    ]
    subs = [
        p
        for p in PROJECTS_DIR.glob("*/*/subagents/*.jsonl")
        if p.stat().st_mtime >= mtime_floor
    ]
    roots = [Path(r).expanduser() for r in repos]
    roots += [Path(c) for c in discover_cwds(mains + subs)]
    stores = sorted({s for r in roots if (s := find_store(str(r)))})
    beads = load_beads(stores)
    prices = load_prices()
    sc = Scanner(beads, prices, scan_from)
    for p in mains:
        sc.scan_file(p)
    for p in subs:  # after the mains, so every spawning Agent call is known
        meta_p = p.with_suffix(".meta.json")
        meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
        sc.scan_file(p, meta)
    sc.attribute()
    rep = summarize(sc, now, days, min_cost)
    hide_rx = re.compile(hide, re.I) if hide else None

    def title(b: str) -> str:
        t = beads[b]["title"]
        return "[hidden]" if hide_rx and hide_rx.search(t) else t

    ranked = sorted(rep["tasks"].items(), key=lambda kv: -kv[1]["cost"])[:top]
    if as_json:
        rep["tasks"] = [
            {"id": b, "title": title(b), "status": beads[b]["status"], **v}
            for b, v in ranked
        ]
        rep.update(
            window_days=days,
            prices_as_of=prices["as_of"],
            stores=dict(Counter(b["store"] for b in beads.values())),
        )
        print(json.dumps(rep, indent=2))
        return

    total = rep["total"]
    print(
        f"Window: last {days} days (since {rep['since']}, dates in UTC). "
        f"Priced {len(mains)} sessions and {len(subs)} subagents since "
        f"{rep['priced_since'] or 'never'} ({rep['priced_messages']} unique messages)."
    )
    per_store = Counter(b["store"] for b in beads.values())
    print(
        f"Prices as of {prices['as_of']}. bd stores (beads): "
        + (", ".join(f"{k} ({v})" for k, v in per_store.items()) or "none found")
    )
    print(
        f"Window API-equivalent cost: ${total:,.2f}  "
        f"(unpriced tokens: {rep['unpriced_tokens']:,})"
    )
    for tier in TIERS:
        share = 100 * rep["by_tier"][tier] / total if total else 0
        print(f"  {tier:7s} ${rep['by_tier'][tier]:>10,.2f}  {share:5.1f}%")
    print(f"\nTasks of at least ${min_cost:.2f}:")
    print(f"  closed in window  {_fmt(rep['closed'])}")
    print(f"  still open        {_fmt(rep['open'])}")
    print(f"  closed earlier    n={rep['closed_before_window']:3d}")
    print(f"\nTop {top} tasks:")
    for b, v in ranked:
        print(f"  ${v['cost']:>8.2f}  {b:24s} {beads[b]['status']:11s} {title(b)[:60]}")
    print("\n7d sliding median (closed tasks, by close date, 7 days up to each date):")
    for row in rep["sliding"]:
        print(f"  {row['date']}  {_fmt(row)}")
    print(f"\n({time.time() - t0:.0f}s)")


def _build_app() -> "typer.Typer":
    import typer

    app = typer.Typer(add_completion=False, help=__doc__.split("\n\n")[0])

    @app.command()
    def main(
        days: int = typer.Option(
            14, help="Window in days: tasks that closed in it count."
        ),
        lookback: int = typer.Option(
            30,
            help="Also price this many days before the window, so a task that "
            "closed early in the window keeps its earlier cost.",
        ),
        top: int = typer.Option(10, help="How many of the costliest tasks to list."),
        repo: list[str] = typer.Option(
            [],
            help="A repo whose bd store defines task ids (repeatable). "
            "Also $COST_PER_TASK_REPOS; stores under transcript cwds are found anyway.",
        ),
        hide: str = typer.Option(
            os.environ.get("COST_PER_TASK_HIDE", ""),
            help="Regex: matching task titles print as \\[hidden]. Also $COST_PER_TASK_HIDE.",
        ),
        min_cost: float = typer.Option(
            0.50, help="Drop tasks under this $ (stray mentions). Keep it fixed."
        ),
        json_out: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        env = os.environ.get("COST_PER_TASK_REPOS", "")
        repos = repo + [r for r in env.split(os.pathsep) if r]
        run_report(days, lookback, top, repos, hide, min_cost, json_out)

    return app


if __name__ == "__main__":
    _build_app()()
