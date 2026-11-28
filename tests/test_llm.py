"""Pruebas de `taste.judge.llm` con un cliente Anthropic falso: sin red ni claves."""

from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx
import pytest
from pydantic import SecretStr, ValidationError

from taste.contracts import ContractModel, JudgeOutput
from taste.http import Runtime
from taste.judge import llm


class Out(ContractModel):
    answer: str


def message(parsed=None, stop="end_turn", text=""):
    return SimpleNamespace(
        stop_reason=stop, parsed_output=parsed, usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        content=[SimpleNamespace(type="text", text=text)] if text else [],
    )


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []

    async def parse(self, **kwargs):
        self.calls.append(kwargs)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class FakeClient:
    def __init__(self, script):
        self.messages = FakeMessages(script)


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch):
    monkeypatch.setattr(llm, "_BACKOFF_INITIAL_S", 0.0)


@pytest.fixture
def keyed(settings):
    return settings.model_copy(update={"anthropic_api_key": SecretStr("test-key")})


@pytest.fixture
async def runtime(keyed):
    rt = Runtime(keyed, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    yield rt
    await rt.aclose()


def install(monkeypatch, runtime, script) -> FakeClient:
    client = FakeClient(script)
    monkeypatch.setitem(llm._clients, runtime, client)
    return client


def invalid_output_error() -> ValidationError:
    try:
        Out.model_validate_json('{"answer": ')
    except ValidationError as exc:
        return exc
    raise AssertionError


def status_error(cls, code):
    request = httpx.Request("POST", "https://api.example/v1/messages")
    return cls("x", response=httpx.Response(code, request=request), body=None)


async def call(runtime, **kw):
    return await llm.call_structured(runtime, model="m", system="sys", user="usr", schema=Out, **kw)


async def test_sin_clave_devuelve_none(settings):
    rt = Runtime(settings)
    try:
        assert await call(rt) is None
    finally:
        await rt.aclose()


async def test_llamada_correcta_forma_y_parametros(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [message(Out(answer="ok"))])
    assert await call(runtime, effort="high", max_tokens=123) == Out(answer="ok")
    sent = client.messages.calls[0]
    assert sent["output_format"] is Out
    assert sent["output_config"] == {"effort": "high"}
    assert sent["max_tokens"] == 123
    assert sent["system"] == [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}]
    assert sent["messages"] == [{"role": "user", "content": "usr"}]
    for forbidden in ("temperature", "top_p", "top_k", "thinking", "tool_choice"):
        assert forbidden not in sent


async def test_refusal_devuelve_none(monkeypatch, runtime):
    install(monkeypatch, runtime, [message(None, stop="refusal")])
    assert await call(runtime) is None


async def test_max_tokens_reintenta_con_el_doble(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [message(None, stop="max_tokens"), message(Out(answer="ok"))])
    assert await call(runtime, max_tokens=100) == Out(answer="ok")
    assert [c["max_tokens"] for c in client.messages.calls] == [100, 200]


async def test_max_tokens_dos_veces_es_none(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [message(None, stop="max_tokens"), message(None, stop="max_tokens")])
    assert await call(runtime, max_tokens=100) is None
    assert len(client.messages.calls) == 2


async def test_json_cortado_se_trata_como_max_tokens(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [invalid_output_error(), message(Out(answer="ok"))])
    assert await call(runtime, max_tokens=50) == Out(answer="ok")
    assert [c["max_tokens"] for c in client.messages.calls] == [50, 100]


async def test_cache_evita_la_segunda_llamada(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [message(Out(answer="ok"))])
    assert await call(runtime) == Out(answer="ok")
    assert await call(runtime) == Out(answer="ok")
    assert len(client.messages.calls) == 1


async def test_fallos_no_se_cachean(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [message(None, stop="refusal"), message(Out(answer="ok"))])
    assert await call(runtime) is None
    assert await call(runtime) == Out(answer="ok")
    assert len(client.messages.calls) == 2


