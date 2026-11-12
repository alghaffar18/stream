/* Streambos SPA — vanilla JS */
'use strict';

const API_BASE = '/api';

const state = {
  token: localStorage.getItem('streambos_token') || null,
  user: null,
  videos: [],
  streams: [],
  playlists: [],
  registered: false,
  pollTimer: null,
  uploadQueueActive: false,
  pendingRename: new Set(JSON.parse(localStorage.getItem('streambos_pending_rename') || '[]')),
  health: null,
  youtube: null,
  ytUploads: [],
  ytUploadQuota: {},
  search: { streams: '', playlists: '', videos: '' },
  mediaTab: 'video',
};

/* Cocokkan teks pencarian (case-insensitive, substring) terhadap beberapa field sekaligus. */
function matchSearch(term, ...fields) {
  if (!term) return true;
  const q = term.trim().toLowerCase();
  if (!q) return true;
  return fields.some((f) => (f || '').toString().toLowerCase().includes(q));
}

/* ----------------------------------------------------------------- helpers */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const icons = () => window.lucide && window.lucide.createIcons();

/* Set innerHTML hanya bila berubah -> mencegah kedip/"selalu refresh" saat polling. */
function setHTML(el, html) {
  if (!el) return false;
  if (el.__html === html) return false;
  el.__html = html;
  el.innerHTML = html;
  return true;
}

function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#039;');
}

function fmtBytes(n) {
  n = Number(n || 0);
  if (n < 1024) return n + ' B';
  const u = ['KB', 'MB', 'GB', 'TB'];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return n.toFixed(1) + ' ' + u[i];
}

function fmtDuration(sec) {
  sec = Math.floor(Number(sec || 0));
  if (!sec) return '—';
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const pad = (x) => String(x).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

function fmtCountdown(stopAt) {
  const remaining = Math.ceil((new Date(stopAt).getTime() - Date.now()) / 1000);
  return remaining > 0 ? `${Math.ceil(remaining / 60).toLocaleString('id-ID')} mnt` : 'Selesai';
}

function localDateTime(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString('id-ID', {
      day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  } catch { return iso; }
}

function toLocalInputValue(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const local = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return local.toISOString().slice(0, 16);
}

function isoFromLocal(val) {
  if (!val) return null;
  const d = new Date(val);
  return isNaN(d) ? null : d.toISOString();
}

function savePendingRename() {
  localStorage.setItem('streambos_pending_rename', JSON.stringify([...state.pendingRename]));
}

/* ----------------------------------------------------------------- toast */
function toast(message, type = 'info', timeout = 3800) {
  const root = $('#toast-root');
  const colors = {
    info: 'border-brand-500/40 text-brand-200',
    success: 'border-emerald-500/40 text-emerald-200',
    error: 'border-rose-500/40 text-rose-200',
    warn: 'border-amber-500/40 text-amber-200',
  };
  const iconMap = { info: 'info', success: 'check-circle-2', error: 'alert-circle', warn: 'alert-triangle' };
  const el = document.createElement('div');
  el.className = `glass rounded-xl border ${colors[type] || colors.info} px-4 py-3 shadow-lg flex items-start gap-2.5 animate-pop`;
  el.innerHTML = `<i data-lucide="${iconMap[type] || 'info'}" class="w-4 h-4 mt-0.5 shrink-0"></i>
    <span class="text-sm leading-snug">${escapeHtml(message)}</span>`;
  root.appendChild(el);
  icons();
  setTimeout(() => {
    el.style.transition = 'opacity .3s, transform .3s';
    el.style.opacity = '0';
    el.style.transform = 'translateX(20px)';
    setTimeout(() => el.remove(), 320);
  }, timeout);
}

async function copyText(txt) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(txt);
    return;
  }
  const ta = document.createElement('textarea');
  ta.value = txt;
  ta.style.cssText = 'position:fixed;opacity:0';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  document.execCommand('copy');
  ta.remove();
}

/* ----------------------------------------------------------------- api */
async function api(path, opts = {}) {
  const { method = 'GET', body = null, headers = {} } = opts;
  const h = { ...headers };
  let payload = body;
  if (body && !(body instanceof FormData)) {
    h['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  if (state.token) h['Authorization'] = 'Bearer ' + state.token;
  const res = await fetch(API_BASE + path, { method, headers: h, body: payload });
  if (res.status === 401 && state.token) {
    handleLogout(true);
    throw new Error('Sesi berakhir. Silakan masuk lagi.');
  }
  let data = null;
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) { try { data = await res.json(); } catch { /* ignore */ } }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || ('Terjadi kesalahan (HTTP ' + res.status + ')');
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return data;
}

function uploadVideoFile(file, onProgress, path = '/videos/upload') {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', API_BASE + path);
    if (state.token) xhr.setRequestHeader('Authorization', 'Bearer ' + state.token);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(Math.round((e.loaded / e.total) * 100)); };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error((data && data.detail) || ('Gagal upload (HTTP ' + xhr.status + ')')));
    };
    xhr.onerror = () => reject(new Error('Gagal mengunggah (masalah jaringan).'));
    const fd = new FormData();
    fd.append('file', file);
    xhr.send(fd);
  });
}

/* Unduh file media asli via URL bertoken — browser tak bisa set header Bearer
   pada unduhan langsung, jadi JWT dikirim sebagai query param (?token=). */
function downloadMedia(v) {
  if (!v || !state.token) return;
  const a = document.createElement('a');
  a.href = `${API_BASE}/videos/${v.id}/download?token=${encodeURIComponent(state.token)}`;
  a.download = v.display_name || 'media';
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast('Mengunduh ' + (v.display_name || 'media') + '…', 'info');
}

/* ----------------------------------------------------------------- modal */
function openModal(html, { size = 'max-w-lg' } = {}) {
  const root = $('#modal-root');
  root.innerHTML = `
    <div class="absolute inset-0 bg-slate-950/70 backdrop-blur-sm" data-close="1"></div>
    <div class="relative min-h-full flex items-center justify-center p-3 sm:p-4">
      <div class="w-full ${size} glass rounded-2xl shadow-2xl animate-pop max-h-[92vh] overflow-y-auto">${html}</div>
    </div>`;
  root.classList.remove('hidden');
  document.body.style.overflow = 'hidden';
  icons();
  root.querySelectorAll('[data-close]').forEach((el) => el.addEventListener('click', closeModal));
}

function closeModal() {
  const root = $('#modal-root');
  root.classList.add('hidden');
  root.innerHTML = '';
  document.body.style.overflow = '';
}

document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });

function modalHeader(title, subtitle) {
  return `<div class="flex items-start justify-between p-5 border-b border-white/5">
      <div>
        <h3 class="text-base font-semibold">${escapeHtml(title)}</h3>
        ${subtitle ? `<p class="text-xs text-slate-400 mt-0.5">${escapeHtml(subtitle)}</p>` : ''}
      </div>
      <button class="btn-icon" data-close="1"><i data-lucide="x" class="w-4 h-4"></i></button>
    </div>`;
}

function confirmModal(title, message, onConfirm, { danger = true, confirmText = 'Hapus', checkLabel = '', checkHint = '', checkDefault = false } = {}) {
  openModal(`${modalHeader(title)}
    <div class="p-5">
      <p class="text-sm text-slate-300">${escapeHtml(message)}</p>
      ${checkLabel ? `<label class="flex items-start gap-2 mt-4 text-sm text-slate-300 select-none cursor-pointer"><input id="confirm-check" type="checkbox" class="w-4 h-4 mt-0.5 accent-rose-500" ${checkDefault ? 'checked' : ''}> <span>${escapeHtml(checkLabel)}${checkHint ? `<span class="block text-xs text-slate-500 mt-0.5">${escapeHtml(checkHint)}</span>` : ''}</span></label>` : ''}
      <div class="flex justify-end gap-2 mt-6">
        <button class="btn-ghost" data-close="1">Batal</button>
        <button id="confirm-ok" class="${danger ? 'btn-danger' : 'btn-primary'}">${escapeHtml(confirmText)}</button>
      </div>
    </div>`, { size: 'max-w-md' });
  $('#confirm-ok').addEventListener('click', async () => {
    $('#confirm-ok').disabled = true;
    const chk = checkLabel ? $('#confirm-check').checked : undefined;
    try { await onConfirm(chk); closeModal(); }
    catch (e) { toast(e.message, 'error'); $('#confirm-ok').disabled = false; }
  });
}

/* Stream 'stopped'/'idle' yang masih menyimpan jadwal (schedule_type+start_at/
daily_time) — tombol Mulai menawarkan mengaktifkan jadwal kembali, bukan langsung
siaran. PATCH body kosong memicu backend menyusun ulang penjadwalan. */
function hasPendingSchedule(s) {
  if (!s) return false;
  if (s.schedule_type === 'daily' && s.daily_time) return true;
  return s.schedule_type === 'scheduled' && s.start_at
    && new Date(s.start_at) > new Date();
}

function startChoiceModal(stream, id) {
  const when = stream.schedule_type === 'daily'
    ? `tiap hari ${hhmmUtcToLocal(stream.daily_time)}`
    : localDateTime(stream.start_at);
  openModal(`${modalHeader('Stream Terjadwal')}
    <div class="p-5">
      <p class="text-sm text-slate-300">"${escapeHtml(stream.title)}" punya jadwal mulai <b>${escapeHtml(when)}</b>.</p>
      <div class="flex flex-col gap-2 mt-6">
        <button id="sc-arm" class="btn-primary justify-center"><i data-lucide="calendar-clock" class="w-4 h-4"></i> Aktifkan Jadwal</button>
        <button id="sc-now" class="btn-ghost justify-center"><i data-lucide="play" class="w-4 h-4"></i> Mulai Sekarang Saja</button>
        <button class="btn-ghost justify-center" data-close="1">Batal</button>
      </div>
    </div>`, { size: 'max-w-md' });
  $('#sc-arm').addEventListener('click', async () => {
    $('#sc-arm').disabled = true;
    try {
      await api(`/streams/${id}`, { method: 'PATCH', body: {} });
      toast('Jadwal diaktifkan.', 'success');
      state.ytBroadcasts = {};
      closeModal();
      refreshData();
    } catch (e) { toast(e.message, 'error'); $('#sc-arm').disabled = false; }
  });
  $('#sc-now').addEventListener('click', async () => {
    $('#sc-now').disabled = true;
    try {
      await api(`/streams/${id}/start`, { method: 'POST' });
      toast('Stream dimulai.', 'success');
      state.ytBroadcasts = null;
      closeModal();
      refreshData();
    } catch (e) { toast(e.message, 'error'); $('#sc-now').disabled = false; }
  });
}

/* ----------------------------------------------------------------- auth */
async function initAuth() {
  try {
    const st = await api('/auth/status');
    state.registered = st.registered;
  } catch { state.registered = false; }

  if (state.token) {
    try {
      state.user = await api('/auth/me');
      return showApp();
    } catch { state.token = null; localStorage.removeItem('streambos_token'); }
  }
  showAuth();
}

function showAuth() {
  $('#app-view').classList.add('hidden');
  $('#auth-view').classList.remove('hidden');
  const isRegister = !state.registered;
  $('#auth-title').textContent = isRegister ? 'Buat Akun' : 'Masuk';
  $('#auth-badge').textContent = isRegister ? 'Registrasi (sekali saja)' : 'Akun tunggal';
  $('.btn-label', $('#auth-submit')).textContent = isRegister ? 'Daftar & Masuk' : 'Masuk';
  $('#auth-hint').innerHTML = isRegister
    ? 'Aplikasi ini hanya mengizinkan <b>1 akun</b>. Tanpa email — cukup username & password.'
    : 'Masukkan kredensial Anda untuk melanjutkan.';
  $('#auth-error').classList.add('hidden');
  icons();
}

async function onAuthSubmit(e) {
  e.preventDefault();
  const username = $('#auth-username').value.trim();
  const password = $('#auth-password').value;
  const errEl = $('#auth-error');
  errEl.classList.add('hidden');
  const btn = $('#auth-submit');
  btn.disabled = true;
  try {
    const path = state.registered ? '/auth/login' : '/auth/register';
    const data = await api(path, { method: 'POST', body: { username, password } });
    state.token = data.access_token;
    state.user = data.user;
    state.registered = true;
    localStorage.setItem('streambos_token', state.token);
    toast('Berhasil masuk. Selamat datang, ' + data.user.username + '!', 'success');
    showApp();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove('hidden');
  } finally {
    btn.disabled = false;
  }
}

function handleLogout(silent = false) {
  state.token = null;
  state.user = null;
  localStorage.removeItem('streambos_token');
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = null;
  showAuth();
  if (!silent) toast('Anda telah keluar.', 'info');
}

/* ----------------------------------------------------------------- app */
async function showApp() {
  $('#auth-view').classList.add('hidden');
  $('#app-view').classList.remove('hidden');
  $('#nav-username').textContent = state.user ? state.user.username : '';
  renderHealthPill();
  handleYtReturn();
  await refreshData();
  startPolling();
  icons();
}

function startPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(refreshData, 4000);
}

async function refreshData() {
  try {
    const [videos, streams, playlists, stat, yt, ups] = await Promise.all([
      api('/videos'), api('/streams'),
      api('/playlists').catch(() => []),
      api('/stats').catch(() => null),
      api('/youtube/status').catch(() => null),
      api('/youtube/uploads').catch(() => null),
    ]);
    state.videos = videos || [];
    state.streams = streams || [];
    state.playlists = playlists || [];
    state.youtube = yt;
    if (yt && yt.enabled) {
      api('/youtube/uploads').then((u) => {
        state.ytUploads = (u && u.items) || [];
        state.ytUploadQuota = (u && u.quota) || {};
        renderYtUploads();
      }).catch(() => {});
    } else {
      state.ytUploads = [];
      state.ytUploadQuota = {};
    }
    state.ytUploads = (ups && ups.items) || [];
    state.ytUploadQuota = (ups && ups.quota) || {};
    renderYouTubePill();
    // Hangatkan cache daftar siaran (per channel) agar dropdown instan.
    if (yt && yt.connected && !(state.ytBroadcasts && Object.keys(state.ytBroadcasts).length)) {
      const first = (yt.accounts || [])[0];
      if (first) api(`/youtube/broadcasts?account_id=${first.id}`)
        .then((b) => { (state.ytBroadcasts = state.ytBroadcasts || {})[first.id] = b; })
        .catch(() => {});
    }
    if (stat) updateNetPill(stat);
    renderStats();
    renderStreams();
    renderPlaylists();
    renderVideos();
    renderRenderTab();
    checkPendingRenames();
  } catch (e) {
    // diam-diam saat polling; tampilkan hanya jika aksi pengguna
  }
}

function updateNetPill(stat) {
  const up = $('#net-up');
  if (up && typeof stat.upload_mbps === 'number') up.textContent = stat.upload_mbps.toFixed(1);

  const cpu = $('#cpu-val');
  if (cpu && typeof stat.cpu_percent === 'number') {
    cpu.textContent = stat.cpu_percent.toFixed(1);
    const pill = $('#cpu-pill');
    if (pill) {
      pill.classList.toggle('text-rose-300', stat.cpu_percent >= 85);
      pill.classList.toggle('text-amber-300', stat.cpu_percent >= 60 && stat.cpu_percent < 85);
    }
    if (typeof stat.cpu_cores === 'number') {
      pill && pill.setAttribute('title', `Penggunaan CPU server (${stat.cpu_cores} core)`);
    }
  }

  const mem = $('#mem-val');
  if (mem && typeof stat.mem_percent === 'number') {
    mem.textContent = stat.mem_percent.toFixed(1);
    const pill = $('#mem-pill');
    if (pill) {
      pill.classList.toggle('text-rose-300', stat.mem_percent >= 90);
      pill.classList.toggle('text-amber-300', stat.mem_percent >= 75 && stat.mem_percent < 90);
      if (typeof stat.mem_used === 'number' && typeof stat.mem_total === 'number') {
        pill.setAttribute('title', `Penggunaan RAM server (${fmtBytes(stat.mem_used)} / ${fmtBytes(stat.mem_total)})`);
      }
    }
  }

  const dUsed = $('#disk-used');
  const dTotal = $('#disk-total');
  if (dUsed && typeof stat.disk_used === 'number') dUsed.textContent = fmtBytes(stat.disk_used);
  if (dTotal && typeof stat.disk_total === 'number') dTotal.textContent = fmtBytes(stat.disk_total);
  if (typeof stat.disk_percent === 'number') {
    const pill = $('#disk-pill');
    if (pill) {
      pill.classList.toggle('text-rose-300', stat.disk_percent >= 90);
      pill.classList.toggle('text-amber-300', stat.disk_percent >= 75 && stat.disk_percent < 90);
      pill.setAttribute('title', `Penggunaan storage server (${stat.disk_percent.toFixed(1)}% terpakai)`);
    }
  }

  const qv = $('#quota-val');
  if (qv && typeof stat.yt_quota_used === 'number') {
    qv.textContent = stat.yt_quota_used.toLocaleString('id-ID');
    const qt = $('#quota-total');
    if (qt && typeof stat.yt_quota_limit === 'number') qt.textContent = stat.yt_quota_limit.toLocaleString('id-ID');
    const pill = $('#quota-pill');
    if (pill && typeof stat.yt_quota_percent === 'number') {
      pill.classList.toggle('text-rose-300', stat.yt_quota_percent >= 90 || !!stat.yt_quota_blocked);
      pill.classList.toggle('text-amber-300', !stat.yt_quota_blocked && stat.yt_quota_percent >= 70 && stat.yt_quota_percent < 90);
      pill.setAttribute('title', stat.yt_quota_blocked
        ? 'Kuota YouTube API HARIAN HABIS — semua call API dihentikan sampai reset 00:00 Pacific'
        : `Kuota YouTube API hari ini: ${stat.yt_quota_used.toLocaleString('id-ID')} / ${(stat.yt_quota_limit || 0).toLocaleString('id-ID')} unit (${stat.yt_quota_percent.toFixed(1)}%) — reset 00:00 Pacific`);
    }
  }
}

