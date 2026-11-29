# Taste UI — notes

Local web UI for the verdict agent. It is a viewer and a trigger: it never changes how verdicts are decided, and the
CSV/JSON it downloads are produced by the same code as the CLI (`taste.output.verdict_file`).

## How the agent is wired (real names in this repo)

| Spec name | Real name |
|---|---|
| Run entry point | `taste.pipeline.run_products(inputs, settings, *, out_csv=None, progress=None)` → `list[Verdict]` (one product: `process_product`) |
| Input model | `taste.contracts.ProductInput(id, position, url, hint_product, hint_vendor)` |
| Finding | `taste.contracts.Evidence` (found facts: `url`, `quote`, `as_of`, `polarity`, `severity_hint`, `method`, `verified`) and `taste.contracts.Check` (`status` = `found` / `not_found` / `error`, `note` = reason) |
| Verdict | `taste.contracts.Verdict` (`overall`, `flags_green/yellow/red` as "sentence [URL]", `reasoning`, `evidence`, `checks`, `trace`) |
| CSV row | `taste.output.verdict_file.to_row(verdict)`; whole files `write_outputs(verdicts, csv_path)` / `render_csv(verdicts)` |
| Collectors | `taste.pipeline.COLLECTORS` (site, domain, wayback, github, advisories, wikidata, tavily, claims, commercial), run in `process_product` via `_run_collector`; follow-up in `taste.evidence.followup` |
| Mock mode | `Settings(use_mock_tools=True)`: fixtures only, no network, no keys |

Design: one 760px column, neutrals plus one accent, verdict colours only for the verdict and the flags, 1px borders, no
icons beyond the external-link arrow. Idle: one URL input and an "Analyze" button. Live: the agent's six real steps with
the time each took, a counter, and a chronological log of requests and findings. Result: the verdict (overall, then
product and company), one row per reason with its source link, date and quote, the reasoning, what could not be checked,
and the agent log.

## Event layer — `taste/events.py`

`EventBus(run_id)` stores every event (for reconnect/replay) and fans out to subscribers (`subscribe(after_seq)` →
`asyncio.Queue`, `None` = end). It is activated per run with `events.RUN_BUS.set(bus)` inside the asyncio task that runs
the pipeline; without a bus every hook is a no-op, so the CLI is byte-identical (checked by diffing a mock CSV run
before and after the hooks).

Hooks (no judge logic, prompts or rubric touched): `PageStore.fetch`, `Runtime.get_json`, `Runtime.get_text`
(`taste/http.py`), `tavily.search`, and phase/identity/finding/verdict/citation emits in `taste/pipeline.py`.

Every event is a dict with `type`, `seq` (1..n per run) and `ts` (unix seconds) plus:

```
run.started      {run_id, url, domain, started_at}                                  (emitted by the server)
phase.started    {phase: fetch|identify|collect|judge|verify|write, label}
phase.done       {phase, duration_ms}
source.fetching  {id, collector, url, domain, kind: vendor|archive|registry|search|api|news, asking}
source.done      {id, http_status, duration_ms, bytes, cached, error}               (error: null or a reason)
finding          {collector, signal, label, value, status: found|not_found|error, polarity: +|-|neutral,
                  severity_hint: info|yellow|red, category, section, source_url, domain, quote, as_of, method,
                  verified, note, scope?}
identity         {product, description, vendor, parent, category, sensitivity, domain, final_url, confidence}
verdict.draft    {overall}
citation.checked {source_url, domain, ok}
run.done         {verdict: <Verdict JSON>, csv_row: [10 strings], duration_ms}       (emitted by the server)
run.error        {message, phase}                                                   (emitted by the server)
```

`section` is one of: Who's behind it · Is it alive · Do the claims hold · Risk · Trust & compliance · Looks.
For `kind: search` the `url` is `https://tavily.com/search` and `asking` is the query: show it as "Web search".
A `finding` with `status: error` means "couldn't check" (never negative); `not_found` means "checked, not there".
Findings are not linked to a `source.fetching` id: match them to rows by `domain` (or show them as their own rows).

## Server API (FastAPI, `ui/server.py`, started by `ui.py`)

```
POST /api/runs            {url}            -> {run_id}         (normalised; reuses an active run for the same URL)
POST /api/batch           {urls: [...]}    -> {batch_id, runs: [{run_id, url}]}
GET  /api/runs/{id}/events                 -> text/event-stream (SSE; `id:` = seq, Last-Event-ID resumes; heartbeat 15 s)
GET  /api/runs/{id}                        -> {run_id, url, status: running|done|error, verdict?, csv_row?, error?}
GET  /api/runs/{id}/csv | /json            -> downloads, same schema as the CLI
GET  /api/batch/{id}/csv                   -> combined CSV, input order
GET  /api/history                          -> [{run_id, url, domain, overall, finished_at}] (newest first, from ui_runs/)
GET  /                                     -> ui/static/index.html (and /run/{id} for refresh-safe routes)
```

`python ui.py [--port N] [--mock] [--replay verdicts.json] [--no-browser]`.

## How to run it

```bash
uv sync
uv run python ui.py                         # http://127.0.0.1:8765, opens the browser (next free port if busy)
uv run python ui.py --mock                  # keyless: fixtures, invented product (ledgerly.example)
uv run python Agent.py https://ledgerly.example/ --mock --out out/demo.csv
uv run python ui.py --replay out/demo.json  # demo mode: no network, replays a saved run with realistic timing
```

Live runs need `ANTHROPIC_API_KEY` (and `TAVILY_API_KEY` for web search) in `.env`, exactly like the CLI. Batch: drop a
`.txt` with one URL per line onto the input, or use "Check a list". Runs are saved in `ui_runs/` (gitignored).

## Verified

- CLI unchanged: a mock CSV run diffed before/after the hooks is identical (all columns except the timestamped trace).
- `uv run pytest -q`: event layer (`tests/test_events.py`), server/SSE/replay/batch/downloads (`tests/test_ui_server.py`).
- Rendered with headless Chromium in replay mode: empty, loading, result and error states, light and dark, 390px and
  1440px, no page errors. Downloads come from `verdict_file.render_csv`, so the CSV header and quoting are the CLI's.

## Known limitations

- Findings are matched to log rows by URL or domain, not by request id (the collectors do not carry one).
- Replay mode rebuilds the events from a saved verdict, so it shows the evidence but not the searches that found nothing.
- In-memory run manager: a server restart keeps finished runs (from `ui_runs/`) but drops runs that were in progress.
- The live acceptance run with a real product needs a valid Anthropic key; with an invalid key the agent falls back to
  its deterministic verdict (shown as such in the reasoning) and the UI still renders the result.
