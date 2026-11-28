"""Harness de evaluación: compara nuestros veredictos con las etiquetas expertas del CSV del reto.

- ``read_labels``: lee el CSV etiquetado (solo ``id``, ``url``, ``product``, ``overall``).
- ``score``: empareja por ``id`` (luego por posición, nunca solo por URL: hay duplicados) y calcula la matriz
  3x3, accuracy, recall, cruces Green<->Red, desacuerdos, % de flags con URL verificada y tiempos.
- ``run_eval``: ejecuta el pipeline (o carga un JSON previo) y devuelve el informe como texto.

El CSV etiquetado es entrada de solo lectura (``eval/data/``, gitignored). Al pipeline solo se le pasa la URL:
el producto y el vendor etiquetados NO se usan como pistas, sería filtrar la respuesta.
"""

from __future__ import annotations

import csv
import logging
import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from taste.contracts import LABEL_ORDER, ProductInput, Verdict

if TYPE_CHECKING:
    from taste.config import Settings

log = logging.getLogger(__name__)

LABELS: tuple[str, ...] = tuple(LABEL_ORDER)
FAILED_COL = "failed/missing"
COLUMNS: tuple[str, ...] = (*LABELS, FAILED_COL)
_FLAG_URL = re.compile(r"\[(https?://[^\]\s]+)\]\s*$")


@dataclass(frozen=True)
class LabelRow:
    """Una fila etiquetada por el experto."""

    id: str
    url: str
    product: str
    overall: str


@dataclass(frozen=True)
class Mismatch:
    id: str
    product: str
    label: str
    ours: str  # Green/Yellow/Red, o "failed"/"missing"
    top_flag: str = ""


@dataclass
class EvalReport:
    total: int = 0
    matrix: dict[str, dict[str, int]] = field(default_factory=dict)
    correct: int = 0
    accuracy: float = 0.0
    recall: dict[str, float | None] = field(default_factory=dict)
    green_to_red: int = 0
    red_to_green: int = 0
    failed_or_missing: int = 0
    mismatches: list[Mismatch] = field(default_factory=list)
    flags_total: int = 0
    flags_verified: int = 0
    flags_verified_pct: float | None = None
    runtime_median_s: float | None = None
    runtime_p95_s: float | None = None


def read_labels(path: Path) -> list[LabelRow]:
    """Lee el CSV etiquetado (utf-8-sig, campos con saltos de línea). Etiqueta desconocida: ``ValueError``."""
    rows: list[LabelRow] = []
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        missing = {"id", "url", "product", "overall"} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"al CSV de etiquetas le faltan columnas: {sorted(missing)}")
        for n, row in enumerate(reader, start=1):
            label = (row.get("overall") or "").strip().capitalize()
            if label not in LABELS:
                raise ValueError(f"fila {n}: etiqueta desconocida {row.get('overall')!r}")
            rows.append(
                LabelRow(
                    id=(row.get("id") or "").strip(),
                    url=(row.get("url") or "").strip(),
                    product=(row.get("product") or "").strip(),
                    overall=label,
                )
            )
    return rows


def _norm_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


def _pair(labels: list[LabelRow], verdicts: list[Verdict]) -> list[tuple[LabelRow, Verdict | None]]:
    """Empareja por id; si falta, por URL única; por posición solo si la base es inequívoca."""
    by_id: dict[str, Verdict] = {}
    by_pos: dict[int, Verdict] = {}
    for v in verdicts:
        by_id.setdefault(v.id, v)
        by_pos.setdefault(v.position, v)
    label_ids = {r.id for r in labels}
    matched: dict[int, Verdict] = {}
    used: set[int] = set()

    # 1. Coincidencia exacta por id (prioridad máxima).
    for idx, row in enumerate(labels):
        found = by_id.get(row.id)
        if found is not None and id(found) not in used:
            matched[idx] = found
            used.add(id(found))

    # 2. Coincidencia por URL cuando identifica una única fila etiquetada y un único veredicto elegible.
    label_url_counts = Counter(_norm_url(r.url) for r in labels if r.url.strip())
    verdict_by_url: dict[str, list[Verdict]] = {}
    for v in verdicts:
        if id(v) in used or v.id in label_ids:
            continue
        key = _norm_url(v.url)
        if key:
            verdict_by_url.setdefault(key, []).append(v)
    for idx, row in enumerate(labels):
        if idx in matched:
            continue
        key = _norm_url(row.url)
        if key and label_url_counts[key] == 1:
            cands = verdict_by_url.get(key, [])
            if len(cands) == 1 and id(cands[0]) not in used:
                matched[idx] = cands[0]
                used.add(id(cands[0]))

    # 3. Posición solo si la base (0-based vs 1-based) es inequívoca para este conjunto de etiquetas.
    n = len(labels)
    all_pos = set(by_pos)
    base: int | None = None
    if n > 0 and all_pos:
        has_zero = 0 in all_pos
        has_last_one = n in all_pos
        if has_zero and not has_last_one and all(0 <= p < n for p in all_pos):
            base = 0
        elif has_last_one and not has_zero and all(1 <= p <= n for p in all_pos):
            base = 1
    if base is not None:
        for idx, _row in enumerate(labels):
            if idx in matched:
                continue
            cand = by_pos.get(idx + base)
            if cand is not None and id(cand) not in used and cand.id not in label_ids:
                matched[idx] = cand
                used.add(id(cand))

    return [(row, matched.get(idx)) for idx, row in enumerate(labels)]


