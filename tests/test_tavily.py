"""Tests de `taste.evidence.tavily` sin red ni claves: cliente Tavily, LLM y verificación falsos."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from taste import verify
from taste.evidence import tavily
from taste.evidence.tavily import ExtractionOutput, Finding, SearchResult, SearchUnavailable
from taste.http import PageStore, Runtime
from taste.judge import llm

FILLER = "Lorem ipsum dolor sit amet. " * 200  # > 1500 caracteres de relleno


class FakeTavily:
    """Sustituye a AsyncTavilyClient. `responses`: consulta -> dict de respuesta (o excepción)."""

    calls: list[dict] = []
    responses: dict[str, object] = {}
    default: object = {"results": []}
    keys: list[str] = []

    def __init__(self, api_key: str | None = None) -> None:
        FakeTavily.keys.append(api_key or "")

    async def search(self, query: str, **kwargs):
        FakeTavily.calls.append({"query": query, **kwargs})
        out = FakeTavily.responses.get(query, FakeTavily.default)
        if isinstance(out, Exception):
            raise out
        return out

    async def extract(self, urls, **kwargs):
        FakeTavily.calls.append({"extract": urls, **kwargs})
        out = FakeTavily.responses.get("extract", FakeTavily.default)
        if isinstance(out, Exception):
            raise out
        return out


def finding(**over) -> Finding:
    base = dict(
        source_url="https://news.example/a", quote="Ledgerly GmbH was fined by the regulator",
        signal="regulator_action", value="fine", summary="Regulator fined the vendor", category="risk",
        subject="company", polarity="-", severity_hint="red", as_of=None, same_entity=True,
    )
    base.update(over)
    return Finding(**base)


@pytest.fixture(autouse=True)
def fake_tavily(monkeypatch):
    FakeTavily.calls, FakeTavily.responses, FakeTavily.default, FakeTavily.keys = [], {}, {"results": []}, []
    monkeypatch.setattr(tavily, "AsyncTavilyClient", FakeTavily)

    async def simple_verify(evidence, page_store, allowed_urls=None):
        """Verificación mínima: substring normalizado sobre el texto registrado."""
        text = page_store.text_for(evidence.url) or ""
        ok = " ".join(evidence.quote.lower().split()) in " ".join(text.lower().split())
        note = evidence.note if ok else "quote_not_found"
        return evidence.model_copy(update={"verified": ok, "note": note})

    monkeypatch.setattr(verify, "verify_finding", simple_verify)


@pytest.fixture
def keyed(live_settings):
    return live_settings.model_copy(update={"tavily_api_key": SecretStr("tvly-test-key")})


@pytest.fixture
async def store(keyed):
    runtime = Runtime(keyed)
    yield PageStore(runtime, ["ledgerly.example"])
    await runtime.aclose()


def fake_llm(monkeypatch, output: ExtractionOutput | None):
    calls: list[dict] = []

    async def call(runtime, **kwargs):
        calls.append(kwargs)
        return output

    monkeypatch.setattr(llm, "call_structured", call)
    return calls


def result(url="https://news.example/a", content="", raw=None, date=None, title="t") -> dict:
    return {"url": url, "title": title, "content": content, "raw_content": raw, "published_date": date}


# --- search -----------------------------------------------------------------------------------------


async def test_search_sin_clave(live_settings, ctx):
    runtime = Runtime(live_settings)
    store = PageStore(runtime, ["ledgerly.example"])
    with pytest.raises(SearchUnavailable) as exc:
        await tavily.search(store, live_settings, "q")
    assert exc.value.note == "no_api_key"
    assert not FakeTavily.calls
    await runtime.aclose()


async def test_search_registra_texto_cachea_y_no_filtra_clave(keyed, store, caplog):
    FakeTavily.responses["q1"] = {"results": [result(raw="texto crudo largo", content="breve", date="2026-05-01")]}
    first = await tavily.search(store, keyed, "q1", exclude_domains=["ledgerly.example"])
    second = await tavily.search(store, keyed, "q1", exclude_domains=["ledgerly.example"])
    assert first == second and first[0].raw_content == "texto crudo largo"
    assert store.text_for("https://news.example/a") == "texto crudo largo"
    assert "q1" in store.queries_done
    assert len(FakeTavily.calls) == 1  # la segunda sale de la caché
    call = FakeTavily.calls[0]
    assert call["include_raw_content"] is True and call["exclude_domains"] == ["ledgerly.example"]
    assert FakeTavily.keys == ["tvly-test-key"]
    assert "tvly-test-key" not in caplog.text


async def test_search_error_del_proveedor(keyed, store):
    FakeTavily.responses["boom"] = tavily.tavily_errors.UsageLimitExceededError("limite")
    with pytest.raises(SearchUnavailable) as exc:
        await tavily.search(store, keyed, "boom")
    assert exc.value.note == "provider_error"


async def test_search_usa_content_si_no_hay_raw(keyed, store):
    FakeTavily.responses["q"] = {"results": [result(content="solo content")]}
    await tavily.search(store, keyed, "q")
    assert store.text_for("https://news.example/a") == "solo content"


# --- extract_findings -------------------------------------------------------------------------------


def sr(url="https://news.example/a", raw=None, content="", date=None) -> SearchResult:
    return SearchResult(url=url, title="t", content=content, raw_content=raw, published_date=date)


async def test_cita_verificada_contra_raw_content_y_as_of(keyed, store, ctx, monkeypatch):
    raw = FILLER + "Published 12 March 2026. Ledgerly GmbH was fined by the regulator last week. " + FILLER
    results = [sr(raw=raw)]
    store.register_text(results[0].url, raw)
    calls = fake_llm(monkeypatch, ExtractionOutput(findings=[finding()]))
    out = await tavily.extract_findings(
        ctx, '"Ledgerly GmbH" fined regulator', "purpose", results, store, keyed, collector="tavily")
    assert len(out) == 1 and out[0].verified and out[0].id == "tavily-1"
    assert out[0].method == "mini_model" and out[0].as_of == "2026-03-12"
    user = calls[0]["user"]
    assert "TODAY: 2026-11-27" in user and "<results>" in user and "[1] https://news.example/a" in user
    assert calls[0]["model"] == keyed.mini_model and calls[0]["effort"] == "low"
    assert "Ledgerly GmbH was fined" in user  # el recorte se centra en los términos de la consulta


async def test_publicacion_reciente_no_sobrescribe_fecha_antigua_ni_desconocida(keyed, store, ctx, monkeypatch):
    # Artículo publicado en 2026 sobre una compra de 2016: as_of = 2016, publicación aparte en note.
    old_quote = "BetaCorp acquired Ledgerly GmbH in 2016"
    results = [sr(url="https://news.example/retro", raw=f"Published 05 May 2026. {old_quote}.",
                  date="Tue, 05 May 2026 10:00:00 GMT")]
    store.register_text(results[0].url, results[0].raw_content)
    f_old = finding(source_url=results[0].url, quote=old_quote, signal="acquisition", category="ownership",
                    value="BetaCorp acquired Ledgerly GmbH", polarity="neutral", severity_hint="info", as_of="2016")
    fake_llm(monkeypatch, ExtractionOutput(findings=[f_old]))
    out = await tavily.extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily")
    assert out[0].as_of == "2016"
    assert "source_published=2026-05-05" in (out[0].note or "")

    # Artículo publicado en 2026 sobre un hecho sin fecha: as_of queda None.
    undated_quote = "BetaCorp owns Ledgerly GmbH"
    results2 = [sr(url="https://news.example/undated", raw=f"Published 05 May 2026. {undated_quote}.",
                   date="Tue, 05 May 2026 10:00:00 GMT")]
    store.register_text(results2[0].url, results2[0].raw_content)
    f_undated = finding(source_url=results2[0].url, quote=undated_quote, signal="ownership_change",
                        category="ownership", value="BetaCorp", polarity="neutral", severity_hint="info", as_of=None)
    fake_llm(monkeypatch, ExtractionOutput(findings=[f_undated]))
    out2 = await tavily.extract_findings(ctx, "q", "p", results2, store, keyed, collector="tavily")
    assert out2[0].as_of is None
    assert "source_published=2026-05-05" in (out2[0].note or "")


async def test_anuncio_y_cierre_duplicados_cuentan_como_una_sola_operacion(keyed, store, ctx, monkeypatch):
    r1 = sr(url="https://press.example/announce",
            raw="On 10 March 2024, BetaCorp announced an agreement to acquire Ledgerly GmbH.",
            date="2024-03-10")
    r2 = sr(url="https://press.example/close",
            raw="On 15 June 2024, BetaCorp completed the acquisition of Ledgerly GmbH.",
            date="2024-06-15")
    for r in (r1, r2):
        store.register_text(r.url, r.raw_content)
    f1 = finding(source_url=r1.url, quote="BetaCorp announced an agreement to acquire Ledgerly GmbH",
                 signal="acquisition", category="ownership", value="BetaCorp acquisition announced",
                 polarity="neutral", severity_hint="info", as_of="2024-03-10")
    f2 = finding(source_url=r2.url, quote="BetaCorp completed the acquisition of Ledgerly GmbH",
                 signal="acquisition", category="ownership", value="BetaCorp acquisition closed",
                 polarity="neutral", severity_hint="info", as_of="2024-06-15")
    fake_llm(monkeypatch, ExtractionOutput(findings=[f1, f2]))
    out = await tavily.extract_findings(ctx, "q", "p", [r1, r2], store, keyed, collector="tavily")
    verified = [e for e in out if e.verified and e.signal == "acquisition"]
    assert len(verified) == 1
    assert verified[0].url == r2.url
    assert verified[0].as_of == "2024-06-15"
    assert "stage=closed" in (verified[0].note or "")
    assert "deal_type=vendor_acquisition" in (verified[0].note or "")
    assert "corroborated_announced=https://press.example/announce" in (verified[0].note or "")


async def test_homonimo_descartado(keyed, store, ctx, monkeypatch):
    results = [sr(raw="Ledgerly GmbH was fined by the regulator")]
    store.register_text(results[0].url, results[0].raw_content)
    fake_llm(monkeypatch, ExtractionOutput(findings=[finding(same_entity=False)]))
    out = await tavily.extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily")
    assert len(out) == 1 and not out[0].verified and "other_entity" in (out[0].note or "")


async def test_url_fuera_de_resultados(keyed, store, ctx, monkeypatch):
    results = [sr(raw="Ledgerly GmbH was fined by the regulator")]
    store.register_text(results[0].url, results[0].raw_content)
    fake_llm(monkeypatch, ExtractionOutput(findings=[finding(source_url="https://invented.example/x")]))
    out = await tavily.extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily")
    assert not out[0].verified and out[0].note == "url_not_in_results"


async def test_cita_inexistente_queda_sin_verificar(keyed, store, ctx, monkeypatch):
    results = [sr(raw="Nothing relevant here")]
    store.register_text(results[0].url, results[0].raw_content)
    fake_llm(monkeypatch, ExtractionOutput(findings=[finding()]))
    out = await tavily.extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily")
    assert not out[0].verified and out[0].note == "quote_not_found"


async def test_fuente_del_vendor_no_es_independiente(keyed, store, ctx, monkeypatch):
    url = "https://blog.ledgerly.example/customers"
    results = [sr(url=url, raw="Acme says Ledgerly is the best bookkeeping tool")]
    store.register_text(url, results[0].raw_content)
    f = finding(source_url=url, quote="Ledgerly is the best bookkeeping tool", signal="customer_confirmation",
                polarity="+", severity_hint="info", category="claims", subject="product")
    fake_llm(monkeypatch, ExtractionOutput(findings=[f]))
    out = await tavily.extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily")
    assert out[0].verified and out[0].polarity == "neutral" and "vendor_source" in (out[0].note or "")


async def test_llm_none_devuelve_lista_vacia(keyed, store, ctx, monkeypatch):
    fake_llm(monkeypatch, None)
    results = [sr(raw="x")]
    assert await tavily.extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily") == []
    assert await tavily.try_extract_findings(ctx, "q", "p", results, store, keyed, collector="tavily") is None


async def test_sin_resultados_no_llama_al_modelo(keyed, store, ctx, monkeypatch):
    calls = fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    assert await tavily.extract_findings(ctx, "q", "p", [], store, keyed, collector="tavily") == []
    assert not calls


# --- extract_page -----------------------------------------------------------------------------------


async def test_extract_page(keyed, store, live_settings):
    FakeTavily.responses["extract"] = {"results": [{"url": "https://ledgerly.example/p", "raw_content": "contenido"}]}
    assert await tavily.extract_page("https://ledgerly.example/p", store, keyed) == "contenido"
    assert store.text_for("https://ledgerly.example/p") == "contenido"
    assert await tavily.extract_page("https://ledgerly.example/p", store, live_settings) is None  # sin clave


async def test_extract_page_fallo(keyed, store):
    FakeTavily.responses["extract"] = tavily.tavily_errors.TimeoutError(5)
    assert await tavily.extract_page("https://ledgerly.example/p", store, keyed) is None


# --- collect ----------------------------------------------------------------------------------------


async def test_collect_sin_clave_devuelve_check(live_settings, ctx, monkeypatch):
    calls = fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    runtime = Runtime(live_settings)
    out = await tavily.collect(ctx, PageStore(runtime, ["ledgerly.example"]), live_settings)
    await runtime.aclose()
    assert out.evidence == [] and len(out.checks) == 1
    assert out.checks[0].status == "error" and out.checks[0].note == "no_api_key"
    assert not calls and not FakeTavily.calls


async def test_collect_diez_consultas_y_parametros(keyed, store, ctx, monkeypatch):
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    out = await tavily.collect(ctx, store, keyed)
    assert len(FakeTavily.calls) == 10
    depths = [c["search_depth"] for c in FakeTavily.calls]
    assert depths.count("advanced") == 2
    assert sum(1 for c in FakeTavily.calls if "include_domains" in c) == 1
    status = next(c for c in FakeTavily.calls if "include_domains" in c)
    assert "ledgerly.example" in status["include_domains"] and "statuspage.io" in status["include_domains"]
    others = [c for c in FakeTavily.calls if "include_domains" not in c]
    assert all(c["exclude_domains"] == ["ledgerly.example"] and c["max_results"] == 5 for c in others)
    assert len(store.queries_done) == 10
    assert sum(1 for c in out.checks if c.status == "not_found") == 10


async def test_collect_vendor_igual_a_producto_deduplica(keyed, store, ctx, monkeypatch):
    same = ctx.model_copy(update={"vendor_name": "Ledgerly", "product_name": "Ledgerly"})
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    await tavily.collect(same, store, keyed)
    queries = [c["query"] for c in FakeTavily.calls]
    assert len(queries) == len(set(queries)) and '"Ledgerly" OR "Ledgerly"' not in " ".join(queries)


async def test_collect_extrae_y_verifica(keyed, store, ctx, monkeypatch):
    q = tavily.build_queries(ctx)[0][1]
    text = "Ledgerly GmbH was fined by the regulator"
    FakeTavily.responses[q] = {"results": [result(raw=text, date="2026-02-02")]}
    calls = fake_llm(monkeypatch, ExtractionOutput(findings=[finding(), finding(same_entity=False, quote="Another Ledgerly Inc was fined")]))
    out = await tavily.collect(ctx, store, keyed)
    assert len(calls) == 1  # solo el grupo con resultados llama a P2
    verified = [e for e in out.evidence if e.verified]
    assert len(verified) == 1 and verified[0].id.startswith("tavily-")
    assert verified[0].as_of is None and "source_published=2026-02-02" in (verified[0].note or "")
    assert any(e.note and "other_entity" in e.note for e in out.evidence)
    assert any(c.status == "found" and verified[0].id in c.evidence_ids for c in out.checks)


async def test_collect_extraccion_fallida(keyed, store, ctx, monkeypatch):
    q = tavily.build_queries(ctx)[0][1]
    FakeTavily.responses[q] = {"results": [result(raw="x")]}
    fake_llm(monkeypatch, None)
    out = await tavily.collect(ctx, store, keyed)
    assert any(c.status == "error" and c.note == "extraction_failed" for c in out.checks)


async def test_collect_proveedor_caido_un_solo_check(keyed, store, ctx, monkeypatch):
    FakeTavily.default = tavily.tavily_errors.ForbiddenError("no")
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    out = await tavily.collect(ctx, store, keyed)
    errors = [c for c in out.checks if c.status == "error"]
    assert len(errors) == 1 and errors[0].note == "provider_error" and out.evidence == []


def test_descarta_fichas_propias_del_buscador():
    from taste.evidence.tavily import _human_checkable

    assert not _human_checkable("https://tavily.com/knowledge/company/abc")
    assert not _human_checkable("https://www.tavily.com/x")
    assert _human_checkable("https://www.linkedin.com/company/x")
def test_build_queries_incluye_parent_company_en_riesgo(ctx):
    with_parent = ctx.model_copy(update={"parent_company": "HoldingsCorp"})
    by_sig = {q.signal: text for q, text in tavily.build_queries(with_parent)}
    for signal in ("regulator_action", "lawsuit", "security_incident", "sanctions_russia", "acquisition"):
        assert '"HoldingsCorp"' in by_sig[signal], signal
    assert '"HoldingsCorp"' not in by_sig["customer_confirmation"]

    same_parent = ctx.model_copy(update={"parent_company": ctx.vendor_name})
    by_sig_same = {q.signal: text for q, text in tavily.build_queries(same_parent)}
    assert "OR \"Ledgerly GmbH\"" not in by_sig_same["regulator_action"]
