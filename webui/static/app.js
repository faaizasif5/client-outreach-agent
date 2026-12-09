"use strict";
// Resume studio page. No framework: small DOM helpers, hash routes (#/new, #/projects, #/s/<id>).
// All text goes in with textContent, never innerHTML: job descriptions and notes are just text here.
// Every screen: a header, then a panel on the left and the stage (the page you're making) on the right.

const PLACEHOLDER = /\[\?[^\]]*\]/g;
const state = { options: [], labels: [], usage: null, sessions: [], projects: {}, filter: "all", panel: { mode: "empty" } };
const $ = (sel) => document.querySelector(sel);

// ------------------------------------------------------------------ helpers

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;   // CSSOM: allowed by the page's CSP, style attributes aren't
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(method, path, body) {
  const headers = {};   // the key travels in the studio's cookie
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  let data = {};
  try { data = await res.json(); } catch (_) { /* not JSON */ }
  if (!res.ok) throw new Error(data.error || `The studio answered ${res.status}.`);
  return data;
}

const fileUrl = (sid, rel) => `/api/sessions/${sid}/file/${rel}`;

let toastTimer;
function toast(message, bad = false) {
  const t = $("#toast");
  t.textContent = message;
  t.className = bad ? "toast bad" : "toast";
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 7000 : 3500);
}

function when(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

const STATUS = { draft: "Draft", review: "In review", approved: "Approved" };
const statusMark = (s) => h("span", { class: `status status-${s}` }, STATUS[s] || s);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function busy(label) {
  const started = Date.now();
  const secs = h("span", null, "0 s");
  const el = h("span", { class: "busy", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), label, secs);
  const timer = setInterval(() => { secs.textContent = `${Math.round((Date.now() - started) / 1000)} s`; }, 1000);
  el.stop = () => clearInterval(timer);
  return el;
}

function show(...nodes) {
  const view = $("#view");
  view.replaceChildren(...nodes.flat());
  view.focus({ preventScroll: true });
}

function screen(head, panel, stage, cls = "work") {
  return [head, h("div", { class: cls },
    h("div", { class: "panel" }, panel), h("div", { class: "stage" }, stage))];
}

function header(title, subtitle, ...actions) {
  return h("header", { class: "view-head" },
    h("div", null, h("h2", null, title), subtitle ? h("p", null, subtitle) : null),
    actions.length ? h("div", { class: "head-actions" }, actions) : null);
}

function ghostPage(text) {
  return h("div", { class: "page-wrap" }, h("div", { class: "page-bar" }, h("span", null, "")),
    h("div", { class: "page-ghost" }, h("div", null,
      h("div", { class: "lines", "aria-hidden": "true" }, h("span"), h("span"), h("span"), h("span"), h("span")),
      h("p", { style: "margin:0 auto" }, text))));
}

// ------------------------------------------------------------------ rail

async function refreshState() {
  const s = await api("GET", "/api/state");
  state.options = s.resume_options;
  state.defaultResume = s.default_resume;
  state.labels = s.labels;
  state.usage = s.usage;
  state.resumeFile = s.resume_filename;
  const u = s.usage;
  const pct = Math.min(100, Math.round((u.calls / u.cap) * 100));
  const k = Math.round((u.input_tokens + u.output_tokens) / 1000);
  $("#usage").replaceChildren(
    h("div", null, `Claude today: ${u.calls} of ${u.cap} calls`, k ? `, about ${k}k tokens` : ""),
    h("div", { class: u.calls >= u.cap ? "meter full" : "meter", "aria-hidden": "true" }, h("span", { style: `width:${pct}%` })));
}

async function refreshSessions() {
  state.sessions = await api("GET", "/api/sessions");
  renderSessions();
}

function renderSessions() {
  const q = $("#search").value.trim().toLowerCase();
  const current = location.hash.startsWith("#/s/") ? location.hash.slice(4) : null;
  const list = state.sessions.filter((s) => !q || `${s.company} ${s.title}`.toLowerCase().includes(q));
  const items = list.map((s) => h("li", null, h("a", { href: `#/s/${s.id}`, "aria-current": s.id === current ? "page" : null,
    title: STATUS[s.status] || s.status },
    h("span", { class: `dot ${s.status}`, "aria-label": STATUS[s.status] }),
    h("span", { class: "company" }, s.company || "Untitled job"),
    h("span", { class: "role" }, s.title || when(s.created_at)))));
  $("#sessions").replaceChildren(...(items.length ? items
    : [h("li", { class: "empty" }, q ? "No resumes match that search." : "None yet. Paste a job description to make one.")]));
  document.querySelectorAll("[data-nav]").forEach((a) =>
    a.setAttribute("aria-current", location.hash.startsWith(`#/${a.dataset.nav}`) ? "page" : "false"));
}

// ------------------------------------------------------------------ new resume

function viewNew() {
  const err = h("div");
  const company = h("input", { id: "company", autocomplete: "off", placeholder: "e.g. Acme Logistics" });
  const title = h("input", { id: "title", autocomplete: "off", placeholder: "e.g. Backend Engineer" });
  const base = h("select", { id: "base" },
    state.options.map((k) => h("option", { value: k, selected: k === state.defaultResume }, k)),
    h("option", { value: "auto", selected: !state.options.includes(state.defaultResume) }, "Let Claude choose"));
  const jd = h("textarea", { id: "jd", class: "jd-box", rows: 16, placeholder: "Paste the whole job description, as it appears on the listing." });
  const go = h("button", { class: "btn btn-primary", type: "submit" }, "Generate draft");
  const status = h("span");
  const capped = state.usage && state.usage.calls >= state.usage.cap;
  if (capped) go.disabled = true;

  const form = h("form", { class: "stack-v", onsubmit: async (e) => {
    e.preventDefault();
    err.replaceChildren();
    if (!jd.value.trim()) { err.replaceChildren(h("div", { class: "error-box" }, "Paste the job description first.")); jd.focus(); return; }
    go.disabled = true;
    const b = busy("Picking from your material and compiling");
    status.replaceChildren(b);
    try {
      const s = await api("POST", "/api/sessions", { jd: jd.value, company: company.value, title: title.value, resume_key: base.value });
      await Promise.all([refreshSessions(), refreshState()]);
      location.hash = `#/s/${s.id}`;
    } catch (ex) {
      err.replaceChildren(h("div", { class: "error-box" }, ex.message));
      go.disabled = false;
    } finally {
      b.stop();
      status.replaceChildren();
    }
  } },
    h("div", { class: "grid-2" },
      h("label", { class: "field", for: "company" }, "Company", company),
      h("label", { class: "field", for: "title" }, "Job title", title)),
    h("label", { class: "field", for: "base" }, "Start from", base),
    h("label", { class: "field", for: "jd" }, "Job description",
      h("span", { class: "hint" }, "Benefits, about-us and equal-opportunity text are cut before Claude reads it."), jd),
    err,
    h("div", { class: "row" }, go, status),
    capped ? h("p", { class: "err small" }, "Today's Claude calls are used up. Raise studio.max_claude_calls_per_day or come back tomorrow.") : null);

  show(screen(
    header("New resume", "Claude picks a summary, bullets, projects and skill order from your own material. You edit and approve it."),
    form,
    ghostPage("Your draft appears here, about a minute after you generate it.")));
  company.focus();
}

// ------------------------------------------------------------------ one resume: the editor
// Typing only updates the draft in memory and schedules a save; it never rebuilds the panel, so
// focus stays where it is. Adding, removing, moving or ticking items redraws the panel.

const ed = { id: null, s: null, mat: null, saveTimer: null, compileTimer: null, saving: null, compiling: false,
  again: false, changedSinceCompile: false, auto: localStorage.getItem("studio.autoCompile") !== "off" };
let dragSrc = null;

const lastGood = () => [...ed.s.versions].reverse().find((v) => v.pdf);
const lastVersion = () => ed.s.versions[ed.s.versions.length - 1];
const editable = () => ed.s.status === "draft";

async function viewSession(id) {
  if (ed.id !== id) Object.assign(ed, { id, s: null, mat: null });
  ed.changes = null;
  show(h("div", { class: "view-head" }, busy("Opening")));
  try {
    const [s, mat] = await Promise.all([api("GET", `/api/sessions/${id}`), api("GET", `/api/sessions/${id}/material`)]);
    ed.s = s;
    ed.mat = mat;
  } catch (ex) { show(h("div", { class: "view-head" }, h("div", { class: "error-box" }, ex.message))); return; }
  const last = lastVersion();
  ed.changedSinceCompile = !last || JSON.stringify(last.draft) !== JSON.stringify(ed.s.draft);
  renderSessions();
  renderEditor();
}


// A popup that asks before something can't be undone. Resolves true only on the confirm button;
// Escape, Cancel and a click outside all resolve false.
function askFirst({ title, body, confirmLabel }) {
  return new Promise((resolve) => {
    const done = (yes) => { dlg.close(); dlg.remove(); resolve(yes); };
    const cancel = h("button", { class: "btn", type: "button", onclick: () => done(false) }, "Cancel");
    const dlg = h("dialog", { class: "ask-first", "aria-labelledby": "ask-first-title" },
      h("h3", { id: "ask-first-title" }, title),
      body.map((line) => h("p", null, line)),
      h("div", { class: "ask-first-actions" }, cancel,
        h("button", { class: "btn btn-destroy", type: "button", onclick: () => done(true) }, confirmLabel)));
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(false); });
    dlg.addEventListener("click", (e) => { if (e.target === dlg) done(false); });   // the backdrop
    document.body.append(dlg);
    dlg.showModal();
    cancel.focus();   // the safe choice has focus, so Enter doesn't delete
  });
}

