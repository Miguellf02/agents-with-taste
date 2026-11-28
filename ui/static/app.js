// Entry point: theme, routing, and the fixture harness (?fixture=1).
import { h, replace } from "./dom.js";
import { icon } from "./components/icons.js";
import { mountIdle } from "./views/idle.js";
import { mountRun } from "./views/live.js";
import { mountBatch } from "./views/batch.js";

const params = new URLSearchParams(location.search);
const FIXTURE = params.get("fixture") === "1";

// ---------- theme ----------
const THEME_KEY = "taste-theme";
const THEMES = ["system", "light", "dark"];
const THEME_LABEL = { system: "System", light: "Light", dark: "Dark" };
const THEME_ICON = { system: "system", light: "sun", dark: "moon" };

function readTheme() {
  try {
    const t = localStorage.getItem(THEME_KEY);
    return THEMES.includes(t) ? t : "system";
  } catch {
    return "system";
  }
}

function applyTheme(t) {
  if (t === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
  try {
    localStorage.setItem(THEME_KEY, t);
  } catch {
    /* private mode: theme still applies for this page */
  }
}

function themeButton() {
  let current = readTheme();
  const btn = h("button", { type: "button", class: "theme-toggle", "aria-label": "" });
  const paint = () => {
    const next = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
    replace(btn, icon(THEME_ICON[current], { size: 16 }), h("span", { class: "theme-label" }, THEME_LABEL[current]));
    btn.setAttribute("aria-label", `Theme: ${THEME_LABEL[current]}. Switch to ${THEME_LABEL[next]}`);
    btn.title = `Theme: ${THEME_LABEL[current]}`;
  };
  btn.addEventListener("click", () => {
    current = THEMES[(THEMES.indexOf(current) + 1) % THEMES.length];
    applyTheme(current);
    paint();
  });
  paint();
  return btn;
}

// ---------- fixture ----------
let fixtureCache = null;
async function loadFixture() {
  if (!fixtureCache) {
    fixtureCache = fetch("/static/fixture-events.json")
      .then((r) => (r.ok ? r.json() : []))
      .then((list) => (Array.isArray(list) ? list : []))
      .catch(() => []);
  }
  return fixtureCache;
}

// ---------- routing ----------
const root = document.getElementById("app");
let cleanup = null;
let fixtureRoute = FIXTURE ? "/run/demo" : null;

function currentPath() {
  return FIXTURE ? fixtureRoute : location.pathname;
}

function route() {
  if (cleanup) {
    try {
      cleanup();
    } catch (err) {
      console.error(err);
    }
    cleanup = null;
  }
  const path = currentPath();
  const run = /^\/run\/([^/]+)\/?$/.exec(path);
  const batch = /^\/batch\/([^/]+)\/?$/.exec(path);
  root.className = "";
  replace(root);
  window.scrollTo(0, 0);
  if (run) cleanup = mountRun(root, ctx, { runId: decodeURIComponent(run[1]) });
  else if (batch) cleanup = mountBatch(root, ctx, { batchId: decodeURIComponent(batch[1]) });
  else cleanup = mountIdle(root, ctx);
}

const ctx = {
  fixture: FIXTURE,
  speed: Number(params.get("speed")) || 1,
  loadFixture,
  navigate(path, { replace: rep = false } = {}) {
    if (FIXTURE) fixtureRoute = path;
    else if (location.pathname !== path) {
      if (rep) history.replaceState({}, "", path);
      else history.pushState({}, "", path);
    }
    route();
  },
  path: currentPath,
};

window.addEventListener("popstate", () => {
  if (!FIXTURE) route();
});

document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || ev.defaultPrevented) return;
  const t = ev.target;
  if (t && t.closest && t.closest("details[open] summary")) return;
  if (currentPath() !== "/" && !(t instanceof HTMLInputElement && t.value)) {
    ev.preventDefault();
    ctx.navigate("/");
  }
});

document.getElementById("theme-slot").appendChild(themeButton());
document.getElementById("home-link").addEventListener("click", (ev) => {
  if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
  ev.preventDefault();
  ctx.navigate("/");
});
route();
