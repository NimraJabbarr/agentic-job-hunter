"use strict";
// All server text is inserted with textContent, so scraped job data can never run as HTML.
const $ = (id) => document.getElementById(id);

const storage = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } },
  del(key) { try { localStorage.removeItem(key); } catch { /* private mode */ } },
};

function newToken() {
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}
const token = storage.get("jh_token") || newToken();
storage.set("jh_token", token);

const state = { cvId: storage.get("jh_cv") || "", jobs: [], history: [], busy: false, current: null, code: storage.get("jh_code") || "", tab: "easy" };

async function api(path, options = {}) {
  const headers = { "X-Client-Token": token, ...(options.headers || {}) };
  if (state.code) headers["X-Access-Code"] = encodeURIComponent(state.code);
  if (options.json) { headers["Content-Type"] = "application/json"; options.body = JSON.stringify(options.json); }
  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    let detail = `Server error ${res.status}`;
    try { const data = await res.json(); if (typeof data.detail === "string") detail = data.detail; } catch { /* not JSON */ }
    if (res.status === 403) { storage.del("jh_code"); state.code = ""; askCode(); }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res;
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(Boolean));
  return node;
}

function banner(text) {
  $("banner").textContent = text || "";
  $("banner").hidden = !text;
  if (text) $("banner").scrollIntoView({ block: "nearest" });
}

function askCode() {
  const code = window.prompt("Is app ka access code likhein:");
  if (code) { state.code = code.trim(); storage.set("jh_code", state.code); loadJobs(); }
}

function refreshButton() {
  $("huntBtn").disabled = state.busy || !state.cvId;
  $("huntBtn").textContent = state.busy ? "Agents kaam kar rahe hain..." : state.cvId ? "Job Hunt shuru karein" : "Pehle CV upload karein";
}

// ---------- CV ----------
function showProfile(profile, note) {
  const box = $("profile");
  const missing = [];
  if (!profile.name) missing.push("Full Name");
  if (!profile.email) missing.push("Email");
  if (!profile.phone) missing.push("Phone");
  if (!(profile.skills || []).length) missing.push("Skills");
  if (!(profile.work_history || []).length) missing.push("Work History");
  if (!(profile.education || []).length) missing.push("Education");
  const details = [
    profile.email || "Email missing",
    profile.phone || "Phone missing",
    `${(profile.work_history || []).length} Work`,
    `${(profile.education || []).length} Education`,
  ].join(" · ");
  box.replaceChildren(
    el("strong", { textContent: profile.name || "Profile tayyar" }),
    el("div", { className: "muted", textContent: `${note} · ${details}` }),
    missing.length ? el("div", { className: "note", textContent: `Yeh cheez CV mein nahi mili, please add karein: ${missing.join(", ")}` }) : null,
    el("div", { className: "pills" }, ...(profile.skills || []).slice(0, 18).map((s) => el("span", { className: "pill", textContent: s }))),
  );
  box.hidden = false;
}

async function uploadCv(file) {
  if (!file) return;
  if (file.size > 4 * 1024 * 1024) return banner("CV 4 MB se choti honi chahiye.");
  banner("");
  $("dropTitle").textContent = `Parh raha hoon: ${file.name}`;
  const body = new FormData();
  body.append("file", file);
  try {
    const data = await (await api("/api/cv", { method: "POST", body })).json();
    state.cvId = data.cv_id;
    storage.set("jh_cv", data.cv_id);
    $("dropTitle").textContent = file.name;
    $("dropHint").textContent = "Badalne ke liye dobara click karein";
    const note = `${data.chunks} CV chunks index hue (${data.rag === "embeddings" ? "vector RAG" : "keyword RAG"})`;
    showProfile(data.profile, note);
    storage.set("jh_profile", JSON.stringify({ profile: data.profile, note, name: file.name }));
  } catch (err) {
    $("dropTitle").textContent = "Upload fail. Dobara try karein";
    banner(err.message);
  }
  $("file").value = "";
  refreshButton();
}

