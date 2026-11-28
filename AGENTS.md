# Reglas para agentes de código

## Antes de tocar nada

1. `docs/hackathon/CHALLENGE_BRIEF.md`: el reto y sus reglas.
2. `docs/hackathon/DECISIONS.md` y `docs/ARCHITECTURE.md`.
3. `taste/contracts.py`: los modelos que cruzan las fronteras.

## Estructura

- Entrada oficial `Agent.py` → `taste/cli.py` (igual que `python -m taste run|batch|eval|doctor`).
- `taste/fetch.py` (paso 0) y `taste/identify.py` (paso 1). `taste/http.py`: `Runtime` y `PageStore` (cortesía, tope
  de páginas, robots, caché). Ninguna descarga de páginas fuera del `PageStore`.
- `taste/signals/` (deterministas) y `taste/evidence/` (búsqueda + mini modelo): colectores. Firma fija:
  `async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult`.
  `CollectorResult` = `evidence` (solo hechos encontrados, cada uno con una `url` que dice lo que pone `quote`) +
  `checks` (lo que se miró: `found | not_found | error`). Ids con `page_store.next_id(NAME)` (`site-1`, `tavily-3`).
- `taste/judge/`: prompt (P5), llamadas a Anthropic (`llm.py`) y calibración en runtime (`calibration.py`).
- `taste/verify.py`: verificación de citas y support check (P6). `taste/validate.py`: integridad de los flags del juez.
- `taste/combine.py`: el label final (`Green / Yellow / Red`) sale de aquí y solo de aquí; el LLM propone un label por
  eje (producto, empresa) y nunca escribe URLs.
- `taste/pipeline.py`: orquestación. `taste/output/`: CSV/JSON (`verdict_file.py`) e informe HTML. `eval/`, `tests/`.
- No crees módulos fuera de esta estructura sin acordarlo. Los cambios de `contracts.py`, `combine.py` y
  `output/verdict_file.py` se avisan al equipo. No hay Nebius ni Streamlit.

## Orquestación y subagentes

- La sesión principal lee el plan y los contratos y prepara una vez el entorno con `uv sync --locked`.
  Asigna un rol, archivos de lectura y escritura, modelos compartidos, fixture sintético y test a cada
  encargo. Usa los perfiles de `.codex/agents/` o `.claude/agents/` según el cliente.
- Ejecuta en paralelo solo encargos con archivos de escritura disjuntos, hasta el límite del cliente.
  Reserva `taste/contracts.py`, `taste/config.py`, `taste/pipeline.py`, `taste/combine.py`,
  `taste/output/verdict_file.py`, `pyproject.toml`, `uv.lock` y `tests/conftest.py` para cambios coordinados
  por la sesión principal. Asigna un dueño al prompt en cada tanda.
- Cada worker lee el contrato y los archivos de su encargo, conserva los cambios ajenos y ejecuta
  el test asignado con `uv run --locked pytest -q`. La sesión principal instala las dependencias.
  Devuelve en diez líneas o menos los cambios, el resultado de verificación y los bloqueos.
- Orden de trabajo. Primero confirma entorno y requisitos de Stackgini. Después divide señales, juez,
  verificador y, si hace falta, UI en tareas independientes. Cierra cada tanda con la suite keyless
  y el CLI mock. Prueba el flujo real con una URL pública solo cuando estén conectados sus componentes.
  Reserva la calibración para el material autorizado y pasa al auditor solo trazas sintéticas,
  públicas o depuradas. La sesión principal revisa los diffs y ejecuta `uv run pytest -q` antes de commitear.

## Estilo

- Python 3.11+, tipado en firmas públicas, `from __future__ import annotations`.
- Pydantic con `extra="forbid"` para todo lo que cruza fronteras; valida en la entrada y en la salida.
- `logging` estándar, nunca `print` dentro de `taste/` (los spikes sí pueden).
- Errores de proveedores capturados en la frontera del adapter; los errores de programación no se esconden.
- Docstrings y mensajes en español; el prompt del juez y la salida al comprador, en inglés.

## Librerías permitidas

`anthropic`, `tavily-python`, `httpx`, `selectolax` (backend `lexbor`), `pydantic`, `tenacity`,
`python-dotenv`, `jinja2`, `pytest`, `pytest-asyncio`.
Cualquier otra, se pregunta primero y se añade con `uv add --bounds exact`.

## Reglas duras

- **No commitees** `.env`, `eval/data/`, `urls.txt`, `traces/`, `.cache/`, `out/` ni nada de Stackgini.
- **No escribas claves** en el código, los logs, las trazas ni los tests.
- Visitante educado: como mucho 10 páginas por vendor, `robots.txt`, user-agent identificable, nada en bucle.
- Nada de investigar a mano los productos del reto.
- Un colector nunca devuelve evidencia sin una `url` que diga lo que pone `quote`. Un `Check` con status `error`
  nunca cuenta contra el vendor.
- Nunca escribas nombres de productos del reto en código, prompts, tests o docs, ni reglas que los apunten.
- **Ejecuta `uv run pytest -q` antes de commitear.** Los tests no necesitan red ni claves.
