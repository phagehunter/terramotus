#!/usr/bin/env python3
"""Rebuild the Terra Motus site as it stood at the end of a past day, from the records alone.

    python3 asof.py 2026-12-09                 # writes replay/2026-12-09/
    python3 asof.py 2026-12-09 --out DIR

Records are only ever added to, so every line computed on or before that day is exactly what the
site knew then. Pages link to evidence images by path; images no longer on the live site are in
git history (git checkout <commit> -- assets/evidence). Standard library only.
"""
import sys

import build

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        raise SystemExit(__doc__)
    day = sys.argv[1]
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else f"replay/{day}"
    build.main(["build.py", "--as-of", day, "--out", out])
