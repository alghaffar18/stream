/* Streambos Panel — UI logic */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);
let token = localStorage.getItem("panel_token") || "";
let pollTimer = null;
let editId = null;
let editType = "biasa";
let createType = "biasa";
let instCache = [];
let adoptCache = [];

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
  if (v === "dash") { loadEnv(); loadInstances(); loadSystem(); loadAdoptable(); startPoll(); }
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
    const setBar = (id, pct, warnAt, critAt, base) => {
      const bar = $(id);
      if (!bar) return;
      bar.style.width = Math.min(100, pct) + "%";
      bar.className = pct >= critAt ? "bg-rose-400" : pct >= warnAt ? "bg-amber-400" : base;
    };
    const cpu = $("#sys-cpu");
    cpu.textContent = (s.cpu_percent || 0).toFixed(1);
    setBar("#sys-cpu-bar", s.cpu_percent || 0, 60, 85, "bg-sky-400");
    const mem = $("#sys-mem");
    mem.textContent = (s.mem_percent || 0).toFixed(1);
    setBar("#sys-mem-bar", s.mem_percent || 0, 75, 90, "bg-amber-400");
    $("#sys-mem-gb").textContent = fmtGb(s.mem_used) + "/" + fmtGb(s.mem_total);
    const dk = $("#sys-disk");
    dk.textContent = (s.disk_percent || 0).toFixed(1);
    setBar("#sys-disk-bar", s.disk_percent || 0, 75, 90, "bg-violet-400");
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
  return `<span class="chip ${cls} !font-semibold">${label}</span>`;
}

function typeBadge(t) {
  return t === "yt"
    ? '<span class="chip bg-rose-500/15 text-rose-300 border-rose-500/30"><i data-lucide="youtube" class="w-2.5 h-2.5"></i> YT API</span>'
    : '<span class="chip bg-sky-500/15 text-sky-300 border-sky-500/30"><i data-lucide="key-round" class="w-2.5 h-2.5"></i> BIASA</span>';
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
  return `<span class="chip font-sans ${cls}"
    title="Kuota YouTube API instance ini hari ini (reset 00:00 Pacific)${proj ? "\n" + proj : ""}">
    <i data-lucide="gauge" class="w-2.5 h-2.5"></i> token ${q.used.toLocaleString("id-ID")}/${q.limit.toLocaleString("id-ID")}</span>`;
}

function dnsPill(d) {
  if (!d) return `<span class="text-[11px] text-slate-600">DNS cek…</span>`;
  if (d.match) return `<span class="chip bg-emerald-500/15 text-emerald-300 border-emerald-500/30" title="${esc(d.domain_ip)}">DNS OK</span>`;
  if (d.resolved) return `<span class="chip bg-amber-500/15 text-amber-300 border-amber-500/30" title="mengarah ke ${esc(d.domain_ip)}, bukan ${esc(d.server_ip)}">DNS salah IP</span>`;
  return `<span class="chip bg-rose-500/15 text-rose-300 border-rose-500/30">DNS belum resolve</span>`;
}

