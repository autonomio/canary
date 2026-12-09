import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const html = readFileSync(new URL("../scripts/dashboard/index.html", import.meta.url), "utf8");
const [markup, script] = html.split("<script>");
const source = script.split("</script>")[0];

function element() {
  const listeners = new Map(), every = new Map();
  const attrs = {};
  return {
    value: "",
    hidden: false,
    dataset: {},
    listeners,
    every,
    attrs,
    classList: { add() {}, remove() {}, toggle() {} },
    addEventListener(name, handler) { listeners.set(name, handler); every.set(name, [...(every.get(name) || []), handler]); },
    setAttribute(name, value) { attrs[name] = value; },
    focus() { this.focused = true; },
    contains() { return false; },
    querySelectorAll() { return []; },
  };
}

function openQuestions({ mobile = false, storage = new Map(), href = "http://localhost/" } = {}) {
  // The real boot code binds the actions and fetches the run list.
  const elements = new Map(
    [...markup.matchAll(/\bid="([^"]+)"([^>]*)>/g)].map(([, id, tail]) => [
      id, { ...element(), hidden: /\shidden\b/.test(tail) },
    ]),
  );
  const list = elements.get("research-list");
  list.innerHTML = markup.match(/\bid="research-list"[^>]*>([\s\S]*?)<\/div>/)[1];
  const question = elements.get("f-q");
  const form = elements.get("research-form");
  form.reset = () => { question.value = ""; };
  elements.get("f-target").value = "50";
  elements.get("f-corrections").value = "3";
  const [, max, defaultValue] = markup.match(/id="f-correction-seconds"[^>]+max="(\d+)"[^>]+value="(\d+)"/);
  Object.assign(elements.get("f-correction-seconds"), { max, defaultValue, value: defaultValue });
  const dialog = elements.get("launch-dialog");
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; dialog.listeners.get("close")(); };
  const handlers = new Map(), browser = new Map(), requests = [];
  const location = { hash: new URL(href).hash, href, assign(url) { this.href = url.toString(); } };
  vm.runInNewContext(source, {
    URL, crypto: globalThis.crypto, Option: class { constructor(label, value) { this.label = label; this.value = value; } },
    document: {
      body: element(),
      documentElement: element(),
      getElementById: (id) => elements.get(id),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: (name, handler) => handlers.set(name, handler),
    },
    window: {
      matchMedia: () => ({ matches: mobile, addEventListener() {} }),
      addEventListener: (name, handler) => browser.set(name, handler),
      scrollTo() {},
    },
    location,
    sessionStorage: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key),
    },
    setInterval() {},
    setTimeout() {},
    clearTimeout() {},
    fetch(path, options) {
      return new Promise((resolve) => requests.push({ path, method: options?.method || "GET", body: options?.body, resolve }));
    },
  }, { filename: "scripts/dashboard/index.html" });

  async function respond(status, body, path = "/api/runs", method = "GET") {
    while (requests[0]?.path.endsWith("/documents") && !path.endsWith("/documents")) {
      requests.shift().resolve({ ok: true, status: 200, json: async () => ({ documents: [], unreadable: [] }) });
      await new Promise(setImmediate);
    }
    if (requests[0]?.path.endsWith("/prisma/questions") && !path.endsWith("/prisma/questions")) {
      requests.shift().resolve({ ok: false, status: 409, json: async () => ({ error: "The checklist requires a finished review bundle" }) });
      await new Promise(setImmediate);
    }
    const pending = requests.shift();
    assert.equal(pending?.path, path);
    assert.equal(pending.method, method);
    pending.resolve({ ok: status >= 200 && status < 300, status, json: async () => body });
    await new Promise(setImmediate);
    return pending.body && JSON.parse(pending.body);
  }

  function click(dataset) {
    const target = { dataset, closest: (selector) => selector === "button" ? target : null };
    handlers.get("click")({ target });
  }

  function keydown(key) {
    const event = { key, target: { closest: () => null, matches: () => false }, preventDefault() {} };
    handlers.get("keydown")(event);
  }

  return { list, elements, respond, click, keydown, location, requests, route: browser.get("hashchange") };
}

const runs = [
  { key: "lake", question: "What changes in lake water?", name: "Lake", status: "running", started_at: "2026-06-01T12:00:00Z" },
  { key: "soil", question: "What changes in forest soil?", name: "Soil", status: "failed", started_at: "2026-06-02T12:00:00Z" },
];
const service = { source_configuration: { local_text: true, epo: true }, pdf_extraction: { engine: "fixture" } };
const compiled = {
  source_yaml: 'question: What changes in lake water?\n',
  resolved: { research: { model: "research-model", effort: "xhigh" },
    audit: { model: "audit-model", effort: "xhigh", max_correction_rounds: 3, correction_seconds: 28800 },
    retrieval: { corpus: "fresh", selection: "coverage", target_papers: 50 } },
};

test("the question surface opens while the collapsed history loads", async () => {
  const { list, elements, respond } = openQuestions();
  assert.match(list.innerHTML, /Loading your research/);
  assert.equal(elements.get("composer").hidden, false);
  assert.equal(elements.get("questions-panel").hidden, true);
  await respond(200, { runs: [] });
  assert.match(list.innerHTML, /No questions yet/);
});

test("the question list recovers after a failed read", async () => {
  const { list, elements, respond, click } = openQuestions();
  const banner = elements.get("connection-error"), label = elements.get("connection-label");
  await respond(503, { error: "Fixture service unavailable" });
  assert.equal(banner.hidden, false);
  assert.equal(label.textContent, "Connection unavailable");
  assert.match(list.innerHTML, /Your workspace is unavailable/);
  click({ action: "refresh" });
  await respond(200, { runs: [] });
  assert.equal(banner.hidden, true);
  assert.equal(label.textContent, "Workspace connected");
  assert.match(list.innerHTML, /No questions yet/);
});

test("opening, searching, and closing history leaves the current question surface and draft intact", async () => {
  const { list, elements, respond, click, keydown, location } = openQuestions();
  const search = elements.get("research-search"), toggle = elements.get("questions-toggle");
  const draft = elements.get("f-q");
  draft.value = "My unfinished question";
  await respond(200, { runs });
  keydown("/");
  assert.equal(elements.get("questions-panel").hidden, false);
  assert.equal(toggle.attrs["aria-expanded"], "true");
  assert.equal(search.focused, true);
  search.listeners.get("input")({ target: { value: "lake water" } });
  assert.match(list.innerHTML, /lake water/);
  assert.doesNotMatch(list.innerHTML, /forest soil/);
  click({ action: "questions" });
  assert.equal(elements.get("questions-panel").hidden, true);
  assert.equal(toggle.focused, true);
  assert.equal(draft.value, "My unfinished question");
  assert.equal(location.hash, "");
  assert.equal(elements.get("composer").hidden, false);
});

test("selecting a question on mobile closes the panel and opens its evidence view", async () => {
  const { elements, respond, click, route, location, list } = openQuestions({ mobile: true });
  await respond(200, { runs });
  click({ action: "questions" });
  assert.equal(elements.get("main").inert, true);
  assert.equal(elements.get("research-search").focused, undefined);
  click({ open: "lake" });
  assert.equal(location.hash, "#research/lake/overview");
  route();
  assert.equal(elements.get("main").inert, false);
  assert.equal(elements.get("questions-panel").hidden, true);
  assert.equal(elements.get("composer").hidden, true);
  assert.equal(elements.get("detail").hidden, false);
  assert.equal(elements.get("workspace-title").textContent, runs[0].question);
  assert.match(list.innerHTML, /data-open="lake"[^>]*aria-current="true"/);
});

