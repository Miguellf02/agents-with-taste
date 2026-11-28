"""Cliente HTTP educado compartido y almacén de páginas por producto.

- `Runtime`: uno por ejecución. Cliente httpx, caché en disco, semáforos globales, robots por host,
  un request en vuelo por host del vendor con >= 0.5 s entre peticiones.
- `PageStore`: uno por producto. Tope de 10 páginas HTML por dominio registrable del vendor (compartido por
  crawl, follow-up y verificación), <= 2 por host externo, robots.txt respetado, textos de Tavily
  registrados para verificar citas. Todo lo que no se pudo mirar queda como `Check(status="error")`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from selectolax.lexbor import LexborHTMLParser
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from taste import events
from taste.cache import DiskCache, key_of
from taste.config import Settings, now_iso
from taste.contracts import Check, Subject

log = logging.getLogger(__name__)

_MULTI_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.jp", "co.nz", "com.br", "co.za",
    "com.cn", "com.tr", "com.mx", "co.in", "co.kr", "com.sg", "com.hk", "co.il", "com.ar", "com.pl", "co.at",
}

# Hosts de APIs/archivos: sus URLs son registros que un humano puede abrir aunque no los descarguemos como página.
RECORD_HOSTS = (
    "rdap.org", "web.archive.org", "archive.org", "api.github.com", "github.com", "nvd.nist.gov",
    "haveibeenpwned.com", "wikidata.org", "tranco-list.eu", "crt.sh", "cisa.gov", "hn.algolia.com",
    "news.ycombinator.com",
)

_EXEMPT_PATHS = ("/robots.txt", "/sitemap.xml", "/.well-known/security.txt")


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def registrable_domain(host_or_url: str) -> str:
    """Heurística de dominio registrable (sin lista pública de sufijos): eTLD de dos niveles conocidos."""
    host = host_of(host_or_url) if "/" in host_or_url else host_or_url.lower().removeprefix("www.")
    host = host.split(":")[0].strip(".")
    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in _MULTI_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


def is_record_url(url: str) -> bool:
    host = host_of(url)
    return any(host == h or host.endswith("." + h) for h in RECORD_HOSTS)


@dataclass
class Page:
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    html: str
    text: str
    title: str = ""
    meta_description: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (href absoluto, texto del link)
    images: list[tuple[str, str]] = field(default_factory=list)  # (src absoluto, alt)
    fetched_at: str = ""
    redirect_chain: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def parse_html(html: str, base_url: str) -> dict[str, Any]:
    """Texto visible, título, meta, links e imágenes con selectolax (lexbor)."""
    tree = LexborHTMLParser(html or "")
    title_node = tree.css_first("title")
    title = title_node.text(strip=True) if title_node else ""
    meta = ""
    for node in tree.css("meta"):
        name = (node.attributes.get("name") or node.attributes.get("property") or "").lower()
        if name in ("description", "og:description") and not meta:
            meta = (node.attributes.get("content") or "").strip()
    links: list[tuple[str, str]] = []
    for node in tree.css("a"):
        href = (node.attributes.get("href") or "").strip()
        if href:
            links.append((urljoin(base_url, href) if not href.startswith("#") else href, node.text(strip=True)))
    images: list[tuple[str, str]] = []
    for node in tree.css("img"):
        src = (node.attributes.get("src") or node.attributes.get("data-src") or "").strip()
        images.append((urljoin(base_url, src) if src else "", (node.attributes.get("alt") or "").strip()))
    for tag in ("script", "style", "noscript", "template", "svg"):
        for node in tree.css(tag):
            node.decompose()
    body = tree.body
    text = body.text(separator=" ", strip=True) if body else tree.text(separator=" ", strip=True)
    text = " ".join(text.split())
    return {"title": title, "meta_description": meta, "links": links, "images": images, "text": text}


class RobotsPolicy:
    """robots.txt de un host. Ilegible o 404 → se permite; 401/403 → no se pasa."""

    def __init__(self, parser: RobotFileParser | None, user_agent: str) -> None:
        self._parser = parser
        self._ua = user_agent

    @classmethod
    def from_text(cls, text: str, user_agent: str) -> RobotsPolicy:
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        return cls(parser, user_agent)

    @classmethod
    def allow_all(cls, user_agent: str) -> RobotsPolicy:
        return cls(None, user_agent)

    @classmethod
    def deny_all(cls, user_agent: str) -> RobotsPolicy:
        return cls.from_text("User-agent: *\nDisallow: /", user_agent)

    def allows(self, url: str) -> bool:
        if self._parser is None:
            return True
        return self._parser.can_fetch(self._ua, url) and self._parser.can_fetch("*", url)

    def crawl_delay(self) -> float | None:
        if self._parser is None:
            return None
        delay = self._parser.crawl_delay(self._ua) or self._parser.crawl_delay("*")
        return float(delay) if delay is not None else None


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return False


class Runtime:
    """Recursos compartidos por todos los productos de una ejecución."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.client = httpx.AsyncClient(
            headers={"User-Agent": settings.user_agent},
            follow_redirects=True,
            timeout=httpx.Timeout(settings.vendor_timeout_s),
            transport=transport,
        )
        self.cache = DiskCache(settings.cache_dir, read=settings.use_cache, write=True)
        self.sem_tavily = asyncio.Semaphore(settings.tavily_concurrency)
        self.sem_llm = asyncio.Semaphore(settings.anthropic_concurrency)
        self.sem_api = asyncio.Semaphore(settings.api_concurrency)
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._robots: dict[str, RobotsPolicy] = {}
        self._robots_lock = asyncio.Lock()
        self._aux: dict[str, tuple[int, str]] = {}

    async def aclose(self) -> None:
        await self.client.aclose()

    # --- APIs externas (RDAP, CDX, GitHub, Wikidata...) -------------------------------------------
    async def get_json(
        self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
        timeout: float | None = None, cache: bool = True,
    ) -> Any:
        """GET JSON con eventos para la UI (no-op sin bus). La lógica está en `_get_json`."""
        if not events.active():
            return await self._get_json(url, params=params, headers=headers, timeout=timeout, cache=cache)
        cached = cache and self.cache.get("api", key_of("json", url, params)) is not None
        sid, t0 = events.source_start(url, asking=events.asking_for(url)), time.perf_counter()
        try:
            body = await self._get_json(url, params=params, headers=headers, timeout=timeout, cache=cache)
        except httpx.HTTPStatusError as exc:
            events.source_done(sid, http_status=exc.response.status_code, started=t0, error=type(exc).__name__)
            raise
        except httpx.HTTPError as exc:
            events.source_done(sid, started=t0, error=type(exc).__name__)
            raise
        events.source_done(sid, http_status=200, started=t0, cached=cached)
        return body

    async def _get_json(
        self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
        timeout: float | None = None, cache: bool = True,
    ) -> Any:
        """GET a una API pública con caché, semáforo y reintentos (429/5xx/transporte). Lanza httpx.HTTPError."""
        key = key_of("json", url, params)
        if cache:
            hit = self.cache.get("api", key)
            if hit is not None:
                return hit["body"]
        async with self.sem_api:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception(_retryable), stop=stop_after_attempt(3),
                wait=wait_exponential_jitter(multiplier=1.0, max=8), reraise=True,
            ):
                with attempt:
                    response = await self.client.get(
                        url, params=params, headers=headers, timeout=timeout or self.settings.api_timeout_s
                    )
                    response.raise_for_status()
        body = response.json()
        if cache:
            self.cache.put("api", key, {"url": url, "body": body})
        return body

    async def get_text(
        self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        """GET de texto con eventos para la UI (no-op sin bus). La lógica está en `_get_text`."""
        if not events.active():
            return await self._get_text(url, params=params, headers=headers, timeout=timeout)
        cached = self.cache.get("api", key_of("text", url, params)) is not None
        sid, t0 = events.source_start(url, asking=events.asking_for(url)), time.perf_counter()
        try:
            status, text = await self._get_text(url, params=params, headers=headers, timeout=timeout)
        except httpx.HTTPError as exc:
            events.source_done(sid, started=t0, error=type(exc).__name__)
            raise
        events.source_done(sid, http_status=status, started=t0, size=len(text), cached=cached)
        return status, text

    async def _get_text(
        self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, str]:
        """GET de texto a una API/archivo externo con caché. Devuelve (status, texto); errores de red lanzan."""
        key = key_of("text", url, params)
        hit = self.cache.get("api", key)
        if hit is not None:
            return int(hit["status"]), str(hit["body"])
        async with self.sem_api:
            response = await self.client.get(
                url, params=params, headers=headers, timeout=timeout or self.settings.api_timeout_s
            )
        if response.status_code < 500:
            self.cache.put("api", key, {"url": url, "status": response.status_code, "body": response.text})
        return response.status_code, response.text

    # --- Robots y ritmo por host -------------------------------------------------------------------
    async def robots_for(self, url: str) -> RobotsPolicy:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._robots:
            return self._robots[origin]
        async with self._robots_lock:
            if origin in self._robots:
                return self._robots[origin]
            status, text = await self.fetch_aux(origin + "/robots.txt")
            if status in (401, 403):
                policy = RobotsPolicy.deny_all(self.settings.user_agent)
            elif 200 <= status < 300 and text:
                policy = RobotsPolicy.from_text(text, self.settings.user_agent)
            else:
                policy = RobotsPolicy.allow_all(self.settings.user_agent)
            self._robots[origin] = policy
            return policy

    async def fetch_aux(self, url: str) -> tuple[int, str]:
        """robots.txt, sitemap.xml y security.txt: exentos del tope, una vez por ejecución. (0, "") si falla."""
        if url in self._aux:
            return self._aux[url]
        if not url.lower().startswith(("http://", "https://")):
            return (0, "")
        key = key_of("aux", url)
        hit = self.cache.get("pages", key)
        if hit is not None:
            result = (int(hit["status"]), str(hit["text"]))
        else:
            try:
                response = await self.client.get(url, timeout=self.settings.vendor_timeout_s)
                result = (response.status_code, response.text if response.status_code < 400 else "")
                self.cache.put("pages", key, {"status": result[0], "text": result[1]})
            except (httpx.HTTPError, ValueError) as exc:
                log.info("aux no disponible %s (%s)", url, type(exc).__name__)
                result = (0, "")
        self._aux[url] = result
        return result

    async def polite_get(self, url: str, *, delay: float | None = None) -> httpx.Response:
        host = host_of(url)
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = (delay or self.settings.min_delay_per_host_s) - (time.monotonic() - self._host_last.get(host, 0.0))
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await self.client.get(url, timeout=self.settings.vendor_timeout_s)
            finally:
                self._host_last[host] = time.monotonic()


class PageStore:
    """Páginas y textos de un producto. Es el único camino para descargar HTML de vendors o terceros."""

    def __init__(self, runtime: Runtime, vendor_domains: list[str] | None = None) -> None:
        self.runtime = runtime
        self.settings = runtime.settings
        self.vendor_domains: set[str] = {registrable_domain(d) for d in (vendor_domains or []) if d}
        self.pages: dict[str, Page] = {}
        self.texts: dict[str, str] = {}  # texto crudo de Tavily (search raw_content / extract) por URL
        self.checks: list[Check] = []
        self.queries_done: set[str] = set()
        self._count_vendor: dict[str, int] = {}
        self._count_external: dict[str, int] = {}
        self._inflight_vendor_probes: dict[str, int] = {}
        self._inflight_external_probes: dict[str, int] = {}
        self._ids: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self._cap_cond = asyncio.Condition(self._lock)

    # --- utilidades --------------------------------------------------------------------------------
    def next_id(self, prefix: str) -> str:
        """Id de evidencia único por producto: "<prefix>-<n>"."""
        self._ids[prefix] = self._ids.get(prefix, 0) + 1
        return f"{prefix}-{self._ids[prefix]}"

    def add_vendor_domain(self, domain_or_url: str) -> None:
        d = registrable_domain(domain_or_url)
        if d:
            self.vendor_domains.add(d)

    def is_vendor(self, url: str) -> bool:
        return registrable_domain(url) in self.vendor_domains

    def vendor_pages_used(self, domain_or_url: str) -> int:
        return self._count_vendor.get(registrable_domain(domain_or_url), 0)

    def vendor_pages(self) -> list[Page]:
        """Páginas del vendor descargadas con éxito, sin duplicados, en orden de descarga."""
        seen: set[int] = set()
        out: list[Page] = []
        for page in self.pages.values():
            if id(page) in seen or not page.ok:
                continue
            seen.add(id(page))
            if self.is_vendor(page.final_url) or self.is_vendor(page.url):
                out.append(page)
        return out

    def register_text(self, url: str, text: str) -> None:
        if text and url not in self.texts:
            self.texts[url] = text

    def text_for(self, url: str) -> str | None:
        page = self.pages.get(url)
        if page is not None and page.ok:
            return page.text + " " + " ".join(alt for _, alt in page.images if alt)
        return self.texts.get(url)

    def is_reachable(self, url: str) -> bool:
        """La URL se descargó bien, tenemos su texto de Tavily, o es un registro de API/archivo."""
        page = self.pages.get(url)
        return (page is not None and page.ok) or url in self.texts or is_record_url(url)

    def _error(self, collector: str, signal: str, subject: Subject, scope: str, note: str) -> None:
        self.checks.append(Check(collector=collector, signal=signal, subject=subject, status="error", scope=scope, note=note))

    # --- descarga ----------------------------------------------------------------------------------
    async def _reserve_slot(
        self, url: str, *, reg: str, host: str, is_vendor_reg: bool, probe: bool, collector: str, subject: Subject
    ) -> tuple[bool, Page | None]:
        """Reserva plaza antes de salir a red. Si el cupo está lleno por sondas en vuelo, espera a que resuelvan."""
        counts = self._count_vendor if is_vendor_reg else self._count_external
        inflight = self._inflight_vendor_probes if is_vendor_reg else self._inflight_external_probes
        cap_key = reg if is_vendor_reg else host
        limit = self.settings.max_pages_per_vendor if is_vendor_reg else self.settings.max_pages_per_external_host
        async with self._cap_cond:
            while True:
                if url in self.pages:
                    return False, self.pages[url]
                if counts.get(cap_key, 0) < limit:
                    counts[cap_key] = counts.get(cap_key, 0) + 1
                    if probe:
                        inflight[cap_key] = inflight.get(cap_key, 0) + 1
                    return True, None
                if inflight.get(cap_key, 0) > 0:
                    await self._cap_cond.wait()
                    continue
                if not probe:
                    self._error(collector, "fetch", subject, url, "page_cap")
                return False, None

    async def _commit_probe(self, reg: str, host: str, is_vendor_reg: bool) -> None:
        inflight = self._inflight_vendor_probes if is_vendor_reg else self._inflight_external_probes
        cap_key = reg if is_vendor_reg else host
        async with self._cap_cond:
            inflight[cap_key] = max(0, inflight.get(cap_key, 1) - 1)
            self._cap_cond.notify_all()

    async def _release_slot(self, reg: str, host: str, is_vendor_reg: bool, *, probe: bool) -> None:
        counts = self._count_vendor if is_vendor_reg else self._count_external
        inflight = self._inflight_vendor_probes if is_vendor_reg else self._inflight_external_probes
        cap_key = reg if is_vendor_reg else host
        async with self._cap_cond:
            counts[cap_key] = max(0, counts.get(cap_key, 1) - 1)
            if probe:
                inflight[cap_key] = max(0, inflight.get(cap_key, 1) - 1)
            self._cap_cond.notify_all()

    async def fetch(
        self, url: str, *, collector: str = "fetch", subject: Subject = "product", probe: bool = False
    ) -> Page | None:
        """`_fetch` con eventos para la UI (no-op sin bus ni para páginas ya descargadas)."""
        if not events.active() or url in self.pages:
            return await self._fetch(url, collector=collector, subject=subject, probe=probe)
        cached = self.runtime.cache.get("pages", key_of("page", url)) is not None
        sid = events.source_start(url, collector=collector, kind=events.source_kind(url, vendor=self.is_vendor(url)),
                                  asking=events.asking_for(url, collector))
        t0 = time.perf_counter()
        page = await self._fetch(url, collector=collector, subject=subject, probe=probe)
        if page is None:
            last = self.checks[-1] if self.checks and self.checks[-1].scope.startswith(url[:60]) else None
            events.source_done(sid, started=t0, cached=cached, error=(last.note if last else "skipped"))
        else:
            events.source_done(sid, http_status=page.status, started=t0, size=len(page.html), cached=cached)
        return page

    async def _fetch(
        self, url: str, *, collector: str = "fetch", subject: Subject = "product", probe: bool = False
    ) -> Page | None:
        """GET educado de una página. None si robots, tope de páginas, red o timeout (queda un Check error).

        `probe=True` (sondas de subdominios): reserva plaza antes de pedir y la libera si no devuelve HTML 200;
        un fallo no deja Check.
        """
        if url in self.pages:
            return self.pages[url]
        if not url.lower().startswith(("http://", "https://")):
            if not probe:
                self._error(collector, "fetch", subject, url[:200], "invalid_url")
            return None
        path = urlsplit(url).path or "/"
        exempt = path in _EXEMPT_PATHS
        reg = registrable_domain(url)
        host = host_of(url)
        is_vendor_reg = reg in self.vendor_domains
        reserved = False
        if not exempt:
            reserved, existing = await self._reserve_slot(
                url, reg=reg, host=host, is_vendor_reg=is_vendor_reg, probe=probe, collector=collector, subject=subject
            )
            if existing is not None:
                return existing
            if not reserved:
                return None
        committed = False
        try:
            robots = await self.runtime.robots_for(url)
            if not robots.allows(url):
                if not probe:
                    self._error(collector, "fetch", subject, url, "robots")
                return None
            key = key_of("page", url)
            hit = self.runtime.cache.get("pages", key)
            if hit is not None:
                page = self._build(url, hit)
            else:
                try:
                    response = await self.runtime.polite_get(url, delay=robots.crawl_delay())
                except httpx.HTTPError as exc:
                    if probe:
                        return None
                    committed = True
                    note = "timeout" if isinstance(exc, httpx.TimeoutException) else f"network:{type(exc).__name__}"
                    self._error(collector, "fetch", subject, url, note)
                    return None
                ctype = response.headers.get("content-type", "")
                is_text = "html" in ctype or "text" in ctype or "xml" in ctype or not ctype
                raw = {
                    "status": response.status_code,
                    "final_url": str(response.url),
                    "headers": {k.lower(): v for k, v in response.headers.items()},
                    "html": response.text[:2_000_000] if is_text else "",
                    "chain": [str(r.url) for r in response.history],
                    "fetched_at": now_iso(),
                }
                if response.status_code < 500:
                    self.runtime.cache.put("pages", key, raw)
                page = self._build(url, raw)
            if page.final_url != url and host_of(page.final_url) != host_of(url):
                target_robots = await self.runtime.robots_for(page.final_url)
                if not target_robots.allows(page.final_url):
                    if not probe:
                        self._error(collector, "fetch", subject, page.final_url, "robots")
                    return None
            if probe and (not page.ok or "html" not in page.headers.get("content-type", "html")):
                return None
            if not page.ok:
                self._error(collector, "fetch", subject, url, f"http_{page.status}")
            self.pages[url] = page
            self.pages.setdefault(page.final_url, page)
            if reserved and probe:
                await self._commit_probe(reg, host, is_vendor_reg)
            committed = True
            return page
        finally:
            if reserved and not committed:
                await self._release_slot(reg, host, is_vendor_reg, probe=probe)

    @staticmethod
    def _build(url: str, raw: dict[str, Any]) -> Page:
        parsed = parse_html(raw.get("html", ""), raw.get("final_url", url))
        return Page(
            url=url, final_url=raw.get("final_url", url), status=int(raw.get("status", 0)),
            headers=dict(raw.get("headers", {})), html=raw.get("html", ""), text=parsed["text"],
            title=parsed["title"], meta_description=parsed["meta_description"], links=parsed["links"],
            images=parsed["images"], fetched_at=raw.get("fetched_at", now_iso()), redirect_chain=list(raw.get("chain", [])),
        )
