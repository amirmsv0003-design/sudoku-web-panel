/* Sudoku web panel — shared helpers + page controllers. */
'use strict';

const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';

function t(key, vars) {
  let s = (window.I18N && window.I18N[key]) || key;
  if (vars) {
    for (const k in vars) s = s.split('{' + k + '}').join(vars[k]);
  }
  return s;
}

async function api(path, opts = {}) {
  const init = {
    method: opts.method || (opts.body ? 'POST' : 'GET'),
    headers: { 'Accept': 'application/json' },
    credentials: 'same-origin'
  };
  if (opts.body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  if (init.method !== 'GET') init.headers['X-CSRF-Token'] = CSRF;
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch (e) { data = { ok: false, error: 'invalid response' }; }
  if (res.status === 401 && !opts.skipAuthRedirect) {
    location.href = '/login';
    throw new Error('unauthorized');
  }
  if (!res.ok || (data && data.ok === false)) {
    const err = new Error((data && data.error) || ('HTTP ' + res.status));
    err.data = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

/* ── formatting (mirrors the bash fmt_* helpers) ─────────────────────────── */
function fmtBytes(n) {
  n = Number(n) || 0;
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let scaled = Math.floor(Math.abs(n) * 100);
  let unit = 0;
  while (scaled >= 102400 && unit < 5) { scaled = Math.floor(scaled / 1024); unit++; }
  if (unit === 0) return n + ' B';
  return Math.floor(scaled / 100) + '.' + String(scaled % 100).padStart(2, '0') + ' ' + units[unit];
}

function fmtDBytes(n) {
  n = Number(n) || 0;
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let scaled = Math.floor(Math.abs(n) * 100);
  let unit = 0;
  while (scaled >= 100000 && unit < 5) { scaled = Math.floor(scaled / 1000); unit++; }
  if (unit === 0) return n + ' B';
  return Math.floor(scaled / 100) + '.' + String(scaled % 100).padStart(2, '0') + ' ' + units[unit];
}

function fmtRate(n) { return fmtBytes(n) + '/s'; }

function fmtMbps(n) {
  const bits = Math.floor((Number(n) || 0) * 8 * 10 / 1000000);
  return Math.floor(bits / 10) + '.' + (bits % 10) + ' Mbps';
}

function fmtDuration(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return d + 'd ' + h + 'h ' + m + 'm';
  if (h) return h + 'h ' + m + 'm';
  if (m) return m + 'm';
  return sec + 's';
}

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function $(sel) { return document.querySelector(sel); }
function $$(sel) { return Array.from(document.querySelectorAll(sel)); }

/* ── toasts ──────────────────────────────────────────────────────────────── */
function toast(message, type = 'info', ms = 3600) {
  const root = $('#toasts');
  if (!root) return;
  const el = document.createElement('div');
  el.className = 'toast toast-' + type;
  el.textContent = message;
  root.appendChild(el);
  requestAnimationFrame(() => el.classList.add('show'));
  setTimeout(() => {
    el.classList.remove('show');
    setTimeout(() => el.remove(), 350);
  }, ms);
}

/* ── modals ──────────────────────────────────────────────────────────────── */
function openModal(title, bodyHTML) {
  const root = $('#modal-root');
  const overlay = document.createElement('div');
  overlay.className = 'modal-overlay';
  overlay.innerHTML =
    '<div class="modal" role="dialog" aria-modal="true">' +
    '<div class="modal-head"><h3>' + esc(title) + '</h3>' +
    '<button class="btn btn-ghost modal-x" type="button">✕</button></div>' +
    '<div class="modal-body">' + bodyHTML + '</div></div>';
  root.appendChild(overlay);
  const close = () => overlay.remove();
  overlay.querySelector('.modal-x').addEventListener('click', close);
  overlay.addEventListener('click', (ev) => { if (ev.target === overlay) close(); });
  return { overlay, close, body: overlay.querySelector('.modal-body') };
}

/* ── clipboard ───────────────────────────────────────────────────────────── */
document.addEventListener('click', async (ev) => {
  const btn = ev.target.closest('[data-copy]');
  if (!btn) return;
  ev.preventDefault();
  const target = document.querySelector(btn.getAttribute('data-copy'));
  if (!target) return;
  const text = (target.value !== undefined && target.value !== null && target.tagName === 'TEXTAREA')
    ? target.value : target.textContent;
  try {
    await navigator.clipboard.writeText(text.trim());
    toast(t('copied'), 'success', 1600);
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text.trim();
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast(t('copied'), 'success', 1600); } catch (e2) { /* ignore */ }
    ta.remove();
  }
});

/* ── logout ──────────────────────────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const btn = $('#logout-btn');
  if (btn) {
    btn.addEventListener('click', async () => {
      try { await api('/api/logout', { body: {} }); } catch (e) { /* ignore */ }
      location.href = '/login';
    });
  }
});

