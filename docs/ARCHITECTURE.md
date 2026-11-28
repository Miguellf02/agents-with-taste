# Arquitectura

URL → veredicto `Green / Yellow / Red` sobre el producto y la empresa, con cada flag respaldado por una URL que dice lo
que el flag afirma. El LLM nunca escribe una URL ni el label final.

## Flujo por producto (`taste/pipeline.py`)

```
0 Fetch      home + hasta 9 páginas clave (+ robots, sitemap, security.txt)        taste/fetch.py        determinista
1 Identify   producto / vendor / matriz / categoría / sensibilidad                 taste/identify.py     mini modelo (P1)
2 Collect    todos los colectores en paralelo, cada uno con timeout                taste/signals, evidence
2b Follow-up segunda ronda condicional (<= 4 búsquedas)                            taste/evidence/followup.py
3 Pack       evidencia verificada + checks not_found/error en una línea cada uno   pipeline.build_pack
4 Judge      modelo principal, rúbrica + calibración, salida estructurada          taste/judge/llm.py (P5)
5 Check      integridad (validate.py) + support check (verify.py, P6) + combine.py
6 Write      Verdict → verdicts.json → verdicts.csv (+ report.html)                taste/output/
```

Los productos corren en paralelo (semáforo `--concurrency`), cada uno con presupuesto blando (180 s: después no hay
follow-up) y tope duro (300 s: fila de respaldo `failed=true`). Un producto que falla nunca tumba la ejecución.

## Contratos (`taste/contracts.py`)

- `Evidence`: un hecho encontrado, siempre con `url` y `quote` literal. Deterministas → `verified=True`; los extraídos
  por el mini modelo solo tras verificar la cita contra el texto de la fuente (substring normalizado o ≥ 85 % de
  5-gramas). Lo no verificado se queda en el JSON con `note` y no llega al juez.
- `Check`: lo que se miró. `not_found` = se miró bien y no está (puede contar, poco); `error` = no se pudo mirar
  (robots, timeout, JS, sin clave): nunca es evidencia contra el vendor, y los checks no son citables.
- `CollectorResult` = evidencia + checks. Firma fija de todo colector:
  `async def collect(ctx: ProductContext, page_store: PageStore, settings: Settings) -> CollectorResult`.
- `JudgeOutput`: label de producto y de empresa, flags con `evidence_ids`, reasoning. `Verdict`: lo que se escribe.

## Colectores

| Módulo | Qué mira |
|---|---|
| `signals/site.py` | copyright, Last-Modified, sitemap lastmod, fechas de changelog, EOL/legacy, entidad legal, VAT/registro, dirección, tracción y contradicciones, placeholders, redes muertas, privacidad, certificaciones, trust center, DPA, instrucciones para saltarse el antivirus, descuentos falsos, empleo, security.txt, HSTS |
| `signals/domain.py` | RDAP (edad), Tranco (uso), sondas `status.`/`trust.`/`docs.`… |
| `signals/wayback.py` | primera captura y años con capturas (CDX) |
| `signals/github.py` | repo enlazado: archivado, último push, releases, mantenedores |
| `signals/advisories.py` | CISA KEV (CVE explotados) y HIBP (brechas) |
| `signals/wikidata.py` | fundación, matriz, sede, plantilla (solo si P856 coincide con el dominio) |
| `evidence/tavily.py` | barrido de riesgos (10 consultas: reguladores, demandas, brechas, sanciones, adquisiciones, EOL, clientes, tamaño, CVE, status page) + extracción P2 |
| `evidence/claims.py` | muro de logos y testimonios (P3), confirmación de clientes |
| `evidence/commercial.py` | precios, licencias no comerciales, precios por tokens |
| `evidence/followup.py` | segunda ronda si hay EOL/rename/adquisición, falta de liveness reciente, identidad dudosa o sin entidad legal |

## Cortesía (`taste/http.py`)

`Runtime` (uno por ejecución): cliente httpx, caché en disco `.cache/`, semáforos globales (Tavily 4, Anthropic 6,
APIs 8), robots por host, una petición en vuelo por host con ≥ 0,5 s entre peticiones. `PageStore` (uno por producto):
≤ 10 páginas HTML por dominio registrable del vendor compartidas por crawl, follow-up y verificación; ≤ 2 por host
externo; robots.txt respetado (bloqueado → `Check(error, "robots")`).

## Juez y guardrails

`taste/judge/prompt.md` es la rúbrica (en inglés). `taste/judge/calibration.py` añade en runtime la tabla de calibración y
ejemplos expertos de `eval/data/` (gitignored), quitando la fila que se evalúa; sin esos archivos usa tres ejemplos
sintéticos. Salida inválida → un reintento con el error → modelo de reintento → veredicto determinista de respaldo.

`taste/combine.py` es el único sitio que fija `overall`: el peor de los dos labels, y luego
G1 (Red exige un flag rojo verificado que no sea de "looks"), G2 (los checks error no cuentan), G3 (si un Red/Green perdió
sus flags al verificarlos, se re-juzga una vez; si no, Yellow), G4 (Green exige un flag verde) y G5 (aviso si Green con
evidencia roja de regulador/sanciones/EOL).

## Modo mock

`--mock` (o `USE_MOCK_TOOLS=true`): evidencia, contexto y salida del juez de `taste/mocks/fixtures/` (producto
inventado en `ledgerly.example`), sin red ni claves. Lo usan CI y el plan B de la demo.
