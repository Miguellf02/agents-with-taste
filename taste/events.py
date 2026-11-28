"""Bus de eventos opcional para la UI. Sin bus activo, todo es no-op: la CLI se comporta igual que antes.

La UI crea un `EventBus` por ejecución y lo activa con `RUN_BUS.set(bus)` en la tarea asyncio que corre el
pipeline (las subtareas heredan el contexto). El pipeline y la capa HTTP llaman a `emit(...)` y a los helpers de
abajo; nunca deciden nada a partir de los eventos.

Esquema (un dict por evento, siempre con `type`, `seq` y `ts`): ver UI_NOTES.md.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

from taste.contracts import Check, CollectorResult, Evidence

RUN_BUS: ContextVar[EventBus | None] = ContextVar("taste_run_bus", default=None)

# Sección de la UI por categoría de evidencia.
SECTION = {
    "identity": "Who's behind it", "ownership": "Who's behind it", "liveness": "Is it alive",
    "claims": "Do the claims hold", "commercial": "Do the claims hold", "risk": "Risk",
    "trust": "Trust & compliance", "looks": "Looks",
}
# Sección por colector cuando un check no trae categoría.
COLLECTOR_SECTION = {
    "fetch": "Who's behind it", "identify": "Who's behind it", "site": "Is it alive", "domain": "Who's behind it",
    "wayback": "Is it alive", "github": "Is it alive", "advisories": "Risk", "wikidata": "Who's behind it",
    "tavily": "Risk", "claims": "Do the claims hold", "commercial": "Do the claims hold", "followup": "Risk",
    "verify": "Do the claims hold",
}
_ARCHIVE = ("web.archive.org", "archive.org")
_REGISTRY = ("rdap.org", "wikidata.org", "tranco-list.eu", "crt.sh", "haveibeenpwned.com")
_API = ("api.github.com", "cisa.gov", "nvd.nist.gov", "hn.algolia.com")


class EventBus:
    """Eventos de una ejecución: se guardan todos (para reconectar y repetir) y se reparten a los suscriptores."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.events: list[dict[str, Any]] = []
        self.closed = False
        self._queues: set[asyncio.Queue[dict[str, Any] | None]] = set()
        self._seq = itertools.count(1)
        self._source_ids = itertools.count(1)

    def emit(self, type_: str, **data: Any) -> dict[str, Any]:
        event = {"type": type_, "seq": next(self._seq), "ts": round(time.time(), 3), **data}
        self.events.append(event)
        for queue in list(self._queues):
            queue.put_nowait(event)
        return event

    def subscribe(self, after_seq: int = 0) -> asyncio.Queue[dict[str, Any] | None]:
        """Cola con los eventos ya emitidos tras `after_seq` y los que vengan; None marca el final."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        for event in self.events:
            if event["seq"] > after_seq:
                queue.put_nowait(event)
        if self.closed:
            queue.put_nowait(None)
        else:
            self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        self._queues.discard(queue)

    def close(self) -> None:
        self.closed = True
        for queue in list(self._queues):
            queue.put_nowait(None)
        self._queues.clear()

    def next_source_id(self) -> str:
        return f"s{next(self._source_ids)}"


def active() -> bool:
    return RUN_BUS.get() is not None


def emit(type_: str, **data: Any) -> None:
    bus = RUN_BUS.get()
    if bus is not None:
        bus.emit(type_, **data)


def _domain(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def source_kind(url: str, vendor: bool = False) -> str:
    host = _domain(url)
    if vendor:
        return "vendor"
    if any(host == h or host.endswith("." + h) for h in _ARCHIVE):
        return "archive"
    if any(host == h or host.endswith("." + h) for h in _REGISTRY):
        return "registry"
    if any(host == h or host.endswith("." + h) for h in _API):
        return "api"
    return "news"


_ASKING_HOST = {
    "rdap.org": "When was the domain registered?", "web.archive.org": "How long has it been online?",
    "archive.org": "What did the site look like before?", "tranco-list.eu": "How widely used is it?",
    "api.github.com": "Is the code still maintained?", "cisa.gov": "Any actively exploited vulnerabilities?",
    "haveibeenpwned.com": "Any breaches on record?", "wikidata.org": "Who is the company behind it?",
    "crt.sh": "How old are its certificates?",
}
_ASKING_COLLECTOR = {
    "fetch": "Reading the page", "site": "Reading the page", "domain": "Checking the subdomain",
    "claims": "Checking the customer claims", "verify": "Checking the quote is on the page",
    "followup": "Following up", "tavily": "Reading a search result",
}


def asking_for(url: str, collector: str = "") -> str:
    """Frase corta de qué se le está preguntando a la fuente (para la fila del feed en vivo)."""
    host = _domain(url)
    for h, text in _ASKING_HOST.items():
        if host == h or host.endswith("." + h):
            return text
    return _ASKING_COLLECTOR.get(collector, "Reading the page")


def source_start(url: str, *, collector: str = "", kind: str | None = None, asking: str = "") -> str | None:
    """Emite `source.fetching` y devuelve su id (None si no hay bus)."""
    bus = RUN_BUS.get()
    if bus is None:
        return None
    sid = bus.next_source_id()
    bus.emit("source.fetching", id=sid, collector=collector, url=url, domain=_domain(url) or url,
             kind=kind or source_kind(url), asking=asking)
    return sid


def source_done(sid: str | None, *, http_status: int = 0, started: float = 0.0, size: int | None = None,
                cached: bool = False, error: str | None = None) -> None:
    if sid is None:
        return
    emit("source.done", id=sid, http_status=http_status, duration_ms=int((time.perf_counter() - started) * 1000),
         bytes=size, cached=cached, error=error)


# --- hallazgos -------------------------------------------------------------------------------------
_LABELS = {
    "domain_age_years": lambda v, q: f"Domain registered {v} years ago",
    "wayback_first_snapshot": lambda v, q: f"First archived in {v}",
    "wayback_years_active": lambda v, q: f"Archived in {v} different years",
    "tranco_rank": lambda v, q: f"Popularity rank #{v:,}" if isinstance(v, int) else f"Popularity rank {v}",
    "latest_dated_entry": lambda v, q: f"Latest dated entry {v}",
    "last_modified_header": lambda v, q: f"Site last modified {v}",
    "sitemap_latest_lastmod": lambda v, q: f"Sitemap updated {v}",
    "copyright_year": lambda v, q: f"Copyright year {v}",
    "legal_entity": lambda v, q: f"Legal entity: {v}",
    "vat_or_register": lambda v, q: f"Register / VAT: {v}",
    "eol_notice": lambda v, q: "End-of-life notice on the site",
    "cve_exploited": lambda v, q: f"Known exploited vulnerability {v}",
    "data_breach": lambda v, q: f"Breach on record: {v}",
    "inception_year": lambda v, q: f"Founded in {v}",
    "misleading_social_proof": lambda v, q: "Customer wall is mostly not customers",
    "borrowed_credibility": lambda v, q: "Shows another company's investor logos",
}


def _clip(text: str, n: int = 140) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def evidence_label(ev: Evidence) -> str:
    make = _LABELS.get(ev.signal)
    if make is not None and ev.value not in (None, "", True):
        try:
            return make(ev.value, ev.quote)
        except (TypeError, ValueError):
            pass
    if isinstance(ev.value, str) and ev.value and ev.method == "mini_model":
        return _clip(ev.value)
    return _clip(f"{ev.signal.replace('_', ' ').capitalize()}" + (f": {ev.value}" if ev.value not in (None, True, "") else ""))


def check_label(check: Check) -> str:
    what = check.signal.replace("_", " ")
    if check.status == "not_found":
        return _clip(f"Checked {what} — not there")
    reason = {"robots": "blocked by robots.txt", "timeout": "timed out", "js_rendered": "page needs JavaScript",
              "no_api_key": "no API key", "registry_hides_dates": "registry hides dates",
              "page_cap": "page limit reached"}.get(check.note or "", check.note or "error")
    return _clip(f"Couldn't check {what}: {reason}")


def emit_evidence(ev: Evidence) -> None:
    if not active():
        return
    emit("finding", collector=ev.collector, signal=ev.signal, label=evidence_label(ev), value=ev.value,
         status="found" if ev.verified else "error", polarity=ev.polarity, severity_hint=ev.severity_hint,
         category=ev.category, section=SECTION.get(ev.category, "Risk"), source_url=ev.url,
         domain=_domain(ev.url), quote=_clip(ev.quote, 300), as_of=ev.as_of, method=ev.method,
         verified=ev.verified, note=ev.note)


def emit_check(check: Check) -> None:
    if not active() or check.status == "found":
        return
    emit("finding", collector=check.collector, signal=check.signal, label=check_label(check), value=None,
         status=check.status, polarity="neutral", severity_hint="info", category=None,
         section=COLLECTOR_SECTION.get(check.collector, "Risk"), source_url=None, domain=None, quote=None,
         as_of=None, method="deterministic", verified=False, note=check.note, scope=_clip(check.scope, 160))


def emit_result(result: CollectorResult) -> None:
    if not active():
        return
    for ev in result.evidence:
        emit_evidence(ev)
    for check in result.checks:
        emit_check(check)


# --- fases y juez ----------------------------------------------------------------------------------
PHASE_LABEL = {
    "fetch": "Reading the vendor's site", "identify": "Working out who is behind it",
    "collect": "Checking what is hard to fake", "judge": "Weighing the evidence",
    "verify": "Verifying the sources", "write": "Writing the verdict",
}


def phase_start(phase: str) -> float:
    emit("phase.started", phase=phase, label=PHASE_LABEL.get(phase, phase))
    return time.perf_counter()


def phase_done(phase: str, started: float) -> None:
    emit("phase.done", phase=phase, duration_ms=int((time.perf_counter() - started) * 1000))


def emit_identity(ctx: Any) -> None:
    if not active():
        return
    emit("identity", product=ctx.product_name, description=ctx.product_description, vendor=ctx.vendor_name,
         parent=ctx.parent_company, category=ctx.category, sensitivity=ctx.sensitivity, domain=ctx.domain,
         final_url=ctx.final_url, confidence=ctx.identity_confidence)


def emit_citations(flags: list[Any], evidence: list[Evidence]) -> None:
    """Un `citation.checked` por fuente citada por los flags que sobreviven (ok) y por los que cayeron (no ok)."""
    if not active():
        return
    by_id = {e.id: e for e in evidence}
    seen: set[str] = set()
    for flag in flags:
        for eid in flag.evidence_ids:
            ev = by_id.get(eid)
            if ev is None or ev.url in seen:
                continue
            seen.add(ev.url)
            emit("citation.checked", source_url=ev.url, domain=_domain(ev.url), ok=bool(ev.verified))
