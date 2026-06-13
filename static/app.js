/* ============ AuraRAG frontend ============ */
"use strict";

const $ = (sel) => document.querySelector(sel);

const state = {
  zone: "public",        // 'public' | 'vault'
  busy: false,           // a chat answer is streaming
  msgSources: {},        // msgId -> sources array
  msgSeq: 0,
};

/* ---------------- helpers ---------------- */

function esc(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function fmtSize(bytes) {
  if (bytes >= 1e9) return (bytes / 1e9).toFixed(2) + " GB";
  if (bytes >= 1e6) return (bytes / 1e6).toFixed(1) + " MB";
  return Math.max(1, Math.round(bytes / 1e3)) + " KB";
}

function daysLeft(createdAt) {
  if (!state.retention) return null;
  const expires = new Date(createdAt).getTime() + state.retention * 86400e3;
  return Math.max(0, Math.ceil((expires - Date.now()) / 86400e3));
}

let toastTimer = null;
function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = isError ? "error" : "";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.add("hidden"), 4200);
}

/* minimal, safe markdown: escape first, then re-introduce a few tags */
function inlineMD(s) {
  return s
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\[(\d{1,2})\]/g, '<button class="cite" data-n="$1">$1</button>');
}

function renderMD(text) {
  const parts = text.split("```");
  let html = "";
  parts.forEach((part, i) => {
    if (i % 2 === 1) {
      html += "<pre><code>" + esc(part.replace(/^[a-z]*\n/, "")) + "</code></pre>";
      return;
    }
    const lines = esc(part).split("\n");
    let out = [], inList = false, m;
    const closeList = () => { if (inList) { out.push("</ul>"); inList = false; } };
    for (const ln of lines) {
      if ((m = ln.match(/^\s*(?:[-*]|\d+\.)\s+(.*)/))) {
        if (!inList) { out.push("<ul>"); inList = true; }
        out.push("<li>" + inlineMD(m[1]) + "</li>");
        continue;
      }
      closeList();
      if ((m = ln.match(/^#{1,4}\s+(.*)/))) { out.push("<h4>" + inlineMD(m[1]) + "</h4>"); continue; }
      if (ln.trim() === "") continue;
      out.push("<p>" + inlineMD(ln) + "</p>");
    }
    closeList();
    html += out.join("");
  });
  return html || "<p></p>";
}

/* ---------------- messages ---------------- */

function hero() {
  return `
  <div class="hero">
    <h1>Too big for ChatGPT?<br><span class="grad">It'll fit just fine here.</span></h1>
    <p>Drop in documents up to <b id="heroLimit">200 MB</b> each — PDFs, Word, PowerPoint, text or scanned pages — then ask away. Every answer points back to the exact page it came from.</p>
    <div class="suggestions">
      <button class="chip" data-q="Give me a summary of the documents in this library.">📚 Summarize this library</button>
      <button class="chip" data-q="What are the most important key points across these documents?">✨ Key points</button>
      <button class="chip" data-q="Explain the main topic of these documents like I'm a beginner.">🧑‍🏫 Explain like I'm new</button>
    </div>
  </div>`;
}

function addMessage(role, content) {
  const wrap = $("#messages");
  const heroEl = wrap.querySelector(".hero");
  if (heroEl) heroEl.remove();

  const id = "m" + (++state.msgSeq);
  const div = document.createElement("div");
  div.className = "msg " + role;
  div.dataset.id = id;
  div.innerHTML = '<div class="bubble"></div>';
  if (role === "user") {
    div.querySelector(".bubble").textContent = content;
  } else if (content) {
    div.querySelector(".bubble").innerHTML = renderMD(content);
  }
  wrap.appendChild(div);
  wrap.scrollTop = wrap.scrollHeight;
  return div;
}

function attachSources(msgEl, sources) {
  if (!sources || !sources.length) return;
  state.msgSources[msgEl.dataset.id] = sources;
  const chips = document.createElement("div");
  chips.className = "src-chips";
  sources.forEach((s) => {
    const c = document.createElement("button");
    c.className = "src-chip";
    c.dataset.n = s.n;
    c.textContent = `[${s.n}] ${s.doc_name} · p.${s.page}`;
    chips.appendChild(c);
  });
  msgEl.appendChild(chips);
}

/* sources panel */
function openSources(msgId, highlightN) {
  const sources = state.msgSources[msgId];
  if (!sources) return;
  const body = $("#sourcesBody");
  body.innerHTML = "";
  sources.forEach((s) => {
    const card = document.createElement("div");
    card.className = "src-card" + (s.n === highlightN ? " hl" : "");
    card.innerHTML =
      `<div class="src-head"><span class="src-n">${s.n}</span>` +
      `<span class="src-doc">${esc(s.doc_name)}</span>` +
      `<span>p.${s.page}</span>` +
      `<span class="badge ${s.scope}">${s.scope === "public" ? "🌐" : "🔒"} ${s.scope}</span></div>` +
      `<div class="src-text">${esc(s.text)}</div>`;
    body.appendChild(card);
  });
  $("#sourcesPanel").classList.remove("hidden");
  const hl = body.querySelector(".hl");
  if (hl) hl.scrollIntoView({ block: "center" });
}

document.addEventListener("click", (e) => {
  const cite = e.target.closest(".cite, .src-chip");
  if (cite) {
    const msg = cite.closest(".msg");
    if (msg) openSources(msg.dataset.id, parseInt(cite.dataset.n, 10));
    return;
  }
  const chip = e.target.closest(".chip");
  if (chip) {
    $("#input").value = chip.dataset.q;
    $("#composer").requestSubmit();
  }
});
$("#closeSources").addEventListener("click", () => $("#sourcesPanel").classList.add("hidden"));

/* ---------------- chat ---------------- */

async function ask(question) {
  if (state.busy) return;
  state.busy = true;
  $("#sendBtn").disabled = true;

  addMessage("user", question);
  const msgEl = addMessage("assistant");
  const bubble = msgEl.querySelector(".bubble");
  bubble.innerHTML = '<span class="cursor"></span>';

  let raw = "";
  let sources = [];
  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        mode: state.zone,
        include_public: $("#includePublic").checked,
      }),
    });
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(err.detail || `Request failed (${resp.status})`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const events = buf.split("\n\n");
      buf = events.pop();
      for (const ev of events) {
        const line = ev.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        const data = JSON.parse(line.slice(6));
        if (data.type === "sources") {
          sources = data.sources;
        } else if (data.type === "token") {
          raw += data.text;
          bubble.innerHTML = esc(raw).replace(/\n/g, "<br>") + '<span class="cursor"></span>';
          $("#messages").scrollTop = $("#messages").scrollHeight;
        } else if (data.type === "error") {
          throw new Error(data.message);
        }
      }
    }
    bubble.innerHTML = renderMD(raw);
    attachSources(msgEl, sources);
  } catch (err) {
    bubble.innerHTML = `<p>⚠️ ${esc(err.message)}</p>`;
    toast(err.message, true);
  } finally {
    state.busy = false;
    $("#sendBtn").disabled = false;
    $("#messages").scrollTop = $("#messages").scrollHeight;
    loadStats();
  }
}

