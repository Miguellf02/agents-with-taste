"""El ÚNICO sitio donde se decide el label final (`overall`). Determinista, sin LLM.

El juez propone un label por eje (producto, empresa) e identifica los motivos decisivos (`decisive=True`) frente a
las observaciones informativas (`decisive=False`). Aquí se decide el color final sobre los motivos decisivos que
sobreviven a la verificación:
- G1: Red exige >= 1 flag rojo decisivo superviviente cuya evidencia no sea toda de categoría "looks"; si no, Yellow.
- G2: un Check con status "error" nunca es evidencia negativa (por construcción: los checks no son citables).
- G3: si un Red, Green o Yellow por riesgo perdió en las comprobaciones los motivos decisivos que lo sostenían, se
  permite una reevaluación; si sigue sin sostenerse, se aplica el respaldo determinista.
- G4: Green exige superar DOS comprobaciones respaldadas por evidencia verificada: (1) producto operativo o mantenido
  (señal de mantenimiento fechada dentro de la ventana de 18 meses o evidencia directa de funcionamiento actual del
  producto) y (2) entidad responsable identificable. Señales complementarias solas (antigüedad del dominio, copyright,
  portada) no bastan para Green.
- G5: Green con evidencia verificada roja de regulador/sanciones/EOL → aviso en la traza (no cambia el label).
- G6: una observación amarilla (`decisive=False`) no degrada automáticamente; si cae el único motivo decisivo de Yellow
  y ambas comprobaciones de Green siguen respaldadas, el resultado puede volver a Green.
Además, el veredicto de respaldo (`fallback_label`) cuando el juez falla.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from taste.contracts import LABEL_ORDER, Evidence, Flag, JudgeOutput, Label

G5_SIGNALS = {"regulator_action", "sanctions_russia", "eol_notice"}
# Evidencia que por sí sola justifica Red en el veredicto de respaldo (regulador, sanciones, EOL del producto, engaño).
FALLBACK_RED_SIGNALS = {
    "regulator_action", "sanctions_russia", "eol_notice", "misleading_social_proof", "borrowed_credibility",
    "traction_contradiction",
}

LIVENESS_MONTHS = 18
# Comprobación 1 de Green (producto operativo o mantenido): mantenimiento fechado (<= 18 meses) o funcionamiento actual.
DATED_MAINTENANCE_SIGNALS = frozenset({
    "latest_dated_entry", "sitemap_latest_lastmod", "release_recent", "release_activity", "github_activity",
})
DIRECT_OPERATION_SIGNALS = frozenset({
    "status_page", "docs_site", "observed_availability", "customer_confirmation", "independent_review",
    "careers_hiring", "pricing_page", "prices_visible",
})
# Comprobación 2 de Green (entidad responsable identificable).
ACCOUNTABILITY_SIGNALS = frozenset({
    "legal_entity", "vat_or_register", "address", "registry_record", "wikidata_official_site", "maintainer_profile",
    "headquarters", "parent_company", "owned_by", "vendor_name", "legal_form", "trust_platform", "trust_center",
    "dpa_subprocessors", "security_txt",
})


def worst(a: str, b: str) -> Label:
    return LABEL_ORDER[max(LABEL_ORDER.index(a), LABEL_ORDER.index(b))]  # type: ignore[return-value]


@dataclass
class CombineResult:
    overall: Label
    guardrails: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing_checks: list[str] = field(default_factory=list)
    needs_rejudge: bool = False


def _months_ago(today: date, months: int) -> date:
    total = today.year * 12 + (today.month - 1) - months
    year, month = divmod(total, 12)
    return date(year, month + 1, min(today.day, 28))


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    raw = raw.strip()
    try:
        if len(raw) >= 10:
            return date.fromisoformat(raw[:10])
        if len(raw) == 7 and raw[4] == "-":
            return date(int(raw[:4]), int(raw[5:7]), 1)
        if len(raw) == 4 and raw.isdigit():
            return date(int(raw), 1, 1)
    except ValueError:
        return None
    return None


def _is_decisive(flag: Flag) -> bool:
    if flag.decisive is not None:
        return flag.decisive
    return flag.claim_kind != "caveat"


def _justified_red(flags: list[Flag], by_id: dict[str, Evidence]) -> bool:
    for flag in flags:
        if flag.severity != "red" or not _is_decisive(flag):
            continue
        cats = {by_id[i].category for i in flag.evidence_ids if i in by_id}
        if cats and cats != {"looks"}:
            return True
    return False


def _justified_yellow_risk(flags: list[Flag], by_id: dict[str, Evidence]) -> bool:
    for flag in flags:
        if flag.severity not in ("yellow", "red") or not _is_decisive(flag):
            continue
        cats = {by_id[i].category for i in flag.evidence_ids if i in by_id}
        if cats and cats != {"looks"}:
            return True
    return False


def _has_green_liveness(flags: list[Flag], by_id: dict[str, Evidence], today: date) -> bool:
    cutoff = _months_ago(today, LIVENESS_MONTHS)
    for flag in flags:
        if flag.severity != "green" or not _is_decisive(flag):
            continue
        for eid in flag.evidence_ids:
            ev = by_id.get(eid)
            if ev is None or not ev.verified or ev.polarity == "-":
                continue
            if ev.signal in DATED_MAINTENANCE_SIGNALS:
                when = _parse_date(ev.as_of)
                if when is not None and when >= cutoff:
                    return True
            elif ev.signal in DIRECT_OPERATION_SIGNALS:
                return True
    return False


def _has_green_accountability(flags: list[Flag], by_id: dict[str, Evidence]) -> bool:
    for flag in flags:
        if flag.severity != "green" or not _is_decisive(flag):
            continue
        for eid in flag.evidence_ids:
            ev = by_id.get(eid)
            if ev is None or not ev.verified or ev.polarity == "-":
                continue
            if ev.signal in ACCOUNTABILITY_SIGNALS:
                return True
    return False


def missing_green_checks(flags: list[Flag], by_id: dict[str, Evidence], today: date) -> list[str]:
    """Comprobaciones obligatorias de Green que no quedaron respaldadas por motivos decisivos supervivientes."""
    missing: list[str] = []
    if not _has_green_liveness(flags, by_id, today):
        missing.append("product liveness/operation")
    if not _has_green_accountability(flags, by_id):
        missing.append("accountable entity")
    return missing


def combine(
    judge: JudgeOutput,
    surviving: list[Flag],
    evidence: list[Evidence],
    *,
    can_rejudge: bool,
    already_rejudged: bool = False,
    today: date | None = None,
) -> CombineResult:
    """Label final a partir de la salida del juez y de los motivos decisivos que sobrevivieron a la verificación."""
    ref_today = today or date.today()
    by_id = {e.id: e for e in evidence}
    base = worst(judge.product_label, judge.company_label)
    result = CombineResult(overall=base)
    original = [f for f in judge.flags if f.evidence_ids]

    if base == "Red" and not _justified_red(surviving, by_id):
        lost = _justified_red(original, by_id)
        if lost and can_rejudge and not already_rejudged:
            result.needs_rejudge = True
            return result
        result.overall = "Yellow"
        result.guardrails.append(
            "G3: Red lost its supporting flags → Yellow" if lost
            else "G1: Red without a verified non-looks red flag → Yellow"
        )
    elif base == "Green":
        missing = missing_green_checks(surviving, by_id, ref_today)
        if missing:
            lost = not missing_green_checks(original, by_id, ref_today)
            if lost and can_rejudge and not already_rejudged:
                result.needs_rejudge = True
                return result
            result.overall = "Yellow"
            result.missing_checks = missing
            why = ", ".join(missing)
            result.guardrails.append(
                f"G3: Green lost required checks ({why}) → Yellow" if lost
                else f"G4: Green missing required checks ({why}) → Yellow"
            )
    elif base == "Yellow":
        orig_risk = _justified_yellow_risk(original, by_id)
        surv_risk = _justified_yellow_risk(surviving, by_id)
        if orig_risk and not surv_risk:
            if can_rejudge and not already_rejudged:
                result.needs_rejudge = True
                return result
            missing = missing_green_checks(surviving, by_id, ref_today)
            if not missing:
                result.overall = "Green"
                result.guardrails.append("G6: Yellow lost its decisive risk flags and both Green checks survive → Green")
            else:
                result.missing_checks = missing
                result.guardrails.append(
                    f"G3: Yellow lost risk flags; missing Green checks ({', '.join(missing)}) → Yellow"
                )
        elif not orig_risk and not surv_risk:
            missing = missing_green_checks(surviving, by_id, ref_today)
            only_advisory = any(f.severity in ("yellow", "red") and f.decisive is False for f in original)
            if only_advisory and not missing:
                result.overall = "Green"
                result.guardrails.append("G6: Advisory yellow observation only and both Green checks survive → Green")
            else:
                result.missing_checks = missing

    if result.overall == "Green":
        for ev in evidence:
            if ev.verified and ev.signal in G5_SIGNALS and ev.severity_hint == "red":
                result.warnings.append(f"WARNING: Green despite red-severity evidence ({ev.id} {ev.signal})")
                result.guardrails.append("G5: warning only")
                break
    return result


def fallback_label(evidence: list[Evidence]) -> tuple[Label, str]:
    """Veredicto determinista cuando el juez falla. Devuelve (label, motivo)."""
    verified = [e for e in evidence if e.verified]
    for ev in verified:
        if ev.severity_hint == "red" and ev.category != "looks" and ev.signal in FALLBACK_RED_SIGNALS:
            return "Red", f"red-severity verified evidence ({ev.signal})"
    if any(e.severity_hint in ("yellow", "red") for e in verified):
        return "Yellow", "verified yellow/red evidence present"
    return "Yellow", "Insufficient verified evidence to call this Green."
