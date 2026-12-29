"""Focused help for a single build or CI option, using its argparse definition."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence


def show_option_help(
    parser: argparse.ArgumentParser, argv: Sequence[str], examples: Mapping[str, str]
) -> bool:
    """Accept both --help OPTION and OPTION --help without running the command."""
    if len(argv) != 2:
        return False
    if argv[0] in ("-h", "--help"):
        name = argv[1]
    elif argv[1] in ("-h", "--help"):
        name = argv[0]
    else:
        return False
    flag = "--" + name.removeprefix("--")
    if flag not in examples:
        parser.error(f"unknown option {name!r}. Use --help to list all options.")
    action = next(a for a in parser._actions if flag in a.option_strings)
    formatter = argparse.HelpFormatter(parser.prog)
    formatter.add_argument(action)
    print(formatter.format_help())
    print("Example")
    print(f"  {parser.prog} {examples[flag]}")
    return True
