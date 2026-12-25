default:
    @just --list

# Every test_*.py under skills/ and dev-setup/ under pytest, in one throwaway uv environment: the system python3 has neither
# pytest (imported by harden-telegram's kill-test), typer (the watchdog CLI) nor the Telegram bot's deps. Every directory runs, even
# after a failure.
fast-test:
    @python3 -c "from pathlib import Path; import subprocess, sys; test_dirs = sorted({str(path.parent) for root in ('skills', 'dev-setup') for path in Path(root).rglob('test_*.py')}); codes = [subprocess.run(['uv', 'run', '--quiet', '--no-project', '--with', 'pytest', '--with', 'typer', '--with', 'python-telegram-bot', '--with', 'aiosqlite', 'python', '-m', 'pytest', '-q', '-m', 'not slow', test_dir]).returncode for test_dir in test_dirs]; sys.exit(0 if all(c == 0 for c in codes) else 1)"

test: fast-test

# Type-check every .py with ty, in the dev dependency group's environment (pyproject.toml) so
# the scripts' PEP 723 imports resolve.
ty:
    @uv run --quiet --group dev ty check

# How often each skill in skills/ was used, from ~/.claude/projects transcripts. Pass --json for JSON.
skill-usage *args:
    ./dev-setup/tools/skill_usage.py {{args}}

# Median API-equivalent $ cost per task (beads), from ~/.claude/projects transcripts. See skills/cost-per-task.
cost-per-task *args:
    ./dev-setup/tools/cost_per_task.py {{args}}

# Install the bulk-parallel CLIs (`bulk-gh-pr-details`, `bulk-bd-show`, etc.)
# via `uv tool install`. Pre-PR-169: standalone entry point. Once #169 lands
# `install-tools.py` will cover this too.
install-bulk:
    uv tool install --force --reinstall ./skills/bulk/
