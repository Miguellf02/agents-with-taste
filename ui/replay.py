"""Reproducción sin red: sintetiza la secuencia de eventos de una ejecución a partir de un `Verdict` guardado.

La secuencia usa los mismos helpers de `taste.events` que el pipeline (`emit_evidence`, `emit_check`,
`emit_identity`, `emit_citations`) capturándolos en un bus temporal, así los dicts de `finding`, `identity` y
`citation.checked` son idénticos a los de una ejecución real. `run.started` y `run.done` los emite el servidor.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pydantic import TypeAdapter

from taste import events
from taste.contracts import Verdict

log = logging.getLogger(__name__)

PHASES = ("fetch", "identify", "collect", "judge", "verify", "write")
DEFAULT_DELAY: tuple[float, float] = (0.06, 0.4)  # segundos, con jitter
_FLAG_URLS = re.compile(r"\[(https?://[^\]\s]+)\]")
_VERDICTS = TypeAdapter(list[Verdict])

Step = tuple[str, dict[str, Any], bool]  # (tipo, datos, lento)


def load_verdicts(path: Path | str) -> list[Verdict]:
    """Lee un `verdicts.json` (lista de `Verdict`) o un `ui_runs/<id>.json` (con clave `verdict`)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = [raw["verdict"]] if raw.get("verdict") else []
    if not isinstance(raw, list):
        raise ValueError(f"{path}: se esperaba una lista de veredictos")
    verdicts = _VERDICTS.validate_python(raw)
    if not verdicts:
        raise ValueError(f"{path}: no hay veredictos que reproducir")
    return verdicts


def _capture(fn: Callable[..., None], *args: Any) -> list[tuple[str, dict[str, Any]]]:
    """Ejecuta un helper de `taste.events` contra un bus temporal y devuelve (tipo, datos) sin seq ni ts."""
    bus = events.EventBus("capture")
    token = events.RUN_BUS.set(bus)
    try:
        fn(*args)
    finally:
        events.RUN_BUS.reset(token)
    return [(e["type"], {k: v for k, v in e.items() if k not in ("type", "seq", "ts")}) for e in bus.events]


def _cited_flags(verdict: Verdict) -> list[Any]:
    """Un objeto con `evidence_ids` por flag, a partir de las URLs entre corchetes del texto."""
    by_url: dict[str, list[str]] = {}
    for ev in verdict.evidence:
        by_url.setdefault(ev.url, []).append(ev.id)
    flags = []
    for text in [*verdict.flags_red, *verdict.flags_yellow, *verdict.flags_green]:
        ids = [i for url in _FLAG_URLS.findall(text) for i in by_url.get(url, [])]
        if ids:
            flags.append(SimpleNamespace(evidence_ids=ids))
    return flags


def _identity(verdict: Verdict) -> Any:
    ctx = verdict.context
    if ctx is not None:
        return ctx
    domain = events._domain(verdict.url)
    return SimpleNamespace(
        product_name=verdict.product, product_description="", vendor_name=verdict.vendor, parent_company=None,
        category="", sensitivity="normal", domain=domain, final_url=verdict.url, identity_confidence="medium",
    )


def script(verdict: Verdict, rng: random.Random | None = None) -> list[Step]:
    """Secuencia plausible de eventos (sin run.started / run.done) para un veredicto."""
    rng = rng or random.Random(verdict.url)
    steps: list[Step] = []

    def add(type_: str, slow: bool = False, **data: Any) -> None:
        steps.append((type_, data, slow))

    def phase(name: str, body: Callable[[], None]) -> None:
        add("phase.started", phase=name, label=events.PHASE_LABEL[name])
        body()
        add("phase.done", phase=name, duration_ms=rng.randint(80, 2400))

    def fetch() -> None:
        sid = f"s{len(steps)}"
        add("source.fetching", True, id=sid, collector="site", url=verdict.url, domain=events._domain(verdict.url),
            kind="vendor", asking=events.asking_for(verdict.url, "site"))
        add("source.done", id=sid, http_status=200, duration_ms=rng.randint(120, 900),
            bytes=rng.randint(20_000, 200_000), cached=False, error=None)

    def identify() -> None:
        for type_, data in _capture(events.emit_identity, _identity(verdict)):
            add(type_, **data)

    def collect() -> None:
        by_url: dict[str, list[Any]] = {}
        for ev in verdict.evidence:
            by_url.setdefault(ev.url, []).append(ev)
        for n, (url, items) in enumerate(by_url.items(), start=1):
            sid = f"r{n}"
            collector = items[0].collector
            add("source.fetching", True, id=sid, collector=collector, url=url, domain=events._domain(url),
                kind=events.source_kind(url), asking=events.asking_for(url, collector))
            add("source.done", id=sid, http_status=200, duration_ms=rng.randint(60, 1500),
                bytes=rng.randint(2_000, 120_000), cached=rng.random() < 0.2, error=None)
            for ev in items:
                for type_, data in _capture(events.emit_evidence, ev):
                    add(type_, True, **data)
        for check in verdict.checks:
            for type_, data in _capture(events.emit_check, check):
                add(type_, True, **data)

    def judge() -> None:
        add("verdict.draft", overall=verdict.overall)

    def verify() -> None:
        for type_, data in _capture(events.emit_citations, _cited_flags(verdict), verdict.evidence):
            add(type_, True, **data)

    for name, body in zip(PHASES, (fetch, identify, collect, judge, verify, lambda: None), strict=True):
        phase(name, body)
    return steps


async def play(
    bus: events.EventBus, verdict: Verdict, delay: tuple[float, float] = DEFAULT_DELAY, rng: random.Random | None = None
) -> Verdict:
    """Emite la secuencia en `bus` con retrasos con jitter (0, 0 en tests) y devuelve el veredicto."""
    rng = rng or random.Random()
    lo, hi = delay
    for type_, data, slow in script(verdict, random.Random(verdict.url)):
        pause = rng.uniform(lo, hi) if slow else rng.uniform(lo / 2, lo)
        if pause > 0:
            await asyncio.sleep(pause)
        bus.emit(type_, **data)
    return verdict
