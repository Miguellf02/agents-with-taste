// Flag card. The first source link stretches over the whole card; other sources and "more" sit above it.
import { h } from "../dom.js";
import { sourceChip } from "./chip.js";

export function flagCard(flag) {
  const [first, ...rest] = flag.sources;
  const textEl = first && first.href
    ? h("a", { class: "flag-link", href: first.href, target: "_blank", rel: "noopener noreferrer" }, flag.text)
    : h("span", null, flag.text);

  const quoteSrc = flag.sources.find((x) => x.quote);
  let quote = null;
  if (quoteSrc) {
    const q = h("blockquote", { class: "flag-quote" }, quoteSrc.quote);
    const more = h("button", { type: "button", class: "flag-more", hidden: true, "aria-expanded": "false" }, "more");
    more.addEventListener("click", () => {
      const open = q.classList.toggle("open");
      more.textContent = open ? "less" : "more";
      more.setAttribute("aria-expanded", String(open));
    });
    quote = h("div", { class: "flag-quote-wrap" }, q, more);
    // Only offer "more" when the clamp actually cuts text.
    requestAnimationFrame(() => {
      if (q.scrollHeight > q.clientHeight + 1) more.hidden = false;
    });
  }

  return h(
    "article",
    { class: `flag flag-${flag.level}` },
    h("p", { class: "flag-text" }, textEl),
    quote,
    flag.sources.length
      ? h("div", { class: "flag-sources" },
        first ? sourceChip(first) : null,
        rest.map((src) => sourceChip(src, { asLink: true })))
      : h("div", { class: "flag-sources" }, h("span", { class: "chip chip-source" }, h("span", { class: "chip-unverified" }, "No source cited"))),
  );
}
