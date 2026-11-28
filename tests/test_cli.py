from __future__ import annotations

import pytest

from taste import cli
from taste.output import verdict_file


def test_read_inputs_url():
    items = cli.read_inputs("https://x.example/")
    assert items[0].id == "1" and items[0].url == "https://x.example/"


def test_read_inputs_txt(tmp_path):
    f = tmp_path / "urls.txt"
    f.write_text("# comment\n\nx.example\nhttps://y.example/\nx.example\n", encoding="utf-8")
    items = cli.read_inputs(str(f))
    assert [i.url for i in items] == ["https://x.example", "https://y.example/", "https://x.example"]
    assert [i.id for i in items] == ["1", "2", "3"] and [i.position for i in items] == [0, 1, 2]


def test_read_inputs_csv_with_hints(tmp_path):
    f = tmp_path / "in.csv"
    f.write_text("ID,URL,Product,Vendor,extra\n7,https://a.example,Alpha,Acme,zzz\n9,b.example,,,\n", encoding="utf-8")
    items = cli.read_inputs(str(f))
    assert items[0].id == "7" and items[0].hint_product == "Alpha" and items[0].hint_vendor == "Acme"
    assert items[1].url == "https://b.example" and items[1].hint_product is None


def test_missing_anthropic_key_exits_2(tmp_path, capsys):
    code = cli.main(["https://x.example/", "--out", str(tmp_path / "v.csv")])
    assert code == 2
    assert ".env" in capsys.readouterr().err


def test_mock_cli_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / ".cache"))
    out = tmp_path / "res.csv"
    assert cli.main(["https://example.com", "--mock", "--out", str(out)]) == 0
    assert out.exists() and out.with_suffix(".json").exists() and (tmp_path / "report.html").exists()


def test_retry_failed(tmp_path, monkeypatch):
    from taste import pipeline
    from taste.contracts import ProductInput

    monkeypatch.setenv("CACHE_DIR", str(tmp_path / ".cache"))
    settings = cli._settings(True, False, None, None)
    import asyncio

    vs = asyncio.run(pipeline.run_products(
        [ProductInput(id="1", position=0, url="https://a.example/"), ProductInput(id="2", position=1, url="https://b.example/")],
        settings))
    vs[1] = pipeline.failed_verdict(ProductInput(id="2", position=1, url="https://b.example/"), "boom", 0.0, "mock")
    out = tmp_path / "v.csv"
    verdict_file.write_outputs(vs, out)
    assert cli.main(["--mock", "--retry-failed", str(out.with_suffix(".json")), "--out", str(out)]) == 0
    back = verdict_file.read_json(out.with_suffix(".json"))
    assert [v.failed for v in back] == [False, False] and [v.id for v in back] == ["1", "2"]


def test_doctor_without_keys(capsys, monkeypatch):
    import httpx

    class Dead(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("offline")

    real = httpx.AsyncClient

    def offline(*a, **k):
        k["transport"] = Dead()
        return real(*a, **k)

    monkeypatch.setattr(httpx, "AsyncClient", offline)
    assert cli.main(["--doctor"]) == 1
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err and "missing" in err and "Traceback" not in err


@pytest.mark.parametrize("argv", [["--out", "x.csv"]])
def test_no_input_is_usage_error(argv):
    assert cli.main(argv) == 2


def test_retry_failed_allows_session_judge_without_api_key_and_keeps_hints(tmp_path, monkeypatch):
    import asyncio
    import json

    from taste import pipeline
    from taste.contracts import ProductInput

    monkeypatch.setenv("CACHE_DIR", str(tmp_path / ".cache"))
    with_hints = ProductInput(id="1", position=0, url="https://a.example/", hint_product="Alpha", hint_vendor="Acme")
    without_hints = ProductInput(id="2", position=1, url="https://b.example/")
    out = tmp_path / "v.csv"

    async def boom(*a, **k):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(pipeline, "process_product", boom)
    live_cfg = cli._settings(False, False, None, None, tmp_path / "session")
    failed_rows = asyncio.run(pipeline.run_products([with_hints, without_hints], live_cfg, out_csv=out))
    assert all(v.failed and v.context is None for v in failed_rows)

    # Verifica compatibilidad hacia atrás con JSON antiguos sin `hint_product`/`hint_vendor`.
    raw = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert raw[0]["hint_product"] == "Alpha" and raw[0]["hint_vendor"] == "Acme"
    assert raw[1]["hint_product"] is None and raw[1]["hint_vendor"] is None
    legacy_path = tmp_path / "legacy.json"
    legacy = [{k: v for k, v in row.items() if k not in ("hint_product", "hint_vendor")} for row in raw]
    legacy_path.write_text(json.dumps(legacy), encoding="utf-8")
    assert len(verdict_file.read_json(legacy_path)) == 2

    seen: list[ProductInput] = []

    async def fake_run_products(inputs, cfg, *, out_csv=None, progress=None):
        seen.extend(inputs)
        return [r.model_copy(update={"failed": False, "overall": "Green"}) for r in failed_rows]

    monkeypatch.setattr(pipeline, "run_products", fake_run_products)
    code = cli.main([
        "--retry-failed", str(out.with_suffix(".json")),
        "--session-judge", str(tmp_path / "session"),
        "--out", str(out),
    ])
    assert code == 0
    assert [(i.id, i.hint_product, i.hint_vendor) for i in seen] == [
        ("1", "Alpha", "Acme"),
        ("2", None, None),
    ]
    assert (tmp_path / "report.html").exists()
