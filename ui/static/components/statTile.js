// Key-fact tile: label, number, and the source it came from.
import { h, extLink } from "../dom.js";

export function statTile(t) {
  return extLink(
    t.href,
    { class: "tile", "aria-label": `${t.label}: ${t.value}${t.domain ? ` (source: ${t.domain})` : ""}` },
    h("span", { class: "tile-label" }, t.label),
    h("span", { class: "tile-value" }, t.value),
    t.domain ? h("span", { class: "tile-source" }, t.domain) : null,
  );
}

export function statTiles(tiles) {
  if (!tiles.length) return null;
  return h("div", { class: "tiles", role: "list" }, tiles.map((t) => {
    const el = statTile(t);
    el.setAttribute("role", "listitem");
    return el;
  }));
}
