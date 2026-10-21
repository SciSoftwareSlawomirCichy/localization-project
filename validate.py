"""Skrót: python validate.py ARGS == python localizer.py validate ARGS (patrz localizer.py i README.md)."""
import sys

from localizer import main

if __name__ == "__main__":
    sys.exit(main(["validate"] + sys.argv[1:]))
