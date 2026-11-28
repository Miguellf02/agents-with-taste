"""Señales deterministas del sitio (site.collect) con páginas simuladas. Sin red ni claves; dominios .example."""

from __future__ import annotations

import itertools

import httpx
import pytest

from taste import fetch
from taste.contracts import CollectorResult, ProductContext, ProductInput
from taste.http import PageStore, Runtime
from taste.signals import site
from taste.verify import quote_in_text

LONG = " ".join(f"filler{i}" for i in range(120))
FOOTER = "<footer>© 2026 Ledgerly GmbH</footer>"


def page(body: str, title: str = "Ledgerly", head: str = "") -> str:
    return f"<html><head><title>{title}</title>{head}</head><body>{body}<p>{LONG}</p></body></html>"


def nav(*items: tuple[str, str]) -> str:
    return "<nav>" + "".join(f'<a href="{h}">{t}</a>' for h, t in items) + "</nav>"


@pytest.fixture
def ctx_for():
    def build(url: str = "https://ledgerly.example/") -> ProductContext:
        return ProductContext(
            input=ProductInput(id="1", position=0, url=url), final_url=url, domain="ledgerly.example",
            registrable_domain="ledgerly.example", product_name="Ledgerly", vendor_name="Ledgerly GmbH",
            identity_confidence="high",
        )

    return build


@pytest.fixture
def run(settings, ctx_for):
    """Descarga el sitio simulado con el paso 0 y ejecuta el colector. Devuelve (resultado, store)."""

    counter = itertools.count()

    async def go(routes: dict[str, object]) -> tuple[CollectorResult, PageStore]:
        # caché propia por llamada: un test puede ejecutar varios sitios con las mismas URLs
        cfg = settings.model_copy(update={"cache_dir": settings.cache_dir / f"run{next(counter)}"})
        def handler(request: httpx.Request) -> httpx.Response:
            route = routes.get(f"{request.url.host}{request.url.path}")
            if route is None:
                return httpx.Response(404, text="nf")
            if isinstance(route, str):
                return httpx.Response(200, text=route, headers={"content-type": "text/html"})
            status, body, headers = route  # type: ignore[misc]
            return httpx.Response(status, text=body, headers={"content-type": "text/html", **headers})

        runtime = Runtime(cfg, transport=httpx.MockTransport(handler))
        store = PageStore(runtime, ["ledgerly.example"])
        ctx = ctx_for()
        await fetch.fetch_product(ctx.input, store, cfg)
        result = await site.collect(ctx, store, cfg)
        await runtime.aclose()
        return result, store

    return go


def sig(result: CollectorResult, name: str):
    return [e for e in result.evidence if e.signal == name]


def one(result: CollectorResult, name: str):
    found = sig(result, name)
    assert len(found) == 1, f"{name}: {[e.quote for e in found]}"
    return found[0]


def not_found(result: CollectorResult, name: str):
    return [c for c in result.checks if c.signal == name and c.status == "not_found"]


def assert_well_formed(result: CollectorResult, store: PageStore) -> None:
    ids = [e.id for e in result.evidence]
    assert len(ids) == len(set(ids)) and all(i.startswith("site-") for i in ids)
    for e in result.evidence:
        assert e.collector == "site" and e.method == "deterministic" and e.verified is True
        assert e.url.startswith("https://") and 0 < len(e.quote) <= 300
        if e.as_of:
            assert e.as_of <= "2026-11-27"
        text = store.text_for(e.url)
        if text and e.signal in {"copyright_year", "latest_dated_entry", "eol_notice", "legal_entity", "vat_or_register",
                                 "traction_contradiction", "placeholder_text", "av_bypass_instructions"}:
            assert quote_in_text(e.quote, text), (e.signal, e.quote)


