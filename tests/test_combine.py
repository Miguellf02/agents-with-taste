from __future__ import annotations

from datetime import date

from taste import combine, validate
from taste.contracts import Evidence, Flag, JudgeOutput

TODAY = date(2026, 11, 27)


def ev(i: str, *, cat="risk", sev="red", verified=True, signal="regulator_action", method="deterministic",
       url="https://reg.example/x", polarity="-", subject="company", as_of=None) -> Evidence:
    return Evidence(id=i, collector="t", category=cat, subject=subject, signal=signal, value=None, polarity=polarity,
                    severity_hint=sev, url=url, quote="q", as_of=as_of, retrieved_at="2026-11-27T00:00:00Z",
                    method=method, verified=verified)


def judge(p="Red", c="Red", flags=()) -> JudgeOutput:
    return JudgeOutput(product="P", vendor="V", product_label=p, company_label=c, flags=list(flags),
                       reasoning="r", confidence="high")


def test_worst_of_two():
    assert combine.worst("Green", "Yellow") == "Yellow"
    assert combine.worst("Red", "Green") == "Red"


def test_g1_red_needs_non_looks_red_flag():
    looks = ev("site-1", cat="looks")
    j = judge(flags=[Flag(text="ugly", severity="red", evidence_ids=["site-1"])])
    flags, _ = validate.check_integrity(j, [looks], lambda u: True)
    r = combine.combine(j, flags, [looks], can_rejudge=True)
    assert r.overall == "Yellow" and r.guardrails[0].startswith("G1")


def test_red_kept_with_real_red_flag():
    e = ev("t-1")
    j = judge(flags=[Flag(text="fined", severity="red", evidence_ids=["t-1"])])
    flags, _ = validate.check_integrity(j, [e], lambda u: True)
    assert combine.combine(j, flags, [e], can_rejudge=True).overall == "Red"


def test_g3_rejudge_then_downgrade():
    e = ev("t-1")
    j = judge(flags=[Flag(text="fined", severity="red", evidence_ids=["t-1"])])
    r = combine.combine(j, [], [e], can_rejudge=True)
    assert r.needs_rejudge
    r2 = combine.combine(j, [], [e], can_rejudge=True, already_rejudged=True)
    assert r2.overall == "Yellow" and r2.guardrails[0].startswith("G3")


def test_g4_green_needs_green_flag():
    r = combine.combine(judge("Green", "Green"), [], [], can_rejudge=False)
    assert r.overall == "Yellow" and r.guardrails[0].startswith("G4")


def test_g5_warning_only():
    e = ev("t-1", signal="eol_notice")
    live = ev("t-2", cat="liveness", sev="info", signal="latest_dated_entry", polarity="+", subject="product", as_of="2026-09-01")
    acct = ev("t-3", cat="ownership", sev="info", signal="legal_entity", polarity="+", subject="company")
    j = judge("Green", "Green", [
        Flag(text="Recent release.", severity="green", evidence_ids=["t-2"], axis="product", decisive=True, claim_kind="liveness"),
        Flag(text="Accountable legal entity.", severity="green", evidence_ids=["t-3"], axis="company", decisive=True, claim_kind="accountability"),
    ])
    flags, _ = validate.check_integrity(j, [e, live, acct], lambda u: True)
    r = combine.combine(j, flags, [e, live, acct], can_rejudge=False, today=TODAY)
    assert r.overall == "Green" and r.warnings and "G5: warning only" in r.guardrails


