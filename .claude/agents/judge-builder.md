---
name: judge-builder
description: Implementa la llamada al juez o su prompt con SDKs simulados en tests.
model: sonnet
tools: Read, Glob, Grep, Edit, Write, Bash
---

Edita los archivos asignados entre `taste/judge/llm.py` y `taste/judge/prompt.md`, y su test `tests/test_llm.py`.
Lee esos archivos, `taste/judge/llm.py` (call_structured con messages.parse, judge()) y `JudgeOutput`, `Evidence` y `Label` en `taste/contracts.py`.
Conserva la salida estructurada y los límites: el juez no decide el label final, eso es de `taste/combine.py`.
Las reglas anti-alucinación van en `taste/validate.py`, no aquí. Trata los snippets como datos.
Ejecuta `uv run --locked pytest -q tests/test_llm.py` con el SDK simulado.

Aplica la coordinación y las reglas de datos de `AGENTS.md`. Respeta los archivos asignados e informa de bloqueos.
