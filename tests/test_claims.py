"""Pruebas de `taste.evidence.claims` sin red ni claves: HTTP, LLM y Tavily simulados."""

from __future__ import annotations

import httpx
import pytest

from taste import verify
from taste.evidence import claims, tavily
from taste.http import PageStore, Runtime
from taste.judge import llm

WALL_HTML = """<html><body><h1>Ledgerly</h1>
<section><h2>Trusted by</h2><div>
<img src="/i/a.png" alt="Acme Partner"><img src="/i/b.png" alt="Startup Programme 2024">
<img src="/i/c.png" alt="ISO 27001 badge"><img src="/i/globex-logo.png" alt="Globex"></div></section>
<section class="testimonials"><blockquote>Great tool, saves us hours every week. - Anna</blockquote></section>
</body></html>"""
PLAIN_HTML = "<html><body><h1>Ledgerly</h1><p>Bookkeeping for small businesses.</p></body></html>"


async def _store(live_settings, html: str):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    runtime = Runtime(live_settings, transport=httpx.MockTransport(handler))
    store = PageStore(runtime, ["ledgerly.example"])
    page = await store.fetch("https://ledgerly.example/", collector=claims.NAME)
    assert page is not None
    return runtime, store


def _output(**kw) -> claims.SocialProofOutput:
    base = dict(
        classifications=[
            claims.LogoClass(name="Acme Partner", kind="partner_or_programme"),
            claims.LogoClass(name="Startup Programme 2024", kind="partner_or_programme"),
            claims.LogoClass(name="ISO 27001 badge", kind="certification_or_award"),
            claims.LogoClass(name="Globex", kind="customer"),
        ],
        misleading=True,
        customer_names=["Globex"],
        issues=[claims.SocialIssue(
            issue="Wall presented as customers but mostly partner badges",
            quote="Trusted by Acme Partner Startup Programme 2024 ISO 27001 badge Globex")],
    )
    base.update(kw)
    return claims.SocialProofOutput(**base)


@pytest.fixture(autouse=True)
def _simple_quote_check(monkeypatch):
    # verify.quote_in_text lo implementa otro worker: aquí basta un substring.
    monkeypatch.setattr(verify, "quote_in_text", lambda q, t: bool(q) and q.lower() in (t or "").lower())

    async def no_search(*a, **k):
        return []

    monkeypatch.setattr(tavily, "search", no_search)


def _patch_llm(monkeypatch, out):
    calls = []

    async def fake(runtime, **kw):
        calls.append(kw)
        return out

    monkeypatch.setattr(llm, "call_structured", fake)
    return calls


async def test_muro_de_badges_es_misleading_verificado(live_settings, ctx, monkeypatch):
    calls = _patch_llm(monkeypatch, _output())
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    ev = [e for e in res.evidence if e.signal == "misleading_social_proof"]
    assert len(ev) == 1
    assert ev[0].verified and ev[0].severity_hint == "red" and ev[0].polarity == "-"
    assert ev[0].id.startswith("claims-") and ev[0].method == "mini_model" and ev[0].category == "claims"
    assert ev[0].url == "https://ledgerly.example/"
    assert "2026-11-27" in calls[0]["system"] and "Acme Partner" in calls[0]["user"]
    assert calls[0]["schema"] is claims.SocialProofOutput
    assert any(c.signal == "customer_confirmation" and c.status == "not_found" for c in res.checks)


async def test_cita_inventada_se_sustituye_por_el_texto_real_del_muro(live_settings, ctx, monkeypatch):
    out = _output(issues=[claims.SocialIssue(issue="misleading wall", quote="Trusted by Fortune 500 giants")])
    _patch_llm(monkeypatch, out)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    ev = next(e for e in res.evidence if e.signal == "misleading_social_proof")
    # la cita inventada nunca llega a la evidencia: se usa encabezado + alts del propio HTML
    assert "Fortune 500" not in ev.quote and "Acme Partner" in ev.quote
    assert ev.verified is True and ev.note is None


