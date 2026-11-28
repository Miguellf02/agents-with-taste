"""Tests de `taste.evidence.followup` sin red ni claves: búsqueda, LLM y verificación falsos."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from taste import verify
from taste.contracts import Check, Evidence
from taste.evidence import followup, tavily
from taste.evidence.tavily import ExtractionOutput, Finding, SearchResult
from taste.http import PageStore, Runtime
from taste.judge import llm


def ev(signal="release_activity", *, category="liveness", verified=True, as_of=None, polarity="+",
       severity="info", note=None, subject="product", n=1) -> Evidence:
    return Evidence(
        id=f"site-{n}", collector="site", category=category, subject=subject, signal=signal, value=None,
        polarity=polarity, severity_hint=severity, url="https://ledgerly.example/changelog", quote="v2 released",
        as_of=as_of, retrieved_at="2026-11-27T00:00:00Z", method="deterministic", verified=verified, note=note,
    )


def fresh() -> Evidence:
    """Evidencia de actividad reciente: apaga el disparador de liveness."""
    return ev(as_of="2026-09-01")


@pytest.fixture
def keyed(live_settings):
    return live_settings.model_copy(update={"tavily_api_key": SecretStr("tvly-test-key")})


@pytest.fixture
async def store(keyed):
    runtime = Runtime(keyed)
    yield PageStore(runtime, ["ledgerly.example"])
    await runtime.aclose()


class Searches:
    """Registra las búsquedas; `by_query` -> resultados, `default` para el resto."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.by_query: dict[str, list[SearchResult]] = {}
        self.error: Exception | None = None


@pytest.fixture
def searches(monkeypatch):
    rec = Searches()

    async def fake_search(page_store, settings, query, *, max_results=5, depth="basic", exclude_domains=None,
                          include_domains=None):
        rec.calls.append({"query": query, "include": include_domains, "exclude": exclude_domains})
        if rec.error:
            raise rec.error
        page_store.queries_done.add(query)
        results = rec.by_query.get(query, [])
        if include_domains:  # la búsqueda restringida al vendor no encuentra nada en estos tests
            return []
        for r in results:
            page_store.register_text(r.url, r.raw_content or r.content)
        return results

    async def simple_verify(evidence, page_store, allowed_urls=None):
        text = page_store.text_for(evidence.url) or ""
        ok = " ".join(evidence.quote.lower().split()) in " ".join(text.lower().split())
        return evidence.model_copy(update={"verified": ok, "note": evidence.note if ok else "quote_not_found"})

    monkeypatch.setattr(tavily, "search", fake_search)
    monkeypatch.setattr(verify, "verify_finding", simple_verify)
    return rec


def fake_llm(monkeypatch, output):
    calls = []

    async def call(runtime, **kwargs):
        calls.append(kwargs)
        return output

    monkeypatch.setattr(llm, "call_structured", call)
    return calls


def finding(**over) -> Finding:
    base = dict(
        source_url="https://news.example/r", quote="Ledgerly 3 shipped in October", signal="release_activity",
        value=None, summary="new release", category="liveness", subject="product", polarity="+",
        severity_hint="info", as_of=None, same_entity=True,
    )
    base.update(over)
    return Finding(**base)


# --- disparadores ------------------------------------------------------------------------------------


async def test_sin_disparador_no_busca(ctx, store, keyed, searches, monkeypatch):
    calls = fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    out, triggers = await followup.run_followup(ctx, [fresh()], [], store, keyed)
    assert triggers == [] and out.evidence == [] and out.checks == []
    assert not searches.calls and not calls


@pytest.mark.parametrize(
    "signal",
    ["eol_notice", "legacy_or_replaced", "rename", "acquisition", "ownership_change", "divestment", "successor_product"],
)
async def test_disparadores_de_estado(ctx, keyed, signal):
    triggers = followup.find_triggers(ctx, [fresh(), ev(signal, category="risk", as_of=None)], [], keyed)
    assert triggers == [signal]


def test_disponibilidad_sin_fecha_mantiene_followup_de_liveness(ctx, keyed):
    docs = ev("docs_site", category="liveness", as_of=None, note="observed_availability_undated", n=1)
    status = ev("status_page", category="liveness", as_of=None, note="observed_availability_undated", n=2)
    signup = ev("observed_availability", category="liveness", as_of=None, note="observed_availability_undated", n=3)
    assert followup.find_triggers(ctx, [docs, status, signup], [], keyed) == ["no_recent_liveness"]
    # Solo una señal fechada de actividad (p. ej. release/parche/changelog) apaga el disparador.
    dated_patch = ev("latest_dated_entry", category="liveness", as_of="2026-10-15", n=4)
    assert followup.find_triggers(ctx, [docs, status, signup, dated_patch], [], keyed) == []


async def test_ownership_change_y_divestment_buscan_operador_e_impacto(ctx, store, keyed, searches, monkeypatch):
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    for sig in ("ownership_change", "divestment"):
        searches.calls.clear()
        store.queries_done.clear()
        _, triggers = await followup.run_followup(ctx, [fresh(), ev(sig, category="ownership", n=2)], [], store, keyed)
        assert triggers == [sig]
        queries = " ".join(c["query"] for c in searches.calls).lower()
        assert "operated by" in queries and "support" in queries and "licensing" in queries


def test_evidencia_sin_verificar_no_dispara(ctx, keyed):
    assert followup.find_triggers(ctx, [fresh(), ev("eol_notice", verified=False)], [], keyed) == []