const input = $("#input");
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = input.value.trim();
  if (!q || state.busy) return;
  input.value = "";
  input.style.height = "auto";
  ask(q);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("#composer").requestSubmit();
  }
});
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 140) + "px";
});

/* ---------------- new chat ---------------- */

async function newChat() {
  if (state.busy) return;
  if (!confirm("Start a new chat? This clears the messages in this view.")) return;
  try {
    await fetch(`/api/chats?zone=${state.zone}`, { method: "DELETE" });
  } catch { /* clearing the view is the important part */ }
  state.msgSources = {};
  $("#sourcesPanel").classList.add("hidden");
  await loadHistory();          // history is empty now → shows the hero/empty state
  $("#input").focus();
  toast("Started a new chat");
}
$("#newChatBtn").addEventListener("click", newChat);

/* ---------------- zones ---------------- */

function setZone(zone) {
  state.zone = zone;
  document.querySelectorAll(".zone-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.zone === zone)
  );
  $("#zoneTitle").textContent = zone === "public" ? "🌍 Library" : "🗝️ My shelf";
  $("#includeWrap").classList.toggle("hidden", zone === "public");
  $("#vaultNote").classList.toggle("hidden", zone === "public");
  $("#sourcesPanel").classList.add("hidden");
  loadFiles();
  loadHistory();
}