async def test_old_copyright_is_yellow(run):
    result, store = await run({"ledgerly.example/": page("<footer>Copyright © 2019 Ledgerly</footer>")})
    e = one(result, "copyright_year")
    assert (e.value, e.polarity, e.severity_hint, e.category) == (2019, "-", "yellow", "liveness")
    assert e.url == "https://ledgerly.example/"
    assert_well_formed(result, store)


async def test_copyright_range_takes_max_and_dynamic_is_neutral(run):
    result, _ = await run({"ledgerly.example/": page("<footer>© 2015-2026 Ledgerly</footer>")})
    assert (one(result, "copyright_year").value, one(result, "copyright_year").polarity) == (2026, "neutral")
    dynamic = '<footer>© <script>document.write(new Date().getFullYear())</script> Ledgerly</footer>'
    result, _ = await run({"ledgerly.example/": page(dynamic)})
    e = one(result, "copyright_year")
    assert e.value == "dynamic" and e.severity_hint == "info"


async def test_latest_dated_entry_english_german_and_future_ignored(run):
    routes = {
        "ledgerly.example/": page(nav(("/changelog", "Changelog"))),
        "ledgerly.example/changelog": page(
            "<h1>Changelog</h1><ul><li>Version 2.4.1 released 20. Oktober 2026 with fixes</li>"
            "<li>Version 2.4.0 - March 5, 2026</li><li>1.0 on 12.01.2025</li><li>Planned: 2027-01-01 v3.0</li></ul>",
            title="Changelog",
        ),
    }
    result, store = await run(routes)
    e = one(result, "latest_dated_entry")
    assert e.value == "2026-10-20" and e.as_of == "2026-10-20" and e.polarity == "+"
    assert e.url == "https://ledgerly.example/changelog" and "20. Oktober 2026" in e.quote
    assert one(result, "latest_version").value == "2.4.1"
    assert_well_formed(result, store)


async def test_latest_dated_entry_old_is_neutral_and_formats(run):
    body = "<p>News: 3 September 2023 we shipped. Also 4 Sept 2022 and 2021-05-06 and 07.08.2020.</p>"
    routes = {"ledgerly.example/": page(nav(("/news", "News"))), "ledgerly.example/news": page(body, title="News")}
    result, _ = await run(routes)
    e = one(result, "latest_dated_entry")
    assert e.value == "2023-09-03" and e.polarity == "neutral"


async def test_no_changelog_is_not_found_check(run):
    result, _ = await run({"ledgerly.example/": page("hello")})
    assert not_found(result, "latest_dated_entry")
    assert not sig(result, "latest_dated_entry")


async def test_eol_notice_on_home_is_red(run):
    body = "<h1>Ledgerly Classic</h1><p>This product has been discontinued and is no longer supported since 2025.</p>"
    result, store = await run({"ledgerly.example/": page(body)})
    e = one(result, "eol_notice")
    assert (e.polarity, e.severity_hint, e.category) == ("-", "red", "liveness")
    assert "discontinued" in e.quote
    assert_well_formed(result, store)


async def test_eol_hedged_or_version_with_successor(run):
    hedged = "<p>We may discontinue features at any time. Terms apply.</p>"
    result, _ = await run({"ledgerly.example/": page(hedged)})
    assert not sig(result, "eol_notice")
    version = "<p>Version 4.2 is end of life; upgrade to version 5 (the successor).</p>"
    result, _ = await run({"ledgerly.example/": page(version)})
    e = one(result, "eol_notice")
    assert (e.polarity, e.severity_hint) == ("neutral", "info")


async def test_legacy_and_coming_soon(run):
    body = "<p>Ledgerly was formerly known as BookPal. Premium plans coming soon.</p>"
    result, _ = await run({"ledgerly.example/": page(body)})
    assert one(result, "legacy_or_replaced").severity_hint == "yellow"
    assert one(result, "coming_soon").polarity == "-"


