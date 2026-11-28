// /run/{id}: live feed while running, result when done. Refresh-safe: GET the run first, then stream or render.
import { h, replace, reducedMotion } from "../dom.js";
import { icon } from "../components/icons.js";
import { favicon, tag } from "../components/chip.js";
import { createPhaseRail } from "../components/phaseRail.js";
import { createRow, updateRow } from "../components/row.js";
import {
  SECTIONS, NEUTRAL_SECTION, applyEvent, counterText, createRunState, domainOf, formatElapsed, liveStatusText,
  rowView, sectionOf, str,
} from "../state.js";
import { openStream, playEvents, getJson, postJson, errorMessage } from "../stream.js";
import { renderResult } from "./result.js";

const GROUP_ORDER = [...SECTIONS, NEUTRAL_SECTION];

// ---------- header pill ----------
export function headerPill(domain) {
  const time = h("span", { class: "pill-time", "aria-label": "Elapsed time" }, "0:00");
  const name = h("span", { class: "pill-domain" }, domain || "…");
  const fav = h("span", { class: "pill-fav" }, favicon(domain, 16));
  const el = h("div", { class: "pill" }, fav, name, time);
  replace(document.getElementById("header-slot"), el);
  return {
    setDomain(d) {
      if (!d || name.textContent === d) return;
      name.textContent = d;
      replace(fav, favicon(d, 16));
    },
    setTime(text) {
      time.textContent = text;
    },
  };
}

// ---------- live view ----------
function buildLive(root) {
  const identity = h("div", { class: "identity-slot" });
  const rail = createPhaseRail();
  const status = h("p", { class: "live-status" }, "Starting…");
  const counter = h("p", { class: "counter", "aria-hidden": "true" }, counterText({ sources: 0, findings: 0, couldnt: 0 }));
  const counterLive = h("p", { class: "sr-only", "aria-live": "polite", "aria-atomic": "true" });
  const banner = h("div", { class: "banner-slot" });
  const feed = h("div", { class: "feed", "aria-label": "Live sources", role: "region" });
  const jump = h("button", { type: "button", class: "jump", hidden: true }, icon("arrowDown", { size: 14 }), "Jump to live");
  const side = h("aside", { class: "live-side pane" }, identity, rail.el, h("div", { class: "strip" }, status, counter), counterLive, banner);
  const col = h("div", { class: "col col-live live-grid" }, side, feed);
  root.append(col, jump);
  return { col, identity, rail, status, counter, counterLive, banner, feed, jump };
}

function identityCard(id) {
  const by = [id.vendor ? `by ${id.vendor}` : "", id.parent ? `part of ${id.parent}` : ""].filter(Boolean).join(" · ");
  return h("div", { class: "identity enter" },
    h("span", { class: "identity-thumb" }, favicon(id.domain, 40)),
    h("div", { class: "identity-text" },
      h("p", { class: "identity-product" }, id.product || id.domain),
      by ? h("p", { class: "identity-by" }, by) : null,
      id.description ? h("p", { class: "identity-desc" }, id.description) : null),
    id.category ? tag(id.category, "tag-cat") : null);
}

