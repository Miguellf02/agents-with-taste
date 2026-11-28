from __future__ import annotations

import asyncio
import csv
import io
import re

from taste import pipeline
from taste.contracts import ProductInput
from taste.output import verdict_file


def _inputs(*urls: str) -> list[ProductInput]:
    return [ProductInput(id=str(i + 1), position=i, url=u) for i, u in enumerate(urls)]


async def test_mock_run_writes_csv_and_json(settings, tmp_path):
    out = tmp_path / "out" / "verdicts.csv"
    verdicts = await pipeline.run_products(_inputs("https://a.example/", "https://a.example/", "https://b.example/"),
                                           settings, out_csv=out)
    assert [v.position for v in verdicts] == [0, 1, 2]
    v = verdicts[0]
    assert v.mode == "mock" and v.overall == "Yellow"
    # el flag rojo del homónimo (evidencia no verificada) cae en la comprobación de integridad
    assert v.flags_red == []
    assert v.flags_green and all(re.search(r" \[https?://[^\]]+\]$", f) for f in v.flags_green + v.flags_yellow)
    rows = list(csv.reader(io.StringIO(out.read_text(encoding="utf-8"), newline="")))
    assert len(rows) == 4 and rows[1][1] == "https://a.example/"
    assert verdict_file.read_json(out.with_suffix(".json"))[2].url == "https://b.example/"


async def test_product_crash_gives_fallback_row(settings, monkeypatch):
    real = pipeline.process_product

    async def boom(product, runtime, s, progress=pipeline._noop):
        if product.position == 1:
            raise RuntimeError("kaputt")
        return await real(product, runtime, s, progress)

    monkeypatch.setattr(pipeline, "process_product", boom)
    verdicts = await pipeline.run_products(_inputs("https://a.example/", "https://dead.example/"), settings)
    assert not verdicts[0].failed
    dead = verdicts[1]
    assert dead.failed and dead.overall == "Yellow" and dead.url == "https://dead.example/"
    assert "kaputt" in "\n".join(dead.trace)


async def test_product_timeout_gives_fallback_row(settings, monkeypatch):
    async def slow(product, runtime, s, progress=pipeline._noop):
        await asyncio.sleep(5)

    monkeypatch.setattr(pipeline, "process_product", slow)
    fast = settings.model_copy(update={"soft_budget_s": 0.05, "hard_extra_s": 0.05})
    verdicts = await pipeline.run_products(_inputs("https://slow.example/"), fast)
    assert verdicts[0].failed and "timeout" in verdicts[0].trace[1]


async def test_collector_crash_becomes_error_check(settings, ctx):
    async def broken(c, store, s):
        raise ZeroDivisionError

    from taste.http import PageStore, Runtime

    rt = Runtime(settings)
    name, result, note = await pipeline._run_collector("x", broken, ctx, PageStore(rt, []), settings)
    await rt.aclose()
    assert note == "crash:ZeroDivisionError" and result.checks[0].status == "error" and not result.evidence


def test_pack_lists_only_verified_and_checks():
    from taste import mocks

    res = mocks.collector_result()
    ctx = mocks.context(ProductInput(id="1", position=0, url="https://ledgerly.example/"))
    pack = pipeline.build_pack(ctx, res.evidence, res.checks)
    assert "[site-1]" in pack and "[tavily-3]" not in pack
    assert "checks not possible (error)" in pack and "robots" in pack
    assert "checked, nothing found (not_found)" in pack


def test_render_flag_two_urls_and_semicolon():
    from taste import mocks
    from taste.contracts import Flag

    by_id = {e.id: e for e in mocks.collector_result().evidence}
    text = pipeline.render_flag(Flag(text="Old; but alive", severity="green", evidence_ids=["domain-1", "wayback-1"]), by_id)
    assert text == ("Old, but alive [https://rdap.org/domain/ledgerly.example] "
                    "[https://web.archive.org/web/20140405000000/https://ledgerly.example/]")


