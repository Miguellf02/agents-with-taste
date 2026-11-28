"""Salidas: `verdicts.json` (lista de `Verdict`, para auditoría) y `verdicts.csv` (formato exacto del fichero
etiquetado). El CSV se genera SIEMPRE a partir de los `Verdict`, nunca por separado.

Formato CSV: cabecera fija byte a byte, `QUOTE_ALL`, UTF-8 sin BOM y fin de línea `\\r\\n` (igual que el fichero
etiquetado de práctica). Flags unidos con "; ", cada uno termina en " [URL]"; categoría vacía = "None identified.".
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
from pathlib import Path

from pydantic import TypeAdapter

from taste.contracts import Verdict

CSV_COLUMNS: tuple[str, ...] = (
    "id", "url", "product", "vendor", "overall", "green_flags", "yellow_flags", "red_flags", "reasoning",
    "reviewer_notes_original",
)
CSV_HEADER: str = ",".join(f'"{c}"' for c in CSV_COLUMNS)
CSV_BOM: bytes = b""
CSV_LINETERMINATOR: str = "\r\n"
EMPTY_FLAGS = "None identified."

_VERDICTS = TypeAdapter(list[Verdict])
_TRAILING_URLS = re.compile(r"^(?P<text>.*?)(?P<urls>(?:\s*\[https?://[^\]\s]+\])+)\s*$", re.DOTALL)


def _clean_flag(flag: str) -> str:
    """Normaliza espacios y cambia `;` por `,` solo en el texto, sin tocar las URLs entre corchetes."""
    m = _TRAILING_URLS.match(flag.strip())
    if not m:
        return " ".join(flag.replace(";", ",").split())
    text = " ".join(m.group("text").replace(";", ",").split())
    urls = " ".join(m.group("urls").split())
    return f"{text} {urls}".strip()


def join_flags(flags: list[str]) -> str:
    cleaned = [_clean_flag(f) for f in flags if f and f.strip()]
    return "; ".join(cleaned) if cleaned else EMPTY_FLAGS


def to_row(verdict: Verdict) -> list[str]:
    return [
        verdict.id,
        verdict.url,
        verdict.product,
        verdict.vendor,
        verdict.overall,
        join_flags(verdict.flags_green),
        join_flags(verdict.flags_yellow),
        join_flags(verdict.flags_red),
        verdict.reasoning,
        "\n".join(verdict.trace),
    ]


def render_csv(verdicts: list[Verdict]) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator=CSV_LINETERMINATOR)
    writer.writerow(CSV_COLUMNS)
    for verdict in sorted(verdicts, key=lambda v: v.position):
        writer.writerow(to_row(verdict))
    return CSV_BOM + buf.getvalue().encode("utf-8")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)


def json_path_for(csv_path: Path) -> Path:
    return csv_path.with_suffix(".json")


def write_outputs(verdicts: list[Verdict], csv_path: Path) -> tuple[Path, Path]:
    """Escribe CSV y JSON (atómicos, en orden de entrada). Devuelve (csv, json)."""
    ordered = sorted(verdicts, key=lambda v: v.position)
    json_path = json_path_for(csv_path)
    data = json.dumps(_VERDICTS.dump_python(ordered, mode="json"), ensure_ascii=False, indent=2)
    _atomic_write(json_path, data.encode("utf-8"))
    _atomic_write(csv_path, render_csv(ordered))
    return csv_path, json_path


def read_json(path: Path) -> list[Verdict]:
    return _VERDICTS.validate_json(Path(path).read_bytes())