// ---------- Hunt ----------
function setAgent(name, status) {
  const card = document.querySelector(`[data-agent="${name}"]`);
  if (!card) return;
  card.classList.remove("running", "done");
  if (status !== "idle") card.classList.add(status);
  card.querySelector(".state").textContent = { running: "Working...", done: "Done ✓", idle: "Idle" }[status];
}

function addLog(agent, text, cls = "") {
  $("log").hidden = false;
  $("log").append(el("li", { className: cls }, el("b", { textContent: agent }), document.createTextNode(text)));
  $("log").scrollTop = $("log").scrollHeight;
}

function handleEvent(event) {
  if (event.type === "agent") {
    if (event.state !== "log") setAgent(event.agent, event.state);
    addLog(event.agent, event.message);
  } else if (event.type === "result") {
    $("notes").replaceChildren(...event.summary.notes.map((n) => el("p", { className: "note", textContent: n })));
  } else if (event.type === "error") {
    addLog("error", event.message, "error");
    banner(event.message);
  }
}

async function hunt(e) {
  e.preventDefault();
  if (state.busy || !state.cvId) return;
  state.busy = true; refreshButton(); banner("");
  $("log").replaceChildren(); $("notes").replaceChildren();
  ["searcher", "matcher", "writer", "manager"].forEach((a) => setAgent(a, "idle"));
  let finished = false;
  try {
    const res = await api("/api/hunt", { method: "POST", json: { cv_id: state.cvId, message: $("message").value.trim() } });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines.filter((l) => l.trim())) {
        const event = JSON.parse(line);
        if (event.type === "result" || event.type === "error") finished = true;
        handleEvent(event);
      }
      if (done) break;
    }
    if (!finished) banner("Connection beech mein toot gaya. Dobara try karein.");
  } catch (err) {
    if (/CV nahi mili/.test(err.message)) { state.cvId = ""; storage.del("jh_cv"); }
    banner(err.message);
  } finally {
    document.querySelectorAll(".agent.running").forEach((c) => setAgent(c.dataset.agent, "idle"));
    state.busy = false; refreshButton();
    await loadJobs();
  }
}

const AGGREGATOR_HOSTS = [
  "expertini.", "jobleads.", "jobicy.", "remotive.", "jooble.", "talent.com", "glassdoor.", "indeed.", "linkedin.com",
  "ziprecruiter.", "simplyhired.", "monster.", "careerbuilder.", "lensa.",
  "adzuna.", "neuvoo.", "bebee.", "dice.", "wellfound.", "angel.co", "flexjobs.",
  "weworkremotely.", "remoteok.", "himalayas.", "workingnomads.", "nodesk.",
  "dailyremote.", "remoterocketship.", "jora.", "jobrapido.", "trovit.",
  "whatjobs.", "getwork.", "snagajob.", "reed.", "totaljobs.", "cv-library.",
  "seek.", "naukri.", "rozee.", "mustakbil.", "bayt.", "grabjobs.",
  "jobstreet.", "theladders.", "builtin.", "hired.", "otta.", "handshake.",
  "joinhandshake.", "wayup.", "themuse.", "comparably.", "recruit.net"
];

const AGGREGATOR_NAMES = [
  "expertini", "jobleads", "jobicy", "remotive", "jooble", "talent.com", "glassdoor", "indeed", "linkedin",
  "ziprecruiter", "simplyhired", "monster", "careerbuilder", "lensa",
  "adzuna", "neuvoo", "bebee", "dice", "wellfound", "flexjobs",
  "weworkremotely", "remoteok", "himalayas", "workingnomads", "nodesk",
  "dailyremote", "remoterocketship", "jora", "jobrapido", "trovit",
  "whatjobs", "getwork", "snagajob", "reed", "totaljobs", "cv-library",
  "seek", "naukri", "rozee", "mustakbil", "bayt", "grabjobs",
  "jobstreet", "theladders", "builtin", "hired", "otta", "handshake",
  "wayup", "themuse", "comparably"
];

