"""Paso 2b: ronda única de seguimiento (<= 4 búsquedas) cuando la primera pasada deja huecos o cambios de identidad.

Disparadores (§1.6): hallazgo EOL / legacy / renombre / adquisición / sucesor; ninguna evidencia de actividad
verificada y fechada en los últimos 18 meses; identidad poco fiable; entidad legal sin encontrar; o un hallazgo
decisivo (severidad roja) descartado por la verificación de citas. Una sola ronda, nunca se reabre.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit

from taste.config import Settings
from taste.contracts import Check, CollectorResult, Evidence, ProductContext
from taste.evidence import tavily
from taste.http import PageStore, registrable_domain

log = logging.getLogger(__name__)

NAME = "followup"
MAX_SEARCHES = 4
LIVENESS_MONTHS = 18

_STATUS_SIGNALS = (
    "eol_notice", "legacy_or_replaced", "rename", "acquisition", "ownership_change", "divestment", "successor_product",
)
_OWNERSHIP_TRIGGERS = ("acquisition", "ownership_change", "divestment")
# Señales fechadas que prueban actividad reciente real (disponibilidad sin fecha no basta para apagar el follow-up).
_DATED_LIVENESS_SIGNALS = frozenset({
    "latest_dated_entry", "sitemap_latest_lastmod", "release_recent", "release_activity", "github_activity",
})
_VERSION_PATH_RE = re.compile(r"/(?:v\d+(?:\.\d+)*|legacy)(?:/|$)", re.IGNORECASE)
_VERSION_TOKEN_RE = re.compile(r"\b(?:v(?:ersion)?\s*)?\d+(?:\.\d+)+\b|\bv\d+\b|\blegacy\b", re.IGNORECASE)

_T_SUCCESSOR = '"{product}" successor OR "replaced by" OR renamed OR formerly'
_T_OPERATOR = '"{product}" "{vendor}" "operated by" OR "owned by" OR "acquired by" OR "part of" {year}'
_T_OWNER_IMPACT = '"{product}" acquisition OR divestment support OR licensing OR roadmap OR continuity'
_T_RELEASE = '"{product}" latest release {year}'
_T_LEGAL = '"{vendor}" Impressum OR "registered office" OR "company number"'


@dataclass(frozen=True)
class _Search:
    query: str
    purpose: str
    signal: str
    subject: str = "product"
    vendor_first: bool = False  # buscar primero solo en los dominios del vendor


def _months_ago(today: date, months: int) -> date:
    total = today.year * 12 + (today.month - 1) - months
    year, month = divmod(total, 12)
    day = min(today.day, 28)
    return date(year, month + 1, day)


def _parse_iso(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _clean(name: str) -> str:
    return " ".join(name.replace('"', " ").split())


def _has_recent_liveness(evidence: list[Evidence], today: date) -> bool:
    """True solo con una señal fechada de actividad reciente (release, parche, changelog, sitemap, push)."""
    cutoff = _months_ago(today, LIVENESS_MONTHS)
    for ev in evidence:
        if not ev.verified or ev.polarity == "-":
            continue
        if ev.signal not in _DATED_LIVENESS_SIGNALS:
            continue
        when = _parse_iso(ev.as_of)
        if when is not None and when >= cutoff:
            return True
    return False


def find_triggers(ctx: ProductContext, evidence: list[Evidence], checks: list[Check], settings: Settings) -> list[str]:
    """Nombres de los disparadores activos, en orden estable y sin repetir."""
    triggers: list[str] = []
    verified = [e for e in evidence if e.verified]
    for signal in _STATUS_SIGNALS:
        if any(e.signal == signal for e in verified):
            triggers.append(signal)
    if not _has_recent_liveness(evidence, settings.today()):
        triggers.append("no_recent_liveness")
    if ctx.identity_confidence == "low":
        triggers.append("identity_low")
    legal_not_found = any(c.status == "not_found" and "legal_entity" in c.signal for c in checks)
    if legal_not_found and not ctx.is_open_source and not any(e.signal == "legal_entity" for e in verified):
        triggers.append("legal_entity_not_found")
    if any(e.severity_hint == "red" and not e.verified and e.note and "quote_not_found" in e.note for e in evidence):
        triggers.append("red_finding_discarded")
    return triggers


def _product_without_version(name: str) -> str:
    return " ".join(_VERSION_TOKEN_RE.sub(" ", _clean(name)).split())


def _discarded_red_query(evidence: list[Evidence], vendor: str, product: str) -> tuple[str, str] | None:
    for ev in evidence:
        if ev.severity_hint == "red" and not ev.verified and ev.note and "quote_not_found" in ev.note:
            subject = vendor if ev.subject == "company" else product
            hint = {
                "regulator_action": 'fined OR "consent order" OR "data protection authority"',
                "lawsuit": 'lawsuit OR "class action" OR court',
                "sanctions_russia": "Russia OR sanctions",
                "eol_notice": '"end of life" OR discontinued',
                "security_incident": 'breach OR "security incident"',
            }.get(ev.signal, ev.signal.replace("_", " "))
            return f'"{subject}" {hint}', ev.signal
    return None


def plan_searches(ctx: ProductContext, evidence: list[Evidence], triggers: list[str], settings: Settings,
                  already_done: set[str]) -> list[_Search]:
    """Hasta 4 búsquedas por prioridad, sin repetir las ya hechas ni entre sí."""
    vendor, product = _clean(ctx.vendor_name), _clean(ctx.product_name)
    year = str(settings.today().year)

    def fill(template: str) -> str:
        return template.replace("{vendor}", vendor).replace("{product}", product).replace("{year}", year)

    wanted: list[_Search] = []
    legacy = [t for t in triggers if t in ("eol_notice", "legacy_or_replaced", "rename", "successor_product")]
    if legacy:
        wanted.append(_Search(fill(_T_SUCCESSOR), "successor, rename or replacement of the product", "successor_product"))
    if "red_finding_discarded" in triggers:
        red = _discarded_red_query(evidence, vendor, product)
        if red:
            wanted.append(_Search(red[0], "independent source for a decisive finding that could not be verified",
                                  red[1], subject="company"))
    if any(t in triggers for t in _OWNERSHIP_TRIGGERS):
        wanted.append(_Search(fill(_T_OPERATOR), "who operates and owns the product today after ownership change",
                              "ownership_change", subject="company"))
        wanted.append(_Search(fill(_T_OWNER_IMPACT),
                              "what changed for buyers in support, licensing, roadmap or continuity",
                              "ownership_change", subject="product"))
    if any(_VERSION_PATH_RE.search(urlsplit(u).path or "") for u in (ctx.final_url, ctx.input.url)):
        bare = _product_without_version(ctx.product_name) or product
        wanted.append(_Search(f'"{bare}" {registrable_domain(ctx.final_url)}',
                              "the product under its current name, without the version or legacy path",
                              "successor_product"))
    if "no_recent_liveness" in triggers:
        wanted.append(_Search(fill(_T_RELEASE), "recent release or changelog activity", "release_activity",
                              vendor_first=True))
    if "legal_entity_not_found" in triggers:
        wanted.append(_Search(fill(_T_LEGAL), "legal entity and registered office of the vendor", "legal_entity",
                              subject="company"))
    if "identity_low" in triggers:
        wanted.append(_Search(fill(_T_SUCCESSOR), "successor, rename or replacement of the product", "successor_product"))
        wanted.append(_Search(fill(_T_OPERATOR), "who operates and owns the product today", "ownership_change",
                              subject="company"))

    plan: list[_Search] = []
    seen = set(already_done)
    for item in wanted:
        if item.query in seen:
            continue
        seen.add(item.query)
        plan.append(item)
    plan = plan[:MAX_SEARCHES]
    # La búsqueda "solo dominios del vendor" puede necesitar una segunda abierta: reserva hueco dentro del tope.
    if len(plan) == MAX_SEARCHES and any(item.vendor_first for item in plan):
        drop = next((i for i in range(len(plan) - 1, -1, -1) if not plan[i].vendor_first), None)
        if drop is not None:
            plan.pop(drop)
    return plan


async def _run_search(ctx: ProductContext, item: _Search, page_store: PageStore, settings: Settings,
                      ) -> tuple[list[tavily.SearchResult], list[Evidence] | None, str | None]:
    """Una búsqueda y su extracción P2. Devuelve (resultados, evidencia | None si P2 falló, nota de error)."""
    try:
        results: list[tavily.SearchResult] = []
        if item.vendor_first and ctx.vendor_domains():
            results = await tavily.search(page_store, settings, item.query, max_results=5,
                                          include_domains=ctx.vendor_domains())
        if not results:
            results = await tavily.search(page_store, settings, item.query, max_results=5)
    except tavily.SearchUnavailable as exc:
        return [], [], exc.note
    if not results:
        return [], [], None
    found = await tavily.try_extract_findings(
        ctx, item.query, item.purpose, results, page_store, settings, collector=NAME)
    return results, found, None


async def run_followup(ctx: ProductContext, evidence: list[Evidence], checks: list[Check], page_store: PageStore,
                       settings: Settings) -> tuple[CollectorResult, list[str]]:
    """Ronda única de seguimiento. Devuelve (resultado, disparadores); sin disparadores no busca nada."""
    triggers = find_triggers(ctx, evidence, checks, settings)
    if not triggers:
        return CollectorResult(), []
    plan = plan_searches(ctx, evidence, triggers, settings, page_store.queries_done)
    if not plan:
        return CollectorResult(), triggers

    outcomes = await asyncio.gather(*(_run_search(ctx, item, page_store, settings) for item in plan))

    out_evidence: list[Evidence] = []
    out_checks: list[Check] = []
    seen: set[tuple[str, str]] = set()
    unavailable: list[str] = []
    extraction_failed = False
    for item, (results, found, note) in zip(plan, outcomes, strict=True):
        if note is not None:
            unavailable.append(note)
            continue
        if not results:
            out_checks.append(Check(collector=NAME, signal=item.signal, subject=item.subject,  # type: ignore[arg-type]
                                    status="not_found", scope=item.query))
            continue
        if found is None:
            extraction_failed = True
            continue
        for ev in found:
            key = (ev.url, " ".join(ev.quote.lower().split()))
            if key not in seen:
                seen.add(key)
                out_evidence.append(ev)
    out_evidence = tavily.dedupe_ownership(out_evidence, ctx)
    if unavailable:
        out_checks.append(Check(collector=NAME, signal="followup_search", subject="product", status="error",
                                scope=f"{len(unavailable)}/{len(plan)} searches", note=unavailable[0]))
    if extraction_failed:
        out_checks.append(Check(collector=NAME, signal="followup_search", subject="product", status="error",
                                scope="P2 extraction", note="extraction_failed"))
    return CollectorResult(evidence=out_evidence, checks=out_checks), triggers