async function discardJob() {
  const name = ed.s.company || "this job";
  const versions = (ed.s.versions || []).length;
  const lost = ["the draft"];
  if (versions) lost.push(versions === 1 ? "its compiled version" : `all ${versions} compiled versions`);
  if (ed.s.approved) lost.push("the approved PDF");
  const yes = await askFirst({
    title: `Discard ${name}?`,
    body: [`This deletes ${lost.join(", ").replace(/, ([^,]*)$/, " and $1")} from your computer.`,
           "It can't be undone."],
    confirmLabel: "Discard job",
  });
  if (!yes) return;
  clearTimeout(ed.saveTimer); ed.saveTimer = null;
  clearTimeout(ed.compileTimer); ed.compileTimer = null;
  try {
    await api("DELETE", `/api/sessions/${ed.id}`);
    ed.id = null; ed.s = null;
    toast(`Discarded ${name}.`);
    location.hash = "#/new";
    await refreshSessions();
  } catch (ex) { toast(ex.message, true); }
}

function renderEditor() {
  const s = ed.s;
  const scroll = document.querySelector(".panel") ? document.querySelector(".panel").scrollTop : 0;
  const actions = [];
  if (s.status === "draft") {
    actions.push(h("span", { id: "save-state", class: "muted small" }),
      statusMark(s.status),
      h("button", { id: "recompile", class: "btn", type: "button", onclick: () => compileNow() }, "Recompile"),
      h("span", { id: "tex-link" }),
      h("button", { class: "btn btn-primary", type: "button", onclick: (e) => sendToReview(e.target) }, "Send to review"));
  } else if (s.status === "review") {
    actions.push(statusMark(s.status), h("span", { id: "tex-link" }),
      h("button", { class: "btn", type: "button", onclick: (e) => setStatus("edit", e.target) }, "Back to edit"),
      h("button", { class: "btn btn-primary", type: "button", onclick: (e) => setStatus("approve", e.target) }, "Approve"));
  } else {
    actions.push(statusMark(s.status), h("span", { id: "tex-link" }),
      h("button", { class: "btn", type: "button", onclick: (e) => setStatus("edit", e.target) }, "Reopen"),
      s.approved ? h("a", { class: "btn btn-primary", href: fileUrl(ed.id, s.approved.pdf),
        download: s.approved.pdf.split("/").pop() }, "Download PDF") : null);
  }
  // right before the main action (Send to review, Approve, Download PDF), or last when there is none
  const discard = h("button", { class: "btn btn-discard", type: "button", onclick: discardJob }, "Discard job");
  const main = actions.findIndex((x) => x && x.classList && x.classList.contains("btn-primary"));
  actions.splice(main < 0 ? actions.length : main, 0, discard);
  show(screen(
    header(s.company || "Untitled job", [s.title, when(s.created_at)].filter(Boolean).join(", "), ...actions),
    editorPanel(), h("div", { class: "page-wrap", id: "stage" }), "work editor-work"));
  renderStage();
  renderSaveState();
  document.querySelector(".panel").scrollTop = scroll;
}

// ---------------------------------------------------------- review and approve

async function sendToReview(btn) {
  btn.disabled = true;
  btn.textContent = "Compiling";
  try {
    if (ed.saveTimer || ed.saving) await saveNow(false);
    if (ed.changedSinceCompile || ed.compiling) await compileNow();
    while (ed.compiling) await new Promise((r) => setTimeout(r, 200));
    const last = lastVersion();
    if (!last || last.error) { toast("The current edits don't compile yet. Fix the error, then send it to review.", true); renderEditor(); return; }
    await setStatus("review", btn);
  } catch (ex) { toast(ex.message, true); renderEditor(); }
}