function isAggregatorUrl(url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return true;
    const host = parsed.hostname.toLowerCase();
    if (!host || (host !== "localhost" && !host.includes("."))) return true;
    const full = url.toLowerCase();
    return AGGREGATOR_HOSTS.some((agg) => host.includes(agg)) || full.includes("expertini.com");
  } catch {
    return true;
  }
}

function isAggregatorVia(via) {
  if (!via || typeof via !== "string") return false;
  const lower = via.toLowerCase();
  return AGGREGATOR_NAMES.some((name) => lower.includes(name));
}

function isAutoApplicable(job) {
  if (!job) return false;
  if (job.auto_applicable === false || Boolean(job.direct_apply_only)) return false;
  const url = (job.url || "").trim();
  if (!/^https?:\/\//i.test(url)) return false;
  if (isAggregatorUrl(url)) return false;
  if (isAggregatorVia(job.via) || isAggregatorVia(job.source)) return false;
  return true;
}

// ---------- Jobs ----------
function jobCard(job) {
  const level = job.score >= 70 ? "high" : job.score >= 45 ? "mid" : "";
  const meta = [job.company, job.location || "Location not listed", job.via, job.posted, job.salary,
    job.location_fit === "remote" ? "Remote" : ""].filter(Boolean).join(" · ");
  const select = el("select", { ariaLabel: `Status of ${job.title}` },
    ...["saved", "applied", "interview", "offer", "rejected", "failed_verification", "failed"].map((s) => el("option", { value: s, textContent: s, selected: s === job.status })));
  select.addEventListener("change", async () => {
    try {
      await api(`/api/jobs/${job.id}`, { method: "PATCH", json: { status: select.value } });
      job.status = select.value; renderJobs();
    } catch (err) { banner(err.message); select.value = job.status; }
  });
  const letterBtn = el("button", { textContent: job.cover_letter ? "Cover letter" : "Cover letter banayein" });
  letterBtn.addEventListener("click", () => openLetter(job));
  const safe = /^https?:\/\//i.test(job.url || "");
  const directOnly = !isAutoApplicable(job);
  const autoBtn = el("button", {
    className: directOnly ? "btn" : "btn primary",
    textContent: directOnly ? "Direct Apply Only" : (job.status === "applied" ? "Applied ✓" : "Auto Apply (1-Click)"),
    disabled: directOnly,
    title: directOnly ? "Aggregator site requires manual application via View ↗" : "",
  });
  if (!directOnly) autoBtn.addEventListener("click", () => autoApply(job, autoBtn));
  return el("article", { className: "job" },
    el("div", { className: `score ${level}`, textContent: `${job.score}%`, title: "CV match score" }),
    el("div", {},
      el("h3", { textContent: job.title }),
      el("div", { className: "meta", textContent: meta }),
      el("div", { textContent: job.reason || "" }),
      el("div", { className: "pills" },
        ...(job.matched_skills || []).map((s) => el("span", { className: "pill have", textContent: `✓ ${s}` })),
        ...(job.missing_skills || []).map((s) => el("span", { className: "pill miss", textContent: `+ ${s}` }))),
      el("div", { className: "actions" },
        safe && autoBtn,
        safe && el("a", { className: "btn", href: job.url, target: "_blank", rel: "noopener noreferrer", textContent: "View ↗" }),
        letterBtn, select)));
}

function showApplyResultPopup({ kind, message, job }) {
  const dialog = $("applyResultDialog");
  dialog.classList.remove("success", "warning");
  dialog.classList.add(kind === "success" ? "success" : "warning");
  const hasUrl = job && /^https?:\/\//i.test(job.url || "");
  if (kind === "success") {
    $("resultIcon").textContent = "🎉";
    $("resultTitle").textContent = "Application Submitted!";
    $("resultMessage").textContent = "🎉 Mubarak ho! Aapki application successfully submit ho gayi. Aapki CV attach ho chuki hai.";
    $("resultViewBtn").hidden = true;
    $("resultOkBtn").className = "primary";
  } else {
    $("resultIcon").textContent = "⚠️";
    $("resultTitle").textContent = "Auto-Apply Complete Nahi Hua";
    $("resultMessage").textContent = message || "Form submit nahi ho saka. Neeche View Job Site se manual apply karein.";
    $("resultViewBtn").href = hasUrl ? job.url : "#";
    $("resultViewBtn").hidden = !hasUrl;
    $("resultOkBtn").className = "ghost";
  }
  $("resultJobMeta").textContent = job ? `${job.title} — ${job.company}` : "";
  dialog.showModal();
}

function toast(text, ok) {
  const kind = ok === "info" ? "info" : ok ? "ok" : "bad";
  const node = el("div", { className: `toast ${kind}`, textContent: text });
  document.body.append(node);
  setTimeout(() => node.remove(), ok === "info" ? 15000 : 9000);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function pollAutoApplyStatus(jobId, button) {
  let notifiedManual = false;
  let notifiedReadyToSubmit = false;
  for (;;) {
    await sleep(1500);
    const statusData = await (await api(`/api/jobs/${jobId}/auto-apply/status`)).json();
    if (statusData.status === "needs_manual_verification") {
      button.textContent = "Waiting for verification...";
      if (!notifiedManual) {
        notifiedManual = true;
        toast(statusData.message || "Cloudflare detected. Please solve the captcha in the opened browser window. Waiting for you...", "info");
      }
      continue;
    }
    if (statusData.status === "ready_to_submit") {
      button.textContent = "Submit in Browser...";
      if (!notifiedReadyToSubmit) {
        notifiedReadyToSubmit = true;
        toast(statusData.message || "Form bhar diya gaya hai! Browser mein review karein aur khud Submit dabayein.", "info");
      }
      continue;
    }
    if (statusData.status === "running") {
      if (notifiedManual) button.textContent = "Resuming auto-apply...";
      continue;
    }
    return statusData;
  }
}

async function autoApply(job, button, retry = false) {
  if (!retry && job.status === "applied") {
    if (!window.confirm("Ye job pehle se 'applied' hai. Dobara apply karein?")) return;
  }
  const saved = JSON.parse(storage.get("jh_profile") || "null") || {};
  const profile = saved.profile || {};
  const answers = JSON.parse(storage.get("jh_answers") || "{}");
  let profileUpdated = false;
  if (!profile.name) { const v = window.prompt("Full Name CV mein nahi mila, please add karein:") || ""; if (v.trim()) { profile.name = v.trim(); profileUpdated = true; } }
  if (!profile.email) { const v = window.prompt("Email CV mein nahi mila, please add karein:") || ""; if (v.trim()) { profile.email = v.trim(); profileUpdated = true; } }
  if (!profile.phone) { const v = window.prompt("Phone number CV mein nahi mila, please add karein:") || ""; if (v.trim()) { profile.phone = v.trim(); profileUpdated = true; } }
  if (profileUpdated && saved.profile) {
    storage.set("jh_profile", JSON.stringify(saved));
    showProfile(profile, saved.note || "");
  }
  const body = { name: profile.name || "", email: profile.email || "", phone: profile.phone || "", answers };
  button.disabled = true; button.classList.add("loading"); button.textContent = "Applying... (browser dekhein)";
  try {
    let data = await (await api(`/api/jobs/${job.id}/auto-apply`, { method: "POST", json: body })).json();
    if (data.status === "running") {
      data = await pollAutoApplyStatus(job.id, button);
    }
    if (data.status === "applied") {
      job.status = "applied";
      showApplyResultPopup({ kind: "success", job });
    } else if (data.status === "failed_verification") {
      job.status = "failed_verification";
      showApplyResultPopup({
        kind: "warning",
        message: data.message || "Manual verification (Cloudflare/Login) complete nahi ho saki.",
        job,
      });
    } else if (data.missing && data.missing.length && !retry) {
      // The form asked something we cannot know. Ask once, remember the answers, try again.
      let asked = 0;
      for (const q of data.missing) {
        const reply = window.prompt(`Yeh cheez CV mein nahi mili, please add karein: "${q}"\nAap ka jawab (yaad rakha jayega):`);
        if (reply) { answers[q.toLowerCase()] = reply.trim(); asked++; }
      }
      if (asked) { storage.set("jh_answers", JSON.stringify(answers)); renderJobs(); return autoApply(job, button, true); }
      showApplyResultPopup({ kind: "warning", message: data.message, job });
    } else {
      if (data.status === "failed") job.status = "failed";
      const msg = data.reason === "Invalid URL / Form not found"
        ? "Yeh job auto-apply ke liye valid nahi hai, manually apply karein."
        : data.message;
      showApplyResultPopup({ kind: "warning", message: msg, job });
    }
  } catch (err) {
    const msg = err.status === 400
      ? "Yeh job auto-apply ke liye valid nahi hai, manually apply karein."
      : err.message;
    showApplyResultPopup({ kind: "warning", message: msg, job });
  }
  renderJobs();
}

function setTab(tab) {
  state.tab = tab;
  $("tabEasy").classList.toggle("active", tab === "easy");
  $("tabManual").classList.toggle("active", tab === "manual");
  $("tabEasy").setAttribute("aria-selected", String(tab === "easy"));
  $("tabManual").setAttribute("aria-selected", String(tab === "manual"));
  renderJobs();
}

function renderJobs() {
  const wanted = $("filter").value;
  const easyJobs = state.jobs.filter(isAutoApplicable);
  const manualJobs = state.jobs.filter((j) => !isAutoApplicable(j));
  $("easyCount").textContent = `(${easyJobs.length})`;
  $("manualCount").textContent = `(${manualJobs.length})`;
  const tabJobs = state.tab === "easy" ? easyJobs : manualJobs;
  const list = tabJobs.filter((j) => !wanted || j.status === wanted);
  $("count").textContent = state.jobs.length ? `(${list.length})` : "";
  let emptyText = "Abhi koi job nahi. CV upload karke hunt chalayein.";
  if (state.jobs.length) {
    if (!tabJobs.length && state.tab === "easy") {
      emptyText = "Abhi koi 1-Click Easy Apply job nahi mili. 'Manual Apply' tab mein baqi jobs dekh sakte hain.";
    } else if (!tabJobs.length) {
      emptyText = "Is tab mein koi job nahi.";
    } else {
      emptyText = "Is status mein koi job nahi.";
    }
  }
  $("jobs").replaceChildren(...(list.length ? list.map(jobCard)
    : [el("div", { className: "empty", textContent: emptyText })]));
}

async function loadJobs() {
  try { state.jobs = (await (await api("/api/jobs")).json()).jobs; renderJobs(); }
  catch (err) { banner(err.message); }
}

// ---------- Cover letter ----------
function fillLetter(job) {
  $("letterTitle").textContent = `${job.title} — ${job.company}`;
  $("letterText").value = job.cover_letter || "";
  $("letterNote").textContent = job.letter_by === "template" ? "Basic template (AI available nahi tha). Bhejne se pehle edit karein."
    : job.cover_letter ? "AI ne likha hai. Bhejne se pehle facts zaroor check karein." : "Abhi letter nahi bana.";
}
function openLetter(job) { state.current = job; $("letterAsk").value = ""; fillLetter(job); $("letterDialog").showModal(); }

$("letterRedo").addEventListener("click", async () => {
  const job = state.current;
  $("letterRedo").disabled = true; $("letterNote").textContent = "Writer agent likh raha hai...";
  try {
    const data = await (await api(`/api/jobs/${job.id}/letter`, { method: "POST", json: { note: $("letterAsk").value } })).json();
    Object.assign(job, data);
    if (state.current === job) fillLetter(job);
    renderJobs();
  } catch (err) { $("letterNote").textContent = err.message; }
  $("letterRedo").disabled = false;
});
$("letterCopy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("letterText").value); $("letterNote").textContent = "Copy ho gaya ✓"; }
  catch { $("letterText").select(); $("letterNote").textContent = "Ctrl+C dabayein."; }
});
$("letterClose").addEventListener("click", () => $("letterDialog").close());

// ---------- Chat ----------
function toggleChat(open) {
  $("chat").hidden = !open;
  $("chatToggle").setAttribute("aria-expanded", String(open));
  if (open) $("chatInput").focus();
}
$("chatToggle").addEventListener("click", () => toggleChat($("chat").hidden));
$("chatClose").addEventListener("click", () => toggleChat(false));
$("chatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("chatInput").value.trim();
  const button = $("chatForm").querySelector("button");
  if (!text || button.disabled) return;
  const say = (cls, msg) => { const node = el("div", { className: `msg ${cls}`, textContent: msg }); $("chatLog").append(node); $("chatLog").scrollTop = $("chatLog").scrollHeight; return node; };
  say("me", text);
  $("chatInput").value = ""; button.disabled = true;
  const pending = say("bot", "Soch raha hoon...");
  try {
    const data = await (await api("/api/chat", { method: "POST", json: { message: text, history: state.history.slice(-6), cv_id: state.cvId } })).json();
    pending.textContent = data.reply;
    state.history.push({ role: "user", content: text }, { role: "assistant", content: data.reply });
  } catch (err) { pending.textContent = err.message; }
  button.disabled = false; $("chatLog").scrollTop = $("chatLog").scrollHeight;
});

