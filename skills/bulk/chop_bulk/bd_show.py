"""bulk-bd-show — fetch N beads' metadata in parallel.

Input: a list of bead IDs (argv, --input-file JSON, or stdin JSON).

Output: JSON array, one entry per bead:
    {id, title, status, priority, type, parent, blocks, blocked_by, error?}

Under the hood:
    bd show --json --include-dependents -- <id>

**Array-vs-object quirk**: `bd show --json` returns a single-element
array when the bead is found. Normalize with
`payload[0] if isinstance(payload, list) else payload`.
`parent`/`blocks`/`blocked_by` are derived from the bead's
`dependencies` and `dependents` lists (see `normalize_bead`).
"""

import json
import subprocess
from typing import Any, TYPE_CHECKING

from .common import DEFAULT_MAX_WORKERS, emit_json, log, parallel_map, read_inputs

if TYPE_CHECKING:
    import typer


def normalize_bead(raw: Any, requested_id: str) -> dict:
    """Pick the fields we surface from a raw `bd show` JSON payload.

    `bd show` returns a JSON array; the caller has already unwrapped it.

    Real bd (verified against bd 1.0.5) emits `dependencies` as a list
    of FULL ISSUE OBJECTS, each carrying the peer bead's `id` plus a
    `dependency_type` string — there is no `{type, source, target}`
    edge shape. Semantics: `dependencies` lists what THIS bead depends
    on, so:
      - `dependency_type: "blocks"` → that peer blocks us → `blocked_by`
      - `dependency_type: "parent-child"` → that peer is our parent
        (`bd dep add <child> <parent> -t parent-child`; bd also emits a
        top-level `parent` field on the child, which we prefer)
    Beads THIS bead blocks arrive in a separate `dependents` list
    (same object shape), present only because `fetch_bead` passes
    `--include-dependents`; its `"blocks"` entries feed `blocks`.
    Other dependency types (tracks, related, ...) are ignored.
    """
    if not isinstance(raw, dict):
        return {
            "id": requested_id,
            "error": f"bd show returned non-object: {type(raw).__name__}",
        }
    deps = raw.get("dependencies") or []
    dependents = raw.get("dependents") or []
    top_parent = raw.get("parent")
    parent: str | None = (
        top_parent if isinstance(top_parent, str) and top_parent else None
    )
    blocks: list[str] = []
    blocked_by: list[str] = []
    for d in deps if isinstance(deps, list) else []:
        if not isinstance(d, dict):
            continue
        peer = d.get("id")
        if not peer:
            continue
        dtype = d.get("dependency_type")
        if dtype == "blocks":
            blocked_by.append(peer)
        elif dtype == "parent-child" and parent is None:
            parent = peer
    for d in dependents if isinstance(dependents, list) else []:
        if not isinstance(d, dict):
            continue
        peer = d.get("id")
        if peer and d.get("dependency_type") == "blocks":
            blocks.append(peer)
    return {
        "id": raw.get("id", requested_id),
        "title": raw.get("title"),
        "status": raw.get("status"),
        "priority": raw.get("priority"),
        "type": raw.get("issue_type") or raw.get("type"),
        "parent": parent,
        "blocks": blocks,
        "blocked_by": blocked_by,
    }


def fetch_bead(
    bead_id: str,
    *,
    run: Any = None,
) -> dict:
    """Fetch one bead via `bd show --json --include-dependents -- <id>`.

    `--include-dependents` (bd 1.0.5+) adds the `dependents` list that
    `normalize_bead` needs to populate `blocks`; without it that field
    could never fill. Handles the `bd show` array-vs-object
    normalization. Failures capture as `error` in the result.

    `run=None` resolves to `subprocess.run` at call time so tests can
    `patch('chop_bulk.bd_show.subprocess.run', ...)` and have every
    call pick up the patched symbol. (Defaults bind at def-time; the
    module-global re-lookup is what makes patching work.)
    """
    if run is None:
        run = subprocess.run
    bid = str(bead_id).strip()
    if not bid:
        return {"id": bead_id, "error": "empty bead id"}
    # `--` ends flag parsing, so an id that starts with "-" is looked up
    # as an id instead of being read as a bd flag.
    cmd = ["bd", "show", "--json", "--include-dependents", "--", bid]
    try:
        result = run(cmd, capture_output=True, text=True, timeout=30)
    except Exception as exc:  # noqa: BLE001
        return {"id": bid, "error": f"{type(exc).__name__}: {exc}"}
    if result.returncode != 0:
        return {
            "id": bid,
            "error": (result.stderr or "").strip() or f"bd exited {result.returncode}",
        }
    try:
        payload = json.loads(result.stdout or "null")
    except json.JSONDecodeError as exc:
        return {"id": bid, "error": f"invalid bd JSON: {exc}"}
    # bd show returns a JSON array with one element; unwrap.
    if isinstance(payload, list):
        if not payload:
            return {"id": bid, "error": "bd show returned empty array"}
        payload = payload[0]
    return normalize_bead(payload, bid)


def run_cli(
    bead_ids: list[str],
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    pretty: bool = False,
) -> int:
    if not bead_ids:
        log("error: no bead ids provided")
        return 2
    log(f"fetching {len(bead_ids)} bead(s) with max_workers={max_workers}")
    results = parallel_map(bead_ids, fetch_bead, max_workers=max_workers)
    emit_json(results, pretty=pretty)
    return 0


def _build_app() -> "typer.Typer":  # pragma: no cover
    import typer

    app = typer.Typer(
        add_completion=False,
        help=(
            "Fetch N beads' metadata in parallel. Accepts positional bead IDs, "
            "--input-file, or stdin JSON."
        ),
    )

    @app.callback(invoke_without_command=True)
    def cli(
        ctx: typer.Context,
        bead_ids: list[str] = typer.Argument(
            None,
            help="Bead IDs. Omit to read from --input-file or stdin.",
            metavar="[BEAD-ID ...]",
        ),
        input_file: str = typer.Option(
            None, "--input-file", help="JSON file: array of bead IDs."
        ),
        max_workers: int = typer.Option(
            DEFAULT_MAX_WORKERS,
            "--max-workers",
            min=1,
            help="Max parallel `bd show` calls.",
        ),
        pretty: bool = typer.Option(
            False, "--pretty", help="Pretty-print JSON output."
        ),
    ) -> None:
        if ctx.invoked_subcommand is not None:
            return
        try:
            items = read_inputs(bead_ids, input_file)
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            log(f"error: {exc}")
            raise typer.Exit(2)
        raise typer.Exit(run_cli(items, max_workers=max_workers, pretty=pretty))

    return app


def main() -> None:
    _build_app()()


if __name__ == "__main__":
    main()
