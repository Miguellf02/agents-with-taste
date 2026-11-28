"""Llamadas al LLM con salida estructurada (Anthropic) y el juez.

- `call_structured`: una llamada con esquema Pydantic. Devuelve None si falla tras los reintentos, hay refusal
  o la salida es inválida. Nunca lanza por errores del proveedor.
- `judge`: system = `prompt.md` (P5) + bloque de calibración; user = contexto + pack de evidencia. Salida inválida →
  un reintento con el error de validación → modelo de reintento → None.

No se envían `temperature`, `top_p`, `top_k`, `thinking` ni `tool_choice` (dan 400 en estos modelos). La
profundidad se controla con `output_config={"effort": ...}`. Nunca se loguean las claves.
"""

from __future__ import annotations

import json
import logging
import re
import time
import weakref
from pathlib import Path
from typing import Any, TypeVar

import anthropic
from contextvars import ContextVar
from pydantic import BaseModel, ValidationError
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from taste.cache import key_of
from taste.config import Settings
from taste.contracts import JudgeOutput, ProductContext
from taste.http import Runtime
from taste.judge import calibration

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

PROMPT_PATH = Path(__file__).with_name("prompt.md")
JUDGE_MAX_TOKENS = 16000
_BACKOFF_INITIAL_S = 1.0  # los tests lo ponen a 0
_clients: weakref.WeakKeyDictionary[Runtime, Any] = weakref.WeakKeyDictionary()


# --- cliente ---------------------------------------------------------------------------------------
def _client_for(runtime: Runtime) -> Any | None:
    """Cliente `AsyncAnthropic` perezoso, uno por runtime. None si no hay clave."""
    client = _clients.get(runtime)
    if client is not None:
        return client
    secret = runtime.settings.anthropic_api_key
    key = secret.get_secret_value() if secret is not None else ""
    if not key:
        return None
    client = anthropic.AsyncAnthropic(api_key=key, max_retries=2)
    _clients[runtime] = client
    return client


def _retryable(exc: BaseException) -> bool:
    """Reintentables: límite de tasa, conexión/timeout y 5xx. Nunca otros 4xx."""
    if isinstance(exc, anthropic.RateLimitError | anthropic.APIConnectionError):
        return True
    if isinstance(exc, anthropic.APIStatusError):
        return exc.status_code >= 500
    return False


# --- una petición ----------------------------------------------------------------------------------
async def _request(client: Any, *, model: str, system: str, user: str, schema: type[T], effort: str,
                   max_tokens: int) -> Any:
    """Una petición al API (con `messages.parse`, o `create` + json_schema si el SDK no tiene `parse`)."""
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": user}],
    }
    parse = getattr(client.messages, "parse", None)
    async for attempt in AsyncRetrying(
        retry=retry_if_exception(_retryable), stop=stop_after_attempt(2),
        wait=wait_exponential_jitter(multiplier=_BACKOFF_INITIAL_S, jitter=_BACKOFF_INITIAL_S, max=8), reraise=True,
    ):
        with attempt:
            if parse is not None:
                return await parse(**kwargs, output_format=schema, output_config={"effort": effort})
            return await client.messages.create(
                **kwargs,
                output_config={"format": {"type": "json_schema", "schema": schema.model_json_schema()},
                               "effort": effort},
            )
    raise RuntimeError("tenacity terminó sin resultado")  # pragma: no cover


def _extract(response: Any, schema: type[T]) -> T | None:
    """Salida validada: `parsed_output` si el SDK la trae; si no, texto del primer bloque validado con Pydantic."""
    parsed = getattr(response, "parsed_output", None)
    if isinstance(parsed, schema):
        return parsed
    if parsed is not None:
        return schema.model_validate(parsed)
    text = next((b.text for b in getattr(response, "content", []) or [] if getattr(b, "type", "") == "text"), "")
    if not text:
        return None
    return schema.model_validate_json(text)


def _is_truncated(exc: ValidationError) -> bool:
    """JSON cortado (el SDK valida antes de que podamos mirar `stop_reason`): equivale a max_tokens."""
    return any(err.get("type") == "json_invalid" for err in exc.errors())