async function renderHealthPill() {
  try {
    state.health = await api('/health');
  } catch { state.health = null; }
}

/* ----------------------------------------------------------------- youtube */
/* Jam "HH:MM" disimpan di server sebagai UTC; konversi ke/dari waktu lokal browser. */
function hhmmLocalToUtc(hhmm) {
  const [h, m] = (hhmm || '00:00').split(':').map(Number);
  const d = new Date();
  d.setHours(h, m, 0, 0);
  return `${String(d.getUTCHours()).padStart(2, '0')}:${String(d.getUTCMinutes()).padStart(2, '0')}`;
}

function hhmmUtcToLocal(hhmm) {
  const [h, m] = (hhmm || '00:00').split(':').map(Number);
  const d = new Date();
  d.setUTCHours(h, m, 0, 0);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function ytApiEnabled() {
  // Instance "biasa" -> /youtube/status mengembalikan enabled:false.
  return !state.youtube || state.youtube.enabled !== false;
}

function renderYouTubePill() {
  const pill = $('#btn-youtube');
  const label = $('#yt-label');
  if (!pill || !label) return;
  const yt = state.youtube;
  if (!ytApiEnabled()) {
    pill.classList.add('hidden');
    const qp = $('#quota-pill');
    if (qp) qp.classList.add('hidden');
    return;
  }
  const accounts = (yt && yt.accounts) || [];
  const on = accounts.length > 0;
  label.textContent = on
    ? (accounts.length > 1 ? `${accounts.length} channel` : (accounts[0].channel_title || 'Terhubung'))
    : 'YouTube';
  pill.classList.toggle('border-emerald-500/40', on);
  pill.classList.toggle('text-emerald-300', on);
  pill.title = on
    ? `YouTube terhubung: ${accounts.map((a) => a.channel_title || a.channel_id).join(', ')}`
    : 'Hubungkan akun YouTube (live otomatis & penonton)';
}

/* Toast hasil redirect OAuth (?yt=connected / ?yt=error&msg=...). */
function handleYtReturn() {
  const qp = new URLSearchParams(location.search);
  const yt = qp.get('yt');
  if (!yt) return;
  if (yt === 'connected') toast('Akun YouTube berhasil terhubung.', 'success');
  else toast(`Koneksi YouTube gagal: ${qp.get('msg') || 'unknown'}.`, 'error', 6000);
  history.replaceState({}, '', '/');
}

async function openYouTubeModal() {
  let yt = state.youtube || {};
  try { yt = await api('/youtube/status'); state.youtube = yt; renderYouTubePill(); } catch { /* tampilkan state terakhir */ }
  const accounts = yt.accounts || [];
  const connected = accounts.length > 0;
  const acctCard = (a) => `<div class="flex items-center gap-3 rounded-xl border border-emerald-500/25 bg-emerald-500/10 px-3 py-2.5">
      ${a.channel_thumbnail
        ? `<img src="${escapeHtml(a.channel_thumbnail)}" class="w-9 h-9 rounded-full" alt="">`
        : '<div class="w-9 h-9 rounded-full bg-rose-500/20 grid place-items-center shrink-0"><i data-lucide="youtube" class="w-4 h-4 text-rose-400"></i></div>'}
      <div class="min-w-0 flex-1">
        <p class="text-sm font-semibold text-emerald-200 line-clamp-1">${escapeHtml(a.channel_title || 'Channel')}</p>
        <p class="text-[11px] text-emerald-300/70">Terhubung${a.connected_at ? ` · ${localDateTime(a.connected_at)}` : ''}</p>
      </div>
      <button type="button" class="btn-icon yt-disc shrink-0" data-id="${a.id}" title="Putuskan channel ini"><i data-lucide="unlink" class="w-4 h-4"></i></button>
    </div>`;
  const statusCard = connected
    ? `<div class="space-y-2">${accounts.map(acctCard).join('')}</div>`
    : `<div class="rounded-xl border border-white/10 bg-white/5 px-3 py-2.5 text-xs text-slate-400">
        <i data-lucide="info" class="w-3.5 h-3.5 inline mr-1"></i>
        Belum terhubung. Isi OAuth Client ID/Secret dari
        <b>Google Cloud Console → Credentials → OAuth client ID (Web)</b>, aktifkan
        <b>YouTube Data API v3</b>, lalu daftarkan Redirect URI di bawah.
      </div>`;

  openModal(`${modalHeader('Akun YouTube', 'Login via Google OAuth untuk live otomatis & statistik penonton.')}
    <div class="p-5 space-y-4">
      ${statusCard}

      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Redirect URI (daftarkan di Google Cloud Console)</label>
        <div class="flex items-center gap-2">
          <code id="yt-redir" class="input font-mono text-[11px] flex-1 truncate">${escapeHtml(yt.redirect_uri || '')}</code>
          <button type="button" id="yt-copy" class="btn-icon shrink-0" title="Salin"><i data-lucide="copy" class="w-4 h-4"></i></button>
        </div>
      </div>

      ${yt.env_credentials ? '<p class="text-[11px] text-emerald-300/80"><i data-lucide="check" class="w-3 h-3 inline"></i> Client ID/Secret diambil dari environment server.</p>' : `
      <div class="grid grid-cols-1 gap-3">
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5">OAuth Client ID</label>
          <input id="yt-client-id" class="input font-mono text-xs" placeholder="xxxx.apps.googleusercontent.com" value="${escapeHtml(yt.client_id || '')}" />
        </div>
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5">OAuth Client Secret</label>
          <input id="yt-client-secret" type="password" class="input font-mono text-xs" placeholder="${yt.has_client_secret ? 'Tersimpan — isi hanya untuk mengganti' : 'GOCSPX-…'}" />
        </div>
      </div>`}

      <details class="text-sm">
        <summary class="cursor-pointer text-slate-400 hover:text-slate-200 text-xs">Domain publik & halaman legal (untuk verifikasi OAuth)</summary>
        <div class="mt-2 space-y-3">
          <input id="yt-public-url" class="input text-xs" placeholder="https://domain-anda.com" value="${escapeHtml(yt.public_url || '')}" />
          <div class="grid grid-cols-2 gap-2">
            <input id="yt-app-name" class="input text-xs" placeholder="Nama aplikasi" value="${escapeHtml(yt.app_name || 'Streambos')}" />
            <input id="yt-contact-email" class="input text-xs" placeholder="Email kontak" value="${escapeHtml(yt.contact_email || '')}" />
          </div>
          <p class="text-[11px] text-slate-500">Halaman otomatis tersedia di <a href="/privacy" target="_blank" class="text-brand-300 hover:underline">/privacy</a> &amp; <a href="/tos" target="_blank" class="text-brand-300 hover:underline">/tos</a>.</p>
        </div>
      </details>

      <div class="flex flex-wrap justify-end gap-2 pt-1">
        <button id="yt-save" class="btn-ghost"><i data-lucide="save" class="w-4 h-4"></i> Simpan</button>
        <button id="yt-connect" class="btn-primary" ${yt.configured ? '' : 'disabled'}><i data-lucide="youtube" class="w-4 h-4"></i> ${connected ? 'Tambah channel' : 'Hubungkan'}</button>
      </div>
    </div>`, { size: 'max-w-md' });

  $('#yt-copy').addEventListener('click', async () => {
    try { await copyText($('#yt-redir').textContent.trim()); toast('Redirect URI disalin.', 'success'); }
    catch { toast('Salin manual: ' + $('#yt-redir').textContent.trim(), 'info'); }
  });

  $('#yt-save').addEventListener('click', async (e) => {
    e.currentTarget.disabled = true;
    try {
      const cid = $('#yt-client-id');
      const csec = $('#yt-client-secret');
      if (cid || csec) {
        const client_id = (cid ? cid.value.trim() : '') || (yt.client_id || '');
        const client_secret = (csec ? csec.value.trim() : '') || (yt.has_client_secret ? null : '');
        if (!client_id || client_secret === '') {
          toast('Isi Client ID & Client Secret.', 'warn');
          e.currentTarget.disabled = false;
          return;
        }
        if (client_secret) {
          yt = await api('/youtube/config', { method: 'POST', body: { client_id, client_secret } });
        } else if (client_id !== yt.client_id) {
          yt = await api('/youtube/config', { method: 'POST', body: { client_id, client_secret: '' } });
        }
      }
      yt = await api('/youtube/domain', { method: 'POST', body: {
        public_url: $('#yt-public-url').value.trim(),
        app_name: $('#yt-app-name').value.trim() || 'Streambos',
        contact_email: $('#yt-contact-email').value.trim(),
      } });
      state.youtube = yt;
      renderYouTubePill();
      toast('Pengaturan YouTube disimpan.', 'success');
      openYouTubeModal();  // render ulang status (configured bisa berubah)
    } catch (err) {
      toast(err.message, 'error');
      e.currentTarget.disabled = false;
    }
  });

  const connectBtn = $('#yt-connect');
  if (connectBtn) connectBtn.addEventListener('click', async () => {
    connectBtn.disabled = true;
    try {
      const r = await api('/youtube/auth-url');
      window.location.href = r.url;
    } catch (err) {
      toast(err.message, 'error');
      connectBtn.disabled = false;
    }
  });

  // Putuskan per-channel.
  $$('.yt-disc').forEach((b) => b.addEventListener('click', () => {
    const id = b.dataset.id;
    confirmModal('Putuskan channel', 'Cabut koneksi channel ini? Stream yang memakainya tidak bisa live otomatis lagi.', async () => {
      state.youtube = await api(`/youtube/disconnect?account_id=${id}`, { method: 'POST' });
      renderYouTubePill();
      toast('Channel diputuskan.', 'info');
      openYouTubeModal();
    }, { confirmText: 'Putuskan' });
  }));
}

/* ----------------------------------------------------------------- stats */
function renderStats() {
  const liveCount = state.streams.filter((s) => s.live || s.reconnecting).length;
  const scheduled = state.streams.filter((s) => s.status === 'scheduled').length;
  const readyVideos = state.videos.filter((v) => v.status === 'ready' && v.renamed).length;
  const cards = [
    { label: 'Stream LIVE', value: liveCount, icon: 'radio', color: 'text-emerald-400', ring: 'bg-emerald-500/10' },
    { label: 'Terjadwal', value: scheduled, icon: 'calendar-clock', color: 'text-sky-400', ring: 'bg-sky-500/10' },
    { label: 'Total Stream', value: state.streams.length, icon: 'signal', color: 'text-brand-400', ring: 'bg-brand-500/10' },
    { label: 'Video Siap', value: `${readyVideos}/${state.videos.length}`, icon: 'film', color: 'text-violet-400', ring: 'bg-violet-500/10' },
  ];
  const html = cards.map((c) => `
    <div class="card p-4 flex items-center gap-3">
      <div class="h-11 w-11 rounded-xl ${c.ring} grid place-items-center ${c.color}">
        <i data-lucide="${c.icon}" class="w-5 h-5"></i>
      </div>
      <div>
        <p class="text-2xl font-extrabold leading-none">${c.value}</p>
        <p class="text-xs text-slate-400 mt-1">${c.label}</p>
      </div>
    </div>`).join('');
  if (setHTML($('#stats'), html)) icons();
}

/* ----------------------------------------------------------------- streams */
function streamStatusMeta(s) {
  if (s.live) return { label: 'LIVE', cls: 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/25', dot: true };
  if (s.reconnecting) return { label: 'Menyambung ulang…', cls: 'bg-amber-500/15 text-amber-300 border border-amber-500/25', spin: true };
  if (s.status === 'scheduled') return { label: 'Terjadwal', cls: 'bg-sky-500/15 text-sky-300 border border-sky-500/25', icon: 'calendar-clock' };
  if (s.status === 'completed') return { label: 'Selesai', cls: 'bg-violet-500/15 text-violet-300 border border-violet-500/25', icon: 'check' };
  if (s.status === 'error') return { label: 'Error', cls: 'bg-rose-500/15 text-rose-300 border border-rose-500/25', icon: 'alert-circle' };
  if (s.status === 'stopped') return { label: 'Berhenti', cls: 'bg-slate-500/15 text-slate-300 border border-white/10', icon: 'square' };
  return { label: 'Siap', cls: 'bg-slate-500/15 text-slate-300 border border-white/10', icon: 'circle' };
}

function scheduleText(s) {
  const startPart = (s.schedule_type === 'daily' && s.daily_time)
    ? `Tiap hari ${hhmmUtcToLocal(s.daily_time)}`
    : (s.schedule_type === 'scheduled' && s.start_at)
      ? `Mulai ${localDateTime(s.start_at)}`
      : 'Mulai langsung';
  let durPart = s.duration_minutes ? `Durasi ${s.duration_minutes} mnt` : '24/7';
  if (s.duration_minutes && s.extend_count) durPart += ` (+${s.extend_count}j)`;
  return `${startPart} · ${durPart}`;
}

function renderStreams() {
  const grid = $('#streams-grid');
  const empty = $('#streams-empty');
  const q = state.search.streams;
  const list = state.streams.filter((s) => matchSearch(q, s.title, s.video_name, s.stream_key_masked, s.status, s.source_type === 'playlist' ? s.playlist_name : ''));
  $('#stream-count').textContent = state.streams.length
    ? (q ? `(${list.length}/${state.streams.length})` : `(${state.streams.length})`) : '';
  empty.classList.toggle('hidden', list.length > 0);
  if (empty && !list.length) {
    setHTML(empty, state.streams.length
      ? '<i data-lucide="search-x" class="w-10 h-10 text-slate-600"></i><p class="font-medium text-slate-300">Tidak ditemukan</p><p class="text-sm text-slate-500">Tidak ada stream yang cocok dengan pencarian.</p>'
      : '<i data-lucide="radio" class="w-10 h-10 text-slate-600"></i><p class="font-medium text-slate-300">Belum ada stream</p><p class="text-sm text-slate-500">Buat stream baru dengan memilih video &amp; memasukkan stream key YouTube.</p>');
    icons();
  }
  const html = list.map(renderStreamCard).join('');
  if (setHTML(grid, html)) icons();
}

function renderStreamCard(s) {
  const st = streamStatusMeta(s);
  const active = s.live || s.reconnecting || s.status === 'scheduled';
  const isPlaylist = s.source_type === 'playlist';
  const dot = st.dot ? '<span class="live-dot"></span>' : (st.spin ? '<i data-lucide="loader-2" class="w-3 h-3 spin"></i>' : (st.icon ? `<i data-lucide="${st.icon}" class="w-3 h-3"></i>` : ''));
  const warnCompat = (!s.video_copy_compatible && s.video_ready && !isPlaylist)
    ? `<div class="flex items-start gap-1.5 text-[11px] text-amber-300/90 bg-amber-500/10 border border-amber-500/20 rounded-lg px-2 py-1.5 mt-2">
         <i data-lucide="alert-triangle" class="w-3.5 h-3.5 mt-0.5 shrink-0"></i>
         <span>Video bukan H.264/AAC — re-stream tanpa re-encode mungkin gagal.</span></div>` : '';
  // Sel ke-3: status loop (angka penonton tidak lagi dipoll — hemat kuota API).
  const thirdCell = `<div class="rounded-lg bg-white/5 py-2">
        <p class="text-[10px] text-slate-500 uppercase tracking-wide">Loop</p>
        <p class="text-sm font-semibold mt-0.5">${s.loop ? 'Ya' : 'Tidak'}</p>
      </div>`;
  const countdown = s.live && s.stop_at ? fmtCountdown(s.stop_at) : (s.duration_minutes ? '—' : '24/7');

  const sourceBadge = [
    isPlaylist ? '<span class="badge bg-brand-500/15 text-brand-300 shrink-0"><i data-lucide="list-music" class="w-3 h-3"></i> Playlist</span>' : '',
    s.yt_auto ? '<span class="badge bg-rose-500/15 text-rose-300 shrink-0" title="Siaran YouTube dibuat & di-LIVE-kan otomatis via API"><i data-lucide="youtube" class="w-3 h-3"></i> YT Auto</span>' : '',
    (s.schedule_type === 'daily' && s.daily_time) ? `<span class="badge bg-sky-500/15 text-sky-300 shrink-0" title="Jalan otomatis setiap hari"><i data-lucide="calendar-days" class="w-3 h-3"></i> Harian ${escapeHtml(hhmmUtcToLocal(s.daily_time))}</span>` : '',
  ].filter(Boolean).join('');
  const watchLink = (s.watch_url && !s.yt_auto)
    ? `<a href="${escapeHtml(s.watch_url)}" target="_blank" rel="noopener" class="flex items-center gap-1.5 text-rose-300 hover:text-rose-200"><i data-lucide="external-link" class="w-3.5 h-3.5"></i> Tonton di YouTube</a>`
    : '';

  return `
  <div class="card p-4 flex flex-col">
    <div class="flex items-start justify-between gap-2">
      <div class="min-w-0">
        <h3 class="font-semibold line-clamp-1" title="${escapeHtml(s.title)}">${escapeHtml(s.title)}</h3>
        <p class="text-xs text-slate-400 line-clamp-1 mt-0.5"><i data-lucide="${isPlaylist ? 'list-music' : 'film'}" class="w-3 h-3 inline"></i> ${escapeHtml(s.video_name || 'Sumber tidak ada')}</p>
      </div>
      <span class="badge ${st.cls} shrink-0">${dot} ${escapeHtml(st.label)}</span>
    </div>

    ${(sourceBadge || (s.error && (s.live || s.reconnecting || s.status === 'error' || s.status === 'running'))) ? `<div class="flex flex-wrap items-center gap-1.5 mt-2">${sourceBadge}${s.error && (s.live || s.reconnecting || s.status === 'error' || s.status === 'running') ? `<span class="text-[11px] text-rose-300/90 flex items-start gap-1 w-full"><i data-lucide="alert-circle" class="w-3.5 h-3.5 mt-px shrink-0"></i> ${escapeHtml(s.error)}</span>` : ''}</div>` : ''}

    <div class="grid grid-cols-2 gap-2 mt-3 text-center">
      <div class="rounded-lg bg-white/5 py-2">
        <p class="text-[10px] text-slate-500 uppercase tracking-wide">Sisa waktu</p>
        <p class="text-sm font-semibold mt-0.5">${countdown}</p>
      </div>
      ${thirdCell}
    </div>

    <div class="mt-3 space-y-1.5 text-xs text-slate-400">
      <p class="flex items-center gap-1.5"><i data-lucide="calendar-clock" class="w-3.5 h-3.5 text-slate-500"></i> ${escapeHtml(scheduleText(s))}</p>
      <p class="flex items-center gap-1.5"><i data-lucide="key-round" class="w-3.5 h-3.5 text-slate-500"></i> <span class="font-mono">${escapeHtml(s.stream_key_masked)}</span></p>
      ${watchLink}
    </div>
    ${warnCompat}

    <div class="flex items-center gap-2 mt-4 pt-3 border-t border-white/5">
      ${active
        ? `<button class="btn-danger flex-1 justify-center" data-action="stream-stop" data-id="${s.id}"><i data-lucide="square" class="w-4 h-4"></i> Stop</button>`
        : `<button class="btn-primary flex-1 justify-center" data-action="stream-start" data-id="${s.id}"><i data-lucide="play" class="w-4 h-4"></i> Mulai</button>`}
      ${(s.duration_minutes && ytApiEnabled()) ? `<button class="btn-icon ${s.auto_extend ? 'bg-brand-500/15 text-brand-300' : ''}" title="${s.auto_extend ? 'Auto-extend +1 jam AKTIF — klik untuk matikan' : 'Nyalakan auto-extend +1 jam — siaran lanjut otomatis bila masih ada penonton saat durasi habis'}" data-action="stream-extend" data-id="${s.id}"><i data-lucide="clock-plus" class="w-4 h-4"></i></button>` : ''}
      ${s.duration_minutes ? `<button class="btn-icon" title="Hilangkan durasi → jadikan 24/7" data-action="stream-make247" data-id="${s.id}"><i data-lucide="infinity" class="w-4 h-4"></i></button>` : ''}
      <button class="btn-icon" title="Edit" data-action="stream-edit" data-id="${s.id}" ${(s.live || s.reconnecting) ? 'disabled' : ''}><i data-lucide="pencil" class="w-4 h-4"></i></button>
      <button class="btn-icon" title="Hapus" data-action="stream-delete" data-id="${s.id}"><i data-lucide="trash-2" class="w-4 h-4"></i></button>
    </div>
  </div>`;
}

/* ----------------------------------------------------------------- playlists */
function renderPlaylists() {
  const grid = $('#playlists-grid');
  const empty = $('#playlists-empty');
  if (!grid) return;
  const q = state.search.playlists;
  const list = state.playlists.filter((p) => matchSearch(
    q, p.name, ...(p.items || []).map((it) => it.display_name),
  ));
  $('#playlist-count').textContent = state.playlists.length
    ? (q ? `(${list.length}/${state.playlists.length})` : `(${state.playlists.length})`) : '';
  empty.classList.toggle('hidden', list.length > 0);
  if (empty && !list.length) {
    setHTML(empty, state.playlists.length
      ? '<i data-lucide="search-x" class="w-10 h-10 text-slate-600"></i><p class="font-medium text-slate-300">Tidak ditemukan</p><p class="text-sm text-slate-500">Tidak ada playlist yang cocok dengan pencarian.</p>'
      : '<i data-lucide="list-music" class="w-10 h-10 text-slate-600"></i><p class="font-medium text-slate-300">Belum ada playlist</p><p class="text-sm text-slate-500">Gabungkan beberapa video (visual) + MP3 (musik) menjadi satu sumber siaran.</p>');
    icons();
  }
  const html = list.map(renderPlaylistCard).join('');
  if (setHTML(grid, html)) icons();
}

function renderPlaylistCard(p) {
  const preview = p.items.slice(0, 4).map((it) => `
    <span class="inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded bg-white/5 ${it.missing ? 'text-rose-300' : 'text-slate-300'}">
      <i data-lucide="${it.media_type === 'audio' ? 'music' : 'film'}" class="w-3 h-3"></i>${escapeHtml((it.display_name || '').slice(0, 18))}
    </span>`).join('');
  const more = p.items.length > 4 ? `<span class="text-[11px] text-slate-500">+${p.items.length - 4} lagi</span>` : '';
  const modeBadge = p.ready
    ? (p.stream_mode === 'copy'
        ? `<span class="badge bg-emerald-500/15 text-emerald-300 shrink-0" title="Tanpa re-encode — CPU rendah, kualitas asli"><i data-lucide="feather" class="w-3 h-3"></i> Ringan</span>`
        : `<span class="badge bg-sky-500/15 text-sky-300 shrink-0" title="${escapeHtml(p.stream_mode_hint || 'Encode ulang')}"><i data-lucide="cpu" class="w-3 h-3"></i> Encode</span>`)
    : '';
  return `
  <div class="card p-4 flex flex-col">
    <div class="flex items-start justify-between gap-2">
      <div class="min-w-0">
        <h3 class="font-semibold line-clamp-1" title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</h3>
        <p class="text-xs text-slate-400 mt-0.5">${p.video_count} video · ${p.audio_count} musik · ${fmtDuration(p.total_duration)}</p>
      </div>
      <div class="flex flex-col items-end gap-1 shrink-0">
        ${p.ready ? '<span class="badge bg-emerald-500/15 text-emerald-300"><i data-lucide="check" class="w-3 h-3"></i> Siap</span>'
                  : '<span class="badge bg-amber-500/15 text-amber-300"><i data-lucide="alert-triangle" class="w-3 h-3"></i> Kosong</span>'}
        ${modeBadge}
      </div>
    </div>
    <div class="flex flex-wrap gap-1.5 mt-3 min-h-[24px]">${preview || '<span class="text-[11px] text-slate-500">Belum ada media.</span>'} ${more}</div>
    <div class="flex items-center gap-2 mt-4 pt-3 border-t border-white/5">
      <button class="btn-primary flex-1 justify-center text-xs" data-action="playlist-stream" data-id="${p.id}" ${p.ready ? '' : 'disabled'}><i data-lucide="signal" class="w-3.5 h-3.5"></i> Streamkan</button>
      <button class="btn-icon" title="Kelola" data-action="playlist-edit" data-id="${p.id}"><i data-lucide="settings-2" class="w-4 h-4"></i></button>
      <button class="btn-icon" title="Hapus" data-action="playlist-delete" data-id="${p.id}"><i data-lucide="trash-2" class="w-4 h-4"></i></button>
    </div>
  </div>`;
}

/* ----------------------------------------------------------------- videos */
function videoStatusOverlay(v) {
  if (v.status === 'ready') return '';
  const map = {
    uploading: { t: 'Mengunggah…', i: 'loader-2', spin: true },
    processing: { t: 'Memproses…', i: 'loader-2', spin: true },
    downloading: { t: 'Mengunduh dari Drive…', i: 'loader-2', spin: true },
    error: { t: 'Gagal', i: 'alert-circle', spin: false },
  };
  const m = map[v.status] || { t: v.status, i: 'loader-2', spin: true };
  const color = v.status === 'error' ? 'text-rose-300' : 'text-brand-200';
  const pct = Math.max(0, Math.min(100, v.progress || 0));
  const progressBar = (v.status === 'downloading' || (v.status === 'processing' && pct > 0))
    ? `<div class="mt-2 w-36 mx-auto">
         <div class="h-1.5 rounded-full bg-white/15 overflow-hidden">
           <div class="h-full bg-gradient-to-r from-brand-500 to-violet-500 transition-all" style="width:${pct}%"></div>
         </div>
         <p class="text-[10px] mt-1 text-slate-200 font-medium">${pct}%</p>
       </div>`
    : '';
  return `<div class="absolute inset-0 bg-slate-950/70 grid place-items-center text-center px-2">
      <div class="${color}">
        <i data-lucide="${m.i}" class="w-6 h-6 mx-auto ${m.spin ? 'spin' : ''}"></i>
        <p class="text-[11px] mt-1.5">${escapeHtml(m.t)}</p>
        ${progressBar}
      </div>
    </div>`;
}

function renderVideos() {
  const q = state.search.videos;
  const matched = state.videos.filter((v) => matchSearch(q, v.display_name, v.original_name, v.ext, v.media_type, v.status));
  const videos = matched.filter((v) => (v.media_type || 'video') !== 'audio');
  const audios = matched.filter((v) => (v.media_type || 'video') === 'audio');

  _renderMediaPanel({
    items: videos,
    gridId: 'videos-grid',
    emptyId: 'videos-empty',
    countId: 'video-count',
    emptyIcon: 'film',
    emptyTitle: 'Belum ada video',
    emptySubtitle: 'Upload video (MP4) atau ambil dari Google Drive untuk mulai streaming.',
  });
  _renderMediaPanel({
    items: audios,
    gridId: 'audios-grid',
    emptyId: 'audios-empty',
    countId: 'audio-count',
    emptyIcon: 'music',
    emptyTitle: 'Belum ada musik',
    emptySubtitle: 'Upload musik (MP3) atau ambil dari Google Drive untuk dimasukkan ke playlist.',
  });
}

function _renderMediaPanel({ items, gridId, emptyId, countId, emptyIcon, emptyTitle, emptySubtitle }) {
  const grid = $(`#${gridId}`);
  const empty = $(`#${emptyId}`);
  const q = state.search.videos;
  if (!grid || !empty) return;
  const countEl = $(`#${countId}`);
  if (countEl) countEl.textContent = items.length ? `(${items.length})` : '';
  empty.classList.toggle('hidden', items.length > 0);
  if (items.length === 0) {
    setHTML(empty, q
      ? '<i data-lucide="search-x" class="w-10 h-10 text-slate-600"></i><p class="font-medium text-slate-300">Tidak ditemukan</p><p class="text-sm text-slate-500">Tidak ada media yang cocok dengan pencarian.</p>'
      : `<i data-lucide="${emptyIcon}" class="w-10 h-10 text-slate-600"></i><p class="font-medium text-slate-300">${escapeHtml(emptyTitle)}</p><p class="text-sm text-slate-500">${escapeHtml(emptySubtitle)}</p>`);
    icons();
  }
  const html = items.map(renderVideoCard).join('');
  if (setHTML(grid, html)) icons();
}

function renderVideoCard(v) {
  const ready = v.status === 'ready';
  const isAudio = v.media_type === 'audio';
  const thumb = (ready && v.has_thumbnail && !isAudio)
    ? `<img src="${API_BASE}/videos/${v.id}/thumbnail" class="w-full h-full object-cover" alt="" loading="lazy" />`
    : (isAudio
        ? `<div class="w-full h-full grid place-items-center text-brand-300 bg-gradient-to-br from-brand-500/15 to-violet-500/15"><i data-lucide="music" class="w-8 h-8"></i></div>`
        : `<div class="w-full h-full grid place-items-center text-slate-600"><i data-lucide="film" class="w-8 h-8"></i></div>`);
  const sourceBadge = v.source === 'gdrive'
    ? '<span class="badge bg-sky-500/15 text-sky-300"><i data-lucide="hard-drive" class="w-3 h-3"></i> Drive</span>'
    : (v.source === 'render'
        ? '<span class="badge bg-fuchsia-500/15 text-fuchsia-300"><i data-lucide="clapperboard" class="w-3 h-3"></i> Render</span>'
        : '<span class="badge bg-white/10 text-slate-300"><i data-lucide="upload" class="w-3 h-3"></i> Upload</span>');
  const noAudioBadge = !isAudio && !(v.audio_codec || '')
    ? '<span class="badge bg-rose-500/15 text-rose-300" title="Tidak ada trek audio — hanya bisa dipakai lewat playlist"><i data-lucide="volume-x" class="w-3 h-3"></i> Tanpa audio</span>'
    : '';
  const typeBadge = isAudio
    ? '<span class="badge bg-violet-500/15 text-violet-300"><i data-lucide="music" class="w-3 h-3"></i> Musik</span>'
    : '<span class="badge bg-white/10 text-slate-300"><i data-lucide="film" class="w-3 h-3"></i> Video</span>';
  const needRename = ready && !v.renamed;
  const renameBadge = needRename
    ? '<span class="badge bg-amber-500/15 text-amber-300 border border-amber-500/25"><i data-lucide="alert-triangle" class="w-3 h-3"></i> Ganti nama</span>'
    : '';
  const meta = ready
    ? (isAudio
        ? `${fmtDuration(v.duration)} · ${escapeHtml(v.audio_codec || 'audio')} · ${fmtBytes(v.size)}`
        : `${fmtDuration(v.duration)} · ${v.width && v.height ? v.width + '×' + v.height : '—'} · ${fmtBytes(v.size)}`)
    : (v.error ? escapeHtml(v.error) : 'Menunggu proses…');
  const codecOk = v.copy_compatible;
  const codecChip = (ready && !isAudio) ? `<span class="badge ${codecOk ? 'bg-emerald-500/15 text-emerald-300' : 'bg-amber-500/15 text-amber-300'}" title="Codec video/audio">
      <i data-lucide="${codecOk ? 'badge-check' : 'alert-triangle'}" class="w-3 h-3"></i> ${escapeHtml((v.video_codec || '?') + '/' + (v.audio_codec || '?'))}</span>` : '';
  const usedList = [
    ...(v.used_streams || []).map((t) => 'Stream \u2018' + t + '\u2019'),
    ...(v.used_playlists || []).map((t) => 'Playlist \u2018' + t + '\u2019'),
  ];
  const useBadge = usedList.length
    ? `<span class="badge bg-sky-500/15 text-sky-300" title="Sudah dipakai oleh: ${escapeHtml(usedList.join(' \u00b7 '))}"><i data-lucide="link" class="w-3 h-3"></i> Dipakai</span>`
    : '';
  // Audio & video tanpa trek audio tidak bisa jadi stream tunggal — hanya lewat playlist.
  const noAudio = !isAudio && !(v.audio_codec || '');
  const primaryAction = needRename
    ? `<button class="btn-soft flex-1 justify-center text-xs" data-action="video-rename" data-id="${v.id}"><i data-lucide="pencil" class="w-3.5 h-3.5"></i> Ganti Nama</button>`
    : (isAudio || noAudio
        ? `<button class="btn-soft flex-1 justify-center text-xs" data-action="video-addplaylist" data-id="${v.id}" ${ready ? '' : 'disabled'}><i data-lucide="list-plus" class="w-3.5 h-3.5"></i> Ke Playlist</button>`
        : `<button class="btn-soft flex-1 justify-center text-xs" data-action="video-stream" data-id="${v.id}" ${ready ? '' : 'disabled'}><i data-lucide="signal" class="w-3.5 h-3.5"></i> Stream</button>`);

  return `
  <div class="card overflow-hidden flex flex-col">
    <div class="relative aspect-video bg-slate-900">
      ${thumb}
      ${videoStatusOverlay(v)}
      <div class="absolute top-2 left-2 flex gap-1.5">${typeBadge}${noAudioBadge}</div>
      <div class="absolute top-2 right-2 flex gap-1.5">${needRename ? renameBadge : sourceBadge}</div>
      ${ready && v.duration ? `<span class="absolute bottom-2 right-2 text-[10px] bg-black/60 px-1.5 py-0.5 rounded">${fmtDuration(v.duration)}</span>` : ''}
    </div>
    <div class="p-3 flex flex-col flex-1">
      <p class="font-medium text-sm line-clamp-1" title="${escapeHtml(v.display_name)}">${escapeHtml(v.display_name)}</p>
      <p class="text-[11px] text-slate-500 mt-1 line-clamp-1">${meta}</p>
      <div class="flex flex-wrap gap-1.5 mt-2">${codecChip}${useBadge}</div>
      <div class="flex items-center gap-1.5 mt-3 pt-2 border-t border-white/5">
        ${primaryAction}
        ${!needRename && ready ? `<button class="btn-icon" title="Ganti nama" data-action="video-rename" data-id="${v.id}"><i data-lucide="pencil" class="w-4 h-4"></i></button>` : ''}
        ${ready ? `<button class="btn-icon" title="Ganti isi file (nama & pemakaian tetap)" data-action="video-replace" data-id="${v.id}"><i data-lucide="refresh-cw" class="w-4 h-4"></i></button>` : ''}
        ${ready ? `<button class="btn-icon" title="Putar" data-action="video-play" data-id="${v.id}"><i data-lucide="play" class="w-4 h-4"></i></button>` : ''}
        ${ready && !isAudio && ytApiEnabled() ? `<button class="btn-icon text-rose-400" title="Upload ke YouTube" data-action="video-ytupload" data-id="${v.id}"><i data-lucide="youtube" class="w-4 h-4"></i></button>` : ''}
        ${ready && !isAudio && ytApiEnabled() ? `<button class="btn-icon" title="Upload ke YouTube" data-action="video-ytupload" data-id="${v.id}"><i data-lucide="youtube" class="w-4 h-4"></i></button>` : ''}
        ${ready ? `<button class="btn-icon" title="Download" data-action="video-download" data-id="${v.id}"><i data-lucide="download" class="w-4 h-4"></i></button>` : ''}
        <button class="btn-icon" title="Hapus" data-action="video-delete" data-id="${v.id}"><i data-lucide="trash-2" class="w-4 h-4"></i></button>
      </div>
    </div>
  </div>`;
}

/* ----------------------------------------------------------------- render tab */
/* Isi <select> dari daftar media — pilihan user dipertahankan antar-polling
   dan opsi hanya ditulis ulang bila himpunan id berubah (anti kedip). */
function _fillSelect(sel, items, placeholder) {
  if (!sel) return;
  const cur = sel.value;
  const sig = items.map((i) => i.id).join(',');
  if (sel.__sig !== sig) {
    sel.__sig = sig;
    sel.innerHTML = `<option value="">${escapeHtml(placeholder)}</option>` +
      items.map((i) => `<option value="${i.id}">${escapeHtml(i.display_name)} · ${fmtDuration(i.duration)}</option>`).join('');
  }
  if (cur && items.some((i) => String(i.id) === cur)) sel.value = cur;
}

function updateRenderEstimate() {
  const el = $('#render-est');
  if (!el) return;
  const v = state.videos.find((x) => String(x.id) === ($('#render-video') || {}).value);
  const a = state.videos.find((x) => String(x.id) === ($('#render-audio') || {}).value);
  const mult = Math.max(1, parseInt(($('#render-mult') || {}).value || '1', 10) || 1);
  if (!v || !a) {
    el.innerHTML = '<i data-lucide="info" class="w-3.5 h-3.5 shrink-0"></i> Pilih video &amp; musik untuk melihat estimasi hasil.';
  } else {
    const total = (a.duration || 0) * mult;
    const est = v.duration ? (v.size / v.duration) * total : 0;
    const loops = Math.ceil(total / (v.duration || 1));
    el.innerHTML = `<i data-lucide="info" class="w-3.5 h-3.5 shrink-0"></i> Hasil: <b class="text-slate-200 mx-0.5">${fmtDuration(total)}</b> · ~${fmtBytes(est)} · video diulang ${loops.toLocaleString('id-ID')}×`;
  }
  icons();
}

function renderRenderTab() {
  const vids = state.videos.filter((v) => (v.media_type || 'video') !== 'audio' && v.status === 'ready');
  const auds = state.videos.filter((v) => (v.media_type || 'video') === 'audio' && v.status === 'ready');
  _fillSelect($('#render-video'), vids, 'Pilih video…');
  _fillSelect($('#render-audio'), auds, 'Pilih musik…');
  updateRenderEstimate();
  const renders = state.videos.filter((v) => v.source === 'render');
  const countEl = $('#render-count');
  if (countEl) countEl.textContent = renders.length ? `(${renders.length})` : '';
  const grid = $('#renders-grid');
  const empty = $('#renders-empty');
  if (empty) empty.classList.toggle('hidden', renders.length > 0);
  if (grid && setHTML(grid, renders.map(renderVideoCard).join(''))) icons();
  renderYtUploads();
}

function renderYtUploads() {
  const list = $('#yuploads-list');
  if (!list) return;
  const items = state.ytUploads || [];
  const countEl = $('#yupload-count');
  if (countEl) countEl.textContent = items.length ? `(${items.length})` : '';
  const empty = $('#yuploads-empty');
  if (empty) empty.classList.toggle('hidden', items.length > 0);
  const stMap = {
    queued: { t: 'Mengantre', cls: 'bg-white/10 text-slate-300' },
    uploading: { t: 'Mengupload', cls: 'bg-brand-500/15 text-brand-300' },
    done: { t: 'Selesai', cls: 'bg-emerald-500/15 text-emerald-300' },
    error: { t: 'Gagal', cls: 'bg-rose-500/15 text-rose-300' },
    cancelled: { t: 'Dibatalkan', cls: 'bg-white/10 text-slate-400' },
  };
  const html = items.map((u) => {
    const st = stMap[u.status] || { t: u.status, cls: 'bg-white/10' };
    const active = u.status === 'queued' || u.status === 'uploading';
    const pct = Math.max(0, Math.min(100, u.progress || 0));
    return `<div class="glass rounded-xl p-4 flex items-center gap-4">
      <div class="w-10 h-10 rounded-xl bg-rose-500/15 grid place-items-center shrink-0"><i data-lucide="youtube" class="w-5 h-5 text-rose-400"></i></div>
      <div class="flex-1 min-w-0">
        <div class="flex items-center gap-2 flex-wrap">
          <p class="font-medium text-sm line-clamp-1">${escapeHtml(u.title)}</p>
          <span class="badge ${st.cls}">${st.t}</span>
          ${u.watch_url ? `<a href="${escapeHtml(u.watch_url)}" target="_blank" rel="noopener" class="text-rose-300 hover:text-rose-200 text-xs flex items-center gap-1"><i data-lucide="external-link" class="w-3 h-3"></i>Tonton</a>` : ''}
        </div>
        <p class="text-[11px] text-slate-500 mt-0.5 line-clamp-1">${escapeHtml(u.video_name)} → ${escapeHtml(u.channel_title || 'channel')} · ${escapeHtml(u.privacy)}${u.error ? ' · <span class="text-rose-300">' + escapeHtml(u.error) + '</span>' : ''}</p>
        ${active ? `<div class="h-1.5 rounded-full bg-white/10 overflow-hidden mt-2"><div class="h-full bg-gradient-to-r from-rose-500 to-brand-500 transition-all" style="width:${pct}%"></div></div>` : ''}
      </div>
      ${active ? `<span class="text-xs font-semibold text-slate-300 tabular-nums shrink-0">${pct}%</span>` : ''}
      <button class="btn-icon shrink-0" title="${active ? 'Batalkan' : 'Hapus riwayat'}" data-action="ytupload-del" data-id="${u.id}"><i data-lucide="${active ? 'x-circle' : 'trash-2'}" class="w-4 h-4"></i></button>
    </div>`;
  }).join('');
  if (setHTML(list, html)) icons();
}

function openYtUploadModal(v) {
  if (!v) return;
  const accts = (state.youtube && state.youtube.accounts) || [];
  if (!accts.length) { toast('Hubungkan akun YouTube dulu (ikon YouTube di atas).', 'warn'); return; }
  const title = (v.display_name || '').replace(/\.[^.]+$/, '');
  openModal(`${modalHeader('Upload ke YouTube', v.display_name)}
    <form id="ytup-form" class="p-5 space-y-4">
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Channel tujuan</label>
        <select id="ytup-acct" class="input">${accts.map((a) => `<option value="${a.id}">${escapeHtml(a.channel_title || 'Channel ' + a.id)}</option>`).join('')}</select>
        <p id="ytup-quota" class="text-[11px] text-slate-500 mt-1.5"></p>
      </div>
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Judul</label>
        <input id="ytup-title" class="input" maxlength="100" required value="${escapeHtml(title)}" />
      </div>
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Deskripsi</label>
        <textarea id="ytup-desc" class="input" rows="3" maxlength="5000" placeholder="Opsional"></textarea>
      </div>
      <div class="grid grid-cols-2 gap-4">
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5">Privasi</label>
          <select id="ytup-privacy" class="input">
            <option value="unlisted">Unlisted</option>
            <option value="public">Public</option>
            <option value="private">Private</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5">Tags <span class="text-slate-600 font-normal">(pisah koma)</span></label>
          <input id="ytup-tags" class="input" placeholder="musik, santai" maxlength="500" />
        </div>
      </div>
      <div class="text-[11px] text-slate-400 bg-white/5 rounded-lg p-2.5 flex gap-2">
        <i data-lucide="info" class="w-4 h-4 shrink-0 mt-0.5"></i>
        <span>Biaya <b>1.600 unit kuota</b> project akun tsb per video. File besar diupload bertahap — terputus akan dilanjutkan otomatis.</span>
      </div>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn-ghost" data-close="1">Batal</button>
        <button type="submit" class="btn-primary"><i data-lucide="youtube" class="w-4 h-4"></i> Upload</button>
      </div>
    </form>`, { size: 'max-w-md' });
  const updQuota = () => {
    const sel = $('#ytup-acct');
    const q = (state.ytUploadQuota || {})[sel.value];
    $('#ytup-quota').textContent = q
      ? `Kuota project ${q.client_tail} hari ini: ${q.used.toLocaleString('id-ID')} / ${(q.limit || 0).toLocaleString('id-ID')} unit${q.blocked ? ' — HABIS, reset 00:00 Pacific' : ''}`
      : '';
  };
  $('#ytup-acct').addEventListener('change', updQuota);
  updQuota();
  $('#ytup-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const body = {
      video_id: v.id,
      account_id: parseInt($('#ytup-acct').value, 10),
      title: $('#ytup-title').value.trim(),
      description: $('#ytup-desc').value.trim(),
      privacy: $('#ytup-privacy').value,
      tags: $('#ytup-tags').value.trim(),
    };
    try {
      await api('/youtube/uploads', { method: 'POST', body });
      toast('Upload dimulai — pantau di bagian Upload ke YouTube.', 'success');
      closeModal();
      refreshData();
    } catch (err) {
      toast(err.message, 'error');
    }
  });
}