test("the dashboard interrupts only the displayed correction round", async () => {
  const { elements, respond, click, route, requests } = openQuestions();
  const correction = { round: 2, deadline_at: "2026-06-02T12:15:00Z", stop_reason: null, stream_reconnects: 12 };
  const correcting = { ...runs[0], status: "correcting", live: true, can_cancel: true, correction };
  await respond(200, { runs: [correcting] });
  click({ open: "lake" });
  route();
  while (requests.length) {
    const path = requests[0].path;
    await respond(200, { bundle: { state: "running" }, research: { kind: "question" } }, path);
  }
  assert.match(elements.get("detail").innerHTML, /Correction round 2 · deadline 2026-06-02 12:15:00 UTC · 12 stream reconnects/);
  click({ action: "interrupt-correction" });
  const stopped = { ...correction, stop_reason: "interrupted" };
  const sent = await respond(202, stopped, "/api/runs/lake/interrupt-correction", "POST");
  assert.deepEqual(sent, { round: 2 });
  await respond(200, { runs: [{ ...correcting, correction: stopped }] });
  assert.match(elements.get("detail").innerHTML, /Stopping correction/);
  assert.doesNotMatch(elements.get("detail").innerHTML, /data-action="interrupt-correction"/);
});

test("the dashboard resumes the saved phase of the selected question", async () => {
  const { elements, respond, click, route, requests } = openQuestions();
  const hold = { role:"audit", round:1, paused_at:"2026-06-02T12:15:00Z",
    native_error:{ code:"server_overloaded", category:"transient_provider_capacity", same_run_retryable:true } };
  const paused = { ...runs[0], status:"capacity_paused", live:false, can_resume:true, capacity_hold:hold };
  await respond(200, { runs:[paused] });
  click({ open:"lake" });
  route();
  while (requests.length) {
    await respond(200, { bundle:{state:"finished"}, research:{kind:"question"} }, requests[0].path);
  }
  assert.match(elements.get("detail").innerHTML, /data-action="resume">Resume research/);
  click({ action:"resume" });
  const body = await respond(202, { key:"lake", status:"starting" }, "/api/runs/lake/resume", "POST");
  assert.deepEqual(body, {});
  await respond(200, { runs:[{...paused, status:"starting", live:true, can_resume:false, capacity_hold:null}] });
  assert.doesNotMatch(elements.get("detail").innerHTML, /data-action="resume"/);
});

test("a fresh workspace URL can reopen the last question once its list is available", async () => {
  const storage = new Map([["canary-open-question", "soil"]]);
  const { respond, location } = openQuestions({ storage });
  assert.equal(location.hash, "");
  await respond(200, { runs });
  assert.equal(location.hash, "#research/soil/overview");
});

test("New question overrides history restoration even while the first list request is pending", async () => {
  const storage = new Map([["canary-open-question", "soil"]]);
  const { respond, location, click, route, elements } = openQuestions({ storage });
  click({ action: "new" });
  route();
  await respond(200, { runs });
  assert.equal(location.hash, "#research");
  assert.equal(elements.get("composer").hidden, false);
  assert.equal(elements.get("f-q").focused, true);
});

test("New question retries a failed keyword usage lookup", async () => {
  const { respond, elements, click } = openQuestions();
  const endpoint = "/api/sources/openalex/status";
  const focus = elements.get("f-q").listeners.get("focus");
  await respond(200, { runs });
  focus();
  click({ action: "new" });
  await respond(503, { error: "Fixture service unavailable" }, endpoint);
  const usage = elements.get("question-usage");
  assert.match(usage.innerHTML, /Keyword usage unavailable/);
  click({ action: "new" });
  await respond(200, { keyword_searches_today: 9 }, endpoint);
  assert.match(usage.innerHTML, /9 Canary keyword requests today/);
});

test("editing the next draft during post-submit history refresh keeps the composer open", async () => {
  const storage = new Map();
  const { respond, elements, location } = openQuestions({ storage });
  await respond(200, { runs });
  const form = elements.get("research-form"), question = elements.get("f-q");
  question.value = "What changes in lake water?";
  form.listeners.get("input")({ target: question });
  form.listeners.get("submit")({ preventDefault() {} });
  await respond(200, service, "/api/status");
  assert.equal(elements.get("f-correction-seconds").value, "28800");
  const preview = await respond(200, compiled, "/api/runs/compile", "POST");
  assert.deepEqual(preview.spec, { question: question.value });
  assert.match(elements.get("launch-plan").innerHTML, /28800 seconds per round/);
  const submit = elements.get("launch-next").listeners.get("click")();
  await respond(201, { key: "lake" }, "/api/runs", "POST");
  assert.equal(question.value, "");
  question.value = "What changes in river water?";
  form.listeners.get("input")({ target: question });
  await respond(200, { runs });
  await submit;
  assert.equal(location.hash, "");
  assert.equal(elements.get("composer").hidden, false);
  assert.equal(JSON.parse(storage.get("canary-research-draft")).q, question.value);
});

test("the launch dialog validates exact limits and context before submitting the question", async () => {
  const { respond, elements, requests } = openQuestions();
  await respond(200, { runs });
  elements.get("f-q").value = "What changes in lake water?";
  elements.get("f-target").value = "32";
  elements.get("f-corrections").value = "2";
  assert.equal(elements.get("f-correction-seconds").max, "86400");
  elements.get("f-correction-seconds").value = "86400";
  elements.get("f-selection").value = "citation_graph";
  elements.get("f-research-state").value = '{"reviewed_papers":[]}';
  elements.get("f-continue-research").checked = true;
  elements.get("research-form").listeners.get("submit")({ preventDefault() {} });
  const start = elements.get("launch-next");
  assert.equal(start.disabled, true);
  await respond(200, service, "/api/status");
  const resolved = { ...compiled.resolved, retrieval: { ...compiled.resolved.retrieval,
    selection: "citation_graph", target_papers: 32 }, audit: { ...compiled.resolved.audit, max_correction_rounds: 2, correction_seconds: 86400 } };
  const preview = await respond(200, { ...compiled, resolved }, "/api/runs/compile", "POST");
  assert.deepEqual(preview.spec, {
    question: "What changes in lake water?",
    retrieval: { selection: "citation_graph", target_papers: 32 },
    audit: { max_correction_rounds: 2, correction_seconds: 86400 }, research_state: { reviewed_papers: [] }, continue_research: true,
  });
  assert.match(elements.get("launch-plan").innerHTML, /Citation-guided/);
  assert.match(elements.get("launch-plan").innerHTML, /86400 seconds per round/);
  assert.equal(requests.length, 0);
  assert.equal(start.disabled, false);
  const submission = start.listeners.get("click")();
  const sent = await respond(201, { key: "lake" }, "/api/runs", "POST");
  await respond(200, { runs });
  await submission;
  assert.deepEqual(sent.spec, preview.spec);
  assert.equal(elements.get("launch-dialog").open, false);
});

test("a compiler error keeps launch disabled until validation succeeds", async () => {
  const { respond, elements, requests } = openQuestions();
  await respond(200, { runs });
  elements.get("f-q").value = "What changes in lake water?";
  elements.get("research-form").listeners.get("submit")({ preventDefault() {} });
  await respond(200, service, "/api/status");
  await respond(400, { error: "Fixture declaration error" }, "/api/runs/compile", "POST");
  assert.equal(elements.get("launch-next").disabled, true);
  assert.equal(elements.get("launch-error").textContent, "Fixture declaration error");
  assert.equal(requests.length, 0);
  elements.get("launch-retry").listeners.get("click")();
  await respond(200, compiled, "/api/runs/compile", "POST");
  assert.equal(elements.get("launch-next").disabled, false);
  assert.equal(elements.get("launch-error").hidden, true);
});

test("keyword search keeps discovery separate from starting a research run", async () => {
  const { respond, elements, requests } = openQuestions();
  await respond(200, { runs });
  elements.get("keyword-query").value = "Lake water";
  elements.get("keyword-limit").value = "2";
  const submit = elements.get("keyword-form").listeners.get("submit")({ preventDefault() {} });
  const sent = await respond(200, {
    query: "Lake water", status: "available", matched: 6, results: [{ title: "An indexed paper",
      url: "https://openalex.org/W1", authors: ["A. Reader"], year: 2025, venue: "Journal", abstract: "Indexed text." }],
  }, "/api/sources/openalex/search", "POST");
  await submit;
  assert.deepEqual(sent, { query: "Lake water", limit: 2 });
  assert.match(elements.get("keyword-status").textContent, /Showing 1 of 6 matches/);
  assert.match(elements.get("keyword-results").innerHTML, /Indexed abstract/);
  assert.equal(requests.length, 0);
});