/* ── chart ───────────────────────────────────────────────────────────────── */
function drawChart(canvas, series) {
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || canvas.parentElement.clientWidth || 600;
  const height = canvas.height / dpr || 140;
  canvas.width = Math.max(10, Math.floor(width * dpr));
  canvas.height = Math.floor(height * dpr);
  canvas.style.width = width + 'px';
  canvas.style.height = height + 'px';
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);

  let max = 1;
  series.forEach((s) => s.data.forEach((v) => { if (v > max) max = v; }));
  max *= 1.15;

  // grid + max label
  ctx.strokeStyle = 'rgba(255,255,255,0.07)';
  ctx.fillStyle = 'rgba(255,255,255,0.35)';
  ctx.font = '10px system-ui, sans-serif';
  ctx.lineWidth = 1;
  for (let i = 1; i <= 3; i++) {
    const y = Math.round((height - 18) * i / 3) + 0.5;
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke();
    const label = fmtRate(Math.round(max * (1 - i / 3)));
    ctx.fillText(label, 4, y - 3);
  }

  const len = Math.max(...series.map((s) => s.data.length));
  if (len < 2) return;
  const plotH = height - 18;
  const stepX = width / (len - 1);

  series.forEach((s) => {
    const pts = s.data;
    const yFor = (v) => plotH - (v / max) * (plotH - 4) + 0;
    ctx.beginPath();
    pts.forEach((v, i) => {
      const x = i * stepX, y = yFor(v);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    // area fill
    ctx.lineTo((pts.length - 1) * stepX, plotH);
    ctx.lineTo(0, plotH);
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, 0, 0, plotH);
    grad.addColorStop(0, s.fill);
    grad.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = grad;
    ctx.fill();
    // line
    ctx.beginPath();
    pts.forEach((v, i) => {
      const x = i * stepX, y = yFor(v);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 1.6;
    ctx.stroke();
  });
}

/* ── state badges ────────────────────────────────────────────────────────── */
function stateBadge(state) {
  const map = {
    online: ['ok', 'online'], idle: ['dim', 'idle'], blocked: ['err', 'blocked'],
    exceeded: ['warn', 'exceeded'], active: ['ok', 'active'], pending: ['dim', 'pending']
  };
  const [cls, key] = map[state] || ['dim', state];
  return '<span class="badge badge-' + cls + '">' + esc(t(key)) + '</span>';
}

/* ── jobs ────────────────────────────────────────────────────────────────── */
function watchJob(jobId, { reloadOnDone = true, title } = {}) {
  const m = openModal(title || t('job_log'),
    '<div class="job-state" id="job-state">' + esc(t('job_running')) + '</div>' +
    '<pre class="code-block logs" id="job-log"></pre>');
  let stopped = false;
  const tick = async () => {
    if (stopped) return;
    let job;
    try {
      const d = await api('/api/jobs/' + jobId);
      job = d.job;
    } catch (e) {
      stopped = true;
      return;
    }
    const logEl = document.getElementById('job-log');
    const stateEl = document.getElementById('job-state');
    if (logEl) {
      logEl.textContent = (job.log || []).join('\n');
      logEl.scrollTop = logEl.scrollHeight;
    }
    if (job.state === 'done') {
      stopped = true;
      if (stateEl) stateEl.textContent = t('job_done');
      toast(t('job_done'), 'success');
      if (reloadOnDone) setTimeout(() => location.reload(), 900);
    } else if (job.state === 'failed') {
      stopped = true;
      if (stateEl) stateEl.textContent = t('job_failed') + ': ' + (job.error || '');
      toast(job.error || t('job_failed'), 'error', 6000);
    } else {
      if (stateEl) stateEl.textContent = t('job_running');
      setTimeout(tick, 1000);
    }
  };
  tick();
  return m;
}

async function applyChanges(restartLabel) {
  try {
    await api('/api/users/apply', { body: {} });
    toast(t('success'), 'success', 1500);
    setTimeout(() => location.reload(), 700);
  } catch (e) {
    toast(e.message || t('action_failed'), 'error', 5000);
  }
}

/* ═════════════════════════════════════════════════════════════════════════
   Dashboard
   ═════════════════════════════════════════════════════════════════════════ */
const DashboardPage = {
  timers: [],

  init() {
    this.load();
    this.bandwidth();
    this.usersLive();
    this.timers.push(setInterval(() => this.load(), 3000));
    this.timers.push(setInterval(() => this.bandwidth(), 1000));
    this.timers.push(setInterval(() => this.usersLive(), 5000));
    const apply = $('#apply-btn');
    if (apply) apply.addEventListener('click', () => applyChanges());
    window.addEventListener('resize', () => this.draw());
    this._hist = { rx: [], tx: [] };
  },

  async load() {
    let data;
    try { data = await api('/api/overview'); } catch (e) { return; }
    if (!data.installed) {
      $('#install-hint').hidden = false;
      $('#dash-body').hidden = true;
      return;
    }
    $('#install-hint').hidden = true;
    $('#dash-body').hidden = false;

    const running = data.running;
    $('#ov-state').innerHTML = (running
      ? '<span class="dot dot-ok"></span>' + esc(t('running'))
      : '<span class="dot dot-err"></span>' + esc(t('stopped')));
    $('#ov-uptime').textContent = running
      ? (data.pid ? 'pid ' + data.pid : '') + (data.uptime ? ' · ' + fmtDuration(data.uptime) : '')
      : '';

    $('#ov-mode').textContent = data.mode === 'warp' ? 'WARP' : t('direct');
    $('#ov-listen').textContent = data.listen || (':' + data.port);

    $('#ov-kernel').textContent = 'sudoku ' + (data.kernel || '?');
    $('#ov-dash').textContent = (data.singbox ? 'sing-box ' + data.singbox + ' · ' : '') +
      (data.dash_version ? 'dash v' + data.dash_version : '');

    const u = data.users || {};
    let userText = String(u.count || 0);
    if (u.blocked) userText += ' (' + u.blocked + ' ' + t('blocked') + ')';
    $('#ov-users').textContent = userText;
    let sub = [];
    if (typeof u.online === 'number') sub.push(u.online + ' ' + t('online'));
    if (u.whitelist_off) sub.push(t('whitelist_off'));
    if (!u.capable && !u.count) sub.push(t('single_key'));
    if (data.stats_hint) sub.push(t(data.stats_hint));
    $('#ov-users-sub').textContent = sub.join(' · ');

    const r = data.resources || {};
    $('#ov-cpu').textContent = (r.cpu != null ? r.cpu : '?') + '%';
    $('#ov-res-sub').textContent =
      t('ram') + ' ' + (r.rss_text || '0 B') + ' · ' + t('conns') + ' ' + (r.conns || 0) +
      ' · ' + t('threads') + ' ' + (r.threads || 0) + ' · FD ' + (r.fds || 0);

    const s = data.system || {};
    $('#ov-load').textContent = s.load || '–';
    $('#ov-mem').textContent = t('memory') + ' ' + (s.mem_used_text || '0 B') + ' / ' + (s.mem_total_text || '0 B');

    $('#dirty-banner').hidden = !data.dirty;
  },

  async bandwidth() {
    let d;
    try { d = await api('/api/bandwidth'); } catch (e) { return; }
    $('#bw-rx').textContent = d.rate_rx_text;
    $('#bw-tx').textContent = d.rate_tx_text;
    $('#bw-rx-mbps').textContent = '(' + d.rate_rx_mbps + ')';
    $('#bw-tx-mbps').textContent = '(' + d.rate_tx_mbps + ')';
    $('#bw-tot').textContent = 'RX ' + d.tot_rx_text + ' · TX ' + d.tot_tx_text;
    $('#bw-peak').textContent = 'RX ' + d.peak_rx_text + ' · TX ' + d.peak_tx_text;
    $('#bw-conns').textContent = d.conns;
    const st = $('#bw-state');
    st.textContent = d.running ? t('running') : t('stopped');
    st.className = 'pill ' + (d.running ? 'pill-ok' : 'pill-err');

    this._hist = { rx: d.hist_rx || [], tx: d.hist_tx || [] };
    this.draw();

    const tbody = $('#top-table tbody');
    const rows = d.top || [];
    $('#top-empty').hidden = rows.length > 0;
    tbody.innerHTML = rows.map((row, i) =>
      '<tr><td class="muted">' + (i + 1) + '</td><td class="mono">' + esc(row.ip) + '</td>' +
      '<td class="ok">' + esc(row.rx_text) + '</td>' +
      '<td class="accent">' + esc(row.tx_text) + '</td></tr>'
    ).join('');
  },

  draw() {
    const canvas = $('#bw-chart');
    if (!canvas || !this._hist) return;
    drawChart(canvas, [
      { data: this._hist.rx, color: '#3ddc97', fill: 'rgba(61,220,151,0.22)' },
      { data: this._hist.tx, color: '#5aa9ff', fill: 'rgba(90,169,255,0.18)' }
    ]);
  },

  async usersLive() {
    let d;
    try { d = await api('/api/users'); } catch (e) { return; }
    const tbody = $('#bw-users-table tbody');
    const empty = $('#bw-users-empty');
    if (!d.installed || !d.capable || !d.users || !d.users.length) {
      tbody.innerHTML = '';
      empty.hidden = false;
      empty.textContent = !d.capable ? t('kernel_no_users') : t('no_users_hint');
      return;
    }
    empty.hidden = true;
    const rows = d.users.slice().sort((a, b) =>
      (b.live_down + b.live_up) - (a.live_down + a.live_up)).slice(0, 6);
    tbody.innerHTML = rows.map((u) => {
      const name = u.alias || u.key_prefix;
      const used = u.limit
        ? u.used_text + ' / ' + u.limit_text + ' (' + u.pct + '%)'
        : u.used_text;
      return '<tr><td>' + esc(name) + '</td><td>' + stateBadge(u.state) + '</td>' +
        '<td class="ok">' + esc(u.live_down_text) + '</td>' +
        '<td class="accent">' + esc(u.live_up_text) + '</td>' +
        '<td class="muted">' + esc(used) + '</td></tr>';
    }).join('');
  }
};

/* ═════════════════════════════════════════════════════════════════════════
   Users
   ═════════════════════════════════════════════════════════════════════════ */
const UsersPage = {
  data: null,

  init() {
    $('#users-refresh').addEventListener('click', () => this.refresh());
    $('#users-add-toggle').addEventListener('click', () => {
      const form = $('#add-user-form');
      form.hidden = !form.hidden;
      if (!form.hidden) form.alias.focus();
    });
    $('#add-user-cancel').addEventListener('click', () => { $('#add-user-form').hidden = true; });
    $('#add-user-form').addEventListener('submit', (ev) => this.add(ev));
    $('#users-apply').addEventListener('click', () => applyChanges());
    $('#enable-stats').addEventListener('click', (ev) => this.enableStats(ev.currentTarget));
    this.refresh();
    setInterval(() => { if (!document.hidden) this.refresh(true); }, 6000);
  },

  async refresh(silent) {
    let d;
    try { d = await api('/api/users'); } catch (e) { if (!silent) toast(e.message, 'error'); return; }
    if (!d.installed) { $('#users-install').hidden = false; $('#users-body').hidden = true; return; }
    $('#users-install').hidden = true;
    $('#users-body').hidden = false;
    if (!d.capable) {
      $('#users-unsupported').hidden = false;
      $('#users-tbody').innerHTML = '';
      return;
    }
    this.data = d;
    $('#users-unsupported').hidden = true;
    $('#users-dirty').hidden = !d.dirty;

    const hint = $('#users-api-off');
    const hintEl = $('#users-hint');
    const enableBtn = $('#enable-stats');
    if (d.hint) {
      hint.hidden = false;
      hintEl.textContent = t(d.hint);
      enableBtn.hidden = !(d.controller_capable && !d.api_enabled);
      if (d.hint === 'hint_stats_off') enableBtn.hidden = false;
    } else {
      hint.hidden = true;
    }

    let summary = d.count + ' ' + t('users_count');
    if (d.blocked_count) summary += ' · ' + d.blocked_count + ' ' + t('blocked');
    if (d.summary) {
      summary += ' · ' + d.summary.active + ' ' + t('online') +
        ' · ↓ ' + d.summary.down_text + ' ↑ ' + d.summary.up_text +
        ' · ' + t('month') + ' ' + d.summary.used_sum_text;
    }
    $('#users-summary').textContent = summary;

    const tbody = $('#users-tbody');
    $('#users-empty').hidden = d.users.length > 0;
    tbody.innerHTML = d.users.map((u) => this.row(u)).join('');
    tbody.querySelectorAll('[data-act]').forEach((btn) => {
      btn.addEventListener('click', () => this.action(btn.dataset.act, Number(btn.dataset.i)));
    });
  },

  row(u) {
    const name = u.alias || u.key_prefix;
    const quota = u.limit
      ? '<div class="bar"><div class="bar-fill ' + (u.pct >= 100 ? 'bar-err' : u.pct >= 80 ? 'bar-warn' : '') +
        '" style="width:' + Math.min(100, u.pct) + '%"></div></div>' +
        '<span class="muted tiny">' + esc(u.used_text) + ' / ' + esc(u.limit_text) + ' · ' + u.pct + '%</span>'
      : '<span class="muted">' + esc(u.used_text) + ' / ∞</span>';
    const last = u.last_seen ? '<div class="muted tiny">' + esc(u.last_seen) +
      (u.sessions_24h ? ' · ' + u.sessions_24h + ' ' + t('sessions_24h') : '') + '</div>' : '';
    return '<tr>' +
      '<td class="muted">' + (u.i + 1) + '</td>' +
      '<td><strong>' + esc(name) + '</strong>' + last + '</td>' +
      '<td>' + stateBadge(u.state) + '</td>' +
      '<td class="ok">' + esc(u.live_down_text) + '</td>' +
      '<td class="accent">' + esc(u.live_up_text) + '</td>' +
      '<td>' + quota + '</td>' +
      '<td class="muted">' + (u.data ? esc(u.data) + ' GB' : '∞') +
        (u.down || u.up ? '<div class="tiny">↓' + u.down + ' ↑' + u.up + ' Mbps</div>' : '') + '</td>' +
      '<td class="row-actions">' +
      '<button class="btn btn-sm btn-ghost" data-act="share" data-i="' + u.i + '">🔗</button>' +
      '<button class="btn btn-sm btn-ghost" data-act="edit" data-i="' + u.i + '">✎</button>' +
      '<button class="btn btn-sm btn-ghost" data-act="block" data-i="' + u.i + '">' +
        (u.blocked ? '✓' : '⛔') + '</button>' +
      '<button class="btn btn-sm btn-ghost danger" data-act="delete" data-i="' + u.i + '">🗑</button>' +
      '</td></tr>';
  },

  async action(act, i) {
    const users = (this.data && this.data.users) || [];
    const u = users.find((x) => x.i === i);
    if (!u) return;
    const name = u.alias || u.key_prefix;
    try {
      if (act === 'share') {
        const d = await api('/api/users/' + i + '/share', { body: {} });
        this.showShare(name, d);
      } else if (act === 'edit') {
        this.showEdit(i, u);
      } else if (act === 'block') {
        if (!confirm(name + ' → ' + t(u.blocked ? 'unblock' : 'block') + '?')) return;
        await api('/api/users/' + i + '/block', { body: {} });
        toast(t('saved_restart'), 'success');
        this.refresh(true);
      } else if (act === 'delete') {
        if (!confirm(t('confirm_delete', { name }))) return;
        await api('/api/users/' + i + '/delete', { body: {} });
        toast(t('saved_restart'), 'success');
        this.refresh(true);
      }
    } catch (e) {
      toast(e.message || t('action_failed'), 'error', 5000);
    }
  },

  showShare(name, d) {
    const m = openModal(t('share_link') + ' · ' + name,
      '<div class="code-row"><code class="link-box" id="user-share-link">' + esc(d.link) + '</code>' +
      '<button class="btn btn-primary" data-copy="#user-share-link">' + t('copy_link') + '</button></div>' +
      '<h3>' + t('mihomo_yaml') + '</h3>' +
      '<pre class="code-block" id="user-share-yaml">' + esc(d.yaml) + '</pre>' +
      '<button class="btn btn-ghost" data-copy="#user-share-yaml">' + t('copy') + '</button>');
    return m;
  },

  showEdit(i, u) {
    const m = openModal(t('edit_limits') + ' · ' + (u.alias || u.key_prefix),
      '<form id="edit-user-form" class="form-grid">' +
      '<label class="field"><span>' + t('down_limit') + '</span>' +
      '<input name="down" type="number" min="0" step="0.1" value="' + u.down + '"></label>' +
      '<label class="field"><span>' + t('up_limit') + '</span>' +
      '<input name="up" type="number" min="0" step="0.1" value="' + u.up + '"></label>' +
      '<label class="field"><span>' + t('quota_gb') + '</span>' +
      '<input name="data" type="number" min="0" step="1" value="' + u.data + '"></label>' +
      '<div class="form-actions"><button class="btn btn-primary" type="submit">' + t('save') + '</button>' +
      '<button class="btn btn-ghost" type="button" data-close>' + t('cancel') + '</button></div></form>');
    m.body.querySelector('[data-close]').addEventListener('click', m.close);
    m.body.querySelector('form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      try {
        await api('/api/users/' + i + '/limits', {
          body: { down: fd.get('down'), up: fd.get('up'), data: fd.get('data') }
        });
        toast(t('saved_restart'), 'success');
        m.close();
        this.refresh(true);
      } catch (e) {
        toast(e.message || t('action_failed'), 'error', 5000);
      }
    });
  },

  async add(ev) {
    ev.preventDefault();
    const form = ev.target;
    const fd = new FormData(form);
    try {
      await api('/api/users', {
        body: {
          alias: fd.get('alias'), key: fd.get('key'),
          down: fd.get('down'), up: fd.get('up'), data: fd.get('data')
        }
      });
      toast(t('saved_restart'), 'success');
      form.reset();
      form.hidden = true;
      this.refresh(true);
    } catch (e) {
      toast(e.message || t('action_failed'), 'error', 5000);
    }
  },

  async enableStats(btn) {
    btn.disabled = true;
    btn.textContent = t('enabling');
    try {
      await api('/api/stats/enable', { body: {} });
      toast(t('success'), 'success');
      this.refresh(true);
    } catch (e) {
      toast(e.message || t('action_failed'), 'error', 6000);
    } finally {
      btn.disabled = false;
      btn.textContent = t('enable_stats');
    }
  }
};