async function setStatus(action, btn) {
  if (btn) btn.disabled = true;
  clearTimeout(ed.compileTimer);
  try {
    if (ed.saveTimer || ed.saving) await saveNow(false);
    ed.s = await api("POST", `/api/sessions/${ed.id}/${action}`);
    ed.changes = null;
    if (action === "approve") toast(`Approved. Saved as ${ed.s.approved.pdf.split("/").pop()}.`);
    if (action === "review") toast("In review: read it through, then approve it or go back to edit.");
    refreshSessions();
    renderEditor();
  } catch (ex) { toast(ex.message, true); if (btn) btn.disabled = false; }
}

function reviewCard() {
  const s = ed.s;
  const box = h("div", null, busy("Comparing with your base resume"));
  const good = lastGood();
  const card = h("section", { class: "card review-card" },
    h("h3", null, s.status === "approved" ? "Approved" : "Ready for your review",
      h("span", { class: "count" }, good ? `Version ${good.n}` : "")),
    s.status === "approved" && s.approved
      ? h("p", { class: "reason" }, `You approved version ${s.approved.version} on ${when(s.approved.at)}. It's saved as ${s.approved.pdf.split("/").pop()}. Reopen to change it: the approved file stays until you approve again.`)
      : h("p", { class: "reason" }, `Approving saves this version as ${state.resumeFile || "your final resume"}. Editing is paused while it's in review.`),
    box);
  (async () => {
    try {
      ed.changes = ed.changes || await api("GET", `/api/sessions/${ed.id}/changes`);
      box.replaceChildren(changesList(ed.changes));
    } catch (ex) { box.replaceChildren(h("p", { class: "err small" }, ex.message)); }
  })();
  return card;
}

function changesList(c) {
  const rows = [];
  const line = (title, ...body) => rows.push(h("div", { class: "change" }, h("div", { class: "change-title" }, title), ...body));
  if (c.placeholders.length) {
    line("Still to fill in", h("ul", { class: "diff" }, c.placeholders.map((t) => h("li", { class: "todo" }, rich(t)))));
  }
  line("Summary", h("p", { class: "small muted" }, c.summary_changed ? "Rewritten for this job." : "Same as your base resume."));
  if (c.skills.changed) line("Skills", h("ul", { class: "diff" }, c.skills.lines.map((l) => h("li", null, `${l.name ? l.name + ": " : ""}${l.first.join(", ")}, …`))));
  for (const sec of c.sections) {
    line(sec.title, sec.reordered ? h("p", { class: "small muted" }, "Same bullets, new order.") : h("ul", { class: "diff" },
      sec.added.map((t) => h("li", { class: "add" }, rich(t))), sec.removed.map((t) => h("li", { class: "del" }, rich(t)))));
  }
  const p = c.projects;
  const projectNotes = [
    p.added.length ? `Added ${p.added.join(", ")}` : "", p.removed.length ? `Left out ${p.removed.join(", ")}` : "",
    p.reworded.length ? `Reworded for this job: ${p.reworded.join(", ")}` : "", p.reordered ? "New order" : ""].filter(Boolean);
  if (projectNotes.length) line("Projects", h("p", { class: "small" }, projectNotes.join(". ") + "."));
  if (rows.length === 1 && !c.summary_changed) rows.push(h("p", { class: "small muted" }, "Nothing else differs from your base resume."));
  return h("div", { class: "changes" }, rows);
}

// ---------------------------------------------------------- Ask Claude

function askCard() {
  const capped = state.usage && state.usage.calls >= state.usage.cap;
  const input = h("textarea", { rows: 2, id: "ask", placeholder: "e.g. Angle the booking project toward event-driven design",
    "aria-label": "What should Claude change?" });
  const go = h("button", { class: "btn", type: "submit", disabled: capped ? true : null }, "Ask Claude");
  const status = h("span", { class: "muted small" }, capped ? "Today's Claude calls are used up." : "Uses 1 of today's Claude calls. Nothing changes until you accept it.");
  const form = h("form", { class: "card ask-card", onsubmit: async (e) => {
    e.preventDefault();
    const instruction = input.value.trim();
    if (!instruction) { input.focus(); return; }
    go.disabled = true;
    status.replaceChildren(busy("Claude is working, about a minute"));
    try {
      if (ed.saveTimer || ed.saving) await saveNow(false);
      const s = await api("POST", `/api/sessions/${ed.id}/ask`, { instruction });
      ed.s.proposal = s.proposal;
      refreshState();
      renderEditor();
      if (!s.proposal.changes.length) toast("Claude didn't propose any change that fits your material.", true);
    } catch (ex) {
      toast(ex.message, true);
      go.disabled = false;
      status.textContent = "Uses 1 of today's Claude calls. Nothing changes until you accept it.";
      refreshState();
    }
  } }, h("h3", null, "Ask Claude"), input, h("div", { class: "row" }, go, status));
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) form.requestSubmit(); });
  return form;
}

// **bold** markup shown as bold (text nodes only, never HTML)
const rich = (text) => text.split("**").map((part, i, all) => (i % 2 && i < all.length - 1 ? h("strong", null, part) : (i % 2 ? "**" + part : part)));

function proposalCard() {
  const p = ed.s.proposal;
  const chosen = new Set(p.changes.map((c) => c.id));
  const apply = h("button", { class: "btn btn-primary", type: "button" });
  const count = () => { apply.textContent = chosen.size ? `Apply ${plural(chosen.size, "change")}` : "Discard all"; };
  count();
  const send = async (accept, btn) => {
    btn.disabled = true;
    try {
      if (ed.saveTimer || ed.saving) await saveNow(false);
      if (accept.length) { ed.compiling = true; renderStage(); }
      const r = await api("POST", `/api/sessions/${ed.id}/proposal`, { accept });
      ed.s = r.session;
      ed.compiling = false;
      ed.changedSinceCompile = false;
      if (r.skipped.length) toast(`Not applied, you changed these lines since: ${r.skipped.join("; ")}`, true);
      else if (accept.length) toast(r.version && r.version.error ? "Applied, but this version didn't compile." : `Applied as version ${r.version.n}.`, !!(r.version && r.version.error));
      renderEditor();
    } catch (ex) { ed.compiling = false; renderStage(); toast(ex.message, true); btn.disabled = false; }
  };
  apply.onclick = () => send([...chosen], apply);
  return h("section", { class: "card proposal-card" },
    h("h3", null, "Claude's proposed changes", h("span", { class: "count" }, plural(p.changes.length, "change"))),
    h("p", { class: "small muted" }, `You asked: ${p.instruction}`),
    p.note ? h("p", { class: "reason" }, p.note) : null,
    p.changes.length ? h("ul", { class: "proposals" }, p.changes.map((c) => h("li", null,
      h("label", { class: "proposal-head" },
        h("input", { type: "checkbox", checked: true, onchange: (e) => { e.target.checked ? chosen.add(c.id) : chosen.delete(c.id); count(); } }),
        h("span", { class: "change-title" }, c.label), c.why ? h("span", { class: "muted small" }, c.why) : null),
      c.before !== null ? h("p", { class: "before" }, rich(c.before)) : null,
      h("p", { class: "after" }, rich(c.after))))) : h("p", { class: "small muted" }, "No changes to apply."),
    p.dropped.length ? h("details", { class: "left-out" }, h("summary", null, `Left out by the studio (${p.dropped.length})`),
      h("ul", { class: "notes" }, p.dropped.map((n) => h("li", null, n)))) : null,
    h("div", { class: "row form-foot" }, apply,
      chosen.size ? h("button", { class: "btn btn-quiet", type: "button", onclick: (e) => send([], e.target) }, "Discard all") : null));
}

