"""Servidor local de la UI (FastAPI). Es un visor y un disparador: no decide veredictos.

Los CSV/JSON que descarga salen del mismo código que la CLI (`taste.output.verdict_file`). API: ver UI_NOTES.md.

Decisiones:
- Una sola ejecución activa por URL normalizada: un POST repetido devuelve el mismo `run_id`.
- `GET /api/batch/{id}/csv` devuelve 409 `{error, running}` mientras algún run del lote siga corriendo. Cuando todos
  han terminado, incluye los veredictos en orden de entrada y salta los que acabaron en error (cabecera
  `X-Skipped` con cuántos; 404 si no queda ninguno).
- Un lote se reconstruye tras reiniciar desde `ui_runs/` (cada run guarda `batch_id` y `batch_index`).
- En modo replay nada se escribe en disco (`persist=False`) y la historia muestra los productos del archivo.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from taste import events
from taste.config import ROOT, Settings, load_settings
from taste.contracts import ProductInput, Verdict
from taste.output import verdict_file
from ui import replay as replay_mod

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_RUNS_DIR = ROOT / "ui_runs"
HEARTBEAT_S = 15.0
HISTORY_LIMIT = 20
MAX_BATCH = 50
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(?!\d)")


class UrlError(ValueError):
    """URL no válida; el mensaje es legible para quien la escribió."""


def normalize_url(raw: object) -> str:
    """Añade https:// si falta, rechaza lo que no sea http(s) y devuelve la URL con host en minúsculas."""
    if not isinstance(raw, str) or not raw.strip():
        raise UrlError("Enter a website address, for example example.com")
    text = raw.strip()
    if any(c.isspace() for c in text):
        raise UrlError(f"'{text[:80]}' is not a valid web address")
    if "://" in text:
        if not text.lower().startswith(("http://", "https://")):
            raise UrlError("Only http and https addresses are supported")
    elif _SCHEME.match(text):
        raise UrlError("Only http and https addresses are supported")
    else:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise UrlError(f"'{text[:80]}' is not a valid web address") from exc
    if not host or ("." not in host and host != "localhost"):
        raise UrlError(f"'{text[:80]}' does not look like a website address")
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", parts.query, ""))


def domain_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class RunRecord:
    run_id: str
    url: str
    domain: str
    bus: events.EventBus
    status: str = "running"  # running | done | error
    verdict: Verdict | None = None
    csv_row: list[str] | None = None
    error: str | None = None
    finished_at: str | None = None
    batch_id: str | None = None
    batch_index: int = 0
    task: asyncio.Task[None] | None = field(default=None, repr=False)

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {"run_id": self.run_id, "url": self.url, "domain": self.domain, "status": self.status}
        if self.verdict is not None:
            out["verdict"] = self.verdict.model_dump(mode="json")
            out["csv_row"] = self.csv_row
        if self.error:
            out["error"] = self.error
        if self.finished_at:
            out["finished_at"] = self.finished_at
        if self.batch_id:
            out["batch_id"] = self.batch_id
        return out


