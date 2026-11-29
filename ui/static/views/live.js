// /run/{id}: live feed while running, result when done. Refresh-safe: GET the run first, then stream or render.
import { h, replace } from "../dom.js";
import { createPhaseRail } from "../components/phaseRail.js";
import { createRow, updateRow } from "../components/row.js";
import { applyEvent, counterText, createRunState, domainOf, formatElapsed, rowView, str } from "../state.js";
import { openStream, playEvents, getJson, postJson, errorMessage } from "../stream.js";
import { renderResult } from "./result.js";

// ---------- header: domain and elapsed time ----------
export function headerPill(domain) {
  const time = h("span", { class: "num", "aria-label": "Elapsed time" }, "0:00");
  const name = h("span", null, domain || "");
  const el = h("span", { class: "run-meta" }, name, " · ", time);
  replace(document.getElementById("header-slot"), el);
  return {
    setDomain(d) {
      if (d && name.textContent !== d) name.textContent = d;
    },
    setTime(text) {
      time.textContent = text;
    },
  };
}

// ---------- live view ----------
function buildLive(root) {
  const title = h("h1", null, "Checking…");
  const who = h("p", { class: "who" });
  const rail = createPhaseRail();
  const counter = h("p", { class: "counter", "aria-hidden": "true" }, counterText({ sources: 0, findings: 0, couldnt: 0 }));
  const counterLive = h("p", { class: "sr-only", "aria-live": "polite", "aria-atomic": "true" });
  const banner = h("div", { class: "banner-slot" });
  const log = h("ol", { class: "log", "aria-label": "Agent log" });
  const col = h("div", { class: "live" },
    h("header", { class: "run-head" }, title, who),
    rail.el, counter, counterLive, banner,
    h("section", { class: "log-wrap" }, h("h2", { class: "label" }, "Requests and findings"), log));
  root.append(col);
  return { col, title, who, rail, counter, counterLive, banner, log };
}

function identityLine(id) {
  return [id.product, id.vendor && id.vendor !== id.product ? id.vendor : "", id.parent ? `part of ${id.parent}` : "", id.description]
    .filter(Boolean).join(" · ");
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

  function render(e) {
    if (!ui) return;
    pill.setDomain(state.domain);
    if (e.type === "phase.done") ui.rail.setTime(str(e.phase), Number(e.duration_ms));
    ui.rail.update(state.phases);
    ui.title.textContent = state.domain ? `Checking ${state.domain}` : "Checking…";
    if (state.identity) ui.who.textContent = identityLine(state.identity);
    ui.counter.textContent = counterText(state.counters);
    announce();

    let added = false;
    for (const row of state.rows) {
      const v = rowView(row);
      const li = rowEls.get(row.key);
      if (!li) {
        const el = createRow(v);
        rowEls.set(row.key, el);
        ui.log.appendChild(el);
        added = true;
      } else updateRow(li, v);
    }
    if (added && follow) ui.log.scrollTop = ui.log.scrollHeight;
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
  }

  function finish() {
    clearInterval(tick);
    const ms = state.durationMs ?? elapsedMs();
    pill.setTime(formatElapsed(ms));
    if (state.verdict) {
      const go = () => {
        if (!alive) return;
        show();
      };
      const show = () => {
        if (!alive) return;
        replace(root);
        renderResult(root, ctx, { runId, verdict: state.verdict, state, url: state.url, csvRow: state.csvRow });
        window.scrollTo(0, 0);
      };
      setTimeout(go, 300);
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
    tick = setInterval(() => pill.setTime(formatElapsed(elapsedMs())), 1000);
    ui.log.addEventListener("scroll", () => {
      follow = ui.log.scrollHeight - ui.log.scrollTop - ui.log.clientHeight < 24;
    }, { passive: true });
  }
  const listeners = [];

  function notFound(text) {
    replace(document.getElementById("header-slot"));
    const home = h("button", { type: "button", class: "btn" }, "New check");
    home.addEventListener("click", () => ctx.navigate("/"));
    root.appendChild(h("div", { class: "live" }, h("div", { class: "banner" },
      h("p", { class: "banner-title" }, "Check not found"), h("p", { class: "banner-text" }, text), h("div", { class: "banner-actions" }, home))));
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