async function doRender() {
  const video_id = parseInt(($('#render-video') || {}).value || '0', 10);
  const audio_id = parseInt(($('#render-audio') || {}).value || '0', 10);
  const multiplier = Math.max(1, parseInt(($('#render-mult') || {}).value || '1', 10) || 1);
  const name = (($('#render-name') || {}).value || '').trim();
  if (!video_id || !audio_id) { toast('Pilih video dan musik dulu.', 'warn'); return; }
  const btn = $('#btn-render');
  btn.disabled = true;
  try {
    const v = await api('/render', { method: 'POST', body: { video_id, audio_id, multiplier, name } });
    toast(`Render "${v.display_name}" dimulai.`, 'success');
    $('#render-name').value = '';
    refreshData();
  } catch (e) {
    toast(e.message, 'error');
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------- yt upload */
function ytAccounts() {
  return (state.youtube && state.youtube.accounts) || [];
}

function openYtUploadModal(v) {
  if (!v) return;
  const accs = ytAccounts();
  if (!accs.length) { toast('Hubungkan akun YouTube dulu (ikon di header).', 'warn'); return; }
  const defTitle = (v.display_name || '').replace(/\.[^.]+$/, '');
  openModal(`${modalHeader('Upload ke YouTube', v.display_name)}
    <form id="ytu-form" class="p-5 space-y-4">
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Channel tujuan</label>
        <select id="ytu-account" class="input">
          ${accs.map((a) => `<option value="${a.id}">${escapeHtml(a.channel_title || 'Channel #' + a.id)}</option>`).join('')}
        </select>
        <p id="ytu-quota" class="text-[11px] text-slate-500 mt-1.5"></p>
      </div>
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Judul video</label>
        <input id="ytu-title" class="input" maxlength="100" value="${escapeHtml(defTitle)}" required />
      </div>
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Deskripsi</label>
        <textarea id="ytu-desc" class="input" rows="3" maxlength="5000" placeholder="Deskripsi video (opsional)"></textarea>
      </div>
      <div class="grid grid-cols-2 gap-4">
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5">Privasi</label>
          <select id="ytu-privacy" class="input">
            <option value="unlisted" selected>Unlisted</option>
            <option value="public">Public</option>
            <option value="private">Private</option>
          </select>
        </div>
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5">Tags <span class="text-slate-600 font-normal">(pisah koma)</span></label>
          <input id="ytu-tags" class="input" maxlength="500" placeholder="music, jazz, relaxing" />
        </div>
      </div>
      <p class="text-[11px] text-slate-500 bg-white/5 rounded-lg p-2.5 flex gap-2">
        <i data-lucide="info" class="w-3.5 h-3.5 shrink-0 mt-0.5"></i>
        Upload memakai 1.600 unit kuota per video dan berjalan di latar — progres terlihat di tab Render. File besar dilanjutkan otomatis bila terputus.
      </p>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn-ghost" data-close="1">Batal</button>
        <button type="submit" class="btn-primary"><i data-lucide="youtube" class="w-4 h-4"></i> Upload</button>
      </div>
    </form>`, { size: 'max-w-md' });

  const updQuota = () => {
    const el = $('#ytu-quota');
    const q = state.ytUploadQuota && state.ytUploadQuota[$('#ytu-account').value];
    if (el && q) {
      el.innerHTML = `Kuota project ${escapeHtml(q.client_tail)} hari ini: <b class="${q.blocked ? 'text-rose-300' : 'text-slate-300'}">${(q.used || 0).toLocaleString('id-ID')}</b> / ${(q.limit || 0).toLocaleString('id-ID')}${q.blocked ? ' — HABIS' : ''}`;
    } else if (el) el.textContent = '';
  };
  $('#ytu-account').addEventListener('change', updQuota);
  updQuota();

  $('#ytu-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector('button[type="submit"]');
    btn.disabled = true;
    try {
      await api('/youtube/uploads', {
        method: 'POST',
        body: {
          video_id: v.id,
          account_id: parseInt($('#ytu-account').value, 10) || null,
          title: $('#ytu-title').value.trim(),
          description: $('#ytu-desc').value.trim(),
          privacy: $('#ytu-privacy').value,
          tags: $('#ytu-tags').value.trim(),
        },
      });
      toast('Upload dimulai — pantau progresnya di tab Render.', 'success');
      closeModal();
      switchTab('render');
      refreshData();
    } catch (err) {
      toast(err.message, 'error');
      btn.disabled = false;
    }
  });
}

function renderYtUploads() {
  const list = $('#yuploads-list');
  const empty = $('#yuploads-empty');
  const count = $('#yupload-count');
  if (!list) return;
  const items = state.ytUploads || [];
  if (count) count.textContent = items.length ? `(${items.length})` : '';
  if (empty) empty.classList.toggle('hidden', items.length > 0);
  const stMap = {
    queued:     { t: 'Mengantre',  cls: 'text-slate-300' },
    uploading:  { t: 'Mengupload', cls: 'text-brand-300' },
    done:       { t: 'Selesai',    cls: 'text-emerald-300' },
    error:      { t: 'Gagal',      cls: 'text-rose-300' },
    cancelled:  { t: 'Dibatalkan', cls: 'text-slate-400' },
  };
  const html = items.map((u) => {
    const st = stMap[u.status] || stMap.queued;
    const active = u.status === 'uploading' || u.status === 'queued';
    const pct = Math.max(0, Math.min(100, u.progress || 0));
    return `<div class="glass rounded-xl p-4 flex flex-col gap-2.5">
      <div class="flex items-start justify-between gap-3">
        <div class="min-w-0">
          <p class="font-medium text-sm line-clamp-1" title="${escapeHtml(u.title)}">${escapeHtml(u.title)}</p>
          <p class="text-[11px] text-slate-500 mt-0.5 line-clamp-1">
            <i data-lucide="film" class="w-3 h-3 inline -mt-0.5"></i> ${escapeHtml(u.video_name)} → ${escapeHtml(u.channel_title || 'channel')} · ${escapeHtml(u.privacy)}
          </p>
        </div>
        <div class="flex items-center gap-2 shrink-0">
          <span class="badge ${st.cls} bg-white/5">${st.t}</span>
          ${active
            ? `<button class="btn-icon" title="Batalkan" data-action="ytupload-del" data-id="${u.id}"><i data-lucide="x" class="w-4 h-4"></i></button>`
            : `<button class="btn-icon" title="Hapus riwayat" data-action="ytupload-del" data-id="${u.id}"><i data-lucide="trash-2" class="w-4 h-4"></i></button>`}
        </div>
      </div>
      ${active ? `
      <div class="h-2 rounded-full bg-white/10 overflow-hidden">
        <div class="h-full bg-gradient-to-r from-rose-500 to-brand-500 transition-all" style="width:${pct}%"></div>
      </div>
      <p class="text-[11px] text-slate-500">${pct}% · ${fmtBytes(u.uploaded_bytes)} / ${fmtBytes(u.total_bytes)}</p>` : ''}
      ${u.status === 'error' ? `<p class="text-[11px] text-rose-300 flex items-start gap-1"><i data-lucide="alert-circle" class="w-3.5 h-3.5 mt-px shrink-0"></i>${escapeHtml(u.error)}</p>` : ''}
      ${u.status === 'done' && u.watch_url ? `<a href="${escapeHtml(u.watch_url)}" target="_blank" rel="noopener" class="text-[11px] text-rose-300 hover:text-rose-200 flex items-center gap-1"><i data-lucide="external-link" class="w-3.5 h-3.5"></i> Tonton di YouTube</a>` : ''}
    </div>`;
  }).join('');
  if (setHTML(list, html)) icons();
}

/* ----------------------------------------------------------------- play modal */
function openPlayModal(v) {
  if (!v) return;
  const isAudio = v.media_type === 'audio';
  const src = `${API_BASE}/videos/${v.id}/stream?token=${encodeURIComponent(state.token)}`;
  openModal(`${modalHeader(isAudio ? 'Putar Musik' : 'Putar Video', v.display_name)}
    <div class="p-5">
      ${isAudio
        ? `<div class="glass rounded-xl p-6 flex flex-col items-center gap-4">
             <div class="w-16 h-16 rounded-2xl bg-gradient-to-br from-brand-500/20 to-violet-500/20 grid place-items-center">
               <i data-lucide="music" class="w-8 h-8 text-violet-300"></i>
             </div>
             <audio controls autoplay class="w-full" src="${src}"></audio>
             <p class="text-xs text-slate-500">${escapeHtml(v.display_name)} · ${fmtDuration(v.duration)}</p>
           </div>`
        : `<video controls autoplay playsinline class="w-full rounded-xl bg-black max-h-[60vh]" src="${src}"></video>
           <p class="text-xs text-slate-500 mt-3">${escapeHtml(v.display_name)} · ${fmtDuration(v.duration)} · ${fmtBytes(v.size)}</p>`}
    </div>`, { size: 'max-w-2xl' });
}

/* ------------------------------------------------------- pending rename flow */
function checkPendingRenames() {
  if (state.uploadQueueActive || !state.pendingRename.size) return;
  for (const id of [...state.pendingRename]) {
    const v = state.videos.find((x) => x.id === id);
    if (!v) { state.pendingRename.delete(id); continue; }
    if (v.status === 'ready' && !v.renamed) {
      state.pendingRename.delete(id);
      savePendingRename();
      openRenameModal(v, true);
      break;
    }
    if (v.status === 'ready' && v.renamed) { state.pendingRename.delete(id); }
    if (v.status === 'error') { state.pendingRename.delete(id); }
  }
  savePendingRename();
}

/* ----------------------------------------------------------------- actions */
document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const action = el.dataset.action;
  const id = el.dataset.id ? parseInt(el.dataset.id, 10) : null;
  handleAction(action, id, el);
});

