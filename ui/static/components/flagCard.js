// One reason: the sentence, then each source as a visible link with its date and whether the quote was found there.
import { h } from "../dom.js";
import { formatDay } from "../state.js";

function source(src) {
  const link = src.href
    ? h("a", { href: src.href, target: "_blank", rel: "noopener noreferrer" }, src.domain, h("span", { class: "ext", "aria-hidden": "true" }, "↗"))
    : h("span", null, src.domain);
  return h("span", { class: "ev-src" },
    link,
    src.archived ? h("span", null, "archived copy") : null,
    src.asOf ? h("time", { datetime: src.asOf }, formatDay(src.asOf)) : null,
    h("span", { class: `ev-check${src.verified ? " ok" : ""}` }, src.verified ? "quote found on page" : "quote not confirmed"));
}

export function flagCard(flag) {
  const quoteSrc = flag.sources.find((x) => x.quote);
  return h("li", { class: "ev" },
    h("span", { class: `swatch tone-${flag.level}`, "aria-hidden": "true" }),
    h("div", null,
      h("p", { class: "ev-text" }, flag.text),
      h("p", { class: "ev-meta" }, flag.sources.length ? flag.sources.map(source) : h("span", null, "No source cited")),
      quoteSrc ? h("blockquote", { class: "ev-quote", title: quoteSrc.quote }, `“${quoteSrc.quote}”`) : null));
}
