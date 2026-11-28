// State 3: the verdict, its evidence, and how we got there.
import { h, replace, reducedMotion } from "../dom.js";
import { icon } from "../components/icons.js";
import { verdictDot } from "../components/chip.js";
import { flagCard } from "../components/flagCard.js";
import { statTiles } from "../components/statTile.js";
import { staticFeed } from "../components/row.js";
import {
  buildCouldntCheck, buildFlags, buildTiles, firstSentence, str, summaryText, verdictTone,
} from "../state.js";

function csvCell(v) {
  const s = str(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function blobLink(label, iconName, data, type, filename) {
  const a = h("a", { class: "btn btn-quiet", download: filename }, icon(iconName, { size: 16 }), label);
  a.href = URL.createObjectURL(new Blob([data], { type }));
  return a;
}

function apiLink(label, iconName, href) {
  return h("a", { class: "btn btn-quiet", href, download: "" }, icon(iconName, { size: 16 }), label);
}

function disclosure(title, count, body) {
  const summary = h("summary", null, h("span", { class: "disclosure-title" }, title),
    count !== null ? h("span", { class: "disclosure-count" }, String(count)) : null,
    icon("chevron", { size: 16, cls: "disclosure-chev" }));
  const d = h("details", { class: "disclosure" }, summary, h("div", { class: "disclosure-body" }, body));
  return d;
}

export function renderResult(root, ctx, { runId, verdict, state = null, url = "", csvRow = null, loadFeed = null }) {
  document.body.dataset.view = "result";
  const v = verdict || {};
  const tone = verdictTone(v.overall);
  const ident = v.context || {};
  const product = str(ident.product_name) || str(v.product);
  const vendor = str(ident.vendor_name) || str(v.vendor);
  const parent = str(ident.parent_company);
  const summary = firstSentence(v.reasoning);

  // Hero
  const hero = h("section", { class: `hero tone-${tone}${reducedMotion() ? "" : " hero-enter"}`, "aria-labelledby": "verdict-word" },
    h("p", { class: "hero-kicker" }, verdictDot(v.overall, 12), h("span", null, "Verdict")),
    h("h1", { id: "verdict-word", class: "hero-word" }, str(v.overall) || "No verdict"),
    summary ? h("p", { class: "hero-summary" }, summary) : null,
    h("p", { class: "hero-who" },
      h("span", { class: "hero-product" }, product || str(url)),
      vendor && vendor !== product ? h("span", null, ` · ${vendor}`) : null,
      parent ? h("span", null, ` · part of ${parent}`) : null),
    v.failed ? h("p", { class: "hero-note" }, "Parts of this check did not complete; the verdict is cautious.") : null);

  // Key facts
  const tiles = buildTiles(v);
  const facts = tiles.length ? h("section", { class: "block" }, h("h2", { class: "label" }, "Key facts"), statTiles(tiles)) : null;

  // Evidence
  const flagGroups = buildFlags(v);
  const evidence = h("section", { class: "block" },
    h("h2", { class: "label" }, "Evidence"),
    flagGroups.length
      ? flagGroups.map((g) => h("div", { class: `flag-group flag-group-${g.level}` },
        h("h3", { class: "flag-group-title" }, verdictDot(g.level, 10), h("span", null, g.title), h("span", { class: "count" }, String(g.flags.length))),
        h("div", { class: "flags" }, g.flags.map(flagCard))))
      : h("p", { class: "muted" }, "No flags were raised."));

  // Reasoning
  const reasoning = str(v.reasoning)
    ? h("section", { class: "block" }, h("h2", { class: "label" }, "Reasoning"), h("p", { class: "reasoning" }, str(v.reasoning)))
    : null;

  // What we couldn't check
  const gaps = buildCouldntCheck(v);
  const gapsEl = gaps.length
    ? disclosure("What we couldn't check", gaps.length, h("ul", { class: "gaps" }, gaps.map((g) =>
      h("li", null, h("span", { class: "gap-what" }, g.what), h("span", { class: "gap-why" }, ` — ${g.why}`),
        g.scope ? h("span", { class: "gap-scope" }, g.scope) : null))))
    : null;

  // How we got here
  const feedSlot = h("div", { class: "feed-slot" });
  const trace = Array.isArray(v.trace) && v.trace.length
    ? h("div", { class: "trace" }, h("h3", { class: "label" }, "Reviewer notes"), h("pre", { class: "trace-lines" }, v.trace.map(str).join("\n")))
    : null;
  const how = disclosure("How we got here", null, [feedSlot, trace]);
  let feedLoaded = false;
  how.addEventListener("toggle", async () => {
    if (!how.open || feedLoaded) return;
    feedLoaded = true;
    if (state) {
      replace(feedSlot, staticFeed(state));
      return;
    }
    if (!loadFeed) return replace(feedSlot, h("p", { class: "muted" }, "The live feed isn't available for this run."));
    replace(feedSlot, h("p", { class: "muted loading" }, h("span", { class: "activity", "aria-hidden": "true" }), "Loading the sources…"));
    const st = await loadFeed();
    replace(feedSlot, st && st.rows.length ? staticFeed(st) : h("p", { class: "muted" }, "The live feed isn't available for this run."));
  });

  // Actions
  const base = `/api/runs/${encodeURIComponent(runId)}`;
  const domain = str(ident.domain) || "run";
  const csv = ctx.fixture
    ? blobLink("Download CSV", "download", (csvRow || []).map(csvCell).join(",") + "\n", "text/csv", `${domain}-verdict.csv`)
    : apiLink("Download CSV", "download", `${base}/csv`);
  const json = ctx.fixture
    ? blobLink("Download JSON", "download", JSON.stringify([v], null, 2), "application/json", `${domain}-verdict.json`)
    : apiLink("Download JSON", "download", `${base}/json`);
  const copyBtn = h("button", { type: "button", class: "btn btn-quiet" }, icon("copy", { size: 16 }), h("span", null, "Copy summary"));
  const copyNote = h("span", { class: "sr-only", "aria-live": "polite" });
  copyBtn.addEventListener("click", async () => {
    const label = copyBtn.querySelector("span");
    try {
      await navigator.clipboard.writeText(summaryText(v, url || v.url));
      label.textContent = "Copied";
      copyNote.textContent = "Summary copied";
    } catch {
      label.textContent = "Couldn't copy";
    }
    setTimeout(() => (label.textContent = "Copy summary"), 1600);
  });
  const newBtn = h("button", { type: "button", class: "btn btn-quiet" }, icon("plus", { size: 16 }), "New check");
  newBtn.addEventListener("click", () => ctx.navigate("/"));
  const actions = h("div", { class: "actions" }, csv, json, copyBtn, newBtn, copyNote);

  // Desktop: three panes (verdict · evidence · reasoning). Narrow screens: the panes dissolve into one column.
  root.appendChild(h("div", { class: "col col-result result-grid" },
    h("div", { class: "res-left" }, hero, facts, actions),
    h("div", { class: "res-mid pane" }, evidence),
    h("div", { class: "res-right pane" }, reasoning, h("div", { class: "block disclosures" }, gapsEl, how))));
  const word = document.getElementById("verdict-word");
  if (word) {
    word.setAttribute("tabindex", "-1");
    word.focus({ preventScroll: true });
  }
}
