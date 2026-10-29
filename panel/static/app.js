/* Streambos Panel — UI logic */
const $ = (s) => document.querySelector(s);
let token = localStorage.getItem("panel_token") || "";
let pollTimer = null;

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
  if (v === "dash") { loadEnv(); loadInstances(); startPoll(); }
  else stopPoll();
  lucide.createIcons();
}

function startPoll() {
  stopPoll();
  pollTimer = setInterval(loadInstances, 5000);
}
function stopPoll() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }

/* ---------- environment ---------- */
async function loadEnv() {
  try {
    const e = await api("/env");
    $("#server-ip").textContent = e.server_ip || "?";
    $("#panel-domain").value = e.panel_domain || "";
    const warn = [];
    if (!e.pm2) warn.push("PM2 belum terpasang — instance tidak bisa dijalankan.");
    if (!e.caddy) warn.push("Caddy belum terpasang — domain/SSL instance tidak aktif. Jalankan deploy.sh di server.");
    if (!e.uvicorn) warn.push(".venv belum ada — jalankan deploy.sh dulu.");
    const box = $("#env-warnings");
    box.classList.toggle("hidden", !warn.length);
    box.innerHTML = warn.map((w) => "• " + w).join("<br>");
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

function statusPill(st) {
  const map = {
    online: ["bg-emerald-500/15 text-emerald-300 border-emerald-500/30", "online"],
    stopped: ["bg-slate-500/15 text-slate-400 border-slate-500/30", "stopped"],
    stopping: ["bg-amber-500/15 text-amber-300 border-amber-500/30", "stopping"],
    errored: ["bg-rose-500/15 text-rose-300 border-rose-500/30", "error"],
  };
  const [cls, label] = map[st] || ["bg-slate-500/15 text-slate-500 border-slate-500/30", st || "—"];
  return `<span class="px-2 py-0.5 rounded-full border text-[11px] font-medium ${cls}">${label}</span>`;
}

function dnsPill(d) {
  if (!d) return `<span class="text-[11px] text-slate-600">cek…</span>`;
  if (d.match) return `<span class="px-2 py-0.5 rounded-full border text-[11px] bg-emerald-500/15 text-emerald-300 border-emerald-500/30" title="${d.domain_ip}">OK</span>`;
  if (d.resolved) return `<span class="px-2 py-0.5 rounded-full border text-[11px] bg-amber-500/15 text-amber-300 border-amber-500/30" title="mengarah ke ${d.domain_ip}, bukan ${d.server_ip}">salah IP</span>`;
  return `<span class="px-2 py-0.5 rounded-full border text-[11px] bg-rose-500/15 text-rose-300 border-rose-500/30">belum resolve</span>`;
}

async function loadInstances() {
  let rows;
  try { rows = (await api("/instances")).instances; } catch (e) { return; }
  const tb = $("#instances-body");
  $("#empty-msg").classList.toggle("hidden", rows.length > 0);
  tb.innerHTML = rows.map((r) => {
    const up = r.pm2 && r.pm2.status === "online" ? fmtUptime(r.pm2.uptime_ms) : "-";
    return `<tr class="border-b border-white/5 hover:bg-white/[0.03]">
      <td class="px-5 py-3">
        <div class="font-medium flex items-center gap-2">
          ${r.name}
          <span class="px-1.5 py-0.5 rounded border text-[10px] font-medium ${r.instance_type === 'yt' ? 'bg-rose-500/15 text-rose-300 border-rose-500/30' : 'bg-slate-500/15 text-slate-400 border-slate-500/30'}">${r.instance_type === 'yt' ? 'YT API' : 'biasa'}</span>
          <a href="${r.url}" target="_blank" class="text-slate-500 hover:text-sky-400" title="Buka ${r.url}"><i data-lucide="external-link" class="w-3.5 h-3.5"></i></a>
        </div>
        <div class="text-[11px] text-slate-500 font-mono">${r.domain || 'IP:port'} · :${r.port} · up ${up} · ${fmtMem(r.pm2 && r.pm2.memory)}</div>
        ${r.redirect_uri ? `<div class="text-[11px] text-slate-500 font-mono mt-0.5" title="Daftarkan sebagai Authorized redirect URI di Google Cloud Console">redirect: <span class="text-rose-300/80 select-all">${r.redirect_uri}</span></div>` : ''}
      </td>
      <td class="px-3 py-3">${statusPill(r.pm2 && r.pm2.status)}</td>
      <td class="px-3 py-3" data-dns="${r.id}">${dnsPill(null)}</td>
      <td class="px-3 py-3">${r.caddy_ok
        ? '<span class="px-2 py-0.5 rounded-full border text-[11px] bg-emerald-500/15 text-emerald-300 border-emerald-500/30">auto</span>'
        : `<button class="px-2 py-0.5 rounded-full border text-[11px] bg-amber-500/15 text-amber-300 border-amber-500/30 hover:bg-amber-500/25" onclick="instAction(${r.id},'retry_caddy')" title="Coba lagi setup domain/SSL">retry</button>`}</td>
      <td class="px-3 py-3">
        <div class="flex justify-end gap-1">
          ${r.pm2 && r.pm2.status === "online"
            ? `<button onclick="instAction(${r.id},'stop')" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-amber-300" title="Stop"><i data-lucide="square" class="w-3.5 h-3.5"></i></button>
               <button onclick="instAction(${r.id},'restart')" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-sky-300" title="Restart"><i data-lucide="rotate-cw" class="w-3.5 h-3.5"></i></button>`
            : `<button onclick="instAction(${r.id},'start')" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-emerald-300" title="Start"><i data-lucide="play" class="w-3.5 h-3.5"></i></button>`}
          <button onclick="editDomain(${r.id},'${r.domain}')" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-sky-300" title="Ganti domain"><i data-lucide="pencil" class="w-3.5 h-3.5"></i></button>
          <button onclick="editYt(${r.id})" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-rose-300" title="Tipe & kredensial YouTube API"><i data-lucide="key-round" class="w-3.5 h-3.5"></i></button>
          <button onclick="showLogs(${r.id},'${r.name}')" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-slate-200" title="Logs"><i data-lucide="file-text" class="w-3.5 h-3.5"></i></button>
          <button onclick="delInstance(${r.id},'${r.name}')" class="p-1.5 rounded-lg hover:bg-white/10 text-slate-400 hover:text-rose-400" title="Hapus"><i data-lucide="trash-2" class="w-3.5 h-3.5"></i></button>
        </div>
      </td>
    </tr>`;
  }).join("");
  lucide.createIcons();
  // DNS check per baris (async, best-effort) — instance tanpa domain dilewati.
  rows.forEach(async (r) => {
    const cell = tb.querySelector(`[data-dns="${r.id}"]`);
    if (!r.domain) { if (cell) cell.innerHTML = '<span class="text-[11px] text-slate-600">via IP</span>'; return; }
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

window.editDomain = async (id, old) => {
  const d = prompt("Domain baru untuk instance ini (kosongkan = akses via IP:port):", old);
  if (!d || d === old) return;
  const row = (await api("/instances")).instances.find((r) => r.id === id);
  try {
    await api(`/instances/${id}`, { method: "PATCH", body: JSON.stringify({ name: row.name, domain: d.trim() }) });
    toast("Domain diganti");
  } catch (e) { toast(e.message, false); }
  loadInstances();
};

window.editYt = async (id) => {
  const row = (await api("/instances")).instances.find((r) => r.id === id);
  if (!row) return;
  const t = prompt("Tipe instance — 'biasa' (stream key) atau 'yt' (YouTube API):", row.instance_type || "biasa");
  if (!t) return;
  const itype = t.trim().toLowerCase();
  if (!["biasa", "yt"].includes(itype)) { toast("Tipe harus 'biasa' atau 'yt'.", false); return; }
  const payload = { name: row.name, domain: row.domain, instance_type: itype };
  if (itype === "yt") {
    const cid = prompt("Client ID (Google Cloud Console):", row.yt_client_id || "");
    if (cid === null) return;
    const csec = prompt("Client Secret" + (row.has_yt_secret ? " — kosongkan = tetap pakai yang lama" : "") + ":", "");
    if (csec === null) return;
    payload.yt_client_id = cid.trim();
    payload.yt_client_secret = csec.trim();
  }
  try {
    await api(`/instances/${id}`, { method: "PATCH", body: JSON.stringify(payload) });
    toast("Tersimpan — instance di-restart dengan konfigurasi baru.");
    if (itype === "yt") alert("Daftarkan Authorized redirect URI ini di Google Cloud Console → Credentials → OAuth client:\n\n" +
      `https://${row.domain}/api/youtube/oauth/callback`);
  } catch (e) { toast(e.message, false); }
  loadInstances();
};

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

/* Tampilkan field kredensial saat tipe = YouTube API + preview Redirect URI. */
function syncCreateYt() {
  const isYt = $("#create-type").value === "yt";
  $("#create-yt").classList.toggle("hidden", !isYt);
  $("#create-domain").required = isYt;
  $("#create-redir").textContent =
    "https://" + ($("#create-domain").value.trim() || "SUBDOMAIN") + "/api/youtube/oauth/callback";
}
$("#create-type").addEventListener("change", syncCreateYt);
$("#create-domain").addEventListener("input", syncCreateYt);

$("#form-create").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const itype = f.get("instance_type") || "biasa";
  const payload = { name: f.get("name"), domain: (f.get("domain") || "").trim(), instance_type: itype };
  if (itype === "yt" && !payload.domain) {
    toast("Instance YouTube API wajib subdomain.", false);
    return;
  }
  if (itype === "yt") {
    payload.yt_client_id = (f.get("yt_client_id") || "").trim();
    payload.yt_client_secret = (f.get("yt_client_secret") || "").trim();
  }
  const btn = $("#btn-create");
  btn.disabled = true; btn.textContent = "Membuat…";
  try {
    const r = await api("/instances", { method: "POST", body: JSON.stringify(payload) });
    let msg = `Instance ${r.instance.name} dibuat di port ${r.instance.port}.`;
    if (!r.caddy_ok) msg += " ⚠ " + (r.caddy_msg || "Caddy gagal.");
    else if (r.dns && !r.dns.match) msg += " DNS belum mengarah ke server — SSL terbit otomatis setelah DNS benar.";
    toast(msg, r.caddy_ok);
    if (itype === "yt") alert("Daftarkan Authorized redirect URI ini di Google Cloud Console → Credentials → OAuth client:\n\n" + r.instance.redirect_uri);
    e.target.reset();
    syncCreateYt();
  } catch (e2) { toast(e2.message, false); }
  btn.disabled = false; btn.textContent = "Buat Instance";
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
  try {
    const s = await api("/setup");
    if (s.needs_setup) return showView("setup");
    if (token) return showView("dash");
    showView("login");
  } catch (e) { showView("login"); }
})();