async def test_reintenta_5xx_y_rate_limit(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [status_error(anthropic.InternalServerError, 500), message(Out(answer="ok"))])
    assert await call(runtime) == Out(answer="ok")
    assert len(client.messages.calls) == 2
    other = Runtime(runtime.settings)
    client2 = install(monkeypatch, other, [status_error(anthropic.RateLimitError, 429),
                                           status_error(anthropic.RateLimitError, 429)])
    try:
        assert await llm.call_structured(other, model="m", system="s2", user="u2", schema=Out) is None
        assert len(client2.messages.calls) == 2
    finally:
        await other.aclose()


async def test_4xx_no_se_reintenta(monkeypatch, runtime):
    client = install(monkeypatch, runtime, [status_error(anthropic.BadRequestError, 400)])
    assert await call(runtime) is None
    assert len(client.messages.calls) == 1


async def test_sin_parse_usa_create_con_json_schema(monkeypatch, runtime):
    calls: list[dict] = []

    class OnlyCreate:
        async def create(self, **kwargs):
            calls.append(kwargs)
            return message(None, text='{"answer": "ok"}')

    monkeypatch.setitem(llm._clients, runtime, SimpleNamespace(messages=OnlyCreate()))
    assert await call(runtime) == Out(answer="ok")
    config = calls[0]["output_config"]
    assert config["format"] == {"type": "json_schema", "schema": Out.model_json_schema()}
    assert config["effort"] == "low"


# --- juez ------------------------------------------------------------------------------------------
def judged(**kw) -> JudgeOutput:
    base = dict(product="P (x)", vendor="V", product_label="Green", company_label="Yellow", flags=[],
                reasoning="r", confidence="high")
    return JudgeOutput(**{**base, **kw})


def judge_invalid() -> ValidationError:
    try:
        JudgeOutput.model_validate({"product": "x"})
    except ValidationError as exc:
        return exc
    raise AssertionError


async def test_judge_ok_traza_y_prompts(monkeypatch, runtime, ctx, settings):
    client = install(monkeypatch, runtime, [message(judged())])
    output, trace = await llm.judge(runtime, ctx, "- [site-1] (identity) ...", runtime.settings)
    assert output is not None
    assert trace == ["Judge: product Green, company Yellow (high) [claude-opus-5-5]"]
    sent = client.messages.calls[0]
    system = sent["system"][0]["text"]
    assert "{today}" not in system and "{CALIBRATION_BLOCK}" not in system
    assert "TODAY is 2026-11-27" in system
    assert "Expert example" in system  # calibración sintética (sin archivos)
    user = sent["messages"][0]["content"]
    assert user.startswith("TODAY: 2026-11-27\n<context>")
    assert "<evidence>\n- [site-1]" in user and user.rstrip().endswith("required JSON schema.")
    assert sent["output_config"] == {"effort": "high"} and sent["max_tokens"] == 16000
    assert '"input"' not in user


async def test_judge_salida_invalida_reintenta_con_el_error_y_luego_otro_modelo(monkeypatch, runtime, ctx):
    client = install(monkeypatch, runtime, [judge_invalid(), judge_invalid(), message(judged(company_label="Red"))])
    output, trace = await llm.judge(runtime, ctx, "pack", runtime.settings)
    assert output is not None and output.company_label == "Red"
    models = [c["model"] for c in client.messages.calls]
    assert models == ["claude-opus-5-5", "claude-opus-5-5", "claude-sonnet-5-5"]
    assert "was rejected" in client.messages.calls[1]["messages"][0]["content"]
    assert trace == ["Judge: product Green, company Red (high) [claude-sonnet-5-5]"]


async def test_judge_falla_del_todo_devuelve_none(monkeypatch, runtime, ctx):
    client = install(monkeypatch, runtime, [judge_invalid(), judge_invalid(), judge_invalid()])
    output, trace = await llm.judge(runtime, ctx, "pack", runtime.settings)
    assert output is None
    assert len(client.messages.calls) == 3
    assert trace[0].startswith("Judge: failed (invalid_output")


async def test_judge_refusal_pasa_directo_al_modelo_de_reintento(monkeypatch, runtime, ctx):
    client = install(monkeypatch, runtime, [message(None, stop="refusal"), message(judged())])
    output, _trace = await llm.judge(runtime, ctx, "pack", runtime.settings)
    assert output is not None
    assert [c["model"] for c in client.messages.calls] == ["claude-opus-5-5", "claude-sonnet-5-5"]


