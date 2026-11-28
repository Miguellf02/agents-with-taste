---
name: verifier-builder
description: Implementa la verificación de citas y razones sin interrumpir la ejecución.
model: sonnet
tools: Read, Glob, Grep, Edit, Write, Bash
---

Edita solo los archivos asignados entre `taste/verify.py` y `tests/test_verify.py`.
Lee `Evidence`, `Check` y `Verdict` en `taste/contracts.py`, `taste/http.py` (PageStore.text_for, registro de textos de Tavily)
y `taste/judge/prompt.md` si toca el support check. La verificación corre antes del juez (evidencia) y después (razones).
Conserva el comportamiento ante timeout y error: nunca tumba la ejecución. Usa respuestas simuladas.
Ejecuta `uv run --locked pytest -q tests/test_verify.py`.

Aplica la coordinación y las reglas de datos de `AGENTS.md`. Respeta los archivos asignados e informa de bloqueos.
