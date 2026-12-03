#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "typer>=0.12",
# ]
# ///
# ABOUTME: Local speech-to-text via NVIDIA Parakeet TDT 0.6B ONNX — single file or batch.
# ABOUTME: Auto-transcodes non-16kHz/non-mono audio via ffmpeg; wraps every subprocess
# ABOUTME: with `nice -n 19 [ionice -c 3] env OMP_NUM_THREADS=2 ORT_NUM_THREADS=2 MKL_NUM_THREADS=2`.
# ABOUTME: No API key — uses the local nemo-parakeet-tdt-0.6b-v2 ONNX model via onnx-asr.
#
# Subcommands:
#   parakeet-stt.py single clip.wav --output transcript.txt
#   parakeet-stt.py single clip.ogg --json --output transcript.json
#   parakeet-stt.py batch-dir /path/to/audio/dir
#   parakeet-stt.py batch-dir /path/to/audio/dir --json --max-workers 2
#   parakeet-stt.py batch-files a.wav b.m4a c.ogg
#
# Mandatory nice-wrap (BAKED IN — there is no code path that skips it):
#   nice -n 19 ionice -c 3 env OMP_NUM_THREADS=2 ORT_NUM_THREADS=2 MKL_NUM_THREADS=2 <cmd>
# `ionice -c 3` is included only where `ionice` exists (Linux); macOS has none.
# Rationale: `nice` alone does NOT cap CPU; thread caps are the real knob.
# Empirically 2 threads is FASTER than onnxruntime's default on consumer CPUs
# because the default thrashes.

import json
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from collections.abc import Callable

if TYPE_CHECKING:
    import typer

AUDIO_EXTS = {".wav", ".ogg", ".oga", ".mp3", ".m4a", ".flac", ".aac", ".opus"}

DEFAULT_MODEL = "nemo-parakeet-tdt-0.6b-v2"


def build_nice_prefix(which: Callable[[str], str | None] | None = None) -> list[str]:
    """Return the nice/thread-cap prefix, with ionice only where it exists.

    ionice is Linux-only (util-linux). On macOS it is absent, and a prefix
    that names it makes every wrapped command exit 127.
    """
    if which is None:
        which = shutil.which
    prefix = ["nice", "-n", "19"]
    if which("ionice"):
        prefix += ["ionice", "-c", "3"]
    prefix += [
        "env",
        "OMP_NUM_THREADS=2",
        "ORT_NUM_THREADS=2",
        "MKL_NUM_THREADS=2",
    ]
    return prefix


# Prefix applied to EVERY subprocess that touches ffmpeg / onnx-asr. Baked in
# so callers cannot accidentally skip it.
NICE_PREFIX: list[str] = build_nice_prefix()


@dataclass
class STTJob:
    input_path: Path
    output_path: Path  # final transcript destination
    json_mode: bool
    keep_wav: bool
    model: str


@dataclass
class STTResult:
    input_path: Path
    output_path: Path
    success: bool
    text: str | None
    error: str | None
    elapsed_s: float
    duration_s: float | None


def _niced_run(
    args: list[str],
    *,
    capture_output: bool = True,
    check: bool = False,
) -> subprocess.CompletedProcess:
    """Run a command with the mandatory nice/ionice/thread-cap prefix.

    ALL heavy subprocesses (ffmpeg, uvx onnx-asr, ffprobe-on-transcoded-wav)
    must go through this helper so the nice-wrap is provably impossible to
    skip.
    """
    full = NICE_PREFIX + list(args)
    return subprocess.run(
        full,
        capture_output=capture_output,
        text=True,
        check=check,
    )


