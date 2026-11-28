"""Arranca la UI local de Taste: `python ui.py [--port N] [--mock] [--replay verdicts.json] [--no-browser]`."""

from __future__ import annotations

import argparse
import logging
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

PORT_TRIES = 21  # el pedido y los 20 siguientes


def free_port(host: str, start: int) -> int:
    """Primer puerto libre desde `start` (hasta 20 más)."""
    for port in range(start, start + PORT_TRIES):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return port
    raise OSError(f"no free port in {start}-{start + PORT_TRIES - 1}")


def _open_when_ready(host: str, port: int, url: str) -> None:
    for _ in range(100):
        try:
            with socket.create_connection((host, port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.1)
    else:
        return
    webbrowser.open(url)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ui.py", description="Local web UI for the Taste verdict agent.")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--mock", action="store_true", help="keyless runs on fixtures (no network)")
    p.add_argument("--replay", type=Path, default=None, help="verdicts.json to replay without network")
    p.add_argument("--no-browser", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    import uvicorn

    from taste.config import load_settings
    from ui.replay import load_verdicts
    from ui.server import create_app

    replay = None
    if args.replay:
        try:
            replay = load_verdicts(args.replay)
        except (OSError, ValueError) as exc:
            sys.stderr.write(f"cannot read --replay file: {exc}\n")
            return 2
    settings = load_settings(use_mock_tools=True) if args.mock else load_settings()
    try:
        port = free_port(args.host, args.port)
    except OSError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    url = f"http://{args.host}:{port}"
    print(f"Taste UI: {url}" + (" (replay)" if replay else " (mock)" if args.mock else ""), flush=True)
    if not args.no_browser:
        threading.Thread(target=_open_when_ready, args=(args.host, port, url), daemon=True).start()
    config = uvicorn.Config(create_app(settings, replay=replay), host=args.host, port=port, log_level="warning")
    uvicorn.Server(config).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