// ---------------------------------------------------------- save a bullet you wrote

async function saveBullet(item, where, btn) {
  btn.disabled = true;
  try {
    if (where.section) {
      const had = ed.mat.sections.some((s) => s.bank.some((b) => b.text === item.text.trim()));
      const r = await api("POST", `/api/sessions/${ed.id}/bank`, { section: where.section, text: item.text });
      if (item.bank_id !== r.bank_id) { item.bank_id = r.bank_id; changed(); }
      ed.mat = await api("GET", `/api/sessions/${ed.id}/material`);
      toast(had ? "Already in your bullets." : "Saved to your bullets: you can add it to other resumes now.");
    } else {
      const r = await api("POST", `/api/sessions/${ed.id}/bank`, { project: where.project, text: item.text });
      ed.mat.projects[where.project] = r.project;
      toast(`Saved to ${r.project.name} in your library.`);
    }
    btn.textContent = "Saved";
  } catch (ex) { toast(ex.message, true); btn.disabled = false; }
}

function bulletRow(list, i, label, where = {}) {
  const item = list[i];
  const ro = !editable();
  const row = h("div", { class: item.included ? "brow" : "brow off" });
  const tick = h("input", { type: "checkbox", checked: item.included ? true : null, "aria-label": `Show ${label} on the resume`,
    disabled: ro ? true : null, onchange: (e) => { item.included = e.target.checked; changed(true); } });
  const tools = ro ? h("span") : h("span", { class: "brow-tools" },
    !where.section && !where.project ? null : h("button", { type: "button", class: "icon-btn save-btn", title: where.section ? "Save to your bullets, for other resumes" : "Save to this project in your library",
      "aria-label": `Save ${label}`, onclick: (e) => saveBullet(item, where, e.target) }, "Save"),
    h("button", { type: "button", class: "icon-btn", title: "Remove", "aria-label": `Remove ${label}`,
      onclick: () => { list.splice(i, 1); changed(true); } }, "×"));
  row.append(ro ? h("span") : sortable(row, list, i), tick, textArea(item, label), tools);
  return row;
}

// ---------------------------------------------------------- saving and compiling

function changed(structural = false) {
  ed.changedSinceCompile = true;
  clearTimeout(ed.saveTimer);
  ed.saveTimer = setTimeout(saveNow, 500);
  renderSaveState("unsaved");
  if (structural) renderEditor();
}

async function saveNow(thenCompile = true) {
  clearTimeout(ed.saveTimer);
  ed.saveTimer = null;
  if (ed.saving) return ed.saving;
  const id = ed.id;
  ed.saving = (async () => {
    renderSaveState("saving");
    try {
      const s = await api("POST", `/api/sessions/${id}/draft`, { draft: ed.s.draft });
      if (ed.id === id) { ed.s.updated_at = s.updated_at; renderSaveState("saved"); }
      if (ed.auto && thenCompile) { clearTimeout(ed.compileTimer); ed.compileTimer = setTimeout(compileNow, 1500); }
    } catch (ex) { renderSaveState("error"); toast(`Not saved: ${ex.message}`, true); }
    finally { ed.saving = null; }
  })();
  return ed.saving;
}

async function compileNow() {
  clearTimeout(ed.compileTimer);
  if (ed.compiling) { ed.again = true; return; }
  ed.compiling = true;
  renderStage();
  const id = ed.id;
  try {
    if (ed.saveTimer) await saveNow(false);
    if (ed.saving) await ed.saving;
    const r = await api("POST", `/api/sessions/${id}/compile`);
    if (ed.id !== id) return;
    ed.s.versions = r.session.versions;
    ed.changedSinceCompile = false;
    if (r.version.error) toast("This version didn't compile; the last good PDF is still shown.", true);
  } catch (ex) { toast(ex.message, true); }
  finally {
    ed.compiling = false;
    if (ed.id === id) { renderStage(); renderVersions(); }
    if (ed.again) { ed.again = false; compileNow(); }
  }
}

function renderSaveState(st) {
  const el = $("#save-state");
  if (!el) return;
  el.textContent = { unsaved: "Unsaved changes", saving: "Saving", saved: "All changes saved", error: "Not saved" }[st] || "";
  el.className = st === "error" ? "err small" : "muted small";
}

function renderStage() {
  const stage = $("#stage");
  if (!stage) return;
  const id = ed.id;
  const good = lastGood();
  const last = lastVersion();
  const autoBox = h("label", { class: "auto-toggle" },
    h("input", { type: "checkbox", checked: ed.auto ? true : null, onchange: (e) => {
      ed.auto = e.target.checked;
      localStorage.setItem("studio.autoCompile", ed.auto ? "on" : "off");
      if (ed.auto && ed.changedSinceCompile) compileNow();
    } }), "Recompile as I edit");
  const info = ed.compiling ? busy("Compiling")
    : good ? h("span", null, `Version ${good.n}`, good.pages !== 1 ? h("span", { class: "err" }, `, ${good.pages} pages`) : ", 1 page",
      ed.changedSinceCompile ? h("span", { class: "pending" }, ", edited since") : null)
      : h("span", null, "No PDF yet");
  const frame = good ? h("iframe", { class: "page", title: `Resume PDF, version ${good.n}`,
    src: fileUrl(id, good.pdf) + "#toolbar=0&navpanes=0&scrollbar=0&view=FitH" })
    : h("div", { class: "page-ghost" }, "No PDF yet. Fix the error above, then recompile.");
  if (good) fitOnResize(frame);
  const old = stage.querySelector("iframe");
  const keepFrame = old && good && old.getAttribute("src").startsWith(fileUrl(id, good.pdf));
  stage.replaceChildren(
    last && last.error ? h("div", { class: "error-box" }, `Version ${last.n} didn't compile. The last good PDF is shown.\n${last.error}`) : "",
    h("div", { class: "page-bar" }, info, h("span", { class: "row" }, editable() ? autoBox : null,
      good ? h("a", { href: fileUrl(id, good.pdf), target: "_blank", rel: "noopener" }, "Open PDF") : null)),
    keepFrame ? old : frame);
  const tex = $("#tex-link");
  if (tex) tex.replaceChildren(good ? h("a", { class: "btn btn-quiet", href: fileUrl(id, good.pdf.replace(/\.pdf$/, ".tex")), download: `${id}.tex` }, "Download .tex") : "");
}

