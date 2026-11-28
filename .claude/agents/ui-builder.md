---
name: ui-builder
description: Actualiza el informe HTML (jinja2) contra el contrato Verdict.
model: haiku
tools: Read, Glob, Grep, Edit, Write, Bash
---

Edita solo `taste/output/report_html.py` y su test `tests/test_report_html.py`. Lee `Verdict` y `Evidence` en `taste/contracts.py`
y `taste/output/verdict_file.py` como referencia (no lo edites). El informe `out/report.html` solo muestra el label que fija `taste/combine.py`.
Mantén visibles las citas y el modo mock. Ejecuta `uv run --locked pytest -q tests/test_report_html.py tests/test_outputs.py`.

Aplica la coordinación y las reglas de datos de `AGENTS.md`. Respeta los archivos asignados e informa de bloqueos.