def _flag_stats(verdict: Verdict) -> tuple[int, int]:
    """(flags totales, flags que acaban en ``[http...]`` con esa URL entre las evidencias verificadas)."""
    verified_urls = {e.url for e in verdict.evidence if e.verified}
    total = ok = 0
    for flag in (*verdict.flags_green, *verdict.flags_yellow, *verdict.flags_red):
        total += 1
        m = _FLAG_URL.search(flag)
        if m and m.group(1) in verified_urls:
            ok += 1
    return total, ok


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def score(labels: list[LabelRow], verdicts: list[Verdict], ids: list[str] | None = None) -> EvalReport:
    """Puntúa los veredictos contra las etiquetas. ``ids`` restringe las filas evaluadas."""
    pairs = _pair(labels, verdicts)
    if ids is not None:
        wanted = {str(i) for i in ids}
        pairs = [(r, v) for r, v in pairs if r.id in wanted]

    report = EvalReport(total=len(pairs), matrix={lab: dict.fromkeys(COLUMNS, 0) for lab in LABELS})
    runtimes: list[float] = []
    for row, verdict in pairs:
        if verdict is None or verdict.failed:
            report.matrix[row.overall][FAILED_COL] += 1
            report.failed_or_missing += 1
            report.mismatches.append(
                Mismatch(row.id, row.product, row.overall, "missing" if verdict is None else "failed")
            )
            if verdict is not None:
                runtimes.append(verdict.runtime_s)
            continue
        runtimes.append(verdict.runtime_s)
        report.matrix[row.overall][verdict.overall] += 1
        total, ok = _flag_stats(verdict)
        report.flags_total += total
        report.flags_verified += ok
        if verdict.overall == row.overall:
            report.correct += 1
            continue
        if row.overall == "Green" and verdict.overall == "Red":
            report.green_to_red += 1
        elif row.overall == "Red" and verdict.overall == "Green":
            report.red_to_green += 1
        top = (verdict.flags_red or verdict.flags_yellow or [""])[0]
        report.mismatches.append(Mismatch(row.id, row.product, row.overall, verdict.overall, top))

    report.accuracy = report.correct / report.total if report.total else 0.0
    for lab in LABELS:
        n = sum(report.matrix[lab].values())
        report.recall[lab] = report.matrix[lab][lab] / n if n else None
    if report.flags_total:
        report.flags_verified_pct = 100.0 * report.flags_verified / report.flags_total
    if runtimes:
        report.runtime_median_s = statistics.median(runtimes)
        report.runtime_p95_s = _p95(runtimes)
    return report


def format_report(report: EvalReport) -> str:
    """Texto legible para terminal."""
    lines = [f"Eval: {report.total} filas", "", "Matriz de confusión (filas = etiqueta, columnas = nuestro):"]
    lines.append(f"{'':<8}" + "".join(f"{c:>16}" for c in COLUMNS))
    for lab in LABELS:
        lines.append(f"{lab:<8}" + "".join(f"{report.matrix[lab][c]:>16}" for c in COLUMNS))
    lines += ["", f"Accuracy: {report.accuracy:.1%} ({report.correct}/{report.total})"]
    lines.append(
        "Recall: "
        + ", ".join(f"{lab} {'n/a' if report.recall[lab] is None else format(report.recall[lab], '.1%')}" for lab in LABELS)
    )
    lines.append(f"Green->Red: {report.green_to_red}   Red->Green: {report.red_to_green}   failed/missing: {report.failed_or_missing}")
    pct = "n/a" if report.flags_verified_pct is None else f"{report.flags_verified_pct:.1f}%"
    lines.append(f"Flags con URL verificada: {pct} ({report.flags_verified}/{report.flags_total}; objetivo >= 95%)")
    if report.runtime_median_s is None:
        lines.append("Runtime: n/a")
    else:
        lines.append(f"Runtime: mediana {report.runtime_median_s:.1f}s, p95 {report.runtime_p95_s:.1f}s")
    if report.mismatches:
        lines += ["", "Desacuerdos (id producto etiqueta->nuestro | primer flag rojo/amarillo):"]
        for m in report.mismatches:
            tail = f" | {m.top_flag}" if m.top_flag else ""
            lines.append(f"  {m.id} {m.product[:60]} {m.label}->{m.ours}{tail}")
    return "\n".join(lines)


async def run_eval(
    labels_path: Path,
    settings: Settings,
    *,
    ids: list[str] | None = None,
    from_json: Path | None = None,
    concurrency: int = 6,
    out_csv: Path = Path("out/eval_verdicts.csv"),
) -> str:
    """Ejecuta (o carga) los veredictos, los puntúa y devuelve el informe formateado."""
    labels = read_labels(labels_path)
    if from_json is not None:
        from taste.output.verdict_file import read_json

        verdicts = read_json(from_json)
    else:
        from taste.pipeline import run_products

        wanted = {str(i) for i in ids} if ids is not None else None
        # Solo la URL: product/vendor etiquetados no se pasan como pistas.
        inputs = [
            ProductInput(id=row.id, position=pos, url=row.url, hint_product=None, hint_vendor=None)
            for pos, row in enumerate(labels, start=1)
            if wanted is None or row.id in wanted
        ]
        log.info("Evaluando %d productos (concurrencia %d)", len(inputs), concurrency)
        verdicts = await run_products(
            inputs, settings.model_copy(update={"max_concurrency": concurrency, "leave_one_out": True}), out_csv=out_csv
        )
    return format_report(score(labels, verdicts, ids))
