"""bulk-file-read — read N text files in parallel.

Input: a list of absolute file paths (argv, --input-file JSON, or stdin JSON).

Output: JSON mapping path -> metadata:
    {path: {size_bytes, content_utf8_or_null, error_or_null}}

Files larger than `--max-bytes` (default 1 MB) are NOT loaded: the
entry carries `{size_bytes, content_utf8_or_null: null,
error: "skipped: exceeds max-bytes"}`. Non-UTF-8 files emit
`content_utf8_or_null: null` with the decode error. Anything that is
not a regular file (FIFO, device, directory) is skipped unread, and no
read ever pulls more than `max-bytes + 1` bytes, whatever stat said.

Purpose: quick multi-file text inventory without individual `Read`
calls. Skip-rather-than-load on big files keeps the output JSON sane.
"""

import json
import os
import stat as stat_mod
from typing import Any, TYPE_CHECKING
from pathlib import Path

from .common import DEFAULT_MAX_WORKERS, emit_json, log, parallel_map, read_inputs

if TYPE_CHECKING:
    import typer

DEFAULT_MAX_BYTES = 1_000_000  # 1 MB


def _read_one(
    path_str: str,
    max_bytes: int,
) -> dict:
    """Open/read one file. Always returns a dict; never raises."""
    result: dict = {
        "path": path_str,
        "size_bytes": None,
        "content_utf8_or_null": None,
        "error_or_null": None,
    }
    if not isinstance(path_str, str):
        result["error_or_null"] = (
            f"invalid path: expected a string, got {type(path_str).__name__}"
        )
        return result
    p = Path(path_str)
    try:
        stat = os.stat(p)
    except (OSError, ValueError) as exc:  # ValueError: embedded NUL
        result["error_or_null"] = f"stat failed: {exc}"
        return result
    result["size_bytes"] = stat.st_size
    # st_size is 0 for FIFOs and devices, so the size gate below would wave
    # them through: open() on a FIFO blocks, read() on /dev/zero never ends.
    if not stat_mod.S_ISREG(stat.st_mode):
        result["error_or_null"] = "skipped: not a regular file"
        return result
    if stat.st_size > max_bytes:
        result["error_or_null"] = (
            f"skipped: exceeds max-bytes ({stat.st_size} > {max_bytes})"
        )
        return result
    try:
        # Bounded even for regular files: st_size can lie (procfs reports 0)
        # and the file can grow between stat and read.
        with open(p, "rb") as f:
            raw = f.read(max_bytes + 1)
    except OSError as exc:
        result["error_or_null"] = f"read failed: {exc}"
        return result
    if len(raw) > max_bytes:
        result["error_or_null"] = (
            f"skipped: exceeds max-bytes (read more than {max_bytes})"
        )
        return result
    try:
        result["content_utf8_or_null"] = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        result["error_or_null"] = f"not UTF-8: {exc}"
    return result


def read_file_worker(path_str: str, *, max_bytes: int = DEFAULT_MAX_BYTES) -> dict:
    """Top-level worker fn. `parallel_map` expects one positional arg, so the
    `max_bytes` default is baked in here; the CLI passes it as a closure.
    """
    return _read_one(path_str, max_bytes)


def run_cli(
    file_paths: list[str],
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    pretty: bool = False,
) -> int:
    if not file_paths:
        log("error: no file paths provided")
        return 2
    log(
        f"reading {len(file_paths)} file(s) with max_workers={max_workers} "
        f"max_bytes={max_bytes}"
    )

    # Closure so parallel_map's single-arg worker contract is preserved.
    def worker(path_str: str) -> dict:
        return _read_one(path_str, max_bytes)

    results = parallel_map(file_paths, worker, max_workers=max_workers)
    # Normalize into `{path: {...}}` mapping while still capturing
    # duplicate paths (later wins, with a synthetic flag).
    out: dict[str, Any] = {}
    for entry in results:
        path = entry.get("path")
        if not isinstance(path, str):
            # Worker-raise fallback path (common.parallel_map wrapped it), or
            # a non-string input element: it cannot be a key of the output
            # mapping (a list or dict is unhashable), so it goes here.
            out.setdefault("_error", []).append(entry)
            continue
        trimmed = {
            "size_bytes": entry.get("size_bytes"),
            "content_utf8_or_null": entry.get("content_utf8_or_null"),
            "error_or_null": entry.get("error_or_null"),
        }
        out[path] = trimmed
    emit_json(out, pretty=pretty)
    return 0


def _build_app() -> "typer.Typer":  # pragma: no cover
    import typer

    app = typer.Typer(
        add_completion=False,
        help=(
            "Read N text files in parallel. Accepts positional absolute paths, "
            "--input-file, or stdin JSON. Files above --max-bytes are skipped."
        ),
    )

    @app.callback(invoke_without_command=True)
    def cli(
        ctx: typer.Context,
        file_paths: list[str] = typer.Argument(
            None,
            help="Absolute file paths. Omit to read from --input-file or stdin.",
            metavar="[FILE-PATH ...]",
        ),
        input_file: str = typer.Option(
            None, "--input-file", help="JSON file: array of absolute file paths."
        ),
        max_workers: int = typer.Option(
            DEFAULT_MAX_WORKERS,
            "--max-workers",
            min=1,
            help="Max parallel file reads.",
        ),
        max_bytes: int = typer.Option(
            DEFAULT_MAX_BYTES,
            "--max-bytes",
            min=1,
            help="Skip (don't load) files larger than this. Default 1 MB.",
        ),
        pretty: bool = typer.Option(
            False, "--pretty", help="Pretty-print JSON output."
        ),
    ) -> None:
        if ctx.invoked_subcommand is not None:
            return
        try:
            items = read_inputs(file_paths, input_file)
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            log(f"error: {exc}")
            raise typer.Exit(2)
        raise typer.Exit(
            run_cli(
                items,
                max_workers=max_workers,
                max_bytes=max_bytes,
                pretty=pretty,
            )
        )

    return app


def main() -> None:
    _build_app()()


if __name__ == "__main__":
    main()