// ---------- Tools ----------
$("exportBtn").addEventListener("click", async () => {
  try {
    const url = URL.createObjectURL(await (await api("/api/export.csv")).blob());
    el("a", { href: url, download: "my_jobs.csv" }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (err) { banner(err.message); }
});
$("clearBtn").addEventListener("click", async () => {
  if (state.busy || !window.confirm("CV aur sab saved jobs delete karein?")) return;
  try {
    await api("/api/data", { method: "DELETE" });
    ["jh_cv", "jh_profile"].forEach(storage.del);
    window.location.reload();
  } catch (err) { banner(err.message); }
});

// ---------- Start ----------
$("file").addEventListener("change", (e) => uploadCv(e.target.files[0]));
["dragenter", "dragover"].forEach((n) => $("drop").addEventListener(n, (e) => { e.preventDefault(); $("drop").classList.add("over"); }));
["dragleave", "drop"].forEach((n) => $("drop").addEventListener(n, (e) => { e.preventDefault(); $("drop").classList.remove("over"); }));
$("drop").addEventListener("drop", (e) => uploadCv(e.dataTransfer.files[0]));
document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => { $("message").value = c.textContent; }));
$("huntForm").addEventListener("submit", hunt);
$("filter").addEventListener("change", renderJobs);
$("tabEasy").addEventListener("click", () => setTab("easy"));
$("tabManual").addEventListener("click", () => setTab("manual"));
$("resultOkBtn").addEventListener("click", () => $("applyResultDialog").close());

(async function start() {
  try {
    const saved = JSON.parse(storage.get("jh_profile") || "null");
    if (saved && state.cvId) { $("dropTitle").textContent = saved.name; showProfile(saved.profile, saved.note); }
  } catch { /* ignore broken cache */ }
  refreshButton();
  try {
    const health = await (await api("/api/health")).json();
    const tag = (text, ok) => el("span", { className: `tag ${ok ? "ok" : "warn"}`, textContent: text });
    const google = health.sources.some((s) => s === "Google Jobs" || s === "JSearch");
    $("health").replaceChildren(
      tag(health.gemini ? "Gemini key ✓" : "Gemini key missing", health.gemini),
      tag(google ? "Google Jobs key ✓" : "Remote boards only", google),
      tag(`DB: ${health.database}`, !health.temporary_storage));
    if (health.temporary_storage) banner("Vercel par Supabase set nahi: data kisi bhi waqt delete ho sakta hai.");
    if (health.access_code_required && !state.code) return askCode();
  } catch (err) { banner(`Backend se connection nahi: ${err.message}`); }
  loadJobs();
})();