/* ═════════════════════════════════════════════════════════════════════════
   Share
   ═════════════════════════════════════════════════════════════════════════ */
const SharePage = {
  async init() {
    $('#yaml-toggle').addEventListener('click', () => {
      const wrap = $('#yaml-wrap');
      wrap.hidden = !wrap.hidden;
      $('#yaml-toggle').textContent = wrap.hidden ? t('show_yaml') : t('hide_yaml');
    });
    $('#share-user').addEventListener('change', () => this.load());
    $('#share-sub').addEventListener('click', () => this.subscription());

    let users = [];
    try {
      const d = await api('/api/users');
      if (d.installed && d.capable) users = d.users || [];
    } catch (e) { /* ignore */ }

    const sel = $('#share-user');
    sel.innerHTML = '<option value="default">' + esc(t('default_key')) + '</option>' +
      users.map((u) => '<option value="' + u.i + '">' + esc(u.alias || u.key_prefix) + '</option>').join('');
    this.load();
  },

  async load() {
    const sel = $('#share-user');
    const err = $('#share-error');
    err.hidden = true;
    $('#share-link').textContent = '…';
    try {
      const d = await api('/api/share?user=' + encodeURIComponent(sel.value));
      if (!d.installed) {
        $('#share-install').hidden = false;
        $('#share-body').hidden = true;
        return;
      }
      $('#share-install').hidden = true;
      $('#share-body').hidden = false;
      $('#share-link').textContent = d.link;
      $('#share-server').textContent = d.server || '';
      $('#share-yaml').textContent = d.yaml || '';
    } catch (e) {
      const code = e.data && e.data.code;
      err.textContent = code === 'no_host' ? t('missing_server_ip')
        : code === 'key_hash' ? t('key_hash_only')
        : (e.message || t('action_failed'));
      err.hidden = false;
      $('#share-link').textContent = '–';
    }
  },

  async subscription() {
    try {
      const d = await api('/api/subscription');
      const m = openModal(t('subscription_file'),
        '<pre class="code-block" id="sub-yaml">' + esc(d.content) + '</pre>' +
        '<div class="form-actions">' +
        '<button class="btn btn-ghost" data-copy="#sub-yaml">' + t('copy') + '</button>' +
        '<button class="btn btn-primary" id="sub-dl">' + t('download') + '</button></div>');
      m.body.querySelector('#sub-dl').addEventListener('click', () => {
        const blob = new Blob([d.content], { type: 'text/yaml' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'sudoku-subscription.yaml';
        a.click();
        URL.revokeObjectURL(a.href);
      });
    } catch (e) {
      toast(e.message || t('action_failed'), 'error', 5000);
    }
  }
};

/* ═════════════════════════════════════════════════════════════════════════
   Versions
   ═════════════════════════════════════════════════════════════════════════ */
const VersionsPage = {
  data: null,

  init() {
    $('#ver-refresh').addEventListener('click', () => this.refresh());
    $('#upgrade-btn').addEventListener('click', () => this.upgrade('latest'));
    $('#install-ver-btn').addEventListener('click', () => {
      const sel = $('#ver-select');
      if (sel.value) this.upgrade(sel.value);
    });
    $('#ver-select').addEventListener('change', (ev) => {
      $('#install-ver-btn').disabled = !ev.target.value;
    });
    this.refresh();
  },

  async refresh() {
    let d;
    try { d = await api('/api/versions'); } catch (e) { toast(e.message, 'error'); return; }
    if (!d.installed) { $('#ver-install').hidden = false; $('#ver-body').hidden = true; return; }
    $('#ver-install').hidden = true;
    $('#ver-body').hidden = false;
    this.data = d;

    $('#ver-current').textContent = d.current || '?';
    $('#ver-latest').textContent = d.latest
      ? (d.update_available
        ? d.latest + ' · ' + t('update_available')
        : d.latest + ' · ✓')
      : '';

    $('#ver-users').textContent = d.users_capable ? t('supported') : t('not_supported');
    $('#ver-api').textContent = d.controller_capable ? t('supported') : t('not_supported');
    let sb = '';
    if (d.warp) {
      sb = 'sing-box ' + (d.singbox || '?');
      if (d.singbox_update) sb += ' · ' + t('newer_build');
    }
    $('#ver-singbox').textContent = sb;
    $('#ver-dash').textContent = d.dash_version ? 'v' + d.dash_version : '?';

    $('#ver-upgrade-note').textContent = d.update_available
      ? d.current + ' → ' + d.latest
      : (d.latest ? d.latest + ' · ✓' : '');

    const sel = $('#ver-select');
    sel.innerHTML = '<option value=""></option>' +
      (d.releases || []).map((r) =>
        '<option value="' + esc(r.tag) + '">' + esc(r.tag) + ' · ' + esc(r.date) +
        (r.prerelease ? ' · pre' : '') + '</option>').join('');
    $('#install-ver-btn').disabled = true;

    const tbody = $('#backup-tbody');
    const backups = d.backups || [];
    $('#backup-empty').hidden = backups.length > 0;
    tbody.innerHTML = backups.map((b) =>
      '<tr><td><strong>' + esc(b.ver) + '</strong>' +
      '<div class="muted tiny">' + esc(b.ts) + '</div></td>' +
      '<td class="row-actions"><button class="btn btn-sm btn-ghost" data-backup="' + esc(b.file) + '">' +
      t('rollback') + '</button></td></tr>').join('');
    tbody.querySelectorAll('[data-backup]').forEach((btn) => {
      btn.addEventListener('click', () => this.rollback(btn.dataset.backup));
    });
  },

  async upgrade(tag) {
    const label = tag === 'latest' ? (this.data && this.data.latest) || 'latest' : tag;
    if (!confirm(t('confirm_rollback', { ver: label }))) return;
    try {
      const d = await api('/api/versions/upgrade', { body: { tag } });
      watchJob(d.job, { title: t('upgrade_running') });
    } catch (e) {
      toast(e.message || t('action_failed'), 'error', 6000);
    }
  },

  async rollback(file) {
    if (!confirm(t('confirm_rollback', { ver: file.split('@')[1] || file }))) return;
    try {
      const d = await api('/api/versions/rollback', { body: { file } });
      watchJob(d.job, { title: t('rollback') });
    } catch (e) {
      toast(e.message || t('action_failed'), 'error', 6000);
    }
  }
};

/* ═════════════════════════════════════════════════════════════════════════
   Service
   ═════════════════════════════════════════════════════════════════════════ */
const ServicePage = {
  init() {
    this.load();
    this.logs();
    setInterval(() => { if (!document.hidden) this.load(); }, 5000);
    setInterval(() => {
      if ($('#logs-follow') && $('#logs-follow').checked && !document.hidden) this.logs();
    }, 2500);

    $$('[data-svc]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const action = btn.dataset.svc;
        if ((action === 'stop' || action === 'start') &&
            !confirm(t('start_stop_confirm', { action: t(action) }))) return;
        btn.disabled = true;
        try {
          await api('/api/service', { body: { action } });
          toast(t('success'), 'success', 1500);
          this.load();
          this.logs();
        } catch (e) {
          toast(e.message || t('action_failed'), 'error', 6000);
        } finally {
          btn.disabled = false;
        }
      });
    });
    $('#logs-refresh').addEventListener('click', () => this.logs());
  },

  async load() {
    let d;
    try { d = await api('/api/service'); } catch (e) { return; }
    if (!d.installed) { $('#svc-install').hidden = false; $('#svc-body').hidden = true; return; }
    $('#svc-install').hidden = true;
    $('#svc-body').hidden = false;
    $('#svc-name').textContent = d.name;
    $('#svc-init').textContent = d.init;
    $('#svc-state').innerHTML = d.active
      ? '<span class="dot dot-ok"></span>' + esc(t('running'))
      : '<span class="dot dot-err"></span>' + esc(t('stopped'));
    $('#svc-pid').textContent = d.pid ? 'pid ' + d.pid : '';
    $('#svc-mode').textContent = d.mode === 'warp' ? 'WARP' : t('direct');
    $('#svc-port').textContent = t('port') + ' ' + (d.port || '');
    $('#svc-start').disabled = d.active;
    $('#svc-stop').disabled = !d.active;
    $('#logs-service').textContent = d.name;
  },

  async logs() {
    let d;
    try { d = await api('/api/logs?lines=300'); } catch (e) { return; }
    const box = $('#logs-box');
    if (!box) return;
    const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
    box.textContent = (d.lines && d.lines.length) ? d.lines.join('\n') : t('no_logs');
    if (atBottom) box.scrollTop = box.scrollHeight;
  }
};