async function handleAction(action, id) {
  const stream = state.streams.find((s) => s.id === id);
  const video = state.videos.find((v) => v.id === id);
  const playlist = state.playlists.find((p) => p.id === id);
  try {
    switch (action) {
      case 'stream-start':
        if (stream && stream.status !== 'scheduled' && hasPendingSchedule(stream)) {
          startChoiceModal(stream, id);  // tawarkan aktifkan jadwal vs mulai sekarang
          break;
        }
        await api(`/streams/${id}/start`, { method: 'POST' });
        toast('Stream dimulai.', 'success');
        state.ytBroadcasts = null;
        refreshData();
        break;
      case 'stream-stop':
        confirmModal('Hentikan Stream', `Yakin menghentikan "${stream ? stream.title : ''}"?`, async () => {
          await api(`/streams/${id}/stop`, { method: 'POST' });
          toast('Stream dihentikan.', 'info');
          refreshData();
        }, { danger: true, confirmText: 'Hentikan' });
        break;
      case 'stream-make247':
        confirmModal(
          'Jadikan 24/7',
          `Hilangkan jadwal durasi untuk "${stream ? stream.title : ''}"? Stream akan berjalan terus (24/7) tanpa berhenti otomatis.`,
          async () => {
            await api(`/streams/${id}/remove-duration`, { method: 'POST' });
            toast('Durasi dihilangkan. Stream kini 24/7.', 'success');
            refreshData();
          },
          { confirmText: 'Jadikan 24/7' },
        );
        break;
      case 'stream-extend':
        await api(`/streams/${id}/toggle-extend`, { method: 'POST' });
        toast(stream && stream.auto_extend
          ? 'Auto-extend +1 jam dimatikan.'
          : 'Auto-extend +1 jam dinyalakan — siaran lanjut bila masih ada penonton.', 'success');
        refreshData();
        break;
      case 'stream-edit':
        openStreamModal(stream);
        break;
      case 'stream-logs':
        openLogsModal(stream);
        break;
      case 'stream-delete': {
        const hasBc = stream && (stream.yt_broadcast_id || stream.yt_auto);
        confirmModal('Hapus Stream', `Hapus stream "${stream ? stream.title : ''}"? Tindakan ini permanen.`, async (delBc) => {
          await api(`/streams/${id}${delBc === false ? '?keep_broadcast=1' : ''}`, { method: 'DELETE' });
          toast('Stream dihapus.', 'info');
          state.ytBroadcasts = null;
          refreshData();
        }, hasBc ? {
          checkLabel: 'Hapus juga siaran "Mendatang" di YouTube',
          checkHint: 'Hilangkan centang untuk menyimpan siaran — bisa dipakai ulang kartu lain (ganti konten tanpa setelan ulang).',
          checkDefault: true,
        } : {});
        break;
      }
      case 'video-rename':
        openRenameModal(video);
        break;
      case 'video-replace':
        openReplaceModal(video);
        break;
      case 'video-stream':
        openStreamModal(null, video);
        break;
      case 'video-delete':
        confirmModal('Hapus Media', `Hapus media "${video ? video.display_name : ''}"?`, async () => {
          await api(`/videos/${id}`, { method: 'DELETE' });
          toast('Media dihapus.', 'info');
          refreshData();
        });
        break;
      case 'video-download':
        downloadMedia(video);
        break;
      case 'video-play':
        openPlayModal(video);
        break;
      case 'video-ytupload':
        openYtUploadModal(video);
        break;
      case 'ytupload-del':
        api(`/youtube/uploads/${id}`, { method: 'DELETE' })
          .then(() => { toast('Upload dibatalkan/dihapus.', 'info'); refreshData(); })
          .catch((e) => toast(e.message, 'error'));
        break;
      case 'video-ytupload':
        openYtUploadModal(video);
        break;
      case 'ytupload-del':
        await api(`/youtube/uploads/${id}`, { method: 'DELETE' });
        refreshData();
        break;
      case 'video-addplaylist':
        await openAddToPlaylistModal(video);
        break;
      case 'playlist-stream':
        openStreamModal(null, null, playlist);
        break;
      case 'playlist-edit':
        openPlaylistModal(playlist);
        break;
      case 'playlist-delete':
        confirmModal('Hapus Playlist', `Hapus playlist "${playlist ? playlist.name : ''}"?`, async () => {
          await api(`/playlists/${id}`, { method: 'DELETE' });
          toast('Playlist dihapus.', 'info');
          refreshData();
        });
        break;
    }
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ----------------------------------------------------------------- upload modal */
function openUploadModal() {
  openModal(`${modalHeader('Upload Media', 'Video (MP4/MOV/MKV/TS) atau musik (MP3/AAC/WAV) dari perangkat Anda.')}
    <div class="p-5">
      <label id="drop-zone" class="block border-2 border-dashed border-white/15 rounded-xl p-8 text-center cursor-pointer hover:border-brand-500/50 transition-colors">
        <i data-lucide="upload-cloud" class="w-9 h-9 mx-auto text-slate-500"></i>
        <p class="mt-2 text-sm font-medium">Klik untuk memilih beberapa file</p>
        <p class="text-xs text-slate-500 mt-1">video atau musik — pilih atau seret beberapa file sekaligus</p>
      </label>
      <div id="upload-progress" class="hidden mt-4">
        <div class="flex justify-between text-xs text-slate-400 mb-1"><span id="up-name" class="line-clamp-1"></span><span id="up-pct">0%</span></div>
        <div class="h-2 rounded-full bg-white/10 overflow-hidden"><div id="up-bar" class="h-full bg-gradient-to-r from-brand-500 to-violet-500 w-0 transition-all"></div></div>
        <p class="text-[11px] text-slate-500 mt-2">Setelah seluruh upload selesai, ganti nama setiap <b>video</b> sebelum streaming atau setiap <b>musik</b> sebelum dimasukkan ke playlist melalui tombol <b>Ganti Nama</b> pada kartu media.</p>
        <p class="text-[11px] text-slate-500 mt-1.5">File dengan nama yang <b>sudah dipakai</b> media lain akan <b>ditolak</b> — gunakan nama berbeda, atau tombol <b>Ganti Isi</b> pada kartu untuk memperbarui kontennya.</p>
      </div>
    </div>`, { size: 'max-w-md' });

  const fileInput = $('#file-input');
  const dz = $('#drop-zone');
  dz.addEventListener('click', () => fileInput.click());
  dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('border-brand-500/60'); });
  dz.addEventListener('dragleave', () => dz.classList.remove('border-brand-500/60'));
  dz.addEventListener('drop', (e) => {
    e.preventDefault();
    dz.classList.remove('border-brand-500/60');
    if (e.dataTransfer.files.length) startUpload(e.dataTransfer.files);
  });
  fileInput.onchange = () => { if (fileInput.files.length) startUpload(fileInput.files); };
}

