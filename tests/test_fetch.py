"""Paso 0 (fetch): página fina, prioridad y tope de páginas, robots y empresa en otro dominio. Sin red ni claves."""

from __future__ import annotations

import httpx
import pytest

from taste import fetch
from taste.contracts import ProductContext, ProductInput
from taste.evidence import tavily
from taste.http import PageStore, Runtime

LONG = " ".join(f"word{i}" for i in range(200))  # > 400 caracteres de texto visible


def html(body: str, title: str = "Ledgerly") -> str:
    return f"<html><head><title>{title}</title></head><body>{body} <p>{LONG}</p></body></html>"


def make_runtime(settings, routes: dict[str, object]) -> tuple[Runtime, list[str]]:
    """Transporte falso: `routes` mapea "host/ruta" → html, (status, html) o (status, html, headers)."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.url.host}{request.url.path}"
        seen.append(key)
        route = routes.get(key)
        if route is None:
            return httpx.Response(404, text="not found")
        if isinstance(route, str):
            return httpx.Response(200, text=route, headers={"content-type": "text/html"})
        status, body, *rest = route  # type: ignore[misc]
        headers = {"content-type": "text/html", **(rest[0] if rest else {})}
        return httpx.Response(status, text=body, headers=headers)

    return Runtime(settings, transport=httpx.MockTransport(handler)), seen


def links(*items: tuple[str, str]) -> str:
    return "<nav>" + "".join(f'<a href="{href}">{text}</a>' for href, text in items) + "</nav>"


@pytest.fixture
def product() -> ProductInput:
    return ProductInput(id="1", position=0, url="https://ledgerly.example/")


async def test_thin_page_uses_tavily_fallback(settings, product, monkeypatch):
    routes = {
        "ledgerly.example/": '<html><body><div id="root"></div></body></html>',
        "ledgerly.example/impressum": html("Ledgerly GmbH", title="Imprint"),
    }
    runtime, _ = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    rendered = "Ledgerly is bookkeeping software. " + LONG + " [Imprint](https://ledgerly.example/impressum)"
    calls: list[str] = []

    async def fake_extract(url, page_store, settings):
        calls.append(url)
        return rendered

    monkeypatch.setattr(tavily, "extract_page", fake_extract)
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert calls == ["https://ledgerly.example/"]
    assert result.js_rendered is True
    assert result.checks == []
    assert result.homepage is not None and "bookkeeping software" in result.homepage.text
    assert not fetch.is_thin(result.homepage)
    assert [p.final_url for p in result.pages][-1] == "https://ledgerly.example/impressum"


async def test_thin_page_without_tavily_is_js_rendered_check(settings, product, monkeypatch):
    runtime, _ = make_runtime(settings, {"ledgerly.example/": "<html><body>Please enable JavaScript</body></html>"})
    store = PageStore(runtime, ["ledgerly.example"])

    async def unavailable(url, page_store, settings):
        raise tavily.SearchUnavailable("no_api_key")

    monkeypatch.setattr(tavily, "extract_page", unavailable)
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert result.js_rendered is True
    assert [(c.status, c.note) for c in result.checks] == [("error", "js_rendered")]
    assert fetch.is_thin(result.homepage)


async def test_page_priority_and_cap(settings, product):
    nav = links(
        ("/contact", "Contact"), ("/careers", "Careers"), ("/customers", "Customers"), ("/datenschutz", "Datenschutz"),
        ("/trust", "Trust"), ("/changelog", "Changelog"), ("/pricing", "Pricing"), ("/ueber-uns", "Über uns"),
        ("/impressum", "Impressum"), ("/blog", "Blog"), ("/faq", "FAQ"), ("/docs", "Docs"),
    )
    routes = {"ledgerly.example/": html(nav)}
    for path in ("contact", "careers", "customers", "datenschutz", "trust", "changelog", "pricing", "ueber-uns",
                 "impressum", "blog", "faq", "docs"):
        routes[f"ledgerly.example/{path}"] = html(f"<h1>{path}</h1>", title=path)
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    paths = [p.final_url.removeprefix("https://ledgerly.example") for p in result.pages]
    assert paths[0] == "/"
    assert paths[1:] == [
        "/impressum", "/ueber-uns", "/pricing", "/changelog", "/trust", "/datenschutz", "/customers",
    ]
    # la home más 7: quedan 2 páginas del tope de 10 para las sondas de otros colectores
    assert len(result.pages) == 8
    html_gets = [k for k in seen if not k.endswith(("robots.txt", "sitemap.xml", "security.txt"))]
    assert len(html_gets) <= 8
    assert "ledgerly.example/careers" not in seen and "ledgerly.example/contact" not in seen
    assert "ledgerly.example/faq" not in seen and "ledgerly.example/docs" not in seen
    # robots, sitemap y security.txt se piden aparte
    assert {"ledgerly.example/robots.txt", "ledgerly.example/sitemap.xml",
            "ledgerly.example/.well-known/security.txt"} <= set(seen)


async def test_eol_on_home_moves_changelog_first(settings, product):
    nav = links(("/impressum", "Impressum"), ("/about", "About"), ("/pricing", "Pricing"), ("/changelog", "Changelog"))
    routes = {"ledgerly.example/": html(nav + "<p>This product is deprecated; moved to Ledgerly Next.</p>")}
    for path in ("impressum", "about", "pricing", "changelog"):
        routes[f"ledgerly.example/{path}"] = html(path, title=path)
    runtime, _ = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert result.pages[1].final_url.endswith("/changelog")
    assert result.pages[2].final_url.endswith("/impressum")


async def test_robots_disallow_is_error_check_not_page(settings, product):
    nav = links(("/impressum", "Impressum"), ("/about", "About"))
    routes = {
        "ledgerly.example/": html(nav),
        "ledgerly.example/robots.txt": "User-agent: *\nDisallow: /impressum\n",
        "ledgerly.example/impressum": html("secret", title="imprint"),
        "ledgerly.example/about": html("about", title="about"),
    }
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert "ledgerly.example/impressum" not in seen
    assert [p.final_url for p in result.pages] == ["https://ledgerly.example/", "https://ledgerly.example/about"]
    robots = [c for c in store.checks if c.note == "robots"]
    assert len(robots) == 1 and robots[0].status == "error" and robots[0].scope.endswith("/impressum")


async def test_homepage_blocked_by_robots(settings, product):
    routes = {"ledgerly.example/robots.txt": "User-agent: *\nDisallow: /\n", "ledgerly.example/": html("x")}
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert result.homepage is None and result.pages == []
    assert "ledgerly.example/" not in seen
    assert any(c.note == "robots" and c.status == "error" for c in store.checks)


async def test_redirect_to_new_domain_is_vendor_and_chain_recorded(settings):
    product = ProductInput(id="2", position=1, url="https://old-ledgerly.example/")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "old-ledgerly.example" and request.url.path == "/":
            return httpx.Response(301, headers={"location": "https://newledger.example/"})
        if request.url.host == "newledger.example" and request.url.path == "/":
            return httpx.Response(200, text=html(links(("/impressum", "Impressum"))), headers={"content-type": "text/html"})
        if request.url.host == "newledger.example" and request.url.path == "/impressum":
            return httpx.Response(200, text=html("imprint"), headers={"content-type": "text/html"})
        return httpx.Response(404)

    runtime = Runtime(settings, transport=httpx.MockTransport(handler))
    store = PageStore(runtime, [])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert result.final_url == "https://newledger.example/"
    assert result.redirect_chain[0] == "https://old-ledgerly.example/"
    assert result.redirect_chain[-1] == "https://newledger.example/"
    assert {"old-ledgerly.example", "newledger.example"} <= store.vendor_domains
    assert [p.final_url for p in result.pages] == ["https://newledger.example/", "https://newledger.example/impressum"]


async def test_sitemap_supplies_missing_pages(settings, product):
    sitemap = (
        '<urlset><url><loc>https://ledgerly.example/legal-notice</loc></url>'
        '<url><loc>https://other.example/impressum</loc></url></urlset>'
    )
    routes = {
        "ledgerly.example/": html("<p>no nav</p>"),
        "ledgerly.example/sitemap.xml": sitemap,
        "ledgerly.example/legal-notice": html("imprint", title="imprint"),
    }
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert [p.final_url for p in result.pages][-1] == "https://ledgerly.example/legal-notice"
    assert not any(k.startswith("other.example") for k in seen)


def _ctx(extra: list[str]) -> ProductContext:
    return ProductContext(
        input=ProductInput(id="1", position=0, url="https://ledgerly.example/"),
        final_url="https://ledgerly.example/", domain="ledgerly.example", registrable_domain="ledgerly.example",
        extra_domains=extra, product_name="Ledgerly", vendor_name="Ledgerly Holding", identity_confidence="high",
    )


async def test_company_pages_fetched_when_no_imprint(settings, product):
    routes = {
        "ledgerly.example/": html("<p>Product page</p>"),
        "holding.example/": html(links(("/imprint", "Imprint"), ("/about", "About"), ("/jobs", "Jobs"))),
        "holding.example/imprint": html("Holding GmbH", title="Imprint"),
        "holding.example/about": html("about us", title="About"),
        "holding.example/jobs": html("jobs", title="Jobs"),
    }
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    await fetch.fetch_product(product, store, settings)
    pages = await fetch.fetch_company_pages(_ctx(["holding.example"]), store, settings)
    await runtime.aclose()
    assert [p.final_url for p in pages] == [
        "https://holding.example/", "https://holding.example/imprint", "https://holding.example/about",
    ]
    assert "holding.example" in store.vendor_domains
    assert "holding.example/jobs" not in seen


async def test_company_pages_skipped_when_imprint_exists(settings, product):
    routes = {
        "ledgerly.example/": html(links(("/impressum", "Impressum"))),
        "ledgerly.example/impressum": html("Ledgerly GmbH", title="Impressum"),
        "holding.example/": html("holding"),
    }
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    await fetch.fetch_product(product, store, settings)
    pages = await fetch.fetch_company_pages(_ctx(["holding.example"]), store, settings)
    await runtime.aclose()
    assert pages == []
    assert "holding.example/" not in seen


FRAMESET = (
    "<html><head><title>Ledgerly</title></head><frameset cols='20%,80%'>"
    "<frame src='menu.html'><frame src='/content/main.html'><frame src='https://other.example/ad.html'>"
    "</frameset></html>"
)


async def test_frameset_home_uses_same_site_frames_as_pages(settings, product, monkeypatch):
    routes = {
        "ledgerly.example/": FRAMESET,
        "ledgerly.example/menu.html": html(links(("/impressum", "Impressum"), ("/pricing", "Pricing")), title="Menu"),
        "ledgerly.example/content/main.html": html("Ledgerly keeps your books. " + LONG, title="Main"),
        "ledgerly.example/impressum": html("Ledgerly GmbH", title="Impressum"),
        "ledgerly.example/pricing": html("Plans", title="Pricing"),
        "other.example/ad.html": html("ad"),
    }

    async def no_extract(url, page_store, settings):  # pragma: no cover - no debe llamarse
        raise AssertionError("con frames con texto no hace falta Tavily")

    monkeypatch.setattr(tavily, "extract_page", no_extract)
    runtime, seen = make_runtime(settings, routes)
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    urls = [p.final_url for p in result.pages]
    assert urls[:3] == [
        "https://ledgerly.example/", "https://ledgerly.example/menu.html", "https://ledgerly.example/content/main.html",
    ]
    assert "https://ledgerly.example/impressum" in urls and "https://ledgerly.example/pricing" in urls
    assert "other.example/ad.html" not in seen
    assert result.js_rendered is False and result.checks == []
    assert fetch.has_frames(result.homepage)
    html_gets = [k for k in seen if not k.endswith(("robots.txt", "sitemap.xml", "security.txt"))]
    assert len(html_gets) <= 8


async def test_thin_home_without_frames_still_js_rendered(settings, product, monkeypatch):
    async def unavailable(url, page_store, settings):
        raise tavily.SearchUnavailable("no_api_key")

    monkeypatch.setattr(tavily, "extract_page", unavailable)
    runtime, _ = make_runtime(settings, {"ledgerly.example/": "<html><body>Hi</body></html>"})
    store = PageStore(runtime, ["ledgerly.example"])
    result = await fetch.fetch_product(product, store, settings)
    await runtime.aclose()
    assert result.js_rendered is True and not fetch.has_frames(result.homepage)


def test_announcements_cuenta_como_changelog():
    from taste.fetch import classify

    assert classify("https://p.example/announcements.html", "Announcements") == "changelog"
    assert classify("https://p.example/history.html", "Release history") == "changelog"
