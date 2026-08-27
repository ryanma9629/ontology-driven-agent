"use strict";

let sessionId = newSessionId();
let busy = false;
let sessionEvents = [];   // raw events for the current conversation (trace + answer)
let traceStatusByCallId = new Map();

const $ = (sel) => document.querySelector(sel);
const messagesEl = $("#messages");
const traceEl = $("#trace");
const copyBtn = $("#copy-trace");
const questionEl = $("#question");
const sendEl = $("#send");
const demoQuestionPickerEl = $("#demo-question-picker");
const demoQuestionRegionEl = $("#demo-question-region");
const demoQuestionEl = $("#demo-question");
const statusEl = $("#status");
const sidePaneEl = $("#side-pane");
const ontologyModalEl = $("#ontology-modal");
const ontologyStatusEl = $("#ontology-status");
const ontologyOverviewEl = $("#ontology-overview");
const ontologyTBoxEl = $("#ontology-tbox");
const ontologyABoxEl = $("#ontology-abox");
const ontologyRulesEl = $("#ontology-rules");
let ontologyData = null;
let demoQuestionRegions = [];

function newSessionId() {
  return (crypto.randomUUID && crypto.randomUUID()) ||
    "s-" + Math.random().toString(36).slice(2);
}

/* ---------- trace icons/colors by event kind ---------- */
const KIND_STYLE = {
  find_ontology_entities:  { icon: "🎯", color: "var(--accent)" },
  get_ontology_entity: { icon: "📖", color: "var(--primary)" },
  find_entity_paths: { icon: "🔗", color: "var(--primary)" },
  inspect_abox: { icon: "🔍", color: "var(--primary)" },
  plan_abox_query:       { icon: "🧭", color: "var(--primary)" },
  query_abox:       { icon: "💾", color: "var(--secondary)" },
  invoke_action:    { icon: "⚡", color: "var(--accent)" },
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

function rebuildTraceStatusMap() {
  traceStatusByCallId = new Map();
  sessionEvents
    .filter((event) => event.type === "trace" && event.kind === "trace_status")
    .forEach((event) => {
      (event.payload.tools || []).forEach((tool) => {
        traceStatusByCallId.set(tool.call_id, tool);
      });
    });
}

function toolFailureStatus(payload) {
  if (payload?.result?.ok !== false) return "";
  const status = traceStatusByCallId.get(payload.call_id)?.status || payload.failure_status || "pending";
  return status;
}

function summarize(kind, payload) {
  switch (kind) {
    case "find_ontology_entities":
      return `${(payload.cards || []).length} cards`;
    case "query_abox":
      return `${payload.rows} rows${payload.truncated ? " (truncated)" : ""}`;
    case "find_entity_paths":
      return `${payload.paths} paths`;
    case "inspect_abox":
      if (payload.mode === "sample") return `${payload.rows} rows`;
      if (payload.mode === "values") return `${payload.values_count ?? payload.value_count ?? 0} values`;
      if (payload.mode === "stats") return "stats";
      return payload.mode || "";
    case "get_ontology_entity":
      return payload.concept || "";
    case "plan_abox_query":
      return `${payload.candidates} candidates`;
    case "invoke_action":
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
      if (payload.result?.ok) return `${payload.name} · ${payload.call_id} · ok`;
      switch (toolFailureStatus(payload)) {
        case "recovered":
          return `${payload.name} · ${payload.call_id} · failed → recovered`;
        case "fatal":
          return `${payload.name} · ${payload.call_id} · failed · fatal`;
        default:
          return `${payload.name} · ${payload.call_id} · failed · pending`;
      }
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

function elem(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function clear(node) {
  node.replaceChildren();
}

function card(label, value) {
  const node = elem("div", "ontology-card");
  node.append(elem("span", "label", label), elem("span", "value", String(value)));
  return node;
}

function smallTable(headers, rows) {
  const table = elem("table", "ontology-table");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  headers.forEach((header) => headRow.appendChild(elem("th", "", header)));
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  if (!rows.length) {
    const tr = document.createElement("tr");
    const td = elem("td", "ontology-meta", "—");
    td.colSpan = headers.length;
    tr.appendChild(td);
    tbody.appendChild(tr);
  }
  rows.forEach((row) => {
    const tr = document.createElement("tr");
    row.forEach((cell) => tr.appendChild(elem("td", "", cell == null ? "" : String(cell))));
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  return table;
}

function kv(items) {
  const dl = elem("dl", "ontology-kv");
  items.forEach(([key, value]) => {
    dl.append(elem("dt", "", key), elem("dd", "", value == null || value === "" ? "—" : String(value)));
  });
  return dl;
}

function chipList(values) {
  const wrap = document.createElement("div");
  (values || []).forEach((value) => wrap.appendChild(elem("span", "ontology-chip", value)));
  if (!wrap.childNodes.length) wrap.appendChild(elem("span", "ontology-meta", "—"));
  return wrap;
}

function renderOverview(data) {
  clear(ontologyOverviewEl);
  const t = data.tbox.summary;
  const a = data.abox.summary;
  const ready = data.readiness?.ok ? "ready" : "not ready";

  const grid = elem("div", "ontology-grid");
  grid.append(
    card("T-Box objects", t.object_types),
    card("properties", t.properties),
    card("links", t.links),
    card("actions", t.actions),
    card("Rules [experimental]", t.rules),
    card("evaluable Rules [experimental]", t.evaluable_rules),
    card("semantic-only Rules [experimental]", t.semantic_only_rules),
    card("A-Box tables", a.tables),
    card("columns", a.columns),
    card("pgvector", ready),
  );
  ontologyOverviewEl.appendChild(grid);

  ontologyOverviewEl.appendChild(elem("div", "ontology-section-title", "Current binding"));
  ontologyOverviewEl.appendChild(kv([
    ["tbox", data.config.tbox],
    ["abox", data.config.abox],
    ["schemas", (data.abox.schemas || []).join(", ")],
  ]));

  ontologyOverviewEl.appendChild(elem("div", "ontology-section-title", "Domains"));
  const domains = elem("div", "ontology-list");
  (data.tbox.domains || []).forEach((domain) => {
    const item = elem("details", "");
    const summary = document.createElement("summary");
    summary.append(elem("span", "ontology-name", domain.name));
    summary.append(elem("span", "ontology-meta", domain.description));
    item.appendChild(summary);
    domains.appendChild(item);
  });
  ontologyOverviewEl.appendChild(domains);
}

function renderConceptDetail(concept) {
  const detail = elem("div", "ontology-detail");
  detail.appendChild(elem("p", "ontology-desc", concept.description));
  detail.appendChild(kv([
    ["domain", concept.domain],
    ["source", concept.source],
    ["key", (concept.key || []).join(", ")],
    ["title", concept.title],
  ]));
  detail.appendChild(elem("div", "ontology-section-title", "aliases"));
  detail.appendChild(chipList(concept.aliases));

  detail.appendChild(elem("div", "ontology-section-title", "properties"));
  detail.appendChild(smallTable(
    ["name", "type", "source", "description"],
    (concept.properties || []).map((p) => [p.name, p.type, p.source || p.name, p.description]),
  ));

  detail.appendChild(elem("div", "ontology-section-title", "links"));
  detail.appendChild(smallTable(
    ["name", "cardinality", "target", "inverse", "description"],
    (concept.links || []).map((l) => [l.name, l.cardinality, l.target, l.inverse || "—", l.description]),
  ));

  detail.appendChild(elem("div", "ontology-section-title", "actions"));
  detail.appendChild(smallTable(
    ["name", "effect", "write", "idempotent", "description"],
    (concept.actions || []).map((a) => [a.name, a.effect, a.write ? "yes" : "no", a.idempotent ? "yes" : "no", a.description]),
  ));
  return detail;
}

function renderTBoxBrowser(data) {
  clear(ontologyTBoxEl);
  const byDomain = new Map();
  (data.tbox.concepts || []).forEach((concept) => {
    const domain = concept.domain || "ungrouped";
    if (!byDomain.has(domain)) byDomain.set(domain, []);
    byDomain.get(domain).push(concept);
  });
  for (const [domain, concepts] of byDomain.entries()) {
    ontologyTBoxEl.appendChild(elem("div", "ontology-section-title", domain));
    const list = elem("div", "ontology-list");
    concepts.forEach((concept) => {
      const item = elem("details", "");
      const summary = document.createElement("summary");
      summary.append(elem("span", "ontology-name", concept.name));
      summary.append(elem(
        "span",
        "ontology-meta",
        `${(concept.properties || []).length} properties · ${(concept.links || []).length} links · ${(concept.actions || []).length} actions`,
      ));
      item.append(summary, renderConceptDetail(concept));
      list.appendChild(item);
    });
    ontologyTBoxEl.appendChild(list);
  }
}

function renderTableDetail(table) {
  const detail = elem("div", "ontology-detail");
  detail.appendChild(kv([
    ["schema", table.schema],
    ["kind", table.kind],
    ["rows", table.row_count],
    ["primary key", (table.primary_key || []).join(", ")],
    ["mapped", (table.mapped_concepts || []).join(", ")],
  ]));
  detail.appendChild(elem("div", "ontology-section-title", "columns"));
  detail.appendChild(smallTable(
    ["name", "type", "nullable", "pk", "fk"],
    (table.columns || []).map((c) => [
      c.name,
      c.type,
      c.nullable ? "yes" : "no",
      c.primary_key ? "yes" : "no",
      (c.foreign_key || []).map((fk) => `${fk.target_table}.${fk.target_column}`).join(", "),
    ]),
  ));
  detail.appendChild(elem("div", "ontology-section-title", "foreign keys"));
  detail.appendChild(smallTable(
    ["columns", "target"],
    (table.foreign_keys || []).map((fk) => [
      (fk.columns || []).join(", "),
      `${fk.target_schema}.${fk.target_table}(${(fk.target_columns || []).join(", ")})`,
    ]),
  ));
  return detail;
}

function renderABoxBrowser(data) {
  clear(ontologyABoxEl);
  const bySchema = new Map();
  (data.abox.tables || []).forEach((table) => {
    if (!bySchema.has(table.schema)) bySchema.set(table.schema, []);
    bySchema.get(table.schema).push(table);
  });
  for (const [schema, tables] of bySchema.entries()) {
    ontologyABoxEl.appendChild(elem("div", "ontology-section-title", schema));
    const list = elem("div", "ontology-list");
    tables.forEach((table) => {
      const item = elem("details", "");
      const summary = document.createElement("summary");
      summary.append(elem("span", "ontology-name", table.name));
      summary.append(elem(
        "span",
        "ontology-meta",
        `${table.kind} · ${(table.columns || []).length} cols · pk ${(table.primary_key || []).join(", ") || "—"}`,
      ));
      item.append(summary, renderTableDetail(table));
      list.appendChild(item);
    });
    ontologyABoxEl.appendChild(list);
  }
}

function ruleStateBadge(rule) {
  const state = rule.state === "evaluable" ? "evaluable" : "semantic-only";
  return elem("span", `ontology-rule-state ${state}`, state);
}

function renderRuleDetail(rule) {
  const detail = elem("div", "ontology-detail");
  detail.appendChild(elem("p", "ontology-desc", rule.description));
  detail.appendChild(kv([
    ["code", rule.code],
    ["subject", rule.subject],
    ["statement", rule.statement],
    ["outcome", `${rule.outcome.name}: ${rule.outcome.description}`],
  ]));

  detail.appendChild(elem("div", "ontology-section-title", "domains"));
  detail.appendChild(chipList(rule.domains));

  const dependencies = elem("div", "ontology-dependencies");
  dependencies.appendChild(elem("div", "ontology-section-title", "object type dependencies"));
  dependencies.appendChild(chipList(rule.dependencies?.object_types));
  dependencies.appendChild(elem("div", "ontology-section-title", "Rule dependencies"));
  dependencies.appendChild(chipList(rule.dependencies?.rules));
  detail.appendChild(dependencies);

  detail.appendChild(elem("div", "ontology-section-title", "constants"));
  detail.appendChild(smallTable(
    ["name", "type", "value", "allowed values", "description"],
    (rule.constants || []).map((constant) => [
      constant.name, constant.type, JSON.stringify(constant.value),
      (constant.values || []).join(", "), constant.description,
    ]),
  ));

  detail.appendChild(elem("div", "ontology-section-title", "inputs"));
  detail.appendChild(smallTable(
    ["name", "type", "required", "allowed values", "description"],
    (rule.inputs || []).map((input) => [
      input.name, input.type, input.required ? "yes" : "no",
      (input.values || []).join(", "), input.description,
    ]),
  ));

  if (rule.implementation) {
    const implementation = elem("details", "ontology-implementation");
    const summary = document.createElement("summary");
    summary.textContent = "implementation (read-only metadata)";
    implementation.appendChild(summary);
    const body = elem("div", "ontology-detail");
    body.appendChild(kv([
      ["kind", rule.implementation.kind],
      ["backend available", rule.implementation.backend_available ? "yes" : "no"],
      ["subject key", JSON.stringify(rule.implementation.result.subject_key)],
      ["scope bindings", JSON.stringify(rule.implementation.result.scope_bindings)],
    ]));
    const definition = rule.implementation.query || rule.implementation.workflow;
    body.appendChild(elem("div", "ontology-section-title", `${rule.implementation.kind} definition`));
    const code = elem("pre", "ontology-implementation-code");
    code.textContent = JSON.stringify(definition, null, 2);
    body.appendChild(code);
    implementation.appendChild(body);
    detail.appendChild(implementation);
  }
  return detail;
}

function renderRulesBrowser(data) {
  clear(ontologyRulesEl);
  const list = elem("div", "ontology-list");
  (data.tbox.rules || []).forEach((rule) => {
    const item = elem("details", "");
    const summary = document.createElement("summary");
    summary.append(
      elem("span", "ontology-name", rule.display_name),
      ruleStateBadge(rule),
      elem("span", "ontology-meta", ` ${rule.name}${rule.code ? ` · ${rule.code}` : ""}`),
    );
    item.append(summary, renderRuleDetail(rule));
    list.appendChild(item);
  });
  if (!list.childNodes.length) list.appendChild(elem("div", "ontology-meta", "No Rules [experimental] declared."));
  ontologyRulesEl.appendChild(list);
}

function renderOntology(data) {
  renderOverview(data);
  renderTBoxBrowser(data);
  renderABoxBrowser(data);
  renderRulesBrowser(data);
}

function openOntologyModal() {
  ontologyModalEl.classList.remove("hidden");
  loadOntology();
}

function closeOntologyModal() {
  ontologyModalEl.classList.add("hidden");
}

async function loadOntology(force = false) {
  if (ontologyData && !force) return;
  ontologyStatusEl.classList.remove("error");
  ontologyStatusEl.textContent = "loading ontology…";
  try {
    const res = await fetch("/ontology");
    const body = await res.json();
    if (!res.ok || body.ok === false) throw new Error(body.error || `request failed: ${res.status}`);
    ontologyData = body;
    renderOntology(body);
    ontologyStatusEl.textContent = "read-only T-Box Rules [experimental] and A-Box structure";
  } catch (err) {
    ontologyStatusEl.classList.add("error");
    ontologyStatusEl.textContent = err.message || "failed to load ontology";
  }
}

function setOntologyTab(tab) {
  document.querySelectorAll(".ontology-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.ontologyTab === tab);
  });
  for (const view of document.querySelectorAll(".ontology-view")) {
    view.classList.toggle("active", view.id === `ontology-${tab}`);
  }
}

function renderTrace(event) {
  const { kind, payload } = event;
  if (kind === "trace_status") return;
  const style = KIND_STYLE[kind] || { icon: "•", color: "var(--muted)" };
  const dir = directionFor(kind);
  const status = kind === "tool_finished" ? toolFailureStatus(payload) : "";
  const entry = document.createElement("details");
  entry.className = `trace-entry ${dir}${status ? ` trace-${status}` : ""}`;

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
  rebuildTraceStatusMap();
  sessionEvents
    .filter((event) => event.type === "trace" && event.kind !== "trace_status")
    .forEach(renderTrace);
}

function renderAnswer(evt) {
  const { answer, outcome, grounding } = evt;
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
  demoQuestionRegionEl.disabled = on;
  demoQuestionEl.disabled = on;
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
    if (event.type === "trace") {
      sessionEvents.push(event);
      if (event.kind === "trace_status") renderTraceHistory();
      else renderTrace(event);
    }
    else if (event.type === "answer") { sessionEvents.push(event); renderAnswer(event); setBusy(false); }
    else if (event.type === "error") {
      sessionEvents.push(event);
      setBusy(false);
      statusEl.innerHTML = `<span class="bad" style="color:var(--danger)">${event.message}</span>`;
    }
  };
}

/* ---------- ask ---------- */
async function submitQuestion(question) {
  if (!question || busy) return;
  renderUser(question);
  updateCopyState();
  setBusy(true);
  try {
    const res = await fetch("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, question }),
    });
    if (res.ok) return;
    setBusy(false);
    statusEl.innerHTML = `<span style="color:var(--danger)">request failed: ${res.status}</span>`;
  } catch {
    setBusy(false);
    statusEl.innerHTML = `<span style="color:var(--danger)">request failed</span>`;
  }
}

$("#ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const question = questionEl.value.trim() || selectedDemoQuestion();
  if (!question) return;
  questionEl.value = "";
  void submitQuestion(question);
});

function renderDemoQuestionOptions() {
  const selectedRegion = demoQuestionRegions.find(
    (region) => region.name === demoQuestionRegionEl.value,
  ) || demoQuestionRegions[0];
  demoQuestionRegionEl.replaceChildren();
  demoQuestionEl.replaceChildren();
  if (!selectedRegion) return;
  demoQuestionRegions.forEach((region) => {
    const option = document.createElement("option");
    option.value = region.name;
    option.textContent = `${region.name} (${region.questions.length})`;
    option.selected = region.name === selectedRegion.name;
    demoQuestionRegionEl.appendChild(option);
  });
  selectedRegion.questions.forEach((item, index) => {
    const option = document.createElement("option");
    option.value = String(index);
    option.textContent = item.question;
    demoQuestionEl.appendChild(option);
  });
}

function selectedDemoQuestion() {
  const region = demoQuestionRegions.find(
    (item) => item.name === demoQuestionRegionEl.value,
  );
  const index = Number(demoQuestionEl.value);
  return region?.questions?.[index]?.question || "";
}

async function loadDemoQuestions() {
  try {
    const res = await fetch("/demo-questions");
    const body = await res.json();
    demoQuestionRegions = Array.isArray(body.regions) ? body.regions : [];
  } catch {
    demoQuestionRegions = [];
  }
  demoQuestionRegionEl.replaceChildren();
  demoQuestionPickerEl.classList.toggle("hidden", demoQuestionRegions.length === 0);
  if (demoQuestionRegions.length) renderDemoQuestionOptions();
}

demoQuestionRegionEl.addEventListener("change", renderDemoQuestionOptions);

/* ---------- controls ---------- */
$("#toggle-trace").addEventListener("click", () => {
  sidePaneEl.classList.toggle("hidden");
});
$("#toggle-ontology").addEventListener("click", () => {
  openOntologyModal();
});
document.querySelectorAll(".ontology-tab").forEach((btn) => {
  btn.addEventListener("click", () => setOntologyTab(btn.dataset.ontologyTab));
});
$("#refresh-ontology").addEventListener("click", () => {
  loadOntology(true);
});
$("#close-ontology").addEventListener("click", closeOntologyModal);
ontologyModalEl.addEventListener("click", (event) => {
  if (event.target === ontologyModalEl) closeOntologyModal();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !ontologyModalEl.classList.contains("hidden")) {
    closeOntologyModal();
  }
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
void loadDemoQuestions();

/* ---------- settings modal ---------- */
const modal = $("#settings-modal");
const cfgError = $("#cfg-error");

function fillConfig(cfg) {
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
  ontologyData = null;
  clear(ontologyOverviewEl);
  clear(ontologyTBoxEl);
  clear(ontologyABoxEl);
  clear(ontologyRulesEl);
  ontologyStatusEl.classList.remove("error");
  if (!ontologyModalEl.classList.contains("hidden")) {
    loadOntology(true);
  } else {
    ontologyStatusEl.textContent = "Config changed. Open ontology to reload schema.";
  }
  await loadDemoQuestions();
  setBusy(false);
  statusEl.textContent = "config applied";
  connect();
});