// The browser's PDF viewer fits the page to the frame's width once, when it loads. When the frame
// changes width (layout settling, window resize), load it again so the page still fits.
function fitOnResize(frame) {
  let width = 0, timer;
  new ResizeObserver(([entry]) => {
    const w = Math.round(entry.contentRect.width);
    if (!width) { width = w; return; }
    if (Math.abs(w - width) < 4) return;
    width = w;
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (!frame.isConnected) return;
      const [url, hash] = frame.src.split("#");
      frame.src = `${url.replace(/&w=\d+/, "")}&w=${w}#${hash}`;   // a new URL: a real reload, not a fragment jump
    }, 250);
  }).observe(frame);
}

function renderVersions() {
  const box = $("#versions");
  if (box) box.replaceWith(versionsCard());
}

// ---------------------------------------------------------- small editing parts

function autosize(t) { t.style.height = "auto"; t.style.height = `${t.scrollHeight + 2}px`; }

function textArea(item, label, opts = {}) {
  const t = h("textarea", { rows: 1, class: "line", value: item.text, "aria-label": label, placeholder: opts.placeholder || null,
    readonly: editable() ? null : true,
    oninput: (e) => { item.text = e.target.value; autosize(e.target); changed(); } });
  requestAnimationFrame(() => {
    autosize(t);
    if (item._focus) { delete item._focus; t.focus(); t.setSelectionRange(t.value.length, t.value.length); }
  });
  return t;
}

function moveIn(list, from, to) {
  if (to < 0 || to >= list.length || from === to) return;
  const [x] = list.splice(from, 1);
  list.splice(to, 0, x);
  changed(true);
}

function sortable(row, list, i) {
  const handle = h("button", { type: "button", class: "handle", draggable: "true", title: "Drag to reorder",
    "aria-label": "Move: use the arrow keys", onkeydown: (e) => {
      if (e.key === "ArrowUp") { e.preventDefault(); moveIn(list, i, i - 1); }
      if (e.key === "ArrowDown") { e.preventDefault(); moveIn(list, i, i + 1); }
    } }, "⋮⋮");
  handle.addEventListener("dragstart", (e) => {
    dragSrc = { list, i };
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(i));
    e.dataTransfer.setDragImage(row, 16, 16);
    row.classList.add("dragging");
  });
  handle.addEventListener("dragend", () => { row.classList.remove("dragging"); dragSrc = null; });
  row.addEventListener("dragover", (e) => {
    if (!dragSrc || dragSrc.list !== list) return;
    e.preventDefault();
    row.classList.add("drop-target");
  });
  row.addEventListener("dragleave", () => row.classList.remove("drop-target"));
  row.addEventListener("drop", (e) => {
    e.preventDefault();
    row.classList.remove("drop-target");
    if (dragSrc && dragSrc.list === list) moveIn(list, dragSrc.i, i);
  });
  return handle;
}


function bankPicker(section, items) {
  const used = new Set(items.map((i) => i.bank_id).filter(Boolean));
  const free = section.bank.filter((b) => !used.has(b.bank_id));
  if (!free.length) return null;
  return h("select", { class: "picker", "aria-label": `Add one of your bullets to ${section.title}`, onchange: (e) => {
    const b = free.find((x) => x.bank_id === e.target.value);
    if (b) { items.push({ text: b.text, latex: b.latex, bank_id: b.bank_id, included: true }); changed(true); }
  } }, h("option", { value: "" }, `Add one of your bullets (${free.length})`),
  free.map((b) => h("option", { value: b.bank_id }, b.text.replace(/\*\*/g, "").slice(0, 110))));
}

function addBullet(items, text = "") {
  items.push({ text, included: true, _focus: true });   // _focus: focus it once it's drawn (not saved)
  changed(true);
}

// ---------------------------------------------------------- panel

function editorPanel() {
  const s = ed.s;
  const d = s.draft;
  const ro = !editable();
  const m = s.match || {};
  const covered = m.covered || [];
  const missing = m.missing || [];
  const firstSection = ed.mat.sections[0];

  const base = h("select", { "aria-label": "Base resume", disabled: ro ? true : null, onchange: async (e) => {
    const key = e.target.value;
    if (!confirm(`Start from the ${key} resume? Your summary stays, and so does your skill order where that resume has the same skills; bullets, projects and skills lines switch to that resume's.`)) { e.target.value = d.resume_key; return; }
    try {
      await saveNow(false);
      ed.s = await api("POST", `/api/sessions/${ed.id}/base`, { resume_key: key });
      ed.mat = await api("GET", `/api/sessions/${ed.id}/material`);
      changed(true);
    } catch (ex) { toast(ex.message, true); e.target.value = d.resume_key; }
  } }, state.options.map((k) => h("option", { value: k, selected: k === d.resume_key ? true : null }, k)));

  const missingTag = (c) => h("li", { class: "tag-act" }, h("span", null, c),
    ro ? null : h("button", { type: "button", title: `Add ${c} to the skills line`, onclick: () => {
      if (!d.skills.length) d.skills.push({ name: "", items: [] });
      if (!d.skills.some((g) => g.items.some((x) => x.toLowerCase() === c.toLowerCase()))) d.skills[0].items.unshift(c);
      changed(true);
      toast(`${c} added to the front of your ${d.skills[0].name || "first"} skills line.`);
    } }, "+ skill"),
    ro || !firstSection ? null : h("button", { type: "button", title: `Start a bullet about ${c} in ${firstSection.title}`, onclick: () => {
      const items = d.sections[firstSection.id] || (d.sections[firstSection.id] = []);
      addBullet(items, `${c}: `);
    } }, "+ bullet"));

  const matchCard = h("section", { class: "card" },
    h("h3", null, "How it matches", h("span", { class: "count" }, `${covered.length} covered, ${missing.length} missing`)),
    m.reason ? h("p", { class: "reason" }, m.reason) : null,
    h("div", { class: "group-label" }, "Covered by your material"),
    covered.length ? h("ul", { class: "tags covered" }, covered.map((c) => h("li", null, c))) : h("p", { class: "small muted" }, "Nothing listed."),
    h("div", { class: "group-label" }, "Missing from your material"),
    missing.length ? h("ul", { class: "tags missing" }, missing.map(missingTag)) : h("p", { class: "small muted" }, "Nothing listed."),
    s.notes && s.notes.length ? h("details", { class: "left-out" }, h("summary", null, `Left out by the studio (${s.notes.length})`),
      h("ul", { class: "notes" }, s.notes.map((n) => h("li", null, n)))) : null);

  const summaryCard = h("section", { class: "card" }, h("h3", null, "Summary", h("span", { class: "count" }, "**double asterisks** make text bold")),
    textArea(d.summary, "Summary", { placeholder: "Two or three sentences at the top of the resume." }));

  const skillsCard = h("section", { class: "card" },
    h("h3", null, "Skills", h("span", { class: "count" }, "First ones show first; drag to reorder")),
    d.skills.map((g, n) => h("div", { class: "skill-line" },
      d.skills.length > 1 || g.name ? h("div", { class: "group-label" }, g.name || `Line ${n + 1}`) : null,
      skillChips(g.items, ro, g.name || `line ${n + 1}`))));

  const sectionCards = ed.mat.sections.map((sec) => {
    const items = d.sections[sec.id] || (d.sections[sec.id] = []);
    return h("section", { class: "card" },
      h("h3", null, h("span", null, sec.title, sec.subtitle ? h("span", { class: "sub" }, sec.subtitle) : null),
        h("span", { class: "count" }, `${items.filter((i) => i.included).length} of ${items.length} shown`)),
      h("div", { class: "brows" }, items.map((_, i) => bulletRow(items, i, `bullet ${i + 1} in ${sec.title}`, { section: sec.id }))),
      ro ? null : h("div", { class: "row add-row" },
        h("button", { type: "button", class: "btn btn-quiet", onclick: () => addBullet(items) }, "+ New bullet"),
        bankPicker(sec, items)));
  });

  return [
    ro ? reviewCard() : null,
    h("div", { class: "row base-row" }, h("span", { class: "muted small" }, "Base resume"), base),
    ro ? null : s.proposal ? proposalCard() : askCard(),
    matchCard, summaryCard, skillsCard, ...sectionCards,
    ed.mat.has_projects_section ? projectsCard(d, ro) : null,
    versionsCard(),
    h("section", { class: "card" }, h("details", { class: "jd", open: s.status === "review" ? true : null }, h("summary", null, "Job description"), h("p", null, s.jd))),
  ];
}

