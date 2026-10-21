"""Skrót: python translate.py ARGS == python localizer.py translate ARGS (patrz localizer.py i README.md)."""
import sys

from localizer import main

if __name__ == "__main__":
    sys.exit(main(["translate"] + sys.argv[1:]))