def test_green_threshold_requires_both_liveness_and_accountability():
    # Señal complementaria sola (domain_age_years) no basta para Green.
    age = ev("d-1", cat="identity", sev="info", signal="domain_age_years", polarity="+", subject="company")
    acct = ev("s-1", cat="ownership", sev="info", signal="legal_entity", polarity="+", subject="company")
    old_rel = ev("s-2", cat="liveness", sev="info", signal="latest_dated_entry", polarity="+", subject="product", as_of="2025-03-01")
    fresh_rel = ev("s-3", cat="liveness", sev="info", signal="latest_dated_entry", polarity="+", subject="product", as_of="2026-06-01")
    direct_op = ev("s-4", cat="liveness", sev="info", signal="docs_site", polarity="+", subject="product", as_of=None)

    j_generic = judge("Green", "Green", [
        Flag(text="Old domain.", severity="green", evidence_ids=["d-1"], axis="company", decisive=True),
    ])
    r1 = combine.combine(j_generic, j_generic.flags, [age], can_rejudge=False, today=TODAY)
    assert r1.overall == "Yellow" and set(r1.missing_checks) == {"product liveness/operation", "accountable entity"}

    # Mantenimiento fuera de la ventana de 18 meses no pasa la comprobación 1.
    j_stale = judge("Green", "Green", [
        Flag(text="Old release.", severity="green", evidence_ids=["s-2"], axis="product", decisive=True),
        Flag(text="Imprint.", severity="green", evidence_ids=["s-1"], axis="company", decisive=True),
    ])
    r2 = combine.combine(j_stale, j_stale.flags, [old_rel, acct], can_rejudge=False, today=TODAY)
    assert r2.overall == "Yellow" and r2.missing_checks == ["product liveness/operation"]

    # Mantenimiento fechado <= 18 meses + entidad responsable -> Green.
    j_fresh = judge("Green", "Green", [
        Flag(text="Recent release.", severity="green", evidence_ids=["s-3"], axis="product", decisive=True),
        Flag(text="Imprint.", severity="green", evidence_ids=["s-1"], axis="company", decisive=True),
    ])
    assert combine.combine(j_fresh, j_fresh.flags, [fresh_rel, acct], can_rejudge=False, today=TODAY).overall == "Green"

    # Evidencia directa de funcionamiento actual + entidad responsable -> también Green.
    j_direct = judge("Green", "Green", [
        Flag(text="Docs live.", severity="green", evidence_ids=["s-4"], axis="product", decisive=True),
        Flag(text="Imprint.", severity="green", evidence_ids=["s-1"], axis="company", decisive=True),
    ])
    assert combine.combine(j_direct, j_direct.flags, [direct_op, acct], can_rejudge=False, today=TODAY).overall == "Green"


def test_yellow_advisory_caveat_does_not_downgrade_and_lost_risk_can_return_to_green():
    live = ev("s-1", cat="liveness", sev="info", signal="latest_dated_entry", polarity="+", subject="product", as_of="2026-08-01")
    acct = ev("s-2", cat="ownership", sev="info", signal="legal_entity", polarity="+", subject="company")
    acq = ev("t-1", cat="ownership", sev="info", signal="acquisition", polarity="neutral", subject="company", as_of="2023-05-01")

    g_flags = [
        Flag(text="Recent release.", severity="green", evidence_ids=["s-1"], axis="product", decisive=True, claim_kind="liveness"),
        Flag(text="Accountable GmbH.", severity="green", evidence_ids=["s-2"], axis="company", decisive=True, claim_kind="accountability"),
    ]
    # Observación amarilla (decisive=False) no degrada automáticamente.
    caveat = Flag(text="Acquired once in 2023 with active support.", severity="yellow", evidence_ids=["t-1"],
                  axis="company", decisive=False, claim_kind="caveat")
    j_obs = judge("Green", "Yellow", [*g_flags, caveat])
    r_obs = combine.combine(j_obs, j_obs.flags, [live, acct, acq], can_rejudge=False, today=TODAY)
    assert r_obs.overall == "Green" and any("G6" in g for g in r_obs.guardrails)

    # Motivo decisivo de Yellow cae en verificación -> re-juez una vez, luego vuelve a Green si pasan ambos checks.
    risk = Flag(text="Support discontinued after acquisition.", severity="yellow", evidence_ids=["t-1"],
                axis="product", decisive=True, claim_kind="risk")
    j_risk = judge("Yellow", "Green", [*g_flags, risk])
    r_first = combine.combine(j_risk, g_flags, [live, acct, acq], can_rejudge=True, today=TODAY)
    assert r_first.needs_rejudge is True
    r_after = combine.combine(j_risk, [*g_flags, caveat], [live, acct, acq], can_rejudge=True, already_rejudged=True, today=TODAY)
    assert r_after.overall == "Green" and any("G6" in g for g in r_after.guardrails)