async def test_legal_entity_vat_and_address(run):
    routes = {
        "ledgerly.example/": page(nav(("/impressum", "Impressum"))),
        "ledgerly.example/impressum": page(
            "<h1>Impressum</h1><p>Angaben gemäß § 5 TMG: Ledgerly GmbH, Musterstraße 12, 10115 Berlin. "
            "USt-IdNr.: DE123456789. Handelsregister: HRB 123456.</p>",
            title="Impressum",
        ),
    }
    result, store = await run(routes)
    entity = one(result, "legal_entity")
    assert entity.value == "Ledgerly GmbH" and entity.subject == "company" and entity.polarity == "+"
    assert entity.url == "https://ledgerly.example/impressum"
    assert "DE123456789" in str(one(result, "vat_or_register").value)
    assert one(result, "address").subject == "company"
    assert not not_found(result, "legal_entity") and not not_found(result, "address")
    assert_well_formed(result, store)


async def test_missing_imprint_is_not_found_with_scope(run):
    routes = {
        "ledgerly.example/": page(nav(("/about", "About")) + "Welcome to Ledgerly"),
        "ledgerly.example/about": page("We love books", title="About"),
    }
    result, _ = await run(routes)
    assert not sig(result, "legal_entity") and not sig(result, "address")
    check = not_found(result, "legal_entity")[0]
    assert check.subject == "company" and check.scope.startswith("2 pages")
    assert not_found(result, "address")


async def test_imprint_scope_mentions_the_imprint_path(run):
    routes = {
        "ledgerly.example/": page(nav(("/impressum", "Impressum"))),
        "ledgerly.example/impressum": page("Kontakt: info@ledgerly.example", title="Impressum"),
    }
    result, _ = await run(routes)
    assert not_found(result, "legal_entity")[0].scope == "2 pages incl. /impressum"


async def test_robots_blocked_imprint_is_error_not_absence(run):
    routes = {
        "ledgerly.example/": page(nav(("/impressum", "Impressum"))),
        "ledgerly.example/robots.txt": "User-agent: *\nDisallow: /impressum\n",
        "ledgerly.example/impressum": page("Ledgerly GmbH"),
    }
    result, _ = await run(routes)
    assert not not_found(result, "legal_entity")
    errors = [c for c in result.checks if c.signal == "legal_entity" and c.status == "error"]
    assert errors and errors[0].note == "robots"


async def test_tiny_legal_form(run):
    routes = {
        "ledgerly.example/": page(nav(("/impressum", "Impressum"))),
        "ledgerly.example/impressum": page("Max Muster Ledgerly GbR, Hauptstraße 1, 10115 Berlin", title="Impressum"),
    }
    result, _ = await run(routes)
    assert one(result, "legal_form_tiny").severity_hint == "yellow"


async def test_av_bypass_instructions_are_red(run):
    routes = {
        "ledgerly.example/": page(nav(("/download", "Download"))),
        "ledgerly.example/download": page(
            "<p>If Windows protected your PC appears, click More info and then Run anyway.</p>", title="Download"
        ),
    }
    result, store = await run(routes)
    e = one(result, "av_bypass_instructions")
    assert (e.polarity, e.severity_hint, e.category) == ("-", "red", "risk")
    assert e.url.endswith("/download")
    assert_well_formed(result, store)


async def test_traction_contradiction_requires_comparable_same_period_pair(run):
    routes = {
        "ledgerly.example/": page(nav(("/about", "About")) + "<p>In 2026 we serve 10,000 paying customers worldwide.</p>"),
        "ledgerly.example/about": page("<p>As of 2026 we serve 2,000 paying customers in total.</p>", title="About"),
    }
    result, store = await run(routes)
    contras = sig(result, "traction_contradiction")
    assert len(contras) == 2
    assert {c.value for c in contras} == {10000, 2000}
    assert all(c.polarity == "-" and c.severity_hint == "red" and c.as_of == "2026" for c in contras)
    assert f"incompatible_with={contras[1].id}" in (contras[0].note or "")
    assert f"incompatible_with={contras[0].id}" in (contras[1].note or "")
    assert_well_formed(result, store)


