"""Pruebas de `taste.evidence.commercial` sin red: páginas sintéticas descargadas con transporte falso."""

from __future__ import annotations

import httpx

from taste.evidence import commercial
from taste.http import PageStore, Runtime


async def _collect(live_settings, ctx, pages: dict[str, str]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        body = pages.get(request.url.path)
        if body is None:
            return httpx.Response(404, text="nope")
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    runtime = Runtime(live_settings, transport=httpx.MockTransport(handler))
    store = PageStore(runtime, ["ledgerly.example"])
    try:
        for path in pages:
            assert await store.fetch(f"https://ledgerly.example{path}", collector="commercial") is not None
        return await commercial.collect(ctx, store, live_settings), store
    finally:
        await runtime.aclose()


def _by_signal(res, signal):
    return [e for e in res.evidence if e.signal == signal]


async def test_pricing_con_precios_visibles(live_settings, ctx):
    pages = {"/": "<html><body><h1>Ledgerly</h1></body></html>",
             "/pricing": "<html><title>Pricing</title><body><h1>Pricing</h1><p>Pro plan 29 EUR per user.</p></body></html>"}
    res, store = await _collect(live_settings, ctx, pages)
    page = _by_signal(res, "pricing_page")[0]
    assert page.url == "https://ledgerly.example/pricing" and page.verified and page.method == "deterministic"
    assert page.id.startswith("commercial-")
    price = _by_signal(res, "prices_visible")[0]
    assert "29 EUR" in price.quote and price.url.endswith("/pricing") and price.severity_hint == "info"
    assert store.text_for(price.url) and price.quote in store.text_for(price.url)
    assert any(c.signal == "pricing_page" and c.status == "found" for c in res.checks)


async def test_contact_sales_only(live_settings, ctx):
    pages = {"/pricing": "<html><body><h1>Pricing</h1><p>Enterprise only. Contact sales for a custom plan.</p></body></html>"}
    res, _ = await _collect(live_settings, ctx, pages)
    assert not _by_signal(res, "prices_visible")
    cs = _by_signal(res, "contact_sales_only")[0]
    assert cs.polarity == "neutral" and "Contact sales" in cs.quote


async def test_licencia_no_comercial_y_open_source(live_settings, ctx):
    pages = {"/": "<html><body><p>Free for personal use. Non-commercial use only.</p>"
                  "<p>The core is licensed under the MIT license on GitHub.</p></body></html>"}
    res, _ = await _collect(live_settings, ctx, pages)
    nc = _by_signal(res, "noncommercial_license")[0]
    assert nc.polarity == "-" and nc.severity_hint == "yellow" and nc.verified
    oss = _by_signal(res, "open_source_license")[0]
    assert oss.severity_hint == "info" and "MIT" in oss.quote


async def test_token_pricing(live_settings, ctx):
    pages = {"/pricing": "<html><body><h1>Pricing</h1><p>Starter includes 1,000 credits per month.</p></body></html>"}
    res, _ = await _collect(live_settings, ctx, pages)
    tp = _by_signal(res, "token_pricing")[0]
    assert tp.polarity == "-" and tp.severity_hint == "yellow" and "credits per month" in tp.quote


async def test_sin_pricing_not_found(live_settings, ctx):
    pages = {"/": "<html><body><h1>Ledgerly</h1><p>Bookkeeping for small businesses.</p></body></html>"}
    res, _ = await _collect(live_settings, ctx, pages)
    assert not res.evidence
    assert any(c.signal == "pricing_page" and c.status == "not_found" for c in res.checks)
