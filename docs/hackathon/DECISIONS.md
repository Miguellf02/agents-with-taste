# Decisiones del equipo

Una línea por decisión. Si una cambia, añade otra línea que diga a cuál sustituye.

Formato: `YYYY-MM-DD HH:MM CET | Decisión y motivo | Quién`

2026-11-24 20:00 CET | Solo hacemos el reto de Stackgini, «Agents with Taste» (track Research). Se descartan la idea anterior (ranking de vendors EPM) y los retos de n8n, Affinidi, idealo y Norma | Equipo
2026-11-24 20:00 CET | Todo en Python (CLI con typer, pipeline async), sin n8n: el validador y el fichero de veredictos tienen que ser deterministas y testeables | Equipo
2026-11-24 20:00 CET | Juez: Claude por la API de Anthropic (`JUDGE_MODEL`, por defecto `claude-opus-5-5`); respaldo: Nebius Token Factory por su API compatible con OpenAI (`FALLBACK_MODEL`) | Equipo
2026-11-24 20:00 CET | Evidencia externa solo con Tavily, siempre con `exclude_domains` = el dominio del vendor. Dominio con RDAP y Wayback CDX, sin LLM | Equipo
2026-11-24 20:00 CET | Anti-alucinación estricta: se descarta la razón entera si cita cualquier id que no esté en el pool; si la etiqueta no es válida, un reintento y luego error | Equipo
2026-11-24 20:00 CET | Etiquetas (`ALLOWED_LABELS`) y formato del fichero de veredictos PROVISIONALES, aislados en `contracts.py` y `output/verdict_file.py` hasta tener los de Stackgini | Equipo
2026-11-24 20:00 CET | El repo llega al viernes con todo en mock. La lógica real de los adapters y del juez se escribe el viernes desde las 15:00, a partir de `spikes/` | Equipo
2026-11-24 20:00 CET | Se quita el proceso de vigilante, las lanes dev1/dev2/dev3 y lo específico de Codex: para 3 personas sobra | Equipo
2026-11-24 20:30 CET | El veredicto son dos evaluaciones independientes, producto y empresa, cada una con su label, su confianza y sus razones. Cada `Evidence` lleva `subject`. El label final lo calcula `taste/combine.py` de forma determinista (provisional: el peor de los dos), con tests | Equipo
2026-11-24 21:00 CET | Seguimos con Tavily para la búsqueda de terceros y añadimos una capa de verificación con Opus (`taste/verify.py`): antes del juez, cita en página (determinista) y homónimos/independencia; después, cada razón contra el texto de sus fuentes (supported / partial reescrita / unsupported fuera). Si falla, se sigue sin ella | Equipo
2026-11-26 15:32 CET | Se añaden perfiles de subagentes de Codex y Claude Code con archivos disjuntos y un control de integración común. Sustituye la parte de la decisión del 24 de noviembre que descartaba la configuración de Codex. Se mantiene el reparto de trabajo A, B y C. | Orquestación
2026-11-27 17:00 CET | Construcción final según el brief FINAL: sustituye a PLAN.md, WORKFLOW.md y prompt_final/ (eliminados del árbol; quedan en el historial y en el bundle de respaldo) | Sesión principal
2026-11-27 17:00 CET | Etiquetas oficiales `Green / Yellow / Red` en todo el código; se elimina `trust/caution/avoid` | Sesión principal
2026-11-27 17:00 CET | Nueva firma de colectores `collect(ctx, page_store, settings) -> CollectorResult` (evidence + checks). Se mantiene la regla: nunca evidencia sin url que diga la quote | Sesión principal
2026-11-27 17:00 CET | El juez propone un label por eje (producto, empresa); `combine.py` toma el peor y aplica G1–G5. El LLM cita ids, nunca escribe URLs ni el label final | Sesión principal
2026-11-27 17:00 CET | Se quitan el respaldo de Nebius (openai) y la UI de Streamlit: la demo es la terminal + out/report.html. Respaldo del juez = JUDGE_RETRY_MODEL y después veredicto determinista | Sesión principal
2026-11-27 17:00 CET | Entrada oficial `uv run python Agent.py …` (= `python -m taste batch …`), salida `out/verdicts.csv` + `.json` | Sesión principal
2026-11-27 17:00 CET | CSV: el fichero etiquetado no lleva BOM y separa filas con `\r\n`; se fijan `CSV_BOM=b""` y `CSV_LINETERMINATOR="\r\n"` | Sesión principal
2026-11-27 17:00 CET | `Verdict` añade `product`, `vendor` y `reasoning` como campos propios para que las filas de respaldo (sin juez) también los tengan | Sesión principal
2026-11-27 17:00 CET | El fallback de liveness por búsqueda vive en la ronda de follow-up (trigger "no_recent_liveness"), no en el barrido de riesgos | Sesión principal
2026-11-27 17:00 CET | Las sondas de subdominios (`status.`, `trust.`…) solo cuentan para el tope de 10 páginas si devuelven HTML 200 | Sesión principal
2026-11-27 17:00 CET | Logo wall y enlaces a GitHub los detectan `claims.py` y `github.py` leyendo las páginas ya descargadas, no `site.py` | Sesión principal
2026-11-27 17:00 CET | Cortado por tiempo (P2): comparación Wayback a 2 años (P4), crt.sh, HN Algolia, SPF/DMARC | Sesión principal
2026-11-27 17:25 CET | site.py: `eol_notice` ignora usos hipotéticos y "letzte Jahr/Einstellungen" (ruido) y solo es rojo en home/changelog; `dead_social_links` y `fake_discount` son amarillos solo con dos indicios. Una ausencia de imprint con la página bloqueada (robots/JS) es Check error, no not_found | Sesión principal
2026-11-27 17:25 CET | El tope de 10 páginas es por dominio registrable del vendor; `fetch_company_pages` usa como máximo 3 páginas por dominio extra | Sesión principal
2026-11-27 17:25 CET | Etiquetado de práctica encontrado y copiado a eval/data/ (gitignored); la tabla de calibración se escribió en eval/data/calibration_table.md. Sin claves en .env: eval y pruebas live pendientes | Sesión principal
2026-11-27 20:30 CET | Juez: un cambio de dueño de una empresa que sigue operando (adquisición, carve-out de PE, CEO nuevo) es contexto (flag amarillo, sigue Green); Yellow solo con churn del MISMO producto, producto absorbido con futuro incierto o compromiso de su canal de actualizaciones en ~24 meses | Miguel
2026-11-27 20:30 CET | Juez: sin entidad legal tras mirar imprint/legal/about/contact (not_found, no error) en un producto de pago o con datos personales = Red; muro de clientes engañoso verificado = empresa Red salvo confirmación independiente; vendor joven o web antigua con uso real demostrado = Green | Miguel
2026-11-27 20:30 CET | Wayback: comparación con la home de hace ~2 años (P4) para pivot, deriva de tracción, otro negocio en el dominio o renombre | Miguel
2026-11-27 20:30 CET | Resultados de cada prueba en results/<NN_nombre>/ (versionados); out/ vuelve a ser solo salida de trabajo. Las reglas del juez se ajustaron tras ver la eval de práctica: el acierto sobre esos mismos 40 es optimista | Miguel
2026-11-27 21:30 CET | Prueba social: la cita del muro se limpia de las etiquetas del input y, si no se encuentra, se usa encabezado + alts del propio HTML; el valor de la evidencia lleva qué es cada logo (cliente, partner, sello...) para que el juez pueda aplicar la regla del muro engañoso | Miguel
2026-11-27 22:00 CET | Fetch prioriza announcements/history; Wikidata busca también por producto y matriz; follow-up no busca entidad legal en open source; juez: caveats = riesgos del comprador, fuentes primarias antes que agregadores, contradicciones resueltas en el reasoning, adquisición sin evidencia de absorción = Green con caveat | Miguel
2026-11-27 19:12 CET | Tavily: se descartan como fuente las fichas propias del buscador (tavily.com), porque no muestran a una persona el dato que dan al API | Miguel
2026-11-28 16:30 CET | UI local (ui.py: FastAPI + SSE + estáticos sin build) como visor y disparador; capa de eventos opcional en taste/events.py (no-op sin bus, CLI idéntica); se añaden fastapi y uvicorn | Miguel