async def test_traction_growth_across_periods_and_unreconciled_or_different_metrics_are_not_red(run):
    # Crecimiento entre 2022 y 2026 -> posible evolución, no contradicción.
    growth_routes = {
        "ledgerly.example/": page(nav(("/about", "About")) + "<p>In 2026 we serve 10,000 paying customers.</p>"),
        "ledgerly.example/about": page("<p>In 2022 we had 2,000 paying customers.</p>", title="About"),
    }
    res_growth, _ = await run(growth_routes)
    assert not sig(res_growth, "traction_contradiction")
    claims_growth = sig(res_growth, "traction_claims")
    assert {(c.value, c.as_of) for c in claims_growth} == {(10000, "2026"), (2000, "2022")}

    # Métricas distintas (registered accounts vs paying customers vs downloads) y alcance grupo vs producto -> no Red.
    mixed_routes = {
        "ledgerly.example/": page(
            nav(("/about", "About"))
            + "<p>In 2026: 50,000 registered accounts, 4,000 paying customers, and 200,000 downloads.</p>"
        ),
        "ledgerly.example/about": page(
            "<p>In 2026 we serve 90,000 paying customers across our group.</p>", title="About"
        ),
    }
    res_mixed, _ = await run(mixed_routes)
    assert not sig(res_mixed, "traction_contradiction")
    assert len(sig(res_mixed, "traction_claims")) == 4

    # Cifras sin fecha ni periodo -> afirmaciones sin reconciliar, no señal roja.
    undated_routes = {
        "ledgerly.example/": page(nav(("/about", "About")) + "<p>Trusted by 10,000 customers worldwide.</p>"),
        "ledgerly.example/about": page("<p>We serve 2,000 customers in total.</p>", title="About"),
    }
    res_undated, _ = await run(undated_routes)
    assert not sig(res_undated, "traction_contradiction")
    undated_claims = sig(res_undated, "traction_claims")
    assert {c.value for c in undated_claims} == {10000, 2000}
    assert all(c.as_of is None and "period=unknown" in (c.note or "") for c in undated_claims)


async def test_observed_availability_undated_from_signup_flow(run):
    result, store = await run({
        "ledgerly.example/": page("<h1>Ledgerly</h1><p>Start your free trial today without dates.</p>"),
    })
    ev = one(result, "observed_availability")
    assert ev.category == "liveness" and ev.polarity == "+" and ev.as_of is None
    assert ev.value == "signup_flow_visible" and ev.note == "observed_availability_undated"
    assert_well_formed(result, store)


async def test_consistent_traction_is_not_a_contradiction(run):
    routes = {"ledgerly.example/": page("<p>10,000 customers. Over 10000 customers trust us. 5,000 users in Germany.</p>")}
    result, _ = await run(routes)
    assert not sig(result, "traction_contradiction")


async def test_placeholder_text(run):
    routes = {
        "ledgerly.example/": page(nav(("/pricing", "Pricing"))),
        "ledgerly.example/pricing": page("<h1>Pricing</h1><p>Only {{PRICE}} per month</p>", title="Pricing"),
    }
    result, store = await run(routes)
    e = one(result, "placeholder_text")
    assert e.value == "{{PRICE}}" and e.severity_hint == "yellow" and e.category == "looks"
    assert_well_formed(result, store)


async def test_dead_social_links(run):
    social = (
        '<footer><a href="#" aria-label="LinkedIn">in</a><a href="" class="twitter">t</a>'
        '<a href="https://youtube.example/@ledgerly" aria-label="YouTube">y</a></footer>'
    )
    result, _ = await run({"ledgerly.example/": page(social)})
    e = one(result, "dead_social_links")
    assert (e.polarity, e.severity_hint, e.value) == ("-", "yellow", 2)
    assert "linkedin" in e.quote and "twitter" in e.quote


async def test_single_dead_social_link_is_info_only(run):
    result, _ = await run({"ledgerly.example/": page('<a href="#" aria-label="Facebook">f</a>')})
    assert one(result, "dead_social_links").severity_hint == "info"


