"""Colector Wayback (CDX). Sin red: HTTP falso con httpx.MockTransport."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx

import pytest

from taste import verify
from taste.http import Page, PageStore, Runtime
from taste.judge import llm
from taste.signals import wayback


def _cdx_handler(status: int, body: str):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "web.archive.org" and request.url.path == "/cdx/search/cdx":
            return httpx.Response(status, text=body)
        if request.url.host == "archive.org" and request.url.path == "/wayback/available":
            return httpx.Response(200, json={"archived_snapshots": {}})
        return httpx.Response(404)
    return handler


@asynccontextmanager
async def _store(settings, handler):
    runtime = Runtime(settings, transport=httpx.MockTransport(handler))
    try:
        yield PageStore(runtime, ["ledgerly.example"])
    finally:
        await runtime.aclose()


CDX_NORMAL = json.dumps([
    ["timestamp", "original", "statuscode"],
    ["20050314101500", "http://ledgerly.example:80/", "200"],
    ["20120702080000", "http://ledgerly.example:80/", "200"],
    ["20261015093000", "https://ledgerly.example/", "200"],
])


async def test_cdx_normal_primera_captura_antigua(ctx, settings):
    async with _store(settings, _cdx_handler(200, CDX_NORMAL)) as store:
        result = await wayback.collect(ctx, store, settings)

    first = next(e for e in result.evidence if e.signal == "wayback_first_snapshot")
    assert first.id == "wayback-1"
    assert first.collector == "wayback"
    assert first.category == "identity"
    assert first.subject == "company"
    assert first.value == 2005
    assert first.as_of == "2005-03-14"
    assert first.polarity == "+" and first.severity_hint == "info"
    assert first.url == "https://web.archive.org/web/20050314101500/http://ledgerly.example:80/"
    assert first.quote == "first_snapshot=2005-03-14; years_with_snapshots=3"
    assert first.method == "deterministic" and first.verified is True

    active = next(e for e in result.evidence if e.signal == "wayback_years_active")
    assert active.id == "wayback-2"
    assert active.value == 3
    assert active.polarity == "neutral"
    # sin home descargada no se puede comparar: solo el check del historial
    assert [(c.signal, c.status) for c in result.checks] == [("wayback_history", "error")]


async def test_primera_captura_reciente_es_amarillo(ctx, settings):
    body = json.dumps([["timestamp", "original", "statuscode"], ["20261101000000", "https://ledgerly.example/", "200"]])
    async with _store(settings, _cdx_handler(200, body)) as store:
        result = await wayback.collect(ctx, store, settings)

    first = next(e for e in result.evidence if e.signal == "wayback_first_snapshot")
    assert (first.polarity, first.severity_hint) == ("-", "yellow")


async def test_cdx_vacio_es_not_found(ctx, settings):
    async with _store(settings, _cdx_handler(200, "")) as store:
        result = await wayback.collect(ctx, store, settings)

    assert result.evidence == []
    assert [(c.signal, c.status) for c in result.checks][0] == ("wayback_first_snapshot", "not_found")


async def test_cdx_500_es_check_error(ctx, settings):
    async with _store(settings, _cdx_handler(500, "internal")) as store:
        result = await wayback.collect(ctx, store, settings)

    assert result.evidence == []
    check = result.checks[0]
    assert (check.status, check.note) == ("error", "http_500")


async def test_cdx_fila_mal_formada_es_check_error_format(ctx, settings):
    body = json.dumps([["timestamp", "original", "statuscode"], ["no-es-fecha", "https://ledgerly.example/", "200"]])
    async with _store(settings, _cdx_handler(200, body)) as store:
        result = await wayback.collect(ctx, store, settings)

    assert result.evidence == []
    check = result.checks[0]
    assert (check.status, check.note) == ("error", "format")


async def test_error_de_red_es_check_error(ctx, settings):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sin red", request=request)

    async with _store(settings, handler) as store:
        result = await wayback.collect(ctx, store, settings)

    assert result.evidence == []
    check = result.checks[0]
    assert check.status == "error" and check.note == "network:ConnectError"


# --- P4: comparación con hace ~2 años -------------------------------------------------------------
OLD_HTML = "<html><body><h1>Ledgerly</h1><p>Trusted by 1,200 customers worldwide.</p></body></html>"
NEW_TEXT = "Ledgerly is used by 50,000 customers worldwide."


def _history_handler(snapshot_ts: str | None, calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "web.archive.org" and request.url.path == "/cdx/search/cdx":
            return httpx.Response(200, text="")
        if request.url.host == "archive.org" and request.url.path == "/wayback/available":
            if snapshot_ts is None:
                return httpx.Response(200, json={"archived_snapshots": {}})
            return httpx.Response(200, json={"archived_snapshots": {"closest": {
                "available": True, "status": "200", "timestamp": snapshot_ts,
                "url": f"http://web.archive.org/web/{snapshot_ts}/https://ledgerly.example/",
            }}})
        if request.url.host == "web.archive.org" and "id_" in request.url.path:
            return httpx.Response(200, text=OLD_HTML)
        return httpx.Response(404)
    return handler


def _add_home(store: PageStore) -> None:
    store.pages["https://ledgerly.example/"] = Page(
        url="https://ledgerly.example/", final_url="https://ledgerly.example/", status=200, headers={},
        html="", text=NEW_TEXT,
    )


def _fake_llm(monkeypatch, output):
    seen: dict = {}

    async def fake(runtime, **kwargs):
        seen.update(kwargs)
        return output

    monkeypatch.setattr(llm, "call_structured", fake)
    return seen


def _history(changes):
    return wayback.HistoryOutput(changes=[wayback.HistoryChange(**c) for c in changes])


async def test_historial_traction_drift_verificado(ctx, settings, monkeypatch):
    calls: list[str] = []
    seen = _fake_llm(monkeypatch, _history([{
        "kind": "traction_drift", "which": "new", "quote": "used by 50,000 customers",
        "summary": "Customers went from 1,200 to 50,000 in two years (40x).",
    }]))
    async with _store(settings, _history_handler("20241015000000", calls)) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    ev = next(e for e in result.evidence if e.signal == "traction_drift")
    assert (ev.collector, ev.category, ev.polarity, ev.severity_hint) == ("wayback", "claims", "-", "red")
    assert ev.method == "mini_model" and ev.verified is True and ev.note is None
    assert ev.url == "https://ledgerly.example/"
    assert seen["model"] == settings.mini_model and seen["effort"] == "low"
    assert seen["schema"] is wayback.HistoryOutput
    assert "TODAY is 2026-11-27" in seen["system"]
    assert '<page which="old" url="https://web.archive.org/web/20241015000000/https://ledgerly.example/">' in seen["user"]
    assert "Trusted by 1,200 customers" in seen["user"]
    assert any("available" in c and "timestamp=20241127" in c for c in calls)
    assert any("/web/20241015000000id_/https://ledgerly.example/" in c for c in calls)
    assert "Trusted by 1,200 customers worldwide." in store.texts[
        "https://web.archive.org/web/20241015000000/https://ledgerly.example/"
    ]


async def test_historial_cambio_old_usa_url_del_snapshot_y_amarillo(ctx, settings, monkeypatch):
    _fake_llm(monkeypatch, _history([{
        "kind": "traction_drift", "which": "old", "quote": "Trusted by 1,200 customers worldwide.",
        "summary": "Customer count grew a lot.",
    }]))
    async with _store(settings, _history_handler("20241015000000", [])) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    ev = next(e for e in result.evidence if e.signal == "traction_drift")
    assert ev.url == "https://web.archive.org/web/20241015000000/https://ledgerly.example/"
    assert ev.severity_hint == "yellow" and ev.verified is True and ev.as_of == "2024-10-15"


async def test_historial_cita_inventada_no_verificada(ctx, settings, monkeypatch):
    _fake_llm(monkeypatch, _history([{
        "kind": "different_business", "which": "old", "quote": "We sell artisanal cheese",
        "summary": "Old site was a cheese shop.",
    }]))
    async with _store(settings, _history_handler("20241015000000", [])) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    ev = next(e for e in result.evidence if e.signal == "different_business")
    assert ev.verified is False and ev.note == "quote_not_found"
    assert (ev.category, ev.severity_hint) == ("identity", "red")


async def test_historial_usa_verify_quote_in_text(ctx, settings, monkeypatch):
    _fake_llm(monkeypatch, _history([{"kind": "rename", "which": "new", "quote": "x", "summary": "renamed"}]))
    monkeypatch.setattr(verify, "quote_in_text", lambda quote, text: True)
    async with _store(settings, _history_handler("20241015000000", [])) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    ev = next(e for e in result.evidence if e.signal == "rename")
    assert ev.verified is True and (ev.polarity, ev.severity_hint) == ("neutral", "info")


async def test_historial_sin_snapshot_es_not_found(ctx, settings, monkeypatch):
    seen = _fake_llm(monkeypatch, _history([]))
    async with _store(settings, _history_handler(None, [])) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    assert result.evidence == []
    check = next(c for c in result.checks if c.signal == "wayback_history")
    assert check.status == "not_found"
    assert seen == {}  # el LLM no se llama


async def test_historial_snapshot_reciente_es_not_found(ctx, settings, monkeypatch):
    _fake_llm(monkeypatch, _history([]))
    async with _store(settings, _history_handler("20260601000000", [])) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    check = next(c for c in result.checks if c.signal == "wayback_history")
    assert check.status == "not_found"


async def test_historial_llm_none_es_check_error(ctx, settings, monkeypatch):
    _fake_llm(monkeypatch, None)
    async with _store(settings, _history_handler("20241015000000", [])) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    assert result.evidence == []
    check = next(c for c in result.checks if c.signal == "wayback_history")
    assert (check.status, check.note) == ("error", "llm_failed")


async def test_historial_error_de_red_no_rompe_el_cdx(ctx, settings, monkeypatch):
    _fake_llm(monkeypatch, _history([]))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cdx/search/cdx":
            return httpx.Response(200, text=CDX_NORMAL)
        raise httpx.ConnectError("sin red", request=request)

    async with _store(settings, handler) as store:
        _add_home(store)
        result = await wayback.collect(ctx, store, settings)

    assert {e.signal for e in result.evidence} == {"wayback_first_snapshot", "wayback_years_active"}
    check = next(c for c in result.checks if c.signal == "wayback_history")
    assert check.status == "error"


@pytest.mark.parametrize("summary,big", [
    ("Customers grew 10x in two years.", True),
    ("Users went from 1,000 to 50,000.", True),
    ("Users went from 10k to 20k.", False),
    ("Slight increase, 2x.", False),
])
def test_multiplicador_grande(summary, big):
    assert wayback._multiplier_is_big(summary) is big
