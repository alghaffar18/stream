/* Streambos Panel — UI logic */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);
let token = localStorage.getItem("panel_token") || "";
let pollTimer = null;
let editId = null;
let editType = "biasa";
let createType = "biasa";
let instCache = [];

function toast(msg, ok = true) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  t.classList.toggle("border-emerald-500/40", ok);
  t.classList.toggle("border-rose-500/40", !ok);
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.add("hidden"), 5000);
}

async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    ...opts,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: "Bearer " + token } : {}),
      ...(opts.headers || {}),
    },
  });
  let data = {};
  try { data = await res.json(); } catch (e) {}
  if (res.status === 401) { showView("login"); throw new Error(data.detail || "Unauthorized"); }
  if (!res.ok) throw new Error(data.detail || ("HTTP " + res.status));
  return data;
}

function showView(v) {
  for (const id of ["view-setup", "view-login", "view-dash"])
    $("#" + id).classList.toggle("hidden", id !== "view-" + v);
  $("#btn-logout").classList.toggle("hidden", v !== "dash");
  if (v === "dash") { loadEnv(); loadInstances(); loadSystem(); startPoll(); }
  else stopPoll();
  lucide.createIcons();
}

function startPoll() {
  stopPoll();
  pollTimer = setInterval(() => { loadInstances(); loadSystem(); }, 5000);
}
function stopPoll() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }

