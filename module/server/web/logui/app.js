'use strict';

const $ = (id) => document.getElementById(id);
const enc = encodeURIComponent;
const MAX_DOM_LINES = 6000;
const LEVEL_RE = /\|\s+(INFO|WARNING|ERROR|DEBUG)\s+\|/;
const BATTLE_RE = /GENERAL BATTLE START|战斗开始/;

const state = {
  script: '',
  olderCursor: null,
  liveCursor: null,
  logEs: null,
  statsEs: null,
  statsDate: '',
};

function todayISO() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function setStatus(text, isError) {
  const el = $('status');
  el.textContent = text || '';
  el.className = isError ? 'status error' : 'status';
}

async function api(path, params) {
  const url = new URL(path, location.origin);
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') url.searchParams.set(k, v);
  });
  const res = await fetch(url);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (typeof body.detail === 'string') detail = body.detail;
      else if (body.detail && (body.detail.message || body.detail.code)) detail = body.detail.message || body.detail.code;
      else if (Array.isArray(body.detail)) detail = body.detail.map((e) => e.msg || e.code || '').join('; ');
    } catch (_) { /* 保留状态码 */ }
    throw new Error(detail);
  }
  return res.json();
}

function fmtDuration(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${s % 60}s`;
  return `${s}s`;
}

function fmtClock(ms) {
  const d = new Date(Number(ms));
  if (Number.isNaN(d.getTime())) return String(ms);
  return d.toLocaleString('zh-CN', { hour12: false });
}

/* ---------------------------------------------------------------- 日志页 */

function lineNode(line) {
  const row = document.createElement('div');
  row.className = 'logline';
  const gutter = document.createElement('span');
  gutter.className = 'lineno';
  gutter.textContent = String(line.line_no);
  const text = document.createElement('span');
  // 日志正文一律走 textContent, 防止日志里的 HTML 被当标记解析。
  text.textContent = line.line_truncated ? `${line.text} […行过长已截断]` : line.text;
  const level = LEVEL_RE.exec(line.text);
  if (level) {
    text.className = `lvl-${level[1].toLowerCase()}`;
    if (level[1] === 'ERROR') row.className += ' lvl-error';
  } else if (BATTLE_RE.test(line.text)) {
    text.className = 'lvl-battle';
  }
  row.append(gutter, text);
  return row;
}

function nearBottom() {
  const v = $('logview');
  return v.scrollHeight - v.scrollTop - v.clientHeight < 48;
}

function appendLines(lines) {
  if (!lines || !lines.length) return;
  const view = $('logview');
  const stick = nearBottom();
  const frag = document.createDocumentFragment();
  lines.forEach((line) => frag.appendChild(lineNode(line)));
  view.appendChild(frag);
  while (view.childElementCount > MAX_DOM_LINES) view.removeChild(view.firstElementChild);
  if (stick) view.scrollTop = view.scrollHeight;
}

function prependLines(lines) {
  if (!lines || !lines.length) return;
  const view = $('logview');
  const prevHeight = view.scrollHeight;
  const prevTop = view.scrollTop;
  const frag = document.createDocumentFragment();
  // 服务端按旧到新返回, 反向插入到顶部后顺序才正确。
  [...lines].reverse().forEach((line) => frag.appendChild(lineNode(line)));
  view.insertBefore(frag, view.firstElementChild);
  view.scrollTop = view.scrollHeight - prevHeight + prevTop;
}

function updateLogInfo(data, suffix) {
  // 一个窗口可以跨天文件, 行号会重置, 所以用 window.from/to 描述范围。
  const from = data.window && data.window.from;
  const to = data.window && data.window.to;
  const range = from && to ? `${from.file_name}:${from.line_no} → ${to.file_name}:${to.line_no}` : '';
  $('loginfo').textContent =
    range + (suffix || '') +
    (data.reached_start ? ' · 已到起点' : data.has_older ? ' · 可继续回翻' : '');
}

async function loadLatest() {
  stopLogLive();
  try {
    const data = await api(`/logs/${enc(state.script)}`, { limit_lines: Number($('limit').value) || 500 });
    $('logview').replaceChildren();
    appendLines(data.lines);
    state.olderCursor = data.older_cursor;
    state.liveCursor = data.live_cursor;
    $('logview').scrollTop = $('logview').scrollHeight;
    updateLogInfo(data);
    $('btn-older').disabled = !data.has_older;
    setStatus(`${state.script}: ${data.lines.length} 行`);
  } catch (err) {
    setStatus(`日志读取失败: ${err.message}`, true);
  }
}

async function loadOlder() {
  if (!state.olderCursor) return;
  $('btn-older').disabled = true;
  try {
    const data = await api(`/logs/${enc(state.script)}`, {
      cursor: state.olderCursor,
      limit_lines: Number($('limit').value) || 500,
    });
    prependLines(data.lines);
    state.olderCursor = data.older_cursor;
    updateLogInfo(data);
    $('btn-older').disabled = !data.has_older;
  } catch (err) {
    setStatus(`回翻失败: ${err.message}`, true);
    $('btn-older').disabled = false;
  }
}

function startLogLive() {
  stopLogLive();
  const url = new URL(`/logs/${enc(state.script)}/stream`, location.origin);
  if (state.liveCursor) url.searchParams.set('cursor', state.liveCursor);
  const es = new EventSource(url);
  state.logEs = es;
  es.addEventListener('ready', (e) => {
    const data = JSON.parse(e.data);
    state.liveCursor = data.cursor;
    setStatus(`${state.script}: 实时订阅 ${data.file_name}${data.exists ? '' : ' (文件尚未生成)'}`);
  });
  es.addEventListener('append', (e) => {
    const data = JSON.parse(e.data);
    state.liveCursor = data.next_cursor;
    appendLines(data.lines);
  });
  es.addEventListener('rotate', (e) => {
    const data = JSON.parse(e.data);
    state.liveCursor = data.cursor;
    const note = document.createElement('div');
    note.className = 'logline';
    const span = document.createElement('span');
    span.className = 'lvl-battle';
    span.textContent = `──── ${data.from_file} 结束, 切换到 ${data.to_file} ────`;
    note.appendChild(document.createElement('span'));
    note.appendChild(span);
    $('logview').appendChild(note);
    $('logview').scrollTop = $('logview').scrollHeight;
  });
  es.addEventListener('error', (e) => {
    if (e.data) {
      // 服务端主动下发的 error 事件, 流已经结束, 不能再让浏览器重连。
      es.close();
      state.logEs = null;
      $('live').checked = false;
      const data = JSON.parse(e.data);
      setStatus(`实时订阅中断: ${data.code} ${data.message}`, true);
      return;
    }
    setStatus('实时连接断开, 浏览器正在自动重连…', true);
  });
}

function stopLogLive() {
  if (state.logEs) {
    state.logEs.close();
    state.logEs = null;
  }
}

/* ---------------------------------------------------------------- 统计页 */

async function loadDates() {
  const sel = $('date');
  sel.replaceChildren();
  try {
    const data = await api(`/stats/${enc(state.script)}/dates`);
    if (!data.dates.length) {
      sel.appendChild(new Option('（无日志）', ''));
      return;
    }
    data.dates.forEach((d) => sel.appendChild(new Option(d, d)));
    const today = todayISO();
    sel.value = data.dates.includes(today) ? today : data.dates[0];
  } catch (err) {
    setStatus(`日期读取失败: ${err.message}`, true);
  }
}

function mergeStats(prev, payload) {
  if (!prev) return payload;
  prev.total_runtime_seconds = payload.total_runtime_seconds;
  prev.total_task_run_count = payload.total_task_run_count;
  prev.total_battle_count = payload.total_battle_count;
  prev.tasks = prev.tasks || {};
  Object.entries(payload.removed_tasks || {}).forEach(([name]) => delete prev.tasks[name]);
  (Array.isArray(payload.removed_tasks) ? payload.removed_tasks : []).forEach((name) => delete prev.tasks[name]);
  Object.entries(payload.changed_tasks || {}).forEach(([name, task]) => { prev.tasks[name] = task; });
  return prev;
}

function renderStats(data) {
  $('cards').replaceChildren(
    card('总运行时长', fmtDuration(data.total_runtime_seconds)),
    card('任务轮次', String(data.total_task_run_count ?? 0)),
    card('战斗场次', String(data.total_battle_count ?? 0)),
    card('任务种类', String(Object.keys(data.tasks || {}).length)),
  );

  const rows = Object.entries(data.tasks || {}).sort((a, b) => b[1].total_duration_seconds - a[1].total_duration_seconds);
  const max = rows.length ? rows[0][1].total_duration_seconds : 0;
  const body = $('taskrows');
  body.replaceChildren();
  rows.forEach(([name, task]) => {
    const tr = document.createElement('tr');
    tr.append(
      cell(name),
      numCell(task.run_count),
      numCell(fmtDuration(task.total_duration_seconds)),
      numCell(task.battle ? String(task.battle.count) : '—'),
    );
    const barCell = document.createElement('td');
    barCell.className = 'barcell';
    const bar = document.createElement('div');
    bar.className = 'bar';
    const fill = document.createElement('i');
    fill.style.width = `${max ? Math.max(2, (task.total_duration_seconds / max) * 100) : 0}%`;
    bar.appendChild(fill);
    barCell.appendChild(bar);
    tr.appendChild(barCell);
    tr.addEventListener('click', () => toggleRuns(body, tr, name, task));
    body.appendChild(tr);
  });
  if (!rows.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 5;
    td.className = 'hint';
    td.textContent = '这一天没有可统计的任务运行。';
    tr.appendChild(td);
    body.appendChild(tr);
  }
}

function card(label, value) {
  const el = document.createElement('div');
  el.className = 'card';
  const b = document.createElement('b');
  b.textContent = value;
  const s = document.createElement('span');
  s.textContent = label;
  el.append(b, s);
  return el;
}

function cell(text) {
  const td = document.createElement('td');
  td.textContent = text;
  return td;
}

function numCell(text) {
  const td = cell(text);
  td.className = 'n';
  return td;
}

function toggleRuns(body, row, name, task) {
  const next = row.nextElementSibling;
  if (next && next.dataset.parent === name) { next.remove(); row.classList.remove('sel'); return; }
  Array.from(body.children).forEach((tr) => {
    if (tr.dataset.parent) tr.remove();
    tr.classList.remove('sel');
  });
  row.classList.add('sel');
  const holder = document.createElement('tr');
  holder.dataset.parent = name;
  const td = document.createElement('td');
  td.colSpan = 5;
  const runs = (task.runs || []).slice().sort((a, b) => a.start_time.localeCompare(b.start_time));
  td.appendChild(Object.assign(document.createElement('h4'), { textContent: `${name} · ${runs.length} 轮` }));
  const table = document.createElement('table');
  table.className = 'grid runs-table';
  const thead = document.createElement('thead');
  ['开始', '结束', '时长', '战斗'].forEach((t) => thead.appendChild(Object.assign(document.createElement('th'), { textContent: t })));
  const tbody = document.createElement('tbody');
  runs.forEach((run) => {
    const tr = document.createElement('tr');
    tr.append(
      cell(run.start_time),
      cell(run.end_time),
      numCell(fmtDuration(run.duration_seconds)),
      numCell(run.battle ? `${run.battle.count} · 均 ${Math.round(run.battle.avg_duration_seconds)}s` : '—'),
    );
    tbody.appendChild(tr);
  });
  table.append(thead, tbody);
  td.appendChild(table);
  holder.appendChild(td);
  row.after(holder);
}

async function loadStats() {
  stopStatsLive();
  const day = $('date').value;
  if (!day) { renderStats({ total_runtime_seconds: 0, total_task_run_count: 0, total_battle_count: 0, tasks: {} }); return; }
  try {
    const data = await api(`/stats/${enc(state.script)}`, { date: day });
    renderStats(data);
    $('statsinfo').textContent = `${state.script} · ${day} · ${state.statsDate === day ? '今天' : '历史'}`;
  } catch (err) {
    setStatus(`统计读取失败: ${err.message}`, true);
  }
}

function startStatsLive() {
  stopStatsLive();
  const day = $('date').value;
  if (day !== todayISO()) {
    $('statslive').checked = false;
    setStatus('只有当天的统计支持实时订阅', true);
    return;
  }
  const es = new EventSource(`/stats/${enc(state.script)}/stream?date=${day}`);
  state.statsEs = es;
  let current = null;
  es.addEventListener('snapshot', (e) => { current = JSON.parse(e.data); renderStats(current); setStatus(`${state.script}: 统计实时订阅中`); });
  es.addEventListener('update', (e) => {
    if (!current) return;
    renderStats(mergeStats(current, JSON.parse(e.data)));
  });
  es.addEventListener('error', () => {
    if (!es.data) setStatus('统计连接断开, 浏览器正在自动重连…', true);
  });
}

function stopStatsLive() {
  if (state.statsEs) { state.statsEs.close(); state.statsEs = null; }
}

/* ---------------------------------------------------------------- 错误页 */

async function loadErrors() {
  const list = $('errlist');
  list.replaceChildren();
  $('errdetail').replaceChildren(hintNode('选择左侧一条错误查看详情与截图。'));
  try {
    const data = await api('/logs/errors', {
      date: $('errtoday').checked ? todayISO() : null,
      script_name: $('errmine').checked ? state.script : null,
      limit: 200,
    });
    $('errinfo').textContent = `${data.items.length} 条${data.has_more ? ' (还有更多)' : ''}`;
    data.items.forEach((item) => {
      const li = document.createElement('li');
      li.appendChild(Object.assign(document.createElement('div'), { className: 't', textContent: fmtClock(item.timestamp_ms) }));
      li.appendChild(Object.assign(document.createElement('div'), {
        className: 'm',
        textContent: `${item.script_name || '未知脚本'} · 日志 ${(item.log_size / 1024).toFixed(1)}KB · 截图 ${item.image_count}${item.legacy ? ' · 旧格式' : ''}`,
      }));
      li.addEventListener('click', () => {
        Array.from(list.children).forEach((el) => el.classList.remove('sel'));
        li.classList.add('sel');
        showError(item.id);
      });
      list.appendChild(li);
    });
    if (!data.items.length) list.appendChild(emptyErrorNode());
  } catch (err) {
    setStatus(`错误列表读取失败: ${err.message}`, true);
  }
}

function emptyErrorNode() {
  const li = document.createElement('li');
  li.className = 'hint';
  li.textContent = '没有错误记录。';
  return li;
}

function hintNode(text) {
  return Object.assign(document.createElement('p'), { className: 'hint', textContent: text });
}

async function showError(id) {
  const box = $('errdetail');
  box.replaceChildren(hintNode('加载中…'));
  try {
    const data = await api(`/logs/errors/${enc(id)}`);
    box.replaceChildren();
    box.appendChild(Object.assign(document.createElement('h3'), {
      textContent: `${fmtClock(data.timestamp_ms)} · ${data.script_name || '未知脚本'}`,
    }));
    if (data.log.truncated) box.appendChild(hintNode(`log.txt 超过 ${data.log.limit_bytes} 字节, 内容已截断。`));
    const pre = document.createElement('pre');
    pre.textContent = data.log.content;
    box.appendChild(pre);
    if (data.images.length) {
      const wrap = document.createElement('div');
      wrap.className = 'shots';
      data.images.forEach((img) => {
        const fig = document.createElement('figure');
        const el = document.createElement('img');
        el.loading = 'lazy';
        el.src = img.url.startsWith('/') ? img.url : `/${img.url}`;
        el.alt = img.name;
        fig.append(el, Object.assign(document.createElement('figcaption'), { textContent: `${img.name} · ${(img.size / 1024).toFixed(0)}KB` }));
        wrap.appendChild(fig);
      });
      box.appendChild(wrap);
    }
  } catch (err) {
    box.replaceChildren(hintNode(`详情读取失败: ${err.message}`));
  }
}

/* ---------------------------------------------------------------- 装配 */

function activate(tab) {
  document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.panel').forEach((p) => p.classList.toggle('active', p.id === `panel-${tab}`));
  if (tab !== 'log') stopLogLive();
  if (tab !== 'stats') stopStatsLive();
  if (tab === 'log' && $('live').checked) startLogLive();
  if (tab === 'stats' && $('statslive').checked) startStatsLive();
}

async function loadScripts() {
  const sel = $('script');
  sel.replaceChildren();
  let names = [];
  try {
    const raw = await api('/config_list');
    names = (Array.isArray(raw) ? raw : Object.keys(raw || {})).map((n) => String(n).replace(/\.ini$/i, ''));
  } catch (err) {
    setStatus(`脚本列表读取失败: ${err.message}`, true);
  }
  if (!names.length) names = ['oas1'];
  names.forEach((n) => sel.appendChild(new Option(n, n)));
  sel.value = names.includes('oas1') ? 'oas1' : names[0];
  state.script = sel.value;
}

function onScriptChange() {
  state.script = $('script').value;
  state.olderCursor = null;
  state.liveCursor = null;
  $('live').checked = false;
  $('statslive').checked = false;
  $('logview').replaceChildren();
  stopLogLive();
  stopStatsLive();
  loadDates().then(() => {
    state.statsDate = $('date').value;
    loadStats();
  });
  loadLatest();
  loadErrors();
}

function bind() {
  document.querySelectorAll('.tab-btn').forEach((b) => b.addEventListener('click', () => activate(b.dataset.tab)));
  $('btn-latest').addEventListener('click', loadLatest);
  $('btn-older').addEventListener('click', loadOlder);
  $('live').addEventListener('change', (e) => (e.target.checked ? startLogLive() : stopLogLive()));
  $('btn-stats').addEventListener('click', () => { stopStatsLive(); loadStats(); });
  $('date').addEventListener('change', () => { $('statslive').checked = false; stopStatsLive(); loadStats(); });
  $('statslive').addEventListener('change', (e) => (e.target.checked ? startStatsLive() : stopStatsLive()));
  $('btn-errors').addEventListener('click', loadErrors);
  $('errtoday').addEventListener('change', loadErrors);
  $('errmine').addEventListener('change', loadErrors);
  $('script').addEventListener('change', onScriptChange);
}

async function main() {
  bind();
  await loadScripts();
  state.script = $('script').value;
  state.statsDate = todayISO();
  await loadDates();
  await Promise.all([loadLatest(), loadStats(), loadErrors()]);
}

main();