async function startUpload(files) {
  const queue = Array.from(files);
  if (!queue.length) return;
  const skipRenamePopup = queue.length > 1;
  state.uploadQueueActive = true;
  $('#drop-zone').classList.add('opacity-50', 'pointer-events-none');
  $('#upload-progress').classList.remove('hidden');
  let uploaded = 0;
  let failed = 0;
  for (const [index, file] of queue.entries()) {
    $('#up-name').textContent = queue.length > 1 ? `(${index + 1}/${queue.length}) ${file.name}` : file.name;
    $('#up-pct').textContent = '0%';
    $('#up-bar').style.width = '0%';
    try {
      const v = await uploadVideoFile(file, (pct) => {
        $('#up-pct').textContent = pct + '%';
        $('#up-bar').style.width = pct + '%';
      });
      if (v && v.id && !skipRenamePopup) state.pendingRename.add(v.id);
      uploaded += 1;
    } catch (err) {
      failed += 1;
      toast(`${file.name}: ${err.message}`, 'error');
    }
  }
  $('#file-input').value = '';
  savePendingRename();
  state.uploadQueueActive = false;
  if (uploaded) toast(`${uploaded} file berhasil diunggah dan sedang diproses.`, 'success');
  if (failed) toast(`${failed} file gagal diunggah.`, 'warn');
  closeModal();
  refreshData();
}

/* ----------------------------------------------------------------- gdrive modal */
function openGDriveModal() {
  const saEmail = (state.health && state.health.gdrive_service_account) || '';
  const gdSubtitle = saEmail
    ? 'Bagikan file ke email service account (atau set publik), lalu tempel link.'
    : 'Tempel link Google Drive (akses: Anyone with the link).';
  openModal(`${modalHeader('Ambil dari Google Drive', gdSubtitle)}
    <form id="gdrive-form" class="p-5 space-y-4">
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Link Google Drive</label>
        <input id="gd-url" class="input" placeholder="https://drive.google.com/file/d/.../view" required />
      </div>
      <div class="text-[11px] text-slate-400 bg-white/5 rounded-lg p-2.5 space-y-2">
        <p class="flex gap-2"><i data-lucide="info" class="w-4 h-4 shrink-0 mt-0.5"></i>
          <span>Agar bisa diunduh: bagikan file ke email service account di bawah sebagai <b>Viewer</b>, atau set <b>Anyone with the link</b>. Unduhan berjalan di latar belakang &amp; Anda tetap wajib mengganti nama setelah selesai.</span></p>
        ${saEmail ? `<div class="flex items-center gap-1.5 pl-6">
          <code class="px-1.5 py-1 rounded bg-slate-800 text-brand-200 break-all">${escapeHtml(saEmail)}</code>
          <button type="button" id="gd-copy" class="btn-icon shrink-0" title="Salin email"><i data-lucide="copy" class="w-3.5 h-3.5"></i></button>
        </div>` : '<p class="pl-6 text-amber-300">Service account belum terpasang — hanya file publik yang bisa diunduh.</p>'}
      </div>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn-ghost" data-close="1">Batal</button>
        <button type="submit" class="btn-primary"><i data-lucide="hard-drive-download" class="w-4 h-4"></i> Unduh</button>
      </div>
    </form>`, { size: 'max-w-md' });
  $('#gdrive-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const url = $('#gd-url').value.trim();
    try {
      const v = await api('/videos/gdrive', { method: 'POST', body: { url } });
      if (v && v.id) { state.pendingRename.add(v.id); savePendingRename(); }
      toast('Mulai mengunduh dari Google Drive…', 'success');
      closeModal();
      refreshData();
    } catch (err) { toast(err.message, 'error'); }
  });
  const copyBtn = $('#gd-copy');
  if (copyBtn) copyBtn.addEventListener('click', async () => {
    try { await copyText(saEmail); toast('Email service account disalin.', 'success'); }
    catch { toast('Salin manual: ' + saEmail, 'info'); }
  });
}

/* ----------------------------------------------------------------- replace modal */
function openReplaceModal(video) {
  if (!video) return;
  openModal(`${modalHeader('Ganti Isi Media', `"${video.display_name}" — nama & pemakaian di playlist/stream tidak berubah.`)}
    <div class="p-5 space-y-4">
      <div class="text-[11px] text-slate-400 bg-white/5 rounded-lg p-2.5 flex gap-2">
        <i data-lucide="info" class="w-4 h-4 shrink-0 mt-0.5"></i>
        <span>File baru harus berekstensi <b>${escapeHtml(video.ext)}</b>. Stream yang sedang berjalan tetap memutar konten lama sampai di-restart.</span>
      </div>
      <input id="replace-input" type="file" accept="${escapeHtml(video.ext)}" class="hidden" />
      <button id="replace-pick" class="btn-soft w-full justify-center"><i data-lucide="upload-cloud" class="w-4 h-4"></i> Pilih file ${escapeHtml(video.ext)}</button>
      <div id="replace-progress" class="hidden">
        <div class="flex justify-between text-xs text-slate-400 mb-1"><span id="rp-name" class="line-clamp-1"></span><span id="rp-pct">0%</span></div>
        <div class="h-2 rounded-full bg-white/10 overflow-hidden"><div id="rp-bar" class="h-full bg-gradient-to-r from-brand-500 to-violet-500 w-0 transition-all"></div></div>
      </div>
    </div>`, { size: 'max-w-md' });

  const input = $('#replace-input');
  $('#replace-pick').addEventListener('click', () => input.click());
  input.onchange = async () => {
    const file = input.files[0];
    if (!file) return;
    $('#replace-pick').disabled = true;
    $('#replace-progress').classList.remove('hidden');
    $('#rp-name').textContent = file.name;
    try {
      await uploadVideoFile(file, (pct) => {
        $('#rp-pct').textContent = pct + '%';
        $('#rp-bar').style.width = pct + '%';
      }, `/videos/${video.id}/replace`);
      toast(`Isi "${video.display_name}" diganti — sedang diproses.`, 'success');
      closeModal();
      refreshData();
    } catch (err) {
      toast(err.message, 'error');
      $('#replace-pick').disabled = false;
    }
  };
}

/* ----------------------------------------------------------------- rename modal */
function openRenameModal(video, enforced = false) {
  if (!video) return;
  const isAudio = video.media_type === 'audio';
  const mediaLabel = isAudio ? 'Musik' : 'Video';
  const usageLabel = isAudio ? 'dimasukkan ke playlist' : 'dipakai untuk streaming';
  const current = video.display_name.replace(/\.[^/.]+$/, '');
  openModal(`${modalHeader(enforced ? `Wajib Ganti Nama ${mediaLabel}` : `Ganti Nama ${mediaLabel}`, enforced ? `Beri nama ${isAudio ? 'musik' : 'video'} sebelum bisa ${usageLabel}.` : `Ubah nama tampilan ${isAudio ? 'musik' : 'video'}.`)}
    <form id="rename-form" class="p-5 space-y-4">
      ${enforced ? `<div class="text-[11px] text-amber-300 bg-amber-500/10 border border-amber-500/20 rounded-lg p-2.5 flex gap-2"><i data-lucide="alert-triangle" class="w-4 h-4 shrink-0 mt-0.5"></i><span>Langkah ini wajib. Nama yang jelas memudahkan pemilihan ${isAudio ? 'musik untuk playlist' : 'video untuk stream'}.</span></div>` : ''}
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Nama baru</label>
        <input id="rename-input" class="input" value="${escapeHtml(current)}" required maxlength="200" />
        <p class="text-[11px] text-slate-500 mt-1">Ekstensi <span class="font-mono">${escapeHtml(video.ext)}</span> ditambahkan otomatis.</p>
      </div>
      <div class="flex justify-end gap-2">
        ${enforced ? '' : '<button type="button" class="btn-ghost" data-close="1">Batal</button>'}
        <button type="submit" class="btn-primary"><i data-lucide="check" class="w-4 h-4"></i> Simpan</button>
      </div>
    </form>`, { size: 'max-w-md' });
  setTimeout(() => { const i = $('#rename-input'); if (i) { i.focus(); i.select(); } }, 50);
  $('#rename-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const display_name = $('#rename-input').value.trim();
    if (!display_name) return;
    try {
      await api(`/videos/${video.id}`, { method: 'PATCH', body: { display_name } });
      state.pendingRename.delete(video.id);
      savePendingRename();
      toast(`Nama ${isAudio ? 'musik' : 'video'} disimpan.`, 'success');
      closeModal();
      refreshData();
    } catch (err) { toast(err.message, 'error'); }
  });
}