async def test_judge_sin_clave(settings, ctx):
    rt = Runtime(settings)
    try:
        output, trace = await llm.judge(rt, ctx, "pack", settings)
    finally:
        await rt.aclose()
    assert output is None and trace == ["Judge: failed (no_api_key)"]


def test_session_judge_binds_answer_to_fingerprint_and_prevents_collisions(tmp_path):
    import json

    from taste.contracts import JudgeOutput
    from taste.judge.llm import request_fingerprint, session_judge

    url = "https://ledgerly.example/"
    out, trace = session_judge(tmp_path, "7", "SYS", "USER", url=url)
    assert out is None and "pending" in trace[0]
    fp = request_fingerprint("7", url, "SYS", "USER")
    req_path = tmp_path / f"7.{fp[:16]}.request.json"
    ans_path = tmp_path / f"7.{fp[:16]}.judge.json"
    assert req_path.exists()
    req_data = json.loads(req_path.read_text(encoding="utf-8"))
    assert req_data["fingerprint"] == fp and req_data["id"] == "7" and req_data["url"] == url

    answer = JudgeOutput(product="P", vendor="V", product_label="Green", company_label="Yellow", flags=[],
                         reasoning="r", confidence="low")

    # Sin huella en la respuesta -> queda pendiente y no se acepta.
    ans_path.write_text(answer.model_dump_json(), encoding="utf-8")
    out, trace = session_judge(tmp_path, "7", "SYS", "USER", url=url)
    assert out is None and "pending" in trace[0] and "fingerprint" in trace[0]

    # Huella incorrecta -> pendiente.
    ans_path.write_text(json.dumps({"fingerprint": "bad-fp", **answer.model_dump(mode="json")}), encoding="utf-8")
    out, trace = session_judge(tmp_path, "7", "SYS", "USER", url=url)
    assert out is None and "pending" in trace[0]

    # Huella exacta -> reanuda correctamente.
    ans_path.write_text(json.dumps({"fingerprint": fp, **answer.model_dump(mode="json")}), encoding="utf-8")
    out, trace = session_judge(tmp_path, "7", "SYS", "USER", url=url)
    assert out == answer and f"[session:{fp[:8]}]" in trace[-1]

    # Cambiar URL, evidencia (user) o prompt del sistema invalida la respuesta anterior.
    for changed in (
        dict(system="SYS", user="USER", url="https://other.example/"),
        dict(system="SYS", user="OTHER PACK", url=url),
        dict(system="OTHER SYS", user="USER", url=url),
    ):
        out, trace = session_judge(tmp_path, "7", **changed)
        assert out is None and "pending" in trace[0]

    # Dos IDs distintos que producen el mismo nombre saneado ("a_1") no colisionan.
    fp_a = request_fingerprint("a/1", url, "SYS", "USER")
    fp_b = request_fingerprint("a:1", url, "SYS", "USER")
    assert fp_a != fp_b
    out_a, _ = session_judge(tmp_path, "a/1", "SYS", "USER", url=url)
    out_b, _ = session_judge(tmp_path, "a:1", "SYS", "USER", url=url)
    assert out_a is None and out_b is None
    (tmp_path / f"a_1.{fp_a[:16]}.judge.json").write_text(
        json.dumps({"fingerprint": fp_a, **answer.model_dump(mode="json")}), encoding="utf-8"
    )
    res_a, _ = session_judge(tmp_path, "a/1", "SYS", "USER", url=url)
    res_b, trace_b = session_judge(tmp_path, "a:1", "SYS", "USER", url=url)
    assert res_a == answer and res_b is None and "pending" in trace_b[0]


def test_judge_prompt_rules_and_synthetic_anchors(settings):
    system = llm.build_system(settings)
    assert "impossible for the company's size" not in system
    assert "BOTH figure evidence IDs" in system
    assert "Single acquisition with active support" in system
    assert "Undated website with verified recent patches" in system
    assert "Two user figures from different metrics" in system
