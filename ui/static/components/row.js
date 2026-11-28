// One live-feed row. The <li> is created once (that is when it animates in) and patched in place afterwards.
import { h, replace } from "../dom.js";
import { favicon, searchMark, tag } from "./chip.js";
import { glyph } from "./glyph.js";
import { groupRows, rowView } from "../state.js";

function sig(v) {
  return [v.title, v.line, v.status, v.glyph, v.tone, v.cached, v.href].join("|");
}

function content(v) {
  const lead = v.isSearch ? searchMark(28) : favicon(v.domain, 28);
  const lineEl = h(
    "span",
    { class: "row-line" },
    v.glyph === "found" ? glyph("found", v.tone, 12) : null,
    h("span", { class: "row-line-text" }, v.line),
  );
  const statusEl =
    v.glyph === "fetching"
      ? h("span", { class: "row-status" }, glyph("fetching"), h("span", { class: "sr-only" }, "Checking"))
      : v.glyph === "not_found" || v.glyph === "error"
        ? h("span", { class: `row-status row-status-${v.glyph} tone-${v.tone}` }, glyph(v.glyph, v.glyph === "error" ? "yellow" : "neutral", 12),
          h("span", { class: "row-status-text" }, v.status))
        : null;
  const main = h(
    "span",
    { class: "row-main" },
    h("span", { class: "row-title" }, h("span", { class: "row-domain" }, v.title), v.cached ? tag("cached") : null, v.archived && v.glyph !== "fetching" ? tag("Archived") : null),
    lineEl,
    statusEl && v.glyph !== "fetching" ? statusEl : null,
  );
  const right = v.glyph === "fetching" ? statusEl : null;
  return [lead, main, right];
}

export function createRow(v, { animate = true } = {}) {
  const li = h("li", { class: `row${animate ? " row-enter" : ""}`, dataset: { key: v.key } });
  fill(li, v);
  li.dataset.sig = sig(v);
  return li;
}

function fill(li, v) {
  // Resolved rows with a source become links; fetching rows stay inert.
  const inner = v.href && v.glyph !== "fetching"
    ? h("a", { class: "row-inner", href: v.href, target: "_blank", rel: "noopener noreferrer" }, content(v))
    : h("div", { class: "row-inner" }, content(v));
  replace(li, inner);
}

export function updateRow(li, v) {
  const next = sig(v);
  if (li.dataset.sig === next) return false;
  li.dataset.sig = next;
  fill(li, v);
  li.classList.add("row-resolved");
  return true;
}

// Frozen copy of a feed (for "How we got here"): same rows, no motion.
export function staticFeed(state) {
  const groups = groupRows(state);
  if (!groups.length) return h("p", { class: "muted" }, "No sources were recorded for this run.");
  return h("div", { class: "feed feed-static" }, groups.map((g) =>
    h("section", { class: "group" },
      h("h3", { class: "label" }, g.section),
      h("ul", { class: "rows" }, g.rows.map((r) => createRow(rowView(r), { animate: false }))))));
}
