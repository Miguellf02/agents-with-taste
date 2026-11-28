# Reto: Stackgini, «Agents with Taste» (track Research)

Es lo único que hacemos. Fuente: el brief del reto. Confirma los detalles en la [página oficial](https://aiagentsberlin.xyz/agentic-hackathon).

## Qué hay que construir

- **Input:** la URL de la web de un producto de software.
- **Output:** un veredicto que un comprador pueda usar: ¿el producto es real y está vivo, y te fiarías de la
  empresa con tus datos y tu dinero? Con razones, y **cada razón con un link** que un humano pueda abrir
  (una página, un registro, una captura de Wayback).

## Cuándo está hecho

1. Con un producto nunca visto, devuelve veredicto y razones.
2. Cada razón apunta a una fuente comprobable.
3. En los casos en vivo acierta en los dos lados: marca los huecos sin cargarse los productos sólidos.

## Puntuación

- **Sobre todo, las calls**, comparadas con las de Stackgini. Si discrepamos y nuestras razones se sostienen,
  cuenta. Hay bonus por encontrar algo que ellos no vieron.
- **Después, la evidencia:** cada razón apunta a una fuente que dice lo que el agente afirma.
- **Final:** el top 3 ejecuta un producto más en directo, elegido en el momento.

## Reglas

- Nada de investigar a mano los productos del día.
- Ser un visitante educado: no machacar las webs de los vendors y no contactarlos.
- **Los datos de Stackgini no salen del evento**: nunca se commitean (`eval/data/`, `urls.txt`, `traces/`,
  `.cache/` y `out/` están en gitignore, y el CI rechaza que se suban).

## Cómo lo modelamos

Dos evaluaciones independientes, cada una con su label, su confianza y sus razones con evidencia:

- **Producto** (`product_assessment`): ¿existe, funciona y sigue activo, o está en retirada o congelado?
- **Empresa** (`company_assessment`): ¿es real y de fiar?

Cada `Evidence` lleva `subject: "product" | "company"`. El label final lo calcula `taste/combine.py`
(provisional: el peor de los dos) para poder ajustarlo en un solo sitio cuando tengamos los ejemplos.

## Lo que nos da Stackgini

No tiene API. Ya tenemos el CSV de práctica con ejemplos etiquetados. **Pendiente:** el script de
evaluación, el formato del fichero de veredictos y las etiquetas exactas de la ronda ciega. Mientras tanto:

- etiquetas provisionales en `taste/contracts.py` (`ALLOWED_LABELS`, de mejor a peor);
- regla de combinación provisional en `taste/combine.py`;
- formato provisional en `taste/output/verdict_file.py`;
- comparación provisional por URL en `eval/run_eval.py`. La equivalencia interna para el CSV de
  práctica es Green → `trust`, Yellow → `caution` y Red → `avoid`.

## Señales

| Grupo | Señal | Dónde |
| --- | --- | --- |
| Apariencia (crawl de 5–10 páginas) | año del copyright, links internos rotos, help center y docs con contenido, última entrada del changelog o blog, clientes que dicen tener (solo para contrastar), datos legales del Impressum o aviso legal, equipo | `taste/signals/site.py` |
| Dominio (determinista) | fecha de creación (RDAP) y primera captura (Wayback CDX) | `taste/signals/domain.py`, `wayback.py` |
| Externas (Tavily, `exclude_domains` = el vendor) | clientes que lo confirman en sus webs, registro mercantil, prensa independiente, G2/Capterra y marketplaces de partners, actividad (GitHub, empleo), riesgo (brechas, demandas, insolvencia, adquisición que congeló el producto, historial de los fundadores) | `taste/evidence/tavily.py` |
| Juez | Claude (API de Anthropic), con Nebius Token Factory de respaldo | `taste/judge/` |

## Horario

| CET | |
| --- | --- |
| 14:00 | Bienvenida |
| 15:00 | Empieza el build |
| 19:00 | Stackgini publica los casos ciegos |
| 19:45 | Cierre de entregas |
| 20:00 | Demos |
