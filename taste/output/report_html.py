"""Informe HTML de veredictos: autocontenido (CSS inline, sin JS ni recursos externos) para la demo o la entrega.

Cada flag tiene la forma «frase [URL]» (o «frase [URL1] [URL2]»): las URLs finales entre corchetes se convierten
en enlaces clicables y el resto del texto se escapa. El modo de ensayo y el número de flags también se muestran.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from jinja2 import Environment

from taste.contracts import LABEL_ORDER, Verdict

# Sufijo de URLs entre corchetes al final de una flag: «frase [https://a] [https://b]».
_TRAILING_URLS = re.compile(r"^(?P<text>.*?)(?P<urls>(?:\s*\[https?://[^\]\s]+\])+)\s*$", re.DOTALL)
_URL_IN_BRACKETS = re.compile(r"\[(https?://[^\]\s]+)\]")

_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Taste verdicts</title>
<style>
  :root { --bg:#fafafa; --fg:#18181b; --muted:#71717a; --card:#fff; --line:#e4e4e7; --tag:#f4f4f5;
          --green:#15803d; --yellow:#a16207; --red:#b91c1c; --warn:#a16207; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#09090b; --fg:#fafafa; --muted:#a1a1aa; --card:#18181b; --line:#27272a; --tag:#27272a;
            --green:#4ade80; --yellow:#facc15; --red:#f87171; --warn:#facc15; }
  }
  body { margin:0; background:var(--bg); color:var(--fg); font:16px/1.5 system-ui, -apple-system, sans-serif; }
  main { max-width:860px; margin:0 auto; padding:32px 16px; }
  header h1 { font-size:24px; margin:0 0 4px; }
  .summary { display:flex; gap:8px; flex-wrap:wrap; margin:8px 0 0; }
  .count { font-size:13px; font-weight:600; border:1px solid var(--line); border-radius:999px; padding:2px 10px; }
  .card { position:relative; background:var(--card); border:1px solid var(--line); border-radius:12px;
          padding:20px 20px 20px 24px; margin-bottom:16px; overflow:hidden; }
  .card::before { content:""; position:absolute; left:0; top:0; bottom:0; width:6px; background:var(--stripe); }
  .card.green { --stripe:var(--green); }
  .card.yellow { --stripe:var(--yellow); }
  .card.red { --stripe:var(--red); }
  .card-head { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
  .badge { font-size:14px; font-weight:700; text-transform:uppercase; letter-spacing:.04em; color:#fff;
           background:var(--stripe); border-radius:6px; padding:2px 10px; }
  .product { font-size:20px; font-weight:700; margin:8px 0 0; }
  .vendor { color:var(--muted); font-size:14px; }
  .muted { color:var(--muted); font-size:14px; word-break:break-all; }
  .mock { color:var(--warn); font-weight:600; border:1px solid var(--warn); border-radius:6px; padding:0 6px; font-size:12px; }
  .failed { color:var(--red); font-weight:700; border:1px solid var(--red); border-radius:6px; padding:0 6px; font-size:12px; }
  h2 { font-size:15px; margin:16px 0 6px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }
  ul { padding-left:20px; margin:0; }
  li { margin-bottom:8px; }
  .flag-green { color:var(--green); } .flag-yellow { color:var(--yellow); } .flag-red { color:var(--red); }
  .empty { color:var(--muted); font-style:italic; }
  a { color:inherit; }
  details { margin-top:12px; }
  summary { cursor:pointer; color:var(--muted); font-size:14px; }
  pre { white-space:pre-wrap; word-break:break-word; background:var(--tag); border-radius:8px; padding:10px;
        font-size:13px; }
</style>
</head>
<body><main>
<header>
  <h1>Taste verdicts</h1>
  <div class="muted">{{ generated_at }} · {{ cards|length }} products</div>
  <div class="summary">
    {% for label in labels %}<span class="count">{{ label }}: {{ counts[label] }}</span>{% endfor %}
  </div>
</header>
{% for c in cards %}
<section class="card {{ c.color }}">
  <div class="card-head">
    <span class="badge">{{ c.label }}</span>
    {% if c.mode == "mock" %}<span class="mock">MOCK DATA</span>{% endif %}
    {% if c.failed %}<span class="failed">FAILED</span>{% endif %}
  </div>
  <div class="product">{{ c.product }}</div>
  <div class="vendor">{{ c.vendor }}</div>
  <div class="muted">Input: <a href="{{ c.url }}" target="_blank" rel="noopener">{{ c.url }}</a></div>
  {% for title, flags, css in c.flag_groups %}
  <h2>{{ title }}</h2>
  <ul>
    {% for flag in flags %}
    <li class="{{ css }}">{{ flag.text }}
      {% for url in flag.urls %}<br><a href="{{ url }}" target="_blank" rel="noopener" class="muted">{{ url }}</a>{% endfor %}
    </li>
    {% else %}<li class="empty">None.</li>{% endfor %}
  </ul>
  {% endfor %}
  <h2>Reasoning</h2>
  <p>{{ c.reasoning or "—" }}</p>
  <details>
    <summary>Trace ({{ c.trace|length }} lines)</summary>
    <pre>{% for line in c.trace %}{{ line }}
{% else %}(no trace){% endfor %}</pre>
  </details>
</section>
{% endfor %}
</main></body></html>
"""

_ENV = Environment(autoescape=True)
_TEMPLATE_OBJ = _ENV.from_string(_TEMPLATE)

_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("Green flags", "flags_green", "flag-green"),
    ("Yellow flags", "flags_yellow", "flag-yellow"),
    ("Red flags", "flags_red", "flag-red"),
)


@dataclass(frozen=True)
class _Flag:
    """Flag ya separada en texto y URLs para la plantilla."""

    text: str
    urls: list[str] = field(default_factory=list)


def parse_flag(raw: str) -> _Flag:
    """Separa «frase [URL1] [URL2]» en texto y URLs; una flag sin URL se devuelve tal cual."""
    match = _TRAILING_URLS.match(raw.strip())
    if not match:
        return _Flag(text=raw.strip())
    urls = _URL_IN_BRACKETS.findall(match.group("urls"))
    return _Flag(text=match.group("text").rstrip(), urls=urls)


def _card(verdict: Verdict) -> dict[str, object]:
    """Datos de una tarjeta: color, cabecera y las tres listas de flags con sus URLs."""
    groups = []
    for title, attr, css in _GROUPS:
        flags = [parse_flag(raw) for raw in getattr(verdict, attr)]
        groups.append((title, flags, css))
    color = verdict.overall.lower()
    return {
        "color": color,
        "label": verdict.overall,
        "product": verdict.product,
        "vendor": verdict.vendor,
        "url": verdict.url,
        "mode": verdict.mode,
        "failed": verdict.failed,
        "flag_groups": groups,
        "reasoning": verdict.reasoning,
        "trace": verdict.trace,
    }


def render_report(verdicts: list[Verdict]) -> str:
    """Devuelve el HTML del informe para una lista de veredictos, en el mismo orden."""
    counts = {label: 0 for label in LABEL_ORDER}
    for verdict in verdicts:
        counts[verdict.overall] += 1
    return _TEMPLATE_OBJ.render(
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        cards=[_card(v) for v in verdicts],
        labels=LABEL_ORDER,
        counts=counts,
    )


def write_report(verdicts: list[Verdict], path: Path) -> Path:
    """Escribe el informe de forma atómica (fichero temporal y reemplazo) y devuelve la ruta final."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_text(render_report(verdicts), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path
