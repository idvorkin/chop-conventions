"""The options of a script that a call runs. Read them before any work begins."""

import argparse
import sys
from typing import NoReturn


class Parser(argparse.ArgumentParser):
    """`--help` prints the script's docstring and ends. An option it doesn't know ends with the same text and an error."""

    def __init__(self, about: str | None) -> None:
        super().__init__(
            description=about,
            formatter_class=argparse.RawDescriptionHelpFormatter,
            allow_abbrev=False,  # a cut-off `--send` is a mistake, not a reason to post
        )

    def error(self, message: str) -> NoReturn:
        self.print_help(sys.stderr)
        self.exit(2, f"\n{self.prog}: error: {message}\n")
