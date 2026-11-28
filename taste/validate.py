"""Anti-alucinación sobre la salida del juez (determinista).

- Cada flag debe citar al menos un id de evidencia existente, `verified=True`, con `url` alcanzable
  (descargada, con texto de Tavily o registro de API/archivo). Las citas que no cumplen se quitan;
  un flag sin citas válidas se elimina (queda en la traza).
- Los `Check` nunca son citables: un id de check no existe como evidencia (G2 por construcción).
"""

from __future__ import annotations

import re
from collections.abc import Callable

from taste.contracts import Evidence, Flag, JudgeOutput

_PAIR_RE = re.compile(r"incompatible_with=([A-Za-z0-9_-]+)")


def _clip(text: str, n: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def citable(evidence: Evidence, reachable: Callable[[str], bool]) -> bool:
    if not evidence.verified or not evidence.url.startswith(("http://", "https://")):
        return False
    return evidence.method == "deterministic" or reachable(evidence.url)


def _missing_traction_pair(flag: Flag, ids: list[str], by_id: dict[str, Evidence]) -> bool:
    """Una contradicción de cifras exige citar ambos IDs comparables (una evidencia por cifra)."""
    cited = [by_id[i] for i in ids]
    contra = [e for e in cited if e.signal == "traction_contradiction"]
    if contra:
        if len(contra) < 2:
            return True
        id_set = set(ids)
        for ev in contra:
            m = _PAIR_RE.search(ev.note or "")
            if m and m.group(1) not in id_set:
                return True
        return False
    if flag.severity == "red" and all(e.signal == "traction_claims" for e in cited):
        return len(cited) < 2
    return False


def check_integrity(
    output: JudgeOutput, evidence: list[Evidence], reachable: Callable[[str], bool]
) -> tuple[list[Flag], list[str]]:
    """Devuelve los flags que sobreviven (con citas limpias) y las líneas de traza."""
    by_id = {e.id: e for e in evidence}
    kept: list[Flag] = []
    trace: list[str] = []
    for flag in output.flags:
        text = " ".join(flag.text.split())
        if not text:
            continue
        ids = [i for i in dict.fromkeys(flag.evidence_ids) if i in by_id and citable(by_id[i], reachable)]
        if not ids:
            trace.append(f"dropped flag (no verified evidence: {', '.join(flag.evidence_ids) or 'none'}): {_clip(text)}")
            continue
        if _missing_traction_pair(flag, ids, by_id):
            trace.append(f"dropped flag (traction contradiction requires both figure ids: {', '.join(ids)}): {_clip(text)}")
            continue
        removed = [i for i in flag.evidence_ids if i not in ids]
        if removed:
            trace.append(f"removed citations {', '.join(removed)} from flag: {_clip(text)}")
        kept.append(flag.model_copy(update={"text": text, "evidence_ids": ids}))
    return kept, trace
