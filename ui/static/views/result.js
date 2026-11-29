// State 3: the verdict, its evidence, and how we got there.
import { h, replace } from "../dom.js";
import { flagCard } from "../components/flagCard.js";
import { staticFeed } from "../components/row.js";
import {
  buildCouldntCheck, buildFlags, domainOf, firstSentence, safeHref, str, summaryText, verdictTone,
} from "../state.js";

function csvCell(v) {
  const s = str(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function blobLink(label, data, type, filename) {
  const a = h("a", { class: "btn", download: filename }, label);
  a.href = URL.createObjectURL(new Blob([data], { type }));
  return a;
}

function apiLink(label, href) {
  return h("a", { class: "btn", href, download: "" }, label);
}

function disclosure(title, count, body) {
  const summary = h("summary", null, h("span", null, title),
    count !== null ? h("span", { class: "disclosure-count num" }, String(count)) : null);
  return h("details", { class: "disclosure" }, summary, h("div", { class: "disclosure-body" }, body));
}

function axis(name, label) {
  const tone = verdictTone(label);
  return h("div", { class: "axis" },
    h("dt", null, name),
    h("span", { class: `swatch tone-${tone}`, "aria-hidden": "true" }),
    h("dd", { class: `tone-${tone}` }, str(label).toUpperCase() || "—"));
}

export function renderResult(root, ctx, { runId, verdict, state = null, url = "", csvRow = null, loadFeed = null }) {
  document.body.dataset.view = "result";
  const v = verdict || {};
  const tone = verdictTone(v.overall);
  const ident = v.context || {};
  const judge = v.judge || {};
  const product = str(ident.product_name) || str(v.product);
  const vendor = str(ident.vendor_name) || str(v.vendor);
  const parent = str(ident.parent_company);
  const domain = str(ident.registrable_domain) || str(ident.domain) || domainOf(url || v.url);
  const summary = firstSentence(v.reasoning);
  const word = str(v.overall).toUpperCase() || "NO VERDICT";

  // Verdict
  const axes = judge.product_label || judge.company_label
    ? h("dl", { class: "axes" }, judge.product_label ? axis("Product", judge.product_label) : null,
      judge.company_label ? axis("Company", judge.company_label) : null)
    : null;
  const who = [product, vendor && vendor !== product ? vendor : "", parent ? `part of ${parent}` : ""].filter(Boolean).join(" · ");
  const href = safeHref(url || v.url);
  const verdictEl = h("section", { class: `verdict tone-${tone}`, "aria-labelledby": "verdict-word" },
    h("div", { class: "verdict-head" },
      h("h1", { id: "verdict-word", class: `verdict-word tone-${tone}` }, word),
      h("span", { class: "verdict-kicker" }, "Overall verdict")),
    summary ? h("p", { class: "verdict-summary" }, summary) : null,
    axes,
    h("p", { class: "verdict-who" }, who ? `${who} · ` : "",
      href ? h("a", { href, target: "_blank", rel: "noopener noreferrer" }, domain, h("span", { class: "ext", "aria-hidden": "true" }, "↗")) : domain,
      v.runtime_s ? h("span", { class: "num" }, ` · checked in ${Math.round(Number(v.runtime_s))} s`) : null),
    v.failed ? h("p", { class: "verdict-note" }, "Parts of this check did not complete, so the verdict is cautious.") : null);

  // Evidence
  const flagGroups = buildFlags(v);
  const total = flagGroups.reduce((n, g) => n + g.flags.length, 0);
  const evidence = h("section", { class: "section", "aria-labelledby": "ev-title" },
    h("div", { class: "section-head" }, h("h2", { id: "ev-title", class: "label" }, "Evidence"), h("span", { class: "count" }, `${total} reasons, each with its source`)),
    flagGroups.length
      ? flagGroups.map((g) => h("div", { class: "ev-group" },
        h("h3", null, h("span", { class: `swatch tone-${g.level}`, "aria-hidden": "true" }), g.title, h("span", { class: "count num" }, String(g.flags.length))),
        h("ul", { class: "ev-list" }, g.flags.map(flagCard))))
      : h("p", { class: "muted" }, "No flags were raised."));

  // Reasoning
  const reasoning = str(v.reasoning)
    ? h("section", { class: "section" }, h("div", { class: "section-head" }, h("h2", { class: "label" }, "Reasoning")),
      h("p", { class: "reasoning" }, str(v.reasoning)))
    : null;

  // What could not be checked
  const gaps = buildCouldntCheck(v);
  const gapsEl = gaps.length
    ? disclosure("Not checked", gaps.length, h("ul", { class: "gaps" }, gaps.map((g) =>
      h("li", null, h("span", { class: "gap-what" }, g.what), h("span", { class: "gap-why" }, ` — ${g.why}`),
        g.scope ? h("span", { class: "gap-scope" }, g.scope) : null))))
    : null;

  // Agent log
  const feedSlot = h("div", { class: "feed-slot" });
  const trace = Array.isArray(v.trace) && v.trace.length ? h("pre", { class: "trace-lines" }, v.trace.map(str).join("\n")) : null;
  const how = disclosure("Agent log", null, [feedSlot, trace]);
  let feedLoaded = false;
  how.addEventListener("toggle", async () => {
    if (!how.open || feedLoaded) return;
    feedLoaded = true;
    if (state) return replace(feedSlot, staticFeed(state));
    if (!loadFeed) return replace(feedSlot, h("p", { class: "muted" }, "The request log isn't available for this run."));
    replace(feedSlot, h("p", { class: "muted" }, "Loading the request log…"));
    const st = await loadFeed();
    replace(feedSlot, st && st.rows.length ? staticFeed(st) : h("p", { class: "muted" }, "The request log isn't available for this run."));
  });

  // Actions
  const base = `/api/runs/${encodeURIComponent(runId)}`;
  const file = domain || "run";
  const csv = ctx.fixture
    ? blobLink("Download CSV", (csvRow || []).map(csvCell).join(",") + "\n", "text/csv", `${file}-verdict.csv`)
    : apiLink("Download CSV", `${base}/csv`);
  const json = ctx.fixture
    ? blobLink("Download JSON", JSON.stringify([v], null, 2), "application/json", `${file}-verdict.json`)
    : apiLink("Download JSON", `${base}/json`);
  const copyBtn = h("button", { type: "button", class: "btn" }, "Copy summary");
  const copyNote = h("span", { class: "sr-only", "aria-live": "polite" });
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(summaryText(v, url || v.url));
      copyBtn.textContent = "Copied";
      copyNote.textContent = "Summary copied";
    } catch {
      copyBtn.textContent = "Couldn't copy";
    }
    setTimeout(() => (copyBtn.textContent = "Copy summary"), 1600);
  });
  const newBtn = h("button", { type: "button", class: "btn" }, "New check");
  newBtn.addEventListener("click", () => ctx.navigate("/"));
  const actions = h("div", { class: "actions result-actions" }, newBtn, csv, json, copyBtn, copyNote);

  root.appendChild(h("div", { class: "result" }, verdictEl, evidence, reasoning, gapsEl, how, actions));
  const w = document.getElementById("verdict-word");
  if (w) {
    w.setAttribute("tabindex", "-1");
    w.focus({ preventScroll: true });
  }
}