async def test_trust_signals_and_privacy_format(run):
    body = nav(("/privacy.pdf", "Privacy policy"), ("https://trust.vanta.example/ledgerly", "Trust center")) + (
        "<p>We are ISO 27001 certified and SOC 2 Type II. Our DPA and sub-processors list are available. "
        "Vibe-coded with love.</p>"
    )
    result, _ = await run({"ledgerly.example/": page(body)})
    certs = {e.value for e in sig(result, "certifications_claimed")}
    assert certs == {"ISO27001", "SOC2"}
    assert one(result, "trust_platform").value == "trust.vanta.example"
    assert one(result, "dpa_subprocessors").polarity == "+"
    assert one(result, "privacy_policy_format").value == "pdf"
    assert one(result, "vibe_coded_footer").severity_hint == "yellow"


async def test_no_privacy_link_is_not_found(run):
    result, _ = await run({"ledgerly.example/": page("hello")})
    assert not_found(result, "privacy_policy")
    assert not sig(result, "privacy_policy_format")


async def test_fake_discount_and_careers(run):
    routes = {
        "ledgerly.example/": page(nav(("/pricing", "Pricing"), ("/careers", "Careers"))),
        "ledgerly.example/pricing": page("<p><del>€99</del> €49 - 50% off today</p>", title="Pricing"),
        "ledgerly.example/careers": page(
            "<h1>Careers</h1><ul><li>Senior Backend Engineer</li><li>Account Executive DACH</li></ul>", title="Careers"
        ),
    }
    result, _ = await run(routes)
    d = one(result, "fake_discount")
    assert d.severity_hint == "yellow" and "50% off" in d.quote
    c = one(result, "careers_hiring")
    assert c.quote == "Senior Backend Engineer" and c.value == 2 and c.polarity == "+"


async def test_aux_files_and_headers(run):
    routes = {
        "ledgerly.example/": (200, page("hello"), {
            "last-modified": "Tue, 10 Nov 2026 10:00:00 GMT", "strict-transport-security": "max-age=63072000",
        }),
        "ledgerly.example/.well-known/security.txt": "Contact: mailto:security@ledgerly.example\nExpires: 2027-01-01T00:00:00Z\n",
        "ledgerly.example/sitemap.xml": (
            '<urlset><url><loc>https://ledgerly.example/a</loc><lastmod>2026-11-02</lastmod></url>'
            '<url><loc>https://ledgerly.example/b</loc><lastmod>2030-01-01</lastmod></url></urlset>'
        ),
    }
    result, store = await run(routes)
    sec = one(result, "security_txt")
    assert sec.url == "https://ledgerly.example/.well-known/security.txt" and sec.quote.startswith("Contact:")
    sm = one(result, "sitemap_latest_lastmod")
    assert sm.url == "https://ledgerly.example/sitemap.xml" and sm.value == "2026-11-02" and sm.polarity == "+"
    assert one(result, "last_modified_header").value == "2026-11-10"
    assert "max-age" in one(result, "hsts").quote
    assert_well_formed(result, store)


async def test_missing_aux_files_are_not_found(run):
    result, _ = await run({"ledgerly.example/": page("hello")})
    assert not sig(result, "security_txt") and not sig(result, "sitemap_latest_lastmod")
    assert not_found(result, "security_txt") and not_found(result, "sitemap_latest_lastmod")


async def test_js_rendered_home_never_reports_absence(run, monkeypatch):
    from taste.evidence import tavily

    async def unavailable(url, store, settings):
        raise tavily.SearchUnavailable("no_api_key")

    monkeypatch.setattr(tavily, "extract_page", unavailable)
    result, _ = await run({"ledgerly.example/": '<html><body><div id="root"></div></body></html>'})
    assert not not_found(result, "legal_entity") and not not_found(result, "privacy_policy")
    assert any(c.status == "error" and c.note == "js_rendered" for c in result.checks)


