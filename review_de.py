"""Skrót: python review_de.py ARGS == python localizer.py review --lang de ARGS (patrz localizer.py i README.md)."""
import sys

from localizer import main

if __name__ == "__main__":
    sys.exit(main(["review", "--lang", "de"] + sys.argv[1:]))
