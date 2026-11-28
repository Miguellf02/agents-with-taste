from __future__ import annotations

import httpx

from taste import events, pipeline
from taste.contracts import ProductInput
from taste.http import PageStore, Runtime


def test_noop_without_bus():
    assert not events.active()
    events.emit("anything", x=1)  # no bus: nothing happens, no error
    assert events.source_start("https://a.example/") is None


async def test_subscribe_replays_after_seq_and_closes():
    bus = events.EventBus("r")
    bus.emit("a")
    bus.emit("b")
    queue = bus.subscribe(after_seq=1)
    bus.emit("c")
    bus.close()
    got = []
    while (ev := await queue.get()) is not None:
        got.append(ev["type"])
    assert got == ["b", "c"]


async def test_mock_pipeline_emits_phases_identity_findings(settings):
    bus = events.EventBus("r")
    token = events.RUN_BUS.set(bus)
    try:
        await pipeline.run_products([ProductInput(id="1", position=0, url="https://ledgerly.example/")], settings)
    finally:
        events.RUN_BUS.reset(token)
    types = [e["type"] for e in bus.events]
    phases = [e["phase"] for e in bus.events if e["type"] == "phase.started"]
    assert phases == ["fetch", "identify", "collect", "judge", "verify", "write"]
    assert "identity" in types and "verdict.draft" in types and "citation.checked" in types
    found = [e for e in bus.events if e["type"] == "finding"]
    assert {f["status"] for f in found} >= {"found", "not_found", "error"}
    assert all(f["label"] and f["section"] for f in found)


async def test_http_hooks_emit_sources(live_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "rdap.org":
            return httpx.Response(200, json={"events": []})
        return httpx.Response(200, html="<html><body>hello</body></html>")

    bus = events.EventBus("r")
    token = events.RUN_BUS.set(bus)
    rt = Runtime(live_settings, transport=httpx.MockTransport(handler))
    try:
        store = PageStore(rt, ["v.example"])
        await store.fetch("https://v.example/")
        await rt.get_json("https://rdap.org/domain/v.example")
    finally:
        await rt.aclose()
        events.RUN_BUS.reset(token)
    fetching = [e for e in bus.events if e["type"] == "source.fetching"]
    done = [e for e in bus.events if e["type"] == "source.done"]
    assert [f["kind"] for f in fetching] == ["vendor", "registry"]
    assert fetching[1]["asking"] == "When was the domain registered?"
    assert [d["id"] for d in done] == [f["id"] for f in fetching] and all(d["http_status"] == 200 for d in done)
