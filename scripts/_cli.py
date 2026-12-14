"""Shared command-line plumbing: one plain line for errors a person can fix.

    from scripts._cli import run_main
    if __name__ == "__main__":
        run_main(main)

A HarvestError (missing archive, no key, full disk, spend cap...) prints
"harvest: <what to do>" and exits 2. Anything else is a bug and shows the
full traceback, so you can see where it broke.
"""

import sys

from common.errors import HarvestError


def run_main(main, argv=None) -> None:
    try:
        code = main(argv)
    except HarvestError as e:
        print(f"harvest: {e}", file=sys.stderr)
        code = 2
    except KeyboardInterrupt:
        print("\nharvest: stopped.", file=sys.stderr)
        code = 130
    sys.exit(code or 0)


def confirm(question: str, assume_yes: bool = False, ask=input) -> bool:
    if assume_yes:
        return True
    try:
        return ask(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False
