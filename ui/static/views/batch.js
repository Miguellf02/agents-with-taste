// /batch/{id}: one row per URL with a live status dot. At most four event streams open at once.
import { h, replace } from "../dom.js";
import { icon } from "../components/icons.js";
import { favicon } from "../components/chip.js";
import { glyph } from "../components/glyph.js";
import { domainOf, formatElapsed, str, verdictTone } from "../state.js";
import { openStream, getJson, errorMessage } from "../stream.js";

const MAX_STREAMS = 4;

export function mountBatch(root, ctx, { batchId }) {
  document.body.dataset.view = "batch";
  replace(document.getElementById("header-slot"));
  let alive = true;
  let poll = null;
  const runs = new Map(); // run_id -> {run_id,url,domain,status,overall,phase,el}
  const open = new Map(); // run_id -> stream
  const listEl = h("ol", { class: "batch-list" });
  const summaryEl = h("p", { class: "batch-summary", "aria-live": "polite" }, "Loading…");
  const dl = h("a", { class: "btn", href: `/api/batch/${encodeURIComponent(batchId)}/csv`, download: "", "aria-disabled": "true" },
    icon("download", { size: 16 }), "Download all (CSV)");
  dl.addEventListener("click", (ev) => {
    if (dl.getAttribute("aria-disabled") === "true") ev.preventDefault();
  });
  const back = h("button", { type: "button", class: "btn btn-quiet" }, icon("plus", { size: 16 }), "New check");
  back.addEventListener("click", () => ctx.navigate("/"));

  const thead = h("div", { class: "brow brow-head", "aria-hidden": "true" },
    h("span", { class: "bcell bcell-site label" }, "Website"), h("span", { class: "bcell bcell-status label" }, "Status"),
    h("span", { class: "bcell bcell-verdict label" }, "Verdict"), h("span", { class: "bcell bcell-time label" }, "Time"));
  root.appendChild(h("div", { class: "col col-result batch-grid" },
    h("header", { class: "batch-head" }, h("div", null, h("h1", { class: "batch-title" }, "List check"), summaryEl),
      h("div", { class: "actions" }, dl, back)),
    h("div", { class: "batch-pane pane" }, thead, listEl)));

  function statusParts(r) {
    if (r.status === "done") return { g: glyph("dot", "neutral", 10), text: "Done", cls: "tone-neutral" };
    if (r.status === "error") return { g: glyph("error", "yellow", 12), text: "Couldn't finish", cls: "tone-yellow" };
    if (r.status === "queued") return { g: glyph("not_found", "neutral", 12), text: "Waiting", cls: "tone-neutral" };
    return { g: glyph("fetching"), text: r.phase || "Checking", cls: "tone-accent" };
  }

  function verdictPart(r) {
    if (r.status !== "done" || !r.overall) return h("span", { class: "batch-verdict muted" }, "—");
    const t = verdictTone(r.overall);
    return h("span", { class: `batch-verdict tone-${t}` }, glyph(t === "neutral" ? "not_found" : "dot", t, 12), h("span", null, str(r.overall)));
  }

  function durationOf(r) {
    if (r.durationMs !== null && r.durationMs !== undefined) return formatElapsed(r.durationMs);
    if (r.status === "done" && !r.askedDuration && !ctx.fixture) {
      r.askedDuration = true;
      getJson(`/api/runs/${encodeURIComponent(r.run_id)}`).then((res) => {
        const rt = res.ok && res.data && res.data.verdict ? Number(res.data.verdict.runtime_s) : NaN;
        if (!alive || !Number.isFinite(rt)) return;
        r.durationMs = rt * 1000;
        paint(r);
      });
    }
    return "";
  }

  function paint(r) {
    const st = statusParts(r);
    const inner = [
      h("span", { class: "bcell bcell-site" }, favicon(r.domain, 20),
        h("span", { class: "row-main" }, h("span", { class: "row-domain" }, r.domain || r.url), h("span", { class: "row-line" }, h("span", { class: "row-line-text" }, r.url)))),
      h("span", { class: `bcell bcell-status batch-status ${st.cls}` }, st.g, h("span", null, st.text)),
      h("span", { class: "bcell bcell-verdict" }, verdictPart(r)),
      h("span", { class: "bcell bcell-time" }, durationOf(r)),
    ];
    if (!r.el) {
      const a = h("a", { class: "row-inner brow", href: `/run/${encodeURIComponent(r.run_id)}` });
      a.addEventListener("click", (ev) => {
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.button !== 0) return;
        ev.preventDefault();
        ctx.navigate(`/run/${encodeURIComponent(r.run_id)}`);
      });
      r.el = a;
      listEl.appendChild(h("li", { class: "row" }, a));
    }
    r.el.dataset.status = r.status;
    replace(r.el, inner);
  }

  function refreshSummary() {
    const all = [...runs.values()];
    const done = all.filter((r) => r.status === "done" || r.status === "error").length;
    summaryEl.textContent = `${done} of ${all.length} done`;
    const ready = all.length > 0 && done === all.length && all.some((r) => r.status === "done");
    dl.setAttribute("aria-disabled", ready ? "false" : "true");
    dl.title = ready ? "" : "Available when every check has finished";
  }

  function pump() {
    for (const r of runs.values()) {
      if (open.size >= MAX_STREAMS) break;
      if (r.status !== "running" || open.has(r.run_id) || r.streamed) continue;
      r.streamed = true;
      const src = openStream(r.run_id, {
        onEvent: (e) => {
          if (e.type === "phase.started") r.phase = str(e.label);
          if (e.type === "run.done") {
            r.status = "done";
            r.overall = e.verdict ? str(e.verdict.overall) : r.overall;
            if (Number.isFinite(Number(e.duration_ms))) r.durationMs = Number(e.duration_ms);
          }
          if (e.type === "run.error") r.status = "error";
          if (e.type === "run.done" || e.type === "run.error") {
            open.delete(r.run_id);
            pump();
          }
          paint(r);
          refreshSummary();
        },
      });
      open.set(r.run_id, src);
    }
  }

  function merge(list) {
    for (const item of list) {
      if (!item || !item.run_id) continue;
      const id = str(item.run_id);
      const r = runs.get(id) || { run_id: id, url: str(item.url), domain: str(item.domain) || domainOf(item.url), status: "running", overall: "", phase: "" };
      if (item.status && !(r.status === "done" && item.status === "running")) r.status = str(item.status);
      if (item.overall) r.overall = str(item.overall);
      runs.set(id, r);
      paint(r);
    }
    refreshSummary();
    pump();
  }

  async function load() {
    const r = await getJson(`/api/batch/${encodeURIComponent(batchId)}`);
    if (!alive) return;
    if (r.ok && r.data && Array.isArray(r.data.runs)) {
      merge(r.data.runs);
      if ([...runs.values()].some((x) => x.status === "running")) poll = setTimeout(load, 4000);
      return;
    }
    if (!runs.size) {
      let cached = null;
      try {
        cached = JSON.parse(sessionStorage.getItem(`taste-batch-${batchId}`) || "null");
      } catch {
        cached = null;
      }
      if (Array.isArray(cached) && cached.length) merge(cached);
      else summaryEl.textContent = r.status === 404 ? "We couldn't find this list. It may have been cleared." : errorMessage(r, "Couldn't load this list.");
    }
  }
  load();

  return () => {
    alive = false;
    clearTimeout(poll);
    for (const s of open.values()) s.close();
  };
}
