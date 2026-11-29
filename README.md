# Agents with Taste

*Anyone can generate a convincing website. Build the agent that isn't fooled.*

Given a product URL it has never seen, the agent returns a **Green / Yellow / Red** verdict on the product **and the
company behind it**. Every flag ends with a URL a human can open that says what the flag claims (a vendor page, a
registry record, an archived snapshot, independent press).

It weighs signals that take time or need someone else (domain age, Wayback history, releases, customers naming the
vendor, regulators, independent press) over polish. Liveness beats looks.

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
that takes money or data). Each flag is one sentence ending with ` [URL]`, a page that states it. The judge (Claude)
cites evidence ids and never writes URLs; the final colour is set in plain Python (`taste/combine.py`).

Built at the AI Agents Berlin hackathon (Stackgini challenge "Agents with Taste"). The challenge data and the verdicts on
real companies are not published here: Stackgini asked to keep them inside the event. `results/00_demo_mock/` shows the
output format on an invented product.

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

## Outputs

- `out/verdicts.csv`: exactly the columns of the labelled practice file
  (`"id","url","product","vendor","overall","green_flags","yellow_flags","red_flags","reasoning","reviewer_notes_original"`),
  `QUOTE_ALL`, UTF-8 without BOM, `\r\n`. Flags joined with `"; "`, each ending in ` [URL]`; empty category =
  `None identified.`; `reviewer_notes_original` holds the agent trace.
- `out/verdicts.json`: the full `Verdict` objects (all evidence, verified and discarded, all checks, guardrails, trace).
  The CSV is generated from it. Both are rewritten atomically after each product.
- `out/report.html`: one card per verdict with clickable sources (demo).

## Eval

```bash
uv run python -m taste eval --labels eval/data/hackathon_40_solutions_commented.csv
uv run python -m taste eval --labels eval/data/hackathon_40_solutions_commented.csv --ids 6,7,11
uv run python -m taste eval --labels eval/data/hackathon_40_solutions_commented.csv --from out/eval_verdicts.json
```

Prints the 3x3 confusion matrix, accuracy, per-class recall, Green/Red swaps, mismatches, % flags with a verified URL and
runtime percentiles. The labelled file and the calibration table live only in `eval/data/` (gitignored, never committed);
the judge reads them at runtime as calibration, leaving out the row being evaluated.

## Demo

`uv run python Agent.py https://<product>` live, or plan B `uv run python Agent.py urls.example.txt --mock` and open
`out/report.html`.

## How it works

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). In short: fetch at most 10 vendor pages politely, identify product and
vendor (mini model), deterministic collectors (site, RDAP, Tranco, Wayback, GitHub, CISA KEV, HIBP, Wikidata) and
search collectors (Tavily risk sweep, social proof, commercial) in parallel, quotes verified against the source text,
optional follow-up round, judge (Claude) labels product and company citing evidence ids, integrity + support check,
`combine.py` sets the final label with guardrails.

## Known limits

- No JavaScript rendering (Playwright is not installed): JS-only pages fall back to Tavily extract, otherwise they are
  recorded as "could not check", never held against the vendor.
- `.de` and other registries hide registration dates; Wayback history then carries the age signal.
- Registry facts (Handelsregister, Companies House) only arrive through search results.
- Cut for time (P2): Wayback two-year diff, crt.sh, HN Algolia, SPF/DMARC.

## Rules

See [AGENTS.md](AGENTS.md). Never commit `.env`, `eval/data/`, `out/`, `.cache/`, `traces/`, `urls.txt` or any Stackgini
data. Polite visitor: at most 10 pages per vendor, robots.txt, identifiable user agent, ≥ 0.5 s between requests to a host.
Tests need no network and no keys: `uv run pytest -q`.