test("YAML import fills the same draft controls without submitting a run", async () => {
  const { respond, click, elements, requests } = openQuestions();
  await respond(200, { runs });
  click({ action: "setup-research" });
  await respond(200, service, "/api/status");
  const input = elements.get("declaration-file");
  const yaml = "version: 1\nquestion: What changes in lake water?\n";
  input.files = [{ size: yaml.length, text: async () => yaml }];
  const imported = input.listeners.get("change")({ target: input });
  await new Promise(setImmediate);
  const resolved = { ...compiled.resolved, question: "What changes in lake water?",
    retrieval: { ...compiled.resolved.retrieval, target_papers: 40 },
    audit: { ...compiled.resolved.audit, max_correction_rounds: 1 } };
  const sent = await respond(200, { ...compiled, resolved }, "/api/runs/compile", "POST");
  await imported;
  assert.deepEqual(sent, { yaml });
  assert.equal(elements.get("f-q").value, resolved.question);
  assert.equal(elements.get("f-target").value, 40);
  assert.equal(elements.get("f-corrections").value, 1);
  assert.equal(requests.length, 0);
});

test("a disclosure is recorded from the review dialog as a decision on its disclosure subject", async () => {
  const { elements, respond, click, route, requests, location } = openQuestions();
  await respond(200, { runs });
  click({ open: "lake" });
  route();
  while (requests.length) {
    const path = requests[0].path;
    await respond(200, path.endsWith("/bundle") ? {bundle: {state:"running"}, research: {kind:"question"}} : {}, path);
  }
  const dialog = elements.get("review-dialog"), select = elements.get("review-edition");
  dialog.showModal = () => { dialog.open = true; };
  select.replaceChildren = () => {};
  elements.get("review-entries").replaceChildren = () => {};
  click({ action: "review-decisions" });
  const endpoint = "/api/runs/lake/review-decisions";
  await respond(200, {last_entry:"initial", entries:[]}, endpoint);
  const field = elements.get("disclosure-field"), answer = elements.get("disclosure-judgement");
  assert.equal(dialog.open, true);
  dialog.close = () => { dialog.open = false; };
  location.hash = "#research/lake/overview";
  route();
  assert.equal(dialog.open, false);
  while (requests.length) {
    const path = requests[0].path;
    await respond(200, path.endsWith("/bundle") ? {bundle: {state:"running"}, research: {kind:"question"}} : {}, path);
  }
  dialog.showModal();
  assert.equal(field.value, "description");
  assert.match(elements.get("disclosure-statement-hint").textContent, /only once the recorded searches and screening are complete/);
  field.value = "materials:code";
  field.listeners.get("change")();
  assert.match(elements.get("disclosure-statement-hint").textContent, /give the contact and the conditions/);
  assert.match(answer.innerHTML, /<option value="public">Publicly available<\/option><option value="on_request">Available on request<\/option>/);
  answer.value = "public";
  elements.get("disclosure-submit").listeners.get("click")();
  assert.equal(elements.get("disclosure-status").textContent, "Give the statement and your name.");
  elements.get("disclosure-statement").value = "Analysis scripts. ";
  elements.get("disclosure-locations").value = "https://github.com/lab/review-code\n\n/Users/lee/code ";
  elements.get("disclosure-name").value = "A. Lee";
  elements.get("disclosure-submit").listeners.get("click")();
  await new Promise(setImmediate);
  const sent = await respond(200, {last_entry:"one"}, endpoint, "POST");
  assert.deepEqual(sent.decision, {subject:"Analytic code", subject_id:"disclosure:materials:code", judgement:"public",
    status:"accepted", reason:"Analysis scripts.", evidence:["https://github.com/lab/review-code", "/Users/lee/code"],
    proposed_by:null, decided_by:{kind:"person", name:"A. Lee", role:"author", identity:"self_declared"}, checked_by:null});
  assert.equal(sent.expected_last_entry, "initial");
  assert.equal(elements.get("disclosure-statement").value, "");
  assert.equal(elements.get("disclosure-status").textContent, "Disclosure recorded.");
  await respond(200, {last_entry:"one", entries:[]}, endpoint);
});

test("review decisions show their evidence and download the selected edition", async () => {
  const { elements, respond, click, route, requests } = openQuestions();
  await respond(200, { runs });
  click({ open: "lake" });
  route();
  while (requests.length) {
    const path = requests[0].path;
    await respond(200, path.endsWith("/bundle") ? {bundle: {state:"running"}, research: {kind:"question"}} : {}, path);
  }
  const dialog = elements.get("review-dialog"), select = elements.get("review-edition");
  dialog.showModal = () => { dialog.open = true; };
  select.replaceChildren = () => {};
  elements.get("review-entries").replaceChildren = () => {};
  click({ action: "review-decisions" });
  const endpoint = "/api/runs/lake/review-decisions";
  const record = {id:"one", recorded_at:"2026-01-01", decision:{subject:"Report A", judgement:"include",
    status:"accepted", reason:"Methods meet criteria", evidence:["Methods <2>"],
    proposed_by:null, decided_by:{kind:"person",name:"S. Lee",role:"screener"}, checked_by:null}};
  const correction = {...record, id:"two", replaces:"one", decision:{...record.decision, judgement:"exclude"}};
  const shared = {...record, id:"disclosed", decision:{...record.decision, subject:"Analytic code", subject_id:"disclosure:materials:code", judgement:"on_request"}};
  await respond(200, {last_entry:"two", entries:[record, correction, shared]}, endpoint);
  const entries = elements.get("review-entries").innerHTML;
  assert.match(entries, /<summary>Replaced · Report A · include \(accepted\)<\/summary>/);
  assert.match(entries, /<dt>Replaced by<\/dt><dd><code>two<\/code>/);
  assert.match(entries, /<summary>Report A · exclude \(accepted\)<\/summary>/);
  assert.match(entries, /<summary>Analytic code · Available on request \(accepted\)<\/summary>/);
  assert.equal(entries.split("<dt>Subject ID</dt><dd><code>one</code>").length - 1, 2);
  assert.equal(elements.get("review-status").textContent, "This copy has no compact bundle file to verify.");
  assert.match(elements.get("review-entries").innerHTML, /Methods &lt;2&gt;/);
  assert.match(elements.get("review-entries").innerHTML, /S. Lee · screener \(self-declared\)/);
  assert.equal(elements.get("review-download").href, endpoint + "?last_entry=two");
  select.value = "one";
  select.listeners.get("change")();
  await respond(200, {last_entry:"one", entries:[record]}, endpoint + "?last_entry=one");
  assert.doesNotMatch(elements.get("review-entries").innerHTML, /Replaced/);
  assert.match(elements.get("review-entries").innerHTML, /<summary>Report A · include \(accepted\)<\/summary>/);
  select.value = "initial";
  select.listeners.get("change")();
  await respond(200, {last_entry:"initial",entries:[]}, endpoint + "?last_entry=initial");
  assert.match(elements.get("review-entries").innerHTML, /No decisions/);
  const input = elements.get("review-input");
  const request = {request_id:"correct", expected_last_entry:"one", decision:record.decision, replaces:"one"};
  input.files = [{text: async () => JSON.stringify(request)}];
  input.listeners.get("change")();
  await new Promise(setImmediate);
  const sent = await respond(409, {error:"Another edition was saved"}, endpoint, "POST");
  assert.deepEqual(sent, {...request, interface:"file_import"});
  assert.equal(elements.get("review-status").textContent, "Another edition was saved");
  const parallel = {...record, id:"three", decision:{...record.decision, subject_id:"one", judgement:"exclude"}};
  input.files = [{text: async () => JSON.stringify(parallel.decision)}];
  input.listeners.get("change")();
  await new Promise(setImmediate);
  const filled = await respond(200, {last_entry:"three"}, endpoint, "POST");
  assert.deepEqual(filled.decision, parallel.decision);
  assert.equal(filled.expected_last_entry, "two");
  assert.match(filled.request_id, /^dashboard-[0-9a-f]{32}$/);
  assert.equal("replaces" in filled, false);
  await respond(200, {last_entry:"three", entries:[record, correction, parallel]}, endpoint);
  const current = elements.get("review-entries").innerHTML;
  assert.equal(current.split("One of 2 current · ").length - 1, 2);
  assert.match(current, /<summary>Replaced · Report A · include/);
  assert.match(current, /Also current for this subject<\/dt><dd><code>three<\/code>/);
  assert.match(current, /Also current for this subject<\/dt><dd><code>two<\/code>/);
  input.listeners.get("change")();
  await new Promise(setImmediate);
  const repeated = await respond(200, {last_entry:"four"}, endpoint, "POST");
  assert.notEqual(repeated.request_id, filled.request_id);
  assert.equal(repeated.expected_last_entry, "three");
  await respond(200, {last_entry:"four", entries:[record, correction, parallel, {...parallel, id:"four"}]}, endpoint);
  click({ action: "review-decisions" });
  const separate = {...record, id:"other"};
  await respond(200, {last_entry:"other", entries:[record, separate]}, endpoint);
  const sameName = elements.get("review-entries").innerHTML;
  assert.match(sameName, /Report A appears under 2 different subject IDs/);
  assert.doesNotMatch(sameName, /One of 2 current/);
});

