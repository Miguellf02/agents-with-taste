from __future__ import annotations

import csv
import io
import json

import pytest
from fastapi.testclient import TestClient

from taste.contracts import Verdict
from taste.output import verdict_file
from ui import replay
from ui.server import UrlError, create_app, normalize_url

HEADER = '"id","url","product","vendor","overall","green_flags","yellow_flags","red_flags","reasoning","reviewer_notes_original"'


def parse_sse(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        lines = [ln for ln in block.splitlines() if not ln.startswith(":")]
        if not lines:
            continue
        fields = dict(ln.split(": ", 1) for ln in lines)
        assert fields["event"] == "message"
        ev = json.loads(fields["data"])
        assert int(fields["id"]) == ev["seq"]
        out.append(ev)
    return out


@pytest.fixture
def client(settings, tmp_path):
    with TestClient(create_app(settings, runs_dir=tmp_path / "ui_runs")) as c:
        yield c


def run_mock(client: TestClient, url: str = "https://ledgerly.example") -> str:
    r = client.post("/api/runs", json={"url": url})
    assert r.status_code == 200
    return r.json()["run_id"]


def test_run_streams_started_to_done(client):
    run_id = run_mock(client)
    r = client.get(f"/api/runs/{run_id}/events")
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "no-cache" in r.headers["cache-control"] and r.headers["x-accel-buffering"] == "no"
    evs = parse_sse(r.text)
    types = [e["type"] for e in evs]
    assert types[0] == "run.started" and types[-1] == "run.done"
    assert [e["seq"] for e in evs] == list(range(1, len(evs) + 1))
    assert [e["phase"] for e in evs if e["type"] == "phase.started"] == [
        "fetch", "identify", "collect", "judge", "verify", "write"]
    status = client.get(f"/api/runs/{run_id}").json()
    assert status["status"] == "done" and status["verdict"]["overall"] == evs[-1]["verdict"]["overall"]
    assert status["csv_row"] == evs[-1]["csv_row"]


def test_csv_and_json_match_cli(client, tmp_path):
    run_id = run_mock(client)
    client.get(f"/api/runs/{run_id}/events")
    verdict = Verdict.model_validate(client.get(f"/api/runs/{run_id}").json()["verdict"])
    r = client.get(f"/api/runs/{run_id}/csv")
    assert r.content == verdict_file.render_csv([verdict])
    assert r.content.decode().splitlines()[0] == HEADER and b"\r\n" in r.content
    assert r.headers["content-disposition"] == 'attachment; filename="ledgerly.example-verdict.csv"'
    _csv, json_path = verdict_file.write_outputs([verdict], tmp_path / "cli.csv")
    j = client.get(f"/api/runs/{run_id}/json")
    assert j.content == json_path.read_bytes()
    assert j.headers["content-disposition"].endswith('-verdict.json"')


def test_reconnect_with_last_event_id(client):
    run_id = run_mock(client)
    full = parse_sse(client.get(f"/api/runs/{run_id}/events").text)
    cut = full[4]["seq"]
    rest = parse_sse(client.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(cut)}).text)
    assert rest and rest[0]["seq"] == cut + 1 and rest[-1]["type"] == "run.done"
    via_query = parse_sse(client.get(f"/api/runs/{run_id}/events?after={cut}").text)
    assert [e["seq"] for e in via_query] == [e["seq"] for e in rest]


def test_same_url_reuses_active_run(client):
    a = run_mock(client, "ledgerly.example")
    b = run_mock(client, "https://LEDGERLY.example/")
    assert a == b or client.get(f"/api/runs/{a}").json()["status"] == "done"


@pytest.mark.parametrize("bad", ["", "   ", "ftp://x.example", "javascript:alert(1)", "not a url", "nodot", None, 5])
def test_invalid_url_is_422_readable(client, bad):
    r = client.post("/api/runs", json={"url": bad})
    assert r.status_code == 422 and r.json()["error"]


def test_bad_body_is_4xx_json(client):
    r = client.post("/api/runs", content=b"nope", headers={"content-type": "application/json"})
    assert r.status_code == 400 and "error" in r.json()
    assert client.get("/api/runs/unknown").status_code == 404
    assert client.get("/api/runs/..%2Fx/csv").status_code == 404


def test_normalize_url():
    assert normalize_url("Example.com") == "https://example.com/"
    assert normalize_url(" http://a.example/x?y=1#frag ") == "http://a.example/x?y=1"
    with pytest.raises(UrlError):
        normalize_url("mailto:a@b.com")


def test_history_lists_saved_runs_and_disk_runs_survive_restart(settings, tmp_path):
    runs_dir = tmp_path / "ui_runs"
    with TestClient(create_app(settings, runs_dir=runs_dir)) as c:
        ids = [run_mock(c, "https://ledgerly.example"), run_mock(c, "https://other.example")]
        for i in ids:
            c.get(f"/api/runs/{i}/events")
        first_events = parse_sse(c.get(f"/api/runs/{ids[0]}/events").text)
    saved = json.loads((runs_dir / f"{ids[0]}.json").read_text())
    assert {"run_id", "url", "domain", "status", "verdict", "csv_row", "events", "finished_at"} <= saved.keys()
    with TestClient(create_app(settings, runs_dir=runs_dir)) as c2:  # servidor «reiniciado»
        hist = c2.get("/api/history").json()
        assert {h["run_id"] for h in hist} == set(ids) and hist[0]["overall"] in ("Green", "Yellow", "Red")
        assert hist[0]["finished_at"] >= hist[1]["finished_at"]
        assert c2.get(f"/api/runs/{ids[0]}").json()["status"] == "done"
        assert c2.get(f"/api/runs/{ids[0]}/csv").content.decode().startswith(HEADER)
        assert parse_sse(c2.get(f"/api/runs/{ids[0]}/events").text) == first_events