def _is_16k_mono_wav(path: Path) -> bool:
    """Return True iff `path` is already 16kHz mono 16-bit PCM WAV.

    Uses the stdlib `wave` module — avoids a subprocess for the common case.
    Returns False on any read error; the caller will then transcode.
    """
    try:
        with wave.open(str(path), "rb") as w:
            framerate = w.getframerate()
            channels = w.getnchannels()
            sampwidth = w.getsampwidth()  # bytes per sample
            comptype = w.getcomptype()
        return (
            framerate == 16000
            and channels == 1
            and sampwidth == 2  # 16-bit PCM
            and comptype == "NONE"
        )
    except (wave.Error, EOFError, OSError):
        return False


def _probe_duration_s(path: Path) -> float | None:
    """Best-effort duration probe.

    For native 16kHz-mono-pcm16 WAVs we can read it from the header via
    stdlib `wave`. Otherwise fall back to ffprobe. Returns None if both
    paths fail.
    """
    try:
        with wave.open(str(path), "rb") as w:
            frames = w.getnframes()
            framerate = w.getframerate()
            if framerate > 0:
                return round(frames / framerate, 2)
    except (wave.Error, EOFError, OSError):
        pass

    try:
        # ffprobe itself is cheap — no nice-wrap needed, but keeping it plain
        # also avoids the env-var cost for a sub-second call.
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            return round(float(res.stdout.strip()), 2)
    except (OSError, ValueError):
        pass
    return None


def _transcode_to_16k_mono(input_path: Path, wav_path: Path) -> None:
    """Transcode any ffmpeg-readable audio to 16kHz mono 16-bit PCM WAV.

    Raises RuntimeError with ffmpeg stderr on failure.
    """
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    res = _niced_run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-ar",
            "16000",
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            str(wav_path),
        ]
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"ffmpeg transcode failed (rc={res.returncode}):\n{res.stderr.strip()}"
        )


def _run_onnx_asr(wav_path: Path, model: str) -> tuple[str, str]:
    """Invoke onnx-asr on an already-16kHz-mono WAV.

    Returns (transcript, stderr_tail). Raises RuntimeError on non-zero rc
    or empty transcript, including the captured stderr tail so failure
    modes (missing model, runtime errors) are visible.
    """
    res = _niced_run(
        [
            "uvx",
            "--with",
            "onnxruntime",
            "--with",
            "huggingface_hub",
            "onnx-asr",
            model,
            str(wav_path),
        ]
    )
    stderr_tail = (res.stderr or "")[-2048:]

    if res.returncode != 0:
        raise RuntimeError(
            f"onnx-asr exited {res.returncode}\n"
            f"--- onnx-asr stderr (last 2KB) ---\n{stderr_tail}"
        )

    transcript = (res.stdout or "").rstrip("\n")
    if not transcript:
        raise RuntimeError(
            "onnx-asr returned empty transcript\n"
            f"--- onnx-asr stderr (last 2KB) ---\n{stderr_tail}"
        )
    return transcript, stderr_tail


