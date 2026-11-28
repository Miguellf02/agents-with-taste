"""Tests del informe HTML de veredictos (sin red ni claves)."""

from __future__ import annotations

from pathlib import Path

from taste.contracts import Verdict
from taste.output import report_html


def _verdict(**overrides: object) -> Verdict:
    base: dict[str, object] = {
        "id": "v-1",
        "position": 1,
        "url": "https://shop.example/",
        "mode": "mock",
        "product": "Demo Shop",
        "vendor": "Example Vendor GmbH",
        "overall": "Green",
    }
    base.update(overrides)
    return Verdict.model_validate(base)


def test_escapes_html_in_flag_text():
    verdict = _verdict(flags_red=['<script>alert("x")</script> sin cifrado [https://a.example/doc]'])
    html = report_html.render_report([verdict])
    assert "<script>alert" not in html
    assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt;" in html


def test_bracketed_urls_become_links():
    verdict = _verdict(flags_green=["Certificado vigente [https://a.example/cert] [https://b.example/ok]"])
    html = report_html.render_report([verdict])
    assert '<a href="https://a.example/cert" target="_blank" rel="noopener"' in html
    assert '<a href="https://b.example/ok" target="_blank" rel="noopener"' in html
    assert "Certificado vigente" in html
    assert "[https://a.example/cert]" not in html


def test_flag_without_url_does_not_break():
    verdict = _verdict(flags_yellow=["Sin fuentes claras sobre la empresa"], flags_red=["Dato roto ["])
    html = report_html.render_report([verdict])
    assert "Sin fuentes claras sobre la empresa" in html
    assert "Dato roto [" in html
    assert 'href="' in html  # el enlace de entrada sigue presente


def test_parse_flag_splits_trailing_urls_only():
    flag = report_html.parse_flag("Ver [https://x.example/a] texto [https://y.example/b] [https://z.example/c]")
    assert flag.text == "Ver [https://x.example/a] texto"
    assert flag.urls == ["https://y.example/b", "https://z.example/c"]


def test_order_of_verdicts_is_preserved():
    verdicts = [
        _verdict(product="Primero", overall="Red"),
        _verdict(product="Segundo", overall="Green"),
        _verdict(product="Tercero", overall="Yellow"),
    ]
    html = report_html.render_report(verdicts)
    assert html.index("Primero") < html.index("Segundo") < html.index("Tercero")


def test_card_colour_and_mock_badge_and_failed_visible():
    verdict = _verdict(overall="Red", failed=True, mode="mock")
    html = report_html.render_report([verdict])
    assert 'class="card red"' in html
    assert "MOCK DATA" in html
    assert "FAILED" in html


def test_trace_is_folded_and_escaped():
    verdict = _verdict(trace=["paso <b>1</b>", "paso 2"])
    html = report_html.render_report([verdict])
    assert "<details>" in html
    assert "paso &lt;b&gt;1&lt;/b&gt;" in html


def test_no_external_resources_or_scripts():
    html = report_html.render_report([_verdict()])
    assert "<script" not in html
    assert '<link rel="stylesheet"' not in html
    assert "prefers-color-scheme: dark" in html


def test_write_report_creates_file_and_directory(tmp_path: Path):
    target = tmp_path / "nested" / "dir" / "report.html"
    verdicts = [_verdict(product="Uno"), _verdict(product="Dos", overall="Red")]
    written = report_html.write_report(verdicts, target)
    assert written == target
    assert target.exists()
    content = target.read_text(encoding="utf-8")
    assert "Uno" in content and "Dos" in content
    assert not list(target.parent.glob("*.tmp"))


def test_write_report_overwrites_atomically(tmp_path: Path):
    target = tmp_path / "report.html"
    report_html.write_report([_verdict(product="Antiguo")], target)
    report_html.write_report([_verdict(product="Nuevo")], target)
    content = target.read_text(encoding="utf-8")
    assert "Nuevo" in content and "Antiguo" not in content
