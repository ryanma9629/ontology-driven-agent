"use strict";

let sessionId = newSessionId();
let busy = false;
let sessionEvents = [];   // raw events for the current conversation (trace + answer)

const $ = (sel) => document.querySelector(sel);
const messagesEl = $("#messages");
const traceEl = $("#trace");
const copyBtn = $("#copy-trace");
const questionEl = $("#question");
const sendEl = $("#send");
const statusEl = $("#status");

function newSessionId() {
  return (crypto.randomUUID && crypto.randomUUID()) ||
    "s-" + Math.random().toString(36).slice(2);
}

/* ---------- trace icons/colors by event kind ---------- */
const KIND_STYLE = {
  recall_ontology:  { icon: "🎯", color: "var(--accent)" },
  expand:           { icon: "📖", color: "var(--primary)" },
  relate:           { icon: "🔗", color: "var(--primary)" },
  property_values:  { icon: "📋", color: "var(--primary)" },
  sample:           { icon: "🔍", color: "var(--primary)" },
  plan_query:       { icon: "🧭", color: "var(--primary)" },
  query:            { icon: "💾", color: "var(--secondary)" },
  verify:           { icon: "✓", color: "var(--secondary)" },
  action:           { icon: "⚡", color: "var(--accent)" },
  llm_tool_calls:   { color: "var(--primary)" },
  chat_request:     { icon: "→", color: "var(--muted)" },
  tool_started:     { icon: "▶", color: "var(--primary)" },
  tool_finished:    { icon: "◀", color: "var(--secondary)" },
};

function directionFor(kind) {
  if (kind === "chat_request") return "llm-in";
  if (kind === "tool_started") return "in";
  if (kind === "tool_finished") return "out";
  return "event";
}

function summarize(kind, payload) {
  switch (kind) {
    case "recall_ontology":
      return `${(payload.cards || []).length} cards`;
    case "query":
      return `${payload.rows} rows${payload.truncated ? " (truncated)" : ""}`;
    case "relate":
      return `${payload.paths} paths`;
    case "property_values":
      return `${payload.values_count ?? payload.value_count ?? 0} values`;
    case "sample":
      return `${payload.rows} rows`;
    case "expand":
      return payload.concept || "";
    case "plan_query":
      return `${payload.candidates} candidates`;
    case "verify":
      return `${payload.claims} claims, all_true=${payload.all_true}`;
    case "action":
      return `${payload.concept}.${payload.action}`;
    case "llm_tool_calls":
      return (payload.calls || []).map((c) => c.name).join(", ");
    case "chat_request":
      return `${payload.message_count} messages` +
        (payload.system_messages_omitted ? ` (${payload.system_messages_omitted} system hidden)` : "") +
        ` (~${payload.estimated_tokens} tokens)`;
    case "tool_started":
      return `${payload.name} · ${payload.call_id}`;
    case "tool_finished":
      return `${payload.name} · ${payload.call_id} · ${payload.result?.ok ? "ok" : "failed"}`;
    default:
      return "";
  }
}

function jsonPreview(value) {
  if (Array.isArray(value)) return `[${value.length} items]`;
  if (value && typeof value === "object") return `{${Object.keys(value).length} fields}`;
  return JSON.stringify(value);
}

function renderJsonEntry(key, value) {
  const complex = Array.isArray(value) || (value && typeof value === "object");
  if (!complex) {
    const leaf = document.createElement("div");
    leaf.className = "json-leaf";
    const name = document.createElement("span");
    name.className = "json-key";
    name.textContent = `${key}: `;
    const scalar = document.createElement("span");
    scalar.className = "json-scalar";
    scalar.textContent = jsonPreview(value);
    leaf.append(name, scalar);
    return leaf;
  }

  const node = document.createElement("details");
  node.className = "json-node";
  const summary = document.createElement("summary");
  const name = document.createElement("span");
  name.className = "json-key";
  name.textContent = `${key}: `;
  const preview = document.createElement("span");
  preview.className = "json-preview";
  preview.textContent = jsonPreview(value);
  summary.append(name, preview);
  node.appendChild(summary);

  const children = document.createElement("div");
  children.className = "json-children";
  if (Array.isArray(value)) {
    value.forEach((child, index) => children.appendChild(renderJsonEntry(index, child)));
  } else {
    Object.entries(value).forEach(([childKey, child]) => {
      children.appendChild(renderJsonEntry(childKey, child));
    });
  }
  node.appendChild(children);
  return node;
}

