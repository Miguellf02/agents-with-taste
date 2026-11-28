@AGENTS.md

Sigue el orden de lectura, la estructura y las reglas duras de arriba.
Los perfiles de `.claude/agents/` cubren colectores, juez, verificador, informe HTML, calibración, trazas y tests.
Asigna archivos disjuntos y un test por encargo según la sección de orquestación de `AGENTS.md`.
Termina siempre con `uv run pytest -q` en verde y `uv run python Agent.py urls.example.txt --mock`.

Skills: `/adapter` para implementar o cambiar un colector, `/pitch-prep` para ensayar la demo.
