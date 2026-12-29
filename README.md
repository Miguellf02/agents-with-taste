# agents-with-taste

[![CI](https://github.com/Miguellf02/agents-with-taste/actions/workflows/ci.yml/badge.svg)](https://github.com/Miguellf02/agents-with-taste/actions/workflows/ci.yml)

Give it the URL of a software product it has never seen. It returns a **Green / Yellow / Red** verdict on the product
and on the company behind it, and every reason ends with a URL that a person can open to check it: a vendor page, a
registry record, an archived snapshot or independent press.

Built by Miguel López Ferreiro, Pablo Crespo Vallina and Daniel Serrano García at the AI Agents Berlin hackathon, for the
Stackgini challenge "Agents with Taste". A polished website
costs nothing to generate, so the agent ignores polish and weighs what takes time or a third party to produce: domain
age, archive history, release activity, customers who name the vendor, regulators and press.

## Problem

Procurement and finance teams buy software from vendors they cannot vet one by one. An LLM asked "is this vendor
legitimate?" reads the vendor's own marketing and agrees with it, and its citations cannot be trusted. The agent has to
reach a defensible verdict from evidence it can show, and say what it could not check instead of guessing.

## Architecture

```mermaid
flowchart LR
    url["Product URL"] --> fetch["Fetch<br/>up to 10 vendor pages,<br/>robots.txt, cache"]
    fetch --> identify["Identify<br/>product, vendor, parent,<br/>category (mini model)"]
    identify --> collect

    subgraph collect["Collect (parallel, each with a timeout)"]
        direction TB
        det["Deterministic signals<br/>RDAP, Tranco, Wayback, GitHub,<br/>CISA KEV, HIBP, Wikidata, site"]
        search["Search evidence<br/>Tavily risk sweep, customer claims,<br/>commercial terms, follow-up round"]
    end

    collect --> verify_q["Quote check<br/>each extracted quote must<br/>appear in its source text"]
    verify_q --> judge["Judge (Claude)<br/>product and company labels,<br/>flags cite evidence ids"]
    judge --> support["Integrity and support check<br/>drop flags whose evidence<br/>does not say what they claim"]
    support --> combine["combine.py<br/>final label + guardrails<br/>(plain Python)"]
    combine --> out["CSV, JSON, HTML report,<br/>web UI"]
```

Each collector returns `evidence` (facts found, each with a `url` and a literal `quote`) and `checks` (what was looked
at: `found`, `not_found` or `error`). Details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (Spanish).

## Design decisions

- **The model never writes a URL.** The judge cites evidence ids; URLs are attached from the evidence afterwards, so a
  flag cannot point to a page that was never read.
- **The final colour is decided in code.** The judge proposes one label for the product and one for the company;
  `taste/combine.py` sets the overall label and applies guardrails: Red needs at least one surviving, verified red flag that is not only about looks; Green needs
  verified evidence that the product is maintained and that an accountable company is behind it; otherwise Yellow.
- **Quotes are verified before the judge sees them.** A quote extracted by the mini model is kept only if it appears in
  the source text (normalised substring or at least 85% of 5-grams). Unverified evidence stays in the JSON with a
  reason and never reaches the judge.
- **"Could not check" is not evidence against the vendor.** A robots.txt block, a timeout or a JavaScript-only page is
  recorded as a `Check` with status `error` and reported to the reader, never counted as a negative signal.
- **Signals that are hard to fake come first.** Registration dates, archive history, popularity rank, exploited
  vulnerabilities and breaches come from public records without a model in the loop; the model reads and weighs.
- **Polite crawling.** At most 10 pages per vendor, robots.txt respected, identifiable user agent, at least 0.5 s
  between requests to the same host, on-disk cache.
- **Tests need no network and no keys.** The test suite (333 passing, 1 skipped) runs on fixtures and mocked HTTP; `--mock` runs the whole pipeline
  offline.

## Web UI

![Verdict view](docs/ui-verdict.png)

```bash
uv sync
uv run python ui.py --mock    # keyless demo on an invented product
uv run python ui.py           # live: needs ANTHROPIC_API_KEY and TAVILY_API_KEY in .env
```

Paste a URL and press Analyze. While it runs you see the agent's real steps and every request it makes (registry
lookups, archive snapshots, web searches, vendor pages) with what each one returned. The result shows the overall verdict,
the product and company labels, and one row per reason with the source link, its date and the quoted text.

![Live view](docs/ui-live.png)

The screenshots use an invented vendor (`vaultline.example`); no real company appears. Details in
[UI_NOTES.md](UI_NOTES.md).

## Output

One row per product: `id, url, product, vendor, overall, green_flags, yellow_flags, red_flags, reasoning,
reviewer_notes_original`. `overall` is `Green` (real, alive and accountable, regardless of how the website looks),
`Yellow` (real but with a material buyer risk, or not enough verified evidence) or `Red` (a regulator or court finding,
verified deception on the vendor's own site, a whole product at end of life, or no accountable legal entity for a product
that takes money or data). Each flag is one sentence ending with ` [URL]`.

- `out/verdicts.csv`: the columns above, `QUOTE_ALL`, UTF-8 without BOM. Flags joined with `"; "`; an empty category is
  `None identified.`; `reviewer_notes_original` holds the agent trace.
- `out/verdicts.json`: the full `Verdict` objects (all evidence, verified and discarded, all checks, guardrails, trace).
- `out/report.html`: one card per verdict with clickable sources.

`results/00_demo_mock/` shows the output on an invented product.

## Setup (4 commands)

```bash
uv sync
cp .env.example .env
# fill ANTHROPIC_API_KEY and TAVILY_API_KEY (GITHUB_TOKEN optional) in .env
uv run python Agent.py --doctor
```

## Run

```bash
uv run python Agent.py https://www.example.com          # one URL  -> out/verdicts.csv + out/verdicts.json + out/report.html
uv run python Agent.py urls.txt                         # one URL per line (# comments, scheme optional)
uv run python Agent.py urls.csv                         # CSV with a `url` column; `id`, `product`, `vendor` used as hints
uv run python Agent.py urls.txt --out results.csv       # JSON goes next to it (results.json)
uv run python Agent.py urls.example.txt --mock          # keyless run on fixtures (CI, demo plan B)
uv run python Agent.py --retry-failed out/verdicts.json # re-run only rows with failed=true
```

Flags: `--concurrency N` (default 4), `--no-cache`, `--budget-seconds S` (soft budget per product, default 180; hard cap
+120 s), `--no-report`, `-v`. `python -m taste run|batch|eval|doctor` are the same commands.

Progress streams to stderr, one line per event (`[domain] rdap: 1 verified (domain_age_years=27)`), then a summary table.

## Evaluation

The organiser provided 40 expert-labelled products for calibration. That data and the verdicts on real companies are
not published here, at the organiser's request. The judge reads the labelled file at runtime as calibration and leaves
out the row being evaluated.

```bash
uv run python -m taste eval --labels eval/data/<labelled>.csv
```

prints the 3x3 confusion matrix, accuracy, per-class recall, Green/Red swaps, the share of flags with a verified URL and
runtime percentiles. Agreement with the expert label across iterations: 57.5% without web search, 72.5% with it, 87.5%
at best (no Green/Red swaps); the submitted version, after a late merge, scored 75%.

## Known limits

- No JavaScript rendering (Playwright is not installed): JS-only pages fall back to Tavily extract, otherwise they are
  recorded as "could not check", never held against the vendor.
- `.de` and other registries hide registration dates; Wayback history then carries the age signal.
- Registry facts (Handelsregister, Companies House) only arrive through search results.
- Cut for time (P2): Wayback two-year diff, crt.sh, HN Algolia, SPF/DMARC.

- The labelled set is small (40 products) and the iterations were tuned on it, so the accuracy above is optimistic.

## Development

```bash
uv run pytest -q
uv run ruff check .
```

CI runs both plus gitleaks on every push. Never commit `.env`, `eval/data/`, `out/`, `.cache/` or `traces/`.
