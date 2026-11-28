"""Colector Wikidata: identidad, propiedad y tamaño del vendor (determinista, API pública).

Busca candidatos por el nombre del vendor y acepta solo el que declara como web oficial (P856) un dominio
registrable de ``ctx.vendor_domains()``. Lee P571 (fundación), P749/P127 (matriz/propietario), P159 (sede) y
P1128 (empleados). Sin candidato con web coincidente, ``Check(not_found)``.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from taste.config import Settings, now_iso
from taste.contracts import Check, CollectorResult, Evidence, ProductContext
from taste.http import PageStore, registrable_domain

log = logging.getLogger(__name__)

NAME = "wikidata"
SEARCH_URL = "https://www.wikidata.org/w/api.php"
ENTITY_URL = "https://www.wikidata.org/wiki/Special:EntityData/{qid}.json"
ITEM_URL = "https://www.wikidata.org/wiki/{qid}"
CANDIDATES = 3
MATURE_YEARS = 10
_TIME = re.compile(r"^([+-]?)(\d{4,})-")


def _note(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    return type(exc).__name__


def _check(status: str, scope: str, note: str | None = None, ids: list[str] | None = None) -> Check:
    return Check(
        collector=NAME, signal="wikidata_identity", subject="company", status=status,  # type: ignore[arg-type]
        scope=scope, note=note, evidence_ids=ids or [],
    )


def _candidate_ids(search: Any) -> list[str]:
    if not isinstance(search, dict) or not isinstance(search.get("search"), list):
        raise ValueError("respuesta de búsqueda sin lista 'search'")
    qids: list[str] = []
    for item in search["search"]:
        qid = item.get("id") if isinstance(item, dict) else None
        if isinstance(qid, str) and re.fullmatch(r"Q\d+", qid):
            qids.append(qid)
    return qids[:CANDIDATES]


def _entity(payload: Any, qid: str) -> dict[str, Any]:
    entities = payload.get("entities") if isinstance(payload, dict) else None
    entity = entities.get(qid) if isinstance(entities, dict) else None
    if not isinstance(entity, dict):
        raise ValueError(f"EntityData sin {qid}")
    return entity


def _claim_values(entity: dict[str, Any], prop: str) -> list[Any]:
    """Valores ``datavalue.value`` de las declaraciones de ``prop`` (las ``novalue`` se omiten)."""
    claims = entity.get("claims", {})
    if not isinstance(claims, dict):
        raise ValueError("claims mal formado")
    values: list[Any] = []
    for claim in claims.get(prop, []) or []:
        snak = claim.get("mainsnak") if isinstance(claim, dict) else None
        datavalue = snak.get("datavalue") if isinstance(snak, dict) else None
        if isinstance(datavalue, dict):
            values.append(datavalue.get("value"))
    return values


def _official_site(entity: dict[str, Any], vendor_sites: set[str]) -> str | None:
    """Primer P856 cuyo dominio registrable es un dominio del vendor, o None."""
    for value in _claim_values(entity, "P856"):
        if isinstance(value, str) and registrable_domain(value) in vendor_sites:
            return value
    return None


def _label(payload: dict[str, Any], qid: str) -> str:
    """Etiqueta en inglés si el propio JSON la trae; si no, el QID."""
    entities = payload.get("entities", {})
    ent = entities.get(qid) if isinstance(entities, dict) else None
    labels = ent.get("labels") if isinstance(ent, dict) else None
    en = labels.get("en") if isinstance(labels, dict) else None
    if isinstance(en, dict) and isinstance(en.get("value"), str):
        return en["value"]
    return qid


def _ref_ids(entity: dict[str, Any], prop: str) -> list[str]:
    refs: list[str] = []
    for value in _claim_values(entity, prop):
        if isinstance(value, dict) and isinstance(value.get("id"), str):
            refs.append(value["id"])
    return refs


def _build_evidence(
    page_store: PageStore, payload: dict[str, Any], entity: dict[str, Any], qid: str, site: str, today_year: int,
) -> list[Evidence]:
    """Evidencias de un candidato aceptado. Lanza ValueError/KeyError si el JSON no tiene la forma esperada."""
    url = ITEM_URL.format(qid=qid)
    out: list[Evidence] = []

    def add(signal: str, category: str, polarity: str, value: Any, quote: str, as_of: str | None) -> None:
        out.append(Evidence(
            id=page_store.next_id(NAME), collector=NAME, category=category, subject="company",  # type: ignore[arg-type]
            signal=signal, value=value, polarity=polarity, severity_hint="info",  # type: ignore[arg-type]
            url=url, quote=quote[:300], as_of=as_of, retrieved_at=now_iso(), method="deterministic", verified=True,
        ))

    add("wikidata_official_site", "identity", "+", registrable_domain(site), f"P856={site}", None)

    for raw in _claim_values(entity, "P571")[:1]:
        time = raw.get("time") if isinstance(raw, dict) else None
        match = _TIME.match(time) if isinstance(time, str) else None
        if match is None:
            raise ValueError("P571 sin fecha legible")
        year = int(match.group(2)) * (-1 if match.group(1) == "-" else 1)
        mature = today_year - year >= MATURE_YEARS
        add("inception_year", "identity", "+" if mature else "neutral", year, f"P571={time}", str(year))

    for prop, signal, category in (("P749", "parent_company", "ownership"), ("P127", "owned_by", "ownership")):
        for ref in _ref_ids(entity, prop):
            label = _label(payload, ref)
            add(signal, category, "neutral", label, f"{prop}={label}", None)

    for ref in _ref_ids(entity, "P159"):
        label = _label(payload, ref)
        add("headquarters", "identity", "neutral", label, f"P159={label}", None)

    for raw in _claim_values(entity, "P1128")[:1]:
        amount = raw.get("amount") if isinstance(raw, dict) else None
        if not isinstance(amount, str):
            raise ValueError("P1128 sin cantidad")
        add("headcount", "identity", "neutral", int(amount), f"P1128={amount}", None)
    return out


async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult:
    """Ficha de Wikidata del vendor, aceptada solo con P856 de un dominio del vendor."""
    out = CollectorResult()
    vendor_sites = {registrable_domain(d) for d in ctx.vendor_domains()}
    try:
        qids: list[str] = []
        for term in dict.fromkeys(t for t in (ctx.vendor_name, ctx.parent_company, ctx.product_name) if t):
            search = await page_store.runtime.get_json(
                SEARCH_URL,
                params={
                    "action": "wbsearchentities", "search": term, "language": "en", "type": "item",
                    "limit": CANDIDATES, "format": "json",
                },
            )
            qids += [q for q in _candidate_ids(search) if q not in qids]
        if not qids:
            out.checks.append(_check("not_found", SEARCH_URL, "sin candidatos en Wikidata para el nombre del vendor"))
            return out
        for qid in qids:
            payload = await page_store.runtime.get_json(ENTITY_URL.format(qid=qid))
            entity = _entity(payload, qid)
            site = _official_site(entity, vendor_sites)
            if site is None:
                continue
            evidence = _build_evidence(page_store, payload, entity, qid, site, settings.today().year)
            out.evidence.extend(evidence)
            out.checks.append(_check("found", ITEM_URL.format(qid=qid), None, [ev.id for ev in evidence]))
            return out
        out.checks.append(_check(
            "not_found", SEARCH_URL,
            f"{len(qids)} candidatos, ninguno con P856 de un dominio del vendor",
        ))
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("Wikidata no disponible (%s)", _note(exc))
        out.checks.append(_check("error", SEARCH_URL, _note(exc)))
    return out
