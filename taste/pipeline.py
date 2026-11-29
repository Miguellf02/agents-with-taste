"""Orquestación por producto: fetch → identify → colectores en paralelo → follow-up → paquete de evidencia →
juez → integridad + support check → combine → Verdict.

Un colector que falla o se pasa de tiempo queda como `Check(status="error")` y se sigue. Un producto que falla
o supera el tope duro produce una fila de respaldo (`failed=True`) y nunca tumba la ejecución. Los productos
corren en paralelo (semáforo) y las salidas se reescriben, en orden de entrada, tras cada producto terminado.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from taste import combine, events, fetch, identify, mocks, validate, verify
from taste.config import Settings, now_iso
from taste.contracts import (
    Check,
    CollectorResult,
    Evidence,
    Flag,
    JudgeOutput,
    ProductContext,
    ProductInput,
    Verdict,
)
from taste.evidence import claims, commercial, followup, tavily
from taste.http import PageStore, Runtime, host_of, registrable_domain
from taste.judge import llm
from taste.output import verdict_file
from taste.signals import advisories, domain, github, site, wayback, wikidata

log = logging.getLogger(__name__)

Progress = Callable[[str, str], None]  # (dominio, mensaje)
Collector = Callable[[ProductContext, PageStore, Settings], Awaitable[CollectorResult]]

COLLECTORS: dict[str, Collector] = {
    site.NAME: site.collect,
    domain.NAME: domain.collect,
    wayback.NAME: wayback.collect,
    github.NAME: github.collect,
    advisories.NAME: advisories.collect,
    wikidata.NAME: wikidata.collect,
    tavily.NAME: tavily.collect,
    claims.NAME: claims.collect,
    commercial.NAME: commercial.collect,
}
PACK_MAX_LINES = 120


def _noop(_domain: str, _msg: str) -> None:
    return None


def _label(product: ProductInput) -> str:
    return host_of(product.url) or product.url


def _subject_for(name: str) -> str:
    return "company" if name in ("domain", "wikidata") else "product"


async def _run_collector(
    name: str, fn: Collector, ctx: ProductContext, store: PageStore, settings: Settings
) -> tuple[str, CollectorResult, str | None]:
    try:
        result = await asyncio.wait_for(fn(ctx, store, settings), timeout=settings.collector_timeout_s)
        events.emit_result(result)
        return name, result, None
    except TimeoutError:
        note = "timeout"
    except tavily.SearchUnavailable as exc:
        note = exc.note
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        note = f"{type(exc).__name__}"
    except Exception as exc:  # noqa: BLE001 - un colector roto no puede tumbar el producto
        log.exception("colector %s roto", name)
        note = f"crash:{type(exc).__name__}"
    check = Check(collector=name, signal="collector", subject=_subject_for(name), status="error",  # type: ignore[arg-type]
                  scope=f"{name} collector", note=note)
    return name, CollectorResult(checks=[check]), note


def _summary(name: str, result: CollectorResult) -> str:
    verified = [e for e in result.evidence if e.verified]
    errors = [c.note or "error" for c in result.checks if c.status == "error"]
    if verified:
        top = verified[0]
        return f"{name}: {len(verified)} verified ({top.signal}={str(top.value)[:40]}) ✓"
    if errors and not result.evidence:
        return f"{name}: ✗ {errors[0]}"
    return f"{name}: nothing found"


def _dedupe_ids(evidence: list[Evidence]) -> list[Evidence]:
    seen: Counter[str] = Counter()
    out: list[Evidence] = []
    for ev in evidence:
        seen[ev.id] += 1
        out.append(ev if seen[ev.id] == 1 else ev.model_copy(update={"id": f"{ev.id}-{seen[ev.id]}"}))
    return out


def build_pack(ctx: ProductContext, evidence: list[Evidence], checks: list[Check]) -> str:
    """Paquete compacto para el juez: solo evidencia verificada + checks not_found/error en una línea."""
    verified = [e for e in evidence if e.verified]
    if len(verified) > PACK_MAX_LINES:
        weak = [e for e in verified if e.severity_hint == "info" and e.polarity == "neutral"]
        drop = {e.id for e in weak[: len(verified) - PACK_MAX_LINES]}
        verified = [e for e in verified if e.id not in drop][:PACK_MAX_LINES]
    lines: list[str] = []
    by_cat: dict[str, list[Evidence]] = {}
    for ev in verified:
        by_cat.setdefault(ev.category, []).append(ev)
    for cat, items in by_cat.items():
        lines.append(f"## {cat}")
        for ev in items:
            quote = " ".join(ev.quote.split())[:300].replace('"', "'")
            value = json.dumps(ev.value, ensure_ascii=False) if not isinstance(ev.value, str) else f'"{ev.value[:400]}"'
            note = f" {{{' '.join(ev.note.split())[:120]}}}" if ev.note else ""
            lines.append(
                f"[{ev.id}] ({ev.category}, {ev.subject}, {ev.polarity}, {ev.severity_hint}, {ev.as_of or 'n/a'}) "
                f"{ev.signal}={value} — \"{quote}\" <{host_of(ev.url)}>{note}"
            )
    errors = [c for c in checks if c.status == "error"]
    absent = [c for c in checks if c.status == "not_found"]
    if errors:
        lines.append("## checks not possible (error)")
        lines += sorted({f"- {c.collector} {c.signal}: {c.note or 'error'} ({c.scope[:80]})" for c in errors})
    if absent:
        lines.append("## checked, nothing found (not_found)")
        lines += sorted({f"- {c.collector} {c.signal} ({c.scope[:100]})" for c in absent})
    if not verified:
        lines.append("(no verified evidence)")
    return "\n".join(lines)


def render_flag(flag: Flag, by_id: dict[str, Evidence]) -> str:
    urls: list[str] = []
    for ev_id in flag.evidence_ids:
        url = by_id[ev_id].url
        if url not in urls:
            urls.append(url)
        if len(urls) == 2:
            break
    text = " ".join(flag.text.replace(";", ",").split())
    return text + "".join(f" [{u}]" for u in urls)


def _evidence_flags(evidence: list[Evidence]) -> list[Flag]:
    """Flags deterministas (para el veredicto de respaldo) a partir de la evidencia verificada."""
    flags: list[Flag] = []
    contra = [e for e in evidence if e.verified and e.signal == "traction_contradiction"]
    if len(contra) >= 2:
        a, b = contra[0], contra[1]
        flags.append(Flag(
            text=f"Comparable traction claims contradict each other ({a.value} vs {b.value}).",
            severity="red",
            evidence_ids=[a.id, b.id],
        ))
    for ev in evidence:
        if not ev.verified or ev.signal == "traction_contradiction":
            continue
        if ev.severity_hint == "red" and ev.polarity == "-":
            sev = "red"
        elif ev.severity_hint in ("yellow", "red") and ev.polarity == "-":
            sev = "yellow"
        elif ev.polarity == "+":
            sev = "green"
        else:
            continue
        quote = " ".join(ev.quote.split())[:160]
        flags.append(Flag(text=f"{ev.signal.replace('_', ' ').capitalize()}: \"{quote}\".", severity=sev, evidence_ids=[ev.id]))  # type: ignore[arg-type]
    return flags[:15]


def _names(ctx: ProductContext | None, product: ProductInput, judge: JudgeOutput | None) -> tuple[str, str]:
    if judge is not None:
        return judge.product, judge.vendor
    if ctx is not None:
        prod = f"{ctx.product_name} ({ctx.product_description})" if ctx.product_description else ctx.product_name
        vend = f"{ctx.vendor_name} ({ctx.parent_company})" if ctx.parent_company else ctx.vendor_name
        return prod, vend
    host = registrable_domain(product.url) or product.url
    return product.hint_product or host, product.hint_vendor or host


def _assemble(
    product: ProductInput, *, mode: str, ctx: ProductContext | None, judge: JudgeOutput | None, overall: str,
    flags: list[Flag], evidence: list[Evidence], checks: list[Check], guardrails: list[str], trace: list[str],
    reasoning: str, started: float, failed: bool = False,
) -> Verdict:
    by_id = {e.id: e for e in evidence}
    rendered: dict[str, list[str]] = {"green": [], "yellow": [], "red": []}
    for flag in flags:
        rendered[flag.severity].append(render_flag(flag, by_id))
    prod, vend = _names(ctx, product, judge)
    runtime_s = round(time.perf_counter() - started, 1)
    head = f"Agent trace ({now_iso()}, {mode}, runtime {runtime_s:.0f} s)"
    return Verdict(
        id=product.id, position=product.position, url=product.url, mode=mode,  # type: ignore[arg-type]
        hint_product=product.hint_product, hint_vendor=product.hint_vendor,
        context=ctx, judge=judge, product=prod, vendor=vend, overall=overall,  # type: ignore[arg-type]
        flags_green=rendered["green"], flags_yellow=rendered["yellow"], flags_red=rendered["red"],
        reasoning=reasoning, evidence=evidence, checks=checks, guardrails_applied=guardrails,
        trace=[head, *trace], runtime_s=runtime_s, failed=failed,
    )


async def _judge_and_combine(
    runtime: Runtime, store: PageStore, ctx: ProductContext, evidence: list[Evidence], checks: list[Check],
    settings: Settings, product: ProductInput, started: float, emit: Callable[[str], None], mock: bool,
) -> tuple[JudgeOutput | None, str, list[Flag], list[str], list[str], str]:
    """Devuelve (judge, overall, flags, guardrails, trace, reasoning)."""
    trace: list[str] = []
    reachable = (lambda _url: True) if mock else store.is_reachable
    pack = build_pack(ctx, evidence, checks)
    exclude_id = product.id if settings.leave_one_out else None
    t_judge = events.phase_start("judge")
    if mock:
        judged, jtrace = mocks.judge_output(), ["Judge: mock fixture"]
    else:
        judged, jtrace = await llm.judge(runtime, ctx, pack, settings, exclude_id=exclude_id)
    trace += jtrace
    if judged is not None:
        events.emit("verdict.draft", overall=combine.worst(judged.product_label, judged.company_label))
    events.phase_done("judge", t_judge)
    if judged is None and any("pending" in line for line in jtrace):
        emit("judge: waiting for session answer")
        raise llm.SessionPending("judge")
    if judged is None:
        label, why = combine.fallback_label(evidence)
        flags = _evidence_flags(evidence)
        trace.append(f"Fallback verdict: {label} ({why})")
        emit(f"judge: ✗ failed → fallback {label}")
        reasoning = (
            "The automated judge could not produce a verdict, so this call is based only on deterministic rules "
            f"over the verified evidence: {why}. Therefore {label}."
        )
        return None, label, flags, ["fallback"], trace, reasoning

    t_verify = events.phase_start("verify")
    for attempt in range(2):
        flags, itrace = validate.check_integrity(judged, evidence, reachable)
        trace += itrace
        events.emit_citations(judged.flags, evidence)
        if not mock:
            by_id = {e.id: e for e in evidence}
            flags, strace = await verify.support_check(runtime, flags, by_id, settings, ctx=ctx)
            trace += strace
            if any("pending (session)" in line for line in strace):
                emit("support_check: waiting for session answer")
                raise llm.SessionPending("support_check")
        trace.append(f"Citation check: {len(flags)}/{len(judged.flags)} flags kept")
        can_rejudge = (not mock) and (
            settings.session_judge_dir is not None or (time.perf_counter() - started) < settings.soft_budget_s
        )
        result = combine.combine(
            judged, flags, evidence, can_rejudge=can_rejudge, already_rejudged=attempt > 0, today=settings.today()
        )
        if not result.needs_rejudge:
            break
        dropped = [f.text for f in judged.flags if f.text not in {k.text for k in flags}]
        downgraded = [k.text for k in flags if k.decisive is False]
        changed = dropped + [f"(observation only) {t}" for t in downgraded]
        note = "\n## note from the agent\nYour previous decisive flags below were dropped or downgraded because their " \
               "evidence did not support the claim or consequence. Re-evaluate using only surviving evidence:\n" + \
               "\n".join(f"- {t[:200]}" for t in changed[:10])
        trace.append("G3: re-judging once with surviving evidence")
        emit("judge: re-judging (decisive flags lost) …")
        again, jtrace2 = await llm.judge(runtime, ctx, pack + note, settings, exclude_id=exclude_id)
        trace += jtrace2
        if again is None and any("pending" in line for line in jtrace2):
            emit("judge: waiting for session re-judge answer")
            raise llm.SessionPending("judge_rejudge")
        if again is None:
            result = combine.combine(
                judged, flags, evidence, can_rejudge=False, already_rejudged=True, today=settings.today()
            )
            break
        judged = again
    events.phase_done("verify", t_verify)
    trace += result.warnings
    if result.missing_checks:
        trace.append("Unresolved Green checks: " + ", ".join(result.missing_checks))
    trace.append("Guardrails: " + ("; ".join(result.guardrails) if result.guardrails else "none"))
    emit(f"judge: {result.overall} ({judged.confidence})")
    return judged, result.overall, flags, result.guardrails, trace, judged.reasoning


async def process_product(
    product: ProductInput, runtime: Runtime, settings: Settings, progress: Progress = _noop
) -> Verdict:
    """Procesa un producto entero. Puede lanzar: `run_products` lo envuelve con el tope duro y la fila de respaldo."""
    started = time.perf_counter()
    name = _label(product)

    def emit(msg: str) -> None:
        progress(name, msg)

    if settings.use_mock_tools:
        t_phase = events.phase_start("fetch")
        events.phase_done("fetch", t_phase)
        t_phase = events.phase_start("identify")
        ctx = mocks.context(product)
        events.emit_identity(ctx)
        events.phase_done("identify", t_phase)
        t_phase = events.phase_start("collect")
        result = mocks.collector_result()
        for url in dict.fromkeys(e.url for e in result.evidence):
            sid = events.source_start(url, collector="mock", asking=events.asking_for(url))
            events.source_done(sid, http_status=200, cached=True)
        events.emit_result(result)
        events.phase_done("collect", t_phase)
        trace = ["Collectors: mock fixtures (no network)"]
        judged, overall, flags, guards, jtrace, reasoning = await _judge_and_combine(
            runtime, PageStore(runtime, [product.url]), ctx, result.evidence, result.checks, settings, product,
            started, emit, mock=True,
        )
        emit(f"done in {time.perf_counter() - started:.1f} s (mock)")
        t_phase = events.phase_start("write")
        events.phase_done("write", t_phase)
        return _assemble(product, mode="mock", ctx=ctx, judge=judged, overall=overall, flags=flags,
                         evidence=result.evidence, checks=result.checks, guardrails=guards, trace=trace + jtrace,
                         reasoning=reasoning, started=started)

    session = settings.session_judge_dir is not None
    pending: list[str] = []
    llm.CURRENT_PRODUCT.set(product.id)
    llm.PENDING.set(pending)

    def checkpoint(stage: str) -> None:
        if session and pending:
            emit(f"waiting for {len(pending)} session answers ({stage})")
            raise llm.SessionPending(f"{stage}: {len(pending)} requests")

    store = PageStore(runtime, [product.url])
    trace: list[str] = []
    t_phase = events.phase_start("fetch")
    fetched = await fetch.fetch_product(product, store, settings)
    events.emit_result(CollectorResult(checks=list(fetched.checks)))
    events.phase_done("fetch", t_phase)
    t_phase = events.phase_start("identify")
    blocked = [c.scope for c in store.checks if c.note == "robots"]
    emit(f"fetch: {len(fetched.pages)} pages" + (" (js-rendered fallback)" if fetched.js_rendered else "")
         + (" ✓" if fetched.pages else " ✗"))
    ctx, id_result = await identify.identify(product, fetched, store, settings)
    checkpoint("identify")
    for extra in ctx.extra_domains:
        store.add_vendor_domain(extra)
    if ctx.extra_domains:
        await fetch.fetch_company_pages(ctx, store, settings)
    emit(f"identify: {ctx.product_name} / {ctx.vendor_name} ({ctx.identity_confidence})")
    events.emit_identity(ctx)
    events.emit_result(id_result)
    events.phase_done("identify", t_phase)
    t_phase = events.phase_start("collect")

    runs = await asyncio.gather(*(_run_collector(n, fn, ctx, store, settings) for n, fn in COLLECTORS.items()))
    evidence: list[Evidence] = list(id_result.evidence)
    checks: list[Check] = list(fetched.checks) + list(id_result.checks)
    summaries: list[str] = []
    for cname, result, err in runs:
        evidence += result.evidence
        checks += result.checks
        emit(_summary(cname, result))
        summaries.append(f"{cname} {'error (' + err + ')' if err else 'ok'} ({sum(e.verified for e in result.evidence)} verified)")

    checkpoint("collect")
    follow_line = "Follow-up round: skipped (budget)"
    if session or time.perf_counter() - started < settings.soft_budget_s:
        try:
            fres, triggers = await asyncio.wait_for(
                followup.run_followup(ctx, evidence, checks, store, settings), timeout=settings.collector_timeout_s
            )
            evidence += fres.evidence
            checks += fres.checks
            events.emit_result(fres)
            follow_line = (f"Follow-up round: yes (trigger: {', '.join(triggers)}) - "
                           f"{sum(e.verified for e in fres.evidence)} verified") if triggers else "Follow-up round: no"
            if triggers:
                emit(f"follow-up: {', '.join(triggers)}")
        except llm.SessionPending:
            raise
        except Exception as exc:  # noqa: BLE001 - el follow-up es opcional
            log.warning("follow-up falló: %s", type(exc).__name__)
            follow_line = f"Follow-up round: error ({type(exc).__name__})"

    checkpoint("follow-up")
    events.emit_result(CollectorResult(checks=[c for c in store.checks if c.note in ("robots", "timeout", "js_rendered")]))
    events.phase_done("collect", t_phase)
    checks += store.checks
    evidence = tavily.dedupe_ownership(_dedupe_ids(evidence), ctx)
    searched = [e for e in evidence if e.method == "mini_model"]
    discarded = Counter(e.note or "unverified" for e in searched if not e.verified)
    emit(f"search: {sum(e.verified for e in searched)}/{len(searched)} findings verified")
    trace += [
        f"Pages fetched {len(store.vendor_pages())} (robots-blocked: {len(blocked)}; js-rendered: {fetched.js_rendered})",
        "Collectors: " + "; ".join(summaries),
        f"Search: {len(store.queries_done)} queries, {len(searched)} findings extracted, "
        f"{sum(e.verified for e in searched)} verified, discarded: {dict(discarded) or 0}",
        follow_line,
    ]
    judged, overall, flags, guards, jtrace, reasoning = await _judge_and_combine(
        runtime, store, ctx, evidence, checks, settings, product, started, emit, mock=False
    )
    errors = sorted({f"{c.collector} {c.note}" for c in checks if c.status == "error"})
    trace += jtrace + [f"Errors: {', '.join(errors)[:600] if errors else 'none'}"]
    emit(f"done in {time.perf_counter() - started:.0f} s")
    t_phase = events.phase_start("write")
    events.phase_done("write", t_phase)
    return _assemble(product, mode="live", ctx=ctx, judge=judged, overall=overall, flags=flags, evidence=evidence,
                     checks=checks, guardrails=guards, trace=trace, reasoning=reasoning, started=started)


def failed_verdict(product: ProductInput, error: str, started: float, mode: str) -> Verdict:
    host = registrable_domain(product.url) or product.url
    reasoning = (
        f"The automated review of {product.hint_product or host} could not complete ({error}). "
        "No verified evidence supports a Green or Red call. A buyer should re-run or review manually. Therefore Yellow."
    )
    return _assemble(product, mode=mode, ctx=None, judge=None, overall="Yellow", flags=[], evidence=[], checks=[],
                     guardrails=["fallback: product failed"], trace=[f"FAILED: {error}"], reasoning=reasoning,
                     started=started, failed=True)


async def run_products(
    inputs: list[ProductInput], settings: Settings, *, out_csv: Path | None = None, progress: Progress = _noop,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[Verdict]:
    """Corre todos los productos en paralelo y devuelve los veredictos en orden de entrada."""
    runtime = Runtime(settings, transport=transport)
    sem = asyncio.Semaphore(settings.max_concurrency)
    done: dict[int, Verdict] = {}
    write_lock = asyncio.Lock()
    mode = "mock" if settings.use_mock_tools else "live"

    async def one(product: ProductInput) -> None:
        async with sem:
            started = time.perf_counter()
            try:
                verdict = await asyncio.wait_for(process_product(product, runtime, settings, progress),
                                                 timeout=settings.hard_cap_s)
            except TimeoutError:
                progress(_label(product), f"✗ hard cap {settings.hard_cap_s:.0f} s → fallback row")
                verdict = failed_verdict(product, f"timeout after {settings.hard_cap_s:.0f} s", started, mode)
            except Exception as exc:  # noqa: BLE001 - un producto roto no tumba la ejecución
                log.exception("producto %s falló", product.url)
                progress(_label(product), f"✗ {type(exc).__name__} → fallback row")
                verdict = failed_verdict(product, f"{type(exc).__name__}: {str(exc)[:200]}", started, mode)
            done[product.position] = verdict
            if out_csv is not None:
                async with write_lock:
                    verdict_file.write_outputs(list(done.values()), out_csv)

    try:
        await asyncio.gather(*(one(p) for p in inputs))
    finally:
        await runtime.aclose()
    verdicts = [done[p.position] for p in inputs]
    if out_csv is not None:
        verdict_file.write_outputs(verdicts, out_csv)
    return verdicts
