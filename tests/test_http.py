from __future__ import annotations

import httpx

from taste.http import PageStore, Runtime, registrable_domain


def _handler(robots: str = ""):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        return httpx.Response(200, html=f"<html><body><p>page {request.url.path}</p></body></html>")
    return handle


def test_registrable_domain():
    assert registrable_domain("https://www.shop.foo.co.uk/x") == "foo.co.uk"
    assert registrable_domain("docs.bar.com") == "bar.com"


async def test_page_cap_shared(live_settings):
    rt = Runtime(live_settings, transport=httpx.MockTransport(_handler()))
    store = PageStore(rt, ["v.example"])
    pages = [await store.fetch(f"https://v.example/p{i}", collector="fetch" if i < 6 else "verify") for i in range(12)]
    await rt.aclose()
    assert sum(p is not None for p in pages) == 10
    assert [c.note for c in store.checks] == ["page_cap", "page_cap"]


async def test_external_host_cap(live_settings):
    rt = Runtime(live_settings, transport=httpx.MockTransport(_handler()))
    store = PageStore(rt, ["v.example"])
    got = [await store.fetch(f"https://press.example/{i}") for i in range(3)]
    await rt.aclose()
    assert sum(p is not None for p in got) == 2


async def test_robots_disallow_is_error_check(live_settings):
    rt = Runtime(live_settings, transport=httpx.MockTransport(_handler("User-agent: *\nDisallow: /docs")))
    store = PageStore(rt, ["v.example"])
    assert await store.fetch("https://v.example/docs/a") is None
    assert (await store.fetch("https://v.example/")).ok
    await rt.aclose()
    assert store.checks[0].status == "error" and store.checks[0].note == "robots"


async def test_probe_does_not_spend_cap(live_settings):
    def handle(request):
        if request.url.host.startswith("status."):
            raise httpx.ConnectError("nxdomain")
        return _handler()(request)

    rt = Runtime(live_settings, transport=httpx.MockTransport(handle))
    store = PageStore(rt, ["v.example"])
    assert await store.fetch("https://status.v.example/", probe=True) is None
    await rt.aclose()
    assert store.vendor_pages_used("v.example") == 0 and store.checks == []


async def test_relative_or_bad_urls_never_crash(live_settings):
    rt = Runtime(live_settings, transport=httpx.MockTransport(_handler()))
    store = PageStore(rt, ["v.example"])
    assert await rt.fetch_aux("/") == (0, "")
    assert await store.fetch("/sitemap.xml") is None
    await rt.aclose()
    assert store.checks[0].note == "invalid_url"


async def test_robots_disallow_does_not_spend_page_cap(live_settings):
    rt = Runtime(live_settings, transport=httpx.MockTransport(_handler("User-agent: *\nDisallow: /blocked")))
    store = PageStore(rt, ["v.example"])
    assert await store.fetch("https://v.example/blocked/1") is None
    assert await store.fetch("https://v.example/blocked/2") is None
    await rt.aclose()
    assert store.vendor_pages_used("v.example") == 0
    assert [c.note for c in store.checks] == ["robots", "robots"]


class _AsyncProbeTransport(httpx.AsyncBaseTransport):
    def __init__(self, responses: dict[str, int | Exception]):
        self.responses = responses
        self.html_200 = 0
        self.page_requests: list[str] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        import asyncio

        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        await asyncio.sleep(0.01)
        self.page_requests.append(str(request.url))
        outcome = self.responses.get(request.url.host, 200)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome == 200:
            self.html_200 += 1
            return httpx.Response(200, html=f"<html><body><p>page {request.url}</p></body></html>")
        return httpx.Response(outcome, text="not found")


async def test_concurrent_probes_all_200_respect_wire_cap(live_settings):
    import asyncio

    subs = ("status", "trust", "security", "docs", "help")
    transport = _AsyncProbeTransport({f"{s}.v.example": 200 for s in subs})
    rt = Runtime(live_settings, transport=transport)
    store = PageStore(rt, ["v.example"])
    for i in range(9):
        assert (await store.fetch(f"https://v.example/p{i}")).ok
    pages = await asyncio.gather(*(store.fetch(f"https://{s}.v.example/", probe=True) for s in subs))
    await rt.aclose()
    assert sum(p is not None for p in pages) == 1
    assert transport.html_200 == 10
    assert len(transport.page_requests) == 10
    assert store.vendor_pages_used("v.example") == 10
    assert not [c for c in store.checks if c.note == "page_cap"]


async def test_concurrent_probes_failures_release_slot_for_valid_probe(live_settings):
    import asyncio

    subs = ("status", "trust", "security", "docs", "help")
    transport = _AsyncProbeTransport({
        "status.v.example": httpx.ConnectError("nxdomain"),
        "trust.v.example": 404,
        "security.v.example": 404,
        "docs.v.example": 200,
        "help.v.example": 404,
    })
    rt = Runtime(live_settings, transport=transport)
    store = PageStore(rt, ["v.example"])
    for i in range(9):
        assert (await store.fetch(f"https://v.example/p{i}")).ok
    pages = await asyncio.gather(*(store.fetch(f"https://{s}.v.example/", probe=True) for s in subs))
    await rt.aclose()
    by_sub = dict(zip(subs, pages, strict=True))
    assert by_sub["docs"] is not None and by_sub["docs"].ok
    assert transport.html_200 == 10
    assert store.vendor_pages_used("v.example") == 10
    assert not [c for c in store.checks if c.note == "page_cap"]