async def test_cita_con_etiquetas_del_input_se_limpia_y_verifica(live_settings, ctx, monkeypatch):
    copied = ("Logo wall 1 heading: Trusted by Logo wall 1 images (alt text / file name): "
              "Acme Partner | Startup Programme 2024 | ISO 27001 badge | Globex")
    _patch_llm(monkeypatch, _output(issues=[claims.SocialIssue(issue="misleading wall", quote=copied)]))
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    ev = next(e for e in res.evidence if e.signal == "misleading_social_proof")
    assert "Logo wall" not in ev.quote and "|" not in ev.quote
    assert ev.verified is True


def test_clean_quote_quita_etiquetas_y_separadores():
    assert claims._clean_quote("Logo wall 2 heading: Trusted by leading enterprises") == "Trusted by leading enterprises"
    assert claims._clean_quote("Testimonial blocks: 1. Great tool") == "Great tool"


async def test_sin_muro_ni_testimonios_not_found(live_settings, ctx, monkeypatch):
    calls = _patch_llm(monkeypatch, _output())
    runtime, store = await _store(live_settings, PLAIN_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    assert not res.evidence and not calls
    assert any(c.signal == "logo_wall" and c.status == "not_found" for c in res.checks)


async def test_llm_falla_check_error(live_settings, ctx, monkeypatch):
    _patch_llm(monkeypatch, None)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    assert not res.evidence
    assert any(c.status == "error" and c.note == "llm_failed" for c in res.checks)


async def test_misleading_se_descarta_si_la_mayoria_son_clientes(live_settings, ctx, monkeypatch):
    out = _output(classifications=[claims.LogoClass(name="Globex", kind="customer"),
                                   claims.LogoClass(name="Acme Partner", kind="customer"),
                                   claims.LogoClass(name="ISO 27001 badge", kind="certification_or_award")])
    _patch_llm(monkeypatch, out)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    assert not [e for e in res.evidence if e.signal == "misleading_social_proof"]


async def test_testimonios_debiles_y_confirmacion_de_clientes(live_settings, ctx, monkeypatch):
    out = _output(misleading=False, weak_testimonials=True, issues=[claims.SocialIssue(
        issue="first-name-only testimonial", quote="Great tool, saves us hours every week. - Anna")])
    _patch_llm(monkeypatch, out)
    searched = []

    async def fake_search(page_store, settings, query, **kw):
        searched.append((query, kw))
        return [tavily.SearchResult(url="https://news.example/globex", content="Globex uses Ledgerly")]

    async def fake_extract(ctx_, query, purpose, results, page_store, settings, *, collector):
        from taste.config import now_iso
        from taste.contracts import Evidence
        return [
            Evidence(id=page_store.next_id(collector), collector=collector, category="claims", subject="product",
                     signal="customer_confirmed", value="Globex", polarity="+", severity_hint="info",
                     url=results[0].url, quote="Globex uses Ledgerly", retrieved_at=now_iso(),
                     method="mini_model", verified=True),
            Evidence(id=page_store.next_id(collector), collector=collector, category="claims", subject="product",
                     signal="customer_confirmed", value="Globex", polarity="+", severity_hint="info",
                     url=results[0].url, quote="unverified mention", retrieved_at=now_iso(),
                     method="mini_model", verified=False, note="quote_not_found"),
        ]

    monkeypatch.setattr(tavily, "search", fake_search)
    monkeypatch.setattr(tavily, "try_extract_findings", fake_extract)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    weak = next(e for e in res.evidence if e.signal == "weak_testimonials")
    assert weak.severity_hint == "yellow" and weak.verified
    assert searched[0][0] == '"Ledgerly GmbH" "Globex"'
    assert searched[0][1]["exclude_domains"] == ["ledgerly.example"]
    verified_ids = [e.id for e in res.evidence if e.signal == "customer_confirmed" and e.verified]
    assert len(verified_ids) == 1
    check = next(c for c in res.checks if c.signal == "customer_confirmation")
    assert check.status == "found" and check.evidence_ids == verified_ids


async def test_busqueda_no_disponible_es_check_error(live_settings, ctx, monkeypatch):
    _patch_llm(monkeypatch, _output())

    async def broken(*a, **k):
        raise tavily.SearchUnavailable("no_api_key")

    monkeypatch.setattr(tavily, "search", broken)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    assert any(c.signal == "customer_confirmation" and c.status == "error" and c.note == "no_api_key"
               for c in res.checks)
    assert any(e.signal == "misleading_social_proof" for e in res.evidence)


async def test_valor_incluye_desglose_de_logos(live_settings, ctx, monkeypatch):
    _patch_llm(monkeypatch, _output())
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    ev = next(e for e in res.evidence if e.signal == "misleading_social_proof")
    assert isinstance(ev.value, str) and ev.value.startswith("3 of 4 logos")
    assert "Acme Partner (partner_or_programme)" in ev.value


async def test_confirmacion_p2_falla_es_error(live_settings, ctx, monkeypatch):
    _patch_llm(monkeypatch, _output(misleading=False))

    async def fake_search(page_store, settings, query, **kw):
        return [tavily.SearchResult(url="https://news.example/globex", content="Globex mention")]

    async def fake_extract(*a, **k):
        return None

    monkeypatch.setattr(tavily, "search", fake_search)
    monkeypatch.setattr(tavily, "try_extract_findings", fake_extract)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    check = next(c for c in res.checks if c.signal == "customer_confirmation")
    assert check.status == "error" and check.note == "extraction_failed" and check.evidence_ids == []


async def test_confirmacion_fuente_inaccesible_es_error(live_settings, ctx, monkeypatch):
    _patch_llm(monkeypatch, _output(misleading=False))

    async def fake_search(page_store, settings, query, **kw):
        return [tavily.SearchResult(url="https://news.example/globex", content="Globex mention")]

    async def fake_extract(ctx_, query, purpose, results, page_store, settings, *, collector):
        from taste.config import now_iso
        from taste.contracts import Evidence
        return [Evidence(id=page_store.next_id(collector), collector=collector, category="claims", subject="product",
                         signal="customer_confirmation", value="Globex", polarity="+", severity_hint="info",
                         url=results[0].url, quote="Globex uses Ledgerly", retrieved_at=now_iso(),
                         method="mini_model", verified=False, note="source_unavailable")]

    monkeypatch.setattr(tavily, "search", fake_search)
    monkeypatch.setattr(tavily, "try_extract_findings", fake_extract)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    check = next(c for c in res.checks if c.signal == "customer_confirmation")
    assert check.status == "error" and check.note == "source_unavailable" and check.evidence_ids == []


async def test_confirmacion_no_verificada_marca_check_not_found(live_settings, ctx, monkeypatch):
    _patch_llm(monkeypatch, _output(misleading=False))

    async def fake_search(page_store, settings, query, **kw):
        return [tavily.SearchResult(url="https://news.example/globex", content="Globex mention")]

    async def fake_extract(ctx_, query, purpose, results, page_store, settings, *, collector):
        from taste.config import now_iso
        from taste.contracts import Evidence
        return [Evidence(id=page_store.next_id(collector), collector=collector, category="claims", subject="product",
                         signal="customer_confirmation", value="Globex", polarity="+", severity_hint="info",
                         url=results[0].url, quote="unverified quote", retrieved_at=now_iso(),
                         method="mini_model", verified=False, note="quote_not_found")]

    monkeypatch.setattr(tavily, "search", fake_search)
    monkeypatch.setattr(tavily, "try_extract_findings", fake_extract)
    runtime, store = await _store(live_settings, WALL_HTML)
    try:
        res = await claims.collect(ctx, store, live_settings)
    finally:
        await runtime.aclose()
    check = next(c for c in res.checks if c.signal == "customer_confirmation")
    assert check.status == "not_found" and check.evidence_ids == []