export function mountRun(root, ctx, { runId }) {
  document.body.dataset.view = "run";
  let alive = true;
  let source = null;
  let tick = null;
  const pill = headerPill("");
  const state = createRunState(runId);
  let ui = null;
  const rowEls = new Map();
  const groups = new Map();
  let follow = true;
  let liveTimer = null;
  let lastAnnounced = "";
  const t0 = performance.now();

  const elapsedMs = () => {
    if (!ctx.fixture && state.startedTs) {
      const ms = Date.now() - state.startedTs * 1000;
      if (ms >= 0 && ms < 6 * 3600e3) return ms;
    }
    return performance.now() - t0;
  };

  const announce = () => {
    // Throttled: screen readers get the counter at most every 3 s.
    if (liveTimer) return;
    liveTimer = setTimeout(() => {
      liveTimer = null;
      if (!alive || !ui) return;
      const text = counterText(state.counters);
      if (text !== lastAnnounced) ui.counterLive.textContent = lastAnnounced = text;
    }, 3000);
  };

  // Every section panel exists from the start (empty ones show "Waiting…"), so the desktop grid never jumps.
  // On narrow screens CSS hides the empty ones, which keeps the single-column feed as before.
  function buildGroups() {
    for (const section of GROUP_ORDER) {
      const ul = h("ul", { class: "rows" });
      const count = h("span", { class: "group-count" });
      const wrap = h("section", { class: "group empty", dataset: { section } },
        h("h2", { class: "group-head" }, h("span", { class: "label" }, section), count),
        h("p", { class: "group-wait" }, "Waiting…"),
        ul);
      ui.feed.appendChild(wrap);
      // Panel-level follow: stop auto-scrolling a panel once the user scrolls it up.
      const g = { wrap, ul, count, follow: true };
      ul.addEventListener("scroll", () => {
        g.follow = ul.scrollHeight - ul.scrollTop - ul.clientHeight < 24;
      }, { passive: true });
      groups.set(section, g);
    }
  }

  function groupFor(section) {
    return groups.get(section) || groups.get(NEUTRAL_SECTION);
  }

  function syncGroups(touched) {
    for (const g of groups.values()) {
      const n = g.ul.children.length;
      g.wrap.classList.toggle("empty", n === 0);
      g.count.textContent = n ? String(n) : "";
    }
    for (const g of touched) {
      if (g.follow && g.ul.scrollHeight > g.ul.clientHeight) g.ul.scrollTop = g.ul.scrollHeight;
    }
  }

  const isDesktop = () => typeof matchMedia === "function" && matchMedia("(min-width: 1024px)").matches;

  function scrollToLive() {
    window.scrollTo({ top: document.documentElement.scrollHeight, behavior: reducedMotion() ? "auto" : "smooth" });
  }

  function render(e) {
    if (!ui) return;
    pill.setDomain(state.domain);
    ui.rail.update(state.phases);
    if (e.type === "identity" && state.identity) replace(ui.identity, identityCard(state.identity));
    ui.status.textContent = liveStatusText(state);
    ui.status.dataset.mode = state.draft && state.phases.verify === "pending" ? "weighing" : "";
    ui.counter.textContent = counterText(state.counters);
    announce();

    let added = false;
    const touched = new Set();
    for (const row of state.rows) {
      const v = rowView(row);
      const g = groupFor(sectionOf(row));
      let li = rowEls.get(row.key);
      if (!li) {
        li = createRow(v, { animate: !reducedMotion() });
        rowEls.set(row.key, li);
        g.ul.appendChild(li);
        touched.add(g);
        added = true;
      } else {
        updateRow(li, v);
        if (li.parentNode !== g.ul) {
          g.ul.appendChild(li);
          touched.add(g);
        }
      }
    }
    syncGroups(touched);
    if (added && !isDesktop()) {
      if (follow) requestAnimationFrame(scrollToLive);
      else ui.jump.hidden = false;
    }
  }

  function showError() {
    const msg = state.error ? state.error.message : "The check stopped.";
    const retry = h("button", { type: "button", class: "btn" }, "Try again");
    retry.addEventListener("click", async () => {
      if (!state.url || ctx.fixture) return ctx.navigate(ctx.path());
      retry.disabled = true;
      const r = await postJson("/api/runs", { url: state.url });
      if (r.ok && r.data && r.data.run_id) ctx.navigate(`/run/${encodeURIComponent(String(r.data.run_id))}`);
      else {
        retry.disabled = false;
        retry.textContent = errorMessage(r, "Couldn't restart");
      }
    });
    const home = h("button", { type: "button", class: "btn btn-quiet" }, "New check");
    home.addEventListener("click", () => ctx.navigate("/"));
    replace(ui.banner, h("div", { class: "banner", role: "alert" },
      h("p", { class: "banner-title" }, "This check stopped early"),
      h("p", { class: "banner-text" }, msg),
      h("p", { class: "banner-text muted" }, "Everything gathered so far is below."),
      h("div", { class: "banner-actions" }, retry, home)));
    ui.status.textContent = "";
  }

  function finish() {
    clearInterval(tick);
    const ms = state.durationMs ?? elapsedMs();
    pill.setTime(formatElapsed(ms));
    if (state.verdict) {
      const go = () => {
        if (!alive) return;
        // Calm cross-fade: live panes fade out, result panes fade in; the header stays put.
        if (ui && !reducedMotion()) {
          ui.col.classList.add("leaving");
          setTimeout(show, 200);
        } else show();
      };
      const show = () => {
        if (!alive) return;
        replace(root);
        renderResult(root, ctx, { runId, verdict: state.verdict, state, url: state.url, csvRow: state.csvRow });
        window.scrollTo(0, 0);
      };
      setTimeout(go, reducedMotion() ? 0 : 450);
    } else {
      state.error = state.error || { message: "The run ended without a verdict.", phase: "" };
      showError();
    }
  }

  function onEvent(e) {
    if (!alive) return;
    applyEvent(state, e);
    render(e);
    if (e.type === "run.done") finish();
    if (e.type === "run.error") {
      clearInterval(tick);
      pill.setTime(formatElapsed(elapsedMs()));
      showError();
    }
  }

  function startLive() {
    ui = buildLive(root);
    buildGroups();
    tick = setInterval(() => pill.setTime(formatElapsed(elapsedMs())), 1000);
    const userScrolledUp = () => {
      follow = false;
    };
    const onWheel = (ev) => ev.deltaY < 0 && userScrolledUp();
    const onKey = (ev) => ["PageUp", "ArrowUp", "Home"].includes(ev.key) && userScrolledUp();
    const onScroll = () => {
      const gap = document.documentElement.scrollHeight - (window.scrollY + window.innerHeight);
      if (gap < 48) {
        follow = true;
        ui.jump.hidden = true;
      }
    };
    window.addEventListener("wheel", onWheel, { passive: true });
    window.addEventListener("touchmove", userScrolledUp, { passive: true });
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, { passive: true });
    ui.jump.addEventListener("click", () => {
      follow = true;
      ui.jump.hidden = true;
      scrollToLive();
    });
    listeners.push(() => {
      window.removeEventListener("wheel", onWheel);
      window.removeEventListener("touchmove", userScrolledUp);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll);
    });
  }
  const listeners = [];

  function notFound(text) {
    replace(document.getElementById("header-slot"));
    const home = h("button", { type: "button", class: "btn" }, "New check");
    home.addEventListener("click", () => ctx.navigate("/"));
    root.appendChild(h("div", { class: "col col-live" }, h("div", { class: "banner" },
      h("p", { class: "banner-title" }, "Nothing to show"), h("p", { class: "banner-text" }, text), h("div", { class: "banner-actions" }, home))));
  }

  (async () => {
    if (ctx.fixture) {
      const events = await ctx.loadFixture();
      if (!alive) return;
      startLive();
      if (!events.length) return notFound("The fixture file is missing or empty.");
      source = playEvents(events, { onEvent, speed: ctx.speed });
      return;
    }
    const r = await getJson(`/api/runs/${encodeURIComponent(runId)}`);
    if (!alive) return;
    if (!r.ok || !r.data) {
      return notFound(r.status === 404 ? "We couldn't find this check. It may have been cleared." : errorMessage(r, "Couldn't load this check."));
    }
    const run = r.data;
    state.url = str(run.url);
    state.domain = str(run.domain) || domainOf(run.url);
    pill.setDomain(state.domain);
    if (run.status === "done" && run.verdict) {
      pill.setTime(run.verdict.runtime_s ? formatElapsed(run.verdict.runtime_s * 1000) : "");
      renderResult(root, ctx, { runId, verdict: run.verdict, state: null, url: state.url, csvRow: run.csv_row, loadFeed: () => replayRun(runId, ctx) });
      return;
    }
    startLive();
    source = openStream(runId, {
      onEvent,
      onConnection: (s) => ui && ui.col.classList.toggle("reconnecting", s === "retrying"),
    });
  })();

  return () => {
    alive = false;
    clearInterval(tick);
    clearTimeout(liveTimer);
    if (source) source.close();
    for (const off of listeners) off();
    document.querySelectorAll(".jump").forEach((el) => el.remove());
  };
}

// Replays a finished run's events into a fresh state (for "How we got here" after a reload).
export function replayRun(runId, ctx) {
  return new Promise((resolve) => {
    const state = createRunState(runId);
    if (ctx.fixture) {
      ctx.loadFixture().then((events) => {
        for (const e of events) applyEvent(state, e);
        resolve(state);
      });
      return;
    }
    let done = false;
    const end = () => {
      if (done) return;
      done = true;
      src.close();
      resolve(state);
    };
    const src = openStream(runId, {
      onEvent: (e) => {
        applyEvent(state, e);
        if (e.type === "run.done" || e.type === "run.error") end();
      },
    });
    setTimeout(end, 8000);
  });
}