def transcribe_one(job: STTJob, work_root: Path) -> STTResult:
    """Transcribe a single audio file end-to-end.

    Handles transcode (skipping when the input is already 16kHz mono pcm16
    WAV), ASR invocation, and persistence. Returns STTResult; never raises
    on expected failure — captures the error string instead so batch mode
    can aggregate cleanly.
    """
    label = job.input_path.name
    print(f"Transcribing: {job.input_path}", file=sys.stderr)
    t0 = time.monotonic()

    wav_file = job.input_path
    work_dir: Path | None = None
    transcoded = False
    try:
        # Per-job work dir so parallel jobs don't collide on the intermediate
        # WAV. mkdtemp guarantees uniqueness; a stem + timestamp name did not
        # (a.wav and a.mp3 started in the same millisecond shared a dir).
        work_dir = Path(
            tempfile.mkdtemp(prefix=f"job-{job.input_path.stem}-", dir=work_root)
        )
        if job.input_path.suffix.lower() == ".wav" and _is_16k_mono_wav(job.input_path):
            wav_file = job.input_path
        else:
            wav_file = work_dir / "input16k.wav"
            print(f"  [{label}] Transcoding to 16kHz mono WAV...", file=sys.stderr)
            _transcode_to_16k_mono(job.input_path, wav_file)
            transcoded = True

        duration_s = _probe_duration_s(wav_file)

        print(
            f"  [{label}] Running Parakeet ASR (model={job.model})...", file=sys.stderr
        )
        transcript, _stderr_tail = _run_onnx_asr(wav_file, job.model)

        elapsed_s = round(time.monotonic() - t0, 1)
        print(f"  [{label}] Transcribed in {elapsed_s}s", file=sys.stderr)

        # Persist output.
        job.output_path.parent.mkdir(parents=True, exist_ok=True)
        if job.json_mode:
            payload = {
                "text": transcript,
                "duration_s": duration_s,
                "model": job.model,
                "elapsed_s": elapsed_s,
            }
            persisted = json.dumps(payload, indent=2)
        else:
            persisted = transcript
        job.output_path.write_text(persisted + "\n")

        return STTResult(
            input_path=job.input_path,
            output_path=job.output_path,
            success=True,
            text=persisted,
            error=None,
            elapsed_s=elapsed_s,
            duration_s=duration_s,
        )
    except (RuntimeError, OSError) as e:
        # OSError covers a missing binary, an unwritable output dir and a full
        # disk: one such file must not abort the rest of a batch.
        elapsed_s = round(time.monotonic() - t0, 1)
        return STTResult(
            input_path=job.input_path,
            output_path=job.output_path,
            success=False,
            text=None,
            error=str(e) if isinstance(e, RuntimeError) else f"{type(e).__name__}: {e}",
            elapsed_s=elapsed_s,
            duration_s=None,
        )
    finally:
        if transcoded and job.keep_wav:
            print(f"  [{label}] Kept intermediate WAV: {wav_file}", file=sys.stderr)
        else:
            try:
                if transcoded and wav_file.exists():
                    wav_file.unlink()
                # Remove work_dir if now empty.
                if work_dir and work_dir.exists() and not any(work_dir.iterdir()):
                    work_dir.rmdir()
            except OSError:
                pass


def discover_audio_files(dir_path: Path) -> list[Path]:
    """Return all audio files in `dir_path` (non-recursive), sorted."""
    if not dir_path.is_dir():
        return []
    return sorted(
        p for p in dir_path.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS
    )


def default_output_path(
    input_path: Path, json_mode: bool, output_dir: Path | None
) -> Path:
    """Default transcript destination: `<stem>.txt` (or `.json`) alongside input.

    The audio suffix is replaced, not appended — `clip.wav` becomes `clip.txt`.
    """
    suffix = ".json" if json_mode else ".txt"
    target_dir = output_dir if output_dir is not None else input_path.parent
    return target_dir / f"{input_path.stem}{suffix}"


def assign_output_paths(
    inputs: list[Path], json_mode: bool, output_dir: Path | None
) -> list[Path]:
    """Give every input its own transcript path, in input order.

    Inputs whose default path collides (a.wav + a.mp3 both map to a.txt)
    keep the audio suffix instead: a.wav.txt, a.mp3.txt. Anything still
    colliding (same name from two dirs under --output-dir) gets -2, -3, ...
    Non-colliding inputs keep the plain <stem>.txt default.
    """
    suffix = ".json" if json_mode else ".txt"
    defaults = [default_output_path(p, json_mode, output_dir) for p in inputs]
    counts: dict[Path, int] = {}
    for d in defaults:
        counts[d] = counts.get(d, 0) + 1
    taken: set[Path] = set()
    out: list[Path] = []
    for p, d in zip(inputs, defaults):
        candidate = d if counts[d] == 1 else d.parent / f"{p.name}{suffix}"
        n = 2
        while candidate in taken:
            base = p.stem if counts[d] == 1 else p.name
            candidate = d.parent / f"{base}-{n}{suffix}"
            n += 1
        taken.add(candidate)
        out.append(candidate)
    return out