def _short(text: str, limit: int = 600) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def _call(runtime: Runtime, *, model: str, system: str, user: str, schema: type[T], effort: str = "low",
                max_tokens: int = 4000) -> tuple[T | None, str | None]:
    """Como `call_structured`, pero devuelve también el motivo del fallo (para reintentar al juez)."""
    key = key_of(model, system, user, schema.model_json_schema(), effort)
    hit = runtime.cache.get("llm", key)
    if hit is not None:
        try:
            return schema.model_validate(hit), None
        except ValidationError:
            log.warning("caché llm inválida para %s: se ignora", schema.__name__)

    if runtime.settings.session_judge_dir is not None:
        return _session_call(runtime.settings.session_judge_dir, key, model, system, user, schema)

    client = _client_for(runtime)
    if client is None:
        log.info("llm: sin ANTHROPIC_API_KEY, no se llama a %s", model)
        return None, "no_api_key"

    error: str | None = None
    tokens = max_tokens
    for round_ in range(2):  # la segunda vuelta solo ocurre por max_tokens, con el doble
        started = time.perf_counter()
        try:
            async with runtime.sem_llm:
                response = await _request(client, model=model, system=system, user=user, schema=schema,
                                          effort=effort, max_tokens=tokens)
        except ValidationError as exc:
            if round_ == 0 and _is_truncated(exc):
                log.info("llm %s: JSON cortado con max_tokens=%d, reintento con el doble", model, tokens)
                tokens *= 2
                error = "max_tokens"
                continue
            error = f"invalid_output: {_short(str(exc))}"
            break
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.APIStatusError) as exc:
            status = getattr(exc, "status_code", None)
            error = f"api_error: {type(exc).__name__}{f' {status}' if status else ''}"
            break
        except anthropic.APIError as exc:
            error = f"api_error: {type(exc).__name__}"
            break
        latency = time.perf_counter() - started
        usage = getattr(response, "usage", None)
        stop = getattr(response, "stop_reason", None)
        log.info("llm %s effort=%s in=%s out=%s stop=%s %.1fs", model, effort,
                 getattr(usage, "input_tokens", "?"), getattr(usage, "output_tokens", "?"), stop, latency)
        if stop == "refusal":
            return None, "refusal"
        if stop == "max_tokens":
            if round_ == 0:
                tokens *= 2
                error = "max_tokens"
                continue
            return None, "max_tokens"
        try:
            result = _extract(response, schema)
        except ValidationError as exc:
            return None, f"invalid_output: {_short(str(exc))}"
        if result is None:
            return None, "empty_output"
        runtime.cache.put("llm", key, result.model_dump(mode="json"))
        return result, None
    log.warning("llm %s falló: %s", model, error)
    return None, error


async def call_structured(runtime: Runtime, *, model: str, system: str, user: str, schema: type[T],
                          effort: str = "low", max_tokens: int = 4000) -> T | None:
    """Llamada con salida estructurada. None si falla tras reintentos, refusal o salida inválida."""
    result, _error = await _call(runtime, model=model, system=system, user=user, schema=schema, effort=effort,
                                 max_tokens=max_tokens)
    return result


# --- juez ------------------------------------------------------------------------------------------
def build_system(settings: Settings, exclude_id: str | None = None) -> str:
    """Prompt del juez (P5) con la fecha y la calibración. `str.replace`: el prompt contiene llaves."""
    template = PROMPT_PATH.read_text(encoding="utf-8")
    return (template.replace("{today}", settings.today_iso())
            .replace("{CALIBRATION_BLOCK}", calibration.build_block(settings, exclude_id)))


def build_user(ctx: ProductContext, pack: str, settings: Settings) -> str:
    """Mensaje de usuario (P5). TODAY va aquí además de en el system para no romper el prefijo cacheable."""
    evidence = pack if "<evidence>" in pack else f"<evidence>\n{pack}\n</evidence>"
    context_json = ctx.model_dump_json(exclude={"input"})
    return (f"TODAY: {settings.today_iso()}\n<context>{context_json}</context>\n{evidence}\n"
            "Return your verdict in the required JSON schema.")


def _with_error(user: str, error: str) -> str:
    return (f"{user}\n\nYour previous answer was rejected: {error}\n"
            "Return a complete, valid answer in the required JSON schema.")


async def judge(runtime: Runtime, ctx: ProductContext, pack: str, settings: Settings,
                exclude_id: str | None = None) -> tuple[JudgeOutput | None, list[str]]:
    """Juez: modelo principal; si la salida es inválida, un reintento con el error; luego el modelo de reintento."""
    if settings.session_judge_dir is not None:
        product_id = ctx.input.id
        cal_exclude = ",".join(_session_batch(settings.session_judge_dir, exclude_id)) if exclude_id is not None else None
        return session_judge(
            settings.session_judge_dir, product_id, build_system(settings, cal_exclude),
            build_user(ctx, pack, settings), url=ctx.input.url,
        )
    system = build_system(settings, exclude_id)
    user = build_user(ctx, pack, settings)

    async def attempt(model: str, prompt: str) -> tuple[JudgeOutput | None, str | None]:
        return await _call(runtime, model=model, system=system, user=prompt, schema=JudgeOutput, effort="high",
                           max_tokens=JUDGE_MAX_TOKENS)

    model = settings.judge_model
    result, error = await attempt(model, user)
    if result is None and error == "no_api_key":
        return None, ["Judge: failed (no_api_key)"]
    if result is None and error and error.startswith(("invalid_output", "empty_output")):
        log.warning("juez: salida inválida con %s, reintento con el error", model)
        result, error = await attempt(model, _with_error(user, error))
    if result is None and settings.judge_retry_model != model:
        log.warning("juez: %s falló (%s), paso a %s", model, error, settings.judge_retry_model)
        model = settings.judge_retry_model
        retry_prompt = _with_error(user, error) if error and error.startswith("invalid_output") else user
        result, error = await attempt(model, retry_prompt)
    if result is None:
        return None, [f"Judge: failed ({_short(error or 'unknown', 160)})"]
    return result, [f"Judge: product {result.product_label}, company {result.company_label} "
                    f"({result.confidence}) [{model}]"]


