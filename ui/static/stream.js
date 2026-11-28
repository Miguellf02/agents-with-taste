// Event sources: the live SSE stream (with reconnect) and the fixture player (same handler, small delays).

const TERMINAL = new Set(["run.done", "run.error"]);

function parse(data) {
  try {
    const e = JSON.parse(data);
    return e && typeof e === "object" && typeof e.type === "string" ? e : null;
  } catch {
    return null;
  }
}

// onEvent(e) for each new event (deduplicated by seq); onConnection("open"|"retrying") for quiet status.
// Returns {close()}.
export function openStream(runId, { onEvent, onConnection = () => {}, after = 0 } = {}) {
  let lastSeq = after;
  let es = null;
  let closed = false;
  let retry = 0;
  let timer = null;

  const handle = (msg) => {
    const e = parse(msg.data);
    if (!e) return;
    const seq = Number(e.seq);
    if (Number.isFinite(seq)) {
      if (seq <= lastSeq) return;
      lastSeq = seq;
    }
    onEvent(e);
    if (TERMINAL.has(e.type)) close();
  };

  const connect = () => {
    if (closed) return;
    const q = lastSeq > 0 ? `?after=${lastSeq}` : "";
    es = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events${q}`);
    es.onopen = () => {
      retry = 0;
      onConnection("open");
    };
    es.onmessage = handle;
    es.onerror = () => {
      if (closed) return;
      // EventSource retries by itself (sending Last-Event-ID); if it gave up, reopen with backoff and ?after=.
      onConnection("retrying");
      if (es.readyState === EventSource.CLOSED) {
        es = null;
        retry += 1;
        timer = setTimeout(connect, Math.min(15000, 600 * 2 ** Math.min(retry, 5)));
      }
    };
  };

  function close() {
    closed = true;
    clearTimeout(timer);
    if (es) es.close();
    es = null;
  }

  connect();
  return { close, get lastSeq() { return lastSeq; } };
}

// Plays a recorded list of events through onEvent. Events with the same timestamp are spaced out a little
// so the feed reads like a real run. Returns {close()}.
export function playEvents(events, { onEvent, speed = 1, instant = false } = {}) {
  let i = 0;
  let timer = null;
  let closed = false;
  const delayFor = (e) => {
    if (instant) return 0;
    const base = {
      "run.started": 200, "phase.started": 380, "phase.done": 120, identity: 500, "source.fetching": 170,
      "source.done": 260, finding: 330, "verdict.draft": 900, "citation.checked": 210, "run.done": 700,
    }[e.type] ?? 150;
    return base / Math.max(0.1, speed);
  };
  const step = () => {
    if (closed || i >= events.length) return;
    const e = events[i++];
    onEvent(e);
    if (i < events.length) timer = setTimeout(step, delayFor(events[i]));
  };
  timer = setTimeout(step, instant ? 0 : 150);
  return {
    close() {
      closed = true;
      clearTimeout(timer);
    },
  };
}

// fetch JSON; resolves {ok, status, data}. Network failure -> {ok:false, status:0}.
export async function getJson(url, init) {
  try {
    const res = await fetch(url, { headers: { Accept: "application/json" }, ...init });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    return { ok: res.ok, status: res.status, data };
  } catch {
    return { ok: false, status: 0, data: null };
  }
}

export function postJson(url, body) {
  return getJson(url, { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) });
}

export function errorMessage(r, fallback) {
  if (r.status === 0) return "Can't reach the local server. Is it still running?";
  const msg = r.data && typeof r.data.error === "string" ? r.data.error : "";
  return msg || fallback;
}
