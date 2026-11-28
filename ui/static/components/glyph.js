// Status glyphs. Always decorative (aria-hidden): the words next to them carry the meaning.
import { s, h } from "../dom.js";

// kind: found | not_found | error | fetching | done | dot ; tone: green | yellow | red | neutral | accent
export function glyph(kind, tone = "neutral", size = 12) {
  const r = size / 2;
  const attrs = {
    viewBox: `0 0 ${size} ${size}`,
    width: size,
    height: size,
    class: `glyph glyph-${kind} tone-${tone}`,
    "aria-hidden": "true",
    focusable: "false",
  };
  if (kind === "fetching") {
    // Tiny activity indicator (12px), never larger than 16px.
    return h("span", { class: "activity", "aria-hidden": "true" });
  }
  if (kind === "found" || kind === "dot") {
    return s("svg", attrs, s("circle", { cx: r, cy: r, r: r - 2, fill: "currentColor" }));
  }
  if (kind === "not_found") {
    return s("svg", attrs, s("circle", { cx: r, cy: r, r: r - 2.25, fill: "none", stroke: "currentColor", "stroke-width": 1.5 }));
  }
  if (kind === "error") {
    return s("svg", attrs, s("circle", {
      cx: r, cy: r, r: r - 2.25, fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-dasharray": "2 1.8",
    }));
  }
  // done (source read, no finding yet): small quiet tick-dot
  return s("svg", attrs, s("circle", { cx: r, cy: r, r: 2, fill: "currentColor" }));
}