async function copyText(txt, label) {
  try {
    if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(txt);
    else {
      const ta = document.createElement("textarea");
      ta.value = txt;
      ta.style.cssText = "position:fixed;opacity:0";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    toast((label || "Disalin") + ".");
  } catch { toast("Gagal menyalin — salin manual: " + txt, false); }
}
window.copyText = copyText;

/* ---------- environment ---------- */
function envPill(id, ok, label) {
  const el = $(id);
  if (!el) return;
  el.innerHTML = ok === null
    ? `<i data-lucide="loader" class="w-3.5 h-3.5 text-slate-500"></i><span class="text-slate-500">${label}</span>`
    : `<span class="w-1.5 h-1.5 rounded-full ${ok ? "bg-emerald-400" : "bg-rose-400"}"></span><span class="${ok ? "text-slate-300" : "text-rose-300"}">${label}</span>`;
}

async function loadEnv() {
  try {
    const e = await api("/env");
    $("#server-ip").textContent = e.server_ip || "?";
    $("#panel-domain").value = e.panel_domain || "";
    envPill("#env-pm2", e.pm2, "PM2");
    envPill("#env-caddy", e.caddy, "Caddy");
    envPill("#env-uvicorn", e.uvicorn, "venv");
    const warn = [];
    if (!e.pm2) warn.push("PM2 belum terpasang — instance tidak bisa dijalankan.");
    if (!e.caddy) warn.push("Caddy belum terpasang — domain/SSL instance tidak aktif. Jalankan deploy.sh di server.");
    if (!e.uvicorn) warn.push(".venv belum ada — jalankan deploy.sh dulu.");
    const box = $("#env-warnings");
    box.classList.toggle("hidden", !warn.length);
    box.innerHTML = warn.map((w) => "• " + w).join("<br>");
  } catch (e) {}
}

/* ---------- system stats ---------- */
function fmtGb(b) {
  if (!b) return "–";
  return (b / (1 << 30)).toFixed(1) + "G";
}

async function loadSystem() {
  try {
    const s = await api("/system");
    $("#sys-up").textContent = "↑ " + (s.upload_mbps || 0).toFixed(1);
    $("#sys-down").textContent = "↓ " + (s.download_mbps || 0).toFixed(1);
    const cpu = $("#sys-cpu");
    cpu.textContent = (s.cpu_percent || 0).toFixed(1);
    cpu.parentElement.classList.toggle("text-rose-300", s.cpu_percent >= 85);
    cpu.parentElement.classList.toggle("text-amber-300", s.cpu_percent >= 60 && s.cpu_percent < 85);
    const mem = $("#sys-mem");
    mem.textContent = (s.mem_percent || 0).toFixed(1);
    mem.parentElement.classList.toggle("text-rose-300", s.mem_percent >= 90);
    mem.parentElement.classList.toggle("text-amber-300", s.mem_percent >= 75 && s.mem_percent < 90);
    $("#sys-mem-gb").textContent = fmtGb(s.mem_used) + "/" + fmtGb(s.mem_total);
    const dk = $("#sys-disk");
    dk.textContent = (s.disk_percent || 0).toFixed(1);
    dk.parentElement.classList.toggle("text-rose-300", s.disk_percent >= 90);
    dk.parentElement.classList.toggle("text-amber-300", s.disk_percent >= 75 && s.disk_percent < 90);
    $("#sys-disk-gb").textContent = fmtGb(s.disk_used) + "/" + fmtGb(s.disk_total);
  } catch (e) {}
}

/* ---------- instances ---------- */
function fmtUptime(ms) {
  if (!ms) return "-";
  const m = Math.floor((Date.now() - ms) / 60000);
  if (m < 60) return m + "m";
  if (m < 1440) return Math.floor(m / 60) + "j " + (m % 60) + "m";
  return Math.floor(m / 1440) + "h";
}
function fmtMem(b) {
  if (!b) return "-";
  if (b > 1 << 30) return (b / (1 << 30)).toFixed(1) + " GB";
  return Math.round(b / (1 << 20)) + " MB";
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function statusPill(st) {
  const map = {
    online: ["bg-emerald-500/15 text-emerald-300 border-emerald-500/30", "online"],
    stopped: ["bg-slate-500/15 text-slate-400 border-slate-500/30", "stopped"],
    stopping: ["bg-amber-500/15 text-amber-300 border-amber-500/30", "stopping"],
    errored: ["bg-rose-500/15 text-rose-300 border-rose-500/30", "error"],
  };
  const [cls, label] = map[st] || ["bg-slate-500/15 text-slate-500 border-slate-500/30", st || "—"];
  return `<span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold ${cls}">${label}</span>`;
}

function typeBadge(t) {
  return t === "yt"
    ? '<span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold bg-rose-500/15 text-rose-300 border-rose-500/30"><i data-lucide="youtube" class="w-2.5 h-2.5 inline -mt-0.5"></i> YT API</span>'
    : '<span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold bg-sky-500/15 text-sky-300 border-sky-500/30"><i data-lucide="key-round" class="w-2.5 h-2.5 inline -mt-0.5"></i> BIASA</span>';
}

function quotaChip(r) {
  // Info "token" (unit kuota YouTube harian) milik instance ini — dibaca panel
  // dari DB instance. Tampil hanya untuk tipe YouTube API / bila ada pemakaian.
  const q = r.quota;
  if (!q || (r.instance_type !== "yt" && !q.used)) return "";
  const pct = q.limit ? (q.used / q.limit * 100) : 0;
  const cls = pct >= 90 ? "text-rose-300 border-rose-500/30 bg-rose-500/10"
    : pct >= 70 ? "text-amber-300 border-amber-500/30 bg-amber-500/10"
    : "text-fuchsia-300/90 border-fuchsia-500/20 bg-fuchsia-500/10";
  const proj = Object.entries(q.projects || {})
    .map(([k, v]) => `${k}: ${v.toLocaleString("id-ID")}`).join("\n");
  return `<span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[10px] font-sans font-medium ${cls}"
    title="Kuota YouTube API instance ini hari ini (reset 00:00 Pacific)${proj ? "\n" + proj : ""}">
    <i data-lucide="gauge" class="w-2.5 h-2.5"></i> token ${q.used.toLocaleString("id-ID")}/${q.limit.toLocaleString("id-ID")}</span>`;
}

function dnsPill(d) {
  if (!d) return `<span class="text-[11px] text-slate-600">DNS cek…</span>`;
  if (d.match) return `<span class="px-2 py-0.5 rounded-full border text-[10px] font-medium bg-emerald-500/15 text-emerald-300 border-emerald-500/30" title="${esc(d.domain_ip)}">DNS OK</span>`;
  if (d.resolved) return `<span class="px-2 py-0.5 rounded-full border text-[10px] font-medium bg-amber-500/15 text-amber-300 border-amber-500/30" title="mengarah ke ${esc(d.domain_ip)}, bukan ${esc(d.server_ip)}">DNS salah IP</span>`;
  return `<span class="px-2 py-0.5 rounded-full border text-[10px] font-medium bg-rose-500/15 text-rose-300 border-rose-500/30">DNS belum resolve</span>`;
}

function instCard(r) {
  const st = r.pm2 || {};
  const online = st.status === "online";
  const up = online ? fmtUptime(st.uptime_ms) : "-";
  return `<div class="rounded-2xl border border-white/10 bg-white/5 backdrop-blur p-5 hover:border-white/20 transition-colors">
    <div class="flex items-start justify-between gap-3 flex-wrap">
      <div class="min-w-0">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="font-semibold">${esc(r.name)}</span>
          ${typeBadge(r.instance_type)}
          ${statusPill(st.status)}
        </div>
        <div class="text-[11px] text-slate-500 font-mono mt-1.5">
          ${r.domain ? esc(r.domain) : "tanpa domain"} · port ${r.port} · up ${up} · ${fmtMem(st.memory)}
          ${quotaChip(r)}
        </div>
        <a href="${esc(r.url)}" target="_blank" class="inline-flex items-center gap-1.5 text-xs text-sky-400 hover:text-sky-300 mt-1.5 font-mono break-all">
          ${esc(r.url)} <i data-lucide="external-link" class="w-3 h-3 shrink-0"></i>
        </a>
      </div>
      <div class="flex gap-1 shrink-0">
        ${online
          ? `<button onclick="instAction(${r.id},'stop')" class="p-2 rounded-lg bg-white/5 hover:bg-amber-500/15 text-slate-400 hover:text-amber-300 transition-colors" title="Stop"><i data-lucide="square" class="w-3.5 h-3.5"></i></button>
             <button onclick="instAction(${r.id},'restart')" class="p-2 rounded-lg bg-white/5 hover:bg-sky-500/15 text-slate-400 hover:text-sky-300 transition-colors" title="Restart"><i data-lucide="rotate-cw" class="w-3.5 h-3.5"></i></button>`
          : `<button onclick="instAction(${r.id},'start')" class="p-2 rounded-lg bg-white/5 hover:bg-emerald-500/15 text-slate-400 hover:text-emerald-300 transition-colors" title="Start"><i data-lucide="play" class="w-3.5 h-3.5"></i></button>`}
        <button onclick="openEdit(${r.id})" class="p-2 rounded-lg bg-white/5 hover:bg-white/10 text-slate-400 hover:text-slate-200 transition-colors" title="Edit domain / tipe / kredensial"><i data-lucide="settings-2" class="w-3.5 h-3.5"></i></button>
        <button onclick="showLogs(${r.id},'${esc(r.name)}')" class="p-2 rounded-lg bg-white/5 hover:bg-white/10 text-slate-400 hover:text-slate-200 transition-colors" title="Logs"><i data-lucide="file-text" class="w-3.5 h-3.5"></i></button>
        <button onclick="delInstance(${r.id},'${esc(r.name)}')" class="p-2 rounded-lg bg-white/5 hover:bg-rose-500/15 text-slate-400 hover:text-rose-400 transition-colors" title="Hapus"><i data-lucide="trash-2" class="w-3.5 h-3.5"></i></button>
      </div>
    </div>
    <div class="mt-3.5 pt-3.5 border-t border-white/5 flex flex-wrap items-center gap-2">
      <span data-dns="${r.id}">${r.domain ? dnsPill(null) : '<span class="text-[11px] text-slate-600">via IP:port</span>'}</span>
      ${r.domain ? (r.caddy_ok
        ? '<span class="px-2 py-0.5 rounded-full border text-[10px] font-medium bg-emerald-500/15 text-emerald-300 border-emerald-500/30">SSL auto</span>'
        : `<button onclick="instAction(${r.id},'retry_caddy')" class="px-2 py-0.5 rounded-full border text-[10px] font-medium bg-amber-500/15 text-amber-300 border-amber-500/30 hover:bg-amber-500/25 transition-colors" title="Coba lagi setup domain/SSL">SSL retry</button>`) : ""}
      ${r.redirect_uri ? `<button onclick="copyText('${esc(r.redirect_uri)}','Redirect URI disalin')" class="px-2 py-0.5 rounded-full border text-[10px] font-mono bg-rose-500/10 text-rose-300/90 border-rose-500/20 hover:bg-rose-500/20 transition-colors flex items-center gap-1" title="${esc(r.redirect_uri)} — klik untuk salin (daftarkan di Google Cloud Console)"><i data-lucide="copy" class="w-2.5 h-2.5"></i> redirect URI</button>` : ""}
      <a href="${esc(r.url)}/privacy" target="_blank" class="px-2 py-0.5 rounded-full border text-[10px] bg-white/5 text-slate-400 border-white/10 hover:border-white/25 hover:text-slate-200 transition-colors flex items-center gap-1"><i data-lucide="shield" class="w-2.5 h-2.5"></i> privacy</a>
      <a href="${esc(r.url)}/tos" target="_blank" class="px-2 py-0.5 rounded-full border text-[10px] bg-white/5 text-slate-400 border-white/10 hover:border-white/25 hover:text-slate-200 transition-colors flex items-center gap-1"><i data-lucide="file-text" class="w-2.5 h-2.5"></i> tos</a>
      <button onclick="copyText('${esc(r.url)}','URL disalin')" class="ml-auto px-2 py-0.5 rounded-full border text-[10px] bg-white/5 text-slate-400 border-white/10 hover:border-white/25 transition-colors flex items-center gap-1"><i data-lucide="link" class="w-2.5 h-2.5"></i> salin URL</button>
    </div>
  </div>`;
}

async function loadInstances() {
  let rows;
  try { rows = (await api("/instances")).instances; } catch (e) { return; }
  instCache = rows;
  $("#inst-count").textContent = rows.length;
  $("#empty-msg").classList.toggle("hidden", rows.length > 0);
  $("#instances-body").innerHTML = rows.map(instCard).join("");
  lucide.createIcons();
  rows.forEach(async (r) => {
    if (!r.domain) return;
    const cell = document.querySelector(`[data-dns="${r.id}"]`);
    try {
      const d = await api("/dns-check?domain=" + encodeURIComponent(r.domain));
      if (cell) cell.innerHTML = dnsPill(d);
    } catch (e) {}
  });
}

/* ---------- actions ---------- */
window.instAction = async (id, action) => {
  try {
    const r = await api(`/instances/${id}/action`, { method: "POST", body: JSON.stringify({ action }) });
    if (action === "retry_caddy" && !r.ok) toast("Caddy: " + (r.msg || "gagal"), false);
    else toast("OK");
  } catch (e) { toast(e.message, false); }
  loadInstances();
};

window.showLogs = async (id, name) => {
  $("#logs-title").textContent = "Logs — " + name;
  $("#logs-body").textContent = "memuat…";
  $("#modal-logs").classList.remove("hidden");
  try {
    const d = await api(`/instances/${id}/logs`);
    $("#logs-body").textContent = d.logs || "(kosong)";
  } catch (e) { $("#logs-body").textContent = e.message; }
};

window.delInstance = async (id, name) => {
  if (!confirm(`Hapus instance "${name}"? Proses & site domain dihentikan/dihapus.`)) return;
  const delData = confirm("Hapus juga DATA instance (video, database, pengaturan)?\nOK = hapus data · Cancel = simpan data");
  try {
    await api(`/instances/${id}?delete_data=${delData ? 1 : 0}`, { method: "DELETE" });
    toast("Instance dihapus");
  } catch (e) { toast(e.message, false); }
  loadInstances();
};

/* ---------- edit modal ---------- */
function paintTypeBtns(sel, active) {
  $$(sel).forEach((b) => {
    const on = b.dataset.type === active;
    b.className = (sel === ".type-btn" ? "type-btn " : "etype-btn ") +
      "rounded-lg border px-3 py-2.5 text-left transition-colors " +
      (on ? "border-emerald-500/60 bg-emerald-500/10 text-white" : "border-white/10 bg-slate-900 text-slate-400 hover:border-white/25");
  });
  lucide.createIcons();
}

function syncCreateYt() {
  const isYt = createType === "yt";
  paintTypeBtns(".type-btn", createType);
  $("#create-yt").classList.toggle("hidden", !isYt);
  $("#create-domain").required = isYt;
  $("#create-redir").textContent =
    "https://" + ($("#create-domain").value.trim() || "SUBDOMAIN") + "/api/youtube/oauth/callback";
}

function syncEditYt() {
  paintTypeBtns(".etype-btn", editType);
  $("#edit-yt").classList.toggle("hidden", editType !== "yt");
  $("#edit-redir").textContent =
    "https://" + ($("#edit-domain").value.trim() || "SUBDOMAIN") + "/api/youtube/oauth/callback";
}

$$(".type-btn").forEach((b) => b.addEventListener("click", () => { createType = b.dataset.type; syncCreateYt(); }));
$$(".etype-btn").forEach((b) => b.addEventListener("click", () => { editType = b.dataset.type; syncEditYt(); }));
$("#create-domain").addEventListener("input", syncCreateYt);
$("#edit-domain").addEventListener("input", syncEditYt);

window.openEdit = (id) => {
  const r = instCache.find((x) => x.id === id);
  if (!r) return;
  editId = id;
  editType = r.instance_type || "biasa";
  $("#edit-name").textContent = r.name;
  $("#edit-domain").value = r.domain || "";
  $("#edit-cid").value = r.yt_client_id || "";
  $("#edit-csec").value = "";
  $("#edit-csec").placeholder = r.has_yt_secret
    ? "Client Secret — kosongkan = tetap pakai yang lama"
    : "Client Secret (GOCSPX-…)";
  $("#modal-edit").classList.remove("hidden");
  syncEditYt();
};

$("#btn-close-edit").addEventListener("click", () => $("#modal-edit").classList.add("hidden"));
$("#btn-cancel-edit").addEventListener("click", () => $("#modal-edit").classList.add("hidden"));
$("#modal-edit").addEventListener("click", (e) => { if (e.target === $("#modal-edit")) $("#modal-edit").classList.add("hidden"); });

$("#form-edit").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = instCache.find((x) => x.id === editId);
  if (!r) return;
  const domain = $("#edit-domain").value.trim();
  const payload = { name: r.name, domain, instance_type: editType };
  if (editType === "yt") {
    if (!domain) { toast("Tipe YouTube API wajib subdomain.", false); return; }
    payload.yt_client_id = $("#edit-cid").value.trim();
    const csec = $("#edit-csec").value.trim();
    if (csec) payload.yt_client_secret = csec;
  }
  try {
    await api(`/instances/${editId}`, { method: "PATCH", body: JSON.stringify(payload) });
    $("#modal-edit").classList.add("hidden");
    toast("Tersimpan — instance di-restart dengan konfigurasi baru.");
  } catch (e2) { toast(e2.message, false); }
  loadInstances();
});

