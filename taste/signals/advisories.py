"""Fuentes deterministas de riesgo: CISA KEV (vulnerabilidades explotadas) y HIBP (brechas por dominio).

- KEV: una entrada solo cuenta si su ``vendorProject`` coincide con el vendor (``vendor_name`` o
  ``parent_company``) normalizado (igualdad, o uno contiene al otro como palabra completa con >= 4
  caracteres no genéricos) Y su ``product`` comparte con el nombre del producto un token distintivo
  (>= 4 caracteres, fuera de la lista de genéricos). En una página corporativa o de portfolio basta el
  vendor. Si el vendor coincide y el producto no, no hay evidencia (Check ``vendor_other_products``).
  Como mucho 5 evidencias, las más recientes. Siempre ``-``/yellow.
- HIBP: brechas cuyo ``Domain`` es el dominio registrable del producto o de un dominio extra.
Las fuentes son independientes: un fallo de una no oculta la otra (queda como Check error).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from taste.config import Settings, now_iso
from taste.contracts import Check, CollectorResult, Evidence, ProductContext
from taste.http import PageStore, registrable_domain

log = logging.getLogger(__name__)

NAME = "advisories"
KEV_URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
NVD_URL = "https://nvd.nist.gov/vuln/detail/{cve}"
HIBP_URL = "https://haveibeenpwned.com/api/v3/breaches"
HIBP_WEB = "https://haveibeenpwned.com/PwnedWebsites#{name}"
MIN_TOKEN = 4
MAX_MATCHES = 5
_WORD = re.compile(r"\w+")
# Palabras que aparecen en miles de nombres de empresas o productos y no identifican a nadie.
GENERIC = frozenset({
    "software", "systems", "system", "group", "gmbh", "inc", "the", "cloud", "suite", "platform", "limited",
    "corporation", "company", "services", "solutions", "technologies", "technology", "international", "holding",
    "holdings", "europe", "global", "digital", "online", "tools", "apps", "web", "mobile", "multiple", "products",
    "product", "project", "projects", "professional", "office", "server", "servers", "manager", "engine",
    "enterprise", "standard", "edition", "client", "desktop", "business", "studio", "pro", "plus", "premium",
    "free", "lite", "core", "base", "data", "database", "network", "networks", "security", "secure", "access",
    "admin", "portal", "gateway", "mail", "email", "cloud", "device", "devices", "control", "center", "centre",
    "console", "framework", "library", "application", "applications", "agent", "service", "windows", "linux",
    "android", "apple", "mobile", "browser", "player", "viewer", "reader", "editor", "monitor", "monitoring",
    "management", "backup", "storage", "file", "files", "share", "sharing", "sync", "connect", "express",
    "universal", "advanced", "automation", "analytics", "intelligence", "assistant", "copilot", "labs", "lab",
    "team", "teams", "work", "workspace", "workflow", "collaboration", "document", "documents", "content",
    "identity", "remote", "support", "update", "updates", "install", "installer", "toolkit", "tool", "kit",
    "open", "source", "next", "new", "version", "series", "family", "module", "modules", "plugin", "plugins",
    "extension", "extensions", "interface", "api", "sdk", "runtime", "appliance", "firmware", "operating",
    "multiple", "unknown", "other", "various",
})
# Formas legales que se eliminan del vendor antes de comparar.
LEGAL_FORMS = frozenset({
    "gmbh", "inc", "incorporated", "ltd", "limited", "llc", "corp", "corporation", "ag", "sa", "plc", "bv",
    "co", "kg", "ug", "oy", "ab", "srl", "sarl", "pte", "pty", "nv",
})
_SA = re.compile(r"\bs\.\s?a\.?(?=\W|$)")


def name_tokens(*names: str | None) -> set[str]:
    """Tokens en minúsculas (>= 4 caracteres, sin genéricos) de los nombres dados."""
    tokens: set[str] = set()
    for name in names:
        if not name:
            continue
        for token in _WORD.findall(name.lower()):
            if len(token) >= MIN_TOKEN and token not in GENERIC:
                tokens.add(token)
    return tokens


def normalize_vendor(name: str | None) -> str:
    """Vendor en minúsculas, sin forma legal ni puntuación, con espacios simples."""
    if not name:
        return ""
    text = _SA.sub(" ", name.lower())
    words = [w for w in _WORD.findall(text) if w not in LEGAL_FORMS]
    return " ".join(words)


def _contains_words(haystack: str, needle: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack) is not None


def vendor_matches(kev_vendor: str, vendors: list[str]) -> bool:
    """Igualdad normalizada, o uno contiene al otro como palabra completa (>= 4 caracteres, no genérico)."""
    kev = normalize_vendor(kev_vendor)
    if not kev:
        return False
    for vendor in vendors:
        if kev == vendor and name_tokens(kev):
            return True
        short, long_ = sorted((kev, vendor), key=len)
        if len(short) >= MIN_TOKEN and _contains_words(long_, short) and name_tokens(short):
            return True
    return False


def _note(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    return type(exc).__name__


def _check(signal: str, status: str, scope: str, note: str | None = None, ids: list[str] | None = None) -> Check:
    return Check(
        collector=NAME, signal=signal, subject="product" if signal == "cve_exploited" else "company",
        status=status, scope=scope, note=note, evidence_ids=ids or [],  # type: ignore[arg-type]
    )


def _kev_evidence(page_store: PageStore, entry: dict[str, Any]) -> Evidence:
    cve = str(entry["cveID"])
    vendor = str(entry["vendorProject"])
    product = str(entry["product"])
    added = str(entry["dateAdded"])
    return Evidence(
        id=page_store.next_id(NAME), collector=NAME, category="risk", subject="product", signal="cve_exploited",
        value=cve, polarity="-", severity_hint="yellow",  # type: ignore[arg-type]
        url=NVD_URL.format(cve=quote(cve, safe="")),
        quote=f"cveID={cve}; vendorProject={vendor}; product={product}; dateAdded={added}"[:300],
        as_of=added, retrieved_at=now_iso(), method="deterministic", verified=True,
    )


async def _kev(ctx: ProductContext, page_store: PageStore, out: CollectorResult) -> None:
    vendors = [v for v in dict.fromkeys(normalize_vendor(n) for n in (ctx.vendor_name, ctx.parent_company)) if v]
    product_tokens = name_tokens(ctx.product_name)
    if not vendors:
        out.checks.append(_check("cve_exploited", "error", KEV_URL, "sin nombres comparables (solo genéricos)"))
        return
    try:
        body = await page_store.runtime.get_json(KEV_URL)
        entries = body.get("vulnerabilities") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            raise ValueError("KEV sin lista 'vulnerabilities'")
        vendor_hits = [
            e for e in entries if isinstance(e, dict) and vendor_matches(str(e.get("vendorProject", "")), vendors)
        ]
        if ctx.is_portfolio_or_corporate_page:
            hits = vendor_hits
        else:
            hits = [e for e in vendor_hits if name_tokens(str(e.get("product", ""))) & product_tokens]
        hits.sort(key=lambda e: str(e.get("dateAdded", "")), reverse=True)
        evidence = [_kev_evidence(page_store, e) for e in hits[:MAX_MATCHES]]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("CISA KEV no disponible (%s)", _note(exc))
        out.checks.append(_check("cve_exploited", "error", KEV_URL, _note(exc)))
        return
    if not evidence:
        note = "vendor_other_products" if vendor_hits else "sin coincidencias en CISA KEV"
        out.checks.append(_check("cve_exploited", "not_found", KEV_URL, note))
        return
    out.evidence.extend(evidence)
    out.checks.append(_check(
        "cve_exploited", "found", KEV_URL, f"{len(hits)} coincidencias; se citan {len(evidence)}",
        [ev.id for ev in evidence],
    ))


def _breach_evidence(page_store: PageStore, entry: dict[str, Any]) -> Evidence:
    name = str(entry["Name"])
    breach_date = str(entry["BreachDate"])
    pwn = entry["PwnCount"]
    return Evidence(
        id=page_store.next_id(NAME), collector=NAME, category="risk", subject="company", signal="data_breach",
        value=name, polarity="-", severity_hint="yellow",  # type: ignore[arg-type]
        url=HIBP_WEB.format(name=quote(name, safe="")),
        quote=f"Name={name}; BreachDate={breach_date}; PwnCount={pwn}"[:300],
        as_of=breach_date, retrieved_at=now_iso(), method="deterministic", verified=True,
    )


async def _hibp(ctx: ProductContext, page_store: PageStore, out: CollectorResult) -> None:
    domains = {d for d in {ctx.registrable_domain.lower(), *(registrable_domain(x) for x in ctx.extra_domains)} if d}
    try:
        body = await page_store.runtime.get_json(HIBP_URL)
        if not isinstance(body, list):
            raise ValueError("HIBP no devolvió una lista")
        hits = [
            b for b in body
            if isinstance(b, dict) and str(b.get("Domain", "")).lower().removeprefix("www.") in domains
        ]
        evidence = [_breach_evidence(page_store, b) for b in hits[:MAX_MATCHES]]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("HIBP no disponible (%s)", _note(exc))
        out.checks.append(_check("data_breach", "error", HIBP_URL, _note(exc)))
        return
    if not evidence:
        out.checks.append(_check("data_breach", "not_found", HIBP_URL, "sin brechas para el dominio"))
        return
    out.evidence.extend(evidence)
    out.checks.append(_check(
        "data_breach", "found", HIBP_URL, f"{len(hits)} brechas; se citan {len(evidence)}",
        [ev.id for ev in evidence],
    ))


async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult:
    """KEV y HIBP. Sin claves; la caché de la API evita pedir las listas en cada producto."""
    out = CollectorResult()
    await _kev(ctx, page_store, out)
    await _hibp(ctx, page_store, out)
    return out