async def test_judge_failure_uses_fallback(settings, ctx, monkeypatch):
    from taste import mocks
    from taste.http import PageStore, Runtime
    from taste.judge import llm

    async def no_judge(*a, **k):
        return None, ["Judge: failed (test)"]

    monkeypatch.setattr(llm, "judge", no_judge)
    rt = Runtime(settings)
    res = mocks.collector_result()
    out = await pipeline._judge_and_combine(rt, PageStore(rt, []), ctx, res.evidence, res.checks, settings,
                                            ctx.input, 0.0, lambda m: None, mock=False)
    await rt.aclose()
    judged, overall, flags, guards, trace, reasoning = out
    assert judged is None and overall == "Yellow" and guards == ["fallback"] and flags


async def test_leave_one_out_only_excludes_when_enabled_and_defaults(live_settings, ctx, monkeypatch):
    from taste import mocks
    from taste.http import PageStore, Runtime
    from taste.judge import llm

    assert live_settings.collector_timeout_s == 90.0
    assert live_settings.tavily_concurrency == 6
    assert live_settings.leave_one_out is False

    seen: list[str | None] = []

    async def spy_judge(runtime, c, pack, s, exclude_id=None):
        seen.append(exclude_id)
        return mocks.judge_output(), ["Judge: spy"]

    monkeypatch.setattr(llm, "judge", spy_judge)
    monkeypatch.setattr(pipeline.verify, "support_check", lambda *a, **k: asyncio.sleep(0, result=(a[1], [])))
    res = mocks.collector_result()
    p = ProductInput(id="6", position=0, url="https://ledgerly.example/")
    rt = Runtime(live_settings)
    try:
        await pipeline._judge_and_combine(rt, PageStore(rt, []), ctx, res.evidence, res.checks, live_settings,
                                          p, -1e9, lambda m: None, mock=False)  # presupuesto agotado: sin re-juicio
        eval_s = live_settings.model_copy(update={"leave_one_out": True})
        await pipeline._judge_and_combine(rt, PageStore(rt, []), ctx, res.evidence, res.checks, eval_s,
                                          p, -1e9, lambda m: None, mock=False)  # presupuesto agotado: sin re-juicio
    finally:
        await rt.aclose()
    assert seen == [None, "6"]


async def test_session_mode_runs_support_check_and_rejudges_with_fingerprint(live_settings, ctx, tmp_path, monkeypatch):
    from taste import mocks
    from taste.contracts import Flag, JudgeOutput
    from taste.http import PageStore, Runtime
    from taste.judge import llm

    # 1. En modo sesión, support_check sin respuesta deja petición pendiente y pausa con SessionPending.
    session_dir = tmp_path / "sess"
    session_s = live_settings.model_copy(update={"session_judge_dir": session_dir})
    rt = Runtime(session_s)
    res = mocks.collector_result()
    judge_out = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Red", company_label="Green",
        flags=[Flag(text="Verified release.", severity="green", evidence_ids=["site-1"], axis="product", decisive=True)],
        reasoning="r", confidence="high",
    )

    async def spy_judge(runtime, c, pack, s, exclude_id=None):
        return judge_out, ["Judge: session"]

    monkeypatch.setattr(llm, "judge", spy_judge)
    llm.CURRENT_PRODUCT.set(ctx.input.id)
    llm.PENDING.set([])
    try:
        try:
            await pipeline._judge_and_combine(
                rt, PageStore(rt, []), ctx, res.evidence, res.checks, session_s, ctx.input, 0.0, lambda m: None, mock=False
            )
            raise AssertionError("debió pausarse en support_check")
        except llm.SessionPending as exc:
            assert "support_check" in str(exc)
        reqs = list((session_dir / "llm" / ctx.input.id).glob("*.request.json"))
        assert len(reqs) == 1
    finally:
        await rt.aclose()


