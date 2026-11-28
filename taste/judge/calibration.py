"""Bloque de calibración del juez (leave-one-out).

Lee de `settings.eval_data_dir` (gitignored, material autorizado del reto): una tabla markdown con las
llamadas de los expertos y un CSV con ejemplos comentados. Si faltan los archivos, usa tres ejemplos
sintéticos y genéricos (sin nombres reales). El código versionado no contiene datos del reto.
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path

from taste.config import Settings

log = logging.getLogger(__name__)

TABLE_FILE = "calibration_table.md"
EXAMPLES_FILE = "hackathon_40_solutions_commented.csv"
FEWSHOT_IDS = ("6", "7", "40", "11", "23", "5")
FEWSHOT_FIELDS = ("product", "vendor", "overall", "green_flags", "yellow_flags", "red_flags", "reasoning")
FIELD_LIMIT = 600

TABLE_HEADER = ("Calibration table: expert calls on earlier products. "
                "Learn the PATTERNS; these exact vendors will not appear.")
EXAMPLE_HEADER = "Expert example (their flags have no evidence ids; yours must)"

# Tres ejemplos sintéticos: sin vendors ni productos reales.
SYNTHETIC_EXAMPLES: tuple[dict[str, str], ...] = (
    {
        "product": "ArchiveKit (command-line file archiver)",
        "vendor": "A single long-time maintainer, no company",
        "overall": "Green",
        "green_flags": "Tagged releases every few weeks for the last two years. Changelog and issue tracker are "
                       "active. The maintainer has a public record of more than fifteen years on this project.",
        "yellow_flags": "The website looks dated (table layout, copyright year not updated). Continuity depends "
                        "on one person.",
        "red_flags": "",
        "reasoning": "On its own website the product looks abandoned, but the release history shows it is alive "
                     "and maintained. External sources confirm a long track record and wide use. Looks do not "
                     "decide this call; liveness does. Therefore Green, with the single-maintainer caveat kept "
                     "as a yellow flag.",
    },
    {
        "product": "TrustLedger (AI compliance auditing platform)",
        "vendor": "TrustLedger Holdings (no legal entity or address found)",
        "overall": "Red",
        "green_flags": "The site is polished and loads fast. The domain has been registered for several years.",
        "yellow_flags": "No independent press coverage was found.",
        "red_flags": "The logo wall presents analyst badges and partner programmes as customers. No company "
                     "name, address or country appears anywhere, yet the product sells compliance audits and "
                     "processes sensitive data. The founder is a single unnamed individual.",
        "reasoning": "On its own website the vendor looks professional, but the claimed customers are badges "
                     "and partners, and no accountable legal entity exists for a product that handles "
                     "sensitive data in a compliance category. A buyer cannot hold anyone responsible. "
                     "Therefore Red.",
    },
    {
        "product": "FlowDesk (project management suite)",
        "vendor": "Third owner in twelve years, held by a private-equity fund",
        "overall": "Yellow",
        "green_flags": "The product is actively released and widely used. The vendor publishes a public "
                       "changelog and a trust centre.",
        "yellow_flags": "The product was renamed twice and sold three times in twelve years. The current owner "
                        "bought it in a carve-out from a larger group, which called it non-core. Several "
                        "tiers share one name, so it is unclear which licence a buyer gets.",
        "red_flags": "",
        "reasoning": "On its own website the product is alive and the company is accountable. External sources "
                     "show repeated ownership changes and a divestment described as non-core, and the pricing "
                     "page mixes several SKUs under one name. A buyer should expect roadmap and support risk "
                     "and ask what exactly is being bought. Therefore Yellow.",
    },
)


def _truncate(text: str, limit: int = FIELD_LIMIT) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _format_example(row: dict[str, str], index: int) -> str:
    lines = [f"Example {index}"]
    labels = {"product": "Product", "vendor": "Vendor", "overall": "Expert call", "green_flags": "Green flags",
              "yellow_flags": "Yellow flags", "red_flags": "Red flags", "reasoning": "Reasoning"}
    for key in FEWSHOT_FIELDS:  # nunca reviewer_notes_original
        value = _truncate(row.get(key, ""))
        if value:
            lines.append(f"- {labels[key]}: {value}")
    return "\n".join(lines)


def synthetic_block() -> str:
    """Tres ejemplos sintéticos genéricos (Green feo pero vivo, Red pulido pero hueco, Yellow con cambios de dueño)."""
    parts = [EXAMPLE_HEADER]
    parts += [_format_example(row, i) for i, row in enumerate(SYNTHETIC_EXAMPLES, start=1)]
    return "\n\n".join(parts)


def _excluded(exclude_id: str | None) -> set[str]:
    """Ids excluidos: uno o varios separados por comas (lotes del juez en sesión)."""
    return {part.strip() for part in str(exclude_id or "").split(",") if part.strip()}


def _excluded_names(path: Path, excluded: set[str]) -> list[str]:
    """Nombres de producto de las filas excluidas, para quitar ejemplos que los mencionen."""
    names: list[str] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) > 1 and cells[0] in excluded and len(cells[1]) >= 3:
                names.append(cells[1].lower())
    except (OSError, UnicodeDecodeError):
        pass
    return names


def _table_block(path: Path, exclude_id: str | None) -> str | None:
    """Tabla markdown sin la fila del producto evaluado (columna `id`). None si no existe o no se puede leer."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        log.info("calibración: sin tabla (%s)", type(exc).__name__)
        return None
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if cells and cells[0] in _excluded(exclude_id):
                continue
        kept.append(stripped)
    if not kept:
        return None
    return TABLE_HEADER + "\n" + "\n".join(kept)


def _examples_block(path: Path, exclude_id: str | None, names: list[str] | None = None) -> str | None:
    """Few-shots del CSV comentado (ids fijos, menos el evaluado). None si no existe o no se puede leer."""
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        log.info("calibración: sin ejemplos (%s)", type(exc).__name__)
        return None
    by_id = {str(row.get("id", "")).strip(): row for row in rows}
    excluded = _excluded(exclude_id)
    chosen = [by_id[i] for i in FEWSHOT_IDS if i in by_id and i not in excluded]
    if names:
        chosen = [row for row in chosen if not any(n in " ".join(map(str, row.values())).lower() for n in names)]
    if not chosen:
        return None
    return "\n\n".join([EXAMPLE_HEADER] + [_format_example(row, i) for i, row in enumerate(chosen, start=1)])


def build_block(settings: Settings, exclude_id: str | None = None) -> str:
    """Bloque `{CALIBRATION_BLOCK}`: tabla de llamadas + few-shots, sin la fila `exclude_id`."""
    data_dir = Path(settings.eval_data_dir)
    names = _excluded_names(data_dir / TABLE_FILE, _excluded(exclude_id))
    parts = [p for p in (_table_block(data_dir / TABLE_FILE, exclude_id),
                         _examples_block(data_dir / EXAMPLES_FILE, exclude_id, names)) if p]
    if not parts:
        return synthetic_block()
    return "\n\n".join(parts)