test("checklist route uses the dashboard shell and filters the recorded evidence", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  const item = {id:"24a", title:"Registration", heading:"Registration and protocol", status:"complete",
    elements:[{requirement:"Describe registration", status:"complete", basis:"reported",
      passages:[{supplier:"author", text:"Unregistered <review>", evidence:["entry", "Protocol"]}]},
      {requirement:"Other detail", status:"inapplicable", basis:"inapplicable", passages:[]}]};
  await respond(200, {question:"Lake water", citation:"Page et al.", counts:[], items:[item]}, "/api/runs/lake/prisma/checklist");
  const content = elements.get("checklist-content");
  assert.equal(elements.get("checklist-view").hidden, false);
  assert.equal(elements.get("detail").hidden, true);
  assert.doesNotMatch(content.innerHTML, /Lake water/);
  assert.match(content.innerHTML, /Complete · 1/);
  assert.match(content.innerHTML, /Unregistered &lt;review&gt;/);
  assert.match(content.innerHTML, /Other detail <small class="hint">\(inapplicable\)/);
  assert.match(content.innerHTML, /review-decisions\?last_entry=entry/);
  const empty = element(), filter = element(), all = element(), row = element();
  elements.set("checklist-empty", empty);
  filter.dataset = {checklistFilter:"missing"};
  all.dataset = {checklistFilter:"all"};
  row.dataset = {checklistStatus:"complete"};
  content.querySelectorAll = selector => selector.includes("-filter") ? [all, filter] : selector.includes("-status") ? [row] : [];
  const select = button => content.listeners.get("click")({currentTarget:content, target:{closest:()=>button}});
  select(filter);
  assert.equal(row.hidden, true);
  assert.equal(empty.hidden, false);
  select(all);
  assert.equal(row.hidden, false);
  assert.equal(empty.hidden, true);
});

const protocolDocument = {id:"protocol-0123456789abcdef", kind:"protocol", file_name:"<protocol>.md", format:"markdown",
  sha256:"a".repeat(64), bytes:10, uploaded_at:"t", passages:1, text:[{id:"protocol-0123456789abcdef-p0001", page:null, text:"Searches."}]};

async function openWithDocument(respond, key, documents) {
  await respond(200, {key, documents, unreadable: []}, `/api/runs/${key}/documents`);
  await respond(200, {edition:"e1", groups:[]}, `/api/runs/${key}/prisma/questions`);
  await respond(200, {question:"Q", citation:"Page et al.", counts:[], items:[]}, `/api/runs/${key}/prisma/checklist`);
  for (const d of documents) await respond(200, protocolDocument, `/api/runs/${key}/documents/${d.id}`);
}

test("checklist paints once with the author's documents and keeps them when a later read fails", async () => {
  const { elements, respond, location, route, requests } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  const content = elements.get("checklist-content");
  await respond(200, {key:"lake", documents:[protocolDocument], unreadable:[]}, "/api/runs/lake/documents");
  await respond(200, {edition:"e1", groups:[]}, "/api/runs/lake/prisma/questions");
  await respond(200, {question:"Q", citation:"Page et al.", counts:[], items:[]}, "/api/runs/lake/prisma/checklist");
  assert.doesNotMatch(content.innerHTML || "", /Author answers/);
  await respond(200, protocolDocument, "/api/runs/lake/documents/protocol-0123456789abcdef");
  assert.match(content.innerHTML, /&lt;protocol&gt;\.md/);
  route();
  await respond(503, {error:"The store is busy"}, "/api/runs/lake/documents");
  await respond(200, {edition:"e1", groups:[]}, "/api/runs/lake/prisma/questions");
  await respond(200, {question:"Q", citation:"Page et al.", counts:[], items:[]}, "/api/runs/lake/prisma/checklist");
  assert.match(content.innerHTML, /&lt;protocol&gt;\.md/);
  assert.match(content.innerHTML, /role="alert">Your documents could not be read: The store is busy\. These are from the last read\./);
  assert.equal(requests.length, 0);
});

test("a refresh keeps an answer being typed and reopens the sections that were open", async () => {
  const { elements, respond, location, route, requests } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  await openWithDocument(respond, "lake", [protocolDocument]);
  const content = elements.get("checklist-content");
  elements.set("checklist-document-status", element());
  const typed = {value: "Half an answer", defaultValue: ""};
  content.querySelectorAll = selector => selector.startsWith("form ") ? [typed] : [];
  const button = {dataset:{proposeDocument:protocolDocument.id}, disabled:false};
  const target = {closest:selector => selector === "[data-propose-document]" ? button : null};
  for (const handler of content.every.get("click")) handler({currentTarget:content, target});
  await new Promise(setImmediate);
  const posted = requests.splice(requests.findIndex(r => r.method === "POST"), 1)[0];
  posted.resolve({ok:true, status:202, json:async () => ({id:"p1", status:"complete", entries:["e9"], left_out:[], note:null})});
  await new Promise(setImmediate);
  assert.equal(requests.length, 0);
  typed.value = "";
  const section = {id:"checklist-item-7", open:true};
  content.querySelectorAll = selector => selector.startsWith("details") ? [section] : [];
  for (const handler of content.every.get("click")) handler({currentTarget:content, target});
  await new Promise(setImmediate);
  requests.splice(requests.findIndex(r => r.method === "POST"), 1)[0]
    .resolve({ok:true, status:202, json:async () => ({id:"p2", status:"complete", entries:["e10"], left_out:[], note:null})});
  await new Promise(setImmediate);
  const reopened = {open:false};
  content.contains = () => true;
  elements.set("checklist-item-7", reopened);
  await openWithDocument(respond, "lake", [protocolDocument]);
  assert.equal(reopened.open, true);
});

test("one document that cannot be read leaves the others listed and is named", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  const second = {...protocolDocument, id:"manuscript-0123456789abcdef", kind:"manuscript", file_name:"draft.md"};
  await respond(200, {key:"lake", documents:[protocolDocument, second], unreadable:[{id:"registration-0123456789abcdef", problem:"The stored record of registration-0123456789abcdef cannot be read"}]}, "/api/runs/lake/documents");
  await respond(200, {edition:"e1", groups:[]}, "/api/runs/lake/prisma/questions");
  await respond(200, {question:"Q", citation:"Page et al.", counts:[], items:[]}, "/api/runs/lake/prisma/checklist");
  await respond(200, protocolDocument, "/api/runs/lake/documents/protocol-0123456789abcdef");
  await respond(500, {error:"Disk error"}, "/api/runs/lake/documents/manuscript-0123456789abcdef");
  const content = elements.get("checklist-content");
  assert.match(content.innerHTML, /&lt;protocol&gt;\.md/);
  assert.doesNotMatch(content.innerHTML, /<strong>Manuscript<\/strong>/);
  assert.match(content.innerHTML, /These documents could not be read:<\/p><ul><li>The stored record of registration-0123456789abcdef cannot be read<\/li><li>draft\.md: Disk error<\/li><\/ul>/);
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Q", sections:[]}, "/api/runs/lake/prisma/methods");
  location.hash = "#research/lake/prisma";
  route();
  await openWithDocument(respond, "lake", [protocolDocument]);
  assert.doesNotMatch(content.innerHTML, /These documents could not be read/);
});

