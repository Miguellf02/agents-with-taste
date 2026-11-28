// Pure logic: no DOM, no network. Importable from node for tests.
// Everything here treats event payloads as untrusted data and only ever returns plain values.

export const PHASES = [
  { key: "fetch", name: "Fetch" },
  { key: "identify", name: "Identify" },
  { key: "collect", name: "Collect" },
  { key: "judge", name: "Judge" },
  { key: "verify", name: "Verify" },
  { key: "write", name: "Write" },
];

export const SECTIONS = [
  "Who's behind it",
  "Is it alive",
  "Do the claims hold",
  "Risk",
  "Trust & compliance",
  "Looks",
];
export const NEUTRAL_SECTION = "Sources";

const COLLECTOR_SECTION = {
  fetch: "Who's behind it", identify: "Who's behind it", domain: "Who's behind it", wikidata: "Who's behind it",
  site: "Is it alive", wayback: "Is it alive", github: "Is it alive",
  advisories: "Risk", followup: "Risk",
  claims: "Do the claims hold", commercial: "Do the claims hold",
};

const NOTE_WORDS = {
  robots: "blocked by robots.txt",
  timeout: "timed out",
  skipped: "skipped",
  page_cap: "page limit reached",
  invalid_url: "not a valid address",
  no_api_key: "no search key configured",
  js_rendered: "page needs JavaScript",
  extraction_failed: "couldn't read the page",
  llm_failed: "the reader model failed",
  source_unavailable: "source unavailable",
  no_pages: "no pages to read",
  network: "network error",
  other_entity: "about a different company",
  observed_availability_undated: "no date on the page",
};

const SIGNAL_WORDS = {
  fetch: "Reading a page",
  tranco_rank: "Popularity rank",
  domain_age_years: "Domain age",
  wayback_first_snapshot: "Archive history",
  wayback_years_active: "Archive history",
  latest_dated_entry: "Latest dated entry",
  github_release: "Latest release",
  github_contributors: "Contributors",
  github_activity: "Repository activity",
  wikidata_identity: "Public record",
  risk_sweep: "Risk search",
  followup_search: "Follow-up search",
  customer_confirmation: "Customer confirmation",
  legal_entity: "Legal entity",
  copyright_year: "Copyright year",
};

// ---------- small helpers ----------

export function str(v) {
  return v === null || v === undefined ? "" : String(v);
}

