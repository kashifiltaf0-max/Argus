"""Fail the build when a knowledge-base card is invalid (Speed Program §20.1).

Run directly — ``python -m argus.recon.card_check`` — or via ``make lint``.
Exits non-zero and prints every problem when any card fails its schema.
"""

from __future__ import annotations

import sys
from pathlib import Path

from argus.kb.loader import CARDS_DIR, validate_cards


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    directory = Path(args[0]) if args else CARDS_DIR

    problems = validate_cards(directory)
    if problems:
        print(f"card validation failed ({len(problems)} problem(s)):", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    print(f"card validation OK: {directory}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