test("a read that finds no documents clears the list, and leaving the checklist closes the guide without reloading it", async () => {
  const { elements, respond, location, route, requests } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  await openWithDocument(respond, "lake", [protocolDocument]);
  const content = elements.get("checklist-content");
  assert.match(content.innerHTML, /data-propose-document=/);
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Q", sections:[]}, "/api/runs/lake/prisma/methods");
  location.hash = "#research/lake/prisma";
  route();
  await respond(200, {key:"lake", documents:[], unreadable:[{id:protocolDocument.id, problem:"The stored record cannot be read"}]}, "/api/runs/lake/documents");
  const question = {element:"7:2", title:"Search limits", requirement:"Limits", judgements:["reported","partial"], answers:[], status:"missing"};
  await respond(200, {edition:"e1", shared:[], groups:[{title:"Searches", elements:[question]}]}, "/api/runs/lake/prisma/questions");
  await respond(200, {question:"Q", citation:"Page et al.", counts:[], items:[]}, "/api/runs/lake/prisma/checklist");
  assert.doesNotMatch(content.innerHTML, /data-propose-document=/);
  assert.match(content.innerHTML, /These documents could not be read/);
  elements.set("checklist-person-name", {value:"A. Lee"});
  elements.set("checklist-author-status", element());
  const guide = elements.get("checklist-guide");
  guide.showModal = () => { guide.open = true; };
  elements.get("checklist-guide-body").querySelector = () => null;
  guide.close = () => { guide.open = false; for (const handler of guide.every.get("close")) handler(); };
  const target = {closest:selector => selector === "[data-guided-start]" ? {} : null};
  for (const handler of content.every.get("click")) handler({currentTarget:content, target});
  assert.equal(guide.open, true);
  content.innerHTML = "checklist still shown";
  location.hash = "#research/lake/methods";
  route();
  assert.equal(guide.open, false);
  await respond(200, {question:"Q", sections:[]}, "/api/runs/lake/prisma/methods");
  assert.equal(requests.length, 0);
  assert.notEqual(content.innerHTML, "checklist still shown");
});

test("a proposal that finishes after the reader moved to another run leaves that run's checklist alone", async () => {
  const { elements, respond, location, route, requests } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  await openWithDocument(respond, "lake", [protocolDocument]);
  const content = elements.get("checklist-content");
  elements.set("checklist-document-status", element());
  const button = {dataset:{proposeDocument:protocolDocument.id}, disabled:false};
  const target = {closest:selector => selector === "[data-propose-document]" ? button : null};
  for (const handler of content.every.get("click")) handler({currentTarget:content, target});
  location.hash = "#research/soil/prisma";
  route();
  await new Promise(setImmediate);
  const posted = requests.splice(requests.findIndex(r => r.method === "POST"), 1)[0];
  await openWithDocument(respond, "soil", []);
  const shown = content.innerHTML;
  posted.resolve({ok:true, status:202, json:async () => ({id:"p1", status:"complete", entries:["e9"], note:null})});
  await new Promise(setImmediate);
  assert.equal(posted.path, "/api/runs/lake/documents/protocol-0123456789abcdef/proposals");
  assert.equal(content.innerHTML, shown);
  assert.equal(requests.length, 0);
});

test("checklist shows where materials are, what the bundle keeps and where each abstract answer came from", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  const item = {id:"abstract-11", title:"Funding", heading:"Abstract", status:"missing",
    elements:[{requirement:"Identify the primary funding source for the review.", status:"missing", basis:"saved_run", location:"#answer-abstract-11-1",
      passages:[{supplier:"run", text:"Funding was not disclosed.", evidence:["/disclosures/support"]},
        {supplier:"run", text:"Analytic code · Publicly available: Scripts.\nPublic link: https://github.com/lab/code", evidence:["/disclosures/materials:code"]}]},
      {requirement:"Title", status:"missing", basis:"saved_run", location:"#answer-abstract-11-2",
      passages:[{supplier:"run", text:"Title withheld.", evidence:["/methods/planned", "/coverage/discovered_candidates", "/paper_selection/selection/decisions", "/disclosures/description"]}]}]};
  const availability = [{label:"Analytic code", text:"Publicly available: Scripts.\nPublic link: https://github.com/lab/code"},
    {label:"Review bundle", text:"Full papers: not retained. <kept>"}];
  await respond(200, {question:"Lake water", citation:"Page et al.", counts:[], availability, items:[item]}, "/api/runs/lake/prisma/checklist");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<summary>Materials and what the bundle keeps<\/summary>/);
  assert.match(html, /Funding was not disclosed./);
  assert.match(html, /<span class="checklist-line">Analytic code · Publicly available: Scripts.<\/span><span class="checklist-line">Public link: <a href="https:\/\/github.com\/lab\/code" target="_blank" rel="noopener noreferrer">https:\/\/github.com\/lab\/code<\/a><\/span><\/p>/);
  assert.match(html, /<dt>Analytic code<\/dt><dd><p>Publicly available: Scripts.<\/p><p>Public link: https:\/\/github.com\/lab\/code<\/p>/);
  assert.match(html, /Full papers: not retained. &lt;kept&gt;/);
  assert.match(html, /Funding was not disclosed.<\/p><p class="hint checklist-source" title="\/disclosures\/support"><span class="checklist-supplier" data-supplier="record">Canary record<\/span> The authors’ disclosures/);
  assert.match(html, /Title withheld.<\/p><p class="hint checklist-source" title="[^"]+"><span class="checklist-supplier" data-supplier="record">Canary record<\/span> Planned searches and their progress · Records found after removing duplicates · Screening decisions in the saved review · The authors’ disclosures/);
});

test("checklist shows the draft title, whether it carries the systematic-review label and any unfinished work", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/prisma";
  route();
  const endpoint = "/api/runs/lake/prisma/checklist";
  const title = {text:"Caffeine <and> sprint", description:"Caffeine <and> sprint.", systematic:false, unfinished:["Search q1 on OpenAlex is unfinished: it stopped after 2 pages."]};
  await respond(200, {question:"Lake water", citation:"Page et al.", counts:[], availability:[], items:[], title}, endpoint);
  let html = elements.get("checklist-content").innerHTML;
  assert.match(html, /data-title-offered="no"><h2>Draft title<\/h2><p class="checklist-title-text">Caffeine &lt;and&gt; sprint<\/p><p>The systematic-review label is withheld until the recorded work supports it.<\/p>/);
  assert.match(html, /<h3>Unfinished work<\/h3><ul><li>Search q1 on OpenAlex is unfinished: it stopped after 2 pages.<\/li><\/ul>/);
  const offered = openQuestions();
  await offered.respond(200, { runs });
  offered.location.hash = "#research/lake/prisma";
  offered.route();
  await offered.respond(200, {question:"Lake water", citation:"Page et al.", counts:[], availability:[], items:[],
    title:{text:"Caffeine and sprint: a systematic review", description:"Caffeine and sprint.", systematic:true, unfinished:[]}}, endpoint);
  html = offered.elements.get("checklist-content").innerHTML;
  assert.match(html, /data-title-offered="yes"><h2>Draft title<\/h2><p class="checklist-title-text">Caffeine and sprint: a systematic review<\/p>/);
  assert.doesNotMatch(html, /Unfinished work|label is withheld/);
});

test("checklist links inherit the dashboard theme and the toggle keeps the checklist open", () => {
  for (const theme of ["dark", "light"]) {
    const overview = new URL(theme === "light" ? "http://localhost/?theme=light" : "http://localhost/");
    const url = new URL("#research/lake/checklist", overview);
    const { elements, location } = openQuestions({href:url.href});
    assert.equal(elements.get("checklist-view").hidden, false);
    const toggle = elements.get("theme-toggle");
    assert.equal(toggle.textContent, theme === "light" ? "Dark" : "Light");
    toggle.listeners.get("click")();
    const next = new URL(location.href);
    assert.equal(next.hash, url.hash);
    assert.equal(next.searchParams.get("theme"), theme === "light" ? null : "light");
  }
});

