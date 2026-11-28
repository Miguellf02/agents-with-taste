"""Colector GitHub con transporte falso: repo archivado, repo activo con release, sin enlace y errores."""

from __future__ import annotations

from typing import Any

import httpx
from pydantic import SecretStr

from taste.contracts import ProductContext
from taste.http import Page, PageStore, Runtime
from taste.signals import github

URL = "https://ledgerly.example/"
REPO_WEB = "https://github.com/ledger-works/ledgerly-core"
REPO_LINK = (REPO_WEB, "Source code")


def _page(links: list[tuple[str, str]]) -> Page:
    return Page(url=URL, final_url=URL, status=200, headers={}, html="", text="", links=links)


def _api(repo: Any, release: Any = None, release_status: int = 200, contributors: Any = None,
         repo_status: int = 200, seen: list[httpx.Request] | None = None):
    """Respuestas sintéticas de la API de GitHub, indexadas por ruta."""
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path
        if path == "/repos/ledger-works/ledgerly-core":
            if repo_status != 200:
                return httpx.Response(repo_status, json={"message": "error sintético"})
            return httpx.Response(200, json=repo)
        if path == "/repos/ledger-works/ledgerly-core/releases/latest":
            if release_status != 200:
                return httpx.Response(release_status, json={"message": "Not Found"})
            return httpx.Response(200, json=release)
        if path == "/repos/ledger-works/ledgerly-core/contributors":
            return httpx.Response(200, json=contributors)
        return httpx.Response(404, json={"message": "Not Found"})
    return handler


async def _run(handler, settings, ctx: ProductContext, links, *, page_links=True):
    runtime = Runtime(settings, transport=httpx.MockTransport(handler))
    store = PageStore(runtime, ["ledgerly.example"])
    store.pages[URL] = _page(links)
    try:
        return await github.collect(ctx, store, settings)
    finally:
        await runtime.aclose()


async def test_repo_archivado_es_rojo_y_sin_push_reciente(ctx, live_settings):
    repo = {"stargazers_count": 42, "forks_count": 3, "archived": True, "pushed_at": "2019-01-01T10:00:00Z"}
    handler = _api(repo, release_status=404, contributors=[{"login": "sintetico-a"}])

    result = await _run(handler, live_settings, ctx, [REPO_LINK])

    by_signal = {e.signal: e for e in result.evidence}
    archived = by_signal["repo_archived"]
    assert archived.polarity == "-"
    assert archived.severity_hint == "red"
    assert archived.url == REPO_WEB
    assert archived.quote == "archived=true; pushed_at=2019-01-01T10:00:00Z"
    assert "last_push_stale" not in by_signal
    assert by_signal["github_activity"].value == 42
    assert by_signal["single_maintainer"].polarity == "neutral"
    assert all(e.id.startswith("github-") and e.verified and e.method == "deterministic" for e in result.evidence)
    release_check = [c for c in result.checks if c.signal == "github_release"]
    assert release_check[0].status == "not_found"
    assert [c.status for c in result.checks if c.signal == "github_repo"] == ["found"]


async def test_repo_activo_con_release_reciente_suma(ctx, live_settings):
    repo = {"stargazers_count": 1234, "forks_count": 56, "archived": False, "pushed_at": "2026-11-01T10:00:00Z"}
    release = {
        "tag_name": "v2.3.0", "published_at": "2026-10-01T09:00:00Z",
        "html_url": "https://github.com/ledger-works/ledgerly-core/releases/tag/v2.3.0",
    }
    contributors = [{"login": f"sintetico-{i}"} for i in range(5)]
    handler = _api(repo, release=release, contributors=contributors)

    result = await _run(handler, live_settings, ctx, [REPO_LINK])

    by_signal = {e.signal: e for e in result.evidence}
    assert by_signal["release_recent"].polarity == "+"
    assert by_signal["release_recent"].url == release["html_url"]
    assert by_signal["release_recent"].as_of == "2026-10-01T09:00:00Z"
    assert by_signal["github_activity"].quote == "pushed_at=2026-11-01T10:00:00Z; stars=1234; forks=56"
    assert "single_maintainer" not in by_signal
    assert "repo_archived" not in by_signal and "last_push_stale" not in by_signal
    assert not [e for e in result.evidence if e.polarity == "-"]


