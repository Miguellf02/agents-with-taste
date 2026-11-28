"""Tests de taste/verify.py: verificación de citas y support check (P6). Sin red ni claves."""

from __future__ import annotations

import httpx
import pytest

from taste import verify
from taste.contracts import Evidence, Flag
from taste.http import PageStore, Runtime

URL = "https://vendor.example/about"

TEXT = (
    "Ledgerly GmbH is a bookkeeping company founded in 2014 in Berlin. "
    "We build accounting software for small businesses and we have served more than 4,000 customers "
    "across Europe since our launch."
)


def make_evidence(quote: str, url: str = URL, eid: str = "site-1") -> Evidence:
    return Evidence(
        id=eid, collector="site", category="identity", subject="company", signal="founded", value=2014,
        polarity="neutral", severity_hint="info", url=url, quote=quote, retrieved_at="2026-11-27T00:00:00Z",
        method="mini_model", verified=False,
    )


# --- normalize ---------------------------------------------------------------------------------------

def test_normalize_unifica_comillas_guiones_espacios_y_html():
    raw = "<p>Our  “best” product &amp; it’s – fast — really</p>\n<b>ok</b>"
    assert verify.normalize(raw) == "our \"best\" product & it's - fast - really ok"


def test_normalize_vacio():
    assert verify.normalize("") == ""


def test_normalize_conserva_menor_que_suelto():
    assert verify.normalize("a < b and c > d") == "a < b and c > d"


# --- quote_in_text -----------------------------------------------------------------------------------

def test_substring_exacto():
    assert verify.quote_in_text("founded in 2014 in Berlin", TEXT)


def test_substring_tras_normalizar():
    text = "<div>We’re  “founded” in 2014 — in <b>Berlin</b></div>"
    assert verify.quote_in_text("We're \"founded\" in 2014 - in Berlin", text)


def test_cita_corta_solo_substring():
    assert verify.quote_in_text("in Berlin", TEXT)
    assert not verify.quote_in_text("in Munich", TEXT)


def test_vacios_son_false():
    assert not verify.quote_in_text("", TEXT)
    assert not verify.quote_in_text("founded in 2014", "")
    assert not verify.quote_in_text("   ", TEXT)


def test_cinco_gramas_con_diferencia_pequena_pasa():
    # 20 palabras -> 16 5-gramas; cambiar solo la última palabra rompe 1 (93,75%).
    text = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon"
    quote = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau PHI"
    assert quote.lower() not in text
    assert verify.quote_in_text(quote, text)


def test_cinco_gramas_con_mas_diferencias_no_pasa():
    # Cambiar las tres últimas palabras rompe 3 de 16 5-gramas (81,25% < 85%).
    text = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon"
    quote = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho PSI CHI PHI"
    assert not verify.quote_in_text(quote, text)


def test_cita_inventada_no_pasa():
    assert not verify.quote_in_text("we were founded in 1999 by a team of astronauts in Madrid", TEXT)


def test_elipsis_trata_los_trozos_por_separado():
    assert verify.quote_in_text("founded in 2014 ... more than 4,000 customers", TEXT)
    assert verify.quote_in_text("founded in 2014 … more than 4,000 customers", TEXT)
    assert not verify.quote_in_text("founded in 2014 ... more than 9,000 customers", TEXT)


def test_cita_negada_es_asunto_de_p6():
    """Esta función solo mide presencia: la cita aparece aunque el contexto la niegue. P6 (support_check) lo cubre."""
    text = "We never sold customer data to third parties."
    assert verify.quote_in_text("sold customer data to third parties", text)


# --- verify_finding ----------------------------------------------------------------------------------

async def test_verify_finding_texto_registrado(live_settings):
    runtime = Runtime(live_settings)
    try:
        store = PageStore(runtime, ["vendor.example"])
        store.register_text(URL, TEXT)
        ok = await verify.verify_finding(make_evidence("founded in 2014 in Berlin"), store)
        assert ok.verified is True and ok.note is None
        bad = await verify.verify_finding(make_evidence("founded in 1999 by astronauts in Madrid"), store)
        assert bad.verified is False and bad.note == "quote_not_found"
    finally:
        await runtime.aclose()