/* ----------------------------------------------------------------- stream modal */
function openStreamModal(stream = null, presetVideo = null, presetPlaylist = null, prefill = null) {
  const isEdit = !!stream;
  // Video tanpa trek audio tidak ditawarkan sebagai sumber stream langsung —
  // hanya bisa diputar lewat playlist (digabung musik). Dicek juga di backend.
  const readyVideos = state.videos.filter((v) => v.status === 'ready' && v.renamed
    && v.media_type !== 'audio' && v.audio_codec);
  const readyPlaylists = state.playlists.filter((p) => p.ready);
  if (!isEdit && !readyVideos.length && !readyPlaylists.length) {
    toast('Belum ada sumber siap. Upload video (lalu ganti nama) atau buat playlist.', 'warn');
    return;
  }

  let source = isEdit ? (stream.source_type || 'video')
    : (presetPlaylist ? 'playlist' : (presetVideo ? 'video' : (readyVideos.length ? 'video' : 'playlist')));
  if (!isEdit && source === 'video' && !readyVideos.length) source = 'playlist';
  if (!isEdit && source === 'playlist' && !readyPlaylists.length) source = 'video';

  const selVideo = isEdit ? stream.video_id : (presetVideo ? presetVideo.id : (readyVideos[0] && readyVideos[0].id));
  const selPlaylist = isEdit ? stream.playlist_id : (presetPlaylist ? presetPlaylist.id : (readyPlaylists[0] && readyPlaylists[0].id));
  const completed = isEdit && stream.status === 'completed';
  const schedule = completed ? 'scheduled' : (isEdit ? stream.schedule_type : 'none');
  const defaultStartAt = completed
    ? toLocalInputValue(new Date(Date.now() + 5 * 60 * 1000).toISOString())
    : (isEdit ? toLocalInputValue(stream.start_at) : '');
  const defaultDaily = isEdit && stream.daily_time ? hhmmUtcToLocal(stream.daily_time) : '';
  const ytAccounts = (state.youtube && state.youtube.accounts) || [];
  const ytConnected = ytAccounts.length > 0;
  const ytAuto = ytConnected && isEdit && !!stream.yt_auto;
  const ytAcctId = (isEdit && stream.youtube_account_id) || (ytAccounts[0] && ytAccounts[0].id) || 0;
  const ytPrivacy = (isEdit && stream.yt_privacy) || 'public';
  const rtmp = isEdit ? stream.rtmp_url : ((prefill && prefill.rtmp_url) ? prefill.rtmp_url : 'rtmp://a.rtmp.youtube.com/live2');
  const prefillTitle = (!isEdit && prefill && prefill.title) ? prefill.title : '';
  const prefillKey = (!isEdit && prefill && prefill.stream_key) ? prefill.stream_key : '';
  const sourceTitle = (type, id) => {
    if (type === 'playlist') {
      const playlist = readyPlaylists.find((p) => p.id === id);
      return playlist ? playlist.name : '';
    }
    const video = readyVideos.find((v) => v.id === id);
    return video ? video.display_name : '';
  };
  const defaultTitle = prefillTitle || sourceTitle(source, source === 'playlist' ? selPlaylist : selVideo);

  const videoOptions = readyVideos.map((v) => `<option value="${v.id}" ${v.id === selVideo ? 'selected' : ''}>${escapeHtml(v.display_name)}</option>`).join('')
    || (isEdit && stream.source_type === 'video' ? `<option value="${stream.video_id}" selected>${escapeHtml(stream.video_name || 'Video')}</option>` : '<option value="">(tidak ada video siap)</option>');
  const playlistOptions = readyPlaylists.map((p) => `<option value="${p.id}" ${p.id === selPlaylist ? 'selected' : ''}>${escapeHtml(p.name)} (${p.video_count}V·${p.audio_count}M) — ${p.stream_mode === 'copy' ? 'ringan' : 'encode'}</option>`).join('')
    || (isEdit && stream.source_type === 'playlist' ? `<option value="${stream.playlist_id}" selected>${escapeHtml(stream.playlist_name || 'Playlist')}</option>` : '<option value="">(tidak ada playlist siap)</option>');

  openModal(`${modalHeader(isEdit ? 'Edit Stream' : 'Buat Stream Baru', isEdit ? 'Stream harus dihentikan untuk diedit.' : 'Pilih sumber, masukkan stream key, atur jadwal.')}
    <form id="stream-form" class="p-5 space-y-4">
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Judul stream</label>
        <input id="sf-title" class="input" required maxlength="200" value="${isEdit ? escapeHtml(stream.title) : escapeHtml(defaultTitle)}" placeholder="mis. Lofi 24/7 Live" />
      </div>

      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Sumber siaran</label>
        <div id="sf-source" class="grid grid-cols-2 gap-2">
          ${[['video', 'Video tunggal', 'film'], ['playlist', 'Playlist', 'list-music']].map(([t, label, ic]) => `
            <button type="button" data-source="${t}" class="source-btn input flex items-center justify-center gap-1.5 text-xs ${source === t ? 'ring-2 ring-brand-500 border-brand-500 text-white' : 'text-slate-300'}">
              <i data-lucide="${ic}" class="w-3.5 h-3.5"></i> ${label}
            </button>`).join('')}
        </div>
      </div>

      <div id="sf-video-wrap" class="${source === 'video' ? '' : 'hidden'}">
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Video</label>
        <select id="sf-video" class="input">${videoOptions}</select>
        <p class="text-[11px] text-slate-500 mt-1">Re-stream tanpa re-encode (hemat CPU). Disarankan H.264 + AAC.</p>
      </div>
      <div id="sf-playlist-wrap" class="${source === 'playlist' ? '' : 'hidden'}">
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Playlist</label>
        <select id="sf-playlist" class="input">${playlistOptions}</select>
        <p class="text-[11px] text-slate-500 mt-1">Video sebagai visual + MP3 sebagai musik, di-loop 24/7. Mode <b>ringan</b> (tanpa re-encode) dipakai otomatis bila semua video H.264 &amp; resolusi sama.</p>
      </div>

      ${ytConnected ? `
      <div class="flex items-center justify-between bg-white/5 rounded-lg px-3 py-2.5">
        <div class="flex items-center gap-2">
          <i data-lucide="youtube" class="w-4 h-4 text-rose-400"></i>
          <span class="text-sm">Live otomatis YouTube <span class="text-[11px] text-slate-500">(${escapeHtml(state.youtube.channel_title || 'akun terhubung')})</span></span>
        </div>
        <label class="relative inline-flex items-center cursor-pointer">
          <input id="sf-ytauto" type="checkbox" class="sr-only peer" ${ytAuto ? 'checked' : ''} />
          <div class="w-10 h-5 bg-white/15 rounded-full peer peer-checked:bg-rose-500 transition-colors after:content-[''] after:absolute after:top-0.5 after:left-0.5 after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-5"></div>
        </label>
      </div>
      <div id="sf-ytchannel-wrap" class="${ytAuto ? '' : 'hidden'}">
        <label class="block text-[11px] text-slate-500 mb-1">Channel YouTube</label>
        <select id="sf-ytchannel" class="input">
          ${ytAccounts.map((a) => `<option value="${a.id}" ${a.id === ytAcctId ? 'selected' : ''}>${escapeHtml(a.channel_title || `Channel #${a.id}`)}</option>`).join('')}
        </select>
      </div>
      <div id="sf-yt-privacy-wrap" class="${ytAuto ? '' : 'hidden'}">
        <label class="block text-[11px] text-slate-500 mb-1">Privasi siaran</label>
        <select id="sf-ytprivacy" class="input">
          ${[['public', 'Public'], ['unlisted', 'Unlisted (via link)'], ['private', 'Private']].map(([v, l]) => `<option value="${v}" ${ytPrivacy === v ? 'selected' : ''}>${l}</option>`).join('')}
        </select>
        <p class="text-[11px] text-slate-500 mt-1">Siaran dibuat &amp; di-LIVE-kan otomatis via API saat stream mulai — stream key tidak perlu diisi.</p>
      </div>
      <div id="sf-yttpl-wrap" class="${ytAuto ? '' : 'hidden'}">
        <label class="block text-[11px] text-slate-500 mb-1">Setelan siaran sebelumnya</label>
        <select id="sf-yttpl" class="input"><option value="">Memuat daftar siaran…</option></select>
        <p class="text-[11px] text-slate-500 mt-1">Broadcast baru menyalin setelan siaran ini — stream key, privasi, deskripsi &amp; thumbnail — seperti "Jadwalkan dengan setelan sebelumnya" di Studio.</p>
      </div>` : ''}

      <div id="sf-key-wrap" class="${ytAuto ? 'hidden' : ''}">
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">YouTube Stream Key</label>
        <div class="relative">
          <input id="sf-key" type="password" class="input pr-10" ${isEdit ? '' : 'required'} placeholder="${isEdit ? escapeHtml(`Key tersimpan: ${stream.stream_key_masked}`) : 'xxxx-xxxx-xxxx-xxxx'}" value="${escapeHtml(prefillKey)}" />
          <button type="button" id="sf-key-toggle" class="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"><i data-lucide="eye" class="w-4 h-4"></i></button>
        </div>
        ${isEdit ? '<p class="text-[11px] text-slate-500 mt-1">Key lama tetap tersimpan. Isi field ini hanya untuk menggantinya.</p>' : `<p class="text-[11px] text-slate-500 mt-1">Ambil di YouTube Studio → Siaran Langsung → Kunci streaming${ytApiEnabled() ? ' — atau hubungkan akun YouTube (ikon di atas) untuk live otomatis' : ''}.</p>`}
      </div>

      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Waktu mulai</label>
        <div id="sf-sched" class="grid grid-cols-3 gap-2">
          ${[['none', 'Mulai sekarang', 'play'], ['scheduled', 'Jadwalkan', 'calendar-clock'], ['daily', 'Setiap hari', 'calendar-days']].map(([t, label, ic]) => `
            <button type="button" data-sched="${t}" class="sched-btn input flex items-center justify-center gap-1.5 text-xs ${schedule === t ? 'ring-2 ring-brand-500 border-brand-500 text-white' : 'text-slate-300'}">
              <i data-lucide="${ic}" class="w-3.5 h-3.5"></i> ${label}
            </button>`).join('')}
        </div>
      </div>

      <div id="sf-datetime" class="${schedule === 'scheduled' ? '' : 'hidden'}">
        <label class="block text-[11px] text-slate-500 mb-1">Tanggal &amp; jam mulai (waktu lokal Anda)</label>
        <input id="sf-start" type="datetime-local" class="input" value="${defaultStartAt}" />
        <p class="text-[11px] text-slate-500 mt-1">Stream mulai otomatis pada waktu ini.</p>
      </div>

      <div id="sf-daily-wrap" class="${schedule === 'daily' ? '' : 'hidden'}">
        <label class="block text-[11px] text-slate-500 mb-1">Jam mulai setiap hari (waktu lokal Anda)</label>
        <input id="sf-daily" type="time" class="input" value="${defaultDaily}" />
        <p class="text-[11px] text-slate-500 mt-1">Stream mulai otomatis <b>tiap hari</b> pada jam ini. Padukan dengan durasi untuk berhenti otomatis.</p>
      </div>

      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5">Durasi siaran (opsional)</label>
        <div class="flex items-center gap-2">
          <input id="sf-duration" type="number" min="1" class="input" placeholder="Kosongkan = 24/7" value="${isEdit && stream.duration_minutes ? stream.duration_minutes : ''}" />
          <span class="text-sm text-slate-400 shrink-0">menit</span>
        </div>
        <p class="text-[11px] text-slate-500 mt-1">Berhenti otomatis setelah durasi ini (dihitung sejak mulai). Bisa dipadukan dengan "Mulai sekarang" atau "Jadwalkan". Kosongkan untuk 24/7.</p>
        ${ytApiEnabled() ? `<div id="sf-extend-wrap" class="flex items-center justify-between bg-white/5 rounded-lg px-3 py-2.5 mt-2">
          <div class="flex items-center gap-2">
            <i data-lucide="users" class="w-4 h-4 text-slate-400"></i>
            <div>
              <span class="text-sm">Perpanjang otomatis +1 jam</span>
              <p class="text-[11px] text-slate-500">Selama masih ada ≥3 penonton menjelang durasi habis.</p>
            </div>
          </div>
          <label class="relative inline-flex items-center cursor-pointer shrink-0">
            <input id="sf-extend" type="checkbox" class="sr-only peer" ${isEdit && stream.auto_extend ? 'checked' : ''} />
            <div class="w-10 h-5 bg-white/15 rounded-full peer peer-checked:bg-brand-500 transition-colors after:content-[''] after:absolute after:top-0.5 after:left-0.5 after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-5"></div>
          </label>
        </div>` : ''}
      </div>

      <div class="flex items-center justify-between bg-white/5 rounded-lg px-3 py-2.5">
        <div class="flex items-center gap-2">
          <i data-lucide="repeat" class="w-4 h-4 text-slate-400"></i>
          <span class="text-sm">Putar berulang (24/7)</span>
        </div>
        <label class="relative inline-flex items-center cursor-pointer">
          <input id="sf-loop" type="checkbox" class="sr-only peer" ${(!isEdit || stream.loop) ? 'checked' : ''} />
          <div class="w-10 h-5 bg-white/15 rounded-full peer peer-checked:bg-brand-500 transition-colors after:content-[''] after:absolute after:top-0.5 after:left-0.5 after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-5"></div>
        </label>
      </div>

      <details class="text-sm">
        <summary class="cursor-pointer text-slate-400 hover:text-slate-200 text-xs">Pengaturan lanjutan (RTMP URL)</summary>
        <div class="mt-2">
          <input id="sf-rtmp" class="input" value="${escapeHtml(rtmp)}" />
          <p class="text-[11px] text-slate-500 mt-1">Default YouTube. Stream key digabung otomatis.</p>
        </div>
      </details>

      <div class="flex justify-end gap-2 pt-1">
        <button type="button" class="btn-ghost" data-close="1">Batal</button>
        <button type="submit" class="btn-primary"><i data-lucide="${isEdit ? 'save' : 'play'}" class="w-4 h-4"></i> ${isEdit ? 'Simpan' : 'Buat & Mulai'}</button>
      </div>
    </form>`, { size: 'max-w-lg' });

  // wiring
  let sched = schedule;
  let src = source;
  let titleIsAuto = !isEdit && !prefillTitle;
  const updateAutomaticTitle = () => {
    if (!titleIsAuto) return;
    const selectedId = parseInt($(src === 'playlist' ? '#sf-playlist' : '#sf-video').value, 10);
    $('#sf-title').value = sourceTitle(src, selectedId);
  };
  $('#sf-title').addEventListener('input', () => { titleIsAuto = false; });
  $('#sf-video').addEventListener('change', updateAutomaticTitle);
  $('#sf-playlist').addEventListener('change', updateAutomaticTitle);
  $$('.sched-btn').forEach((b) => b.addEventListener('click', () => {
    sched = b.dataset.sched;
    $$('.sched-btn').forEach((x) => x.classList.remove('ring-2', 'ring-brand-500', 'border-brand-500', 'text-white'));
    b.classList.add('ring-2', 'ring-brand-500', 'border-brand-500', 'text-white');
    $('#sf-datetime').classList.toggle('hidden', sched !== 'scheduled');
    const dailyWrap = $('#sf-daily-wrap');
    if (dailyWrap) dailyWrap.classList.toggle('hidden', sched !== 'daily');
  }));
  const ytAutoEl = $('#sf-ytauto');
  const keyEl = $('#sf-key');
  if (ytAuto && keyEl) keyEl.required = false;  // yt_auto aktif -> key tak wajib
  if (ytAutoEl) ytAutoEl.addEventListener('change', () => {
    const on = ytAutoEl.checked;
    $('#sf-key-wrap').classList.toggle('hidden', on);
    if (keyEl) keyEl.required = !on && !isEdit;
    const pw = $('#sf-yt-privacy-wrap');
    if (pw) pw.classList.toggle('hidden', !on);
    const kw = $('#sf-yttpl-wrap');
    if (kw) kw.classList.toggle('hidden', !on);
    const cw = $('#sf-ytchannel-wrap');
    if (cw) cw.classList.toggle('hidden', !on);
  });
  // Isi dropdown "setelan siaran sebelumnya" PER CHANNEL — render instan dari
  // cache (keyed per akun), lalu disegarkan diam-diam di latar belakang.
  if (ytConnected && $('#sf-yttpl')) {
    let curTpl = isEdit ? (stream.yt_template_id || '') : '';
    const renderTplOptions = (items) => {
      const sel = $('#sf-yttpl');
      if (!sel || !sel.isConnected) return;
      if (!items.length) {
        sel.innerHTML = '<option value="">(Belum ada siaran — buat dulu 1 siaran di YouTube Studio)</option>';
        return;
      }
      const wanted = sel.value || curTpl;  // pertahankan pilihan saat refresh
      const opts = [];
      const selfId = isEdit ? stream.id : 0;
      items.forEach((it) => {
        // Stream key (ingest) sudah dipakai kartu lain -> sembunyikan supaya
        // tidak terjadi key duplikat; kecuali pilihan tersimpan stream ini.
        if (it.key_in_use_stream_id && it.key_in_use_stream_id !== selfId && it.id !== wanted) return;
        const d = it.time ? new Date(it.time).toLocaleString('id-ID', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
        const tag = (it.stream_name ? ` · ${it.stream_name}` : '') + (d ? ` · ${d}` : '');
        const otherUse = it.in_use_by && it.in_use_stream_id !== selfId
          ? ` — setelan '${it.in_use_by}'` : '';
        opts.push(`<option value="${it.id}" data-privacy="${escapeHtml(it.privacy || '')}" ${it.id === wanted ? 'selected' : ''}>${escapeHtml(it.title || it.id)}${escapeHtml(tag)}${escapeHtml(otherUse)}</option>`);
      });
      if (wanted && !items.some((i) => i.id === wanted)) {
        opts.push(`<option value="${wanted}" selected>(setelan tersimpan — ${escapeHtml(wanted)})</option>`);
      }
      if (!opts.length) {
        sel.innerHTML = '<option value="">(Semua stream key sudah dipakai kartu lain — buat key baru di YouTube Studio)</option>';
        return;
      }
      sel.innerHTML = opts.join('');
      sel.dispatchEvent(new Event('change'));
    };
    const selAcctId = () => parseInt(($('#sf-ytchannel') || {}).value, 10)
      || (ytAccounts[0] && ytAccounts[0].id) || 0;
    const loadTpls = () => {
      const aid = selAcctId();
      if (!aid) return;
      const sel = $('#sf-yttpl');
      const cached = state.ytBroadcasts && state.ytBroadcasts[aid];
      if (cached) renderTplOptions(cached);
      else if (sel) sel.innerHTML = '<option value="">Memuat daftar siaran…</option>';
      api(`/youtube/broadcasts?account_id=${aid}`)
        .then((items) => {
          (state.ytBroadcasts = state.ytBroadcasts || {})[aid] = items;
          // Jangan timpa render bila user sudah pindah channel.
          if (selAcctId() === aid) renderTplOptions(items);
        })
        .catch(() => {
          if (sel && sel.isConnected && selAcctId() === aid && !cached) {
            sel.innerHTML = `<option value="${curTpl}">${curTpl ? 'Pakai setelan tersimpan' : '(gagal memuat daftar)'}</option>`;
          }
        });
    };
    loadTpls();
    const chSel = $('#sf-ytchannel');
    if (chSel) chSel.addEventListener('change', () => {
      curTpl = '';  // setelan channel lama tak berlaku di channel baru
      loadTpls();
    });
    // Privasi mengikuti setelan siaran yang dipilih.
    $('#sf-yttpl').addEventListener('change', () => {
      const opt = $('#sf-yttpl').selectedOptions[0];
      if (opt && opt.dataset.privacy && $('#sf-ytprivacy')) $('#sf-ytprivacy').value = opt.dataset.privacy;
    });
  }
  $$('.source-btn').forEach((b) => b.addEventListener('click', () => {
    src = b.dataset.source;
    $$('.source-btn').forEach((x) => x.classList.remove('ring-2', 'ring-brand-500', 'border-brand-500', 'text-white'));
    b.classList.add('ring-2', 'ring-brand-500', 'border-brand-500', 'text-white');
    $('#sf-video-wrap').classList.toggle('hidden', src !== 'video');
    $('#sf-playlist-wrap').classList.toggle('hidden', src !== 'playlist');
    updateAutomaticTitle();
  }));
  $('#sf-key-toggle').addEventListener('click', () => {
    const inp = $('#sf-key');
    inp.type = inp.type === 'password' ? 'text' : 'password';
  });
  // Auto-extend hanya bermakna bila durasi terisi (tanpa durasi = 24/7).
  const syncExtend = () => {
    const noDur = !($('#sf-duration').value.trim());
    $('#sf-extend-wrap').classList.toggle('opacity-50', noDur);
    $('#sf-extend').disabled = noDur;
  };
  $('#sf-duration').addEventListener('input', syncExtend);
  syncExtend();

  $('#stream-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const title = $('#sf-title').value.trim();
    const key = $('#sf-key').value.trim();
    const rtmp_url = $('#sf-rtmp').value.trim();
    const loop = $('#sf-loop').checked;
    const startVal = $('#sf-start') ? $('#sf-start').value : '';
    const dailyVal = $('#sf-daily') ? $('#sf-daily').value : '';
    const durRaw = $('#sf-duration') ? $('#sf-duration').value.trim() : '';
    const durVal = parseInt(durRaw, 10);
    const ytAutoOn = !!(ytConnected && $('#sf-ytauto') && $('#sf-ytauto').checked);

    if (!isEdit && !ytAutoOn && !key) { toast('Stream key wajib diisi.', 'warn'); return; }
    if (sched === 'scheduled' && !startVal) { toast('Pilih tanggal & jam mulai.', 'warn'); return; }
    if (sched === 'daily' && !dailyVal) { toast('Pilih jam mulai harian.', 'warn'); return; }
    if (durRaw && (!Number.isFinite(durVal) || durVal < 1)) { toast('Durasi minimal 1 menit, atau kosongkan.', 'warn'); return; }
    // Seluruh pembangunan payload di dalam try: exception JS kecil pun tampil
    // sebagai toast, bukan mati diam-diam (form tampak "tersimpan" padahal tidak).
    const submitBtn = $('#stream-form button[type="submit"]');
    try {
      const payload = {
        title,
        source_type: src,
        rtmp_url,
        loop,
        auto_extend: !!(durRaw && $('#sf-extend') && $('#sf-extend').checked),
        schedule_type: sched,
        start_at: sched === 'scheduled' ? isoFromLocal(startVal) : null,
        daily_time: sched === 'daily' ? hhmmLocalToUtc(dailyVal) : null,
        duration_minutes: (durRaw && durVal >= 1) ? durVal : null,
        yt_auto: ytAutoOn,
        yt_privacy: ytAutoOn ? (($('#sf-ytprivacy') || {}).value || 'public') : 'public',
      };
      if (ytAutoOn) {
        payload.yt_template_id = (($('#sf-yttpl') || {}).value) || null;
        payload.youtube_account_id = parseInt(($('#sf-ytchannel') || {}).value, 10) || null;
      } else {
        payload.youtube_account_id = null;
      }
      if (src === 'playlist') {
        const pid = parseInt($('#sf-playlist').value, 10);
        if (!pid) { toast('Pilih playlist.', 'warn'); return; }
        payload.playlist_id = pid;
      } else {
        const vid = parseInt($('#sf-video').value, 10);
        if (!vid) { toast('Pilih video.', 'warn'); return; }
        payload.video_id = vid;
      }
      if (key) payload.stream_key = key;

      submitBtn.disabled = true;
      if (isEdit) {
        await api(`/streams/${stream.id}`, { method: 'PATCH', body: payload });
        toast('Stream diperbarui.', 'success');
      } else {
        if (!payload.stream_key && !payload.yt_auto) { toast('Stream key wajib diisi.', 'warn'); submitBtn.disabled = false; return; }
        await api('/streams', { method: 'POST', body: payload });
        toast('Stream dibuat & dijalankan.', 'success');
      }
      state.ytBroadcasts = {};
      closeModal();
      refreshData();
    } catch (err) {
      toast(err.message || 'Gagal menyimpan stream.', 'error');
      submitBtn.disabled = false;
    }
  });
}

/* ----------------------------------------------------------------- logs modal */
function openLogsModal(stream) {
  if (!stream) return;
  openModal(`${modalHeader('Log Stream', escapeHtml(stream.title))}
    <div class="p-5">
      <div class="flex items-center justify-between mb-2">
        <span class="text-xs text-slate-400">Output FFmpeg (terbaru)</span>
        <button id="log-refresh" class="btn-ghost text-xs"><i data-lucide="refresh-cw" class="w-3.5 h-3.5"></i> Muat ulang</button>
      </div>
      <pre id="log-box" class="log-box">Memuat…</pre>
    </div>`, { size: 'max-w-2xl' });
  const load = async () => {
    try {
      const d = await api(`/streams/${stream.id}/logs`);
      const box = $('#log-box');
      if (!box) return;
      box.textContent = (d && d.logs) ? d.logs : '(belum ada log)';
      box.scrollTop = box.scrollHeight;
    } catch (e) { const box = $('#log-box'); if (box) box.textContent = e.message; }
  };
  $('#log-refresh').addEventListener('click', load);
  load();
}

/* ----------------------------------------------------------------- playlist modals */
async function reloadPlaylistModal(id) {
  try {
    const p = await api(`/playlists/${id}`);
    openPlaylistModal(p);
    refreshData();
  } catch (err) { toast(err.message, 'error'); }
}

function openPlaylistModal(playlist = null) {
  if (!playlist) {
    openModal(`${modalHeader('Buat Playlist', 'Beri nama playlist baru.')}
      <form id="pl-create-form" class="p-5 space-y-4">
        <div>
          <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Nama playlist</label>
          <input id="pl-name" class="input" required maxlength="200" placeholder="mis. Lofi Mix 24/7" />
        </div>
        <div class="flex justify-end gap-2">
          <button type="button" class="btn-ghost" data-close="1">Batal</button>
          <button type="submit" class="btn-primary"><i data-lucide="plus" class="w-4 h-4"></i> Buat</button>
        </div>
      </form>`, { size: 'max-w-md' });
    setTimeout(() => { const i = $('#pl-name'); if (i) i.focus(); }, 50);
    $('#pl-create-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const name = $('#pl-name').value.trim();
      if (!name) return;
      try {
        const p = await api('/playlists', { method: 'POST', body: { name } });
        toast('Playlist dibuat.', 'success');
        reloadPlaylistModal(p.id);
      } catch (err) { toast(err.message, 'error'); }
    });
    return;
  }

  const p = playlist;
  const addedMediaIds = new Set(p.items.map((it) => it.video_id));
  const readyMedia = state.videos.filter((v) => v.status === 'ready' && !addedMediaIds.has(v.id));
  const videoOptions = readyMedia.filter((v) => v.media_type !== 'audio')
    .map((v) => `<option value="${v.id}">${escapeHtml(v.display_name)}</option>`).join('')
    || '<option value="">(semua video sudah ditambahkan)</option>';
  const audioOptions = readyMedia.filter((v) => v.media_type === 'audio')
    .map((v) => `<option value="${v.id}">${escapeHtml(v.display_name)}</option>`).join('')
    || '<option value="">(semua musik sudah ditambahkan)</option>';
  // Resolusi dominan antar-video (untuk menandai yang berbeda -> pemicu encode).
  const resCounts = {};
  p.items.forEach((it) => { if (it.media_type !== 'audio' && !it.missing && it.resolution) resCounts[it.resolution] = (resCounts[it.resolution] || 0) + 1; });
  const domRes = Object.entries(resCounts).sort((a, b) => b[1] - a[1])[0]?.[0] || '';

  const videoItems = p.items.filter((it) => (it.media_type || 'video') !== 'audio');
  const audioItems = p.items.filter((it) => (it.media_type || 'video') === 'audio');
  const renderItems = (items, mediaType) => items.length ? items.map((it, idx) => {
    const isAudio = mediaType === 'audio';
    const codec = isAudio ? (it.audio_codec || '') : (it.video_codec || '');
    const resMismatch = !isAudio && it.resolution && domRes && it.resolution !== domRes;
    const meta = [];
    if (!isAudio && it.resolution) meta.push(`<span class="${resMismatch ? 'text-amber-300 font-medium' : ''}">${it.resolution}</span>`);
    if (codec) meta.push(`<span class="uppercase">${escapeHtml(codec)}</span>`);
    meta.push(fmtDuration(it.duration));
    return `
    <div class="flex items-center gap-2 bg-white/5 rounded-lg px-2.5 py-2">
      <span class="text-[11px] text-slate-500 w-5 text-center">${idx + 1}</span>
      <i data-lucide="${isAudio ? 'music' : 'film'}" class="w-4 h-4 shrink-0 ${it.missing ? 'text-rose-400' : (isAudio ? 'text-violet-300' : 'text-slate-300')}"></i>
      <div class="flex-1 min-w-0">
        <p class="text-sm line-clamp-1 ${it.missing ? 'text-rose-300' : ''}" title="${escapeHtml(it.display_name)}">${escapeHtml(it.display_name)}</p>
        <p class="text-[10px] text-slate-500 mt-0.5">${it.missing ? 'file hilang di disk' : meta.join(' · ')}</p>
      </div>
      <button class="btn-icon" title="Naik" data-pl-act="up" data-pl-type="${mediaType}" data-item="${it.id}" ${idx === 0 ? 'disabled' : ''}><i data-lucide="chevron-up" class="w-4 h-4"></i></button>
      <button class="btn-icon" title="Turun" data-pl-act="down" data-pl-type="${mediaType}" data-item="${it.id}" ${idx === items.length - 1 ? 'disabled' : ''}><i data-lucide="chevron-down" class="w-4 h-4"></i></button>
      <button class="btn-icon" title="Hapus" data-pl-act="remove" data-item="${it.id}"><i data-lucide="x" class="w-4 h-4"></i></button>
    </div>`;
  }).join('') : '<p class="text-[11px] text-slate-500 text-center py-3">Belum ada media.</p>';
  const videoItemsHtml = renderItems(videoItems, 'video');
  const audioItemsHtml = renderItems(audioItems, 'audio');

  const modeBanner = p.item_count ? (p.stream_mode === 'copy'
    ? `<div class="flex items-start gap-2 text-[11px] bg-emerald-500/10 border border-emerald-500/20 rounded-lg p-2.5 text-emerald-200">
         <i data-lucide="feather" class="w-4 h-4 shrink-0 mt-0.5"></i>
         <div><b>Mode ringan — tanpa re-encode.</b> ${escapeHtml(p.stream_mode_hint || '')}</div>
       </div>`
    : `<div class="flex items-start gap-2 text-[11px] bg-sky-500/10 border border-sky-500/20 rounded-lg p-2.5 text-sky-200">
         <i data-lucide="cpu" class="w-4 h-4 shrink-0 mt-0.5"></i>
         <div><b>Mode encode ulang.</b> ${escapeHtml(p.stream_mode_hint || '')}<span class="block mt-1 text-slate-400">Tips agar ringan: gunakan video H.264 dengan resolusi yang sama.</span></div>
       </div>`) : '';

  openModal(`${modalHeader('Kelola Playlist', 'Ikuti langkah sederhana di bawah untuk menyiapkan siaran.')}
    <div class="p-5 space-y-4">
      <div class="grid grid-cols-2 gap-2 text-center">
        <div class="rounded-lg bg-sky-500/10 border border-sky-500/15 py-2"><p class="text-[10px] text-sky-300 uppercase tracking-wide">Tampilan</p><p class="text-sm font-semibold mt-0.5">${p.video_count} Video</p></div>
        <div class="rounded-lg bg-violet-500/10 border border-violet-500/15 py-2"><p class="text-[10px] text-violet-300 uppercase tracking-wide">Audio latar</p><p class="text-sm font-semibold mt-0.5">${p.audio_count} Musik</p></div>
      </div>

      <div class="flex items-end gap-2">
        <div class="flex-1">
          <label class="block text-xs font-medium text-slate-400 mb-1.5">Nama playlist</label>
          <input id="pl-rename" class="input" value="${escapeHtml(p.name)}" maxlength="200" />
        </div>
        <button id="pl-rename-btn" class="btn-soft" title="Simpan nama"><i data-lucide="save" class="w-4 h-4"></i> Simpan</button>
      </div>

      <div class="rounded-xl bg-white/5 border border-white/5 p-3">
        <p class="text-xs font-semibold text-slate-200"><span class="inline-grid place-items-center w-5 h-5 rounded-full bg-brand-500 text-white mr-1.5">1</span> Tambahkan media</p>
        <p class="text-[11px] text-slate-500 mt-1 mb-2">Video menjadi tampilan siaran. Musik menjadi audio latar.</p>
        <div class="grid grid-cols-2 gap-2">
          <div>
            <label class="block text-[11px] font-medium text-sky-300 mb-1"><i data-lucide="film" class="w-3 h-3 inline"></i> Video</label>
            <div class="flex gap-1.5">
              <select id="pl-add-video" class="input flex-1 min-w-0">${videoOptions}</select>
              <button id="pl-add-video-btn" class="btn-primary shrink-0 px-2.5" title="Tambah video"><i data-lucide="plus" class="w-4 h-4"></i></button>
            </div>
          </div>
          <div>
            <label class="block text-[11px] font-medium text-violet-300 mb-1"><i data-lucide="music" class="w-3 h-3 inline"></i> Musik</label>
            <div class="flex gap-1.5">
              <select id="pl-add-audio" class="input flex-1 min-w-0">${audioOptions}</select>
              <button id="pl-add-audio-btn" class="btn-primary shrink-0 px-2.5" title="Tambah musik"><i data-lucide="plus" class="w-4 h-4"></i></button>
            </div>
          </div>
        </div>
      </div>

      <div>
        <div class="flex items-center justify-between mb-1.5"><label class="text-xs font-semibold text-slate-200"><span class="inline-grid place-items-center w-5 h-5 rounded-full bg-brand-500 text-white mr-1.5">2</span> Atur urutan putar</label><span class="text-[10px] text-slate-500">${p.item_count} item · ${fmtDuration(p.total_duration)}</span></div>
        <p class="text-[11px] text-slate-500 mb-2">Video dan musik diputar di loop terpisah. Atur urutan masing-masing dengan panah, atau × untuk menghapus.</p>
        <div class="space-y-3 max-h-64 overflow-y-auto pr-1">
          <div><p class="text-[11px] font-medium text-sky-300 mb-1.5"><i data-lucide="film" class="w-3.5 h-3.5 inline"></i> Urutan video (tampilan)</p><div class="space-y-1.5">${videoItemsHtml}</div></div>
          <div><p class="text-[11px] font-medium text-violet-300 mb-1.5"><i data-lucide="music" class="w-3.5 h-3.5 inline"></i> Urutan musik (audio latar)</p><div class="space-y-1.5">${audioItemsHtml}</div></div>
        </div>
      </div>

      ${modeBanner}

      <div class="flex justify-between items-center pt-1 border-t border-white/5">
        <p class="text-[11px] text-slate-500"><b class="text-slate-300">3.</b> Setelah siap, mulai stream.</p>
        <div class="flex gap-2"><button class="btn-ghost" data-close="1">Tutup</button><button class="btn-primary" data-action="playlist-stream" data-id="${p.id}" ${p.ready ? '' : 'disabled'}><i data-lucide="signal" class="w-4 h-4"></i> Streamkan</button></div>
      </div>
    </div>`, { size: 'max-w-lg' });

  $('#pl-rename-btn').addEventListener('click', async () => {
    const name = $('#pl-rename').value.trim();
    if (!name) return;
    try { await api(`/playlists/${p.id}`, { method: 'PATCH', body: { name } }); toast('Nama disimpan.', 'success'); reloadPlaylistModal(p.id); }
    catch (err) { toast(err.message, 'error'); }
  });
  const addItem = async (selId) => {
    const vid = parseInt($(selId).value, 10);
    if (!vid) { toast('Pilih media dahulu.', 'warn'); return; }
    try { await api(`/playlists/${p.id}/items`, { method: 'POST', body: { video_id: vid } }); reloadPlaylistModal(p.id); }
    catch (err) { toast(err.message, 'error'); }
  };
  $('#pl-add-video-btn').addEventListener('click', () => addItem('#pl-add-video'));
  $('#pl-add-audio-btn').addEventListener('click', () => addItem('#pl-add-audio'));
  $$('[data-pl-act]').forEach((b) => b.addEventListener('click', async () => {
    const act = b.dataset.plAct;
    const itemId = parseInt(b.dataset.item, 10);
    try {
      if (act === 'remove') {
        await api(`/playlists/${p.id}/items/${itemId}`, { method: 'DELETE' });
      } else {
        const mediaType = b.dataset.plType;
        const ids = p.items.map((x) => x.id);
        const typeIndices = p.items.reduce((indices, item, index) => {
          if ((item.media_type || 'video') === mediaType) indices.push(index);
          return indices;
        }, []);
        const typeIds = typeIndices.map((index) => ids[index]);
        const i = typeIds.indexOf(itemId);
        const j = act === 'up' ? i - 1 : i + 1;
        if (j < 0 || j >= typeIds.length) return;
        [typeIds[i], typeIds[j]] = [typeIds[j], typeIds[i]];
        typeIndices.forEach((index, typeIndex) => { ids[index] = typeIds[typeIndex]; });
        await api(`/playlists/${p.id}/reorder`, { method: 'POST', body: { item_ids: ids } });
      }
      reloadPlaylistModal(p.id);
    } catch (err) { toast(err.message, 'error'); }
  }));
}

async function openAddToPlaylistModal(video) {
  if (!video) return;
  if (!state.playlists.length) {
    toast('Belum ada playlist. Buat playlist dahulu.', 'warn');
    openPlaylistModal(null);
    return;
  }
  const options = state.playlists.map((p) => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join('');
  openModal(`${modalHeader('Tambah ke Playlist', escapeHtml(video.display_name))}
    <form id="atp-form" class="p-5 space-y-4">
      <div>
        <label class="block text-xs font-medium text-slate-400 mb-1.5 req">Pilih playlist</label>
        <select id="atp-select" class="input">${options}</select>
      </div>
      <div class="flex justify-end gap-2">
        <button type="button" class="btn-ghost" data-close="1">Batal</button>
        <button type="submit" class="btn-primary"><i data-lucide="list-plus" class="w-4 h-4"></i> Tambah</button>
      </div>
    </form>`, { size: 'max-w-md' });
  $('#atp-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const pid = parseInt($('#atp-select').value, 10);
    try {
      await api(`/playlists/${pid}/items`, { method: 'POST', body: { video_id: video.id } });
      toast('Ditambahkan ke playlist.', 'success');
      closeModal();
      refreshData();
    } catch (err) { toast(err.message, 'error'); }
  });
}

/* ------------------------------------------------------------- cleanup */
const CLEANUP_LABELS = {
  failed_uploads: { label: 'Upload/unduh gagal', icon: 'file-x', color: 'text-rose-300' },
  orphan_media: { label: 'File media yatim', icon: 'film', color: 'text-amber-300' },
  orphan_thumbnails: { label: 'Thumbnail yatim', icon: 'image-off', color: 'text-amber-300' },
  orphan_playlist_files: { label: 'File playlist yatim', icon: 'list-x', color: 'text-amber-300' },
  orphan_logs: { label: 'Log stream terhapus', icon: 'scroll-text', color: 'text-slate-300' },
  temp_dirs: { label: 'Folder sementara', icon: 'folder-x', color: 'text-slate-300' },
};

function renderCleanupReport(report) {
  if (!report) return '<p class="text-sm text-slate-500">Belum ada laporan.</p>';
  const cats = report.categories || {};
  const names = Object.keys(cats).filter((k) => (cats[k].count || 0) > 0);
  const total = report.total_items || 0;
  const freed = fmtBytes(report.freed_bytes || 0);
  const head = `
    <div class="flex items-center justify-between mb-3">
      <div>
        <p class="text-2xl font-extrabold tabular-nums">${total}</p>
        <p class="text-xs text-slate-500">item ${report.dry_run ? 'dapat dibersihkan' : 'dibersihkan'}</p>
      </div>
      <div class="text-right">
        <p class="text-2xl font-extrabold tabular-nums text-emerald-300">${freed}</p>
        <p class="text-xs text-slate-500">ruang ${report.dry_run ? 'akan bebas' : 'dibebaskan'}</p>
      </div>
    </div>`;
  if (!names.length) {
    return head + '<div class="rounded-xl bg-emerald-500/10 border border-emerald-500/20 p-3 text-sm text-emerald-200 flex items-center gap-2"><i data-lucide="check-circle" class="w-4 h-4"></i>Tidak ada sampah. Semuanya bersih.</div>';
  }
  const rows = names.map((k) => {
    const meta = CLEANUP_LABELS[k] || { label: k, icon: 'trash-2', color: 'text-slate-300' };
    const c = cats[k];
    return `
      <div class="flex items-center justify-between rounded-xl bg-white/5 border border-white/10 px-3 py-2">
        <div class="flex items-center gap-2 min-w-0">
          <i data-lucide="${meta.icon}" class="w-4 h-4 ${meta.color} shrink-0"></i>
          <span class="text-sm truncate">${meta.label}</span>
        </div>
        <div class="text-right shrink-0 pl-3">
          <span class="text-sm font-semibold tabular-nums">${c.count}</span>
          <span class="text-xs text-slate-500 ml-1">${fmtBytes(c.bytes || 0)}</span>
        </div>
      </div>`;
  }).join('');
  const skipped = (report.skipped_active || []).length
    ? `<p class="mt-2 text-[11px] text-slate-500 flex items-center gap-1"><i data-lucide="shield-check" class="w-3.5 h-3.5 text-emerald-400"></i>${report.skipped_active.length} item milik stream aktif dilindungi (tidak disentuh).</p>`
    : '';
  return head + `<div class="space-y-2">${rows}</div>${skipped}`;
}

async function refreshCleanupBody(mode) {
  const body = $('#cleanup-body');
  if (!body) return;
  body.innerHTML = '<div class="py-8 text-center text-slate-500 text-sm"><i data-lucide="loader-2" class="w-5 h-5 animate-spin inline"></i><p class="mt-2">Memindai…</p></div>';
  icons();
  try {
    let report;
    if (mode === 'preview') {
      const r = await api('/maintenance/cleanup/preview');
      report = r.report;
    } else if (mode === 'run') {
      const r = await api('/maintenance/cleanup/run', { method: 'POST' });
      report = r.report;
      const n = report.total_items || 0;
      toast(n ? `Dibersihkan: ${n} item (${fmtBytes(report.freed_bytes || 0)}).` : 'Sudah bersih, tidak ada yang dihapus.', 'success');
      refreshData();
    } else {
      const r = await api('/maintenance/cleanup/status');
      report = r.last_report;
      if (!report) { report = (await api('/maintenance/cleanup/preview')).report; }
    }
    body.innerHTML = renderCleanupReport(report);
    icons();
  } catch (err) {
    body.innerHTML = `<p class="text-sm text-rose-400">${err.message}</p>`;
  }
}

async function openCleanupModal() {
  let cfg = {};
  try { cfg = (await api('/maintenance/cleanup/status')).config || {}; } catch { /* ignore */ }
  const auto = cfg.enabled
    ? `Otomatis tiap <b>${cfg.interval_minutes}</b> menit`
    : 'Otomatis <b>nonaktif</b>';
  openModal(`
    <div class="p-6">
      <div class="flex items-start justify-between mb-4">
        <div class="flex items-center gap-3">
          <div class="h-10 w-10 rounded-xl bg-emerald-500/15 grid place-items-center">
            <i data-lucide="brush-cleaning" class="w-5 h-5 text-emerald-400"></i>
          </div>
          <div>
            <h3 class="text-lg font-bold">Pembersihan Sampah</h3>
            <p class="text-xs text-slate-500">Aman untuk stream & jadwal yang aktif</p>
          </div>
        </div>
        <button data-close="1" class="text-slate-500 hover:text-slate-300"><i data-lucide="x" class="w-5 h-5"></i></button>
      </div>

      <div class="rounded-xl bg-white/5 border border-white/10 p-3 mb-4 text-[11px] text-slate-400 space-y-1">
        <p class="flex items-center gap-1.5"><i data-lucide="clock" class="w-3.5 h-3.5 text-brand-400"></i>${auto}.</p>
        <p class="flex items-center gap-1.5"><i data-lucide="shield-check" class="w-3.5 h-3.5 text-emerald-400"></i>Stream berjalan, jadwal, & file yang masih dipakai tidak akan diganggu.</p>
        <p class="flex items-center gap-1.5"><i data-lucide="hourglass" class="w-3.5 h-3.5 text-amber-400"></i>Record gagal disimpan ${cfg.error_retention_hours || 24} jam; file yatim baru dihapus setelah ${cfg.orphan_grace_hours || 2} jam.</p>
      </div>

      <div id="cleanup-body" class="min-h-[80px]"></div>

      <div class="flex items-center gap-2 mt-5">
        <button id="cleanup-preview" class="btn-ghost flex-1 justify-center">
          <i data-lucide="search" class="w-4 h-4"></i><span>Pratinjau</span>
        </button>
        <button id="cleanup-run" class="btn-primary flex-1 justify-center">
          <i data-lucide="trash-2" class="w-4 h-4"></i><span>Bersihkan Sekarang</span>
        </button>
      </div>
    </div>
  `, { size: 'max-w-md' });

  refreshCleanupBody('status');
  $('#cleanup-preview').addEventListener('click', () => refreshCleanupBody('preview'));
  $('#cleanup-run').addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    await refreshCleanupBody('run');
    btn.disabled = false;
  });
}

