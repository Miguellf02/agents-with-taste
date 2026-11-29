// State 1: idle. Name, one line on what it does, one URL input, an example, and what the agent checks.
import { h, replace } from "../dom.js";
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
    placeholder: "https://vendor.com",
    "aria-describedby": "url-msg",
    enterkeyhint: "go",
  });
  const submit = h("button", { type: "submit", class: "btn btn-primary" }, "Analyze");
  const msg = h("p", { id: "url-msg", class: "field-msg", role: "status", "aria-live": "polite" });
  const field = h("div", { class: "field" }, input, submit);
  const form = h("form", { class: "idle-form", novalidate: true, "aria-label": "Check a vendor" },
    h("label", { class: "label", for: "url" }, "Product URL"), field, msg);

  const fileInput = h("input", { type: "file", accept: ".txt,text/plain", class: "sr-only", tabindex: "-1", "aria-hidden": "true" });
  const listBtn = h("button", { type: "button", class: "text-link" }, "check a list (.txt, one URL per line)");
  const exampleSlot = h("span");
  const extras = h("p", { class: "idle-extras" }, exampleSlot, h("span", null, "Or ", listBtn), fileInput);

  const how = h("section", { class: "how", "aria-labelledby": "how-title" },
    h("h2", { id: "how-title", class: "label" }, "What it checks"),
    h("ol", null,
      h("li", null, "Reads up to 10 pages of the vendor's site, respecting robots.txt."),
      h("li", null, "Looks up records that are hard to fake: domain registration, web archive history, popularity rank, code activity, known exploited vulnerabilities and breaches."),
      h("li", null, "Searches the web for regulator actions, incidents, ownership changes and named customers."),
      h("li", null, "Weighs the evidence into Green, Yellow or Red. Every reason cites a URL, and the quoted text is checked against that page.")));

  const view = h(
    "section",
    { class: "idle" },
    h("h1", null, "Taste"),
    h("p", { class: "lede" }, "Due diligence on a software vendor from its URL: a Green, Yellow or Red verdict with a source link behind every reason."),
    form,
    extras,
    how,
  );
  root.appendChild(view);
  requestAnimationFrame(() => input.focus({ preventScroll: true }));

  const showExample = (url) => {
    const shown = url.replace(/^https?:\/\//, "").replace(/\/$/, "");
    const b = h("button", { type: "button", class: "text-link example" }, shown);
    b.addEventListener("click", () => {
      input.value = url;
      form.requestSubmit();
    });
    replace(exampleSlot, "Example: ", b);
  };
  showExample("https://ledgerly.example/");

  const setMsg = (text, tone = "error") => {
    msg.textContent = text || "";
    msg.dataset.tone = tone;
    field.classList.toggle("invalid", Boolean(text) && tone === "error");
  };
  const setBusy = (b) => {
    busy = b;
    submit.disabled = b;
    field.classList.toggle("busy", b);
    submit.textContent = b ? "Starting…" : "Analyze";
  };

  input.addEventListener("input", () => setMsg(""));
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (busy) return;
    const url = normalizeInputUrl(input.value);
    if (!url) {
      setMsg(input.value.trim() ? "That is not a valid URL. Use something like https://vendor.com." : "Enter a URL first.");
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

  // ----- example: the most recent checked URL, if any -----
  if (!ctx.fixture) {
    getJson("/api/history").then((r) => {
      if (!alive || !r.ok || !Array.isArray(r.data)) return;
      const it = r.data.find((x) => x && x.url);
      if (it) showExample(String(it.url));
    });
  }

  return () => {
    alive = false;
  };
}
