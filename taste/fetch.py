"""Paso 0 del pipeline: descarga la home y hasta 7 páginas clave del vendor, más robots, sitemap y security.txt.

Todo el HTML pasa por `PageStore.fetch` (robots, tope de 10 páginas por dominio, ritmo por host). Lo que no se pudo
mirar queda como `Check(status="error")`; que una web se renderice con JavaScript nunca es culpa del vendor.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from taste.config import Settings
from taste.contracts import Check, ProductContext, ProductInput
from taste.evidence import tavily
from taste.http import Page, PageStore, host_of, registrable_domain

log = logging.getLogger(__name__)

COLLECTOR = "fetch"

# Máximo de páginas del vendor en el crawl: la home más 7 (el tope duro de 10 lo aplica PageStore). Los 2 huecos
# restantes quedan para las sondas de otros colectores (p. ej. imprint de la empresa o páginas de docs).
MAX_EXTRA_PAGES = 7
MAX_FRAMES = 3  # frames/iframes mismo-sitio que se descargan cuando la home es fina; cuentan para MAX_EXTRA_PAGES
THIN_TEXT_CHARS = 400
SPA_TEXT_CHARS = 1500  # con marcadores de SPA, un texto por debajo de esto sigue siendo «fino»
RENDERED_HEADER = "x-taste-rendered"  # marca en memoria: el texto de la home viene de Tavily extract

# Categorías de página por prioridad (menor = antes). `privacy` y `terms` se evalúan antes que `imprint`
# para que «/legal/privacy» no se confunda con el aviso legal.
_CATEGORY_PATTERNS: dict[str, str] = {
    "privacy": r"privacy|datenschutz|privacidad|confidentialit\w*",
    "terms": r"terms|agb|tos|nutzungsbedingungen|conditions",
    "imprint": r"impressum|imprint|legal notice|legal|anbieterkennzeichnung|aviso legal|rechtliche hinweise|rechtliches",
    "about": r"about|about us|company|uber uns|ueber uns|über uns|unternehmen|team|wer wir sind",
    "pricing": r"pricing|prices?|plans|store|buy|preise|preis|shop|kaufen|purchase|tarife",
    "changelog": (
        r"changelog|change log|releases?|release notes|what s new|whats new|announcements?|history|"
        r"news|blog|download|downloads|version|"
        r"updates|neuigkeiten|aktuelles|presse|press"
    ),
    "security": r"security|trust|trust center|trustcenter|compliance|sicherheit",
    "customers": r"customers|case studies|case study|referenzen|kunden|success stories|references",
    "careers": r"careers|jobs|karriere|stellenangebote|join us",
    "contact": r"contact|kontakt|contact us",
}
_RANK: dict[str, int] = {
    "imprint": 0, "about": 1, "pricing": 2, "changelog": 3, "security": 4, "privacy": 5,
    "customers": 6, "careers": 7, "contact": 8,
}
_COMPILED = {name: re.compile(rf"(?<![a-z0-9])(?:{pat})(?![a-z0-9])") for name, pat in _CATEGORY_PATTERNS.items()}
_DOCS_LATEST = re.compile(r"(?<![a-z0-9])(?:latest|stable|current)(?![a-z0-9])")
_ASSET = re.compile(r"\.(?:pdf|zip|png|jpe?g|gif|svg|webp|mp4|dmg|exe|msi|css|js|ico|xml|json|txt|docx?)$", re.I)
_EOL_HINT = re.compile(
    r"\b(?:deprecated|end[- ]of[- ]life|EOL|legacy|discontinued|upgrading to|moved to|replaced by|successor)\b", re.I
)
_SPA_ROOT = re.compile(r"<div[^>]+id=[\"'](?:root|app|__next|__nuxt|svelte)[\"'][^>]*>\s*</div>", re.I)
_JS_REQUIRED = re.compile(
    r"enable javascript|javascript (?:is )?(?:required|disabled)|requires? javascript|need to enable javascript", re.I
)
_META_REFRESH = re.compile(
    r"<meta[^>]+http-equiv=[\"']?refresh[\"']?[^>]+content=[\"']?\s*\d+\s*;\s*url=([^\"'>\s]+)", re.I
)
_MD_LINK = re.compile(r"\[([^\]\n]{1,80})\]\((https?://[^)\s]+)\)")


@dataclass
class FetchResult:
    homepage: Page | None
    final_url: str
    redirect_chain: list[str] = field(default_factory=list)
    pages: list[Page] = field(default_factory=list)  # homepage + páginas clave, en orden
    js_rendered: bool = False
    checks: list[Check] = field(default_factory=list)


# --- utilidades públicas (las usa también signals/site.py) -----------------------------------------------
def _norm(value: str) -> str:
    return " " + re.sub(r"[^\wäöüß]+", " ", value.lower()).strip() + " "


def classify(href: str, text: str = "") -> str | None:
    """Categoría de una página por la ruta del link y, si no basta, por su texto. None si no es una página clave."""
    path = urlsplit(href).path
    for source in (_norm(path), _norm(text[:80])):
        for name, pattern in _COMPILED.items():
            if pattern.search(source):
                return name
    return None


def is_thin(page: Page) -> bool:
    """Página fina: poco texto visible, aviso de «enable JavaScript» o raíz vacía de una SPA."""
    if page.headers.get(RENDERED_HEADER):
        return False
    text = page.text or ""
    if len(text) < THIN_TEXT_CHARS:
        return True
    if len(text) < SPA_TEXT_CHARS and (_JS_REQUIRED.search(page.html) or _SPA_ROOT.search(page.html)):
        return True
    return False


def frame_sources(page: Page, store: PageStore) -> list[str]:
    """URLs mismo-sitio de `<frame src>` / `<iframe src>` de la página (sin duplicados, hasta `MAX_FRAMES`)."""
    wanted = registrable_domain(page.final_url)
    seen = {_key(page.final_url), _key(page.url)}
    out: list[str] = []
    for node in LexborHTMLParser(page.html or "").css("frame, iframe"):
        src = (node.attributes.get("src") or "").strip()
        if not src or src.lower().startswith(("about:", "javascript:", "data:", "mailto:")):
            continue
        url = urldefrag(urljoin(page.final_url, src))[0]
        if urlsplit(url).scheme not in ("http", "https") or _ASSET.search(urlsplit(url).path):
            continue
        if _key(url) in seen or not (registrable_domain(url) == wanted or store.is_vendor(url)):
            continue
        seen.add(_key(url))
        out.append(url)
    return out[:MAX_FRAMES]


def has_frames(page: Page) -> bool:
    """True si el HTML de la página declara `<frameset>`, `<frame>` o `<iframe>`."""
    return bool(re.search(r"<(?:frameset|frame|iframe)\b", page.html or "", re.I))


# --- selección de páginas --------------------------------------------------------------------------------
def _key(url: str) -> str:
    parts = urlsplit(urldefrag(url)[0])
    return f"{host_of(url)}{parts.path.rstrip('/')}{'?' + parts.query if parts.query else ''}"


def _candidates(
    home: Page, store: PageStore, extra: list[tuple[str, str]], wanted_reg: str
) -> dict[str, list[tuple[int, int, str]]]:
    """Candidatos agrupados por categoría: (profundidad de la ruta, orden de aparición, url)."""
    buckets: dict[str, list[tuple[int, int, str]]] = {}
    seen = {_key(home.final_url), _key(home.url)}
    for order, (href, text) in enumerate([*home.links, *extra]):
        if not href or href.startswith("#") or urlsplit(href).scheme not in ("http", "https"):
            continue
        url = urldefrag(href)[0]
        path = urlsplit(url).path
        if _ASSET.search(path) or _key(url) in seen:
            continue
        category = classify(url, text)
        if category is None or category not in _RANK:
            continue
        same_site = registrable_domain(url) == wanted_reg or store.is_vendor(url)
        # Otro dominio solo si es el aviso legal (web del producto → web de la empresa).
        if not same_site and category != "imprint":
            continue
        seen.add(_key(url))
        depth = len([s for s in path.split("/") if s])
        buckets.setdefault(category, []).append((depth, order, url))
    for items in buckets.values():
        items.sort()
    return buckets


def select_pages(
    home: Page, store: PageStore, extra: list[tuple[str, str]] | None = None, *, limit: int = MAX_EXTRA_PAGES
) -> list[str]:
    """Hasta `limit` URLs por prioridad. Con aviso de EOL/legacy o meta-refresh, changelog/docs/raíz van primero."""
    wanted_reg = registrable_domain(home.final_url)
    buckets = _candidates(home, store, extra or [], wanted_reg)
    order = sorted(_RANK, key=_RANK.__getitem__)
    front: list[str] = []
    if _EOL_HINT.search(home.text) or _META_REFRESH.search(home.html):
        order = ["changelog", *[c for c in order if c != "changelog"]]
        refresh = _META_REFRESH.search(home.html)
        if refresh:
            front.append(urldefrag(urljoin(home.final_url, refresh.group(1)))[0])
        latest = [
            (len([s for s in urlsplit(u).path.split("/") if s]), i, u)
            for i, (u, _t) in enumerate(home.links)
            if _DOCS_LATEST.search(_norm(urlsplit(u).path)) and registrable_domain(u) == wanted_reg
        ]
        if latest:
            front.append(sorted(latest)[0][2])
        parts = urlsplit(home.final_url)
        if parts.path not in ("", "/"):
            front.append(f"{parts.scheme}://{parts.netloc}/")
    chosen: list[str] = []
    seen = {_key(home.final_url), _key(home.url)}
    for url in front:
        if _key(url) not in seen and len(chosen) < limit:
            seen.add(_key(url))
            chosen.append(url)
    rounds = max((len(v) for v in buckets.values()), default=0)
    for i in range(rounds):
        for category in order:
            items = buckets.get(category, [])
            if i < len(items) and len(chosen) < limit and _key(items[i][2]) not in seen:
                seen.add(_key(items[i][2]))
                chosen.append(items[i][2])
    return chosen


# --- paso 0 -----------------------------------------------------------------------------------------------
def _sitemap_locs(text: str) -> list[tuple[str, str]]:
    locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text or "")
    return [(u, "") for u in locs[:500] if not u.lower().endswith(".xml")]


async def _aux_candidates(page: Page, store: PageStore) -> list[tuple[str, str]]:
    """Calienta robots/sitemap/security.txt (exentos del tope) y devuelve las URLs del sitemap como candidatas."""
    parts = urlsplit(page.final_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    _status, robots = await store.runtime.fetch_aux(origin + "/robots.txt")
    declared = re.search(r"(?im)^\s*sitemap:\s*(\S+)", robots or "")
    sitemap_url = urljoin(origin + "/", declared.group(1)) if declared else origin + "/sitemap.xml"
    status, sitemap = await store.runtime.fetch_aux(sitemap_url)
    await store.runtime.fetch_aux(origin + "/.well-known/security.txt")
    if 200 <= status < 300:
        own = registrable_domain(page.final_url)
        return [(u, t) for u, t in _sitemap_locs(sitemap) if registrable_domain(u) == own]
    return []


async def _recover_js(page: Page, store: PageStore, settings: Settings) -> bool:
    """Intenta recuperar el texto de una página fina con Tavily extract. True si lo consigue."""
    try:
        text = await tavily.extract_page(page.final_url, store, settings)
    except tavily.SearchUnavailable as exc:
        log.info("extract de %s no disponible (%s)", page.final_url, exc.note)
        return False
    if not text or len(text) < THIN_TEXT_CHARS:
        return False
    page.text = " ".join(text.split())
    known = {href for href, _ in page.links}
    for label, href in _MD_LINK.findall(text):
        if href not in known:
            known.add(href)
            page.links.append((href, label.strip()))
    page.headers[RENDERED_HEADER] = "tavily"
    return True


async def fetch_product(product: ProductInput, page_store: PageStore, settings: Settings) -> FetchResult:
    """Paso 0: home + (frames mismo-sitio si la home es fina) + hasta 7 páginas clave en total (en paralelo; PageStore serializa por host) + robots/sitemap/security.txt."""
    url = product.url
    page_store.add_vendor_domain(url)
    home = await page_store.fetch(url, collector=COLLECTOR, subject="product")
    if home is None or not home.ok:
        # PageStore ya dejó el Check de error (robots, timeout, http_NNN...): nada que penalizar.
        return FetchResult(homepage=None, final_url=url)
    final_url = home.final_url
    page_store.add_vendor_domain(final_url)
    chain = [*home.redirect_chain, final_url] if home.redirect_chain or final_url != url else []

    checks: list[Check] = []
    js_rendered = False
    # Sitios antiguos con <frameset>/<iframe>: el contenido real vive en los frames, que cuentan para el tope.
    frame_pages: list[Page] = []
    if is_thin(home) and has_frames(home):
        targets = frame_sources(home, page_store)[:MAX_EXTRA_PAGES]
        fetched_frames = await asyncio.gather(
            *(page_store.fetch(u, collector=COLLECTOR, subject="product") for u in targets)
        )
        frame_pages = [p for p in fetched_frames if p is not None and p.ok]
    frames_text = sum(len(p.text or "") for p in frame_pages)
    if is_thin(home) and frames_text < THIN_TEXT_CHARS:
        js_rendered = True
        if not await _recover_js(home, page_store, settings):
            checks.append(Check(
                collector=COLLECTOR, signal="homepage_text", subject="product", status="error",
                scope=final_url, note="js_rendered",
            ))

    extra = await _aux_candidates(home, page_store)
    for frame in frame_pages:
        extra.extend(frame.links)
    done = {_key(p.final_url) for p in frame_pages} | {_key(p.url) for p in frame_pages}
    chosen = [
        u for u in select_pages(home, page_store, extra, limit=MAX_EXTRA_PAGES - len(frame_pages)) if _key(u) not in done
    ]
    for target in chosen:
        if not page_store.is_vendor(target):
            page_store.add_vendor_domain(target)
    fetched = await asyncio.gather(*(page_store.fetch(u, collector=COLLECTOR, subject="product") for u in chosen))
    pages = [home, *frame_pages, *[p for p in fetched if p is not None and p.ok]]
    return FetchResult(
        homepage=home, final_url=final_url, redirect_chain=chain, pages=pages, js_rendered=js_rendered, checks=checks
    )


def _has_legal(pages: list[Page]) -> bool:
    for page in pages:
        if classify(page.final_url, page.title) == "imprint":
            return True
    return False


async def fetch_company_pages(ctx: ProductContext, page_store: PageStore, settings: Settings) -> list[Page]:
    """Si el vendor no tiene imprint/legal, mira home + imprint/about de cada dominio de `ctx.extra_domains`."""
    if _has_legal(page_store.vendor_pages()):
        return []
    main = {registrable_domain(d) for d in (ctx.registrable_domain, ctx.domain)}
    out: list[Page] = []
    for domain in ctx.extra_domains:
        if registrable_domain(domain) in main:
            continue
        page_store.add_vendor_domain(domain)
        home = await page_store.fetch(f"https://{domain.removeprefix('https://').strip('/')}/",
                                      collector=COLLECTOR, subject="company")
        if home is None or not home.ok:
            continue
        out.append(home)
        wanted = registrable_domain(home.final_url)
        buckets = _candidates(home, page_store, [], wanted)
        targets = [buckets[c][0][2] for c in ("imprint", "about") if buckets.get(c)]
        fetched = await asyncio.gather(*(page_store.fetch(u, collector=COLLECTOR, subject="company") for u in targets))
        out.extend(p for p in fetched if p is not None and p.ok)
    return out