/* ---------- forms ---------- */
$("#form-setup").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const r = await api("/setup", { method: "POST", body: JSON.stringify({ username: f.get("username"), password: f.get("password") }) });
    token = r.token; localStorage.setItem("panel_token", token);
    showView("dash");
  } catch (e2) { toast(e2.message, false); }
});

$("#form-login").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    const r = await api("/login", { method: "POST", body: JSON.stringify({ username: f.get("username"), password: f.get("password") }) });
    token = r.token; localStorage.setItem("panel_token", token);
    showView("dash");
  } catch (e2) { toast(e2.message, false); }
});

$("#form-panel-domain").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    await api("/settings", { method: "POST", body: JSON.stringify({ panel_domain: f.get("panel_domain") }) });
    toast("Domain panel disimpan");
  } catch (e2) { toast(e2.message, false); }
});

$("#form-create").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const payload = {
    name: f.get("name"),
    domain: (f.get("domain") || "").trim(),
    instance_type: createType,
  };
  if (createType === "yt") {
    if (!payload.domain) { toast("Instance YouTube API wajib subdomain.", false); return; }
    payload.yt_client_id = (f.get("yt_client_id") || "").trim();
    payload.yt_client_secret = (f.get("yt_client_secret") || "").trim();
    if (!payload.yt_client_id || !payload.yt_client_secret) {
      toast("Client ID & Client Secret wajib diisi untuk YouTube API.", false); return;
    }
  }
  const btn = $("#btn-create");
  btn.disabled = true; btn.innerHTML = '<i data-lucide="loader" class="w-4 h-4 animate-spin"></i> Membuat…';
  try {
    const r = await api("/instances", { method: "POST", body: JSON.stringify(payload) });
    let msg = `Instance ${r.instance.name} dibuat — ${r.instance.url}`;
    if (!r.caddy_ok && r.instance.domain) msg += " ⚠ " + (r.caddy_msg || "Caddy gagal.");
    else if (r.dns && !r.dns.match) msg += " DNS belum mengarah — SSL terbit otomatis setelah DNS benar.";
    toast(msg, r.caddy_ok || !r.instance.domain);
    if (r.instance.redirect_uri) alert("Daftarkan Authorized redirect URI ini di Google Cloud Console → Credentials → OAuth client:\n\n" + r.instance.redirect_uri);
    e.target.reset();
    createType = "biasa"; syncCreateYt();
  } catch (e2) { toast(e2.message, false); }
  btn.disabled = false; btn.innerHTML = '<i data-lucide="rocket" class="w-4 h-4"></i> Buat';
  lucide.createIcons();
  loadInstances();
});

$("#btn-refresh").addEventListener("click", loadInstances);
$("#btn-logout").addEventListener("click", () => {
  token = ""; localStorage.removeItem("panel_token"); showView("login");
});
$("#btn-close-logs").addEventListener("click", () => $("#modal-logs").classList.add("hidden"));
$("#modal-logs").addEventListener("click", (e) => { if (e.target === $("#modal-logs")) $("#modal-logs").classList.add("hidden"); });

/* ---------- boot ---------- */
(async () => {
  syncCreateYt();
  try {
    const s = await api("/setup");
    if (s.needs_setup) return showView("setup");
    if (token) return showView("dash");
    showView("login");
  } catch (e) { showView("login"); }
})();