function skillChips(list, ro, label = "skills") {
  const box = h("div", { class: "chips" });
  list.forEach((c, i) => {
    const chip = h("span", { class: "chip" });
    if (!ro) {
      chip.append(sortable(chip, list, i));
      chip.querySelector(".handle").textContent = "";
      chip.querySelector(".handle").className = "handle chip-handle";
      chip.querySelector(".handle").append(c);
      chip.append(h("button", { type: "button", "aria-label": `Remove ${c}`, onclick: () => { list.splice(i, 1); changed(true); } }, "×"));
    } else chip.append(c);
    box.append(chip);
  });
  if (!ro) {
    const input = h("input", { placeholder: "Add a skill, then Enter", "aria-label": `Add a skill to ${label}` });
    input.addEventListener("keydown", (e) => {
      if ((e.key === "Enter" || e.key === ",") && input.value.trim()) {
        e.preventDefault();
        for (const part of input.value.split(",")) {
          const v = part.trim();
          if (v && !list.some((x) => x.toLowerCase() === v.toLowerCase())) list.push(v);
        }
        changed(true);
        requestAnimationFrame(() => { const n = [...document.querySelectorAll(".panel .chips input")].find((x) => x.getAttribute("aria-label") === `Add a skill to ${label}`); if (n) n.focus(); });
      }
    });
    box.append(input);
  }
  return box;
}

function projectsCard(d, ro) {
  const lib = ed.mat.projects;
  const onResume = new Set(d.projects.map((p) => p.id));
  const free = Object.keys(lib).filter((id) => !onResume.has(id));
  const labels = [...new Set(free.map((id) => lib[id].label || ""))].sort((a, b) => (a || "~").localeCompare(b || "~"));
  const picker = free.length && !ro ? h("select", { class: "picker", "aria-label": "Add a project from your library", onchange: (e) => {
    const p = lib[e.target.value];
    if (!p) return;
    d.projects.push({ id: e.target.value, included: true,
      bullets: (p.bullets || []).map((b) => ({ ...(typeof b === "string" ? { text: b } : b), included: true })) });
    changed(true);
  } }, h("option", { value: "" }, `Add a project from your library (${free.length})`),
  labels.map((l) => h("optgroup", { label: l || "No label" },
    free.filter((id) => (lib[id].label || "") === l).map((id) => h("option", { value: id }, `${lib[id].name}: ${(lib[id].stack || []).join(", ")}`))))) : null;

  const rows = d.projects.map((ref, i) => {
    const p = lib[ref.id];
    const row = h("div", { class: ref.included ? "prow" : "prow off" });
    const tick = h("input", { type: "checkbox", checked: ref.included ? true : null, disabled: ro ? true : null,
      "aria-label": `Show ${p ? p.name : ref.id} on the resume`, onchange: (e) => { ref.included = e.target.checked; changed(true); } });
    const head = h("div", { class: "prow-head" }, ro ? null : sortable(row, d.projects, i), tick,
      h("div", { class: "prow-title" },
        h("span", { class: "pname" }, p ? p.name : ref.id), p && p.label ? h("span", { class: "plabel" }, p.label) : null,
        h("div", { class: "pstack" }, p ? (p.stack || []).join(", ") : "No longer in your library: it won't be printed")),
      ro ? null : h("button", { type: "button", class: "icon-btn", "aria-label": `Remove ${p ? p.name : ref.id}`,
        onclick: () => { d.projects.splice(i, 1); changed(true); } }, "×"));
    const body = h("details", { class: "prow-body", open: ref._open ? true : null, ontoggle: (e) => { ref._open = e.target.open; } },
      h("summary", null, `Bullets for this resume (${ref.bullets.filter((b) => b.included).length} of ${ref.bullets.length})`),
      h("p", { class: "small muted" }, "Changes here only affect this resume, not your library."),
      h("div", { class: "brows" }, ref.bullets.map((_, j) => bulletRow(ref.bullets, j, `bullet ${j + 1} of ${p ? p.name : ref.id}`, p ? { project: ref.id } : {}))),
      ro ? null : h("button", { type: "button", class: "btn btn-quiet", onclick: () => { ref._open = true; addBullet(ref.bullets); } }, "+ New bullet"));
    row.append(head, body);
    return row;
  });
  return h("section", { class: "card" },
    h("h3", null, "Projects", h("span", { class: "count" }, `${d.projects.filter((p) => p.included).length} shown`)),
    rows.length ? h("div", { class: "prows" }, rows) : h("p", { class: "small muted" }, "No projects on this resume."),
    picker ? h("div", { class: "row add-row" }, picker) : null);
}

