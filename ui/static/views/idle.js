// State 1: idle. Wordmark, one input, at most three recent runs. A dropped .txt starts a batch.
import { h, replace } from "../dom.js";
import { icon } from "../components/icons.js";
import { runChip } from "../components/chip.js";
import { normalizeInputUrl, parseUrlList } from "../state.js";
import { getJson, postJson, errorMessage } from "../stream.js";

export function mountIdle(root, ctx) {
  document.body.dataset.view = "idle";
  replace(document.getElementById("header-slot"));
  let alive = true;
  let busy = false;

  const input = h("input", {
    id: "url",
    class: "url-input",
    type: "text",
    inputmode: "url",
    autocomplete: "url",
    autocapitalize: "off",
    autocorrect: "off",
    spellcheck: "false",
    placeholder: "vendor.com",
    "aria-label": "Software vendor's website",
    "aria-describedby": "url-msg",
    enterkeyhint: "go",
  });
  const submit = h("button", { type: "submit", class: "go", "aria-label": "Check this website" }, icon("arrowUp", { size: 18 }));
  const msg = h("p", { id: "url-msg", class: "field-msg", role: "status", "aria-live": "polite" });
  const field = h("div", { class: "field" }, input, submit);
  const form = h("form", { class: "idle-form", novalidate: true, "aria-label": "Check a vendor" }, field, msg);

  const fileInput = h("input", { type: "file", accept: ".txt,text/plain", class: "sr-only", tabindex: "-1", "aria-hidden": "true" });
  const listBtn = h("button", { type: "button", class: "text-link" }, "Check a list");
  const listHint = h("span", { class: "hint" }, "or drop a .txt with one address per line");
  const extras = h("div", { class: "idle-extras" }, listBtn, listHint, fileInput);
  const recent = h("nav", { class: "recent", "aria-label": "Recent checks" });

  const view = h(
    "section",
    { class: "idle" },
    h("h1", { class: "wordmark" }, "Taste"),
    h("p", { class: "subtitle" }, "Paste a software vendor's website. Get a verdict you can check."),
    form,
    extras,
    recent,
  );
  root.appendChild(view);
  requestAnimationFrame(() => input.focus({ preventScroll: true }));

  const setMsg = (text, tone = "error") => {
    msg.textContent = text || "";
    msg.dataset.tone = tone;
    field.classList.toggle("invalid", Boolean(text) && tone === "error");
  };
  const setBusy = (b) => {
    busy = b;
    submit.disabled = b;
    field.classList.toggle("busy", b);
    replace(submit, b ? h("span", { class: "activity activity-light", "aria-hidden": "true" }) : icon("arrowUp", { size: 18 }));
  };

  input.addEventListener("input", () => setMsg(""));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (busy) return;
    const url = normalizeInputUrl(input.value);
    if (!url) {
      setMsg(input.value.trim() ? "That doesn't look like a web address. Try something like vendor.com." : "Paste a website address first.");
      input.focus();
      return;
    }
    if (ctx.fixture) {
      ctx.navigate("/run/demo");
      return;
    }
    setBusy(true);
    const r = await postJson("/api/runs", { url });
    if (!alive) return;
    setBusy(false);
    if (r.ok && r.data && r.data.run_id) ctx.navigate(`/run/${encodeURIComponent(String(r.data.run_id))}`);
    else setMsg(errorMessage(r, "Couldn't start the check."));
  });

  // ----- batch -----
  async function startBatch(file) {
    if (!file) return;
    if (file.size > 512 * 1024) {
      setMsg("That file is too large for a list of addresses.");
      return;
    }
    let text = "";
    try {
      text = await file.text();
    } catch {
      setMsg("Couldn't read that file.");
      return;
    }
    const urls = parseUrlList(text);
    if (!urls.length) {
      setMsg("No web addresses found in that file. Put one per line.");
      return;
    }
    if (ctx.fixture) {
      setMsg("Lists need the local server; the fixture only replays one run.", "info");
      return;
    }
    setBusy(true);
    setMsg(`Starting ${urls.length} ${urls.length === 1 ? "check" : "checks"}…`, "info");
    const r = await postJson("/api/batch", { urls });
    if (!alive) return;
    setBusy(false);
    if (r.ok && r.data && r.data.batch_id) {
      try {
        sessionStorage.setItem(`taste-batch-${r.data.batch_id}`, JSON.stringify(r.data.runs || []));
      } catch {
        /* the server can list the batch again */
      }
      ctx.navigate(`/batch/${encodeURIComponent(String(r.data.batch_id))}`);
    } else setMsg(errorMessage(r, "Couldn't start the list."));
  }

  listBtn.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => startBatch(fileInput.files && fileInput.files[0]));

  let depth = 0;
  const isFileDrag = (ev) => ev.dataTransfer && [...ev.dataTransfer.types].includes("Files");
  view.addEventListener("dragenter", (ev) => {
    if (!isFileDrag(ev)) return;
    ev.preventDefault();
    depth += 1;
    field.classList.add("drop");
  });
  view.addEventListener("dragover", (ev) => {
    if (isFileDrag(ev)) ev.preventDefault();
  });
  view.addEventListener("dragleave", () => {
    depth = Math.max(0, depth - 1);
    if (!depth) field.classList.remove("drop");
  });
  view.addEventListener("drop", (ev) => {
    if (!isFileDrag(ev)) return;
    ev.preventDefault();
    depth = 0;
    field.classList.remove("drop");
    startBatch(ev.dataTransfer.files[0]);
  });

  // ----- recent -----
  if (!ctx.fixture) {
    getJson("/api/history").then((r) => {
      if (!alive || !r.ok || !Array.isArray(r.data)) return;
      const items = r.data.filter((x) => x && x.run_id).slice(0, 3);
      if (!items.length) return;
      replace(recent, h("span", { class: "label" }, "Recent"),
        h("div", { class: "recent-list" }, items.map((it) => runChip(it, (x) => ctx.navigate(`/run/${encodeURIComponent(String(x.run_id))}`)))));
    });
  }

  return () => {
    alive = false;
  };
}