test("item 2 links to an abstract entry and its recorded passage in the dashboard", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, {runs});
  const endpoint = "/api/runs/lake/prisma/checklist";
  const report = {question:"Lake water", counts:[], citation:"Page et al.", items:[
    {id:"2", heading:"Abstract", title:"Structured abstract", status:"partial", elements:[{location:"#answer-2-1",
      requirement:"Report a structured abstract.", basis:"reported", status:"partial",
      passages:[{text:"Reviewed abstract wording.", supplier:"author", evidence:["note", "Signed statement"]}]}], see_also:["abstract-2"]},
    {id:"abstract-2", heading:"Abstract", title:"Objectives", status:"complete", elements:[
      {requirement:"State the question.", basis:"saved_run", status:"complete", location:"#answer-abstract-2-1",
       passages:[{text:"What changes in lake water?", supplier:"run", evidence:["/answer/question"]}]}]}
  ]};
  const content = elements.get("checklist-content");
  location.hash = "#research/lake/checklist";
  route();
  await respond(200, report, endpoint);
  assert.equal((content.innerHTML.match(/<details\b/g) || []).length, report.items.length);
  assert.ok(content.innerHTML.includes("<p class=\"checklist-passage\">What changes in lake water?</p>"));
  assert.match(content.innerHTML, /<span class="checklist-supplier" data-supplier="record">Canary record<\/span> The question that started this review/);
  assert.doesNotMatch(content.innerHTML, /<blockquote>|>(?:Partly answered|Answered)\.<|Canary’s research record|Page et al/);
  assert.match(content.innerHTML, /Checklist adapted from/);
  const abstract = content.innerHTML.split('id="checklist-item-2"')[1].split("</details>")[0];
  assert.match(abstract, /Reviewed abstract wording/);
  assert.match(abstract, /review-decisions\?last_entry=note/);
  assert.equal(content.innerHTML.split('id="checklist-answer-2-1"').length, 2);
  assert.match(abstract, /What changes in lake water\?/);
  assert.equal(content.innerHTML.split('id="checklist-answer-abstract-2-1"').length, 2);
  for (const id of ["answer-2-1", "item-abstract-2", "answer-abstract-2-1"]) {
    const href = "#research/lake/checklist/" + id;
    assert.equal(content.innerHTML.includes('href="' + href + '"'), id === "item-abstract-2");
    assert.ok(content.innerHTML.includes('id="checklist-' + id + '"'));
    const section = {...element(), parentElement:{closest:()=>null}};
    const target = {...element(), closest:()=>section, matches:()=>id.startsWith("item"), querySelector:()=>section};
    content.contains = node => node === target;
    elements.set("checklist-" + id, target);
    location.hash = href;
    route();
    await respond(200, report, endpoint);
    assert.equal(section.open, true);
    assert.ok(section.focused || target.focused);
  }
});

test("methods appendix shows the saved claim beside its quotation", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Lake water", sections:[{title:"Claims and supporting passages",
    entries:[{label:"C1", text:"Recorded claim", passages:[{source:"p1", text:"First quotation", warning:"Unverified <quotation>"},
      {source:"p2", text:"A <measurement>", document:"W1, accepted manuscript in Europe PMC, read from europepmc.org/a"}]}]}]},
    "/api/runs/lake/prisma/methods");
  assert.doesNotMatch(elements.get("checklist-content").innerHTML, /Lake water/);
  assert.match(elements.get("checklist-content").innerHTML, /First quotation<footer>p1 · Unverified &lt;quotation&gt;<\/footer>/);
  assert.match(elements.get("checklist-content").innerHTML, /A &lt;measurement&gt;<footer>p2 · W1, accepted manuscript in Europe PMC, read from europepmc.org\/a<\/footer>/);
  assert.equal(elements.get("prisma-methods").attrs["aria-current"], "page");
  location.hash = elements.get("prisma-checklist").href;
  route();
  await respond(200, {question:"Lake water", counts:[], items:[]}, "/api/runs/lake/prisma/checklist");
  assert.equal(elements.get("prisma-checklist").attrs["aria-current"], "page");
  assert.equal(elements.get("prisma-methods").attrs["aria-current"], "false");
});

test("methods groups repeated headings within each section and keeps each entry's evidence", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Lake water", sections:[
    {title:"Eligibility", entries:[{label:"Full-paper check", text:"Measure depth"},
      {label:"Screening instruction", text:"Read the abstract"}, {label:"Full-paper check", text:"Check the dates"}]},
    {title:"Searches", entries:[{label:"Recorded limitation", text:"One source"}, {label:"Recorded limitation", text:"One language"}]},
    {title:"Checks", entries:[{label:"Round one", text:"First", url:"https://example.org/evaluation"},
      {label:"Other", text:"Separate"}, {label:"Round one", text:"Second", passages:[{text:"Quote", source:"Paper"}]}]}
  ]}, "/api/runs/lake/prisma/methods");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /Screening instructions<\/h3>.*Full-paper checks<\/h3>/s);
  assert.match(html, /Search and screening limits<\/h3><div><ul><li>.*One source.*<\/li><li>.*One language/s);
  assert.equal(html.split("<h3>Round one</h3>").length, 2);
  assert.match(html, /First<\/p><a href="https:\/\/example.org\/evaluation".*?<\/li><li>.*Second<\/p><blockquote>Quote<footer>Paper/s);
});

test("a disclosure's public link opens from the methods appendix and a local path stays text", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Lake water", sections:[{title:"Disclosures", entries:[{label:"Protocol location",
    text:"Available: The protocol is deposited on OSF.\nPublic link: https://osf.io/abc12/\nLocation given: /Users/lee/protocol.docx (not a public link)\nRecorded by: A. Lee"},
    {label:"Registry", text:"Registry: PROSPERO\nRegistry record supplied by the author: https://localhost/record"}]}]},
    "/api/runs/lake/prisma/methods");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<dt>Public link<\/dt><dd><a href="https:\/\/osf.io\/abc12\/" target="_blank" rel="noopener noreferrer">https:\/\/osf.io\/abc12\/<\/a><\/dd>/);
  assert.match(html, /<dt>Location given<\/dt><dd>\/Users\/lee\/protocol.docx \(not a public link\)<\/dd>/);
  assert.doesNotMatch(html, /<a href="https:\/\/localhost/);
});

test("methods search entries list their fields and fold the submitted request", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Lake water", sections:[{title:"Searches", entries:[{label:"q1 · openalex · Round 1",
    text:"lake water quality\nProposed in the original protocol, recorded 2026-12-02T05:17:03.791499+00:00.\n" +
      "Submitted as: https://api.openalex.org/works?search=lake+water&cursor=%2A\nFilters: none in the request\n" +
      "First search: 2026-12-02T05:17:06+00:00\nReached the page limit for this round."},
    {label:"Recorded limitation", text:"Only one source: OpenAlex"}]}]}, "/api/runs/lake/prisma/methods");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<p class="review-prose">lake water quality<\/p><p class="review-prose">Proposed in the original protocol, recorded <time datetime="2026-12-02T05:17:03.791499\+00:00"/);
  assert.match(html, /<dl class="study-fields methods-fields"><dt>Submitted as<\/dt><dd><details class="methods-url"><summary>api.openalex.org\/works<\/summary><code>https:\/\/api.openalex.org\/works\?search=lake\+water&amp;cursor=%2A<\/code><\/details><\/dd><dt>Filters<\/dt><dd>none in the request<\/dd><dt>First search<\/dt><dd><time datetime="2026-12-02T05:17:06\+00:00"/);
  assert.match(html, /<\/dl><p class="review-prose">Reached the page limit for this round.<\/p>/);
  assert.match(html, /<p class="review-prose">Only one source: OpenAlex<\/p>/);
});