function versionsCard() {
  const s = ed.s;
  const good = lastGood();
  return h("section", { class: "card", id: "versions" },
    h("h3", null, "Versions", h("span", { class: "count" }, plural(s.versions.length, "version"))),
    h("ol", { class: "timeline" }, [...s.versions].reverse().map((v) => h("li", { class: v === good ? "shown" : v.error ? "failed" : "" },
      h("span", { class: "tick", "aria-hidden": "true" }),
      h("span", null, `Version ${v.n}`, v === good ? h("span", { class: "muted" }, ", shown") : null,
        v.error ? h("span", { class: "err" }, ", didn't compile") : null),
      h("span", { class: "row" }, h("span", { class: "when" }, when(v.at)),
        editable() && v !== lastVersion() ? h("button", { type: "button", class: "btn btn-quiet btn-xs", title: `Go back to the edits of version ${v.n}`,
          onclick: async () => {
            if (!confirm(`Go back to version ${v.n}? Your current edits are replaced; they stay in the newest version if you compiled them.`)) return;
            try {
              await saveNow(false);
              ed.s = await api("POST", `/api/sessions/${ed.id}/restore`, { n: v.n });
              ed.changedSinceCompile = true;
              renderEditor();
              if (ed.auto) compileNow();
            } catch (ex) { toast(ex.message, true); }
          } }, "Restore") : null)))));
}

// ------------------------------------------------------------------ projects

async function viewProjects() {
  show(h("div", { class: "view-head" }, busy("Loading your projects")));
  try {
    const r = await api("GET", "/api/projects");
    state.projects = r.projects;
    state.labels = r.labels;
  } catch (ex) { show(h("div", { class: "view-head" }, h("div", { class: "error-box" }, ex.message))); return; }
  renderProjects();
}

function renderProjects() {
  renderSessions();
  const ids = Object.keys(state.projects);
  const label = (p) => p.label || "";
  const shown = ids.filter((id) => state.filter === "all" || (state.filter === "" ? !label(state.projects[id]) : label(state.projects[id]) === state.filter));
  const anyUnlabelled = ids.some((id) => !label(state.projects[id]));
  const filterBtn = (value, text) => h("button", { type: "button", class: "chip-btn", "aria-pressed": String(state.filter === value),
    onclick: () => { state.filter = value; renderProjects(); } }, text);
  const panel = state.panel;
  const list = [
    h("div", { class: "filters" }, filterBtn("all", `All ${ids.length}`),
      state.labels.map((l) => filterBtn(l, l)), anyUnlabelled ? filterBtn("", "No label") : null),
    ids.length ? h("ul", { class: "plist" }, shown.map((id) => {
      const p = state.projects[id];
      return h("li", null, h("button", { type: "button", "aria-current": String(panel.id === id && panel.mode !== "notes"),
        onclick: () => { state.panel = { mode: "edit", id, entry: structuredClone(p) }; renderProjects(); } },
        h("span", { class: "ptop" }, h("span", { class: "pname" }, p.name), p.label ? h("span", { class: "plabel" }, p.label) : null),
        h("span", { class: "pstack" }, (p.stack || []).join(", ") || "No stack yet"),
        (p.imported_from || []).length ? h("span", { class: "pfrom" }, `From your ${p.imported_from.join(" and ")} resume${p.imported_from.length > 1 ? "s" : ""}`) : null));
    })) : h("p", { class: "muted" }, "No projects yet. Add one from rough notes."),
  ];

  show(screen(
    header("Projects library", "Grouped by stack. When a job asks for a stack, the studio offers the projects that match.",
      h("button", { class: "btn btn-primary", type: "button", onclick: () => { state.panel = { mode: "notes", form: {} }; renderProjects(); } }, "Add project")),
    list, h("div", { class: "editor" }, projectPanel())));
}

function labelInput(value, onInput) {
  const listId = "labels-" + Math.random().toString(36).slice(2);
  return [h("input", { value: value || "", list: listId, autocomplete: "off", placeholder: "e.g. .NET", oninput: (e) => onInput(e.target.value) }),
    h("datalist", { id: listId }, state.labels.map((l) => h("option", { value: l })))];
}

function projectPanel() {
  const p = state.panel;
  if (p.mode === "notes") return notesForm(p);
  if (p.mode === "review" || p.mode === "edit") return entryForm(p);
  return h("div", { class: "empty-state", style: "margin-inline:auto" },
    h("h3", null, "Pick a project, or add one"),
    h("p", null, "Write rough notes about something you built. Claude turns them into a resume entry, and you check it before it's saved."));
}

function notesForm(p) {
  const f = p.form;
  const err = h("div");
  const status = h("span");
  const notes = h("textarea", { rows: 9, value: f.notes || "", placeholder: "What you built, for whom, with what, and what changed because of it. Rough is fine.", oninput: (e) => { f.notes = e.target.value; } });
  const go = h("button", { class: "btn btn-primary", type: "submit" }, "Polish with Claude");
  return h("form", { class: "card stack-v", onsubmit: async (e) => {
    e.preventDefault();
    if (!(f.notes || "").trim()) { err.replaceChildren(h("div", { class: "error-box" }, "Write some notes about the project first.")); return; }
    go.disabled = true;
    const b = busy("Polishing your notes");
    status.replaceChildren(b);
    try {
      const r = await api("POST", "/api/projects/polish", { notes: f.notes, label_hint: f.label || "", link: f.link || "", dates: f.dates || "", steer: f.steer || "" });
      state.panel = { mode: "review", id: p.id || null, entry: r.project, codeNotes: r.notes, form: f };
      refreshState();
      renderProjects();
    } catch (ex) {
      err.replaceChildren(h("div", { class: "error-box" }, ex.message));
      go.disabled = false;
    } finally { b.stop(); }
  } },
    h("h3", null, p.id ? "Edit notes and polish again" : "New project from rough notes"),
    h("label", { class: "field" }, "Rough notes", notes),
    h("div", { class: "grid-2" },
      h("label", { class: "field" }, "Label", labelInput(f.label, (v) => { f.label = v; })),
      h("label", { class: "field" }, "Dates", h("input", { value: f.dates || "", placeholder: "e.g. 2024", oninput: (e) => { f.dates = e.target.value; } }))),
    h("label", { class: "field" }, "Link", h("input", { value: f.link || "", placeholder: "GitHub or demo, optional", oninput: (e) => { f.link = e.target.value; } })),
    err,
    h("div", { class: "form-foot" }, h("div", { class: "row" }, go, status),
      h("button", { class: "btn btn-quiet", type: "button", onclick: () => { state.panel = p.id ? { mode: "edit", id: p.id, entry: structuredClone(state.projects[p.id]) } : { mode: "empty" }; renderProjects(); } }, "Cancel")));
}

function chipsInput(list) {
  const box = h("div", { class: "chips" });
  const input = h("input", { placeholder: "Add a technology, then Enter", "aria-label": "Add a technology" });
  const draw = () => {
    box.replaceChildren(...list.map((c, i) => h("span", { class: "chip" }, c,
      h("button", { type: "button", "aria-label": `Remove ${c}`, onclick: () => { list.splice(i, 1); draw(); } }, "×"))), input);
  };
  const add = () => {
    for (const part of input.value.split(",")) {
      const v = part.trim();
      if (v && !list.some((c) => c.toLowerCase() === v.toLowerCase())) list.push(v);
    }
    input.value = "";
    draw();
    input.focus();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") { e.preventDefault(); add(); }
    else if (e.key === "Backspace" && !input.value && list.length) { list.pop(); draw(); input.focus(); }
  });
  input.addEventListener("blur", () => { if (input.value.trim()) add(); });
  draw();
  return box;
}

