"""Colector Wikidata con transporte falso: candidato aceptado por P856, rechazado y errores de forma."""

from __future__ import annotations

from typing import Any

import httpx

from taste.contracts import ProductContext
from taste.http import PageStore, Runtime
from taste.signals import wikidata


def _snak(prop: str, value: Any, kind: str) -> dict[str, Any]:
    return {"mainsnak": {"snaktype": "value", "property": prop, "datavalue": {"value": value, "type": kind}}}


def _entity(qid: str, label: str, claims: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    return {"id": qid, "labels": {"en": {"language": "en", "value": label}}, "claims": claims}


def _handler(search_ids: list[str], entities: dict[str, dict[str, Any]]):
    """Sirve la búsqueda y las fichas EntityData sintéticas; el resto devuelve 404."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host != "www.wikidata.org":
            return httpx.Response(404)
        if request.url.path == "/w/api.php":
            return httpx.Response(200, json={"search": [{"id": qid} for qid in search_ids]})
        for qid, payload in entities.items():
            if request.url.path == f"/wiki/Special:EntityData/{qid}.json":
                return httpx.Response(200, json=payload)
        return httpx.Response(404)
    return handler


async def _run(handler, settings, ctx: ProductContext):
    runtime = Runtime(settings, transport=httpx.MockTransport(handler))
    store = PageStore(runtime, ["ledgerly.example"])
    try:
        return await wikidata.collect(ctx, store, settings)
    finally:
        await runtime.aclose()


async def test_candidato_aceptado_por_p856_emite_identidad(ctx, live_settings):
    q1001 = _entity("Q1001", "Ledgerly Holdings", {
        "P856": [_snak("P856", "https://www.ledgerly.example/", "string")],
        "P571": [_snak("P571", {"time": "+2014-00-00T00:00:00Z", "precision": 9}, "time")],
        "P127": [_snak("P127", {"entity-type": "item", "id": "Q2002"}, "wikibase-entityid")],
        "P159": [_snak("P159", {"entity-type": "item", "id": "Q3003"}, "wikibase-entityid")],
        "P1128": [_snak("P1128", {"amount": "+250", "unit": "1"}, "quantity")],
    })
    payload = {"entities": {"Q1001": q1001, "Q2002": _entity("Q2002", "Harbor Capital", {})}}

    result = await _run(_handler(["Q1001"], {"Q1001": payload}), live_settings, ctx)

    by_signal = {e.signal: e for e in result.evidence}
    assert by_signal["wikidata_official_site"].polarity == "+"
    assert by_signal["wikidata_official_site"].quote == "P856=https://www.ledgerly.example/"
    assert by_signal["inception_year"].value == 2014
    assert by_signal["inception_year"].polarity == "+"  # 12 años frente a 2026-11-27
    assert by_signal["owned_by"].value == "Harbor Capital"  # etiqueta del propio JSON
    assert by_signal["headquarters"].value == "Q3003"  # sin etiqueta en el JSON: QID
    assert by_signal["headcount"].value == 250
    assert all(e.url == "https://www.wikidata.org/wiki/Q1001" for e in result.evidence)
    assert all(e.subject == "company" and e.verified and e.method == "deterministic" for e in result.evidence)
    assert [c.status for c in result.checks] == ["found"]
    assert result.checks[0].evidence_ids == [e.id for e in result.evidence]


async def test_candidato_con_otra_web_se_rechaza(ctx, live_settings):
    wrong = _entity("Q4004", "Ledgerly", {
        "P856": [_snak("P856", "https://ledger-other.example/", "string")],
        "P571": [_snak("P571", {"time": "+1999-01-01T00:00:00Z"}, "time")],
    })

    result = await _run(_handler(["Q4004"], {"Q4004": {"entities": {"Q4004": wrong}}}), live_settings, ctx)

    assert result.evidence == []
    assert len(result.checks) == 1
    assert result.checks[0].status == "not_found"
    assert result.checks[0].signal == "wikidata_identity"


async def test_sin_p856_se_rechaza_y_sigue_con_el_siguiente(ctx, live_settings):
    no_site = _entity("Q4004", "Ledgerly", {})
    right = _entity("Q5005", "Ledgerly GmbH", {
        "P856": [_snak("P856", "https://ledgerly.example", "string")],
    })
    entities = {"Q4004": {"entities": {"Q4004": no_site}}, "Q5005": {"entities": {"Q5005": right}}}

    result = await _run(_handler(["Q4004", "Q5005"], entities), live_settings, ctx)

    assert [e.signal for e in result.evidence] == ["wikidata_official_site"]
    assert result.evidence[0].url == "https://www.wikidata.org/wiki/Q5005"
    assert result.checks[0].scope == "https://www.wikidata.org/wiki/Q5005"


async def test_sin_candidatos_es_not_found(ctx, live_settings):
    result = await _run(_handler([], {}), live_settings, ctx)

    assert result.evidence == []
    assert result.checks[0].status == "not_found"


async def test_json_malformado_queda_como_error(ctx, live_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/w/api.php":
            return httpx.Response(200, json={"search": [{"id": "Q6006"}]})
        return httpx.Response(200, json={"sin": "entities"})

    result = await _run(handler, live_settings, ctx)

    assert result.evidence == []
    assert result.checks[0].status == "error"


async def test_busca_tambien_por_nombre_de_producto(live_settings, ctx):
    import httpx

    from taste.http import PageStore, Runtime
    from taste.signals import wikidata

    searched = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("api.php"):
            searched.append(request.url.params["search"])
            return httpx.Response(200, json={"search": []})
        return httpx.Response(404, json={})

    rt = Runtime(live_settings, transport=httpx.MockTransport(handler))
    try:
        await wikidata.collect(ctx, PageStore(rt, ["ledgerly.example"]), live_settings)
    finally:
        await rt.aclose()
    assert ctx.vendor_name in searched and ctx.product_name in searched
