"""Ejecución «live» de punta a punta sin red ni claves: transporte HTTP falso, juez falso, sin Tavily."""

from __future__ import annotations

import json
import re

import httpx

from taste import pipeline
from taste.contracts import Flag, JudgeOutput, ProductInput
from taste.judge import llm

HOME = """<html><head><title>Ledgerly - bookkeeping</title></head><body>
<nav><a href="/impressum">Impressum</a> <a href="/changelog">Changelog</a> <a href="/pricing">Pricing</a></nav>
<h1>Ledgerly</h1><p>Bookkeeping for small businesses in Germany. Bank feeds, invoices and VAT returns in one place.
Thousands of freelancers and small companies use Ledgerly every day to keep their books in order.</p>
<p>Start your free trial today and connect your bank account in minutes. Our support team answers in German and English.</p>
<footer>© 2026 Ledgerly GmbH</footer></body></html>"""
IMPRINT = """<html><body><h1>Impressum</h1><p>Ledgerly GmbH, Torstraße 1, 10119 Berlin. Amtsgericht Charlottenburg,
HRB 123456 B. USt-IdNr. DE123456789.</p></body></html>"""
CHANGELOG = """<html><body><h1>Changelog</h1><p>Version 4.12.0 - 2026-09-30: Bank feeds for more banks.</p>
<p>Version 4.11.0 - 2026-08-12: Faster exports.</p></body></html>"""


def handler(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, request.url.path
    if host == "ledgerly.example":
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /admin")
        pages = {"/": HOME, "/impressum": IMPRINT, "/changelog": CHANGELOG}
        if path in pages:
            return httpx.Response(200, html=pages[path])
        return httpx.Response(404, text="not found")
    if host == "rdap.org":
        return httpx.Response(200, json={"events": [{"eventAction": "registration", "eventDate": "2012-05-01T00:00:00Z"}]})
    if host == "web.archive.org":
        return httpx.Response(200, json=[["timestamp", "original", "statuscode"],
                                         ["20120601000000", "http://ledgerly.example/", "200"]])
    return httpx.Response(404, json={})


async def fake_judge(runtime, ctx, pack, settings, exclude_id=None):
    ids = re.findall(r"^\[([a-z]+-\d+)\]", pack, flags=re.M)
    assert len(ids) >= 2, pack
    liveness_id = next(
        m.group(1) for m in re.finditer(r"^\[([a-z]+-\d+)\].*(?:latest_dated_entry|observed_availability)", pack, flags=re.M)
    )
    legal_id = next(
        m.group(1) for m in re.finditer(r"^\[([a-z]+-\d+)\].*legal_entity", pack, flags=re.M)
    )
    flags = [
        Flag(text="The vendor shows verified recent changelog activity.", severity="green", evidence_ids=[liveness_id],
             axis="product", decisive=True, claim_kind="liveness"),
        Flag(text="Imprint names Ledgerly GmbH.", severity="green", evidence_ids=[legal_id],
             axis="company", decisive=True, claim_kind="accountability"),
        Flag(text="Invented claim citing a missing id.", severity="red", evidence_ids=["tavily-99"]),
    ]
    return JudgeOutput(product="Ledgerly (bookkeeping)", vendor="Ledgerly GmbH", product_label="Green",
                       company_label="Green", flags=flags, reasoning="Alive and accountable. Therefore Green.",
                       confidence="high"), ["Judge: fake"]


async def no_llm(*args, **kwargs):
    return None


async def test_live_pipeline_offline(live_settings, tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "judge", fake_judge)
    monkeypatch.setattr(llm, "call_structured", no_llm)
    out = tmp_path / "v.csv"
    verdicts = await pipeline.run_products(
        [ProductInput(id="1", position=0, url="https://ledgerly.example/")], live_settings, out_csv=out,
        transport=httpx.MockTransport(handler),
    )
    v = verdicts[0]
    assert not v.failed, v.trace
    assert v.mode == "live" and v.overall == "Green"
    assert v.flags_red == [] and v.flags_green[0].endswith("]")
    notes = {c.note for c in v.checks if c.status == "error"}
    assert "no_api_key" in notes  # sin Tavily la ejecución sigue
    assert any(e.signal == "legal_entity" for e in v.evidence)
    data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert data[0]["overall"] == "Green"



async def test_session_mode_pauses_and_resumes(live_settings, tmp_path):
    """Modo sesión: cada llamada al modelo deja su petición y el producto se pausa; con respuestas, avanza."""
    import importlib

    session = tmp_path / "session"
    s = live_settings.model_copy(update={"session_judge_dir": session})
    inputs = [ProductInput(id="1", position=0, url="https://ledgerly.example/")]
    first = await pipeline.run_products(inputs, s, transport=httpx.MockTransport(handler))
    assert first[0].failed and "SessionPending: identify" in first[0].trace[1]
    requests = list((session / "llm" / "1").glob("*.request.json"))
    assert len(requests) == 1
    req = json.loads(requests[0].read_text(encoding="utf-8"))
    module, name = req["schema"].split(":")
    schema = getattr(importlib.import_module(module), name)
    fields = schema.model_json_schema()["properties"]
    assert "product_name" in fields or "vendor_name" in fields