# --- modo sesión (sin API) ------------------------------------------------------------------------
# Producto en curso y peticiones pendientes de la tarea asyncio actual (las fija el pipeline).
CURRENT_PRODUCT: ContextVar[str | None] = ContextVar("taste_current_product", default=None)
PENDING: ContextVar[list[str] | None] = ContextVar("taste_pending_llm", default=None)


class SessionPending(Exception):
    """El producto espera respuestas del modelo en sesión; la siguiente pasada continúa desde la caché."""


def _session_call(directory: Path, key: str, model: str, system: str, user: str,
                  schema: type[T]) -> tuple[T | None, str | None]:
    """Sin API: lee `llm/<producto>/<key>.response.json`; si no existe, deja la petición y marca pendiente."""
    folder = directory / "llm" / _safe_id(CURRENT_PRODUCT.get() or "unknown")
    folder.mkdir(parents=True, exist_ok=True)
    answer = folder / f"{key}.response.json"
    if answer.exists():
        try:
            return schema.model_validate_json(answer.read_bytes()), None
        except (OSError, ValidationError) as exc:
            log.warning("respuesta de sesión inválida %s: %s", answer.name, _short(str(exc), 200))
            return None, "invalid_output: session"
    (folder / f"{key}.request.json").write_text(json.dumps({
        "request_id": key, "product_id": CURRENT_PRODUCT.get(), "model": model,
        "schema": f"{schema.__module__}:{schema.__qualname__}", "json_schema": schema.model_json_schema(),
        "system": system, "user": user,
    }, ensure_ascii=False), encoding="utf-8")
    pending = PENDING.get()
    if pending is not None:
        pending.append(key)
    return None, "session_pending"


def _session_batch(directory: Path, product_id: str) -> list[str]:
    """Lote del juez en sesión (`batches.json`: lista de listas de ids). La calibración excluye el lote entero
    para que un juez que lleva varios productos no vea la etiqueta experta de ninguno."""
    try:
        batches = json.loads((directory / "batches.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [product_id]
    for batch in batches:
        if product_id in [str(i) for i in batch]:
            return [str(i) for i in batch]
    return [product_id]


def _safe_id(product_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", product_id) or "product"


def request_fingerprint(product_id: str, url: str, system: str, user: str) -> str:
    """Huella determinista de la petición del juez: ID original, URL, system prompt y paquete de evidencia."""
    return key_of(product_id, url, system, user)


def session_judge(
    directory: Path, product_id: str, system: str, user: str, *, url: str = ""
) -> tuple[JudgeOutput | None, list[str]]:
    """Juez en sesión (sin API): vincula petición y respuesta por huella obligatoria (id, url, system, user).

    Si la respuesta no existe o su huella falta/difiere, deja el expediente pendiente y escribe la petición.
    """
    directory.mkdir(parents=True, exist_ok=True)
    fp = request_fingerprint(product_id, url, system, user)
    prefix = f"{_safe_id(product_id)}.{fp[:16]}"
    answer = directory / f"{prefix}.judge.json"
    request = directory / f"{prefix}.request.json"
    payload = {"id": product_id, "url": url, "fingerprint": fp, "system": system, "user": user}
    if not answer.exists():
        request.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return None, [f"Judge: pending (session judge request written: {request.name})"]
    try:
        raw = json.loads(answer.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        request.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return None, [f"Judge: pending (unreadable session answer: {type(exc).__name__}; request written)"]
    if not isinstance(raw, dict) or raw.get("fingerprint") != fp:
        request.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return None, ["Judge: pending (session answer fingerprint missing or mismatched; request written)"]
    body = raw["output"] if isinstance(raw.get("output"), dict) else {k: v for k, v in raw.items() if k != "fingerprint"}
    try:
        result = JudgeOutput.model_validate(body)
    except ValidationError as exc:
        return None, [f"Judge: failed (session output invalid: {_short(str(exc), 160)})"]
    return result, [f"Judge: product {result.product_label}, company {result.company_label} "
                    f"({result.confidence}) [session:{fp[:8]}]"]