async def test_green_drops_to_yellow_when_only_liveness_is_other_product(live_settings, ctx, monkeypatch):
    from taste.contracts import Evidence, Flag, JudgeOutput
    from taste.http import PageStore, Runtime
    from taste.judge import llm
    from taste.verify import SupportCheck, SupportCheckOutput

    ev_other = Evidence(
        id="t-1", collector="tavily", category="liveness", subject="product", signal="release_activity",
        value="v9", polarity="+", severity_hint="info", url="https://news.example/other",
        quote="OtherApp v9 released in October 2026", as_of="2026-10-10", retrieved_at="2026-11-27T00:00:00Z",
        method="mini_model", verified=True,
    )
    ev_acct = Evidence(
        id="site-1", collector="site", category="ownership", subject="company", signal="legal_entity",
        value="Ledgerly GmbH", polarity="+", severity_hint="info", url="https://ledgerly.example/impressum",
        quote="Ledgerly GmbH, Berlin", retrieved_at="2026-11-27T00:00:00Z", method="deterministic", verified=True,
    )
    judged = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Green", company_label="Green",
        flags=[
            Flag(text="Product released v9 in October 2026.", severity="green", evidence_ids=["t-1"],
                 axis="product", decisive=True, claim_kind="liveness"),
            Flag(text="Imprint names Ledgerly GmbH.", severity="green", evidence_ids=["site-1"],
                 axis="company", decisive=True, claim_kind="accountability"),
        ],
        reasoning="Recent release (t-1) and imprint (site-1). Therefore Green.", confidence="high",
    )
    judge_calls = 0

    async def fake_judge(runtime, c, pack, s, exclude_id=None):
        nonlocal judge_calls
        judge_calls += 1
        return judged, [f"Judge: call {judge_calls}"]

    async def fake_structured(runtime, **kwargs):
        return SupportCheckOutput(checks=[
            SupportCheck(flag_index=0, verdict="unsupported"),  # era de otro producto
            SupportCheck(flag_index=1, verdict="supported", sustains_color=True),
        ])

    monkeypatch.setattr(llm, "judge", fake_judge)
    monkeypatch.setattr(llm, "call_structured", fake_structured)
    import time

    rt = Runtime(live_settings)
    store = PageStore(rt, ["ledgerly.example"])
    store.register_text(ev_other.url, ev_other.quote)
    try:
        _j, overall, flags, guards, trace, _r = await pipeline._judge_and_combine(
            rt, store, ctx, [ev_other, ev_acct], [], live_settings, ctx.input, time.perf_counter(), lambda m: None, mock=False
        )
    finally:
        await rt.aclose()
    assert judge_calls == 2  # re-evaluó una vez tras caer el único motivo de actividad
    assert overall == "Yellow"
    assert [f.evidence_ids for f in flags] == [["site-1"]]
    assert any("product liveness/operation" in g for g in guards)
    assert any("Unresolved Green checks: product liveness/operation" in t for t in trace)