/* ----------------------------------------------------------------- boot */
function switchTab(name) {
  document.querySelectorAll('.tab-panel').forEach((el) => el.classList.add('hidden'));
  const panel = document.getElementById('tab-' + name);
  if (panel) panel.classList.remove('hidden');

  document.querySelectorAll('.tab-btn').forEach((btn) => {
    const active = btn.dataset.tab === name;
    btn.classList.toggle('bg-brand-600', active);
    btn.classList.toggle('text-white', active);
    btn.classList.toggle('shadow-sm', active);
    btn.classList.toggle('text-slate-400', !active);
    btn.classList.toggle('hover:bg-white/5', !active);
    btn.classList.toggle('hover:text-slate-200', !active);
  });

  if (name === 'stream') renderStreams();
  else if (name === 'playlist') renderPlaylists();
  else if (name === 'media') {
    renderVideos();
    switchMediaSubtab(state.mediaTab);
  } else if (name === 'render') renderRenderTab();
}


function switchMediaSubtab(name) {
  state.mediaTab = name;
  document.querySelectorAll('.media-panel').forEach((el) => el.classList.add('hidden'));
  const panel = document.getElementById('media-panel-' + name);
  if (panel) panel.classList.remove('hidden');

  document.querySelectorAll('.media-tab-btn').forEach((btn) => {
    const active = btn.dataset.mediaTab === name;
    btn.classList.toggle('bg-brand-600', active);
    btn.classList.toggle('text-white', active);
    btn.classList.toggle('shadow-sm', active);
    btn.classList.toggle('text-slate-400', !active);
    btn.classList.toggle('hover:bg-white/5', !active);
    btn.classList.toggle('hover:text-slate-200', !active);
  });
}