function renderJsonTree(value) {
  const tree = document.createElement("div");
  tree.className = "json-tree";
  if (Array.isArray(value)) {
    value.forEach((child, index) => tree.appendChild(renderJsonEntry(index, child)));
  } else if (value && typeof value === "object") {
    Object.entries(value).forEach(([key, child]) => tree.appendChild(renderJsonEntry(key, child)));
  } else {
    tree.appendChild(renderJsonEntry("value", value));
  }
  return tree;
}

function renderTrace(event) {
  const { kind, payload } = event;
  const style = KIND_STYLE[kind] || { icon: "•", color: "var(--muted)" };
  const dir = directionFor(kind);
  const entry = document.createElement("details");
  entry.className = `trace-entry ${dir}`;

  const head = document.createElement("summary");
  head.className = "trace-head";
  const badge = dir === "llm-in" ? "→ LLM" : dir === "in" ? "▶ tool" : dir === "out" ? "◀ result" : "• event";
  head.innerHTML = `<span class="dir-badge ${dir}">${badge}</span>` +
    (style.icon ? `<span class="trace-icon">${style.icon}</span>` : "") +
    `<span class="trace-name" style="color:${style.color}">${kind}</span>` +
    `<span class="trace-meta">${summarize(kind, payload)}</span>`;
  entry.appendChild(head);

  const body = document.createElement("div");
  body.className = "trace-body";
  body.appendChild(renderJsonTree(payload));
  entry.appendChild(body);
  traceEl.appendChild(entry);
  traceEl.scrollTop = traceEl.scrollHeight;
}

function renderTraceHistory() {
  traceEl.innerHTML = "";
  sessionEvents
    .filter((event) => event.type === "trace")
    .forEach(renderTrace);
}

function renderAnswer(evt) {
  const { answer, outcome, checks, grounding } = evt;
  const wrap = document.createElement("div");

  if (outcome === "clarify") {
    wrap.className = "msg clarify";
    wrap.innerHTML = `<span class="who">❓ clarification</span>`;
    const body = document.createElement("div");
    body.className = "body";
    body.textContent = answer;
    wrap.appendChild(body);
    messagesEl.appendChild(wrap);
    return;
  }

  wrap.className = "msg assistant";
  wrap.innerHTML = `<span class="who">Oda</span>`;
  const body = document.createElement("div");
  body.className = "body";
  body.innerHTML = marked.parse(answer || "");
  wrap.appendChild(body);

  // self-check line
  if (checks && checks.length) {
    const counts = { verified: 0, contradicted: 0, unverifiable: 0 };
    checks.forEach((c) => counts[c.status] = (counts[c.status] || 0) + 1);
    const line = document.createElement("div");
    line.className = "checks";
    line.innerHTML =
      `<span class="ok">✓ ${counts.verified} verified</span>` +
      (counts.contradicted ? ` · <span class="bad">✗ ${counts.contradicted} contradicted</span>` : "") +
      (counts.unverifiable ? ` · <span class="unv">~ ${counts.unverifiable} unverifiable</span>` : "");
    wrap.appendChild(line);
  }

  // grounding block
  if (grounding && (grounding.rows != null || (grounding.concepts || []).length)) {
    const g = document.createElement("div");
    g.className = "grounding";
    const parts = [];
    if (grounding.concepts && grounding.concepts.length) parts.push(`concepts: ${grounding.concepts.join(", ")}`);
    if (grounding.rows != null) parts.push(`query: ${grounding.rows} rows${grounding.truncated ? " (truncated)" : ""}`);
    if (grounding.refs) parts.push(`cited: ${grounding.refs} rows`);
    g.textContent = "依据 · " + parts.join(" · ");
    wrap.appendChild(g);
  }

  messagesEl.appendChild(wrap);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function renderUser(question) {
  const wrap = document.createElement("div");
  wrap.className = "msg user";
  wrap.innerHTML = `<span class="who">You</span>`;
  const body = document.createElement("div");
  body.className = "body";
  body.textContent = question;
  wrap.appendChild(body);
  messagesEl.appendChild(wrap);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function updateCopyState() {
  copyBtn.disabled = busy || sessionEvents.length === 0;
}

function setBusy(on) {
  busy = on;
  questionEl.disabled = on;
  sendEl.disabled = on;
  updateCopyState();
  statusEl.innerHTML = on
    ? `<span class="spinner"></span>thinking…`
    : "Ready";
}

/* ---------- SSE ---------- */
let es = null;
function connect() {
  if (es) es.close();
  es = new EventSource("/events?session_id=" + encodeURIComponent(sessionId));
  es.onmessage = (msg) => {
    const event = JSON.parse(msg.data);
    if (event.type === "trace") { sessionEvents.push(event); renderTrace(event); }
    else if (event.type === "answer") { sessionEvents.push(event); renderAnswer(event); setBusy(false); }
    else if (event.type === "error") {
      sessionEvents.push(event);
      setBusy(false);
      statusEl.innerHTML = `<span class="bad" style="color:var(--danger)">${event.message}</span>`;
    }
  };
}

/* ---------- ask ---------- */
$("#ask-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const question = questionEl.value.trim();
  if (!question || busy) return;
  renderUser(question);
  updateCopyState();
  questionEl.value = "";
  setBusy(true);
  const res = await fetch("/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId, question }),
  });
  if (!res.ok) {
    setBusy(false);
    statusEl.innerHTML = `<span style="color:var(--danger)">request failed: ${res.status}</span>`;
  }
});

