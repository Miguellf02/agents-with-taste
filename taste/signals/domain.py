"""Dominio del vendor: edad del registro (RDAP), ranking Tranco y sondas de subdominios de confianza.

Determinista, sin LLM. Por cada dominio registrable de ``ctx.vendor_domains()`` (máximo 3):

- RDAP (``https://rdap.org/domain/{d}``): ``domain_age_years`` con ``quote="registration=<fecha>"``.
  Menos de 1 año → ``-``/yellow; 10 años o más → ``+``; en medio, neutral. Si el registro no publica
  la fecha (p. ej. ``.de``) o responde 404 → ``Check(error, "registry_hides_dates")``, nunca ``not_found``.
- Tranco (``https://tranco-list.eu/api/ranks/domain/{d}``): ``tranco_rank`` con ``+`` si el mejor
  ranking está en el top 100k. Ausente (404) o fuera del top → ``Check(not_found)``: nunca negativo,
  porque un B2B de nicho es lo normal.

Sonda de subdominios (solo el dominio registrable, como mucho 5 peticiones con ``asyncio.gather``):
``status.``, ``trust.``, ``security.``, ``docs.``, ``help.``. Solo cuenta lo que devuelve 200 HTML:
``status_page`` (liveness, ``+``), ``trust_center`` (trust, ``+``) y ``docs_site`` (liveness, ``+``).
En la status page, el primer texto de incidente (incident|degraded|outage) se registra como
``security_incident`` ``-``/yellow. La detección es heurística: ignora frases tipo «no incidents».
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime

import httpx

from taste.config import Settings, now_iso
from taste.contracts import Category, Check, CollectorResult, Evidence, Polarity, ProductContext, Severity, Subject
from taste.http import Page, PageStore, registrable_domain

log = logging.getLogger(__name__)

NAME = "domain"
MAX_DOMAINS = 3
TRANCO_TOP = 100_000
YOUNG_YEARS = 1.0
OLD_YEARS = 10.0
RDAP_URL = "https://rdap.org/domain/{domain}"
TRANCO_API = "https://tranco-list.eu/api/ranks/domain/{domain}"
TRANCO_QUERY = "https://tranco-list.eu/query?domain={domain}"

# subdominio → (signal, category, subject). Trust y security comparten signal; help y docs también.
PROBES: dict[str, tuple[str, Category, Subject]] = {
    "status": ("status_page", "liveness", "product"),
    "trust": ("trust_center", "trust", "company"),
    "security": ("trust_center", "trust", "company"),
    "docs": ("docs_site", "liveness", "product"),
    "help": ("docs_site", "liveness", "product"),
}

_INCIDENT_RE = re.compile(r"\b(?:incidents?|degraded|outages?)\b", re.IGNORECASE)
_NEGATED_RE = re.compile(r"\b(?:no|without|zero)\b[\w\s]{0,15}$", re.IGNORECASE)


def registration_date(payload: object) -> date | None:
    """Fecha del evento ``registration`` del JSON RDAP, o None si el registro no la publica.

    Lanza ValueError si el payload no es un objeto o la fecha no es ISO.
    """
    if not isinstance(payload, dict):
        raise ValueError("RDAP: el payload no es un objeto JSON")
    for event in payload.get("events") or []:
        if isinstance(event, dict) and event.get("eventAction") == "registration" and event.get("eventDate"):
            return datetime.fromisoformat(str(event["eventDate"]).replace("Z", "+00:00")).date()
    return None


def best_tranco_rank(payload: object) -> int | None:
    """Mejor ranking del historial Tranco, o None si no hay ninguno. Lanza ValueError si el formato no cuadra."""
    if not isinstance(payload, dict):
        raise ValueError("Tranco: el payload no es un objeto JSON")
    ranks = payload.get("ranks") or []
    values = [r["rank"] for r in ranks if isinstance(r, dict) and isinstance(r.get("rank"), int)]
    return min(values) if values else None


def age_polarity(years: float) -> tuple[Polarity, Severity]:
    """Menos de 1 año → ``-``/yellow; 10 o más → ``+``/info; en medio, neutral/info."""
    if years < YOUNG_YEARS:
        return "-", "yellow"
    if years >= OLD_YEARS:
        return "+", "info"
    return "neutral", "info"


def incident_quote(text: str) -> str | None:
    """Primer fragmento literal de ``text`` que habla de un incidente en curso, o None."""
    for match in _INCIDENT_RE.finditer(text):
        before = text[max(0, match.start() - 20):match.start()]
        if _NEGATED_RE.search(before):
            continue
        start = max(0, match.start() - 80)
        end = min(len(text), match.end() + 120)
        return text[start:end].strip()[:300]
    return None


def _check(result: CollectorResult, signal: str, subject: Subject, scope: str, status: str, note: str | None = None) -> None:
    result.checks.append(Check(
        collector=NAME, signal=signal, subject=subject, scope=scope,
        status=status, note=note,  # type: ignore[arg-type]
    ))


def _evidence(page_store: PageStore, **fields: object) -> Evidence:
    return Evidence(
        id=page_store.next_id(NAME), collector=NAME, retrieved_at=now_iso(),
        method="deterministic", verified=True, **fields,  # type: ignore[arg-type]
    )


def _domains(ctx: ProductContext) -> list[str]:
    out: list[str] = []
    for d in ctx.vendor_domains():
        reg = registrable_domain(d)
        if reg and reg not in out:
            out.append(reg)
    return out[:MAX_DOMAINS]


async def _registration(domain: str, page_store: PageStore, settings: Settings, result: CollectorResult) -> None:
    url = RDAP_URL.format(domain=domain)
    try:
        registered = registration_date(await page_store.runtime.get_json(url))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            _check(result, "domain_age_years", "company", domain, "error", "registry_hides_dates")
        else:
            _check(result, "domain_age_years", "company", domain, "error", f"http_{exc.response.status_code}")
        return
    except httpx.HTTPError as exc:
        log.info("RDAP no disponible para %s (%s)", domain, type(exc).__name__)
        _check(result, "domain_age_years", "company", domain, "error", f"network:{type(exc).__name__}")
        return
    except ValueError:
        _check(result, "domain_age_years", "company", domain, "error", "format")
        return
    if registered is None:
        _check(result, "domain_age_years", "company", domain, "error", "registry_hides_dates")
        return
    years = (settings.today() - registered).days / 365.25
    polarity, severity = age_polarity(years)
    result.evidence.append(_evidence(
        page_store, category="identity", subject="company", signal="domain_age_years",
        value=round(years, 1), polarity=polarity, severity_hint=severity, url=url,
        quote=f"registration={registered.isoformat()}", as_of=registered.isoformat(),
    ))


async def _tranco(domain: str, page_store: PageStore, result: CollectorResult) -> None:
    url = TRANCO_API.format(domain=domain)
    try:
        best = best_tranco_rank(await page_store.runtime.get_json(url))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            _check(result, "tranco_rank", "company", domain, "not_found")
        else:
            _check(result, "tranco_rank", "company", domain, "error", f"http_{exc.response.status_code}")
        return
    except httpx.HTTPError as exc:
        log.info("Tranco no disponible para %s (%s)", domain, type(exc).__name__)
        _check(result, "tranco_rank", "company", domain, "error", f"network:{type(exc).__name__}")
        return
    except ValueError:
        _check(result, "tranco_rank", "company", domain, "error", "format")
        return
    if best is None or best > TRANCO_TOP:
        _check(result, "tranco_rank", "company", domain, "not_found", None if best is None else f"rank={best}")
        return
    result.evidence.append(_evidence(
        page_store, category="identity", subject="company", signal="tranco_rank", value=best,
        polarity="+", severity_hint="info", url=TRANCO_QUERY.format(domain=domain),
        quote=f"tranco_rank={best}",
    ))


async def _probe(domain: str, page_store: PageStore, result: CollectorResult) -> None:
    subs = list(PROBES)
    pages = await asyncio.gather(*(
        page_store.fetch(f"https://{sub}.{domain}/", collector=NAME, subject=PROBES[sub][2], probe=True) for sub in subs
    ))
    seen: set[str] = set()
    for sub, page in zip(subs, pages, strict=True):
        signal, category, subject = PROBES[sub]
        if page is None or page.status != 200 or "html" not in page.headers.get("content-type", ""):
            continue
        if signal in seen:
            continue
        seen.add(signal)
        _probe_evidence(page_store, result, signal, category, subject, page)


def _probe_evidence(
    page_store: PageStore, result: CollectorResult, signal: str, category: Category, subject: Subject, page: Page,
) -> None:
    text = page.text
    if not text:
        _check(result, signal, subject, page.final_url, "not_found", "empty_page")
        return
    note = "observed_availability_undated" if signal in ("status_page", "docs_site") else None
    result.evidence.append(_evidence(
        page_store, category=category, subject=subject, signal=signal, value=page.status,
        polarity="+", severity_hint="info", url=page.final_url, quote=text[:200].strip(), note=note,
    ))
    if signal != "status_page":
        return
    quote = incident_quote(text)
    if quote:
        result.evidence.append(_evidence(
            page_store, category="risk", subject="product", signal="security_incident", value=True,
            polarity="-", severity_hint="yellow", url=page.final_url, quote=quote,
        ))


async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult:
    """Edad RDAP, ranking Tranco y sondas de subdominios de confianza de cada dominio del vendor."""
    result = CollectorResult()
    for domain in _domains(ctx):
        await _registration(domain, page_store, settings, result)
        await _tranco(domain, page_store, result)
    await _probe(registrable_domain(ctx.registrable_domain), page_store, result)
    return result
