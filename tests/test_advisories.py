"""Fuentes de riesgo deterministas (CISA KEV y HIBP) con transporte falso y datos sintéticos."""

from __future__ import annotations

from typing import Any

import httpx

from taste.contracts import ProductContext
from taste.http import PageStore, Runtime
from taste.signals import advisories

KEV_PATH = "/sites/default/files/feeds/known_exploited_vulnerabilities.json"
KEV_ENTRIES = [
    {"cveID": "CVE-2026-0101", "vendorProject": "Ledgerly", "product": "Ledgerly Desk", "dateAdded": "2026-02-10"},
    {"cveID": "CVE-2025-0102", "vendorProject": "Ledgerly Inc.", "product": "Ledgerly Sync", "dateAdded": "2025-05-01"},
    {"cveID": "CVE-2026-0103", "vendorProject": "Northwind", "product": "Router OS", "dateAdded": "2026-01-01"},
]


def _handler(kev: Any, hibp: Any, kev_status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.cisa.gov":
            if kev_status != 200:
                return httpx.Response(kev_status, json={"message": "error sintético"})
            return httpx.Response(200, json=kev)
        if request.url.host == "haveibeenpwned.com":
            return httpx.Response(200, json=hibp)
        return httpx.Response(404)
    return handler


async def _run(handler, settings, ctx: ProductContext):
    runtime = Runtime(settings, transport=httpx.MockTransport(handler))
    store = PageStore(runtime, ["ledgerly.example"])
    try:
        return await advisories.collect(ctx, store, settings)
    finally:
        await runtime.aclose()


async def test_kev_coincidencia_cita_cve_con_tope_y_orden(ctx, live_settings):
    result = await _run(_handler({"vulnerabilities": KEV_ENTRIES}, []), live_settings, ctx)

    kev = [e for e in result.evidence if e.signal == "cve_exploited"]
    assert [e.value for e in kev] == ["CVE-2026-0101", "CVE-2025-0102"]  # las más recientes primero
    first = kev[0]
    assert first.polarity == "-"
    assert first.severity_hint == "yellow"
    assert first.category == "risk"
    assert first.subject == "product"
    assert first.url == "https://nvd.nist.gov/vuln/detail/CVE-2026-0101"
    assert first.quote == "cveID=CVE-2026-0101; vendorProject=Ledgerly; product=Ledgerly Desk; dateAdded=2026-02-10"
    assert first.as_of == "2026-02-10"
    assert all(e.severity_hint != "red" for e in result.evidence)
    breach_check = [c for c in result.checks if c.signal == "data_breach"]
    assert breach_check[0].status == "not_found"


async def test_kev_generico_no_coincide(ctx, live_settings):
    generic_ctx = ctx.model_copy(update={
        "vendor_name": "Acme Software GmbH", "product_name": "Cloud Platform Suite",
    })
    kev = {"vulnerabilities": [
        {"cveID": "CVE-2026-0200", "vendorProject": "Software Systems Group", "product": "Cloud Platform",
         "dateAdded": "2026-03-01"},
    ]}

    result = await _run(_handler(kev, []), live_settings, generic_ctx)

    assert [e for e in result.evidence if e.signal == "cve_exploited"] == []
    kev_check = [c for c in result.checks if c.signal == "cve_exploited"]
    assert kev_check[0].status == "not_found"


async def test_hibp_coincidencia_por_dominio(ctx, live_settings):
    hibp = [
        {"Name": "LedgerlyLeak", "Domain": "ledgerly.example", "BreachDate": "2024-05-01", "PwnCount": 1200},
        {"Name": "OtherSite", "Domain": "other.example", "BreachDate": "2023-01-01", "PwnCount": 5},
    ]

    result = await _run(_handler({"vulnerabilities": []}, hibp), live_settings, ctx)

    breaches = [e for e in result.evidence if e.signal == "data_breach"]
    assert len(breaches) == 1
    breach = breaches[0]
    assert breach.polarity == "-"
    assert breach.severity_hint == "yellow"
    assert breach.url == "https://haveibeenpwned.com/PwnedWebsites#LedgerlyLeak"
    assert breach.quote == "Name=LedgerlyLeak; BreachDate=2024-05-01; PwnCount=1200"
    assert breach.as_of == "2024-05-01"
    assert [c.status for c in result.checks if c.signal == "cve_exploited"] == ["not_found"]
    assert [c.status for c in result.checks if c.signal == "data_breach"] == ["found"]


async def test_error_de_kev_no_oculta_hibp(ctx, live_settings):
    hibp = [{"Name": "LedgerlyLeak", "Domain": "ledgerly.example", "BreachDate": "2024-05-01", "PwnCount": 1}]

    result = await _run(_handler({}, hibp, kev_status=500), live_settings, ctx)

    kev_check = [c for c in result.checks if c.signal == "cve_exploited"]
    assert kev_check[0].status == "error"
    assert [e.signal for e in result.evidence] == ["data_breach"]


def _kev_only(entries: list[dict[str, str]]) -> dict[str, Any]:
    return {"vulnerabilities": entries}


async def test_kev_vendor_generico_no_hereda_cve_de_grande(ctx, live_settings):
    generic_ctx = ctx.model_copy(update={"vendor_name": "Project Labs", "product_name": "Project Planner"})
    kev = _kev_only([
        {"cveID": "CVE-2026-0300", "vendorProject": "Bigcorp", "product": "Bigcorp Project",
         "dateAdded": "2026-03-01"},
        {"cveID": "CVE-2026-0301", "vendorProject": "Project", "product": "Project Server",
         "dateAdded": "2026-03-02"},
    ])

    result = await _run(_handler(kev, []), live_settings, generic_ctx)

    assert [e for e in result.evidence if e.signal == "cve_exploited"] == []
    assert [c.status for c in result.checks if c.signal == "cve_exploited"] == ["not_found"]


async def test_kev_mismo_vendor_otro_producto_sin_evidencia(ctx, live_settings):
    kev = _kev_only([
        {"cveID": "CVE-2026-0400", "vendorProject": "Ledgerly", "product": "Warehouse Appliance",
         "dateAdded": "2026-04-01"},
    ])

    result = await _run(_handler(kev, []), live_settings, ctx)

    assert result.evidence == []
    check = [c for c in result.checks if c.signal == "cve_exploited"][0]
    assert check.status == "not_found"
    assert check.note == "vendor_other_products"
    assert check.evidence_ids == []


async def test_kev_vendor_y_producto_dan_evidencia(ctx, live_settings):
    kev = _kev_only([
        {"cveID": "CVE-2026-0500", "vendorProject": "LEDGERLY, Inc.", "product": "Ledgerly Desk",
         "dateAdded": "2026-05-01"},
        {"cveID": "CVE-2026-0501", "vendorProject": "Otherco", "product": "Ledgerly Desk",
         "dateAdded": "2026-05-02"},
    ])

    result = await _run(_handler(kev, []), live_settings, ctx)

    assert [e.value for e in result.evidence] == ["CVE-2026-0500"]
    assert [c.status for c in result.checks if c.signal == "cve_exploited"] == ["found"]


async def test_kev_pagina_corporativa_basta_el_vendor(ctx, live_settings):
    corp_ctx = ctx.model_copy(update={"is_portfolio_or_corporate_page": True})
    kev = _kev_only([
        {"cveID": "CVE-2026-0600", "vendorProject": "Ledgerly", "product": "Warehouse Appliance",
         "dateAdded": "2026-06-01"},
        {"cveID": "CVE-2026-0601", "vendorProject": "Otherco", "product": "Ledgerly Desk",
         "dateAdded": "2026-06-02"},
    ])

    result = await _run(_handler(kev, []), live_settings, corp_ctx)

    assert [e.value for e in result.evidence] == ["CVE-2026-0600"]


async def test_kev_vendor_contenido_como_palabra_completa(ctx, live_settings):
    multi_ctx = ctx.model_copy(update={"vendor_name": "Acme Ledgerly Holding AG", "parent_company": None})
    kev = _kev_only([
        {"cveID": "CVE-2026-0700", "vendorProject": "Ledgerly", "product": "Ledgerly Desk",
         "dateAdded": "2026-07-01"},
        {"cveID": "CVE-2026-0701", "vendorProject": "Ledgerlyx", "product": "Ledgerly Desk",
         "dateAdded": "2026-07-02"},
    ])

    result = await _run(_handler(kev, []), live_settings, multi_ctx)

    assert [e.value for e in result.evidence] == ["CVE-2026-0700"]


def test_normalize_vendor_quita_formas_legales():
    assert advisories.normalize_vendor("Foo Bar GmbH") == "foo bar"
    assert advisories.normalize_vendor("Foo, S.A.") == "foo"
    assert advisories.normalize_vendor("Foo Corp.") == "foo"