async def test_yellow_returns_to_green_when_risk_consequence_loses_support(live_settings, ctx, monkeypatch):
    from taste.contracts import Evidence, Flag, JudgeOutput
    from taste.http import PageStore, Runtime
    from taste.judge import llm
    from taste.verify import SupportCheck, SupportCheckOutput

    ev_live = Evidence(
        id="site-1", collector="site", category="liveness", subject="product", signal="latest_dated_entry",
        value="2026-09-30", polarity="+", severity_hint="info", url="https://ledgerly.example/changelog",
        quote="Version 4.12.0 - 2026-09-30", as_of="2026-09-30", retrieved_at="2026-11-27T00:00:00Z",
        method="deterministic", verified=True,
    )
    ev_acct = Evidence(
        id="site-2", collector="site", category="ownership", subject="company", signal="legal_entity",
        value="Ledgerly GmbH", polarity="+", severity_hint="info", url="https://ledgerly.example/impressum",
        quote="Ledgerly GmbH, Berlin", retrieved_at="2026-11-27T00:00:00Z", method="deterministic", verified=True,
    )
    ev_acq = Evidence(
        id="tavily-1", collector="tavily", category="ownership", subject="company", signal="acquisition",
        value="BetaCorp announced acquisition", polarity="neutral", severity_hint="info",
        url="https://press.example/acq", quote="BetaCorp announced an agreement to acquire Ledgerly GmbH.",
        as_of="2024-03-10", retrieved_at="2026-11-27T00:00:00Z", method="mini_model", verified=True,
    )
    judged = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Yellow", company_label="Green",
        flags=[
            Flag(text="Changelog updated 2026-09-30.", severity="green", evidence_ids=["site-1"],
                 axis="product", decisive=True, claim_kind="liveness"),
            Flag(text="Imprint names Ledgerly GmbH.", severity="green", evidence_ids=["site-2"],
                 axis="company", decisive=True, claim_kind="accountability"),
            Flag(text="BetaCorp acquired Ledgerly and withdrew support for active plans.", severity="yellow",
                 evidence_ids=["tavily-1"], axis="product", decisive=True, claim_kind="risk"),
        ],
        reasoning="Active changelog (site-1) and imprint (site-2), but support ended after acquisition (tavily-1). Therefore Yellow.",
        confidence="medium",
    )
    calls = 0

    async def fake_judge(runtime, c, pack, s, exclude_id=None):
        nonlocal calls
        calls += 1
        # Si el re-juez falla o mantiene el mismo veredicto sin riesgo soportado, combine.py decide Green.
        return (judged, ["Judge: initial"]) if calls == 1 else (None, ["Judge: failed"])

    async def fake_structured(runtime, **kwargs):
        return SupportCheckOutput(checks=[
            SupportCheck(flag_index=0, verdict="supported", sustains_color=True),
            SupportCheck(flag_index=1, verdict="supported", sustains_color=True),
            SupportCheck(
                flag_index=2, verdict="partial",
                rewritten_text="BetaCorp announced an agreement to acquire Ledgerly GmbH.",
                sustains_color=False,
            ),
        ])

    monkeypatch.setattr(llm, "judge", fake_judge)
    monkeypatch.setattr(llm, "call_structured", fake_structured)
    import time

    rt = Runtime(live_settings)
    store = PageStore(rt, ["ledgerly.example"])
    store.register_text(ev_acq.url, ev_acq.quote)
    try:
        _j, overall, flags, guards, _trace, _r = await pipeline._judge_and_combine(
            rt, store, ctx, [ev_live, ev_acct, ev_acq], [], live_settings, ctx.input, time.perf_counter(), lambda m: None, mock=False
        )
    finally:
        await rt.aclose()
    assert calls == 2
    assert overall == "Green"
    assert any("G6" in g for g in guards)
    acq_flag = next(f for f in flags if f.evidence_ids == ["tavily-1"])
    assert acq_flag.text == "BetaCorp announced an agreement to acquire Ledgerly GmbH." and acq_flag.decisive is False


def test_traction_contradiction_flag_requires_both_figure_ids():
    from taste import validate
    from taste.contracts import Evidence, Flag, JudgeOutput

    ev1 = Evidence(
        id="site-1", collector="site", category="claims", subject="product", signal="traction_contradiction",
        value=10000, polarity="-", severity_hint="red", url="https://ledgerly.example/",
        quote="In 2026 we serve 10,000 paying customers", as_of="2026", retrieved_at="2026-11-27T00:00:00Z",
        method="deterministic", verified=True, note="metric=paying_customers; scope=product; period=2026; incompatible_with=site-2",
    )
    ev2 = Evidence(
        id="site-2", collector="site", category="claims", subject="product", signal="traction_contradiction",
        value=2000, polarity="-", severity_hint="red", url="https://ledgerly.example/about",
        quote="As of 2026 we serve 2,000 paying customers", as_of="2026", retrieved_at="2026-11-27T00:00:00Z",
        method="deterministic", verified=True, note="metric=paying_customers; scope=product; period=2026; incompatible_with=site-1",
    )
    out = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Red", company_label="Green",
        flags=[
            Flag(text="Single-citation contradiction must be dropped.", severity="red", evidence_ids=["site-1"]),
            Flag(text="Comparable 2026 paying customer counts conflict: 10,000 vs 2,000.", severity="red",
                 evidence_ids=["site-1", "site-2"]),
        ],
        reasoning="r", confidence="high",
    )
    kept, trace = validate.check_integrity(out, [ev1, ev2], lambda _u: True)
    assert len(kept) == 1 and kept[0].evidence_ids == ["site-1", "site-2"]
    assert any("both figure ids" in line for line in trace)
    rendered = pipeline.render_flag(kept[0], {"site-1": ev1, "site-2": ev2})
    assert "[https://ledgerly.example/] [https://ledgerly.example/about]" in rendered