document.querySelectorAll(".zone-btn").forEach((b) =>
  b.addEventListener("click", () => setZone(b.dataset.zone))
);

/* ---------------- files ---------------- */

async function loadFiles() {
  const list = $("#fileList");
  const rows = await fetch(`/api/files?zone=${state.zone}`).then((r) => r.json());
  list.innerHTML = "";
  if (!rows.length) {
    list.innerHTML = `<div class="files-empty">${
      state.zone === "vault"
        ? "Your shelf is empty.<br>Feed it a textbook."
        : "The library is empty.<br>Add the first book."
    }</div>`;
    return;
  }
  rows.forEach((f) => {
    const card = document.createElement("div");
    card.className = "file-card";
    const left = daysLeft(f.created_at);
    const status =
      f.status === "ready"
        ? `${f.pages.toLocaleString()} pages · ${fmtSize(f.size)}` +
          (left !== null ? ` · ${left}d left` : "")
        : f.status === "processing"
        ? "⏳ processing…"
        : `<span class="err" title="${esc(f.error)}">⚠ failed</span>`;
    card.innerHTML =
      `<div class="f-ico">📄</div>` +
      `<div class="f-meta"><div class="f-name" title="${esc(f.name)}">${esc(f.name)}</div>` +
      `<div class="f-sub">${status}</div></div>` +
      (f.owned ? `<button class="f-del" data-id="${f.id}" title="Delete">🗑</button>` : "");
    list.appendChild(card);
  });
}

$("#fileList").addEventListener("click", async (e) => {
  const btn = e.target.closest(".f-del");
  if (!btn) return;
  if (!confirm("Delete this document and its index?")) return;
  const resp = await fetch(`/api/files/${btn.dataset.id}`, { method: "DELETE" });
  if (resp.ok) {
    toast("Document deleted");
    loadFiles();
    loadStats();
  } else {
    const err = await resp.json().catch(() => ({}));
    toast(err.detail || "Delete failed", true);
  }
});

/* ---------------- upload ---------------- */

const STAGE_ORDER = ["uploading", "parsing", "chunking", "embedding", "indexing", "ready"];

function setStage(stage, pct, detail) {
  const card = $("#uploadCard");
  card.classList.remove("hidden");
  const uiStage = stage === "indexing" ? "embedding" : stage; // indexing shares the Embed dot
  const idx = STAGE_ORDER.indexOf(stage);
  card.querySelectorAll(".step").forEach((el) => {
    const sIdx = STAGE_ORDER.indexOf(el.dataset.s);
    el.classList.toggle("done", sIdx < idx || stage === "ready");
    el.classList.toggle("active", el.dataset.s === uiStage && stage !== "ready");
  });
  $("#upBar").style.width = (pct || 0) + "%";
  $("#upDetail").textContent = detail || "";
}

const uploadQueue = [];
let uploading = false;