def test_minimal_evidence_diff_flips_green_yellow_with_decisive_citation():
    """Paquetes casi idénticos donde cambia una sola pieza de evidencia: verifica color y cita decisiva."""
    base_live = ev("site-1", cat="liveness", sev="info", signal="latest_dated_entry", polarity="+", subject="product",
                   as_of="2026-09-10", url="https://ledgerly.example/changelog")
    base_acct = ev("site-2", cat="ownership", sev="info", signal="legal_entity", polarity="+", subject="company",
                   url="https://ledgerly.example/impressum")
    base_acq = ev("tavily-1", cat="ownership", sev="info", signal="acquisition", polarity="neutral", subject="company",
                  as_of="2024-04-01", url="https://press.example/acq")
    support_cut = ev("tavily-2", cat="risk", sev="yellow", signal="ownership_change", polarity="-", subject="product",
                     as_of="2026-07-01", url="https://press.example/support-removed")

    g_flags = [
        Flag(text="Changelog updated 2026-09-10.", severity="green", evidence_ids=["site-1"], axis="product", decisive=True, claim_kind="liveness"),
        Flag(text="Imprint names Ledgerly GmbH.", severity="green", evidence_ids=["site-2"], axis="company", decisive=True, claim_kind="accountability"),
    ]
    acq_obs = Flag(text="Acquired in 2024; support remains active.", severity="yellow", evidence_ids=["tavily-1"],
                   axis="company", decisive=False, claim_kind="caveat")

    # Caso A: adquisición con soporte activo -> Green.
    j_green = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Green", company_label="Green",
        flags=[*g_flags, acq_obs],
        reasoning="Changelog (site-1) and imprint (site-2) confirm liveness and accountability; acquisition (tavily-1) is context. Therefore Green.",
        confidence="high",
    )
    res_a = combine.combine(j_green, j_green.flags, [base_live, base_acct, base_acq], can_rejudge=False, today=TODAY)
    assert res_a.overall == "Green" and "site-1" in j_green.reasoning and "site-2" in j_green.reasoning

    # Caso B: el mismo paquete + una pieza verificada de retirada de soporte (tavily-2) -> Yellow.
    cut_flag = Flag(text="Active plan support removed after acquisition.", severity="yellow", evidence_ids=["tavily-2"],
                    axis="product", decisive=True, claim_kind="risk")
    j_yellow_risk = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Yellow", company_label="Green",
        flags=[*g_flags, acq_obs, cut_flag],
        reasoning="Despite site-1 and site-2, tavily-2 documents support removal on an active plan after the acquisition. Therefore Yellow.",
        confidence="high",
    )
    res_b = combine.combine(
        j_yellow_risk, j_yellow_risk.flags, [base_live, base_acct, base_acq, support_cut], can_rejudge=False, today=TODAY
    )
    assert res_b.overall == "Yellow" and "tavily-2" in j_yellow_risk.reasoning

    # Caso C: el mismo paquete base pero sin evidencia de mantenimiento/operación (cae site-1) -> Yellow por evidencia insuficiente.
    j_missing = JudgeOutput(
        product="Ledgerly", vendor="Ledgerly GmbH", product_label="Green", company_label="Green",
        flags=[g_flags[1], acq_obs],
        reasoning="Imprint (site-2) is present, but product liveness/operation remained unresolved. Therefore Yellow.",
        confidence="medium",
    )
    res_c = combine.combine(j_missing, j_missing.flags, [base_acct, base_acq], can_rejudge=False, today=TODAY)
    assert res_c.overall == "Yellow" and res_c.missing_checks == ["product liveness/operation"]


def test_integrity_drops_unverified_unknown_and_unreachable():
    good, bad = ev("a-1"), ev("a-2", verified=False)
    far = ev("a-3", method="mini_model", url="https://never.example/")
    j = judge(flags=[
        Flag(text="ok", severity="red", evidence_ids=["a-1", "zz-9"]),
        Flag(text="unverified", severity="red", evidence_ids=["a-2"]),
        Flag(text="unreachable", severity="red", evidence_ids=["a-3"]),
        Flag(text="no ids", severity="yellow", evidence_ids=[]),
    ])
    flags, trace = validate.check_integrity(j, [good, bad, far], lambda u: False)
    assert [f.text for f in flags] == ["ok"] and flags[0].evidence_ids == ["a-1"]
    assert sum("dropped flag" in t for t in trace) == 3


def test_check_ids_are_not_citable():
    j = judge(flags=[Flag(text="robots blocked docs", severity="red", evidence_ids=["fetch-check"])])
    flags, _ = validate.check_integrity(j, [], lambda u: True)
    assert flags == []


def test_fallback_label():
    assert combine.fallback_label([ev("x-1")])[0] == "Red"
    assert combine.fallback_label([ev("x-1", cat="looks", signal="copyright_year")])[0] == "Yellow"
    label, why = combine.fallback_label([])
    assert label == "Yellow" and "Insufficient" in why
