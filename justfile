default:
    @just --list

# Every test_*.py under skills/ and dev-setup/ but the slow ones, a few directories at a time.
fast-test:
    @./dev-setup/tools/fast_test.py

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