const ALLOWED_EXT = [".pdf", ".docx", ".pptx", ".txt", ".md", ".markdown",
  ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"];

function enqueueFiles(fileList) {
  for (const f of fileList) {
    const lower = f.name.toLowerCase();
    if (!ALLOWED_EXT.some((e) => lower.endsWith(e))) {
      toast(`${f.name}: unsupported type — PDF, Word, PowerPoint, text or images`, true);
      continue;
    }
    uploadQueue.push(f);
  }
  processQueue();
}

async function processQueue() {
  if (uploading || !uploadQueue.length) return;
  uploading = true;
  while (uploadQueue.length) {
    const file = uploadQueue.shift();
    const label = uploadQueue.length ? `${file.name} (+${uploadQueue.length} waiting)` : file.name;
    await uploadOne(file, label);
  }
  uploading = false;
  setTimeout(() => { if (!uploading) $("#uploadCard").classList.add("hidden"); }, 2600);
}

function uploadOne(file, label) {
  return new Promise((resolve) => {
    $("#upName").textContent = label;
    setStage("uploading", 0, "0%");

    const form = new FormData();
    form.append("file", file);
    form.append("scope", state.zone === "vault" ? "private" : "public");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) {
        const pct = Math.round((e.loaded / e.total) * 100);
        setStage("uploading", pct * 0.15, `uploading ${pct}%`);
      }
    };
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status >= 400) {
        toast(data.detail || `${file.name}: upload failed`, true);
        return resolve();
      }
      if (data.duplicate) toast("That one's already on the shelf — linked to the existing copy");
      loadFiles();
      watchProgress(data.doc_id, file.name, resolve);
    };
    xhr.onerror = () => {
      toast(`${file.name}: network error`, true);
      resolve();
    };
    xhr.send(form);
  });
}

function watchProgress(docId, name, resolve) {
  const es = new EventSource(`/api/upload/${docId}/progress`);
  const finish = () => { es.close(); loadFiles(); loadStats(); resolve(); };
  es.onmessage = (e) => {
    const p = JSON.parse(e.data);
    if (p.status === "ready") {
      setStage("ready", 100, "done ✓");
      toast(`${name} is on the shelf — ask away`);
      finish();
    } else if (p.status === "error") {
      toast(p.error || `${name}: processing failed`, true);
      finish();
    } else {
      setStage(p.stage, 15 + (p.pct || 0) * 0.85, p.detail || p.stage);
    }
  };
  es.onerror = () => finish();
}

const dz = $("#dropzone");
dz.addEventListener("click", () => $("#fileInput").click());
$("#fileInput").addEventListener("change", (e) => {
  enqueueFiles(e.target.files);
  e.target.value = "";
});
["dragover", "dragenter"].forEach((ev) =>
  dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("drag"); })
);
["dragleave", "drop"].forEach((ev) =>
  dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("drag"); })
);
dz.addEventListener("drop", (e) => enqueueFiles(e.dataTransfer.files));

/* ---------------- history & stats ---------------- */

async function loadHistory() {
  const wrap = $("#messages");
  wrap.innerHTML = "";
  state.msgSources = {};
  const rows = await fetch(`/api/chats?zone=${state.zone}`).then((r) => r.json());
  if (!rows.length) {
    wrap.innerHTML = hero();
    const limit = $("#dzLimit").dataset.mb;
    if (limit) $("#heroLimit").textContent = limit + " MB";
    return;
  }
  rows.forEach((m) => {
    const el = addMessage(m.role, m.content);
    if (m.role === "assistant") attachSources(el, m.sources);
  });
  wrap.scrollTop = wrap.scrollHeight;
}

async function loadStats() {
  try {
    const s = await fetch("/api/stats").then((r) => r.json());
    $("#statsLine").textContent =
      `📚 ${s.docs} docs · ${s.pages.toLocaleString()} pages · 💬 ${s.questions.toLocaleString()} answers`;
    state.retention = s.retention_days;
    $("#providerLine").textContent = `llm: ${s.chat_provider} · embed: ${s.embed_provider}` +
      (s.retention_days ? ` · docs kept ${s.retention_days} days` : "");
    $("#dzLimit").textContent = `or click — up to ${s.max_file_mb} MB each`;
    $("#dzLimit").dataset.mb = s.max_file_mb;
    const heroLimit = $("#heroLimit");
    if (heroLimit) heroLimit.textContent = s.max_file_mb + " MB";
  } catch { /* stats are cosmetic */ }
}

/* ---------------- mobile sidebar ---------------- */

$("#menuBtn").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
document.addEventListener("click", (e) => {
  const sb = $("#sidebar");
  if (sb.classList.contains("open") && !sb.contains(e.target) && e.target.id !== "menuBtn") {
    sb.classList.remove("open");
  }
});

/* ---------------- boot ---------------- */

(async function init() {
  await fetch("/api/session"); // ensures the anonymous session cookie exists
  await loadStats();
  setZone("public");
})();
