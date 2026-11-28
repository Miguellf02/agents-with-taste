"""Punto de entrada oficial: `uv run python Agent.py <url | urls.txt | urls.csv> [--out results.csv] [--mock] [--doctor]`.

Envoltorio fino sobre `taste.cli` (el mismo que `python -m taste`).
"""

from __future__ import annotations

from taste.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
