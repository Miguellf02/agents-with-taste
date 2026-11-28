// Inline SVG icons on a 20px grid, 1.5px stroke. Path data is static and local.
import { s } from "../dom.js";

const PATHS = {
  arrowUp: ["M10 15.5V4.5", "M5 9.5l5-5 5 5"],
  arrowRight: ["M4.5 10h11", "M10.5 5l5 5-5 5"],
  arrowLeft: ["M15.5 10h-11", "M9.5 5l-5 5 5 5"],
  arrowDown: ["M10 4.5v11", "M5 10.5l5 5 5-5"],
  search: ["M8.75 14.5a5.75 5.75 0 1 0 0-11.5 5.75 5.75 0 0 0 0 11.5z", "M13 13l4 4"],
  external: ["M8 5H5.5A1.5 1.5 0 0 0 4 6.5v8A1.5 1.5 0 0 0 5.5 16h8a1.5 1.5 0 0 0 1.5-1.5V12", "M11 4h5v5", "M16 4l-7 7"],
  download: ["M10 3.5v9", "M6 9l4 4 4-4", "M4 16.5h12"],
  copy: ["M7 7V5.5A1.5 1.5 0 0 1 8.5 4h6A1.5 1.5 0 0 1 16 5.5v6a1.5 1.5 0 0 1-1.5 1.5H13", "M4 8.5A1.5 1.5 0 0 1 5.5 7h6A1.5 1.5 0 0 1 13 8.5v6a1.5 1.5 0 0 1-1.5 1.5h-6A1.5 1.5 0 0 1 4 14.5z"],
  check: ["M4.5 10.5l3.5 3.5 7.5-8"],
  plus: ["M10 4.5v11", "M4.5 10h11"],
  chevron: ["M7.5 5l5 5-5 5"],
  list: ["M7 5.5h9", "M7 10h9", "M7 14.5h9", "M4 5.5h.01", "M4 10h.01", "M4 14.5h.01"],
  sun: ["M10 13.25a3.25 3.25 0 1 0 0-6.5 3.25 3.25 0 0 0 0 6.5z", "M10 2.5v1.5", "M10 16v1.5", "M2.5 10H4", "M16 10h1.5", "M4.7 4.7l1.06 1.06", "M14.24 14.24l1.06 1.06", "M4.7 15.3l1.06-1.06", "M14.24 5.76l1.06-1.06"],
  moon: ["M16 11.5A6.5 6.5 0 0 1 8.5 4a6.5 6.5 0 1 0 7.5 7.5z"],
  system: ["M3.5 5.5A1.5 1.5 0 0 1 5 4h10a1.5 1.5 0 0 1 1.5 1.5v7A1.5 1.5 0 0 1 15 14H5a1.5 1.5 0 0 1-1.5-1.5z", "M7.5 17h5", "M10 14v3"],
  globe: ["M10 17a7 7 0 1 0 0-14 7 7 0 0 0 0 14z", "M3 10h14", "M10 3c2 2.2 2.8 4.6 2.8 7s-.8 4.8-2.8 7c-2-2.2-2.8-4.6-2.8-7S8 5.2 10 3z"],
  file: ["M11 3.5H6.5A1.5 1.5 0 0 0 5 5v10a1.5 1.5 0 0 0 1.5 1.5h7A1.5 1.5 0 0 0 15 15V7.5z", "M11 3.5v4h4"],
};

export function icon(name, { size = 20, label = null, cls = "" } = {}) {
  const el = s("svg", {
    viewBox: "0 0 20 20",
    width: size,
    height: size,
    fill: "none",
    stroke: "currentColor",
    "stroke-width": 1.5,
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    class: `icon ${cls}`.trim(),
    "aria-hidden": label ? null : "true",
    role: label ? "img" : null,
    "aria-label": label,
    focusable: "false",
  });
  for (const d of PATHS[name] || []) el.appendChild(s("path", { d }));
  return el;
}
