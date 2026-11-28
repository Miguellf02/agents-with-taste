---
name: adapter
description: Implementar o revisar un adapter de taste (señales deterministas o búsquedas por Tavily) con timeout, fallback y test.
---

1. Lee `taste/contracts.py` (`Evidence`, `Check`, `CollectorResult`, `ProductContext`), `taste/http.py` (Runtime, PageStore) y el módulo vecino en `taste/signals/` o `taste/evidence/`.
2. Implementa `async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult`:
   - ids con `page_store.next_id(NAME)`, `subject` (`product` o `company`) y `method` correctos;
   - cada `url` es una página o registro que un humano puede abrir y que dice lo que pone `quote` (<= 300 caracteres);
   - descargas solo con `page_store.fetch(...)` (robots, tope de 10 páginas por vendor, <= 2 por host externo); APIs con `runtime.get_json` / `get_text`.
3. Los errores del proveedor se capturan en la frontera del adapter y se devuelven como `Check(status="error")`. Lo no encontrado es `not_found`. No devuelvas evidencia inventada como respaldo.
4. Pon la lógica parseable en funciones puras y pruébalas con datos guardados en `tests/test_<modulo>.py`, con `httpx.MockTransport` (sin red).
5. Prueba el adapter con `uv run python Agent.py <url> --mock` y revisa `out/verdicts.json`. La prueba en live con un dominio que no sea del reto va solo cuando los componentes estén conectados.
6. `uv run pytest -q` en verde antes de commitear.