/* ---------- controls ---------- */
$("#toggle-trace").addEventListener("click", () => {
  $("#trace-pane").classList.toggle("hidden");
});
$("#new-session").addEventListener("click", () => {
  sessionId = newSessionId();
  messagesEl.innerHTML = "";
  sessionEvents = [];
  renderTraceHistory();
  setBusy(false);
  connect();
});

function showToast(text) {
  let toast = $("#toast");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "toast";
    toast.className = "hidden";
    document.body.appendChild(toast);
  }
  toast.textContent = text;
  toast.classList.remove("hidden");
  setTimeout(() => toast.classList.add("hidden"), 1500);
}

function enrichForCopy(events) {
  return events.map((evt) => {
    if (evt.type === "answer") {
      return { ...evt, direction: "answer", summary: `answer: ${(evt.answer || "").slice(0, 120)}` };
    }
    if (evt.type === "error") {
      return { ...evt, direction: "error", summary: evt.message };
    }
    const dir = directionFor(evt.kind);
    return { ...evt, direction: dir, summary: summarize(evt.kind, evt.payload) };
  });
}

copyBtn.addEventListener("click", async () => {
  const text = JSON.stringify(enrichForCopy(sessionEvents), null, 2);
  try {
    await navigator.clipboard.writeText(text);
    showToast("copied");
  } catch {
    showToast("copy failed");
  }
});

connect();
questionEl.focus();

/* ---------- settings modal ---------- */
const modal = $("#settings-modal");
const cfgError = $("#cfg-error");

function fillConfig(cfg) {
  $("#cfg-tbox").value = cfg.tbox || "";
  $("#cfg-abox").value = cfg.abox || "";
  $("#cfg-chat-model").value = cfg.chat?.model || "";
  $("#cfg-chat-base").value = cfg.chat?.base_url || "";
  $("#cfg-chat-key").value = cfg.chat?.api_key || "";
  $("#cfg-emb-model").value = cfg.embedding?.model || "";
  $("#cfg-emb-base").value = cfg.embedding?.base_url || "";
  $("#cfg-emb-key").value = cfg.embedding?.api_key || "";
}

async function loadConfig() {
  const res = await fetch("/config");
  const body = await res.json();
  fillConfig(body.config);
}

function collectedConfig() {
  return {
    tbox: $("#cfg-tbox").value.trim(),
    abox: $("#cfg-abox").value.trim(),
    chat: {
      model: $("#cfg-chat-model").value.trim(),
      base_url: $("#cfg-chat-base").value.trim(),
      api_key: $("#cfg-chat-key").value,
    },
    embedding: {
      model: $("#cfg-emb-model").value.trim(),
      base_url: $("#cfg-emb-base").value.trim(),
      api_key: $("#cfg-emb-key").value,
    },
  };
}

$("#settings-btn").addEventListener("click", async () => {
  await loadConfig();
  cfgError.textContent = "";
  modal.classList.remove("hidden");
});
$("#cfg-cancel").addEventListener("click", () => modal.classList.add("hidden"));

$("#cfg-apply").addEventListener("click", async () => {
  cfgError.textContent = "";
  const res = await fetch("/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(collectedConfig()),
  });
  const body = await res.json();
  if (!res.ok || body.ok === false) {
    cfgError.textContent = body.error || "apply failed";
    return;
  }
  // config applied: start a fresh session with the new service
  modal.classList.add("hidden");
  sessionId = newSessionId();
  messagesEl.innerHTML = "";
  sessionEvents = [];
  renderTraceHistory();
  setBusy(false);
  statusEl.textContent = "config applied";
  connect();
});