export function humanizeSignal(signal) {
  const s = str(signal);
  if (SIGNAL_WORDS[s]) return SIGNAL_WORDS[s];
  const words = s.replace(/[_-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Check";
}

export function humanizeNote(note) {
  const n = str(note).trim();
  if (!n) return "";
  if (NOTE_WORDS[n]) return NOTE_WORDS[n];
  const http = /^http[_ :]?(\d{3})$/i.exec(n);
  if (http) return `the server answered ${http[1]}`;
  if (/^network/i.test(n)) return "network error";
  if (/^[a-z0-9_]+$/.test(n)) return n.replace(/_/g, " ");
  return n;
}

export function safeHref(url) {
  const u = str(url).trim();
  if (!u) return null;
  try {
    const parsed = new URL(u);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

export function domainOf(url) {
  try {
    return new URL(str(url)).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

export function isArchive(url) {
  const d = domainOf(url);
  return d === "web.archive.org" || d === "archive.org" || d.endsWith(".archive.org");
}

// Normalise what the user typed into an http(s) URL, or null.
export function normalizeInputUrl(text) {
  let t = str(text).trim();
  if (!t) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(t)) t = `https://${t}`;
  try {
    const u = new URL(t);
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    if (!u.hostname.includes(".") || /\s/.test(t)) return null;
    return u.href;
  } catch {
    return null;
  }
}

// One URL per line; blank lines and # comments ignored; invalid lines dropped; duplicates removed.
export function parseUrlList(text) {
  const out = [];
  const seen = new Set();
  for (const raw of str(text).split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const url = normalizeInputUrl(line.split(/[\s,;]+/)[0]);
    if (url && !seen.has(url)) {
      seen.add(url);
      out.push(url);
    }
  }
  return out;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// "2026-09-30" / "2026-09-30T10:00:00Z" -> "Sep 2026"; "2014" -> "2014"; otherwise "".
export function formatMonthYear(value) {
  const s = str(value);
  const m = /^(\d{4})-(\d{2})/.exec(s);
  if (m) {
    const mi = Number(m[2]) - 1;
    return mi >= 0 && mi < 12 ? `${MONTHS[mi]} ${m[1]}` : m[1];
  }
  const y = /^(\d{4})$/.exec(s);
  return y ? y[1] : "";
}

export function formatDay(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(str(value));
  if (!m) return formatMonthYear(value);
  const mi = Number(m[2]) - 1;
  return mi >= 0 && mi < 12 ? `${Number(m[3])} ${MONTHS[mi]} ${m[1]}` : m[1];
}

export function formatElapsed(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function firstSentence(text) {
  const t = str(text).trim();
  if (!t) return "";
  const m = /^(.+?[.!?])(?=\s+["“(]?[A-Z0-9])/s.exec(t);
  return (m ? m[1] : t).trim();
}

// ---------- flags ----------

const NONE = /^none identified\.?$/i;

// "sentence [URL]" / "sentence [URL1] [URL2]" -> {text, urls}
export function parseFlag(flag) {
  const s = str(flag).trim();
  const m = /^(.*?)((?:\s*\[[^\[\]\s]+\])+)\s*$/s.exec(s);
  if (!m) return { text: s, urls: [] };
  const urls = [...m[2].matchAll(/\[([^\[\]\s]+)\]/g)].map((x) => x[1]);
  return { text: m[1].trim(), urls };
}

function stripSlash(u) {
  return str(u).replace(/\/+$/, "");
}

export function findEvidence(evidence, url) {
  const list = Array.isArray(evidence) ? evidence : [];
  let hits = list.filter((e) => e && e.url === url);
  if (!hits.length) hits = list.filter((e) => e && stripSlash(e.url) === stripSlash(url));
  return hits.find((e) => e.verified) || hits[0] || null;
}

export function buildFlags(verdict) {
  const v = verdict || {};
  const groups = [
    { level: "red", title: "Red flags", items: v.flags_red },
    { level: "yellow", title: "Yellow flags", items: v.flags_yellow },
    { level: "green", title: "Green flags", items: v.flags_green },
  ];
  return groups
    .map((g) => ({
      level: g.level,
      title: g.title,
      flags: (Array.isArray(g.items) ? g.items : [])
        .filter((f) => str(f).trim() && !NONE.test(str(f).trim()))
        .map((f) => {
          const { text, urls } = parseFlag(f);
          const sources = urls.map((url) => {
            const ev = findEvidence(v.evidence, url);
            return {
              url,
              href: safeHref(url),
              domain: domainOf(url) || url,
              archived: isArchive(url),
              quote: ev ? str(ev.quote) : "",
              asOf: ev ? str(ev.as_of) : "",
              verified: Boolean(ev && ev.verified),
            };
          });
          return { level: g.level, text, sources };
        }),
    }))
    .filter((g) => g.flags.length);
}

// ---------- key facts ----------

export function popularityBucket(rank) {
  const r = Number(rank);
  if (!Number.isFinite(r) || r <= 0) return "";
  const up = (n, step) => Math.ceil(n / step) * step;
  if (r <= 1000) return `Top ${up(r, 100) >= 1000 ? "1k" : up(r, 100)}`;
  if (r <= 10000) return `Top ${up(r, 1000) / 1000}k`;
  if (r <= 100000) return `Top ${up(r, 10000) / 1000}k`;
  if (r <= 1000000) return `Top ${up(r, 100000) / 1000}k`;
  return `Top ${up(r, 1000000) / 1000000}M`;
}

function evBySignal(evidence, ...signals) {
  const list = Array.isArray(evidence) ? evidence : [];
  for (const s of signals) {
    const hits = list.filter((e) => e && e.signal === s);
    const pick = hits.find((e) => e.verified) || hits[0];
    if (pick) return pick;
  }
  return null;
}

function yearOf(ev) {
  const v = str(ev.value);
  if (/^\d{4}$/.test(v)) return v;
  const m = /^(\d{4})/.exec(str(ev.as_of)) || /^(\d{4})/.exec(v);
  return m ? m[1] : "";
}

export function buildTiles(verdict) {
  const ev = (verdict && verdict.evidence) || [];
  const tiles = [];
  const add = (label, value, e) => {
    if (value) tiles.push({ label, value, url: str(e.url), href: safeHref(e.url), domain: domainOf(e.url) });
  };

  const age = evBySignal(ev, "domain_age_years");
  if (age) {
    const n = Number(age.value);
    if (Number.isFinite(n)) add("Domain age", n < 1 ? "< 1 yr" : `${Math.floor(n)} ${Math.floor(n) === 1 ? "yr" : "yrs"}`, age);
  }
  const wb = evBySignal(ev, "wayback_first_snapshot");
  if (wb) add("First archived", yearOf(wb), wb);
  const tr = evBySignal(ev, "tranco_rank");
  if (tr) add("Popularity", popularityBucket(tr.value), tr);
  const rel = evBySignal(ev, "release_recent", "github_release", "latest_dated_entry");
  if (rel) add("Last release", formatMonthYear(rel.as_of) || formatMonthYear(rel.value), rel);
  const co = evBySignal(ev, "github_contributors", "contributors", "single_maintainer");
  if (co) {
    const n = Number(co.value);
    if (Number.isFinite(n) && n > 0) add("Contributors", n >= 100 ? "100+" : String(n), co);
  }
  return tiles.slice(0, 5);
}

// ---------- couldn't check ----------

export function buildCouldntCheck(verdict) {
  const checks = (verdict && verdict.checks) || [];
  return checks
    .filter((c) => c && c.status === "error")
    .map((c) => ({
      what: humanizeSignal(c.signal),
      why: humanizeNote(c.note) || "no answer",
      scope: str(c.scope),
    }));
}

export function summaryText(verdict, url) {
  const v = verdict || {};
  const lines = [`${str(v.overall)}: ${str(v.product) || domainOf(url)}`];
  const s = firstSentence(v.reasoning);
  if (s) lines.push(s);
  for (const g of buildFlags(v)) {
    lines.push("", g.title);
    for (const f of g.flags) lines.push(`- ${f.text}${f.sources.length ? ` (${f.sources.map((x) => x.url).join(", ")})` : ""}`);
  }
  if (url || v.url) lines.push("", str(url || v.url));
  return lines.join("\n");
}

// ---------- live run state ----------

export function createRunState(runId = "") {
  return {
    runId,
    url: "",
    domain: "",
    startedTs: null,
    endedTs: null,
    lastSeq: 0,
    phases: Object.fromEntries(PHASES.map((p) => [p.key, "pending"])),
    phaseLabel: "",
    activePhase: null,
    identity: null,
    rows: [],
    counters: { sources: 0, findings: 0, couldnt: 0 },
    draft: null,
    citations: { checked: 0, ok: 0 },
    citedUrls: new Set(),
    verdict: null,
    csvRow: null,
    durationMs: null,
    error: null,
    status: "running", // running | done | error
    seq: 0, // row creation counter
  };
}

function newRow(state, fields) {
  state.seq += 1;
  const row = {
    key: fields.id ? `s:${fields.id}` : `f:${state.seq}`,
    order: state.seq,
    id: null,
    kind: "vendor",
    collector: "",
    url: "",
    domain: "",
    asking: "",
    state: "fetching", // fetching | done | error
    httpStatus: null,
    cached: false,
    error: null,
    finding: null,
    ...fields,
  };
  state.rows.push(row);
  return row;
}

// Row matcher: same source_url first, then most recent row of the same domain, both without a finding yet.
export function matchRow(rows, finding) {
  const free = rows.filter((r) => !r.finding && r.kind !== "search");
  const url = str(finding.sourceUrl ?? finding.source_url);
  const dom = str(finding.domain);
  if (url) {
    for (let i = free.length - 1; i >= 0; i--) if (free[i].url === url) return free[i];
  }
  if (dom) {
    for (let i = free.length - 1; i >= 0; i--) if (free[i].domain === dom) return free[i];
  }
  return null;
}

function cleanFinding(e) {
  return {
    collector: str(e.collector),
    signal: str(e.signal),
    label: str(e.label),
    value: e.value,
    status: ["found", "not_found", "error"].includes(e.status) ? e.status : "found",
    polarity: ["+", "-", "neutral"].includes(e.polarity) ? e.polarity : "neutral",
    severity: ["info", "yellow", "red"].includes(e.severity_hint) ? e.severity_hint : "info",
    section: SECTIONS.includes(e.section) ? e.section : null,
    sourceUrl: str(e.source_url),
    domain: str(e.domain),
    quote: str(e.quote),
    asOf: str(e.as_of),
    verified: Boolean(e.verified),
    note: str(e.note),
    scope: str(e.scope),
  };
}

// Mutates and returns state. Duplicate or stale events (seq <= lastSeq) are ignored.
export function applyEvent(state, e) {
  if (!e || typeof e !== "object") return state;
  const seq = Number(e.seq);
  if (Number.isFinite(seq) && seq > 0) {
    if (seq <= state.lastSeq) return state;
    state.lastSeq = seq;
  }
  const ts = Number(e.ts);
  if (Number.isFinite(ts) && state.startedTs === null) state.startedTs = ts;

  switch (e.type) {
    case "run.started":
      state.url = str(e.url);
      state.domain = str(e.domain) || domainOf(e.url);
      if (e.run_id && !state.runId) state.runId = str(e.run_id);
      break;
    case "phase.started": {
      const key = str(e.phase);
      if (key in state.phases) {
        // Anything before this phase is done by definition.
        for (const p of PHASES) {
          if (p.key === key) break;
          state.phases[p.key] = "done";
        }
        state.phases[key] = "active";
        state.activePhase = key;
      }
      state.phaseLabel = str(e.label);
      break;
    }
    case "phase.done": {
      const key = str(e.phase);
      if (key in state.phases) state.phases[key] = "done";
      if (state.activePhase === key) state.activePhase = null;
      break;
    }
    case "identity":
      state.identity = {
        product: str(e.product),
        description: str(e.description),
        vendor: str(e.vendor),
        parent: str(e.parent),
        category: str(e.category),
        domain: str(e.domain),
        finalUrl: str(e.final_url),
        confidence: str(e.confidence),
      };
      if (!state.domain) state.domain = str(e.domain);
      break;
    case "source.fetching": {
      state.counters.sources += 1;
      const kind = str(e.kind) || "vendor";
      newRow(state, {
        id: str(e.id),
        kind,
        collector: str(e.collector),
        url: str(e.url),
        domain: kind === "search" ? "" : str(e.domain) || domainOf(e.url),
        asking: str(e.asking),
      });
      break;
    }
    case "source.done": {
      const row = state.rows.find((r) => r.id && r.id === str(e.id));
      if (row) {
        row.httpStatus = Number.isFinite(Number(e.http_status)) && e.http_status !== null ? Number(e.http_status) : null;
        row.cached = Boolean(e.cached);
        row.error = e.error ? humanizeNote(e.error) : null;
        row.state = row.error ? "error" : "done";
      }
      break;
    }
    case "finding": {
      const f = cleanFinding(e);
      if (f.status === "found") state.counters.findings += 1;
      if (f.status === "error") state.counters.couldnt += 1;
      if (f.sourceUrl) state.citedUrls.add(f.sourceUrl);
      let row = matchRow(state.rows, f);
      if (!row) {
        row = newRow(state, {
          kind: "finding",
          collector: f.collector,
          url: f.sourceUrl,
          domain: f.domain,
          asking: "",
          state: "done",
        });
      }
      row.finding = f;
      break;
    }
    case "verdict.draft":
      state.draft = str(e.overall);
      break;
    case "citation.checked":
      state.citations.checked += 1;
      if (e.ok) state.citations.ok += 1;
      break;
    case "run.done":
      state.verdict = e.verdict && typeof e.verdict === "object" ? e.verdict : null;
      state.csvRow = Array.isArray(e.csv_row) ? e.csv_row.map(str) : null;
      state.durationMs = Number.isFinite(Number(e.duration_ms)) ? Number(e.duration_ms) : null;
      for (const p of PHASES) state.phases[p.key] = "done";
      state.activePhase = null;
      state.status = "done";
      state.endedTs = Number.isFinite(ts) ? ts : state.endedTs;
      break;
    case "run.error":
      state.error = { message: str(e.message) || "Something went wrong", phase: str(e.phase) };
      state.status = "error";
      if (state.activePhase) state.phases[state.activePhase] = "error";
      state.endedTs = Number.isFinite(ts) ? ts : state.endedTs;
      break;
    default:
      break;
  }
  return state;
}

export function sectionOf(row) {
  if (row.finding && row.finding.section) return row.finding.section;
  return NEUTRAL_SECTION;
}

// Rows grouped in fixed order; empty groups dropped. "Sources" (not resolved into a finding yet) goes last.
export function groupRows(state) {
  const order = [...SECTIONS, NEUTRAL_SECTION];
  const map = new Map(order.map((s) => [s, []]));
  for (const r of state.rows) map.get(sectionOf(r)).push(r);
  return order.filter((s) => map.get(s).length).map((s) => ({ section: s, rows: map.get(s) }));
}

// Presentation model of one row: what the row component draws. Pure.
export function rowView(row) {
  const f = row.finding;
  const isSearch = row.kind === "search";
  const title = isSearch ? "Web search" : row.domain || (f ? humanizeSignal(f.signal) : "Source");
  let line = row.asking || (isSearch ? "" : "Reading the page");
  let glyph = "fetching";
  let tone = "neutral";
  let status = "";
  if (f) {
    if (f.status === "found") {
      glyph = "found";
      tone = f.polarity === "+" ? "green" : f.polarity === "-" ? (f.severity === "red" ? "red" : "yellow") : "neutral";
      line = f.label || humanizeSignal(f.signal);
    } else if (f.status === "not_found") {
      glyph = "not_found";
      line = row.domain ? humanizeSignal(f.signal) : f.scope || humanizeSignal(f.collector);
      status = "Checked — not there";
    } else {
      glyph = "error";
      tone = "yellow";
      const why = humanizeNote(f.note);
      line = row.domain ? humanizeSignal(f.signal) : f.scope || humanizeSignal(f.collector);
      status = why ? `Couldn't check — ${why}` : "Couldn't check";
    }
  } else if (row.state === "error") {
    glyph = "error";
    tone = "yellow";
    status = `Couldn't check — ${row.error}`;
  } else if (row.state === "done") {
    glyph = "done";
    status = row.httpStatus ? String(row.httpStatus) : "";
  }
  return {
    key: row.key,
    title,
    line,
    status,
    glyph,
    tone,
    isSearch,
    domain: isSearch ? "" : row.domain,
    cached: Boolean(row.cached),
    href: safeHref(f && f.sourceUrl ? f.sourceUrl : isSearch ? "" : row.url),
    archived: isArchive(row.url || (f && f.sourceUrl)),
  };
}

export function counterText(c) {
  const n = (x, one, many) => `${x} ${x === 1 ? one : many}`;
  return `${n(c.sources, "source", "sources")} · ${n(c.findings, "finding", "findings")} · ${c.couldnt} couldn't check`;
}

export function liveStatusText(state) {
  if (state.status === "error") return "";
  if (state.activePhase === "verify" || (state.citations.checked && state.status === "running" && state.phases.verify !== "done")) {
    const total = Math.max(state.citedUrls.size, state.citations.checked);
    return `Verifying sources ${state.citations.checked}/${total}`;
  }
  if (state.activePhase === "judge" || (state.draft && state.phases.verify === "pending")) return "Weighing the evidence…";
  if (state.activePhase === "write") return "Writing the verdict…";
  return state.phaseLabel ? `${state.phaseLabel}…`.replace(/……$/, "…") : "Starting…";
}

export function verdictTone(overall) {
  const o = str(overall).toLowerCase();
  return o === "green" || o === "yellow" || o === "red" ? o : "neutral";
}