function instCard(r) {
  const st = r.pm2 || {};
  const online = st.status === "online";
  const up = online ? fmtUptime(st.uptime_ms) : "-";
  return `<div class="card card-lift p-5 fade-in">
    <div class="flex items-start gap-3.5">
      <div class="mt-1.5 shrink-0 ${online ? "text-emerald-400" : "text-slate-600"}" title="${esc(st.status || "offline")}">
        <span class="block w-2.5 h-2.5 rounded-full bg-current ${online ? "dot-pulse" : ""}"></span>
      </div>
      <div class="flex-1 min-w-0">
        <div class="flex items-center gap-2 flex-wrap">
          <span class="font-semibold tracking-tight">${esc(r.name)}</span>
          ${typeBadge(r.instance_type)}
          ${statusPill(st.status)}
        </div>
        <div class="text-[11px] text-slate-500 font-mono mt-1.5 flex items-center gap-x-1.5 gap-y-1 flex-wrap">
          <span>${r.domain ? esc(r.domain) : "tanpa domain"}</span>
          <span class="text-slate-700">·</span><span>port ${r.port}</span>
          <span class="text-slate-700">·</span><span>up ${up}</span>
          <span class="text-slate-700">·</span><span>${fmtMem(st.memory)}</span>
          ${quotaChip(r)}
        </div>
        <a href="${esc(r.url)}" target="_blank" class="inline-flex items-center gap-1 text-xs text-sky-400/90 hover:text-sky-300 mt-2 font-mono break-all transition-colors">
          ${esc(r.url)} <i data-lucide="external-link" class="w-3 h-3 shrink-0"></i>
        </a>
      </div>
      <div class="flex gap-1 shrink-0">
        ${online
          ? `<button onclick="instAction(${r.id},'stop')" class="icon-btn warn" title="Stop"><i data-lucide="square" class="w-3.5 h-3.5"></i></button>
             <button onclick="instAction(${r.id},'restart')" class="icon-btn info" title="Restart"><i data-lucide="rotate-cw" class="w-3.5 h-3.5"></i></button>`
          : `<button onclick="instAction(${r.id},'start')" class="icon-btn ok" title="Start"><i data-lucide="play" class="w-3.5 h-3.5"></i></button>`}
        <button onclick="openEdit(${r.id})" class="icon-btn" title="Edit domain / tipe / kredensial"><i data-lucide="settings-2" class="w-3.5 h-3.5"></i></button>
        <button onclick="showLogs(${r.id},'${esc(r.name)}')" class="icon-btn" title="Logs"><i data-lucide="file-text" class="w-3.5 h-3.5"></i></button>
        <button onclick="delInstance(${r.id},'${esc(r.name)}')" class="icon-btn danger" title="Hapus"><i data-lucide="trash-2" class="w-3.5 h-3.5"></i></button>
      </div>
    </div>
    <div class="mt-4 pt-3.5 border-t border-white/5 flex flex-wrap items-center gap-1.5">
      <span data-dns="${r.id}">${r.domain ? dnsPill(null) : '<span class="text-[11px] text-slate-600">via IP:port</span>'}</span>
      ${r.domain ? (r.caddy_ok
        ? '<span class="chip bg-emerald-500/15 text-emerald-300 border-emerald-500/30"><i data-lucide="lock" class="w-2.5 h-2.5"></i> SSL auto</span>'
        : `<button onclick="instAction(${r.id},'retry_caddy')" class="chip bg-amber-500/15 text-amber-300 border-amber-500/30 hover:bg-amber-500/25" title="Coba lagi setup domain/SSL">SSL retry</button>`) : ""}
      ${r.redirect_uri ? `<button onclick="copyText('${esc(r.redirect_uri)}','Redirect URI disalin')" class="chip !font-mono bg-rose-500/10 text-rose-300/90 border-rose-500/20 hover:bg-rose-500/20" title="${esc(r.redirect_uri)} — klik untuk salin (daftarkan di Google Cloud Console)"><i data-lucide="copy" class="w-2.5 h-2.5"></i> redirect URI</button>` : ""}
      <a href="${esc(r.url)}/privacy" target="_blank" class="chip bg-white/5 text-slate-400 border-white/10 hover:border-white/25 hover:text-slate-200"><i data-lucide="shield" class="w-2.5 h-2.5"></i> privacy</a>
      <a href="${esc(r.url)}/tos" target="_blank" class="chip bg-white/5 text-slate-400 border-white/10 hover:border-white/25 hover:text-slate-200"><i data-lucide="file-text" class="w-2.5 h-2.5"></i> tos</a>
      <button onclick="copyText('${esc(r.url)}','URL disalin')" class="chip ml-auto bg-white/5 text-slate-400 border-white/10 hover:border-white/25 hover:text-slate-200"><i data-lucide="link" class="w-2.5 h-2.5"></i> salin URL</button>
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

/* ---------- adopsi ---------- */
async function loadAdoptable() {
  try {
    adoptCache = (await api("/adoptable")).processes || [];
  } catch (e) { return; }
  $("#btn-adopt").classList.toggle("hidden", !adoptCache.length);
  $("#adopt-count").textContent = adoptCache.length || "";
}

window.openAdopt = () => {
  $("#adopt-body").innerHTML = adoptCache.map((p, i) => `
    <div class="rounded-xl border border-white/10 bg-white/[.03] p-4 space-y-3">
      <div class="flex items-center gap-2 flex-wrap">
        <span class="chip bg-emerald-500/15 text-emerald-300 border-emerald-500/30"><span class="w-1.5 h-1.5 rounded-full bg-emerald-400 dot-pulse"></span> online</span>
        <span class="font-mono text-xs text-slate-300">${esc(p.pm2_name)}</span>
        <span class="text-[11px] text-slate-500 font-mono">port ${p.port || "?"}</span>
        ${p.yt_enabled ? '<span class="chip bg-rose-500/15 text-rose-300 border-rose-500/30"><i data-lucide="youtube" class="w-2.5 h-2.5"></i> YT API</span>' : '<span class="chip bg-sky-500/15 text-sky-300 border-sky-500/30">BIASA</span>'}
      </div>
      <div class="text-[11px] text-slate-500 font-mono break-all">data: ${esc(p.data_dir)}</div>
      <div class="grid sm:grid-cols-[1fr_1fr_auto] gap-2">
        <input id="adopt-name-${i}" value="${esc(p.suggested_name)}" placeholder="nama instance" class="input !py-2 text-sm" />
        <input id="adopt-domain-${i}" placeholder="domain (opsional)" class="input !py-2 text-sm" />
        <button onclick="doAdopt(${i})" class="btn-primary btn-emerald !py-2 px-4 text-sm flex items-center gap-1.5"><i data-lucide="package-open" class="w-3.5 h-3.5"></i> Adopsi</button>
      </div>
    </div>`).join("");
  $("#modal-adopt").classList.remove("hidden");
  lucide.createIcons();
};

window.doAdopt = async (i) => {
  const p = adoptCache[i];
  const name = $(`#adopt-name-${i}`).value.trim();
  const domain = $(`#adopt-domain-${i}`).value.trim();
  if (!name) { toast("Nama instance wajib diisi.", false); return; }
  if (!confirm(`Adopsi "${p.pm2_name}" sebagai instance "${name}"?\n\nProses di-restart sebentar — stream yang sedang live terputus beberapa detik.`)) return;
  try {
    const r = await api("/adopt", { method: "POST", body: JSON.stringify({ pm2_name: p.pm2_name, name, domain }) });
    toast(`"${r.instance.name}" diadopsi — ${r.instance.url}`);
  } catch (e) { toast(e.message, false); }
  loadAdoptable().then(() => { if (!adoptCache.length) $("#modal-adopt").classList.add("hidden"); else openAdopt(); });
  loadInstances();
};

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
      "rounded-xl border px-4 py-3 text-left transition-all " +
      (on ? "border-emerald-500/50 bg-emerald-500/10 text-white shadow-[0_0_0_1px_rgba(16,185,129,.25)]"
          : "border-white/10 bg-slate-900/60 text-slate-400 hover:border-white/25 hover:text-slate-300");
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

$("#btn-refresh").addEventListener("click", () => { loadInstances(); loadAdoptable(); });
$("#btn-adopt").addEventListener("click", openAdopt);
$("#btn-close-adopt").addEventListener("click", () => $("#modal-adopt").classList.add("hidden"));
$("#modal-adopt").addEventListener("click", (e) => { if (e.target === $("#modal-adopt")) $("#modal-adopt").classList.add("hidden"); });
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