def _run_batch(
    inputs: list[Path],
    *,
    json_mode: bool,
    keep_wav: bool,
    model: str,
    max_workers: int,
    output_dir: Path | None,
) -> None:
    """Shared batch execution logic for batch-dir and batch-files subcommands."""
    import typer

    if max_workers < 1:
        print(
            f"Error: --max-workers must be >= 1 (got {max_workers})",
            file=sys.stderr,
        )
        raise typer.Exit(2)

    work_root = Path("/tmp") / f"parakeet-stt-{int(time.time() * 1000)}"
    work_root.mkdir(parents=True, exist_ok=True)

    try:
        jobs: list[STTJob] = [
            STTJob(
                input_path=p,
                output_path=out,
                json_mode=json_mode,
                keep_wav=keep_wav,
                model=model,
            )
            for p, out in zip(
                inputs, assign_output_paths(inputs, json_mode, output_dir)
            )
        ]

        print(
            f"Transcribing {len(jobs)} files in parallel "
            f"(max_workers={max_workers})...",
            file=sys.stderr,
        )

        failures: list[tuple[Path, str | None]] = []
        batch_t0 = time.monotonic()
        workers = min(max_workers, len(jobs))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(transcribe_one, j, work_root): j for j in jobs}
            for future in as_completed(futures):
                result = future.result()
                if result.success:
                    print(str(result.output_path))
                else:
                    failures.append((result.input_path, result.error))
                    print(
                        f"FAILED: {result.input_path} — {result.error}",
                        file=sys.stderr,
                    )

        batch_duration = round(time.monotonic() - batch_t0, 1)

        if failures:
            print(
                f"\n{len(failures)}/{len(jobs)} failed ({batch_duration}s total)",
                file=sys.stderr,
            )
            raise typer.Exit(1)

        if json_mode:
            summary = {
                "total": len(jobs),
                "succeeded": len(jobs) - len(failures),
                "batch_elapsed_s": batch_duration,
                "outputs": [str(j.output_path) for j in jobs],
            }
            print(json.dumps(summary))

        print(
            f"\nAll {len(jobs)} files transcribed ({batch_duration}s total)",
            file=sys.stderr,
        )
    finally:
        try:
            if work_root.exists() and not any(work_root.iterdir()):
                work_root.rmdir()
        except OSError:
            pass