def test_batch_combined_csv_in_input_order(client):
    r = client.post("/api/batch", json={"urls": ["https://b.example", "a.example"]})
    assert r.status_code == 200
    batch = r.json()
    assert [x["url"] for x in batch["runs"]] == ["https://b.example/", "https://a.example/"]
    for run in batch["runs"]:
        client.get(f"/api/runs/{run['run_id']}/events")
    raw = client.get(f"/api/batch/{batch['batch_id']}/csv").content.decode()
    assert raw.startswith(HEADER)
    rows = list(csv.reader(io.StringIO(raw, newline="")))
    assert len(rows) == 3 and [r[1] for r in rows[1:]] == ["https://b.example/", "https://a.example/"]
    assert [r[0] for r in rows[1:]] == ["1", "2"]
    status = client.get(f"/api/batch/{batch['batch_id']}").json()
    assert [x["status"] for x in status["runs"]] == ["done", "done"]
    assert client.post("/api/batch", json={"urls": ["a.example", "ftp://x"]}).status_code == 422


def test_spa_routes_without_assets_do_not_fail(client):
    for path in ("/", "/run/abc", "/batch/abc"):
        assert client.get(path).status_code == 200


def mock_verdicts(client: TestClient, tmp_path) -> tuple[list[Verdict], object]:
    ids = [run_mock(client, "https://ledgerly.example"), run_mock(client, "https://other.example")]
    verdicts = []
    for i, rid in enumerate(ids):
        client.get(f"/api/runs/{rid}/events")
        v = Verdict.model_validate(client.get(f"/api/runs/{rid}").json()["verdict"])
        verdicts.append(v.model_copy(update={"position": i}))
    verdict_file.write_outputs(verdicts, tmp_path / "verdicts.csv")
    return verdicts, tmp_path / "verdicts.json"


def test_replay_without_network(client, settings, tmp_path):
    verdicts, path = mock_verdicts(client, tmp_path)
    loaded = replay.load_verdicts(path)
    assert [v.url for v in loaded] == [v.url for v in verdicts]
    app = create_app(settings, runs_dir=tmp_path / "rp", replay=loaded, replay_delay=(0, 0))
    with TestClient(app) as c:
        hist = c.get("/api/history").json()
        assert [h["domain"] for h in hist] == ["ledgerly.example", "other.example"]
        rid = c.post("/api/runs", json={"url": "other.example"}).json()["run_id"]
        evs = parse_sse(c.get(f"/api/runs/{rid}/events").text)
        types = [e["type"] for e in evs]
        assert types[0] == "run.started" and types[-1] == "run.done"
        assert {"phase.started", "phase.done", "source.fetching", "source.done", "finding", "identity",
                "verdict.draft", "citation.checked"} <= set(types)
        done = evs[-1]
        assert done["verdict"]["url"] == loaded[1].url and done["csv_row"] == verdict_file.to_row(loaded[1])
        assert c.get(f"/api/runs/{rid}/csv").content == verdict_file.render_csv([loaded[1]])
        # sin coincidencia por dominio: usa el primero
        rid2 = c.post("/api/runs", json={"url": "unknown.example"}).json()["run_id"]
        assert parse_sse(c.get(f"/api/runs/{rid2}/events").text)[-1]["verdict"]["url"] == loaded[0].url
        assert c.get("/api/runs/replay1").json()["status"] == "done"
    assert not (tmp_path / "rp").exists()


def test_run_error_is_event_not_500(settings, tmp_path, monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr("taste.pipeline.run_products", boom)
    with TestClient(create_app(settings, runs_dir=tmp_path / "r")) as c:
        rid = run_mock(c)
        evs = parse_sse(c.get(f"/api/runs/{rid}/events").text)
        assert evs[-1]["type"] == "run.error" and "kaboom" in evs[-1]["message"]
        assert c.get(f"/api/runs/{rid}").json()["status"] == "error"
        assert c.get(f"/api/runs/{rid}/csv").status_code == 409


def test_live_without_keys_is_clear_error(live_settings, tmp_path):
    with TestClient(create_app(live_settings, runs_dir=tmp_path / "r")) as c:
        r = c.post("/api/runs", json={"url": "a.example"})
        assert r.status_code == 503 and "ANTHROPIC_API_KEY" in r.json()["error"]


def test_heartbeat_ping(settings, tmp_path, monkeypatch):
    import asyncio

    async def slow(*_a, **_k):
        await asyncio.sleep(0.3)
        raise RuntimeError("stop")

    monkeypatch.setattr("taste.pipeline.run_products", slow)
    with TestClient(create_app(settings, runs_dir=tmp_path / "r", heartbeat_s=0.05)) as c:
        rid = run_mock(c)
        assert ": ping" in c.get(f"/api/runs/{rid}/events").text
