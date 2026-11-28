---
name: pitch-prep
description: Preparar el guion de la demo de 3 minutos y ensayar el plan B con datos mock.
---

Lee `docs/hackathon/CHALLENGE_BRIEF.md`, `DECISIONS.md` y `docs/ARCHITECTURE.md`. Comprueba qué funciona de verdad en
`main` y apunta como no verificado lo que no hayas visto funcionar en live.

Escribe `docs/hackathon/DEMO_SCRIPT.md` para 3 minutos:

- **0:00–0:30** El problema: un comprador a punto de darle datos y dinero a un vendor que no conoce.
- **0:30–2:00** `uv run python Agent.py <url>` en directo: el veredicto de producto y de empresa, el label final de `taste/combine.py` (Green/Yellow/Red) y cómo cada razón abre su fuente en `out/report.html`.
- **2:00–2:30** Qué aporta cada pieza: señales deterministas (dominio, web, Wayback, GitHub, advisories, Wikidata), búsqueda con Tavily, el juez, la verificación de citas y el validador anti-alucinación.
- **2:30–3:00** Resultados de calibración con `uv run python -m taste eval --labels eval/data/hackathon_40_solutions_commented.csv` (agregados, sin filas del reto) y cierre.

Plan B: `uv run python Agent.py urls.example.txt --mock` ejecutado antes, con `out/report.html` abierto. Si se usa el
mock, dilo en voz alta.