function entryForm(p) {
  const e = p.entry;
  e.stack = e.stack || [];
  e.bullets = (e.bullets || []).map((b) => (typeof b === "string" ? { text: b } : b));
  const review = p.mode === "review";
  const err = h("div");
  const callout = h("div");
  const save = h("button", { class: "btn btn-primary", type: "submit" }, review ? "Save to library" : "Save changes");
  const input = (key, placeholder) => h("input", { value: e[key] || "", placeholder, oninput: (ev) => { e[key] = ev.target.value; check(); } });

  const bulletsBox = h("div", { class: "bullets" });
  const drawBullets = () => {
    bulletsBox.replaceChildren(...e.bullets.map((b, i) => h("div", { class: "bullet-row" },
      h("textarea", { rows: 2, value: b.text, "aria-label": `Bullet ${i + 1}`, "data-bullet": i,
        oninput: (ev) => { b.text = ev.target.value; check(); } }),
      h("button", { type: "button", class: "btn btn-quiet btn-danger", "aria-label": `Remove bullet ${i + 1}`, onclick: () => { e.bullets.splice(i, 1); drawBullets(); } }, "Remove"))),
    h("div", null, h("button", { type: "button", class: "btn btn-quiet", onclick: () => { e.bullets.push({ text: "" }); drawBullets(); bulletsBox.querySelector(`[data-bullet="${e.bullets.length - 1}"]`).focus(); } }, "Add bullet")));
    check();
  };

  function check() {
    const found = [e.name, e.one_liner, e.role, ...e.bullets.map((b) => b.text)].join(" ").match(PLACEHOLDER) || [];
    bulletsBox.querySelectorAll("textarea").forEach((t) => t.classList.toggle("has-placeholder", /\[\?[^\]]*\]/.test(t.value)));
    save.disabled = found.length > 0;
    callout.replaceChildren(found.length ? h("div", { class: "callout" },
      `Fill in or delete ${found.length === 1 ? "the placeholder" : `the ${found.length} placeholders`} (${found.join(", ")}) to save. They mark numbers your notes didn't give.`) : "");
  }

  const steer = h("input", { placeholder: "What to change, e.g. shorter bullets", "aria-label": "What to change when polishing again" });
  const left = review
    ? h("div", { class: "row" }, save,
      h("button", { class: "btn", type: "button", onclick: () => { p.form.steer = steer.value; state.panel = { mode: "notes", id: p.id, form: p.form }; renderProjects(); } }, "Back to notes"))
    : h("div", { class: "row" }, save,
      e.notes ? h("button", { class: "btn", type: "button", onclick: () => { state.panel = { mode: "notes", id: p.id, form: { notes: e.notes, label: e.label, link: e.link, dates: e.dates } }; renderProjects(); } }, "Edit notes and polish again") : null);
  const right = review ? null : h("button", { class: "btn btn-quiet btn-danger", type: "button", onclick: async () => {
    if (!confirm(`Delete "${e.name}" from your projects library? Resumes already compiled keep their copy.`)) return;
    try { await api("DELETE", `/api/projects/${p.id}`); state.panel = { mode: "empty" }; toast("Project deleted."); viewProjects(); }
    catch (ex) { toast(ex.message, true); }
  } }, "Delete project");

  const repolish = review ? h("div", { class: "row" }, steer,
    h("button", { class: "btn", type: "button", onclick: async (ev) => {
      ev.target.disabled = true;
      try {
        const r = await api("POST", "/api/projects/polish", { notes: p.form.notes, label_hint: p.form.label || "", link: p.form.link || "", dates: p.form.dates || "", steer: steer.value });
        state.panel = { ...p, entry: r.project, codeNotes: r.notes };
        refreshState();
        renderProjects();
      } catch (ex) { toast(ex.message, true); ev.target.disabled = false; }
    } }, "Polish again")) : null;

  const form = h("form", { class: "card stack-v", onsubmit: async (ev) => {
    ev.preventDefault();
    if (save.disabled) return;
    save.disabled = true;
    try {
      const r = await api("POST", "/api/projects", { entry: e, id: p.id || null });
      const lib = await api("GET", "/api/projects");
      state.projects = lib.projects;
      state.labels = lib.labels;
      state.panel = { mode: "edit", id: r.id, entry: structuredClone(lib.projects[r.id]) };
      toast(review ? "Saved to library." : "Changes saved.");
      renderProjects();
    } catch (ex) { err.replaceChildren(h("div", { class: "error-box" }, ex.message)); save.disabled = false; }
  } },
    h("h3", null, review ? "Check the polished project" : e.name || "Project"),
    review && p.codeNotes && p.codeNotes.length ? h("div", { class: "callout" }, "The studio changed Claude's version:",
      h("ul", null, p.codeNotes.map((n) => h("li", null, n)))) : null,
    e.imported_from ? h("p", { class: "small muted" }, `Imported from your ${e.imported_from.join(" and ")} resume${e.imported_from.length > 1 ? "s" : ""}.`) : null,
    h("div", { class: "grid-2" },
      h("label", { class: "field" }, "Name", input("name")),
      h("label", { class: "field" }, "Label", labelInput(e.label, (v) => { e.label = v; }))),
    h("div", { class: "grid-2" },
      h("label", { class: "field" }, "Your role", input("role", "e.g. Backend Developer")),
      h("label", { class: "field" }, "Dates", input("dates", "e.g. 2024"))),
    h("label", { class: "field" }, "One-line description", h("span", { class: "hint" }, "For this library only; not printed on the resume"), input("one_liner")),
    h("div", { class: "field" }, h("span", null, "Stack"), chipsInput(e.stack)),
    h("div", { class: "field" }, h("span", null, "Bullets"), h("span", { class: "hint" }, "**Double asterisks** make text bold."), bulletsBox),
    h("label", { class: "field" }, "Link", input("link", "GitHub or demo, optional")),
    callout, err, repolish,
    h("div", { class: "form-foot" }, left, right));
  drawBullets();
  return form;
}

// ------------------------------------------------------------------ routes

async function route() {
  const hash = location.hash || "#/new";
  renderSessions();
  if (hash.startsWith("#/s/")) return viewSession(hash.slice(4));
  if (hash.startsWith("#/projects")) return viewProjects();
  return viewNew();
}

async function start() {
  $("#search").addEventListener("input", renderSessions);
  window.addEventListener("hashchange", route);
  try { await Promise.all([refreshState(), refreshSessions()]); }
  catch (ex) { show(h("div", { class: "view-head" }, h("div", { class: "error-box" }, ex.message))); return; }
  route();
}

start();
