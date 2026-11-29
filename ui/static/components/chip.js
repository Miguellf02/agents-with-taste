// Favicons (with an intentional monogram fallback), tags and chips.
import { h } from "../dom.js";
import { glyph } from "./glyph.js";
import { icon } from "./icons.js";
import { formatDay, str, verdictTone } from "../state.js";

const faviconCache = new Map(); // domain -> "ok" | "fail" | Promise<boolean>

function cleanDomain(domain) {
  const d = str(domain).trim().toLowerCase();
  return /^[a-z0-9.-]+$/.test(d) && d.includes(".") ? d : "";
}

function loadFavicon(domain) {
  if (faviconCache.has(domain)) {
    const v = faviconCache.get(domain);
    return v instanceof Promise ? v : Promise.resolve(v === "ok");
  }
  const p = new Promise((resolve) => {
    const img = new Image();
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    img.onload = () => {
      // DuckDuckGo answers tiny placeholders for unknown sites; treat < 8px as missing.
      const ok = img.naturalWidth >= 8;
      faviconCache.set(domain, ok ? "ok" : "fail");
      resolve(ok);
    };
    img.onerror = () => {
      faviconCache.set(domain, "fail");
      resolve(false);
    };
    img.src = faviconUrl(domain);
  });
  faviconCache.set(domain, p);
  return p;
}

function faviconUrl(domain) {
  return `https://icons.duckduckgo.com/ip3/${encodeURIComponent(domain)}.ico`;
}

function monogramLetter(domain) {
  const d = str(domain).replace(/^www\./, "");
  const m = /[a-z0-9]/i.exec(d);
  return m ? m[0].toUpperCase() : "·";
}

// size in px: 16 (chips), 28 (rows), 40 (identity)
export function favicon(domain, size = 28) {
  return null; // sin favicons: la fuente se nombra por su dominio
}

export function faviconImage(domain, size = 28) {
  const d = cleanDomain(domain);
  const box = h("span", { class: `fav fav-${size}`, "aria-hidden": "true" });
  box.appendChild(h("span", { class: "fav-mono" }, monogramLetter(d || domain)));
  // Dominios reservados (ejemplos, pruebas): el servicio de favicons devuelve un icono genérico, mejor el monograma.
  if (!d || /\.(example|test|invalid|localhost)$/.test(d)) return box;
  const show = () => {
    const img = h("img", { src: faviconUrl(d), alt: "", width: size, height: size, referrerpolicy: "no-referrer", decoding: "async" });
    box.replaceChildren(img);
    box.classList.add("has-img");
  };
  const cached = faviconCache.get(d);
  if (cached === "ok") show();
  else if (cached !== "fail") loadFavicon(d).then((ok) => ok && show());
  return box;
}

export function searchMark(size = 28) {
  return null;
}

export function searchIcon(size = 28) {
  return h("span", { class: `fav fav-${size} fav-search`, "aria-hidden": "true" }, icon("search", { size: size <= 16 ? 12 : 16 }));
}

export function tag(text, cls = "") {
  return h("span", { class: `tag ${cls}`.trim() }, text);
}

// Source chip used on flag cards: favicon + domain + as_of + verified/unverified (+ Archived).
export function sourceChip(src, { asLink = false } = {}) {
  const inner = [
    favicon(src.domain, 16),
    h("span", { class: "chip-domain" }, src.domain),
    src.asOf ? h("span", { class: "chip-meta" }, formatDay(src.asOf)) : null,
    src.verified
      ? h("span", { class: "chip-verified" }, icon("check", { size: 12 }), "verified")
      : h("span", { class: "chip-unverified" }, "unverified"),
    src.archived ? tag("Archived") : null,
  ];
  if (asLink && src.href) {
    return h("a", { class: "chip chip-source chip-link", href: src.href, target: "_blank", rel: "noopener noreferrer" }, inner);
  }
  return h("span", { class: "chip chip-source" }, inner);
}

export function verdictDot(overall, size = 10) {
  const tone = verdictTone(overall);
  return glyph(tone === "neutral" ? "not_found" : "dot", tone, size);
}

// Recent-run chip on the idle screen.
export function runChip(item, onOpen) {
  const tone = verdictTone(item.overall);
  return h(
    "a",
    {
      class: "chip chip-run",
      href: `/run/${encodeURIComponent(str(item.run_id))}`,
      onclick: (ev) => {
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button !== 0) return;
        ev.preventDefault();
        onOpen(item);
      },
    },
    favicon(item.domain, 16),
    h("span", { class: "chip-domain" }, str(item.domain)),
    h("span", { class: `chip-verdict tone-${tone}` }, verdictDot(item.overall, 10), h("span", null, str(item.overall) || "—")),
  );
}
