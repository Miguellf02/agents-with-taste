"""Señales comerciales deterministas (§1.7.7): precios, licencia y modelo de cobro por tokens o créditos.

Solo usa páginas ya descargadas del vendor. Cada evidencia cita literalmente (±150 caracteres) la página donde
aparece, así que es `deterministic` y `verified=True`.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

from taste.config import Settings, now_iso
from taste.contracts import Check, CollectorResult, Evidence, ProductContext
from taste.http import Page, PageStore

NAME = "commercial"
log = logging.getLogger(__name__)

_CONTEXT = 150
_PRICING_PATH_RE = re.compile(r"/(pricing|prices?|preise|preis|plans?|tarife|kosten|pricing-plans)(/|$|\.|-)", re.I)
_PRICING_LINK_RE = re.compile(r"^\s*(pricing|prices?|plans?( (&|and) pricing)?|preise|tarife)\s*$", re.I)
_PRICING_WORD_RE = re.compile(r"pricing|preise|plans", re.I)
_PRICE_RE = re.compile(
    r"(?:[€$£]\s?\d[\d.,]*|\b\d[\d.,]*\s?(?:€|\$|£|EUR\b|USD\b|GBP\b)|\b(?:EUR|USD|GBP)\s?\d[\d.,]*)"
)
_CONTACT_SALES_RE = re.compile(
    r"contact (?:our )?sales|talk to sales|request (?:a )?(?:quote|pricing)|get a quote|preis auf anfrage"
    r"|pricing on request|kontaktieren sie (?:unseren )?vertrieb",
    re.I,
)
_NONCOMMERCIAL_RE = re.compile(
    r"non-?commercial|private use only|free for personal use|nur f(?:ü|ue)r private|for personal use only", re.I
)
_OPEN_SOURCE_RE = re.compile(
    r"\b(?:AGPL|GPL)(?:-?v?[23](?:\.\d)?)?\b|\bMIT[ -]licen[sc]e[d]?\b|\blicen[sc]ed under (?:the )?MIT\b"
    r"|\bApache(?:[ -]licen[sc]e)?(?:,? ?(?:version )?2\.0)?\b"
)
_TOKEN_RE = re.compile(
    r"\b(?:tokens?|credits?)\b[^.\n]{0,40}?(?:\bper\b|\ba\b|/)\s*(?:day|month|Tag|Monat)\b"
    r"|\b(?:daily|monthly) (?:tokens?|credits?)\b",
    re.I,
)


def _snippet(text: str, start: int, end: int) -> str:
    """Cita literal de ±150 caracteres alrededor de la coincidencia, recortada a <= 300 y a límites de palabra."""
    lo, hi = max(0, start - _CONTEXT), min(len(text), end + _CONTEXT)
    if lo > 0:
        nxt = text.find(" ", lo)
        lo = nxt + 1 if 0 <= nxt < start else lo
    if hi < len(text):
        prv = text.rfind(" ", end, hi)
        hi = prv if prv > end else hi
    snippet = text[lo:hi].strip()
    if len(snippet) > 300:
        offset = max(0, start - lo - 100)
        snippet = text[lo:hi].strip()[offset:offset + 300]
    return snippet


def _is_pricing_page(page: Page) -> bool:
    path = urlsplit(page.final_url).path or "/"
    if _PRICING_PATH_RE.search(path):
        return True
    return path != "/" and bool(_PRICING_WORD_RE.search(page.title or "")) and bool(_PRICE_RE.search(page.text))


def _find(pages: list[Page], regex: re.Pattern[str]) -> tuple[Page, re.Match[str]] | None:
    for page in pages:
        match = regex.search(page.text)
        if match:
            return page, match
    return None


def _ev(page_store: PageStore, page: Page, signal: str, value: str | bool, polarity: str, severity: str,
        quote: str) -> Evidence:
    return Evidence(
        id=page_store.next_id(NAME), collector=NAME, category="commercial", subject="product", signal=signal,
        value=value, polarity=polarity, severity_hint=severity, url=page.final_url, quote=quote,  # type: ignore[arg-type]
        as_of=None, retrieved_at=now_iso(), method="deterministic", verified=True,
    )


def _check(signal: str, status: str, scope: str, ids: list[str] | None = None, note: str | None = None) -> Check:
    return Check(collector=NAME, signal=signal, subject="product", status=status,  # type: ignore[arg-type]
                 scope=scope, note=note, evidence_ids=ids or [])


async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult:
    """Página de precios, precios visibles, licencia y cobro por tokens/créditos en las páginas del vendor."""
    result = CollectorResult()
    pages = page_store.vendor_pages()
    scope = f"{len(pages)} páginas del vendor"
    pricing_pages = [p for p in pages if _is_pricing_page(p)]
    # La página de precios va primero: es donde mejor se leen precios y cobro por tokens.
    ordered = [*pricing_pages, *(p for p in pages if p not in pricing_pages)]

    # Página de precios
    if pricing_pages:
        page = pricing_pages[0]
        match = _PRICING_WORD_RE.search(page.text) or re.search(r"\S+", page.text)
        quote = _snippet(page.text, match.start(), match.end()) if match else ""
        if quote:
            ev = _ev(page_store, page, "pricing_page", page.final_url, "neutral", "info", quote)
            result.evidence.append(ev)
            result.checks.append(_check("pricing_page", "found", scope, [ev.id]))
        else:
            result.checks.append(_check("pricing_page", "found", scope, note="página sin texto citable"))
    else:
        linked = None
        for page in pages:
            for href, text in page.links:
                if _PRICING_LINK_RE.match(text) and text in page.text:
                    linked = (page, href, text)
                    break
            if linked:
                break
        if linked:
            page, href, text = linked
            idx = page.text.find(text)
            ev = _ev(page_store, page, "pricing_page", href, "neutral", "info",
                     _snippet(page.text, idx, idx + len(text)))
            result.evidence.append(ev)
            result.checks.append(_check("pricing_page", "found", scope, [ev.id], note="enlazada, no descargada"))
        else:
            result.checks.append(_check("pricing_page", "not_found", scope))

    # Precios visibles o solo "contact sales"
    prices = _find(ordered, _PRICE_RE)
    if prices:
        page, m = prices
        ev = _ev(page_store, page, "prices_visible", m.group(0).strip(), "neutral", "info",
                 _snippet(page.text, m.start(), m.end()))
        result.evidence.append(ev)
        result.checks.append(_check("prices_visible", "found", scope, [ev.id]))
    else:
        contact = _find(ordered, _CONTACT_SALES_RE)
        if contact:
            page, m = contact
            ev = _ev(page_store, page, "contact_sales_only", True, "neutral", "info",
                     _snippet(page.text, m.start(), m.end()))
            result.evidence.append(ev)
            result.checks.append(_check("prices_visible", "not_found", scope, [ev.id], note="solo contacto comercial"))
        else:
            result.checks.append(_check("prices_visible", "not_found", scope))

    # Licencia
    rules = (
        ("noncommercial_license", _NONCOMMERCIAL_RE, "-", "yellow"),
        ("open_source_license", _OPEN_SOURCE_RE, "neutral", "info"),
    )
    for signal, regex, polarity, severity in rules:
        hit = _find(ordered, regex)
        if hit:
            page, m = hit
            ev = _ev(page_store, page, signal, m.group(0).strip(), polarity, severity,
                     _snippet(page.text, m.start(), m.end()))
            result.evidence.append(ev)
            result.checks.append(_check(signal, "found", scope, [ev.id]))
        else:
            result.checks.append(_check(signal, "not_found", scope))

    # Cobro por tokens o créditos
    hit = _find(ordered, _TOKEN_RE)
    if hit:
        page, m = hit
        ev = _ev(page_store, page, "token_pricing", m.group(0).strip(), "-", "yellow",
                 _snippet(page.text, m.start(), m.end()))
        result.evidence.append(ev)
        result.checks.append(_check("token_pricing", "found", scope, [ev.id]))
    else:
        result.checks.append(_check("token_pricing", "not_found", scope))
    return result