def _build_app() -> "typer.Typer":
    """Wire Typer app. Called only from __main__ so tests skip the typer import."""
    import typer

    app = typer.Typer(
        help=(
            "Transcribe audio via local Parakeet TDT 0.6B ONNX "
            "(single or batch). No API key required."
        ),
        add_completion=False,
        no_args_is_help=True,
    )

    @app.command()
    def single(
        input_file: Path,
        output: str | None = typer.Option(
            None,
            help="Output transcript path. Defaults to <input>.txt / .json.",
        ),
        json: bool = typer.Option(
            False,
            "--json",
            help="Emit {text, duration_s, model, elapsed_s} JSON instead of plain text",
        ),
        keep_wav: bool = typer.Option(
            False,
            "--keep-wav",
            help="Retain the intermediate transcoded WAV file (debugging)",
        ),
        model: str = typer.Option(
            DEFAULT_MODEL,
            help=f"onnx-asr model name (default: {DEFAULT_MODEL})",
        ),
    ) -> None:
        """Transcribe one audio file."""
        input_path = input_file.expanduser()
        if not input_path.exists():
            print(f"Error: input file not found: {input_path}", file=sys.stderr)
            raise typer.Exit(1)

        output_path = (
            Path(output).expanduser()
            if output
            else default_output_path(input_path, json, None)
        )

        work_root = Path("/tmp") / f"parakeet-stt-{int(time.time() * 1000)}"
        work_root.mkdir(parents=True, exist_ok=True)

        try:
            job = STTJob(
                input_path=input_path,
                output_path=output_path,
                json_mode=json,
                keep_wav=keep_wav,
                model=model,
            )
            result = transcribe_one(job, work_root)
            if not result.success:
                print(f"Error: {result.error}", file=sys.stderr)
                raise typer.Exit(1)
            # Stdout contract: transcript text (or JSON) → stdout, so the tool
            # composes in pipelines, e.g. `TEXT=$(parakeet-stt.py single x.wav)`.
            # The saved path is echoed to stderr instead.
            print(result.text or "")
            print(f"Saved: {result.output_path}", file=sys.stderr)
            print(f"Transcribed in {result.elapsed_s}s", file=sys.stderr)
        finally:
            try:
                if work_root.exists() and not any(work_root.iterdir()):
                    work_root.rmdir()
            except OSError:
                pass

    @app.command("batch-dir")
    def batch_dir(
        directory: Path,
        output_dir: str | None = typer.Option(
            None,
            "--output-dir",
            help="Write transcripts to this dir instead of alongside inputs",
        ),
        json: bool = typer.Option(
            False,
            "--json",
            help="Emit {text, duration_s, model, elapsed_s} JSON instead of plain text",
        ),
        keep_wav: bool = typer.Option(
            False,
            "--keep-wav",
            help="Retain the intermediate transcoded WAV file (debugging)",
        ),
        model: str = typer.Option(
            DEFAULT_MODEL,
            help=f"onnx-asr model name (default: {DEFAULT_MODEL})",
        ),
        max_workers: int = typer.Option(
            1,
            "--max-workers",
            help=(
                "Parallel batch worker count (default: 1 — empirically faster "
                "than 2 on consumer CPUs because OMP_NUM_THREADS=2 × N_workers "
                "still thrashes)."
            ),
        ),
    ) -> None:
        """Transcribe all audio files in a directory."""
        dir_path = directory.expanduser()
        inputs = discover_audio_files(dir_path)
        if not inputs:
            print(
                f"Error: no audio files found under {dir_path} "
                f"(accepted: {sorted(AUDIO_EXTS)})",
                file=sys.stderr,
            )
            raise typer.Exit(1)

        out_dir = Path(output_dir).expanduser() if output_dir else None
        _run_batch(
            inputs,
            json_mode=json,
            keep_wav=keep_wav,
            model=model,
            max_workers=max_workers,
            output_dir=out_dir,
        )

    @app.command("batch-files")
    def batch_files(
        files: list[Path] = typer.Argument(
            ...,
            help="Audio files to transcribe in parallel",
        ),
        output_dir: str | None = typer.Option(
            None,
            "--output-dir",
            help="Write transcripts to this dir instead of alongside inputs",
        ),
        json: bool = typer.Option(
            False,
            "--json",
            help="Emit {text, duration_s, model, elapsed_s} JSON instead of plain text",
        ),
        keep_wav: bool = typer.Option(
            False,
            "--keep-wav",
            help="Retain the intermediate transcoded WAV file (debugging)",
        ),
        model: str = typer.Option(
            DEFAULT_MODEL,
            help=f"onnx-asr model name (default: {DEFAULT_MODEL})",
        ),
        max_workers: int = typer.Option(
            1,
            "--max-workers",
            help=(
                "Parallel batch worker count (default: 1 — empirically faster "
                "than 2 on consumer CPUs because OMP_NUM_THREADS=2 × N_workers "
                "still thrashes)."
            ),
        ),
    ) -> None:
        """Transcribe a list of files."""
        inputs: list[Path] = []
        for f in files:
            p = f.expanduser()
            if not p.exists():
                print(f"Error: batch file not found: {p}", file=sys.stderr)
                raise typer.Exit(1)
            inputs.append(p)

        if not inputs:
            print("Error: no files provided", file=sys.stderr)
            raise typer.Exit(2)

        out_dir = Path(output_dir).expanduser() if output_dir else None
        _run_batch(
            inputs,
            json_mode=json,
            keep_wav=keep_wav,
            model=model,
            max_workers=max_workers,
            output_dir=out_dir,
        )

    return app


if __name__ == "__main__":
    _build_app()()
