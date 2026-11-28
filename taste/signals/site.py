"""Señales deterministas de la web del vendor, calculadas sobre las páginas que ya descargó el paso 0.

No hace peticiones de HTML (solo `fetch_aux` para sitemap y security.txt). Cada evidencia apunta a la página donde está
la cita; las ausencias relevantes quedan como `Check(not_found)` y lo que no se pudo mirar como `Check(error)`.
`logo_wall` y `github_link` los hacen otros colectores.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from selectolax.lexbor import LexborHTMLParser

from taste.config import Settings, now_iso
from taste.contracts import Category, Check, CollectorResult, Evidence, Polarity, ProductContext, Severity, Subject
from taste.fetch import RENDERED_HEADER, classify, has_frames, is_thin
from taste.http import Page, PageStore, host_of

log = logging.getLogger(__name__)

NAME = "site"

# --- fechas ------------------------------------------------------------------------------------------------
_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4, "may": 5,
    "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9, "sept": 9, "sep": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
    "januar": 1, "jänner": 1, "februar": 2, "märz": 3, "maerz": 3, "mär": 3, "mrz": 3, "juni": 6, "juli": 7,
    "oktober": 10, "okt": 10, "dezember": 12, "dez": 12,
}
_MONTH_RE = "|".join(sorted((re.escape(m) for m in _MONTHS), key=len, reverse=True))
_DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)"), "ymd"),
    (re.compile(r"(?<!\d)(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})(?!\d)"), "dmy"),
    (re.compile(rf"(?<![a-zäöü])({_MONTH_RE})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})(?!\d)", re.I), "mdy"),
    (re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\.?\s+(?:of\s+)?({_MONTH_RE})\.?,?\s+(\d{{4}})(?!\d)", re.I), "dmony"),
]


def _build_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d) if y >= 1990 else None
    except ValueError:
        return None


def find_dates(text: str, today: date) -> list[tuple[date, int, int]]:
    """Todas las fechas del texto (ISO, DD.MM.YYYY, «Month D, YYYY», «D Month YYYY»; en y de) que no pasan de hoy."""
    found: list[tuple[date, int, int]] = []
    for pattern, kind in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            g = m.groups()
            if kind == "ymd":
                parsed = _build_date(int(g[0]), int(g[1]), int(g[2]))
            elif kind == "dmy":
                parsed = _build_date(int(g[2]), int(g[1]), int(g[0]))
            elif kind == "mdy":
                parsed = _build_date(int(g[2]), _MONTHS[g[0].lower()], int(g[1]))
            else:
                parsed = _build_date(int(g[2]), _MONTHS[g[1].lower()], int(g[0]))
            if parsed is not None and parsed <= today:
                found.append((parsed, m.start(), m.end()))
    return found


def snippet(text: str, start: int, end: int, radius: int = 150, limit: int = 300) -> str:
    """Fragmento literal de `text` alrededor de [start, end): ±radius caracteres, cortado en palabras y <= limit."""
    radius = max(0, min(radius, (limit - (end - start)) // 2))
    s, e = max(0, start - radius), min(len(text), end + radius)
    if s > 0 and not text[s - 1].isspace():
        nxt = text.find(" ", s, start)
        s = nxt + 1 if nxt != -1 else s
    if e < len(text) and not text[e].isspace():
        prv = text.rfind(" ", end, e)
        e = prv if prv != -1 else e
    return text[s:e].strip()[:limit]


# --- patrones ----------------------------------------------------------------------------------------------
_COPYRIGHT = re.compile(r"(?:©|&copy;|\(c\)|copyright)\s*(?:[^\d\n]{0,40}?)((?:19|20)\d{2})(?:\s*[-–—]\s*((?:19|20)\d{2}))?", re.I)
_EOL = re.compile(
    r"end[- ]of[- ]life(?![\w])|\bEOL\b|discontinued|no longer (?:supported|developed|maintained|available)|"
    r"\bsunset(?:ting|ted)?\b|\beingestellt\b|nicht mehr weiterentwickelt|\bEinstellung (?:des|der|von|unseres)\b|"
    # frases de cierre: «last release» a secas es «la más reciente» (vida), no fin
    r"\b(?:will be|is|was|are|were)\s+(?:now\s+)?the\s+(?:last|final)\s+(?:versions?|releases?)\b|"
    r"\bfinal\s+release\b|\bno\s+(?:further|more)\s+(?:versions?|releases?|updates?)\b|"
    r"\bdevelopment\s+(?:ends|will\s+end|has\s+(?:ended|stopped)|stopped|was\s+stopped)\b|"
    r"\b(?:wird|ist|war)\b[^.\n]{0,30}\bletzte[n]?\s+(?:Version|Release)\b|"
    r"\bletzte[n]?\s+(?:Version|Release)\b[^.\n]{0,30}\b(?:wird|ist|war)\b",
    re.I,
)
_EOL_HEDGE = re.compile(r"\b(?:may|might|could|can|right to|reserve|if we|should we|jederzeit)\b[^.]{0,40}$", re.I)
_EOL_VERSION = re.compile(r"\b(?:version|v)\s?\d+(?:\.\d+)*|\bv\d", re.I)
_EOL_SUCCESSOR = re.compile(r"successor|upgrade|replaced by|use .{1,40} instead|neuere? version|nachfolger|migrat", re.I)
_GENERIC_NAME_WORDS = {
    "app", "apps", "software", "suite", "pro", "plus", "cloud", "platform", "tool", "tools", "manager", "studio",
    "desktop", "online", "lite", "free", "premium", "enterprise", "classic", "client", "server", "web", "mobile",
}
_OWN_PRODUCT = re.compile(
    r"\b(?:this|our|the)\s+(?:product|software|app|application|tool|service|plugin)\b|"
    r"\b(?:dieses|unser|das)\s+(?:Produkt|Programm)\b|\b(?:die|diese|unsere)\s+(?:Software|App|Anwendung)\b",
    re.I,
)
_OTHER_SUBJECT = re.compile(
    r"\b(?:Windows(?:\s?(?:\d+(?:\.\d+)?|XP|Vista|Server(?:\s?\d+)?))?|macOS|Mac\s?OS(?:\s?X)?|OS\s?X|Java(?:\s?\d+)?|Python(?:\s?[23](?:\.\d+)?)?|"
    r"Internet\s+Explorer|IE\s?\d+|Android(?:\s?\d+)?|iOS(?:\s?\d+)?|Ubuntu|Debian|CentOS|Flash|Node(?:\.js)?|PHP\s?\d*|"
    r"AngularJS|\.NET(?:\s+Framework)?|Linux|Office\s?\d+|Chrome|Firefox|Safari|SQL\s+Server|TLS\s?1\.[01]|SSL\s?[23]|"
    r"SHA-?1|MD5|Ruby|Perl|Swift|Silverlight|Log4j)\b",
)
_TECH_SETTING = re.compile(
    r"\b(?:salt|hash|hashing|cipher|encryption|argon2|bcrypt|pbkdf2|kdf|ttl|setting|settings|parameter|config|configuration)\b",
    re.I,
)
_FEATURE_BEFORE = re.compile(
    r"\b(?:track(?:s|ing)?|manag(?:e|es|ing)|monitor(?:s|ing)?|forecast(?:s|ing)?|plan(?:s|ning)?|lifecycle|inventory|report(?:s|ing)? on|"
    r"overview of|know when|alerts? (?:you )?(?:on|about|when))\b[^.!?]{0,80}$",
    re.I,
)
_FEATURE_AFTER = re.compile(
    r"^\W{0,3}(?:dates?|status|information|data|schedules?|reports?)?\s*(?:of|for|von|ihrer?|deiner?)\s+"
    r"(?:your|their|all your|all of your|customers?|clients?|the customers?|ihre[rn]?|deine[rn]?|assets|devices|hardware|software licen[sc]es)\b",
    re.I,
)
_FEATURE_DATES = re.compile(r"EOL\s+dates?\s+of\s+your", re.I)
_EDITION_AFTER = re.compile(r"^\W{0,2}\s*(?:edition|release|tour|mode|theme|build|special)\b", re.I)
_EDITION_NAMED = re.compile(r"^\W{0,2}(?-i:(?:[A-Z][\w']*\s+){0,3}(?:Edition|Release)\b)")
_RELEASE_LIVENESS = re.compile(r"(?:last|final)\s+releases?\s*(?:is\s+|was\s+)?[:\-–—(]?\s*(?:v\s?\d|version\s+\d|\d{1,4}[./-]\d|\d{1,2}\s+[A-Za-z]{3}|[A-Za-z]{3,9}\s+\d)", re.I)
_PROMINENT_CLASS = re.compile(r"banner|alert|notice|announce|warning|callout|notification|deprecat|\beol\b|hero|sunset", re.I)
_SECTION_CLASS = re.compile(
    r"customers?|clients?|testimonials?|case-?stud|success-?stor|references?|referenz|kunden|trusted|blog|news|press|"
    r"reviews?|partners?|logos?-?(?:wall|strip|grid|cloud|carousel|bar|row)|brands",
    re.I,
)
_RANKING_BEFORE = re.compile(
    r"(?:fortune|forbes|top|inc\.?|dax|s&p|ftse|cac|nasdaq|stoxx|dow|euronext|global|ranking|ranked|best|largest|biggest|"
    r"the)[\s\-]*(?:global[\s\-]*)?(?:the[\s\-]*)?$",
    re.I,
)
_COUNTER_ATTR = re.compile(r"count|target|to|end|value|number|counter|animate|from|speed|stat|num", re.I)
_COUNTER_CLASS = re.compile(r"counter|count-?up|countto|odometer|animated?-?num|stat-?(?:num|value)|purecounter", re.I)
_LEGACY = re.compile(r"replaced by|\bsuccessor\b|now called|\bformerly\b|has been renamed|\blegacy\b|nachfolger|umbenannt", re.I)
_COMING_SOON = re.compile(r"coming soon|launch(?:ing)? in Q[1-4]|bald verfügbar|demnächst", re.I)
_AVAILABLE_FROM = re.compile(r"available from", re.I)
_FORMS = (
    r"GmbH(?:\s*&\s*Co\.?\s*KG)?|AG|GbR|UG(?:\s*\(haftungsbeschränkt\))?|e\.\s?K\.|KG|OHG|Ltd\.?|Limited|Inc\.?|LLC|"
    r"Corp\.?|S\.A\.|SAS|S\.r\.l\.|B\.V\.|Sp\.\s?z\s?o\.o\.|Oy|AB|ApS|Pty(?:\s+Ltd\.?)?"
)
_LEGAL_ENTITY = re.compile(
    rf"((?:[A-ZÄÖÜ][\w&.'\-]*)(?:\s+[A-ZÄÖÜ][\w&.'\-]*){{0,2}})\s+({_FORMS})(?![\w])"
)
_TINY = re.compile(r"(?<!\w)GbR(?!\w)|(?<![\w.])e\.\s?K\.|sole proprietor\w*|Einzelunternehmen|Einzelkaufmann", re.I)
_REGISTER = re.compile(
    r"(?:USt-?\s?IdNr\.?|Umsatzsteuer-Identifikationsnummer|VAT\s*(?:ID|No\.?|number|reg\w*))\s*[:.]?\s*[A-Z]{2}\s?[\dA-Z ]{6,14}|"
    r"(?<![\w])DE\s?\d{9}(?!\d)|(?<![\w])ATU\d{8}(?!\d)|(?<![\w])HR[AB]\s*\d+|"
    r"Company\s+(?:No\.?|number|registration(?: number)?)\s*[:.]?\s*\d+",
    re.I,
)
_ADDRESS = re.compile(
    r"(?<!\d)\d{5}\s+[A-ZÄÖÜ][a-zäöüß]+|\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b|"
    r"\b[A-Z][a-z]+,\s*[A-Z]{2}\s+\d{5}\b|"
    r"\b[\wäöüß.\-]+(?:straße|strasse|str\.|street|road|avenue|ave\.|platz|allee|weg|gasse|lane|boulevard)\s+\d+\w?",
    re.I,
)
_TRACTION_METRIC_MAP = {
    "monthly active users": "active_users", "daily active users": "active_users", "active users": "active_users",
    "aktive nutzer": "active_users", "mau": "active_users", "dau": "active_users",
    "registered accounts": "registered_accounts", "registered users": "registered_accounts",
    "registrierte nutzer": "registered_accounts", "accounts": "registered_accounts",
    "signups": "registered_accounts", "sign-ups": "registered_accounts", "konten": "registered_accounts",
    "paying customers": "paying_customers", "paid customers": "paying_customers",
    "paying clients": "paying_customers", "paid subscribers": "paying_customers",
    "zahlende kunden": "paying_customers", "subscribers": "paying_customers",
    "downloads": "downloads", "installs": "downloads", "installations": "downloads",
    "customers": "customers", "clients": "customers", "kunden": "customers", "companies": "customers",
    "brands": "customers", "businesses": "customers", "organizations": "customers",
    "users": "users", "nutzer": "users",
}
_TRACTION_METRIC_RE = "|".join(sorted((re.escape(k) for k in _TRACTION_METRIC_MAP), key=len, reverse=True))
_TRACTION = re.compile(
    rf"(?<![\w.,])(\d[\d.,]*)\s?(k|m|million|mio\.?|tausend|thousand)?\+?\s+({_TRACTION_METRIC_RE})\b",
    re.I,
)
_MIN_TRACTION = 100  # por debajo no es un recuento fiable (contadores animados, «9 vs 8.7M»)
_TRACTION_QUALIFIER = re.compile(r"^\s*(?:in(?!\s+(?:total|all|sum|20\d{2}|19\d{2}))|from|across|per|pro|aus|im(?!\s+jahr)|each)\b", re.I)
_TRACTION_GROUP = re.compile(
    r"\b(?:across (?:our|the) (?:group|portfolio|company|brands|all products)|group[- ]wide|all products|"
    r"parent company|unternehmensgruppe|konzernweit|gesamtgruppe)\b",
    re.I,
)
_TRACTION_QUARTER = re.compile(r"\bQ([1-4])\s*((?:199|20[0-2])\d)\b|\b((?:199|20[0-2])\d)[- ]?Q([1-4])\b", re.I)
_TRACTION_MONTH_YEAR = re.compile(rf"\b({_MONTH_RE})\.?\s+((?:199|20[0-2])\d)\b", re.I)
_TRACTION_YEAR = re.compile(r"\b((?:199|20[0-2])\d)\b")
_SIGNUP_CTA = re.compile(
    r"\b(?:sign up|start (?:your )?free trial|create (?:an? )?account|get started free|"
    r"kostenlos testen|jetzt registrieren|konto erstellen)\b",
    re.I,
)
_PLACEHOLDER = re.compile(r"\{\{[^}\n]{1,40}\}\}|lorem ipsum|\bTODO\b|\[(?:PRICE|TITLE|NAME|COMPANY|TEXT|INSERT[^\]]{0,30}|YOUR [A-Z ]{3,20})\]", re.I)
_DOC_PATH = re.compile(r"^/(?:docs?|developers?|api|help|support|kb|reference|guide)(?:/|$)", re.I)
_CERTS = re.compile(r"ISO\s?27001|ISO\s?27701|ISO\s?9001|SOC\s?2|BSI C5|TISAX|HIPAA|PCI[- ]DSS", re.I)
_DPA = re.compile(
    r"\bDPA\b|data processing (?:agreement|addendum)|Auftragsverarbeitung|\bAVV\b|sub-?processors?|"
    r"(?:hosted|hosting) in (?:Germany|the EU|EU|Europe|Deutschland)",
    re.I,
)
_AV = re.compile(
    r"Trotzdem ausführen|Run anyway|Windows protected your PC|SmartScreen|disable (?:your )?antivirus|Virenscanner deaktivieren",
    re.I,
)
_DISCOUNT = re.compile(r"(?<!\d)\d{2}\s?%\s*off\b", re.I)
_VIBE = re.compile(r"vibe[- ]?coded|(?:built|made|created) with (?:lovable|bolt|v0)\b|edit with lovable", re.I)
_VERSION = re.compile(r"(?:version|ver\.?|v|release)\s*(\d+(?:\.\d+)+)", re.I)
_JOB_WORDS = re.compile(
    r"\b(?:engineer|developer|designer|manager|entwickler\w*|ingenieur\w*|sales|marketing|support|analyst|scientist|"
    r"product owner|recruiter|specialist|consultant|head of|intern|werkstudent\w*|praktikant\w*|account executive)\b",
    re.I,
)
_NO_JOBS = re.compile(r"no (?:open )?(?:positions|vacancies|jobs)|keine offenen|currently no open", re.I)
_SOCIAL = re.compile(r"linkedin|twitter|facebook|instagram|youtube|x-twitter|\bx\.com\b", re.I)
_TRUST_HOST = re.compile(r"(?:^|\.)(?:vanta|drata|safebase|kertos|secureframe|conveyor|whistic|sprinto|trustarc)\.")
_PRIVACY_LINK = re.compile(r"privacy|datenschutz|privacidad|confidentialit", re.I)
_PLACEHOLDER_SOCIAL_HREF = {"", "#", "javascript:void(0)", "javascript:;", "javascript:void(0);"}


@dataclass
class _Ctx:
    """Estado de una pasada de `collect`."""

    ctx: ProductContext
    store: PageStore
    today: date
    pages: list[Page]
    home: Page
    evidence: list[Evidence]
    checks: list[Check]

    def add(
        self, page_url: str, signal: str, quote: str, *, category: Category, polarity: Polarity,
        severity: Severity, value: str | int | float | bool | None = None, subject: Subject = "product",
        as_of: str | None = None, note: str | None = None,
    ) -> Evidence:
        item = Evidence(
            id=self.store.next_id(NAME), collector=NAME, category=category, subject=subject, signal=signal,
            value=value, polarity=polarity, severity_hint=severity, url=page_url, quote=quote[:300], as_of=as_of,
            retrieved_at=now_iso(), method="deterministic", verified=True, note=note,
        )
        self.evidence.append(item)
        return item

    def check(self, signal: str, status: str, scope: str, *, subject: Subject = "product", note: str | None = None) -> None:
        self.checks.append(Check(
            collector=NAME, signal=signal, subject=subject, status=status, scope=scope, note=note,  # type: ignore[arg-type]
        ))


def _kind(page: Page) -> str | None:
    path = urlsplit(page.final_url).path
    if path in ("", "/"):
        return "home"
    return classify(page.final_url, page.title)


def _is_doc(page: Page) -> bool:
    return bool(_DOC_PATH.match(urlsplit(page.final_url).path))


def _node_flag(node, regex: re.Pattern[str]) -> bool:
    attrs = node.attributes
    return bool(regex.search(" ".join([attrs.get("class") or "", attrs.get("id") or "", attrs.get("data-section") or ""])))


def clean_text(page: Page) -> str:
    """Texto visible sin las secciones de clientes/testimonios/blog/news (logos, casos de éxito, posts).

    Si la página no tiene ninguna de esas secciones, o el texto no sale de su HTML (render externo), devuelve `page.text`.
    """
    if not page.html or page.headers.get(RENDERED_HEADER):
        return page.text
    tree = LexborHTMLParser(page.html)
    dropped: list = []
    ids: set[int] = set()
    for node in tree.css("[class], [id], [data-section]"):
        if node.tag in ("html", "body", "main", "head") or not _node_flag(node, _SECTION_CLASS):
            continue
        if node.css_first("footer, main") is not None:
            continue
        parent, covered = node.parent, False
        while parent is not None:
            if parent.mem_id in ids:
                covered = True
                break
            parent = parent.parent
        if not covered:
            ids.add(node.mem_id)
            dropped.append(node)
    if not dropped:
        return page.text
    for node in dropped:
        node.decompose()
    for tag in ("script", "style", "noscript", "template", "svg"):
        for node in tree.css(tag):
            node.decompose()
    body = tree.body
    text = body.text(separator=" ", strip=True) if body else tree.text(separator=" ", strip=True)
    return " ".join(text.split())


def _footer_text(page: Page, cleaned: str) -> str:
    """Texto del `<footer>` de la página; si no hay, los últimos 1500 caracteres del texto limpio."""
    parts: list[str] = []
    if page.html:
        for node in LexborHTMLParser(page.html).css("footer"):
            if _node_flag(node, _SECTION_CLASS):
                continue
            parts.append(" ".join(node.text(separator=" ", strip=True).split()))
    joined = " ".join(p for p in parts if p)
    if joined and joined in page.text:
        return joined
    return cleaned[-1500:]


def _prominent_spans(page: Page) -> list[tuple[int, int]]:
    """Rangos de `page.text` que son un aviso destacado: titulares h1-h3, banners/alertas o `role=alert`."""
    if not page.html:
        return []
    spans: list[tuple[int, int]] = []
    for node in LexborHTMLParser(page.html).css("h1, h2, h3, [role], [class], [id]"):
        attrs = node.attributes
        if node.tag not in ("h1", "h2", "h3") and attrs.get("role") != "alert" and not _node_flag(node, _PROMINENT_CLASS):
            continue
        text = " ".join(node.text(separator=" ", strip=True).split())
        if not text or len(text) > 400:
            continue
        for m in re.finditer(re.escape(text), page.text):
            spans.append((m.start(), m.end()))
    return spans


def _legal_scope(pages: list[Page]) -> list[tuple[Page, str]]:
    """Páginas donde se busca la identidad legal: imprint/about/contact completas y el pie de la home."""
    out: list[tuple[Page, str]] = []
    order = {"imprint": 0, "about": 1, "contact": 2, "home": 3}
    for page in sorted((p for p in pages if _kind(p) in order), key=lambda p: order[_kind(p) or "home"]):
        cleaned = clean_text(page)
        text = _footer_text(page, cleaned) if _kind(page) == "home" else cleaned
        out.append((page, text))
    return out


def _entity_scope(pages: list[Page]) -> list[tuple[Page, str, bool]]:
    """Textos donde puede estar la entidad legal: imprint/legal/terms/privacy/about/contact y el footer de la home.

    El bool indica si la página es de tipo legal (se acepta cualquier entidad) o no (solo si coincide con el vendor).
    """
    order = {"imprint": 0, "privacy": 1, "terms": 2, "about": 3, "contact": 4, "home": 5}
    out: list[tuple[Page, str, bool]] = []
    for page in sorted((p for p in pages if _kind(p) in order), key=lambda p: order[_kind(p) or "home"]):
        kind = _kind(page)
        cleaned = clean_text(page)
        text = _footer_text(page, cleaned) if kind == "home" else cleaned
        out.append((page, text, kind in ("imprint", "privacy", "terms")))
    return out


def _name_tokens(ctx: ProductContext) -> list[str]:
    """Nombres con los que debe coincidir la entidad del vendor: vendor, producto y etiqueta del dominio."""
    tokens: list[str] = []
    for raw in (ctx.vendor_name, ctx.product_name, ctx.parent_company or "", ctx.registrable_domain.split(".")[0]):
        words = [w for w in re.findall(r"[\wäöüß]+", raw.lower()) if w not in _GENERIC_NAME_WORDS]
        joined = " ".join(words)
        if len(joined.replace(" ", "")) >= 3 and joined not in tokens:
            tokens.append(joined)
    return tokens


def _matches_vendor(entity: str, tokens: list[str]) -> bool:
    norm = " ".join(re.findall(r"[\wäöüß]+", entity.lower()))
    flat = norm.replace(" ", "")
    return any(t in norm or norm in t or t.replace(" ", "") in flat for t in tokens if t)


def _own_product_refs(text: str, ctx: ProductContext) -> list[tuple[int, int]]:
    """Posiciones donde el texto habla del propio producto: su nombre (sin sufijos genéricos) o «this product»."""
    refs = [(m.start(), m.end()) for m in _OWN_PRODUCT.finditer(text)]
    words = [w for w in re.findall(r"[\wäöüß.]+", ctx.product_name) if w.lower() not in _GENERIC_NAME_WORDS]
    name = " ".join(words) if words else ctx.product_name.strip()
    if len(name) >= 3:
        pattern = r"(?<![\w])" + r"\s+".join(re.escape(w) for w in name.split()) + r"(?![\w])"
        refs.extend((m.start(), m.end()) for m in re.finditer(pattern, text, re.I))
    return refs


def _distance(pos: int, end: int, spans: list[tuple[int, int]]) -> int | None:
    best: int | None = None
    for a, b in spans:
        d = 0 if (a < end and b > pos) else min(abs(a - end), abs(pos - b))
        best = d if best is None else min(best, d)
    return best


def _in_title_quotes(text: str, start: int, end: int) -> bool:
    """El aviso va entre comillas como título (de una versión, edición o cita), no como frase del vendor."""
    before, after = text[max(0, start - 80): start], text[end: end + 80]
    opener = max(before.rfind("“"), before.rfind("„"), before.rfind("«"))
    closer_set = ("”", "“", "»")
    if opener == -1 and before.count('"') % 2 == 1:
        opener = before.rfind('"')
    if opener == -1:
        return False
    closes = [after.find(c) for c in (*closer_set, '"') if after.find(c) != -1]
    return bool(closes) and (len(before) - opener) + min(closes) <= 90


def _home_thin(s: _Ctx) -> bool:
    """Home sin texto y sin contenido alternativo. Si es un frameset cuyos frames sí tienen texto, no está vacía."""
    if not is_thin(s.home):
        return False
    return not (has_frames(s.home) and any(p is not s.home and not is_thin(p) for p in s.pages))


def _blocked_imprint(s: _Ctx) -> Check | None:
    """Check de error de una página legal que no se pudo mirar (robots, tope, red): la ausencia no cuenta."""
    for c in s.store.checks:
        if c.signal == "fetch" and c.status == "error" and classify(c.scope) == "imprint":
            return c
    return None


def _scope_text(pages: list[Page]) -> str:
    imprint = next((p for p in pages if _kind(p) == "imprint"), None)
    if imprint is not None:
        return f"{len(pages)} pages incl. {urlsplit(imprint.final_url).path or '/'}"
    return f"{len(pages)} pages, no imprint/legal page found"


# --- señales -----------------------------------------------------------------------------------------------
def _copyright(s: _Ctx) -> None:
    home = s.home
    years: list[tuple[int, re.Match[str]]] = []
    for m in _COPYRIGHT.finditer(home.text):
        for g in m.groups():
            if g and int(g) <= s.today.year:
                years.append((int(g), m))
    dynamic = re.search(r"(?:©|&copy;|copyright).{0,300}?getFullYear", home.html, re.I | re.S)
    if not years and not dynamic:
        return
    if not years:
        m0 = re.search(r"(?:©|copyright)", home.text, re.I)
        quote = snippet(home.text, m0.start(), m0.end(), radius=60) if m0 else "(c)"
        s.add(home.final_url, "copyright_year", quote, category="liveness", polarity="neutral", severity="info",
              value="dynamic", note="El año del copyright se genera con JavaScript (getFullYear).")
        return
    year, m = max(years, key=lambda t: t[0])
    quote = snippet(home.text, m.start(), m.end(), radius=60)
    if dynamic:
        s.add(home.final_url, "copyright_year", quote, category="liveness", polarity="neutral", severity="info",
              value="dynamic", note="El año del copyright se genera con JavaScript (getFullYear).")
    elif year <= s.today.year - 2:
        s.add(home.final_url, "copyright_year", quote, category="liveness", polarity="-", severity="yellow", value=year)
    else:
        s.add(home.final_url, "copyright_year", quote, category="liveness", polarity="neutral", severity="info", value=year)


def _last_modified(s: _Ctx) -> None:
    raw = s.home.headers.get("last-modified")
    if not raw:
        return
    try:
        parsed = parsedate_to_datetime(raw).date()
    except (TypeError, ValueError):
        return
    if parsed > s.today:
        return
    s.add(s.home.final_url, "last_modified_header", f"Last-Modified: {raw}", category="liveness", polarity="neutral",
          severity="info", value=parsed.isoformat(), as_of=parsed.isoformat())


def _latest_dated(s: _Ctx) -> None:
    pages = [p for p in s.pages if _kind(p) == "changelog"]
    best: tuple[date, Page, int, int] | None = None
    for page in pages:
        for d, a, b in find_dates(page.text, s.today):
            if best is None or d > best[0]:
                best = (d, page, a, b)
    if best is None:
        scope = f"{len(pages)} changelog/news/blog/download pages" if pages else "no changelog/news/blog page found"
        s.check("latest_dated_entry", "not_found", scope)
        return
    d, page, a, b = best
    quote = snippet(page.text, a, b)
    recent = (s.today - d).days <= 365
    s.add(page.final_url, "latest_dated_entry", quote, category="liveness", polarity="+" if recent else "neutral",
          severity="info", value=d.isoformat(), as_of=d.isoformat())
    window = page.text[max(0, a - 80): b + 80]
    v = _VERSION.search(window)
    if v:
        s.add(page.final_url, "latest_version", quote, category="liveness", polarity="neutral", severity="info",
              value=v.group(1), as_of=d.isoformat())


def _eol_about_other(text: str, m: re.Match[str], ctx: ProductContext) -> str | None:
    """Motivo por el que el aviso de fin de vida NO habla del propio producto (None si habla de él o hay dudas)."""
    start, end = m.start(), m.end()
    before, after = text[max(0, start - 120): start], text[end: end + 120]
    if _FEATURE_BEFORE.search(before) or _FEATURE_AFTER.search(after) or _FEATURE_DATES.search(text[max(0, start - 5): end + 25]):
        return "feature"
    if _in_title_quotes(text, start, end) or _EDITION_AFTER.search(after) or _EDITION_NAMED.search(after):
        return "title"
    rel = re.search(r"(?:last|final)\s+releases?", m.group(0), re.I)
    if rel and _RELEASE_LIVENESS.match(text, start + rel.start()):
        return "liveness"
    own = _own_product_refs(text[max(0, start - 120): end + 120], ctx)
    own_dist = _distance(start - max(0, start - 120), end - max(0, start - 120), own)
    window_start = max(0, start - 80)
    others = [(window_start + o.start(), window_start + o.end()) for o in _OTHER_SUBJECT.finditer(text[window_start: end + 80])]
    # «Ledgerly for Linux»: la plataforma que sigue al nombre del producto es parte del producto, no otro sujeto
    own_abs = [(a + max(0, start - 120), b + max(0, start - 120)) for a, b in own]
    others = [
        (a, b) for a, b in others
        if not any(0 <= a - ob <= 14 and re.fullmatch(r"\s*(?:for|on|auf|für|unter|v?\d[\d.]*|\W)?\s*", text[ob:a], re.I)
                   for _oa, ob in own_abs)
    ]
    other_dist = _distance(start, end, others)
    if other_dist is not None and (own_dist is None or own_dist > other_dist):
        return "other_subject"
    if own_dist is None and _TECH_SETTING.search(text[max(0, start - 80): end + 80]):
        return "setting"
    return None


def _eol_and_legacy(s: _Ctx) -> None:
    emitted = 0
    for page in s.pages:
        if _kind(page) in ("imprint", "privacy", "terms") or emitted >= 3:
            continue
        prominent_spans: list[tuple[int, int]] | None = None
        for m in _EOL.finditer(page.text):
            before = page.text[max(0, m.start() - 60): m.start()]
            if _EOL_HEDGE.search(before) or _eol_about_other(page.text, m, s.ctx) is not None:
                continue
            context = snippet(page.text, m.start(), m.end())
            about_version = bool(_EOL_VERSION.search(context)) and bool(_EOL_SUCCESSOR.search(context))
            window_start = max(0, m.start() - 120)
            own = _own_product_refs(page.text[window_start: m.end() + 120], s.ctx)
            if prominent_spans is None and _kind(page) in ("home", "changelog"):
                prominent_spans = _prominent_spans(page)
            highlighted = any(a <= m.start() and m.end() <= b for a, b in prominent_spans or [])
            about_product = bool(own) or highlighted
            note: str | None = None
            if about_version:
                polarity, severity = "neutral", "info"
                note = "Afecta a una versión con sucesor, no a todo el producto."
            elif not about_product:
                polarity, severity = "neutral", "info"
                note = "La frase no nombra al propio producto ni va en un aviso destacado; no se puede atribuir."
            elif _kind(page) in ("home", "changelog") or m.start() < 2000:
                polarity, severity = "-", "red"
            else:
                polarity, severity = "-", "yellow"
            s.add(page.final_url, "eol_notice", context, category="liveness", polarity=polarity, severity=severity,
                  value=m.group(0).lower(), note=note)
            emitted += 1
            break
    legacy = 0
    for page in s.pages:
        if _kind(page) not in ("home", "about", "changelog") or legacy >= 2:
            continue
        m = _LEGACY.search(page.text)
        if m and not _is_doc(page):
            s.add(page.final_url, "legacy_or_replaced", snippet(page.text, m.start(), m.end()), category="liveness",
                  polarity="-", severity="yellow", value=m.group(0).lower())
            legacy += 1


def _coming_soon(s: _Ctx) -> None:
    for page in s.pages:
        if _kind(page) not in ("home", "pricing"):
            continue
        m = _COMING_SOON.search(page.text)
        if m:
            s.add(page.final_url, "coming_soon", snippet(page.text, m.start(), m.end()), category="liveness",
                  polarity="-", severity="yellow", value=m.group(0).lower())
            return
        for m in _AVAILABLE_FROM.finditer(page.text):
            tail = page.text[m.end(): m.end() + 40]
            future = [d for d in _future_dates(tail, s.today)]
            if future:
                s.add(page.final_url, "coming_soon", snippet(page.text, m.start(), m.end() + 40), category="liveness",
                      polarity="-", severity="yellow", value=future[0].isoformat())
                return


def _future_dates(text: str, today: date) -> list[date]:
    """Fechas del texto posteriores a hoy (`find_dates` solo devuelve las pasadas)."""
    far = date(today.year + 20, 12, 31)
    return [d for d, _a, _b in find_dates(text, far) if d > today]


def _pick_entity(s: _Ctx) -> tuple[Page, str, re.Match[str]] | None:
    """Entidad legal del vendor: solo de páginas legales/about/contact o del footer de la home; prefiere la del vendor."""
    tokens = _name_tokens(s.ctx)
    best: tuple[int, int, Page, str, re.Match[str]] | None = None
    for order, (page, text, legal_page) in enumerate(_entity_scope(s.pages)):
        for m in _LEGAL_ENTITY.finditer(text):
            matches = _matches_vendor(m.group(1), tokens)
            if not matches and not legal_page:
                continue  # fuera de una página legal solo vale el nombre del propio vendor
            score = 2 if matches else 1
            if best is None or (score, -order) > (best[0], -best[1]):
                best = (score, order, page, text, m)
    return None if best is None else (best[2], best[3], best[4])


def _legal_signals(s: _Ctx) -> None:
    scoped = _legal_scope(s.pages)
    thin = _home_thin(s)
    entity_done = vat_done = address_done = tiny_done = False
    best_entity = _pick_entity(s)
    if best_entity is not None:
        page, text, m = best_entity
        s.add(page.final_url, "legal_entity", snippet(text, m.start(), m.end()), category="ownership",
              polarity="+", severity="info", value=f"{m.group(1)} {m.group(2)}", subject="company")
        entity_done = True
    for page, text in scoped:
        if not tiny_done and (m := _TINY.search(text)):
            s.add(page.final_url, "legal_form_tiny", snippet(text, m.start(), m.end()), category="ownership",
                  polarity="-", severity="yellow", value=m.group(0), subject="company")
            tiny_done = True
        if not vat_done and (m := _REGISTER.search(text)):
            s.add(page.final_url, "vat_or_register", snippet(text, m.start(), m.end()), category="ownership",
                  polarity="+", severity="info", value=m.group(0).strip(), subject="company")
            vat_done = True
        if not address_done and _kind(page) in ("imprint", "contact", "about", "home") and (m := _ADDRESS.search(text)):
            s.add(page.final_url, "address", snippet(text, m.start(), m.end()), category="ownership",
                  polarity="+", severity="info", value=m.group(0), subject="company")
            address_done = True
    scope = _scope_text(s.pages)
    if thin:
        s.check("legal_identity", "error", scope, subject="company", note="js_rendered")
        return
    blocked = _blocked_imprint(s)
    if blocked and not entity_done:
        s.check("legal_entity", "error", blocked.scope, subject="company", note=blocked.note)
        return
    if not entity_done:
        s.check("legal_entity", "not_found", scope, subject="company")
    if not address_done:
        s.check("address", "not_found", scope, subject="company")


def _counter_values(page: Page) -> set[float]:
    """Valores de contadores animados: atributos data-* numéricos y texto de elementos con clase de contador."""
    values: set[float] = set()
    if not page.html:
        return values
    for node in LexborHTMLParser(page.html).css("*"):
        attrs = node.attributes
        counter_class = bool(_COUNTER_CLASS.search((attrs.get("class") or "") + " " + (attrs.get("id") or "")))
        counter_attr = False
        for name, value in attrs.items():
            if not name.startswith("data-") or not value or not (counter_class or _COUNTER_ATTR.search(name[5:])):
                continue
            counter_attr = True
            parsed = _parse_number(value.strip(), None) if re.fullmatch(r"\d[\d.,]*", value.strip()) else None
            if parsed is not None:
                values.add(float(parsed))
                try:
                    values.add(float(value.strip().replace(",", ".")))
                except ValueError:
                    pass
        if (counter_class or counter_attr) and node.tag in ("span", "div", "p", "strong", "b", "h1", "h2", "h3", "h4", "li", "em"):
            own = " ".join(node.text(separator=" ", strip=True).split())
            if re.fullmatch(r"\d[\d.,]*\s?[kKmM]?\+?", own):
                num = _parse_number(own.rstrip("+kKmM ").strip(), own.rstrip("+ ")[-1] if own.rstrip("+ ")[-1] in "kKmM" else None)
                if num is not None:
                    values.add(float(num))
    return values


def _is_ranking(text: str, start: int) -> bool:
    """El número es un ranking («Fortune 500», «Top 100», «Inc. 5000»), no un recuento de clientes."""
    return bool(_RANKING_BEFORE.search(text[max(0, start - 25): start]))


def _sentence_around(text: str, start: int, end: int) -> str:
    lo = max(text.rfind(".", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start))
    hi_candidates = [p for p in (text.find(".", end), text.find("!", end), text.find("?", end)) if p != -1]
    hi = min(hi_candidates) + 1 if hi_candidates else min(len(text), end + 120)
    return text[max(lo + 1, start - 120): min(hi, end + 120)].strip()


def _traction_period(sentence: str, today: date) -> tuple[str | None, str | None]:
    """Devuelve `(period_key, as_of)` explícitos en la frase, o `(None, None)` si falta fecha/periodo."""
    dates = find_dates(sentence, today)
    if dates:
        d = dates[0][0]
        return f"{d.year}-{d.month:02d}", d.isoformat()
    q = _TRACTION_QUARTER.search(sentence)
    if q:
        year = int(q.group(2) or q.group(3))
        quarter = q.group(1) or q.group(4)
        if year <= today.year:
            return f"{year}-Q{quarter}", str(year)
    my = _TRACTION_MONTH_YEAR.search(sentence)
    if my:
        year = int(my.group(2))
        month = _MONTHS[my.group(1).lower()]
        if year <= today.year:
            return f"{year}-{month:02d}", f"{year}-{month:02d}"
    y = _TRACTION_YEAR.search(sentence)
    if y and int(y.group(1)) <= today.year:
        return y.group(1), y.group(1)
    return None, None


def _traction_scope(sentence: str, tail: str, ctx: ProductContext) -> str:
    if _TRACTION_GROUP.search(sentence):
        return "group"
    if ctx.parent_company:
        parent = ctx.parent_company.strip()
        if len(parent) >= 3 and re.search(rf"(?<!\w){re.escape(parent)}(?!\w)", sentence, re.I):
            own_refs = _own_product_refs(sentence, ctx)
            if not own_refs:
                return "group"
    if _TRACTION_QUALIFIER.match(tail):
        return "regional"
    return "product"


@dataclass
class _TractionClaim:
    num: int
    metric: str
    scope: str
    period: str | None
    as_of: str | None
    page: Page
    start: int
    end: int
    quote: str


def _traction(s: _Ctx) -> None:
    claims: list[_TractionClaim] = []
    for page in s.pages:
        if _is_doc(page):
            continue
        counters = _counter_values(page)
        for m in _TRACTION.finditer(page.text):
            num = _parse_number(m.group(1), m.group(2))
            if num is None or num < _MIN_TRACTION:
                continue  # <100: un contador animado en su valor inicial o una cifra que no es un recuento
            if _is_ranking(page.text, m.start()) or num in counters or _raw_number(m.group(1)) in counters:
                continue
            tail = page.text[m.end(): m.end() + 20]
            sentence = _sentence_around(page.text, m.start(), m.end())
            scope = _traction_scope(sentence, tail, s.ctx)
            if scope == "regional":
                continue
            metric = _TRACTION_METRIC_MAP[" ".join(m.group(3).lower().split())]
            period, as_of = _traction_period(sentence, s.today)
            claims.append(_TractionClaim(
                num=num, metric=metric, scope=scope, period=period, as_of=as_of,
                page=page, start=m.start(), end=m.end(), quote=snippet(page.text, m.start(), m.end()),
            ))

    # Comparar solo si coinciden producto/alcance, métrica exacta y periodo explícito.
    incompatible_pair: tuple[int, int] | None = None
    by_key: dict[tuple[str, str, str], list[int]] = {}
    for idx, claim in enumerate(claims[:8]):
        if claim.period is not None:
            by_key.setdefault((claim.metric, claim.scope, claim.period), []).append(idx)
    for indices in by_key.values():
        if len(indices) < 2:
            continue
        high_i = max(indices, key=lambda i: claims[i].num)
        low_i = min(indices, key=lambda i: claims[i].num)
        high, low = claims[high_i].num, claims[low_i].num
        if low >= _MIN_TRACTION and high / low >= 1.5:
            incompatible_pair = (high_i, low_i)
            break

    emitted: dict[int, Evidence] = {}
    for idx, claim in enumerate(claims[:8]):
        meta = f"metric={claim.metric}; scope={claim.scope}; period={claim.period or 'unknown'}"
        if incompatible_pair and idx in incompatible_pair:
            ev = s.add(
                claim.page.final_url, "traction_contradiction", claim.quote, category="claims",
                polarity="-", severity="red", value=claim.num, as_of=claim.as_of, note=meta,
            )
        else:
            ev = s.add(
                claim.page.final_url, "traction_claims", claim.quote, category="claims",
                polarity="neutral", severity="info", value=claim.num, as_of=claim.as_of, note=meta,
            )
        emitted[idx] = ev

    if incompatible_pair is not None:
        a_i, b_i = incompatible_pair
        ev_a, ev_b = emitted[a_i], emitted[b_i]
        pos_a = s.evidence.index(ev_a)
        pos_b = s.evidence.index(ev_b)
        s.evidence[pos_a] = ev_a.model_copy(update={"note": f"{ev_a.note}; incompatible_with={ev_b.id}"})
        s.evidence[pos_b] = ev_b.model_copy(update={"note": f"{ev_b.note}; incompatible_with={ev_a.id}"})


def _observed_availability(s: _Ctx) -> None:
    """Disponibilidad observada sin fecha (docs accesibles o flujo de alta visible): nunca cuenta como actividad fechada."""
    for page in s.pages:
        if _is_doc(page) and page.text:
            s.add(
                page.final_url, "observed_availability", page.text[:200].strip(), category="liveness",
                polarity="+", severity="info", value="docs_accessible", as_of=None,
                note="observed_availability_undated",
            )
            return
    for page in s.pages:
        if _kind(page) not in ("home", "pricing"):
            continue
        m = _SIGNUP_CTA.search(page.text)
        if m:
            s.add(
                page.final_url, "observed_availability", snippet(page.text, m.start(), m.end(), radius=80),
                category="liveness", polarity="+", severity="info", value="signup_flow_visible", as_of=None,
                note="observed_availability_undated",
            )
            return


def _raw_number(raw: str) -> float | None:
    """Número tal como se escribe (sin multiplicador), para compararlo con data-*; None si lleva separador de miles."""
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw.strip(".,")):
        return None
    try:
        return float(raw.strip(".,").replace(",", "."))
    except ValueError:
        return None


def _parse_number(raw: str, mult: str | None) -> int | None:
    cleaned = raw.strip(".,")
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
        value = float(re.sub(r"[.,]", "", cleaned))
    else:
        try:
            value = float(cleaned.replace(",", "."))
        except ValueError:
            return None
    factor = {"k": 1e3, "thousand": 1e3, "tausend": 1e3, "m": 1e6, "million": 1e6, "mio": 1e6, "mio.": 1e6}
    value *= factor.get((mult or "").lower(), 1)
    return int(value)


def _looks(s: _Ctx) -> None:
    # placeholder_text
    for page in s.pages:
        for m in _PLACEHOLDER.finditer(page.text):
            token = m.group(0)
            if _is_doc(page) and not token.lower().startswith("lorem"):
                continue
            s.add(page.final_url, "placeholder_text", snippet(page.text, m.start(), m.end()), category="looks",
                  polarity="-", severity="yellow", value=token)
            break
        else:
            continue
        break
    # vibe_coded_footer
    for page in s.pages:
        m = _VIBE.search(page.text)
        if m:
            s.add(page.final_url, "vibe_coded_footer", snippet(page.text, m.start(), m.end()), category="looks",
                  polarity="-", severity="yellow", value=m.group(0).lower())
            break
    # dead_social_links
    dead: list[str] = []
    dead_page: Page | None = None
    for page in s.pages:
        names = _dead_social(page)
        if names:
            dead_page, dead = page, names
            break
    if dead_page is not None:
        quote = f"Social links with an empty or placeholder href (#): {', '.join(dead)}"
        many = len(dead) >= 2
        s.add(dead_page.final_url, "dead_social_links", quote, category="looks", polarity="-" if many else "neutral",
              severity="yellow" if many else "info", value=len(dead))
    # fake_discount
    for page in s.pages:
        if _kind(page) not in ("pricing", "home"):
            continue
        percent = _DISCOUNT.search(page.text)
        struck = _struck_price(page)
        if percent or struck:
            both = bool(percent and struck)
            if percent:
                quote = snippet(page.text, percent.start(), percent.end())
            else:
                quote = struck or ""
            s.add(page.final_url, "fake_discount", quote, category="looks", polarity="-" if both else "neutral",
                  severity="yellow" if both else "info", value=(percent.group(0) if percent else struck))
            break


def _dead_social(page: Page) -> list[str]:
    names: list[str] = []
    for node in LexborHTMLParser(page.html or "").css("a"):
        href = (node.attributes.get("href") or "").strip().lower()
        if "href" in node.attributes and href not in _PLACEHOLDER_SOCIAL_HREF:
            continue
        blob = " ".join([
            node.attributes.get("aria-label") or "", node.attributes.get("title") or "",
            node.attributes.get("class") or "", node.attributes.get("id") or "", node.text(strip=True),
            (node.html or "")[:400],
        ])
        m = _SOCIAL.search(blob)
        if m:
            name = {"x-twitter": "x", "x.com": "x"}.get(m.group(0).lower(), m.group(0).lower())
            if name not in names:
                names.append(name)
    return names


def _struck_price(page: Page) -> str | None:
    tree = LexborHTMLParser(page.html or "")
    for node in tree.css("del, s, strike"):
        text = " ".join(node.text().split())
        if re.search(r"\d", text) and text in page.text:
            at = page.text.find(text)
            return snippet(page.text, at, at + len(text), radius=100)
    return None


def _trust(s: _Ctx) -> None:
    # certifications_claimed
    seen: set[str] = set()
    for page in s.pages:
        for m in _CERTS.finditer(page.text):
            name = re.sub(r"\s|-", "", m.group(0).upper())
            if name in seen or len(seen) >= 5:
                continue
            seen.add(name)
            s.add(page.final_url, "certifications_claimed", snippet(page.text, m.start(), m.end()), category="trust",
                  polarity="+", severity="info", value=name, note="Declarada por el vendor; no verificada.")
    # trust_platform
    done = False
    for page in s.pages:
        for href, text in page.links:
            if href.startswith("#"):
                continue
            host = host_of(href)
            path = urlsplit(href).path.lower()
            if _TRUST_HOST.search(host) or host.startswith(("trust.", "trustcenter.")) or re.search(r"trust-?center", path):
                label = text or "link"
                s.add(page.final_url, "trust_platform", f'Link "{label}" to {href}', category="trust", polarity="+",
                      severity="info", value=host)
                done = True
                break
        if done:
            break
    # dpa_subprocessors
    for page in sorted(s.pages, key=lambda p: 0 if _kind(p) in ("security", "privacy") else 1):
        m = _DPA.search(page.text)
        if m:
            s.add(page.final_url, "dpa_subprocessors", snippet(page.text, m.start(), m.end()), category="trust",
                  polarity="+", severity="info", value=m.group(0).lower())
            break
    # av_bypass_instructions
    for page in s.pages:
        m = _AV.search(page.text)
        if m:
            s.add(page.final_url, "av_bypass_instructions", snippet(page.text, m.start(), m.end()), category="risk",
                  polarity="-", severity="red", value=m.group(0))
            break
    # hsts
    hsts = s.home.headers.get("strict-transport-security")
    if hsts:
        s.add(s.home.final_url, "hsts", f"Strict-Transport-Security: {hsts}", category="trust", polarity="neutral",
              severity="info", value=True)


def _privacy(s: _Ctx) -> None:
    if _home_thin(s):
        return
    for page in s.pages:
        for href, text in page.links:
            if href.startswith("#") or not (_PRIVACY_LINK.search(text) or _PRIVACY_LINK.search(urlsplit(href).path)):
                continue
            if re.search(r"\.(?:docx?|pdf)$", urlsplit(href).path, re.I):
                s.add(page.final_url, "privacy_policy_format", f'Privacy link "{text or "privacy"}" points to {href}',
                      category="trust", polarity="-", severity="yellow", value=urlsplit(href).path.rsplit(".", 1)[-1].lower())
            return
    s.check("privacy_policy", "not_found", f"{len(s.pages)} pages: no privacy/Datenschutz link")


def _careers(s: _Ctx) -> None:
    for page in s.pages:
        if _kind(page) != "careers" or _NO_JOBS.search(page.text):
            continue
        titles: list[str] = []
        for node in LexborHTMLParser(page.html or "").css("a, h2, h3, h4, li"):
            text = " ".join(node.text().split())
            if 4 <= len(text) <= 100 and _JOB_WORDS.search(text) and text in page.text and text not in titles:
                titles.append(text)
        if titles:
            s.add(page.final_url, "careers_hiring", titles[0], category="liveness", polarity="+", severity="info",
                  value=len(titles), note="Primer puesto de la lista: " + titles[0])
            return


async def _aux_signals(s: _Ctx) -> None:
    parts = urlsplit(s.home.final_url)
    origin = f"{parts.scheme}://{parts.netloc}"
    # security.txt
    url = origin + "/.well-known/security.txt"
    status, text = await s.store.runtime.fetch_aux(url)
    contact = re.search(r"(?im)^contact:\s*\S.*$", text or "")
    if 200 <= status < 300 and contact:
        s.add(url, "security_txt", contact.group(0).strip(), category="trust", polarity="+", severity="info", value=True)
    elif status == 0:
        s.check("security_txt", "error", url, note="network")
    else:
        s.check("security_txt", "not_found", url)
    # sitemap
    _rs, robots = await s.store.runtime.fetch_aux(origin + "/robots.txt")
    declared = re.search(r"(?im)^\s*sitemap:\s*(\S+)", robots or "")
    sitemap_url = urljoin(origin + "/", declared.group(1)) if declared else origin + "/sitemap.xml"
    status, xml = await s.store.runtime.fetch_aux(sitemap_url)
    if status == 0:
        s.check("sitemap_latest_lastmod", "error", sitemap_url, note="network")
        return
    if not (200 <= status < 300):
        s.check("sitemap_latest_lastmod", "not_found", sitemap_url)
        return
    best: tuple[date, re.Match[str]] | None = None
    for m in re.finditer(r"<lastmod>\s*(\d{4}-\d{2}-\d{2})[^<]*</lastmod>", xml):
        d = _build_date(int(m.group(1)[:4]), int(m.group(1)[5:7]), int(m.group(1)[8:10]))
        if d is not None and d <= s.today and (best is None or d > best[0]):
            best = (d, m)
    if best is None:
        s.check("sitemap_latest_lastmod", "not_found", sitemap_url, note="sin lastmod")
        return
    d, m = best
    flat = " ".join(xml.split())
    needle = " ".join(m.group(0).split())
    at = flat.find(needle)
    quote = snippet(flat, at, at + len(needle), radius=100) if at != -1 else needle
    s.add(sitemap_url, "sitemap_latest_lastmod", quote, category="liveness",
          polarity="+" if (s.today - d).days <= 365 else "neutral", severity="info", value=d.isoformat(),
          as_of=d.isoformat())


def _pick_home(ctx: ProductContext, pages: list[Page]) -> Page:
    wanted = {ctx.input.url.rstrip("/"), ctx.final_url.rstrip("/")}
    for page in pages:
        if page.url.rstrip("/") in wanted or page.final_url.rstrip("/") in wanted:
            return page
    return pages[0]


async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult:
    """Señales deterministas de §1.7.1 sobre las páginas del vendor ya descargadas (sin `logo_wall` ni `github_link`)."""
    pages = page_store.vendor_pages()
    if not pages:
        return CollectorResult(checks=[Check(
            collector=NAME, signal="site_signals", subject="product", status="error", scope=ctx.final_url,
            note="no_pages",
        )])
    s = _Ctx(ctx=ctx, store=page_store, today=settings.today(), pages=pages, home=_pick_home(ctx, pages),
             evidence=[], checks=[])
    _copyright(s)
    _last_modified(s)
    _latest_dated(s)
    _observed_availability(s)
    _eol_and_legacy(s)
    _coming_soon(s)
    _legal_signals(s)
    _traction(s)
    _looks(s)
    _trust(s)
    _privacy(s)
    _careers(s)
    await _aux_signals(s)
    return CollectorResult(evidence=s.evidence, checks=s.checks)


__all__ = ["NAME", "collect", "find_dates", "snippet"]
