"""Comandos internos: `python -m taste run <url> | batch <file> | eval … | doctor` (equivalentes a Agent.py)."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from taste import cli


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in ("run", "batch", "eval", "doctor"):
        return cli.main(argv)
    cmd, rest = argv[0], argv[1:]
    if cmd in ("run", "batch"):
        return cli.main(rest)
    if cmd == "doctor":
        return cli.main(["--doctor", *rest])
    p = argparse.ArgumentParser(prog="python -m taste eval")
    p.add_argument("--labels", type=Path, default=Path("eval/data/hackathon_40_solutions_commented.csv"))
    p.add_argument("--ids", default=None, help="comma-separated ids")
    p.add_argument("--from", dest="from_json", type=Path, default=None)
    p.add_argument("--concurrency", type=int, default=6)
    p.add_argument("--mock", action="store_true")
    p.add_argument("--out", type=Path, default=Path("out/eval_verdicts.csv"))
    p.add_argument("--session-judge", type=Path, default=None, help="judge in session (no API), see Agent.py --help")
    args = p.parse_args(rest)
    cli.setup_logging(False)
    from eval.run_eval import run_eval

    settings = cli._settings(args.mock, False, None, None, args.session_judge)
    if (not args.from_json and not settings.use_mock_tools and settings.anthropic_api_key is None
            and settings.session_judge_dir is None):
        sys.stderr.write("ANTHROPIC_API_KEY is missing: fill .env or use --from / --mock\n")
        return 2
    ids = [i.strip() for i in args.ids.split(",")] if args.ids else None
    report = asyncio.run(run_eval(args.labels, settings, ids=ids, from_json=args.from_json,
                                  concurrency=args.concurrency, out_csv=args.out))
    sys.stdout.write(report + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
