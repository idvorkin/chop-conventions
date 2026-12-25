"""Unit tests for bulk-gh-prs-open. Mocks subprocess.run: no real `gh` calls."""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_SKILL_DIR = Path(__file__).resolve().parent.parent
if str(_SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(_SKILL_DIR))

from chop_bulk import gh_prs_open  # noqa: E402


def _gh(count: int) -> MagicMock:
    rows = [{"number": n, "title": "t", "headRefName": "b"} for n in range(count)]
    return MagicMock(
        return_value=MagicMock(returncode=0, stdout=json.dumps(rows), stderr="")
    )


class TestFetchOpenPrs(unittest.TestCase):
    def test_asks_for_more_than_ghs_default_of_30(self) -> None:
        run = _gh(77)
        out = gh_prs_open.fetch_open_prs("o/r", run=run)
        self.assertEqual(len(out["open_prs"]), 77)
        cmd = run.call_args.args[0]
        self.assertGreater(int(cmd[cmd.index("--limit") + 1]), 77)

    def test_a_full_page_is_an_error_not_a_short_list(self) -> None:
        with patch.object(gh_prs_open, "GH_PR_LIST_LIMIT", 5):
            out = gh_prs_open.fetch_open_prs("o/r", run=_gh(5))
        self.assertIn("truncated", out["error"])