test("methods report and study entries fold file hashes and lay out a one-report study as a field", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  const hash = "6580e518b7dcd23d03ca47310bf6bdcc4dee7bf8525b3b2ed8699a79b9d1d007";
  await respond(200, {question:"Lake water", sections:[{title:"Reports and studies", entries:[
    {label:"W1 · report read", text:`Database record: https://openalex.org/W1\nFile SHA-256: ${hash}`},
    {label:"S2 · study", text:"Ortiz 2021 sprint study\nReport W3 (primary report): match confirmed. Single report."}]}]},
    "/api/runs/lake/prisma/methods");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, new RegExp(`<dt>File SHA-256</dt><dd><details class="methods-url"><summary>6580e518b7dc…</summary><code>${hash}</code></details></dd>`));
  assert.match(html, /<p class="review-prose">Ortiz 2021 sprint study<\/p><dl class="study-fields methods-fields"><dt>Report W3 \(primary report\)<\/dt><dd>match confirmed. Single report.<\/dd><\/dl>/);
});

test("methods appendix draws the record flow from the same table as the appendix text", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  const row = (stage, label, value, side = false) => ({stage, label, value, side});
  await respond(200, {question:"Lake water", sections:[], flow:{
    template:"PRISMA 2020 flow diagram for updated reviews which included searches of databases and registers only",
    differences:["10 records were screened or await screening, but 11 unique records were fetched."],
    table:[row("Identification", "Records fetched", "at least 12"), row("Identification", "Matches never fetched", "at most 8", true),
      row("Screening", "Excluded at screening", "5 (3 by people; 2 by software alone)", true),
      row("Included", "Newly found studies", "1")]}}, "/api/runs/lake/prisma/methods");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<section class="record-flow" aria-label="Record flow">/);
  assert.match(html, /flow diagram for updated reviews/);
  assert.match(html, /role="status">Draft: 10 records were screened or await screening, but 11 unique records were fetched.<\/p>/);
  assert.match(html, /<h4>Identification<\/h4><div><p><span>Records fetched<\/span> <strong>at least 12<\/strong><\/p><\/div><div><p><span>Matches never fetched<\/span> <strong>at most 8<\/strong>/);
  assert.match(html, /Excluded at screening<\/span> <strong>5 \(3 by people; 2 by software alone\)<\/strong>/);
  assert.match(html, /Newly found studies<\/span> <strong>1<\/strong>/);
});

test("methods appendix without a saved flow draws no diagram", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/methods";
  route();
  await respond(200, {question:"Lake water", sections:[]}, "/api/runs/lake/prisma/methods");
  assert.doesNotMatch(elements.get("checklist-content").innerHTML, /record-flow/);
});

test("evaluation view compares the selection modes on the studies both runs retrieved", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/evaluation/EV-0123456789ab";
  route();
  const rate = (found, total) => ({ found, total, rate: found / total, lower: 0.1, upper: 0.9 });
  await respond(200, { id: "EV-0123456789ab", scope: { purpose: "reported", reviews: ["Held_2021", "Other_2020"], modes: ["coverage-guided", "screen-all"] },
    screening: [{ review: "Held_2021", mode: "screen-all", screening: { retained: [{ id: "w3", title: "Study <three>" }], excluded: [], unscreened: [] } }],
    comparisons: {
      Held_2021: { status: "scored", denominator: "3 studies the reference review included that both runs retrieved",
        records: { retrieved_by_both: 3, "retrieved_only_by_coverage-guided": 2, "retrieved_only_by_screen-all": 1 },
        modes: { "coverage-guided": rate(1, 3), "screen-all": rate(3, 3) }, only_screen_all: ["w3", "w4"], only_coverage_guided: [],
        retrieved_by_one: { "coverage-guided": ["w1"], "screen-all": [] },
        conclusion: { status: "pending", rule: "A study only screen-all kept changes a synthesis.", reason: "Conclusions are compared once both modes have saved syntheses." } },
      Other_2020: { status: "pending", reason: "Screen-all selection has not been scored on this review." } } },
    "/api/evaluations/EV-0123456789ab");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<h3>Selection modes compared<\/h3>/);
  assert.match(html, /<dt>Coverage-guided<\/dt><dd><p>1 of 3 · 33\.3%/);
  assert.match(html, /<dt>Screen-all<\/dt><dd><p>3 of 3 · 100\.0%/);
  assert.match(html, /3 records both runs retrieved · 2 only the coverage-guided run · 1 only the screen-all run/);
  assert.match(html, /Kept only by screen-all<\/dt><dd><ul><li>Study &lt;three&gt;<\/li><li><code>w4<\/code><\/li><\/ul>/);
  assert.match(html, /Retrieved only by coverage-guided<\/dt><dd><ul><li><code>w1<\/code>/);
  assert.match(html, /Pending: Conclusions are compared once both modes have saved syntheses\.<\/p><p class="hint">Rule frozen before the runs: A study only screen-all kept changes a synthesis\./);
  assert.match(html, /<h4>Other_2020<\/h4><p>Pending: Screen-all selection has not been scored on this review\.<\/p>/);
});

test("evaluation view shows which extraction matches a model paired and why", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/evaluation/EV-0123456789ab";
  route();
  await respond(200, { id: "EV-0123456789ab", scope: { purpose: "reported", extraction_split: "TEST" },
    extraction: { reference_records: 2, on_papers_read: 2, not_read: 0, split: "TEST", fields: {},
      results: { matched: { found: 1, total: 2, rate: 0.5, lower: 0.1, upper: 0.9 }, matched_by: { name: 0, judge: 1 }, unmatched: [] },
      matcher: { model: "judge-model", effort: "high", requests: 1, prompt_sha256: "abcdef0123456789" },
      judged: [{ reference_id: 1, paper: "pmc1", accepted: true, reason: "Death <is> mortality.",
        reference: { outcome: "Mortality", intervention: "Drug A", comparator: "Placebo" },
        canary: { outcome: "Death", intervention: "Drug A", comparator: "Placebo" } },
        { reference_id: 2, paper: "pmc1", accepted: false, reason: "No result names Drug B.",
          reference: { outcome: "Death", intervention: "Drug B", comparator: "Placebo" }, canary: null }] },
    unresolved: [{ kind: "unmatched_result", reference_id: 2, paper: "pmc1", outcome: "Death", reason: "arm", judged: "No result names Drug B." }] },
    "/api/evaluations/EV-0123456789ab");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<dt>Matched by<\/dt><dd><p>0 by name · 1 paired by a language model<\/p><p class="hint">judge-model · effort high · 1 paper asked · prompt <code title="abcdef0123456789">abcdef012345<\/code>/);
  assert.match(html, /<summary>2 model pairings<\/summary>/);
  assert.match(html, /<strong>Used<\/strong> · <code>1<\/code> · pmc1<br>Reference: Mortality \(Drug A vs Placebo\)<br>Canary: Death \(Drug A vs Placebo\)<br><span class="hint">Death &lt;is&gt; mortality\.<\/span>/);
  assert.match(html, /<strong>Not used<\/strong> · <code>2<\/code> · pmc1<br>Reference: Death \(Drug B vs Placebo\)<br>Canary: no result/);
  assert.match(html, /Reference result not matched<\/strong>.*<span class="hint">Model: No result names Drug B\.<\/span>/s);
});