async def test_sin_enlace_a_github_es_not_found_sin_peticiones(ctx, live_settings):
    seen: list[httpx.Request] = []
    handler = _api({}, seen=seen)

    result = await _run(handler, live_settings, ctx, [("https://github.com/sponsors/x", ""),
                                                     ("https://github.com/ledger-works", "org")])

    assert result.evidence == []
    assert seen == []
    assert len(result.checks) == 1
    assert result.checks[0].status == "not_found"
    assert result.checks[0].signal == "github_repo"


async def test_repo_stale_sin_archivar_es_amarillo(ctx, live_settings):
    repo = {"stargazers_count": 7, "forks_count": 0, "archived": False, "pushed_at": "2023-01-01T00:00:00Z"}
    handler = _api(repo, release_status=404, contributors=[{"login": "sintetico-a"}, {"login": "sintetico-b"}])

    result = await _run(handler, live_settings, ctx, [REPO_LINK])

    stale = [e for e in result.evidence if e.signal == "last_push_stale"]
    assert len(stale) == 1
    assert stale[0].polarity == "-"
    assert stale[0].severity_hint == "yellow"
    assert [e.signal for e in result.evidence if e.signal == "single_maintainer"] == ["single_maintainer"]


async def test_error_403_del_repo_queda_como_check_error(ctx, live_settings):
    result = await _run(_api({}, repo_status=403), live_settings, ctx, [REPO_LINK])

    assert result.evidence == []
    assert len(result.checks) == 1
    assert result.checks[0].status == "error"
    assert result.checks[0].note == "http_403"


async def test_token_viaja_en_cabecera_y_no_en_evidencia(ctx, live_settings):
    token = "token-sintetico-de-prueba"
    settings = live_settings.model_copy(update={"github_token": SecretStr(token)})
    repo = {"stargazers_count": 1, "forks_count": 0, "archived": False, "pushed_at": "2026-11-01T10:00:00Z"}
    seen: list[httpx.Request] = []

    result = await _run(_api(repo, release_status=404, contributors=[], seen=seen), settings, ctx, [REPO_LINK])

    assert seen and all(r.headers.get("Authorization") == f"Bearer {token}" for r in seen)
    assert token not in result.model_dump_json()


async def test_sin_token_no_hay_cabecera_authorization(ctx, live_settings):
    repo = {"stargazers_count": 1, "forks_count": 0, "archived": False, "pushed_at": "2026-11-01T10:00:00Z"}
    seen: list[httpx.Request] = []

    await _run(_api(repo, release_status=404, contributors=[], seen=seen), live_settings, ctx, [REPO_LINK])

    assert seen and all("Authorization" not in r.headers for r in seen)


def test_pick_repos_elige_el_mas_citado_y_otra_org():
    hrefs = [
        "https://github.com/ledger-works/ledgerly-core",
        "https://github.com/ledger-works/ledgerly-core/releases",
        "https://github.com/ledger-works/ledgerly-core",
        "https://github.com/ledger-works/ledgerly-sdk",
        "https://github.com/other-org/ledgerly-cli",
    ]
    chosen = github.pick_repos(hrefs)
    assert [r.slug for r in chosen] == ["ledger-works/ledgerly-core", "other-org/ledgerly-cli"]


def test_repo_from_href_ignora_orgs_y_paginas_reservadas():
    assert github.repo_from_href("https://github.com/ledger-works") is None
    assert github.repo_from_href("https://github.com/sponsors/ledger-works") is None
    assert github.repo_from_href("https://github.com/features/actions") is None
    assert github.repo_from_href("https://example.org/ledger-works/ledgerly") is None
    assert github.repo_from_href("https://github.com/ledger-works/ledgerly.git").name == "ledgerly"
