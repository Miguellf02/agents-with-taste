// The agent's real steps (from phase.started / phase.done events), with the time each one took.
import { h } from "../dom.js";
import { PHASES } from "../state.js";

const STEP_TEXT = {
  fetch: "Read the vendor's site",
  identify: "Identify the product and the company behind it",
  collect: "Collect public records and search results",
  judge: "Weigh the evidence",
  verify: "Check each cited quote against its source",
  write: "Write the verdict",
};

export function createPhaseRail() {
  const times = {};
  const rows = PHASES.map((p) => {
    const time = h("span", { class: "step-time" });
    const li = h("li", { class: "step", dataset: { phase: p.key, state: "pending" } },
      h("span", { class: "step-mark", "aria-hidden": "true" }),
      h("span", { class: "step-text" }, STEP_TEXT[p.key] || p.name),
      time);
    return { li, time, key: p.key };
  });
  const el = h("ol", { class: "steps", "aria-label": "Steps" }, rows.map((r) => r.li));
  return {
    el,
    setTime(phase, ms) {
      times[phase] = ms;
    },
    update(phases) {
      for (const r of rows) {
        const st = phases[r.key] || "pending";
        if (r.li.dataset.state !== st) {
          r.li.dataset.state = st;
          if (st === "active") r.li.setAttribute("aria-current", "step");
          else r.li.removeAttribute("aria-current");
        }
        const ms = times[r.key];
        r.time.textContent = st === "done" && Number.isFinite(ms) ? `${(ms / 1000).toFixed(1)} s` : "";
      }
    },
  };
}
