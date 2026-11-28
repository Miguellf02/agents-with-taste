"""Capa de línea de comandos compartida por `Agent.py` y `python -m taste`.

Es la única capa que escribe en stderr: líneas de progreso y la tabla resumen. Nunca imprime claves.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import sys
from pathlib import Path

from taste.config import Settings, load_settings
from taste.contracts import ProductInput

log = logging.getLogger(__name__)

DEFAULT_OUT = Path("out/verdicts.csv")


def _err(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def progress(domain: str, msg: str) -> None:
    _err(f"[{domain}] {msg}")


def _norm_url(raw: str) -> str:
    raw = raw.strip()
    return raw if raw.lower().startswith(("http://", "https://")) else "https://" + raw


def read_inputs(arg: str) -> list[ProductInput]:
    """URL suelta, `.csv` con columna `url` (id/product/vendor como pistas) o `.txt` con una URL por línea."""
    if arg.lower().startswith(("http://", "https://")):
        return [ProductInput(id="1", position=0, url=arg.strip())]
    path = Path(arg)
    if not path.exists():
        raise FileNotFoundError(f"input not found: {arg}")
    items: list[ProductInput] = []
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                low = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                if not low.get("url"):
                    continue
                pos = len(items)
                items.append(ProductInput(
                    id=low.get("id") or str(pos + 1), position=pos, url=_norm_url(low["url"]),
                    hint_product=low.get("product") or None, hint_vendor=low.get("vendor") or None,
                ))
        return items
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        pos = len(items)
        items.append(ProductInput(id=str(pos + 1), position=pos, url=_norm_url(line)))
    return items


def summary_table(verdicts: list) -> str:  # list[Verdict]
    from taste.http import host_of

    rows = [("id", "domain", "overall", "G/Y/R", "runtime", "failed")]
    for v in verdicts:
        rows.append((v.id, host_of(v.url)[:30], v.overall,
                     f"{len(v.flags_green)}/{len(v.flags_yellow)}/{len(v.flags_red)}", f"{v.runtime_s:.0f}s",
                     "yes" if v.failed else ""))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)) for r in rows)


def _settings(
    mock: bool, no_cache: bool, concurrency: int | None, budget: float | None, session_judge: Path | None = None
) -> Settings:
    overrides: dict[str, object] = {}
    if session_judge:
        overrides["session_judge_dir"] = session_judge
    if mock:
        overrides["use_mock_tools"] = True
    if no_cache:
        overrides["use_cache"] = False
    if concurrency:
        overrides["max_concurrency"] = concurrency
    if budget:
        overrides["soft_budget_s"] = budget
    return load_settings(**overrides)


def run_batch(inputs: list[ProductInput], settings: Settings, out_csv: Path, report: bool = True) -> int:
    from taste.output import verdict_file
    from taste.pipeline import run_products

    if not settings.use_mock_tools and settings.anthropic_api_key is None and settings.session_judge_dir is None:
        _err("ANTHROPIC_API_KEY is missing: copy .env.example to .env and fill it in, or run with --mock.")
        return 2
    if not inputs:
        _err("no URLs in input")
        return 2
    if not settings.use_mock_tools and settings.tavily_api_key is None:
        _err("warning: TAVILY_API_KEY missing - off-site search collectors will be skipped")
    verdicts = asyncio.run(run_products(inputs, settings, out_csv=out_csv, progress=progress))
    csv_path, json_path = verdict_file.write_outputs(verdicts, out_csv)
    if report:
        try:
            from taste.output.report_html import write_report

            write_report(verdicts, csv_path.with_name("report.html"))
        except Exception as exc:  # noqa: BLE001 - el informe HTML es un extra
            log.warning("informe HTML no generado: %s", type(exc).__name__)
    _err("\n" + summary_table(verdicts))
    _err(f"\nwrote {csv_path} and {json_path}")
    return 0


def retry_failed(json_in: Path, settings: Settings, out_csv: Path, report: bool = True) -> int:
    """Re-ejecuta solo las filas `failed=true` y reescribe ambos archivos en orden de entrada."""
    from taste.output import verdict_file
    from taste.pipeline import run_products

    previous = verdict_file.read_json(json_in)
    todo = [
        ProductInput(
            id=v.id, position=v.position, url=v.url,
            hint_product=v.hint_product if v.hint_product is not None else (v.context.input.hint_product if v.context else None),
            hint_vendor=v.hint_vendor if v.hint_vendor is not None else (v.context.input.hint_vendor if v.context else None),
        )
        for v in previous if v.failed
    ]
    if not todo:
        _err("no failed rows to retry")
        verdict_file.write_outputs(previous, out_csv)
        return 0
    if not settings.use_mock_tools and settings.anthropic_api_key is None and settings.session_judge_dir is None:
        _err("ANTHROPIC_API_KEY is missing: copy .env.example to .env and fill it in, or run with --mock.")
        return 2
    fresh = {v.position: v for v in asyncio.run(run_products(todo, settings, progress=progress))}
    merged = [fresh.get(v.position, v) for v in previous]
    csv_path, _json_path = verdict_file.write_outputs(merged, out_csv)
    if report:
        try:
            from taste.output.report_html import write_report

            write_report(merged, csv_path.with_name("report.html"))
        except Exception as exc:  # noqa: BLE001 - el informe HTML es un extra
            log.warning("informe HTML no generado: %s", type(exc).__name__)
    _err("\n" + summary_table(merged))
    return 0


def doctor(settings: Settings) -> int:
    """Comprueba claves y alcanza cada proveedor una vez. Exit 0 solo si lo obligatorio está bien."""

    async def check() -> list[tuple[str, str]]:
        import httpx

        out: list[tuple[str, str]] = []
        if settings.anthropic_api_key is None:
            out.append(("ANTHROPIC_API_KEY", "missing (required)"))
        else:
            try:
                import anthropic

                client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key.get_secret_value(), max_retries=0)
                await client.models.retrieve(settings.judge_model)
                out.append(("ANTHROPIC_API_KEY", f"ok ({settings.judge_model} reachable)"))
            except Exception as exc:  # noqa: BLE001
                out.append(("ANTHROPIC_API_KEY", f"error: {type(exc).__name__}"))
        if settings.tavily_api_key is None:
            out.append(("TAVILY_API_KEY", "missing (required for off-site search)"))
        else:
            try:
                from tavily import AsyncTavilyClient

                await AsyncTavilyClient(api_key=settings.tavily_api_key.get_secret_value()).search("example", max_results=1)
                out.append(("TAVILY_API_KEY", "ok"))
            except Exception as exc:  # noqa: BLE001
                out.append(("TAVILY_API_KEY", f"error: {type(exc).__name__}"))
        out.append(("GITHUB_TOKEN", "ok (set)" if settings.github_token else "missing (optional)"))
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": settings.user_agent}) as client:
            for name, url in (("rdap.org", "https://rdap.org/domain/example.com"),
                              ("web.archive.org", "https://web.archive.org/cdx/search/cdx?url=example.com&limit=1")):
                try:
                    r = await client.get(url, follow_redirects=True)
                    out.append((name, f"ok (HTTP {r.status_code})" if r.status_code < 500 else f"error (HTTP {r.status_code})"))
                except httpx.HTTPError as exc:
                    out.append((name, f"error: {type(exc).__name__}"))
        return out

    results = asyncio.run(check())
    for name, status in results:
        _err(f"{name:20} {status}")
    required_ok = all(not s.startswith(("missing (required", "error")) for n, s in results
                      if n in ("ANTHROPIC_API_KEY", "TAVILY_API_KEY"))
    if not required_ok:
        _err("fill the missing keys in .env (copy from .env.example), or use --mock")
    return 0 if required_ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="Agent.py", description="Agents with Taste: Green/Yellow/Red verdicts with sourced flags.")
    p.add_argument("input", nargs="?", help="URL, .txt (one URL per line) or .csv with a url column")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="CSV path (JSON goes next to it)")
    p.add_argument("--mock", action="store_true", help="keyless run on fixtures")
    p.add_argument("--doctor", action="store_true", help="check .env keys and providers")
    p.add_argument("--concurrency", type=int, default=None)
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--budget-seconds", type=float, default=None, help="soft budget per product (hard cap = +120 s)")
    p.add_argument("--retry-failed", type=Path, default=None, help="verdicts.json whose failed rows are re-run")
    p.add_argument("--no-report", action="store_true", help="skip out/report.html")
    p.add_argument("--session-judge", type=Path, default=None,
                   help="no API judge: read <id>.judge.json from DIR (writes <id>.request.json when missing)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, stream=sys.stderr,
                        format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    settings = _settings(args.mock, args.no_cache, args.concurrency, args.budget_seconds, args.session_judge)
    if args.doctor:
        return doctor(settings)
    if args.retry_failed:
        return retry_failed(args.retry_failed, settings, args.out, report=not args.no_report)
    if not args.input:
        build_parser().print_usage(sys.stderr)
        return 2
    try:
        inputs = read_inputs(args.input)
    except (FileNotFoundError, ValueError) as exc:
        _err(str(exc))
        return 2
    return run_batch(inputs, settings, args.out, report=not args.no_report)