/* ═════════════════════════════════════════════════════════════════════════
   Settings
   ═════════════════════════════════════════════════════════════════════════ */
const SettingsPage = {
  data: null,

  init() {
    this.load();

    $('#port-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const port = Number($('#port-input').value);
      if (!(port >= 1 && port <= 65535)) { toast(t('port_invalid'), 'error'); return; }
      try {
        await api('/api/settings/port', { body: { port } });
        toast(t('port_changed'), 'success', 6000);
        this.load();
      } catch (e) {
        toast(e.message || t('action_failed'), 'error', 6000);
      }
    });

    $('#host-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        await api('/api/settings/host', { body: { host: $('#host-input').value } });
        toast(t('host_saved'), 'success');
        this.load();
      } catch (e) {
        toast(e.message || t('action_failed'), 'error', 5000);
      }
    });

    $('#warp-toggle').addEventListener('click', async () => {
      const on = this.data && this.data.warp;
      if (!confirm(on ? t('warp_confirm_off') : t('warp_confirm_on'))) return;
      try {
        const d = await api('/api/settings/warp', { body: {} });
        watchJob(d.job, { title: t('warp') });
      } catch (e) {
        toast(e.message || t('action_failed'), 'error', 6000);
      }
    });

    $('#pw-form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const fd = new FormData(ev.target);
      if (fd.get('password') !== fd.get('confirm')) {
        toast(t('password_mismatch'), 'error');
        return;
      }
      try {
        await api('/api/settings/password', {
          body: {
            username: fd.get('username'), current: fd.get('current'),
            password: fd.get('password'), confirm: fd.get('confirm')
          }
        });
        toast(t('password_changed'), 'success');
        ev.target.reset();
        this.load();
      } catch (e) {
        toast(e.message || t('action_failed'), 'error', 5000);
      }
    });

    const unInput = $('#un-confirm');
    const unBtn = $('#uninstall-btn');
    unInput.addEventListener('input', () => {
      unBtn.disabled = unInput.value.trim().toLowerCase() !== 'uninstall';
    });
    unBtn.addEventListener('click', async () => {
      if (!confirm(t('confirm_uninstall'))) return;
      try {
        const d = await api('/api/uninstall', {
          body: {
            purge: $('#un-purge').checked,
            remove_panel: $('#un-panel').checked,
            panel_dir: (this.data && this.data.panel_dir) || ''
          }
        });
        toast(t('uninstall_started'), 'info');
        watchJob(d.job, { title: t('uninstall'), reloadOnDone: false });
      } catch (e) {
        toast(e.message || t('action_failed'), 'error', 6000);
      }
    });
  },

  async load() {
    let d;
    try { d = await api('/api/settings'); } catch (e) { return; }
    if (!d.installed) { $('#set-install').hidden = false; $('#set-body').hidden = true; return; }
    this.data = d;
    $('#set-install').hidden = true;
    $('#set-body').hidden = false;
    $('#port-input').value = d.port || '';
    $('#host-input').value = d.public_host || '';
    $('#host-input').placeholder = d.auto_host || t('auto_detect');
    $('#warp-note').textContent = d.warp ? 'WARP: ✓' : 'WARP: –';
    const warpBtn = $('#warp-toggle');
    warpBtn.textContent = d.warp ? t('warp_disable') : t('warp_enable');
    warpBtn.className = d.warp ? 'btn btn-ghost' : 'btn btn-primary';
    $('#pw-user').value = d.username || '';
    $('#panel-url').textContent = d.panel_url || '';
  }
};