function bindGlobalEvents() {
  $('#auth-form').addEventListener('submit', onAuthSubmit);
  $('#auth-toggle-pass').addEventListener('click', () => {
    const p = $('#auth-password');
    p.type = p.type === 'password' ? 'text' : 'password';
  });
  $('#btn-logout').addEventListener('click', () => handleLogout());
  $('#btn-upload').addEventListener('click', openUploadModal);
  $('#btn-gdrive').addEventListener('click', openGDriveModal);
  $('#btn-new-stream').addEventListener('click', () => openStreamModal());
  $('#btn-new-playlist').addEventListener('click', () => openPlaylistModal(null));
  const ytBtn = $('#btn-youtube');
  if (ytBtn) ytBtn.addEventListener('click', openYouTubeModal);
  const rBtn = $('#btn-render');
  if (rBtn) rBtn.addEventListener('click', doRender);
  ['render-video', 'render-audio', 'render-mult'].forEach((id) => {
    const el = $('#' + id);
    if (el) {
      el.addEventListener('input', updateRenderEstimate);
      el.addEventListener('change', updateRenderEstimate);
    }
  });

  // --- Search binding: debounce + clear button + Esc ---
  const _searchMap = {
    'search-streams':   { key: 'streams',   render: () => renderStreams() },
    'search-playlists': { key: 'playlists', render: () => renderPlaylists() },
    'search-videos':    { key: 'videos',    render: () => renderVideos() },
  };
  const _searchTimers = {};
  function _toggleClear(inputId, show) {
    const btn = document.querySelector(`.search-clear[data-clear="${inputId}"]`);
    if (btn) btn.classList.toggle('hidden', !show);
  }
  function _clearSearch(inputId) {
    const cfg = _searchMap[inputId];
    if (!cfg) return;
    const inp = $('#' + inputId);
    if (inp) inp.value = '';
    state.search[cfg.key] = '';
    _toggleClear(inputId, false);
    cfg.render();
  }
  Object.entries(_searchMap).forEach(([inputId, cfg]) => {
    const inp = $('#' + inputId);
    if (!inp) return;
    inp.addEventListener('input', (e) => {
      const val = e.target.value;
      state.search[cfg.key] = val;
      _toggleClear(inputId, !!val);
      clearTimeout(_searchTimers[inputId]);
      _searchTimers[inputId] = setTimeout(() => cfg.render(), 120);
    });
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { e.preventDefault(); _clearSearch(inputId); inp.blur(); }
    });
  });
  document.querySelectorAll('.search-clear').forEach((btn) => {
    btn.addEventListener('click', () => _clearSearch(btn.dataset.clear));
  });

  document.querySelectorAll('.tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });
  document.querySelectorAll('.media-tab-btn').forEach((btn) => {
    btn.addEventListener('click', () => switchMediaSubtab(btn.dataset.mediaTab));
  });
}

document.addEventListener('DOMContentLoaded', () => {
  bindGlobalEvents();
  switchTab('stream');
  icons();
  initAuth();
});