async def test_verify_finding_no_muta_el_original(live_settings):
    runtime = Runtime(live_settings)
    try:
        store = PageStore(runtime, ["vendor.example"])
        store.register_text(URL, TEXT)
        original = make_evidence("founded in 2014 in Berlin")
        result = await verify.verify_finding(original, store)
        assert original.verified is False
        assert result is not original and result.verified is True
    finally:
        await runtime.aclose()


async def test_verify_finding_url_no_permitida(live_settings):
    runtime = Runtime(live_settings)
    try:
        store = PageStore(runtime, ["vendor.example"])
        store.register_text(URL, TEXT)
        result = await verify.verify_finding(make_evidence("founded in 2014"), store, allowed_urls={"https://other.example/"})
        assert result.verified is False and result.note == "url_not_in_results"
        permitted = await verify.verify_finding(make_evidence("founded in 2014"), store, allowed_urls={URL})
        assert permitted.verified is True
    finally:
        await runtime.aclose()


async def test_verify_finding_descarga_via_transporte_falso(live_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/about":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  html=f"<html><body><p>{TEXT}</p></body></html>")
        return httpx.Response(404)

    runtime = Runtime(live_settings, transport=httpx.MockTransport(handler))
    try:
        store = PageStore(runtime, ["vendor.example"])
        result = await verify.verify_finding(make_evidence("accounting software for small businesses"), store)
        assert result.verified is True and result.note is None
        assert URL in store.pages
    finally:
        await runtime.aclose()


async def test_verify_finding_sin_fuente(live_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(404, headers={"content-type": "text/html"}, html="<html><body>not found</body></html>")

    runtime = Runtime(live_settings, transport=httpx.MockTransport(handler))
    try:
        store = PageStore(runtime, ["vendor.example"])
        result = await verify.verify_finding(make_evidence("founded in 2014"), store)
        assert result.verified is False and result.note == "source_unavailable"
    finally:
        await runtime.aclose()


async def test_verify_finding_red_caida_es_source_unavailable(live_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectError("sin red", request=request)

    runtime = Runtime(live_settings, transport=httpx.MockTransport(handler))
    try:
        store = PageStore(runtime, ["vendor.example"])
        result = await verify.verify_finding(make_evidence("founded in 2014"), store)
        assert result.verified is False and result.note == "source_unavailable"
    finally:
        await runtime.aclose()


# --- support_check -----------------------------------------------------------------------------------

def _flags_and_evidence() -> tuple[list[Flag], dict[str, Evidence]]:
    evidence = {
        "site-1": make_evidence("founded in 2014 in Berlin", eid="site-1"),
        "site-2": make_evidence("more than 4,000 customers", eid="site-2"),
    }
    flags = [
        Flag(text="Company founded in 2014 in Berlin.", severity="green", evidence_ids=["site-1"]),
        Flag(text="Serves more than 40,000 customers worldwide.", severity="green", evidence_ids=["site-2"]),
        Flag(text="Vendor sells customer data to third parties.", severity="red", evidence_ids=["site-2"]),
    ]
    return flags, evidence


async def _run(monkeypatch, settings, result, flags=None, evidence=None):
    calls: list[dict] = []

    async def fake(runtime, **kwargs):
        calls.append(kwargs)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(verify.llm, "call_structured", fake)
    default_flags, default_evidence = _flags_and_evidence()
    runtime = Runtime(settings)
    try:
        out = await verify.support_check(runtime, default_flags if flags is None else flags,
                                         default_evidence if evidence is None else evidence, settings)
    finally:
        await runtime.aclose()
    return out, calls


async def test_support_check_supported_partial_unsupported(monkeypatch, settings):
    result = verify.SupportCheckOutput(checks=[
        verify.SupportCheck(flag_index=0, verdict="supported"),
        verify.SupportCheck(flag_index=1, verdict="partial", rewritten_text="Serves more than 4,000 customers."),
        verify.SupportCheck(flag_index=2, verdict="unsupported"),
    ])
    (flags, trace), calls = await _run(monkeypatch, settings, result)
    assert [f.text for f in flags] == ["Company founded in 2014 in Berlin.", "Serves more than 4,000 customers."]
    assert flags[1].evidence_ids == ["site-2"] and flags[1].severity == "green"
    assert trace[0] == "Support check: 1 kept, 1 rewritten, 1 dropped (unsupported)"
    assert trace[1] == "dropped flag: Vendor sells customer data to third parties."
    assert len(calls) == 1
    call = calls[0]
    assert call["model"] == settings.mini_model and call["effort"] == "low" and call["schema"] is verify.SupportCheckOutput
    assert "2026-11-27" in call["system"] and "2026-11-27" in call["user"]
    assert "vendor.example" in call["user"] and "more than 4,000 customers" in call["user"]


async def test_support_check_flag_omitido_se_queda(monkeypatch, settings):
    result = verify.SupportCheckOutput(checks=[verify.SupportCheck(flag_index=2, verdict="unsupported")])
    (flags, trace), _ = await _run(monkeypatch, settings, result)
    assert len(flags) == 2
    assert trace[0] == "Support check: 2 kept, 0 rewritten, 1 dropped (unsupported)"


async def test_support_check_partial_sin_texto_conserva_original(monkeypatch, settings):
    result = verify.SupportCheckOutput(checks=[
        verify.SupportCheck(flag_index=1, verdict="partial", rewritten_text=""),
        verify.SupportCheck(flag_index=0, verdict="partial", rewritten_text=None),
    ])
    (flags, trace), _ = await _run(monkeypatch, settings, result)
    originals, _ev = _flags_and_evidence()
    assert flags == originals
    assert trace == ["Support check: 3 kept, 0 rewritten, 0 dropped (unsupported)"]


async def test_support_check_ignora_indices_fuera_de_rango(monkeypatch, settings):
    result = verify.SupportCheckOutput(checks=[verify.SupportCheck(flag_index=99, verdict="unsupported")])
    (flags, trace), _ = await _run(monkeypatch, settings, result)
    assert len(flags) == 3
    assert trace[0].startswith("Support check: 3 kept")


async def test_support_check_llm_devuelve_none(monkeypatch, settings):
    (flags, trace), _ = await _run(monkeypatch, settings, None)
    originals, _ev = _flags_and_evidence()
    assert flags == originals
    assert trace == ["support_check: unchecked"]


async def test_support_check_error_de_proveedor(monkeypatch, settings):
    (flags, trace), _ = await _run(monkeypatch, settings, httpx.ConnectError("caído"))
    assert len(flags) == 3
    assert trace == ["support_check: unchecked"]


async def test_support_check_sin_flags_no_llama(monkeypatch, settings):
    (flags, trace), calls = await _run(monkeypatch, settings, None, flags=[])
    assert flags == [] and trace == [] and calls == []


async def test_support_check_partial_downgrades_decisive_when_consequence_unsupported(monkeypatch, settings):
    ev_acq = Evidence(
        id="t-1", collector="tavily", category="ownership", subject="company", signal="acquisition",
        value="BetaCorp announced acquisition", polarity="neutral", severity_hint="info",
        url="https://press.example/acq", quote="BetaCorp announced an agreement to acquire Ledgerly.",
        as_of="2024-03-10", retrieved_at="2026-11-27T00:00:00Z", method="mini_model", verified=True,
    )
    risk_flag = Flag(
        text="BetaCorp acquired Ledgerly and discontinued support for active plans.",
        severity="yellow", evidence_ids=["t-1"], axis="product", decisive=True, claim_kind="risk",
    )
    result = verify.SupportCheckOutput(checks=[
        verify.SupportCheck(
            flag_index=0, verdict="partial",
            rewritten_text="BetaCorp announced an agreement to acquire Ledgerly.",
            sustains_color=False,
        ),
    ])
    (flags, trace), _ = await _run(monkeypatch, settings, result, flags=[risk_flag], evidence={"t-1": ev_acq})
    assert len(flags) == 1
    assert flags[0].text == "BetaCorp announced an agreement to acquire Ledgerly."
    assert flags[0].decisive is False and flags[0].claim_kind == "caveat"
    assert any("does not sustain color" in line for line in trace)
