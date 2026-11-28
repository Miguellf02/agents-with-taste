"""Colector de dominio (RDAP, Tranco, sondas de subdominios). Sin red: HTTP falso con httpx.MockTransport."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx

from taste.http import PageStore, Runtime
from taste.signals import domain
from taste.verify import quote_in_text

HTML = {"content-type": "text/html; charset=utf-8"}


def _router(routes: dict[str, tuple[int, dict[str, str], str]]):
    """Handler que responde según host+ruta. Lo no listado es 404 (robots.txt incluido)."""
    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.host + request.url.path
        status, headers, body = routes.get(key, (404, {}, ""))
        return httpx.Response(status, headers=headers, text=body)
    return handler


@asynccontextmanager
async def _store(settings, routes, vendors=("ledgerly.example",)):
    runtime = Runtime(settings, transport=httpx.MockTransport(_router(routes)))
    try:
        yield PageStore(runtime, list(vendors))
    finally:
        await runtime.aclose()


def _rdap(registration: str | None) -> tuple[int, dict[str, str], str]:
    events = [{"eventAction": "last changed", "eventDate": "2025-01-01T00:00:00Z"}]
    if registration:
        events.append({"eventAction": "registration", "eventDate": registration})
    return 200, {"content-type": "application/rdap+json"}, json.dumps({"events": events})


def _tranco(rank: int) -> tuple[int, dict[str, str], str]:
    body = {"domain": "ledgerly.example", "ranks": [{"date": "2026-11-20", "rank": rank}]}
    return 200, {"content-type": "application/json"}, json.dumps(body)


async def test_rdap_con_fecha_antigua_y_tranco_presente(ctx, settings):
    routes = {
        "rdap.org/domain/ledgerly.example": _rdap("2010-05-01T00:00:00Z"),
        "tranco-list.eu/api/ranks/domain/ledgerly.example": _tranco(4321),
    }
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)

    age = next(e for e in result.evidence if e.signal == "domain_age_years")
    assert age.id == "domain-1"
    assert age.collector == "domain"
    assert age.category == "identity"
    assert age.subject == "company"
    assert age.polarity == "+"
    assert age.quote == "registration=2010-05-01"
    assert age.as_of == "2010-05-01"
    assert age.url == "https://rdap.org/domain/ledgerly.example"
    assert age.verified is True and age.method == "deterministic"

    tranco = next(e for e in result.evidence if e.signal == "tranco_rank")
    assert tranco.polarity == "+"
    assert tranco.value == 4321
    assert tranco.url == "https://tranco-list.eu/query?domain=ledgerly.example"
    assert not [c for c in result.checks if c.signal == "tranco_rank"]


async def test_dominio_muy_reciente_es_amarillo(ctx, settings):
    routes = {"rdap.org/domain/ledgerly.example": _rdap("2026-06-01T00:00:00Z")}
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)

    age = next(e for e in result.evidence if e.signal == "domain_age_years")
    assert (age.polarity, age.severity_hint) == ("-", "yellow")


async def test_rdap_sin_fecha_es_error_registry_hides_dates(ctx, settings):
    routes = {
        "rdap.org/domain/ledgerly.example": _rdap(None),
        "tranco-list.eu/api/ranks/domain/ledgerly.example": _tranco(4321),
    }
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)

    assert not [e for e in result.evidence if e.signal == "domain_age_years"]
    check = next(c for c in result.checks if c.signal == "domain_age_years")
    assert (check.status, check.note) == ("error", "registry_hides_dates")


async def test_rdap_404_tambien_es_registry_hides_dates(ctx, settings):
    async with _store(settings, {}) as store:
        result = await domain.collect(ctx, store, settings)

    check = next(c for c in result.checks if c.signal == "domain_age_years")
    assert (check.status, check.note) == ("error", "registry_hides_dates")


async def test_tranco_ausente_es_not_found_y_nunca_negativo(ctx, settings):
    routes = {"rdap.org/domain/ledgerly.example": _rdap("2015-01-01T00:00:00Z")}
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)

    assert not [e for e in result.evidence if e.signal == "tranco_rank"]
    check = next(c for c in result.checks if c.signal == "tranco_rank")
    assert check.status == "not_found"


async def test_sonda_con_status_page_e_incidente(ctx, settings):
    status_text = (
        "<html><head><title>Ledgerly status</title></head><body>"
        "<h1>Ledgerly status</h1><p>No incidents reported today.</p>"
        "<div class='incident'>Degraded performance on the invoicing API since 09:14 UTC.</div>"
        "</body></html>"
    )
    routes = {
        "status.ledgerly.example/": (200, HTML, status_text),
        "docs.ledgerly.example/": (200, HTML, "<html><body><p>Ledgerly API reference guide.</p></body></html>"),
    }
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)
        status_page = store.pages["https://status.ledgerly.example/"]

    status = next(e for e in result.evidence if e.signal == "status_page")
    assert status.category == "liveness" and status.polarity == "+"
    assert status.url == "https://status.ledgerly.example/"
    assert quote_in_text(status.quote, status_page.text)

    incident = next(e for e in result.evidence if e.signal == "security_incident")
    assert (incident.polarity, incident.severity_hint, incident.category) == ("-", "yellow", "risk")
    assert "Degraded performance" in incident.quote
    assert quote_in_text(incident.quote, status_page.text)

    docs = next(e for e in result.evidence if e.signal == "docs_site")
    assert docs.url == "https://docs.ledgerly.example/"
    assert not [c for c in result.checks if c.signal == "trust_center"]


async def test_error_500_en_rdap_es_check_error(ctx, settings):
    routes = {
        "rdap.org/domain/ledgerly.example": (500, {}, "boom"),
        "tranco-list.eu/api/ranks/domain/ledgerly.example": _tranco(900),
    }
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)

    check = next(c for c in result.checks if c.signal == "domain_age_years")
    assert (check.status, check.note) == ("error", "http_500")
    assert [e.signal for e in result.evidence] == ["tranco_rank"]


async def test_respuesta_rdap_mal_formada_es_check_error_format(ctx, settings):
    routes = {"rdap.org/domain/ledgerly.example": (200, {"content-type": "application/json"}, "<html>")}
    async with _store(settings, routes) as store:
        result = await domain.collect(ctx, store, settings)

    check = next(c for c in result.checks if c.signal == "domain_age_years")
    assert (check.status, check.note) == ("error", "format")


async def test_sonda_encuentra_docs_con_ocho_paginas_previas_sin_page_cap(ctx, settings):
    routes = {
        **{f"ledgerly.example/p{i}": (200, HTML, f"<html><body><p>p{i}</p></body></html>") for i in range(8)},
        "docs.ledgerly.example/": (200, HTML, "<html><body><p>Ledgerly developer docs.</p></body></html>"),
    }
    async with _store(settings, routes) as store:
        for i in range(8):
            assert (await store.fetch(f"https://ledgerly.example/p{i}")).ok
        result = await domain.collect(ctx, store, settings)
        assert not [c for c in store.checks if c.note == "page_cap"]
    assert any(e.signal == "docs_site" for e in result.evidence)
