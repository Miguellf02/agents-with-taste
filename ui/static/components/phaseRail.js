// Six-segment phase rail. No percentages: active fills slowly, done is solid.
import { h } from "../dom.js";
import { PHASES } from "../state.js";

export function createPhaseRail() {
  const segs = PHASES.map((p) =>
    h("li", { class: "seg", dataset: { phase: p.key, state: "pending" } },
      h("span", { class: "seg-bar", "aria-hidden": "true" }, h("span", { class: "seg-fill" })),
      h("span", { class: "seg-name" }, p.name)),
  );
  const el = h("ol", { class: "rail", "aria-label": "Progress" }, segs);
  return {
    el,
    update(phases) {
      for (const li of segs) {
        const st = phases[li.dataset.phase] || "pending";
        if (li.dataset.state !== st) {
          li.dataset.state = st;
          if (st === "active") li.setAttribute("aria-current", "step");
          else li.removeAttribute("aria-current");
        }
      }
    },
  };
}
