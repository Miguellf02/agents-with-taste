// One line of the agent's log: what it asked, what it found, and where. Created once, patched in place.
import { h, replace } from "../dom.js";
import { glyph } from "./glyph.js";
import { rowView } from "../state.js";

function sig(v) {
  return [v.title, v.line, v.status, v.glyph, v.tone, v.href].join("|");
}

function mark(v) {
  if (v.glyph === "fetching") return h("span", { class: "activity", "aria-hidden": "true" });
  if (v.glyph === "found") return glyph("found", v.tone, 10);
  if (v.glyph === "not_found") return glyph("not_found", "neutral", 10);
  if (v.glyph === "error") return glyph("error", "yellow", 10);
  return glyph("done", "neutral", 10);
}

function text(v) {
  if (v.isSearch) return [h("span", { class: "muted" }, "Web search: "), v.line ? `“${v.line}”` : ""];
  if (v.glyph === "not_found" || v.glyph === "error") return [v.line, h("span", { class: "muted" }, ` — ${v.status}`)];
  return [v.line];
}

const STATUS_WORD = { found: "found", not_found: "checked, not there", error: "couldn't check", fetching: "in progress", done: "read" };

function content(v) {
  const src = v.domain
    ? v.href && v.glyph !== "fetching"
      ? h("a", { href: v.href, target: "_blank", rel: "noopener noreferrer" }, v.domain, h("span", { class: "ext", "aria-hidden": "true" }, "↗"))
      : h("span", null, v.domain)
    : null;
  return [
    h("span", { class: "lrow-mark" }, mark(v), h("span", { class: "sr-only" }, STATUS_WORD[v.glyph] || "")),
    h("span", { class: "lrow-text" }, text(v)),
    h("span", { class: "lrow-src" }, src),
  ];
}

export function createRow(v) {
  const li = h("li", { class: "lrow", dataset: { key: v.key, glyph: v.glyph } });
  replace(li, content(v));
  li.dataset.sig = sig(v);
  return li;
}

export function updateRow(li, v) {
  const next = sig(v);
  if (li.dataset.sig === next) return false;
  li.dataset.sig = next;
  li.dataset.glyph = v.glyph;
  replace(li, content(v));
  return true;
}

// Frozen copy of the log (for "Agent log" on the result page).
export function staticFeed(state) {
  if (!state.rows.length) return h("p", { class: "muted" }, "No requests were recorded for this run.");
  return h("ol", { class: "log" }, state.rows.map((r) => createRow(rowView(r))));
}