class RunManager:
    """Ejecuciones en memoria (con persistencia a `runs_dir`) y su semáforo global de concurrencia."""

    def __init__(
        self, settings: Settings, runs_dir: Path, *, replay: list[Verdict] | None = None, persist: bool = True,
        replay_delay: tuple[float, float] = replay_mod.DEFAULT_DELAY,
    ) -> None:
        self.settings = settings
        self.runs_dir = runs_dir
        self.replay = replay
        self.persist = persist and replay is None
        self.replay_delay = replay_delay
        self.runs: dict[str, RunRecord] = {}
        self.batches: dict[str, list[str]] = {}
        self._active: dict[str, str] = {}  # URL normalizada -> run_id
        self._sem = asyncio.Semaphore(settings.max_concurrency)
        self._tasks: set[asyncio.Task[None]] = set()
        if replay:
            self._seed_replay(replay)

    # --- ciclo de vida -------------------------------------------------------------------------
    def check_ready(self) -> str | None:
        """Mensaje de error si un run real no podría empezar (sin claves); None si todo bien."""
        s = self.settings
        if self.replay is not None or s.use_mock_tools or s.anthropic_api_key is not None or s.session_judge_dir:
            return None
        return "ANTHROPIC_API_KEY is missing: copy .env.example to .env and fill it in, or start the UI with --mock."

    def start(self, url: str, *, batch_id: str | None = None, batch_index: int = 0) -> RunRecord:
        """Lanza una ejecución (o reutiliza la activa para la misma URL). Debe llamarse dentro del loop."""
        existing = self._active.get(url)
        if existing is not None and existing in self.runs:
            return self.runs[existing]
        run_id = uuid.uuid4().hex[:12]
        rec = RunRecord(run_id, url, domain_of(url), events.EventBus(run_id), batch_id=batch_id, batch_index=batch_index)
        self.runs[run_id] = rec
        self._active[url] = run_id
        product = ProductInput(id=str(batch_index + 1), position=0, url=url)
        rec.task = asyncio.create_task(self._run(rec, product))
        self._tasks.add(rec.task)
        rec.task.add_done_callback(self._tasks.discard)
        return rec

    async def _produce(self, rec: RunRecord, product: ProductInput) -> Verdict:
        if self.replay is not None:
            return await replay_mod.play(rec.bus, self.pick_replay(rec.url), self.replay_delay)
        from taste.pipeline import run_products  # import tardío: la UI arranca sin cargar todo el agente

        verdicts = await run_products([product], self.settings)
        return verdicts[0]

    async def _run(self, rec: RunRecord, product: ProductInput) -> None:
        bus = rec.bus
        events.RUN_BUS.set(bus)
        started = time.perf_counter()
        try:
            bus.emit("run.started", run_id=rec.run_id, url=rec.url, domain=rec.domain, started_at=_now_iso())
            async with self._sem:
                verdict = await self._produce(rec, product)
            rec.verdict, rec.csv_row = verdict, verdict_file.to_row(verdict)
            rec.status, rec.finished_at = "done", _now_iso()
            bus.emit("run.done", verdict=verdict.model_dump(mode="json"), csv_row=rec.csv_row,
                     duration_ms=int((time.perf_counter() - started) * 1000))
        except asyncio.CancelledError:
            rec.status, rec.error, rec.finished_at = "error", "cancelled", _now_iso()
            raise
        except Exception as exc:  # noqa: BLE001 - un run roto se cuenta como run.error, nunca tumba el servidor
            log.exception("run %s falló", rec.run_id)
            phases = [e["phase"] for e in bus.events if e["type"] == "phase.started"]
            rec.status, rec.error, rec.finished_at = "error", f"{type(exc).__name__}: {str(exc)[:200]}", _now_iso()
            bus.emit("run.error", message=rec.error, phase=phases[-1] if phases else "start")
        finally:
            if self._active.get(rec.url) == rec.run_id:
                del self._active[rec.url]
            self._persist(rec)
            bus.close()

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # --- persistencia --------------------------------------------------------------------------
    def _persist(self, rec: RunRecord) -> None:
        if not self.persist:
            return
        data = {**rec.summary(), "verdict": rec.verdict.model_dump(mode="json") if rec.verdict else None,
                "csv_row": rec.csv_row, "error": rec.error, "events": rec.bus.events, "batch_index": rec.batch_index}
        try:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.runs_dir / f".{rec.run_id}.tmp"
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.runs_dir / f"{rec.run_id}.json")
        except OSError:
            log.warning("no se pudo guardar el run %s", rec.run_id)

    def _load(self, run_id: str) -> RunRecord | None:
        path = self.runs_dir / f"{run_id}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            bus = events.EventBus(run_id)
            bus.events = list(data.get("events") or [])
            bus.closed = True
            verdict = Verdict.model_validate(data["verdict"]) if data.get("verdict") else None
            return RunRecord(
                run_id, data["url"], data.get("domain") or domain_of(data["url"]), bus,
                status=data.get("status", "done"), verdict=verdict, csv_row=data.get("csv_row"),
                error=data.get("error"), finished_at=data.get("finished_at"), batch_id=data.get("batch_id"),
                batch_index=int(data.get("batch_index") or 0),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def get(self, run_id: str) -> RunRecord | None:
        if run_id in self.runs:
            return self.runs[run_id]
        if not _RUN_ID.match(run_id):
            return None
        rec = self._load(run_id)
        if rec is not None:
            self.runs[run_id] = rec
        return rec

    def history(self) -> list[dict[str, Any]]:
        entries: dict[str, dict[str, Any]] = {}

        def add(rec: RunRecord) -> None:
            if rec.status == "running" or rec.run_id in entries:
                return
            entries[rec.run_id] = {
                "run_id": rec.run_id, "url": rec.url, "domain": rec.domain, "status": rec.status,
                "overall": rec.verdict.overall if rec.verdict else None, "product": rec.verdict.product if rec.verdict else None,
                "finished_at": rec.finished_at,
            }

        for rec in self.runs.values():
            add(rec)
        if self.runs_dir.is_dir():
            files = sorted((p for p in self.runs_dir.glob("*.json")), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in files[: HISTORY_LIMIT * 2]:
                if path.stem not in entries and (rec := self._load(path.stem)) is not None:
                    add(rec)
        ordered = sorted(entries.values(), key=lambda e: e["finished_at"] or "", reverse=True)
        return ordered[:HISTORY_LIMIT]

    # --- lotes ---------------------------------------------------------------------------------
    def start_batch(self, urls: list[str]) -> tuple[str, list[RunRecord]]:
        batch_id = uuid.uuid4().hex[:12]
        recs = [self.start(u, batch_id=batch_id, batch_index=i) for i, u in enumerate(urls)]
        self.batches[batch_id] = [r.run_id for r in recs]
        return batch_id, recs

    def get_batch(self, batch_id: str) -> list[RunRecord] | None:
        if batch_id in self.batches:
            return [r for rid in self.batches[batch_id] if (r := self.get(rid)) is not None]
        if not _RUN_ID.match(batch_id) or not self.runs_dir.is_dir():
            return None
        found: list[RunRecord] = []
        for path in self.runs_dir.glob("*.json"):
            rec = self.get(path.stem)
            if rec is not None and rec.batch_id == batch_id:
                found.append(rec)
        if not found:
            return None
        found.sort(key=lambda r: r.batch_index)
        self.batches[batch_id] = [r.run_id for r in found]
        return found

    # --- replay --------------------------------------------------------------------------------
    def pick_replay(self, url: str) -> Verdict:
        assert self.replay
        domain = domain_of(url)
        for v in self.replay:
            vd = domain_of(v.url)
            if vd == domain or vd.endswith("." + domain) or domain.endswith("." + vd):
                return v
        return self.replay[0]

    def _seed_replay(self, verdicts: list[Verdict]) -> None:
        """Runs ya terminados (con eventos sintetizados al instante) para que la historia muestre el archivo."""
        now = time.time()
        for i, verdict in enumerate(verdicts):
            run_id = f"replay{i + 1}"
            bus = events.EventBus(run_id)
            domain = domain_of(verdict.url)
            bus.emit("run.started", run_id=run_id, url=verdict.url, domain=domain, started_at=_now_iso())
            for type_, data, _slow in replay_mod.script(verdict):
                bus.emit(type_, **data)
            row = verdict_file.to_row(verdict)
            bus.emit("run.done", verdict=verdict.model_dump(mode="json"), csv_row=row, duration_ms=int(verdict.runtime_s * 1000))
            bus.close()
            finished = datetime.fromtimestamp(now - i, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
            self.runs[run_id] = RunRecord(run_id, verdict.url, domain, bus, status="done", verdict=verdict,
                                          csv_row=row, finished_at=finished)


# --- utilidades HTTP -----------------------------------------------------------------------------
def _error(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status)


async def _json_body(request: Request) -> dict[str, Any] | None:
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _sse(event: dict[str, Any]) -> bytes:
    return f"id: {event['seq']}\nevent: message\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


def _after(request: Request) -> int:
    values = []
    for raw in (request.headers.get("last-event-id"), request.query_params.get("after")):
        try:
            values.append(int(raw)) if raw is not None else None
        except ValueError:
            pass
    return max(values, default=0)


def _filename(domain: str, ext: str) -> str:
    return f"{re.sub(r'[^A-Za-z0-9.-]+', '-', domain) or 'run'}-verdict.{ext}"


def _download(data: bytes, media_type: str, filename: str, **headers: str) -> Response:
    return Response(data, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"', **headers})


def _json_bytes(verdicts: list[Verdict]) -> bytes:
    """Mismo JSON que escribe la CLI: se genera con `write_outputs` en un directorio temporal."""
    with tempfile.TemporaryDirectory() as tmp:
        _csv, json_path = verdict_file.write_outputs(verdicts, Path(tmp) / "v.csv")
        return json_path.read_bytes()


def _index_response() -> Response:
    index = STATIC_DIR / "index.html"
    if index.is_file():
        return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-cache"})
    return PlainTextResponse("UI assets missing: ui/static/index.html was not found.", status_code=200)


def create_app(
    settings: Settings | None = None, *, runs_dir: Path | None = None, replay: list[Verdict] | None = None,
    persist: bool = True, replay_delay: tuple[float, float] = replay_mod.DEFAULT_DELAY, heartbeat_s: float = HEARTBEAT_S,
) -> FastAPI:
    """Crea la app. `settings` por defecto: `load_settings()`; `replay`: lista de veredictos a reproducir sin red."""
    manager = RunManager(settings or load_settings(), runs_dir or DEFAULT_RUNS_DIR, replay=replay, persist=persist,
                         replay_delay=replay_delay)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await manager.shutdown()

    app = FastAPI(title="Taste UI", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.manager = manager

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
        log.exception("error no controlado: %s", type(exc).__name__)
        return _error(500, "Something went wrong on the server. Try again.")

    @app.post("/api/runs")
    async def create_run(request: Request) -> JSONResponse:
        body = await _json_body(request)
        if body is None:
            return _error(400, "Send a JSON body like {\"url\": \"example.com\"}")
        try:
            url = normalize_url(body.get("url"))
        except UrlError as exc:
            return _error(422, str(exc))
        if (problem := manager.check_ready()) is not None:
            return _error(503, problem)
        rec = manager.start(url)
        return JSONResponse({"run_id": rec.run_id, "url": rec.url, "domain": rec.domain})

    @app.post("/api/batch")
    async def create_batch(request: Request) -> JSONResponse:
        body = await _json_body(request)
        raw = body.get("urls") if body else None
        if not isinstance(raw, list) or not raw:
            return _error(400, "Send a JSON body like {\"urls\": [\"a.com\", \"b.com\"]}")
        if len(raw) > MAX_BATCH:
            return _error(422, f"At most {MAX_BATCH} addresses per batch")
        urls: list[str] = []
        bad: list[str] = []
        for item in raw:
            try:
                urls.append(normalize_url(item))
            except UrlError:
                bad.append(str(item)[:80])
        if bad:
            return _error(422, "These are not valid web addresses: " + ", ".join(bad), invalid=bad)
        if (problem := manager.check_ready()) is not None:
            return _error(503, problem)
        batch_id, recs = manager.start_batch(urls)
        return JSONResponse({"batch_id": batch_id, "runs": [{"run_id": r.run_id, "url": r.url} for r in recs]})

    @app.get("/api/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request) -> Response:
        rec = manager.get(run_id)
        if rec is None:
            return _error(404, "Run not found")
        queue = rec.bus.subscribe(_after(request))

        async def stream() -> AsyncIterator[bytes]:
            try:
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
                    except TimeoutError:
                        yield b": ping\n\n"
                        continue
                    if event is None:
                        return
                    yield _sse(event)
            finally:
                rec.bus.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"})

    @app.get("/api/runs/{run_id}")
    async def run_status(run_id: str) -> JSONResponse:
        rec = manager.get(run_id)
        return JSONResponse(rec.summary()) if rec else _error(404, "Run not found")

    def _finished(run_id: str) -> RunRecord | JSONResponse:
        rec = manager.get(run_id)
        if rec is None:
            return _error(404, "Run not found")
        if rec.verdict is None:
            return _error(409, "This run has no verdict yet" if rec.status == "running" else "This run ended without a verdict")
        return rec

    @app.get("/api/runs/{run_id}/csv")
    async def run_csv(run_id: str) -> Response:
        rec = _finished(run_id)
        if isinstance(rec, JSONResponse):
            return rec
        assert rec.verdict
        return _download(verdict_file.render_csv([rec.verdict]), "text/csv; charset=utf-8", _filename(rec.domain, "csv"))

    @app.get("/api/runs/{run_id}/json")
    async def run_json(run_id: str) -> Response:
        rec = _finished(run_id)
        if isinstance(rec, JSONResponse):
            return rec
        assert rec.verdict
        return _download(_json_bytes([rec.verdict]), "application/json", _filename(rec.domain, "json"))

    @app.get("/api/batch/{batch_id}")
    async def batch_status(batch_id: str) -> JSONResponse:
        recs = manager.get_batch(batch_id)
        if recs is None:
            return _error(404, "Batch not found")
        return JSONResponse({"batch_id": batch_id, "runs": [
            {"run_id": r.run_id, "url": r.url, "domain": r.domain, "status": r.status,
             "overall": r.verdict.overall if r.verdict else None} for r in recs]})

    @app.get("/api/batch/{batch_id}/csv")
    async def batch_csv(batch_id: str) -> Response:
        recs = manager.get_batch(batch_id)
        if recs is None:
            return _error(404, "Batch not found")
        running = sum(1 for r in recs if r.status == "running")
        if running:
            return _error(409, f"{running} of {len(recs)} checks are still running", running=running)
        verdicts = [r.verdict.model_copy(update={"position": i}) for i, r in enumerate(recs) if r.verdict]
        if not verdicts:
            return _error(404, "No verdicts in this batch")
        return _download(verdict_file.render_csv(verdicts), "text/csv; charset=utf-8", "batch-verdicts.csv",
                         **{"X-Skipped": str(len(recs) - len(verdicts))})

    @app.get("/api/history")
    async def history() -> JSONResponse:
        return JSONResponse(manager.history())

    @app.get("/")
    @app.get("/run/{run_id}")
    @app.get("/batch/{batch_id}")
    async def spa(run_id: str = "", batch_id: str = "") -> Response:
        return _index_response()

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