async def test_no_pages_returns_error_check(settings, ctx_for):
    runtime = Runtime(settings, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    store = PageStore(runtime, ["ledgerly.example"])
    result = await site.collect(ctx_for(), store, settings)
    await runtime.aclose()
    assert result.evidence == [] and result.checks[0].status == "error" and result.checks[0].note == "no_pages"


# --- falsos positivos genéricos -----------------------------------------------------------------------------
@pytest.mark.parametrize("body", [
    "<p>Set the password salt to a new value when the key reaches its end of life.</p>",
    "<p>Support für Windows 10 wurde eingestellt, bitte aktualisieren.</p>",
    '<p>Release 4.0 "End of Life Edition" is now available for everyone.</p>',
    "<p>Track end-of-life of your hardware assets and never miss a renewal.</p>",
    "<p>Manage the EOL dates of your servers in one dashboard.</p>",
    "<p>Note that Python 2 is end of life and no longer supported by the community.</p>",
])
async def test_eol_notice_ignores_other_subjects_and_features(run, body):
    result, _ = await run({"ledgerly.example/": page(body)})
    assert not [e for e in sig(result, "eol_notice") if e.severity_hint == "red"], [e.quote for e in sig(result, "eol_notice")]
    assert not sig(result, "eol_notice") or all(e.severity_hint == "info" for e in sig(result, "eol_notice"))


@pytest.mark.parametrize("body", [
    "<p>Notes: last release v6.2.3 - End of World Edition</p>",
    "<p>Latest news. The last release v6.2.3 shipped on 12 March 2026. Enjoy the End of Year Edition.</p>",
    "<p>The last release: 2026-03-01 brought dark mode. End of month report below.</p>",
    "<p>Our last release 6.2.3 is stable; end of support for Windows 7 was announced elsewhere.</p>",
    "<p>Ledgerly v6.2.3 \u2013 \"End of Days\" is out. Last release: v6.2.3</p>",
])
async def test_eol_notice_not_triggered_by_liveness_or_joke_names(run, body):
    result, _ = await run({"ledgerly.example/": page(body)})
    assert not sig(result, "eol_notice"), [e.quote for e in sig(result, "eol_notice")]


@pytest.mark.parametrize("body", [
    "<p>Version 34 will be the last release; development ends after 2026.</p>",
    "<p>Ledgerly 5 was the final release. There will be no further updates.</p>",
    "<p>Diese Version wird die letzte Version sein.</p>",
])
async def test_eol_notice_closing_phrases_still_detected(run, body):
    result, _ = await run({"ledgerly.example/": page(body)})
    assert sig(result, "eol_notice"), body


async def test_eol_notice_third_party_product_is_info_not_red(run):
    result, _ = await run({"ledgerly.example/": page("<p>Our migration guide: KeepSafe is discontinued upstream.</p>")})
    e = one(result, "eol_notice")
    assert (e.polarity, e.severity_hint) == ("neutral", "info")


async def test_eol_notice_about_own_product_by_name_still_red(run):
    result, store = await run({"ledgerly.example/": page("<p>Ledgerly for Linux is discontinued and no longer maintained.</p>")})
    e = one(result, "eol_notice")
    assert (e.polarity, e.severity_hint) == ("-", "red")
    assert_well_formed(result, store)


async def test_eol_notice_in_banner_is_red_even_without_name(run):
    body = '<div class="site-banner"><p>We have sunset the service, thank you for the ride.</p></div>'
    result, _ = await run({"ledgerly.example/": page(body)})
    assert one(result, "eol_notice").severity_hint == "red"


async def test_legal_entity_ignores_customer_sections_and_blog(run):
    home = page(
        nav(("/impressum", "Impressum"))
        + '<section class="customers"><h2>Our customers</h2><p>Acme Corp Inc. trusts us. Globex Holdings GmbH too.</p></section>'
        + '<div class="blog-list"><p>Case study: Initech Ltd. saved 40 hours.</p></div>'
        + "<footer>© 2026 Ledgerly GmbH</footer>"
    )
    result, store = await run({"ledgerly.example/": home})
    e = one(result, "legal_entity")
    assert e.value == "Ledgerly GmbH"
    assert "Acme" not in e.quote and "Globex" not in e.quote
    assert_well_formed(result, store)


async def test_legal_entity_not_taken_from_customer_names_without_vendor_match(run):
    home = page('<section class="logo-wall"><p>Initech Ltd. Hooli Inc. Pied Piper LLC</p></section>')
    result, _ = await run({"ledgerly.example/": home})
    assert not sig(result, "legal_entity")
    assert not_found(result, "legal_entity")


async def test_legal_entity_prefers_vendor_match_over_other_names(run):
    routes = {
        "ledgerly.example/": page(nav(("/impressum", "Impressum"))),
        "ledgerly.example/impressum": page(
            "<p>Hosting by Cloudnest GmbH. Operator: Ledgerly GmbH, Musterstraße 12, 10115 Berlin.</p>", title="Impressum"
        ),
    }
    result, _ = await run(routes)
    assert one(result, "legal_entity").value == "Ledgerly GmbH"


async def test_traction_ignores_animated_counter_initial_values(run):
    body = (
        '<span class="counter" data-count="8700000">9</span> customers '
        '<span class="counter" data-target="8.7">0</span>M customers and 8.7M customers worldwide.'
    )
    routes = {
        "ledgerly.example/": page(nav(("/about", "About")) + f"<p>{body}</p>"),
        "ledgerly.example/about": page("<p>Used by 9 customers in the pilot.</p>", title="About"),
    }
    result, _ = await run(routes)
    assert not sig(result, "traction_contradiction")
    assert all(c.value >= 100 for c in sig(result, "traction_claims"))


async def test_traction_ignores_rankings_and_small_numbers(run):
    routes = {
        "ledgerly.example/": page(nav(("/about", "About")) + "<p>Trusted by Fortune 100 companies.</p>"),
        "ledgerly.example/about": page("<p>Chosen by Fortune 500 companies and Top 500 brands.</p>", title="About"),
    }
    result, _ = await run(routes)
    assert not sig(result, "traction_contradiction") and not sig(result, "traction_claims")


async def test_traction_counter_value_in_data_attribute_is_ignored(run):
    routes = {
        "ledgerly.example/": page(
            nav(("/about", "About")) + '<p><span data-purecounter-end="5000">500</span> users already.</p>'
        ),
        "ledgerly.example/about": page("<p>Over 5,000 users trust Ledgerly.</p>", title="About"),
    }
    result, _ = await run(routes)
    assert not sig(result, "traction_contradiction")


async def test_frameset_home_is_not_reported_as_js_rendered(run):
    routes = {
        "ledgerly.example/": "<html><head><title>L</title></head><frameset><frame src='/main.html'></frameset></html>",
        "ledgerly.example/main.html": page("Welcome to Ledgerly. © 2019 Ledgerly GmbH", title="Main"),
    }
    result, _ = await run(routes)
    assert not [c for c in result.checks if c.note == "js_rendered"]


async def test_relative_sitemap_in_robots_is_resolved(run):
    routes = {
        "ledgerly.example/": page("Welcome to Ledgerly. © 2026 Ledgerly GmbH"),
        "ledgerly.example/robots.txt": "User-agent: *\nSitemap: /custom-sitemap.xml\n",
        "ledgerly.example/custom-sitemap.xml": (
            "<urlset><url><loc>https://ledgerly.example/</loc><lastmod>2026-10-15</lastmod></url></urlset>"
        ),
    }
    result, store = await run(routes)
    ev = one(result, "sitemap_latest_lastmod")
    assert ev.value == "2026-10-15"
    assert ev.url == "https://ledgerly.example/custom-sitemap.xml"
    assert_well_formed(result, store)
