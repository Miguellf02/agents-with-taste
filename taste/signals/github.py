"""Colector GitHub: vida y mantenimiento del repositorio del vendor (determinista, API pública).

Busca enlaces ``github.com/<org>/<repo>`` en las páginas del vendor, elige el repo más citado (y un segundo
solo si su organización es distinta) y consulta la API REST pública. Sin enlace, ``Check(not_found)``: la
ausencia de GitHub nunca es una señal negativa. 403, rate limit o JSON inválido → ``Check(error)``.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from taste.config import Settings, now_iso
from taste.contracts import Check, CollectorResult, Evidence, ProductContext
from taste.http import PageStore

log = logging.getLogger(__name__)

NAME = "github"
API = "https://api.github.com/repos"
WEB = "https://github.com"
MAX_REPOS = 2
STALE_DAYS = 2 * 365
RECENT_RELEASE_DAYS = 365
_SEGMENT = re.compile(r"[A-Za-z0-9_.-]+")
# Primer segmento de github.com que no es una organización (páginas de producto o de cuenta).
RESERVED = frozenset({
    "about", "actions", "advisories", "apps", "blog", "codespaces", "collections", "contact", "copilot",
    "customer-stories", "enterprise", "events", "explore", "features", "issues", "join", "login", "marketplace",
    "new", "notifications", "orgs", "packages", "pricing", "pulls", "readme", "resources", "search", "security",
    "settings", "signup", "site", "solutions", "sponsors", "team", "topics", "trending", "users",
})


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def web_url(self) -> str:
        return f"{WEB}/{self.slug}"


def repo_from_href(href: str) -> RepoRef | None:
    """``RepoRef`` si el enlace apunta a ``github.com/<org>/<repo>``; None para orgs, páginas reservadas y ruido."""
    parts = urlsplit(href)
    if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
        return None
    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 2:
        return None
    owner, name = segments[0], segments[1].removesuffix(".git")
    if owner.lower() in RESERVED or name.startswith("."):
        return None
    if not (_SEGMENT.fullmatch(owner) and _SEGMENT.fullmatch(name)):
        return None
    return RepoRef(owner, name)


def pick_repos(hrefs: list[str]) -> list[RepoRef]:
    """El repo más citado y, si existe, otro de organización distinta. Empates: orden de aparición."""
    counts: Counter[str] = Counter()
    first: dict[str, RepoRef] = {}
    for href in hrefs:
        ref = repo_from_href(href)
        if ref is None:
            continue
        key = ref.slug.lower()
        first.setdefault(key, ref)
        counts[key] += 1
    if not counts:
        return []
    ranked = [first[key] for key, _ in counts.most_common()]
    chosen = [ranked[0]]
    for other in ranked[1:]:
        if other.owner.lower() != ranked[0].owner.lower():
            chosen.append(other)
            break
    return chosen


def _headers(settings: Settings) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if settings.github_token is not None:
        headers["Authorization"] = f"Bearer {settings.github_token.get_secret_value()}"
    return headers


def _note(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    return type(exc).__name__


def _day(stamp: str) -> date:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()


def _as_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"campo {field} ausente o no numérico")
    return value


def _check(signal: str, status: str, scope: str, note: str | None = None, ids: list[str] | None = None) -> Check:
    return Check(
        collector=NAME, signal=signal, subject="product", status=status, scope=scope,  # type: ignore[arg-type]
        note=note, evidence_ids=ids or [],
    )


def _add(out: CollectorResult, page_store: PageStore, *, signal: str, polarity: str, severity: str, url: str,
         quote: str, value: str | int | bool | None, as_of: str | None) -> None:
    out.evidence.append(Evidence(
        id=page_store.next_id(NAME), collector=NAME, category="liveness", subject="product", signal=signal,
        value=value, polarity=polarity, severity_hint=severity, url=url, quote=quote[:300],  # type: ignore[arg-type]
        as_of=as_of, retrieved_at=now_iso(), method="deterministic", verified=True,
    ))


async def _optional_json(
    page_store: PageStore, url: str, *, headers: dict[str, str], signal: str, out: CollectorResult,
    params: dict[str, Any] | None = None,
) -> Any | None:
    """Consulta secundaria: un fallo se registra como Check de ese signal y no tumba el repo."""
    try:
        return await page_store.runtime.get_json(url, params=params, headers=headers)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            out.checks.append(_check(signal, "not_found", url, "sin datos en la API (404)"))
        else:
            out.checks.append(_check(signal, "error", url, _note(exc)))
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("github %s no disponible (%s)", signal, _note(exc))
        out.checks.append(_check(signal, "error", url, _note(exc)))
    return None


async def _collect_repo(ref: RepoRef, page_store: PageStore, settings: Settings, out: CollectorResult) -> None:
    """Evidencias y Checks de un repo. Un fallo de la consulta principal lanza y lo decide el llamador."""
    headers = _headers(settings)
    today = settings.today()
    repo = await page_store.runtime.get_json(f"{API}/{ref.slug}", headers=headers)
    if not isinstance(repo, dict):
        raise ValueError("respuesta del repo que no es un objeto JSON")
    pushed = repo.get("pushed_at")
    if not isinstance(pushed, str):
        raise ValueError("repo sin pushed_at")
    stars = _as_int(repo.get("stargazers_count"), "stargazers_count")
    forks = _as_int(repo.get("forks_count"), "forks_count")
    archived = repo.get("archived") is True
    pushed_age = (today - _day(pushed)).days

    _add(out, page_store, signal="github_activity", polarity="neutral", severity="info", url=ref.web_url,
         quote=f"pushed_at={pushed}; stars={stars}; forks={forks}", value=stars, as_of=pushed)
    if archived:
        _add(out, page_store, signal="repo_archived", polarity="-", severity="red", url=ref.web_url,
             quote=f"archived=true; pushed_at={pushed}", value=True, as_of=pushed)
    elif pushed_age > STALE_DAYS:
        _add(out, page_store, signal="last_push_stale", polarity="-", severity="yellow", url=ref.web_url,
             quote=f"pushed_at={pushed}", value=pushed, as_of=pushed)

    release = await _optional_json(
        page_store, f"{API}/{ref.slug}/releases/latest", headers=headers, signal="github_release", out=out
    )
    if isinstance(release, dict):
        published = release.get("published_at") or release.get("created_at")
        if isinstance(published, str) and (today - _day(published)).days <= RECENT_RELEASE_DAYS:
            html = release.get("html_url")
            url = html if isinstance(html, str) and html.startswith(f"{WEB}/") else f"{ref.web_url}/releases/latest"
            tag = str(release.get("tag_name") or "")
            _add(out, page_store, signal="release_recent", polarity="+", severity="info", url=url,
                 quote=f"tag_name={tag}; published_at={published}", value=tag or None, as_of=published)

    contributors = await _optional_json(
        page_store, f"{API}/{ref.slug}/contributors", headers=headers, signal="github_contributors", out=out,
        params={"per_page": 100},
    )
    if isinstance(contributors, list):
        count = len(contributors)
        if count <= 2:
            _add(out, page_store, signal="single_maintainer", polarity="neutral", severity="info",
                 url=f"{ref.web_url}/graphs/contributors", quote=f"contributors_count={count}", value=count,
                 as_of=None)
    elif contributors is not None:
        out.checks.append(_check("github_contributors", "error", ref.web_url, "respuesta que no es lista"))

    ids = [ev.id for ev in out.evidence]
    out.checks.append(_check("github_repo", "found", ref.web_url, None, ids))


async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult:
    """Liveness y mantenimiento desde GitHub. ``ctx`` no se usa: el enlace al repo sale de las páginas del vendor."""
    out = CollectorResult()
    pages = page_store.vendor_pages()
    if not pages:
        out.checks.append(_check("github_repo", "error", "vendor_pages", "sin páginas del vendor para buscar enlaces"))
        return out
    hrefs = [href for page in pages for href, _ in page.links]
    repos = pick_repos(hrefs)
    if not repos:
        out.checks.append(_check("github_repo", "not_found", "vendor_pages",
                                 "sin enlace a github.com/<org>/<repo> en las páginas del vendor"))
        return out
    for ref in repos:
        local = CollectorResult()
        try:
            await _collect_repo(ref, page_store, settings, local)
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            log.warning("github %s no consultado (%s)", ref.slug, _note(exc))
            out.checks.append(_check("github_repo", "error", ref.web_url, _note(exc)))
            continue
        out.evidence.extend(local.evidence)
        out.checks.extend(local.checks)
    return out
