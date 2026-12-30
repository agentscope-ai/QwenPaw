# -*- coding: utf-8 -*-
"""Start cb after checking the interpreter used to run it."""

import sys


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("请使用 Python 3.11 或更高版本")

    from .main import main as run_cli

    run_cli()


if __name__ == "__main__":
    main()