test("evaluation view explains a real difference with the syntheses it rests on", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/evaluation/EV-0123456789ab";
  route();
  const rate = { found: 1, total: 1, rate: 1, lower: 0.2, upper: 1 };
  await respond(200, { id: "EV-0123456789ab", scope: { purpose: "reported" },
    screening: [{ review: "Held_2021", mode: "screen-all", screening: { retained: [{ id: "w2", title: "Study two" }], excluded: [], unscreened: [] } }],
    comparisons: { Held_2021: { status: "scored", denominator: "1 study", records: {}, modes: { "coverage-guided": rate, "screen-all": rate },
      only_screen_all: [], only_coverage_guided: [], retrieved_by_one: {},
      conclusion: { status: "scored", material: true, rule: "Frozen rule.", added: ["w2"],
        verdict: "Real difference: a synthesis using a study only screen-all kept differs from coverage-guided in direction or significance.",
        matcher: { model: "judge-model", effort: "high" },
        syntheses: [{ synthesis_id: "S1", outcome: "Recall", comparison: "Training vs none", studies_only_screen_all_kept: ["w2"],
          counterpart_id: "G1", paired_by: "model", compared_by: "estimates", reason: "Recall is <memory>.",
          screen_all: { estimate: -0.2, lower: -0.4, upper: -0.1 }, coverage_guided: { estimate: 0.3, lower: 0.1, upper: 0.5 },
          direction_changed: true, significance_changed: false, changed: true },
          { synthesis_id: "S2", outcome: "Speed", comparison: null, studies_only_screen_all_kept: ["w2"], counterpart_id: null,
            note: "The coverage-guided run recorded no synthesis of this comparison.", changed: null }] } } } },
    "/api/evaluations/EV-0123456789ab");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /<p>Real difference: a synthesis using a study only screen-all kept differs/);
  assert.match(html, /<strong>Recall · Training vs none<\/strong>\s*<br><span class="hint">Uses a study only screen-all kept:<\/span><ul><li>Study two<\/li><\/ul>/);
  assert.match(html, /Coverage-guided synthesis G1, paired by the model · compared by estimates/);
  assert.match(html, /Screen-all -0\.2 \(95% CI -0\.4 to -0\.1\) · coverage-guided 0\.3 \(95% CI 0\.1 to 0\.5\)/);
  assert.match(html, /Direction changed · significance unchanged/);
  assert.match(html, /Model: Recall is &lt;memory&gt;\./);
  assert.match(html, /<strong>Speed<\/strong>.*The coverage-guided run recorded no synthesis of this comparison\./s);
  assert.match(html, /Syntheses paired by judge-model · effort high/);
});

test("evaluation view states how a frozen extraction sample was drawn", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/evaluation/EV-0123456789ab";
  route();
  await respond(200, { id: "EV-0123456789ab", scope: { purpose: "reported", extraction_split: "TEST",
    extraction_sample: { size: 20, of: 110, seed: 20261204 } } }, "/api/evaluations/EV-0123456789ab");
  assert.match(elements.get("checklist-content").innerHTML,
    /<dt>Extraction<\/dt><dd>TEST split · 20 of 110 articles, drawn at random with seed 20261204<\/dd>/);
});
test("evaluation errors name the paper, the Canary result and the selection mode", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/evaluation/EV-0123456789ab";
  route();
  await respond(200, { id: "EV-0123456789ab", scope: { purpose: "reported" },
    disagreements: [
      { kind: "extraction_wrong", field: "events", arm: "intervention", reference_id: 379, paper: "pmc1475568", reference_outcome: "Readmission",
        study_result_id: "S08R004", group_id: "S08G2", matched_by: "judge", reference: "25", canary: "42%" },
      { kind: "canary_include_reference_exclude", review: "Held_2021", mode: "screen-all", id: "w1960118502" }],
    unresolved: [
      { kind: "ambiguous_match", reference_id: 101, paper: "pmc4188762", outcome: "Mean blood pressure", study_result_ids: ["S15R006"] },
      { kind: "unmatched_result", reference_id: 106, paper: "pmc4188762", outcome: "Heart rate", intervention: "Remifentanil",
        comparator: "Saline", reason: "arm" }] }, "/api/evaluations/EV-0123456789ab");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /Wrong extracted value<\/strong> · field events · intervention arm<br>Reference result <code>379<\/code> on PMC1475568<br><span class="hint">Readmission · Canary result <code>S08R004<\/code>, group <code>S08G2<\/code>, paired by the model<\/span><br><span class="hint">Reference 25 · Canary 42%<\/span>/);
  assert.match(html, /Canary included at title and abstract; the reference excluded<\/strong> · Held_2021 · screen-all<br><a href="https:\/\/openalex.org\/W1960118502" target="_blank" rel="noopener">OpenAlex W1960118502<\/a>/);
  assert.match(html, /Ambiguous extraction match<\/strong><br>Reference result <code>101<\/code> on PMC4188762<br><span class="hint">Mean blood pressure · Canary results <code>S15R006<\/code><\/span>/);
  assert.match(html, /Reference result not matched<\/strong> · Heart rate · no Canary result named both arms<br>Reference result <code>106<\/code> on PMC4188762<br><span class="hint">Remifentanil vs Saline<\/span>/);
});
test("evaluation errors recorded without an outcome name take it from the model pairing of the same reference result", async () => {
  const { elements, respond, location, route } = openQuestions();
  await respond(200, { runs });
  location.hash = "#research/lake/evaluation/EV-0123456789ab";
  route();
  await respond(200, { id: "EV-0123456789ab", scope: { purpose: "reported" },
    extraction: { fields: {}, results: { matched: null, matched_by: { name: 0, judge: 1 }, unmatched: [] },
      judged: [{ reference_id: 332, paper: "pmc5617873", accepted: true, reason: "Same scale.",
        reference: { outcome: "CGI-I score", intervention: "Aripiprazole", comparator: "Placebo" }, canary: null },
        { reference_id: 101, paper: "pmc4188762", accepted: true, reason: "Same.", reference: { outcome: "Mean blood pressure" }, canary: null }] },
    disagreements: [{ kind: "extraction_wrong", field: "mean", arm: "intervention", reference_id: 332, paper: "pmc5617873",
      study_result_id: "S03R009", group_id: "S03G2", matched_by: "judge", reference: "2.4", canary: "2.7 (SE 0.1)" }],
    unresolved: [{ kind: "ambiguous_match", reference_id: 101, study_result_ids: ["S15R006"] }] }, "/api/evaluations/EV-0123456789ab");
  const html = elements.get("checklist-content").innerHTML;
  assert.match(html, /Reference result <code>332<\/code> on PMC5617873<br><span class="hint">CGI-I score · Canary result <code>S03R009<\/code>/);
  assert.match(html, /Ambiguous extraction match<\/strong><br>Reference result <code>101<\/code> on PMC4188762<br><span class="hint">Mean blood pressure · Canary results <code>S15R006<\/code>/);
});

test("the dashboard submits a portable claim selection and displays its receipt", async () => {
  const ui = openQuestions();
  await ui.respond(200, {runs: []});
  const el = id => ui.elements.get(id);
  const form = el("recheck-form");
  el("recheck-file").files = ["fixture export"];
  el("recheck-claims").value = "C1, C3";
  const submission = form.listeners.get("submit")({preventDefault() {}});
  const upload = ui.requests.shift();
  assert.equal(upload.path, "/api/inputs");
  assert.equal(upload.method, "POST");
  assert.equal(upload.body, "fixture export");
  upload.resolve({ok: true, json: async () => ({id: "archive-input"})});
  await new Promise(setImmediate);
  assert.deepEqual(await ui.respond(202, {id: "receipt-1"}, "/api/rechecks", "POST"),
    {input_id: "archive-input", claim_ids: ["C1", "C3"]});
  await ui.respond(200, {
    id: "receipt-1", status: "complete", snapshot: {scope: {question: "Frozen corpus scope"}},
    claims: [
      {claim_id: "C1", verdict: "materially_narrower", uncertainty: "moderate", passage_ids: ["P1"],
       sources: [{passage_id: "P1", status: "verified", material: "reacquired", excerpt: "Exact historical quotation"}],
       original: {claim: {text: "<frozen statement>"}, last_check: {assessment: "correction_needed"},
         excluded_premise_ids: ["C2"]}, narrower_statement: "Narrower observation", required_premise_ids: []},
      {claim_id: "C3", verdict: "unassessed", reason: "Historical source unavailable",
       sources: [{passage_id: "P3", status: "unavailable", reason: "Original body SHA-256 mismatch."}],
       passage_ids: [], required_premise_ids: []}
    ]
  }, "/api/rechecks/receipt-1");
  await submission;
  const receipt = el("recheck-result").innerHTML;
  assert.match(receipt, /Frozen corpus scope/);
  assert.match(receipt, /&lt;frozen statement&gt;/);
  assert.match(receipt, /correction needed/);
  assert.match(receipt, /2\/3 Moderate/);
  assert.match(receipt, /Narrower observation/);
  assert.match(receipt, /Exact historical quotation/);
  assert.match(receipt, /Historical source unavailable/);
  assert.match(receipt, /Reacquired, both hashes matched/);
  assert.match(receipt, /Original body SHA-256 mismatch/);
  assert.match(receipt, /\/api\/rechecks\/receipt-1\/contribution/);
});