def test_liveness_fuera_de_18_meses(ctx, keyed):
    old = ev(as_of="2025-03-01")  # > 18 meses antes de 2026-11-27
    assert followup.find_triggers(ctx, [old], [], keyed) == ["no_recent_liveness"]
    assert followup.find_triggers(ctx, [ev(as_of="2025-06-01")], [], keyed) == []
    assert followup.find_triggers(ctx, [ev(as_of=None)], [], keyed) == ["no_recent_liveness"]
    assert followup.find_triggers(ctx, [ev(as_of="2026-09-01", verified=False)], [], keyed) == ["no_recent_liveness"]


def test_identidad_baja(ctx, keyed):
    low = ctx.model_copy(update={"identity_confidence": "low"})
    assert followup.find_triggers(low, [fresh()], [], keyed) == ["identity_low"]


def test_entidad_legal_no_encontrada(ctx, keyed):
    check = Check(collector="site", signal="legal_entity", subject="company", status="not_found", scope="imprint")
    assert followup.find_triggers(ctx, [fresh()], [check], keyed) == ["legal_entity_not_found"]
    legal = ev("legal_entity", category="ownership", subject="company", n=2)
    assert followup.find_triggers(ctx, [fresh(), legal], [check], keyed) == []


def test_hallazgo_rojo_descartado(ctx, keyed):
    discarded = ev("regulator_action", category="risk", verified=False, severity="red", note="quote_not_found",
                   polarity="-", n=3)
    other = ev("regulator_action", category="risk", verified=False, severity="red", note="other_entity", n=4)
    assert followup.find_triggers(ctx, [fresh(), discarded], [], keyed) == ["red_finding_discarded"]
    assert followup.find_triggers(ctx, [fresh(), other], [], keyed) == []


# --- ronda -------------------------------------------------------------------------------------------


async def test_tope_de_cuatro_busquedas(ctx, store, keyed, searches, monkeypatch):
    low = ctx.model_copy(update={"identity_confidence": "low", "final_url": "https://ledgerly.example/v5.4/"})
    evidence = [ev("eol_notice", category="risk", as_of=None), ev("acquisition", category="ownership", n=2)]
    checks = [Check(collector="site", signal="legal_entity", subject="company", status="not_found", scope="x")]
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    out, triggers = await followup.run_followup(low, evidence, checks, store, keyed)
    assert {"eol_notice", "acquisition", "no_recent_liveness", "identity_low", "legal_entity_not_found"} <= set(triggers)
    assert len(searches.calls) == followup.MAX_SEARCHES == 4
    assert all(c.status == "not_found" for c in out.checks)


async def test_deduplica_contra_queries_done(ctx, store, keyed, searches, monkeypatch):
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    store.queries_done.add('"Ledgerly" successor OR "replaced by" OR renamed OR formerly')
    _, triggers = await followup.run_followup(ctx, [fresh(), ev("rename", category="risk", n=2)], [], store, keyed)
    assert triggers == ["rename"] and not searches.calls


async def test_ruta_versionada_busca_sin_version(ctx, store, keyed, searches, monkeypatch):
    versioned = ctx.model_copy(update={"final_url": "https://ledgerly.example/v5.4/", "product_name": "Ledgerly v5.4"})
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    await followup.run_followup(versioned, [fresh(), ev("rename", category="risk", n=2)], [], store, keyed)
    queries = [c["query"] for c in searches.calls]
    assert '"Ledgerly" ledgerly.example' in queries


async def test_extrae_con_collector_followup(ctx, store, keyed, searches, monkeypatch):
    query = '"Ledgerly" latest release 2026'
    searches.by_query[query] = [SearchResult(url="https://news.example/r", title="t", published_date="2026-10-20",
                                             raw_content="Ledgerly 3 shipped on 2026-10-20 with new features")]
    calls = fake_llm(monkeypatch, ExtractionOutput(findings=[finding(quote="Ledgerly 3 shipped on 2026-10-20")]))
    out, triggers = await followup.run_followup(ctx, [], [], store, keyed)
    assert triggers == ["no_recent_liveness"]
    # primero solo dominios del vendor (sin resultados), luego abierta
    assert [c["include"] for c in searches.calls] == [["ledgerly.example"], None]
    assert len(calls) == 1 and len(out.evidence) == 1
    e = out.evidence[0]
    assert e.id == "followup-1" and e.collector == "followup" and e.verified and e.as_of == "2026-10-20"


async def test_busqueda_no_disponible_no_rompe(ctx, store, keyed, searches, monkeypatch):
    searches.error = tavily.SearchUnavailable("no_api_key")
    fake_llm(monkeypatch, ExtractionOutput(findings=[]))
    out, triggers = await followup.run_followup(ctx, [], [], store, keyed)
    assert triggers == ["no_recent_liveness"] and out.evidence == []
    assert len(out.checks) == 1 and out.checks[0].status == "error" and out.checks[0].note == "no_api_key"


async def test_p2_fallido_deja_check(ctx, store, keyed, searches, monkeypatch):
    searches.by_query['"Ledgerly" latest release 2026'] = [SearchResult(url="https://news.example/r", raw_content="x")]
    fake_llm(monkeypatch, None)
    out, _ = await followup.run_followup(ctx, [], [], store, keyed)
    assert any(c.status == "error" and c.note == "extraction_failed" for c in out.checks)


def test_open_source_no_dispara_entidad_legal(live_settings, ctx):
    from taste.contracts import Check
    from taste.evidence.followup import find_triggers

    checks = [Check(collector="site", signal="legal_entity", subject="company", status="not_found", scope="3 pages")]
    oss = ctx.model_copy(update={"is_open_source": True})
    assert "legal_entity_not_found" not in find_triggers(oss, [], checks, live_settings)
    assert "legal_entity_not_found" in find_triggers(ctx, [], checks, live_settings)
