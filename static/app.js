'use strict';
(() => {
const COLUMNS_DEFAULT = ['OPEN', 'CONFIRMED', 'ANALYSIS', 'DEVELOP', 'HANDOVER'];
const STEPS = [['analysis_impl', '분석/구현'], ['pr_review', 'PR 리뷰'], ['ci_test', 'CI 테스트중']];
const SERVERS = ['ssh1', 'ssh2', 'ssh3', 'ssh4'];
const CI_LABEL = { SUCCESS: '성공', FAILURE: '실패', ERROR: '오류', PENDING: '진행중', EXPECTED: '대기', null: 'CI 없음' };
const DOW = ['월', '화', '수', '목', '금', '토', '일'];
const MEMO_DEBOUNCE = 800;
const SRC_LABEL = { manual: '직접', github: 'GitHub', auto: '세션' };
const SES_LABEL = { working: '작업중', waiting: '결정 필요', idle: '대기' };
const POLL_MS = 10000;
const hostServer = (h) => { const m = /^chijun(\d+)$/.exec(h || ''); return m ? 'ssh' + m[1] : (h || ''); };
const tFmt = new Intl.DateTimeFormat('ko-KR', { timeZone: 'Asia/Seoul', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const shortTime = (iso) => { const d = new Date(iso); if (isNaN(d)) return ''; const p = {}; for (const x of tFmt.formatToParts(d)) p[x.type] = x.value; return `${p.month}-${p.day} ${p.hour}:${p.minute}`; };
const ago = (iso) => { const t = Date.parse(iso); if (isNaN(t)) return ''; const s = Math.max(0, (Date.now() - t) / 1000); return s < 60 ? '방금' : s < 3600 ? `${Math.floor(s / 60)}분 전` : s < 86400 ? `${Math.floor(s / 3600)}시간 전` : `${Math.floor(s / 86400)}일 전`; };
const fitTa = (ta, max) => { if (!ta.isConnected) return; ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight + 2, max) + 'px'; };

const $ = (id) => document.getElementById(id);
const state = {
  view: 'board', month: null,
  board: null, boardErr: null, boardLoaded: false,
  prs: null, prsErr: null, prsMonth: null,
  prsByKey: new Map(),
  expanded: new Set(),
  cards: new Map(),
  banners: new Map(),
};

/* ---------- helpers ---------- */
function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'text') n.textContent = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids) if (c != null) n.append(c.nodeType ? c : document.createTextNode(c));
  return n;
}
const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? u : '#');
async function api(path, opts) {
  const o = Object.assign({ headers: {} }, opts);
  if (o.body !== undefined) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(o.body); }
  const r = await fetch(path, o);
  let data = null;
  try { data = await r.json(); } catch (_) { /* non-json */ }
  if (!r.ok) throw Object.assign(new Error((data && (data.error || data.message)) || `HTTP ${r.status}`), { status: r.status, data });
  return data;
}
const kstFmt = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit' });
const kstTimeFmt = new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Seoul', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
const kstDate = (iso) => { if (!iso) return null; const d = new Date(iso); return isNaN(d) ? null : kstFmt.format(d); };
const fmtTime = (iso) => { const d = new Date(iso); if (isNaN(d)) return '-'; const p = Object.fromEntries(kstTimeFmt.formatToParts(d).map((x) => [x.type, x.value])); return `${p.month}-${p.day} ${p.hour}:${p.minute}`; };
function rel(iso) {
  const s = (Date.now() - new Date(iso)) / 1000;
  if (!(s >= 0)) return '';
  if (s < 3600) return `${Math.max(1, Math.floor(s / 60))}분 전`;
  if (s < 86400) return `${Math.floor(s / 3600)}시간 전`;
  return `${Math.floor(s / 86400)}일 전`;
}
const todayKst = () => kstFmt.format(new Date());
const repoShort = (r) => (r || '').split('/').pop();

/* ---------- banners ---------- */
function setBanner(id, msg, cls) {
  if (!msg) state.banners.delete(id); else state.banners.set(id, { msg, cls });
  const wrap = $('banner'); wrap.replaceChildren();
  for (const [bid, b] of state.banners) {
    wrap.append(el('div', { class: 'banner ' + (b.cls || '') },
      el('div', { class: 'msg', text: b.msg }),
      el('button', { type: 'button', 'aria-label': '알림 닫기', text: '×', onclick: () => setBanner(bid, null) })));
  }
}

/* ---------- memo conflicts ---------- */
// Same memo changed in another tab/CLI while it was being edited here: autosave stops and the user picks.
function conflictBox(theirs, pick) {
  const btn = (text, v) => el('button', { type: 'button', class: 'btn sm', text, onclick: () => pick(v) });
  return el('div', { class: 'conflict', role: 'alert' },
    el('b', { text: '다른 곳에서 이 메모가 바뀌어 저장을 멈췄습니다' }),
    el('div', { class: 'theirs', text: theirs || '(비어 있음)' }),
    el('div', { class: 'acts' }, btn('내 내용으로 저장', 'mine'), btn('위 내용 사용', 'theirs'), btn('둘 다 남기기', 'both')));
}
const joinMemo = (theirs, mine) => [theirs.trimEnd(), mine].filter(Boolean).join('\n');
const tooLong = (theirs, mine) => { const over = joinMemo(theirs, mine).length > 4000; if (over) window.alert('합치면 4000자를 넘습니다. 내용을 줄인 뒤 다시 골라 주세요.'); return over; };

/* ---------- board ---------- */
const filters = () => ({ text: $('f-text').value.trim().toLowerCase(), server: $('f-server').value, progress: $('f-progress').value, version: $('f-version').value });
function matches(i, f) {
  if (f.server) { if (f.server === '__none' ? i.server : i.server !== f.server) return false; }
  if (f.progress) { if (f.progress === '__none' ? i.progress : i.progress !== f.progress) return false; }
  const pv = i.planned_versions || [];
  if (f.version) { if (f.version === '__none' ? pv.length : !pv.includes(f.version)) return false; }
  if (f.text && !`${i.key} ${i.summary} ${i.memo || ''} ${pv.join(' ')}`.toLowerCase().includes(f.text)) return false;
  return true;
}

// Planned-version order within a column: guava → huckleberry → other versions (alphabetical) → none.
// Stable sort, so the server's updated-desc order is kept inside each version group.
const VERSION_ORDER = ['guava', 'huckleberry'];
function versionRank(i) {
  const pv = (i.planned_versions || []).map((v) => v.toLowerCase());
  if (!pv.length) return [VERSION_ORDER.length + 1, ''];
  const known = pv.map((v) => VERSION_ORDER.indexOf(v)).filter((x) => x >= 0);
  if (known.length) return [Math.min(...known), ''];
  return [VERSION_ORDER.length, [...pv].sort()[0]];
}
function sortByVersion(list) {
  return list.map((i, n) => ({ i, n, r: versionRank(i) }))
    .sort((a, b) => a.r[0] - b.r[0] || a.r[1].localeCompare(b.r[1]) || a.n - b.n)
    .map((x) => x.i);
}
// Issue type → colour class
const TYPE_CLASS = { 'correct error': 't-bug', 'improve function/performance': 't-improve', 'refactoring': 't-refactor', 'task': 't-task' };
function syncVersionFilter() {
  const sel = $('f-version'), cur = sel.value;
  const names = [...new Set(((state.board && state.board.issues) || []).flatMap((i) => i.planned_versions || []))].sort();
  const want = ['', '__none', ...names].join('\n');
  if ([...sel.options].map((o) => o.value).join('\n') === want) return;
  while (sel.options.length > 2) sel.remove(2);
  for (const n of names) sel.append(el('option', { value: n, text: n }));
  sel.value = names.includes(cur) || cur === '__none' ? cur : '';
}
function buildCard(issue) {
  const c = { key: issue.key, dirty: false, inflight: false, again: false, timer: null, fadeTimer: null };
  c.link = el('a', { class: 'key', target: '_blank', rel: 'noopener noreferrer' });
  c.prio = el('span', { class: 'badge' });
  c.type = el('span', { class: 'badge' });
  c.raw = el('span', { class: 'badge raw' });
  c.ver = el('span', { class: 'badge ver' });
  c.summary = el('p', { class: 'summary' });
  c.server = el('select', { id: `srv-${issue.key}`, 'aria-label': `${issue.key} 서버` });
  c.server.append(el('option', { value: '', text: '미지정' }));
  for (const s of SERVERS) c.server.append(el('option', { value: s, text: s }));
  c.server.addEventListener('change', () => { c.issue.server = c.server.value; c.issue.server_src = c.server.value ? 'manual' : ''; paintSrc(c); saveMeta(c, { server: c.server.value }); });
  c.srvSrc = el('span', { class: 'src' });
  c.progSrc = el('span', { class: 'src' });
  c.sess = el('div', { class: 'sess' });
  c.stage = el('div', { class: 'stage' });
  c.auto = el('div', { class: 'auto', hidden: true });
  c.plan = el('button', { type: 'button', class: 'btn sm plan-btn', hidden: true, 'aria-haspopup': 'dialog', text: '문제점·구현 계획 보기', onclick: () => openPlan(c) });
  c.autolog = el('ul', { class: 'autolog', 'aria-label': '작업 로그' });
  c.logMore = el('button', { type: 'button', class: 'more', 'aria-expanded': 'false', onclick: () => { c.logOpen = !c.logOpen; paintLog(c); } });
  c.steps = STEPS.map(([val, label], idx) => {
    const b = el('button', { type: 'button', class: 'step', text: label, 'aria-pressed': 'false', title: '누르면 직접 지정. 다음 단계로 바뀌면 자동으로 돌아갑니다' });
    b.addEventListener('click', () => {
      // a click holds until the computed stage changes; clicking it again releases it at once
      const next = c.issue.progress === val && c.issue.progress_src === 'manual' ? '' : val;
      const prev = c.issue.progress, prevSrc = c.issue.progress_src;
      c.issue.progress = next; c.issue.progress_src = next ? 'manual' : ''; paintSteps(c); paintSrc(c);
      saveMeta(c, { progress: next }, undefined, () => { if (c.issue.progress === next) { c.issue.progress = prev; c.issue.progress_src = prevSrc; paintSteps(c); paintSrc(c); } });
    });
    b._idx = idx; b._val = val; return b;
  });
  c.save = el('span', { class: 'save', role: 'status' });
  c.memo = el('textarea', { rows: '2', maxlength: '4000', placeholder: '메모', 'aria-label': `${issue.key} 메모` });
  c.base = issue.memo || ''; // the stored memo this textarea was last in step with
  c.conflict = null;
  c.conf = el('div', { hidden: true });
  c.memo.addEventListener('input', () => {
    fitTa(c.memo, 480);
    c.dirty = true; clearTimeout(c.timer);
    if (c.conflict) return;
    setSave(c, '', '');
    c.timer = setTimeout(() => flushMemo(c), MEMO_DEBOUNCE);
  });
  c.memo.addEventListener('blur', () => { flushMemo(c); syncMemo(c, true); });
  c.chips = el('div', { class: 'pr-chips' });
  c.root = el('article', { class: 'card', 'data-key': issue.key },
    el('div', { class: 'card-top' }, c.link, c.ver, c.prio, c.type, c.raw),
    c.summary,
    el('div', { class: 'row' }, el('label', { for: `srv-${issue.key}`, text: '서버' }), c.server, c.srvSrc),
    el('div', { class: 'row', role: 'group', 'aria-label': '진행상태' }, el('span', { class: 'lbl', text: '진행' }), el('div', { class: 'stepper' }, ...c.steps), c.progSrc),
    c.sess, c.auto, c.plan,
    el('div', { class: 'memo' }, el('div', { class: 'memo-head' }, el('span', { class: 'lbl', text: '메모' }), c.save), c.stage, c.memo, c.conf),
    c.autolog, c.logMore,
    c.chips);
  return c;
}
function paintSrc(c) {
  const i = c.issue, ss = i.server ? i.server_src : '', ps = i.progress ? i.progress_src : '';
  c.srvSrc.textContent = ss === 'manual' ? '직접' : ss === 'auto' ? '자동' : '';
  c.srvSrc.className = 'src' + (ss === 'manual' ? ' manual' : '');
  c.srvSrc.title = ss === 'manual' ? '직접 지정 — 세션에서 이 이슈를 다시 작업하면 그 서버로 바뀜' : ss === 'auto' ? 'Claude 세션 제목의 이슈 키로 자동 반영' : '';
  c.progSrc.textContent = SRC_LABEL[ps] || '';
  c.progSrc.className = 'src' + (ps === 'manual' ? ' manual' : '');
  c.progSrc.title = ps === 'manual' ? '직접 지정 — 단계가 바뀌면 자동으로 돌아감 (다시 누르면 바로 복귀)' : ps === 'github' ? 'GitHub PR/CI 상태로 자동 판단' : ps === 'auto' ? 'Claude 세션이 보고' : '';
}
function paintSessions(c) {
  const list = c.issue.sessions || [];
  c.sess.replaceChildren(...list.map((s) => el('span', { class: `ses st-${s.state || 'idle'}`, title: `${s.title || ''}\n${s.host || ''} ${s.cwd || ''}`.trim() },
    el('i', { class: 'dot', 'aria-hidden': 'true' }), el('span', { text: `${s.server || s.host} ${SES_LABEL[s.state] || ''} · ${ago(s.last_at)}` }))));
  c.sess.hidden = !list.length;
  c.root.classList.toggle('waiting', list.some((s) => s.state === 'waiting'));
  paintLog(c);
}
// Work log under the memo: finished turns (plain) and milestones such as PR/CI/notes (bold), newest first.
const LOG_SHORT = 3;
function paintLog(c) {
  const all = (c.issue.auto_log || []).slice().reverse();
  c.autolog.replaceChildren(...(c.logOpen ? all : all.slice(0, LOG_SHORT)).map((x) => el('li', { class: x.kind === 'turn' ? null : 'mark', title: x.text },
    el('span', { class: 't', text: `${shortTime(x.at)} ${hostServer(x.host)}` }), el('span', { text: x.text }))));
  c.autolog.classList.toggle('open', !!c.logOpen);
  c.autolog.hidden = !all.length;
  c.logMore.hidden = all.length <= LOG_SHORT;
  c.logMore.textContent = c.logOpen ? '로그 접기' : `로그 ${all.length - LOG_SHORT}개 더보기`;
  c.logMore.setAttribute('aria-expanded', String(!!c.logOpen));
}
function paintSteps(c) {
  const cur = STEPS.findIndex(([v]) => v === c.issue.progress);
  c.steps.forEach((b, i) => {
    b.classList.toggle('cur', i === cur); b.classList.toggle('done', cur >= 0 && i < cur);
    b.setAttribute('aria-pressed', String(i === cur));
  });
}
function chipFor(pr, kind) {
  if (kind === 'merged') {
    return el('a', { class: 'chip kind-merged', href: safeUrl(pr.url), target: '_blank', rel: 'noopener noreferrer',
      title: `${pr.title}\n${pr.repo}#${pr.number} · ${pr.author || ''} · Merged ${kstDate(pr.merged_at) || ''}` },
    el('span', { class: 'm', 'aria-hidden': 'true', text: '✓' }), el('span', { class: 'sr', text: 'Merged' }),
    el('span', { class: 't', text: `${repoShort(pr.repo)} #${pr.number}` }));
  }
  return el('a', { class: `chip kind-${kind}${pr.draft ? ' draft' : ''}`, href: safeUrl(pr.url), target: '_blank', rel: 'noopener noreferrer',
    title: `${pr.title}\n${pr.repo}#${pr.number} · ${pr.author || ''}${pr.draft ? ' · Draft' : ''} · CI ${CI_LABEL[pr.ci] || CI_LABEL.null}` },
  el('i', { class: `dot ci-${pr.ci || 'null'}` }), el('span', { class: 'sr', text: 'CI ' + (CI_LABEL[pr.ci] || CI_LABEL.null) }),
  el('span', { class: 't', text: `${repoShort(pr.repo)} #${pr.number}` }));
}
function updateCard(c, issue) {
  const old = c.issue;
  if (old && (c.pending || (old.meta_updated_at && (!issue.meta_updated_at || old.meta_updated_at > issue.meta_updated_at)))) {
    // response older than what this card already saved (or a save is still queued): keep local meta
    issue = Object.assign({}, issue, { server: old.server, server_src: old.server_src, progress: old.progress, progress_src: old.progress_src, memo: old.memo, meta_updated_at: old.meta_updated_at });
  }
  // the board data was requested before this card's last memo save finished: its memo may be the old one
  if (c.savedAt > state.boardAt) issue = Object.assign({}, issue, { memo: c.base });
  c.issue = issue;
  if (c.conflict && c.conflict.at < state.boardAt && !state.board.state_error && (issue.memo || '') !== c.conflict.theirs) showConflict(c, issue.memo || '');
  c.link.textContent = issue.key; c.link.href = safeUrl(issue.url);
  c.prio.textContent = issue.priority || ''; c.prio.hidden = !issue.priority;
  c.prio.className = 'badge' + (/blocker|critical|urgent/i.test(issue.priority || '') ? ' p-high' : /major|high/i.test(issue.priority || '') ? ' p-mid' : '');
  c.type.textContent = issue.type || ''; c.type.hidden = !issue.type;
  c.type.className = 'badge type ' + (TYPE_CLASS[(issue.type || '').toLowerCase()] || '');
  c.root.dataset.type = TYPE_CLASS[(issue.type || '').toLowerCase()] || '';
  const pv = issue.planned_versions || [];
  c.ver.textContent = pv.join(', '); c.ver.hidden = !pv.length; c.ver.title = pv.length ? 'Planned Version: ' + pv.join(', ') : '';
  const rawNeeded = issue.status && issue.column && issue.status.toUpperCase() !== issue.column;
  c.raw.textContent = rawNeeded ? issue.status : ''; c.raw.hidden = !rawNeeded;
  c.summary.textContent = issue.summary || ''; c.summary.title = issue.summary || '';
  const srv = issue.server || '';
  if (srv && ![...c.server.options].some((o) => o.value === srv)) c.server.append(el('option', { value: srv, text: srv }));
  if (document.activeElement !== c.server) c.server.value = srv;
  paintSteps(c); paintSrc(c); paintSessions(c);
  c.stage.hidden = !issue.stage_label;
  c.stage.className = `stage s-${issue.stage || ''}`;
  c.stage.replaceChildren(el('b', { text: issue.stage_label || '' }), issue.stage_detail ? el('span', { text: issue.stage_detail }) : '');
  c.root.classList.toggle('your-turn', issue.stage === 'review_ready' || issue.stage === 'merge_ready');
  paintAuto(c);
  c.plan.hidden = !issue.plan_at;
  c.plan.title = issue.plan_at ? `${shortTime(issue.plan_at)} 등록` : '';
  syncMemo(c);
  requestAnimationFrame(() => fitTa(c.memo, 480));
  c.chips.replaceChildren();
  for (const { pr, kind } of state.prsByKey.get(issue.key) || []) c.chips.append(chipFor(pr, kind));
  c.chips.hidden = !c.chips.childElementCount;
}
function setSave(c, cls, text) {
  clearTimeout(c.fadeTimer);
  c.save.className = 'save ' + cls; c.save.textContent = text;
  if (cls === 'ok') c.fadeTimer = setTimeout(() => { if (c.save.classList.contains('ok')) c.save.textContent = ''; }, 3000);
}
function syncMemo(c, leaving) {
  if (c.dirty || c.inflight || c.conflict || (!leaving && document.activeElement === c.memo)) return;
  c.base = c.issue.memo || '';
  if (c.memo.value !== c.base) { c.memo.value = c.base; fitTa(c.memo, 480); }
}
function showConflict(c, theirs) {
  c.conflict = { theirs, at: performance.now() }; c.dirty = true; c.again = false; clearTimeout(c.timer);
  setSave(c, 'fail', '저장 안 됨');
  c.conf.replaceChildren(conflictBox(theirs, (v) => {
    const mine = c.memo.value;
    if (v === 'both' && tooLong(theirs, mine)) return;
    c.conflict = null; c.conf.hidden = true; c.conf.replaceChildren();
    c.base = theirs; c.issue.memo = theirs;
    c.memo.value = v === 'mine' ? mine : v === 'both' ? joinMemo(theirs, mine) : theirs;
    fitTa(c.memo, 480);
    c.dirty = c.memo.value !== theirs;
    setSave(c, '', ''); flushMemo(c);
  }));
  c.conf.hidden = false;
}
function flushMemo(c) {
  clearTimeout(c.timer);
  if (!c.dirty || c.conflict) return;
  if (c.inflight) { c.again = true; return; }
  const value = c.memo.value;
  c.dirty = false;
  saveMeta(c, { memo: value, base_memo: c.base }, value);
}
function saveMeta(c, patch, memoSent, onFail) {
  if ('memo' in patch) return doSaveMeta(c, patch, memoSent, onFail);
  // server/progress: serialize per card so out-of-order PUTs can't leave the server with an older click
  c.pending = (c.pending || 0) + 1;
  c.chain = (c.chain || Promise.resolve()).then(() => doSaveMeta(c, patch, memoSent, onFail)).finally(() => { c.pending--; });
  return c.chain;
}
async function doSaveMeta(c, patch, memoSent, onFail) {
  const isMemo = 'memo' in patch;
  const lost = c.sent; // sent earlier without an answer: the server may have stored it
  if (isMemo) { c.inflight = true; c.sent = memoSent; }
  setSave(c, 'saving', '저장 중…');
  try {
    const saved = await api(`/api/issues/${encodeURIComponent(c.key)}/meta`, { method: 'PUT', body: patch });
    if (saved && typeof saved === 'object') {
      for (const k of ['server', 'progress']) if (k in patch && k in saved) { c.issue[k] = saved[k]; c.issue[k + '_src'] = saved[k + '_src'] || ''; }
      if (('server' in patch && !patch.server) || ('progress' in patch && !patch.progress)) setTimeout(loadBoard, 300); // released: show the automatic value
      if (saved.updated_at) c.issue.meta_updated_at = saved.updated_at;
    }
    if (isMemo) { c.issue.memo = memoSent; c.base = memoSent; c.sent = null; c.savedAt = performance.now(); }
    setSave(c, 'ok', '저장됨');
  } catch (e) {
    if (isMemo && e.status === 409 && e.data && e.data.memo === lost) { c.base = lost; c.dirty = c.again = true; return; }
    if (isMemo && e.status === 409 && e.data) { c.sent = null; showConflict(c, e.data.memo || ''); return; }
    if (isMemo) c.dirty = true;
    setSave(c, 'fail', '저장 실패');
    c.save.title = e.message;
    if (onFail) onFail();
  } finally {
    if (isMemo) {
      c.inflight = false;
      if (c.again || (c.dirty && c.save.classList.contains('ok'))) { c.again = false; flushMemo(c); }
    }
  }
}

function renderBoard() {
  const root = $('board');
  if (!state.boardLoaded) {
    if (state.boardErr) { root.replaceChildren(el('div', { class: 'state-box err' }, el('p', { text: '보드를 불러오지 못했습니다: ' + state.boardErr }), el('button', { class: 'btn', type: 'button', text: '다시 시도', onclick: loadBoard }))); return; }
    root.replaceChildren(...COLUMNS_DEFAULT.map((n) => el('div', { class: 'col', 'data-col': n }, el('div', { class: 'col-head' }, n), el('div', { class: 'col-body' }, el('div', { class: 'skel' }), el('div', { class: 'skel' })))));
    return;
  }
  syncVersionFilter();
  const b = state.board, f = filters();
  const cols = b.columns && b.columns.length ? b.columns : COLUMNS_DEFAULT;
  const seen = new Set();
  let shown = 0;
  // ensure columns exist
  const colEls = new Map();
  for (const old of [...root.children]) { if (!old.dataset.col || !cols.includes(old.dataset.col) || !old._body) old.remove(); else colEls.set(old.dataset.col, old); }
  cols.forEach((name, idx) => {
    let col = colEls.get(name);
    if (!col) {
      const cnt = el('span', { class: 'cnt' });
      const body = el('div', { class: 'col-body' });
      col = el('section', { class: 'col', 'data-col': name, 'aria-label': name }, el('div', { class: 'col-head' }, el('span', { text: name }), cnt), body);
      col._body = body; col._cnt = cnt; col._empty = el('div', { class: 'empty' });
    }
    if (root.children[idx] !== col) root.insertBefore(col, root.children[idx] || null);
    const items = sortByVersion(b.issues.filter((i) => (i.column || cols[0]) === name));
    const vis = items.filter((i) => matches(i, f));
    shown += vis.length;
    col._cnt.textContent = vis.length === items.length ? items.length : `${vis.length}/${items.length}`;
    let pos = 0;
    for (const issue of items) {
      let c = state.cards.get(issue.key);
      if (!c) { c = buildCard(issue); state.cards.set(issue.key, c); }
      updateCard(c, issue);
      seen.add(issue.key);
      c.root.hidden = !matches(issue, f);
      if (col._body.children[pos] !== c.root) col._body.insertBefore(c.root, col._body.children[pos] || null);
      pos++;
    }
    col._empty.textContent = items.length ? '조건에 맞는 이슈가 없습니다' : '이슈 없음';
    col._empty.hidden = vis.length > 0;
    if (col._empty.parentNode !== col._body || col._body.lastChild !== col._empty) col._body.append(col._empty);
  });
  for (const [k, c] of state.cards) if (!seen.has(k)) { if (c.root.contains(document.activeElement) || c.conflict || c.dirty || c.inflight) continue; c.root.remove(); state.cards.delete(k); }
  $('count-total').textContent = `${shown} / ${b.issues.length}건`;
}
async function loadBoard() {
  const at = performance.now();
  try {
    state.board = await api('/api/board'); state.boardAt = at; state.boardErr = null; state.boardLoaded = true;
    setBanner('board', state.board.source_ok === false ? `JIRA 조회 실패 (캐시 표시 중): ${state.board.error || '알 수 없는 오류'}` : null);
  } catch (e) { state.boardErr = e.message; if (!state.boardLoaded) setBanner('board', null); else setBanner('board', 'JIRA 보드 로드 실패: ' + e.message, 'err'); }
  renderBoard(); renderFetched(); paintAutoSwitch();
}

/* ---------- PRs ---------- */
const monthOk = (m) => /^\d{4}-(0[1-9]|1[0-2])$/.test(m || '');
const shiftMonth = (m, d) => { const [y, mo] = m.split('-').map(Number); const t = y * 12 + (mo - 1) + d; return `${Math.floor(t / 12)}-${String((t % 12) + 1).padStart(2, '0')}`; };

function indexPrs() {
  state.prsByKey = new Map();
  if (!state.prs) return;
  const seen = new Set();
  for (const [list, kind] of [[state.prs.to_review, 'review'], [state.prs.my_prs, 'mine'], [state.prs.merged, 'merged']]) {
    for (const pr of list || []) {
      if (!pr.jira_key) continue;
      const id = `${pr.jira_key} ${pr.repo}#${pr.number}`;
      if (seen.has(id)) continue; seen.add(id);
      if (!state.prsByKey.has(pr.jira_key)) state.prsByKey.set(pr.jira_key, []);
      state.prsByKey.get(pr.jira_key).push({ pr, kind });
      for (const tc of (kind === 'mine' && pr.tcs) || []) { // TC PRs are opened by a bot, so they are not in my_prs
        const tid = `${pr.jira_key} ${tc.repo}#${tc.number}`;
        if (tc.changed && !seen.has(tid)) { seen.add(tid); state.prsByKey.get(pr.jira_key).push({ pr: tc, kind }); }
      }
    }
  }
}
async function loadPrs() {
  const month = state.month;
  try {
    const data = await api('/api/prs?month=' + encodeURIComponent(month));
    if (month !== state.month) return;
    state.prs = data; state.prsErr = null; state.prsMonth = month;
    setBanner('prs', data.source_ok === false ? `PR 조회 실패 (캐시 표시 중): ${data.error || '알 수 없는 오류'}` : null);
  } catch (e) { state.prsErr = e.message; setBanner('prs', 'PR 로드 실패: ' + e.message, 'err'); }
  indexPrs(); renderCalendar(); renderLists(); renderFetched();
  if (state.board) renderBoard();
  if (state.doneLoaded) renderDone();
}

function prChip(pr, kind) { return chipFor(pr, kind); }
function renderCalendar() {
  const [y, m] = state.month.split('-').map(Number);
  $('m-title').textContent = `${y}년 ${m}월`;
  const link = $('dash-link');
  const url = state.prs && state.prs.pr_dashboard_url;
  link.hidden = !url; if (url) link.href = safeUrl(url);
  const root = $('cal');
  if (!state.prs) { root.replaceChildren(state.prsErr ? el('div', { class: 'state-box err' }, el('p', { text: 'PR을 불러오지 못했습니다: ' + state.prsErr }), el('button', { class: 'btn', type: 'button', text: '다시 시도', onclick: loadPrs })) : el('div', { class: 'skel', style: 'height:480px' })); return; }
  const byDate = new Map();
  for (const [list, kind] of [[state.prs.to_review, 'review'], [state.prs.my_prs, 'mine']]) {
    for (const pr of list || []) { const d = kstDate(pr.created_at); if (!d) continue; if (!byDate.has(d)) byDate.set(d, []); byDate.get(d).push({ pr, kind }); }
  }
  const first = new Date(Date.UTC(y, m - 1, 1));
  const lead = (first.getUTCDay() + 6) % 7;
  const dim = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const rows = Math.ceil((lead + dim) / 7);
  const today = todayKst();
  const grid = el('div', { class: 'cal-grid', role: 'grid', 'aria-label': `${y}년 ${m}월` });
  DOW.forEach((d, i) => grid.append(el('div', { class: 'dow' + (i > 4 ? ' we' : ''), role: 'columnheader', text: d })));
  for (let i = 0; i < rows * 7; i++) {
    const dt = new Date(Date.UTC(y, m - 1, 1 - lead + i));
    const iso = dt.toISOString().slice(0, 10);
    const out = dt.getUTCMonth() !== m - 1;
    const items = byDate.get(iso) || [];
    const open = state.expanded.has(iso);
    const list = open ? items : items.slice(0, 3);
    const cell = el('div', { class: 'day' + (out ? ' out' : '') + (iso === today ? ' today' : ''), role: 'gridcell', 'aria-label': `${iso} PR ${items.length}건` },
      el('div', { class: 'dn' }, el('span', { text: String(dt.getUTCDate()) })));
    for (const it of list) cell.append(prChip(it.pr, it.kind));
    if (items.length > 3) cell.append(el('button', { type: 'button', class: 'more', text: open ? '접기' : `+${items.length - 3}개 더보기`, 'aria-expanded': String(open),
      onclick: () => { open ? state.expanded.delete(iso) : state.expanded.add(iso); renderCalendar(); } }));
    grid.append(cell);
  }
  root.replaceChildren(grid);
}
function renderLists() {
  for (const [ul, nEl, key, kind] of [[$('list-review'), $('n-review'), 'to_review', 'review'], [$('list-mine'), $('n-mine'), 'my_prs', 'mine']]) {
    const list = state.prs ? (state.prs[key] || []).slice().sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || '')) : [];
    nEl.textContent = state.prs ? `${list.length}건` : '';
    ul.replaceChildren();
    if (!state.prs) { ul.append(el('li', { class: 'empty-li', text: state.prsErr ? '불러오지 못했습니다' : '불러오는 중…' })); continue; }
    if (!list.length) { ul.append(el('li', { class: 'empty-li', text: '열린 PR이 없습니다' })); continue; }
    for (const pr of list) {
      const meta = el('div', { class: 'pl' },
        el('i', { class: `dot ci-${pr.ci || 'null'}`, title: 'CI ' + (CI_LABEL[pr.ci] || CI_LABEL.null) }),
        el('span', { class: 'repo', text: `${repoShort(pr.repo)}#${pr.number}` }),
        el('span', { text: pr.author || '' }),
        pr.draft ? el('span', { class: 'badge', text: 'Draft' }) : null,
        pr.review_decision ? el('span', { class: 'badge', text: pr.review_decision }) : null,
        pr.jira_key ? el('span', { class: 'badge', text: pr.jira_key }) : null,
        el('span', { text: pr.updated_at ? rel(pr.updated_at) : '', title: pr.updated_at ? fmtTime(pr.updated_at) : '' }));
      ul.append(el('li', { class: pr.draft ? 'draft' : '' },
        el('a', { class: 'pt', href: safeUrl(pr.url), target: '_blank', rel: 'noopener noreferrer', text: pr.title || '(제목 없음)' }), meta));
    }
  }
}
function setMonth(m, push) {
  if (!monthOk(m)) m = todayKst().slice(0, 7);
  if (m !== state.month) { state.month = m; state.prs = null; state.prsErr = null; renderCalendar(); renderLists(); loadPrs(); }
  if (push) location.hash = `#prs/${m}`;
}

/* ---------- header / views ---------- */
function renderFetched() {
  const box = $('fetched'); box.replaceChildren();
  const add = (l, iso) => box.append(el('div', {}, l + ' ', el('b', { text: iso ? fmtTime(iso) : '-' })));
  add('JIRA', state.board && state.board.fetched_at);
  add('PR', state.prs && (state.prs.mine_at || state.prs.fetched_at));
}
function showView(v) {
  state.view = v;
  $('view-done').hidden = v !== 'done';
  $('link-done').classList.toggle('on', v === 'done');
  if (v === 'done' && !state.doneLoaded) loadDone();
  for (const t of document.querySelectorAll('.tab')) t.setAttribute('aria-selected', String(t.dataset.view === v));
  $('view-board').hidden = v !== 'board'; $('view-prs').hidden = v !== 'prs';
}
function onHash() {
  const m = /^#(board|prs|done)(?:\/(\d{4}-\d{2}))?$/.exec(location.hash);
  const v = m ? m[1] : 'board';
  showView(v);
  setMonth(m && m[2] && monthOk(m[2]) ? m[2] : (state.month || todayKst().slice(0, 7)), false);
}

async function refreshAll() {
  const btn = $('btn-refresh');
  if (btn.disabled) return;
  btn.disabled = true; btn.classList.add('is-loading'); btn.querySelector('.label').textContent = '업데이트 중…';
  try {
    const r = await api('/api/refresh', { method: 'POST', body: { what: 'all' } });
    setBanner('refresh-all', null);
    await Promise.all([loadBoard(), loadPrs(), state.doneLoaded || state.view === 'done' ? loadDone() : null]);
    for (const [k, label] of [['board', 'JIRA'], ['prs', 'PR'], ['done', '완료 업무']]) {
      const s = r && r[k];
      if (s && s.ok === false) setBanner('refresh-' + k, `${label} 업데이트 실패: ${s.error || '알 수 없는 오류'}`, 'err');
      else setBanner('refresh-' + k, null);
    }
  } catch (e) {
    setBanner('refresh-all', '업데이트 요청 실패: ' + e.message, 'err');
  } finally {
    btn.disabled = false; btn.classList.remove('is-loading'); btn.querySelector('.label').textContent = '업데이트';
  }
}

/* ---------- completed work (hidden page, #done) ---------- */
async function loadDone() {
  const list = $('done-list'), at = performance.now();
  if (!state.doneLoaded) list.replaceChildren(el('div', { class: 'empty', text: '불러오는 중…' }));
  try {
    const d = await api('/api/done');
    // don't let a reload overwrite memos that are unsaved or still saving
    for (const i of d.issues || []) { 
      const s = doneSaves.get(i.key);
      if (!s) continue;
      if (s.conflict && s.conflict.at < at && !d.state_error) s.conflict.theirs = i.memo || '';
      if (s.dirty || s.inflight || s.conflict) i.memo = s.issue.memo;
      else if (s.savedAt > at) i.memo = s.base;
    }
    state.done = d; state.doneLoaded = true;
    setBanner('src-done', d.source_ok === false ? `완료 업무 업데이트 실패(캐시 표시 중): ${d.error || ''}` : null, 'err');
    syncDoneFilters(); renderDone();
  } catch (e) {
    if (!state.doneLoaded) list.replaceChildren(el('div', { class: 'empty', text: '불러오기 실패: ' + e.message }));
    else setBanner('src-done', '완료 업무 불러오기 실패: ' + e.message, 'err');
  }
}
function fillSelect(id, values) {
  const sel = $(id), cur = sel.value;
  while (sel.options.length > 1) sel.remove(1);
  for (const v of values) sel.append(el('option', { value: v, text: v }));
  sel.value = values.includes(cur) ? cur : '';
}
function syncDoneFilters() {
  const is = state.done.issues || [];
  const uniq = (f) => [...new Set(is.map(f).filter(Boolean))];
  fillSelect('d-year', uniq((i) => (kstDate(i.resolved) || '').slice(0, 4)).sort().reverse());
  fillSelect('d-type', uniq((i) => i.type).sort());
  fillSelect('d-res', uniq((i) => i.resolution).sort());
}
// Editable memo on the completed page: debounced autosave (800ms) + on blur, one PUT in flight per key.
const doneSaves = new Map();
function doneMemo(i) {
  const st = el('span', { class: 'save', role: 'status' });
  const ta = el('textarea', { class: 'd-memo-input', rows: '1', maxlength: '4000', placeholder: '메모 추가', 'aria-label': `${i.key} 메모`, 'data-key': i.key });
  ta.value = i.memo || '';
  const s = doneSaves.get(i.key) || { timer: 0, inflight: false, again: false };
  doneSaves.set(i.key, s);
  s.ta = ta; s.st = st; s.issue = i; s.conf = el('div', { class: 'd-conf', hidden: true });
  if (!s.dirty && !s.inflight && !s.conflict) s.base = i.memo || '';
  if (s.conflict) showDoneConflict(i.key, s.conflict.theirs);
  if (s.inflight) { st.className = 'save saving'; st.textContent = '저장 중…'; }
  const fit = () => fitTa(ta, 480);
  ta.addEventListener('input', () => { i.memo = ta.value; s.dirty = true; clearTimeout(s.timer); if (!s.conflict) s.timer = setTimeout(() => saveDoneMemo(i.key), 800); fit(); });
  ta.addEventListener('blur', () => { if (s.dirty) { clearTimeout(s.timer); saveDoneMemo(i.key); } });
  requestAnimationFrame(fit);
  return el('div', { class: 'd-memo' }, ta, st, s.conf);
}
function showDoneConflict(key, theirs) {
  const s = doneSaves.get(key);
  s.conflict = { theirs, at: performance.now() }; s.dirty = true; s.again = false; clearTimeout(s.timer);
  s.st.className = 'save fail'; s.st.textContent = '저장 안 됨';
  s.conf.replaceChildren(conflictBox(theirs, (v) => {
    const mine = s.ta.value;
    if (v === 'both' && tooLong(theirs, mine)) return;
    s.conflict = null; s.conf.hidden = true; s.conf.replaceChildren(); s.base = theirs;
    s.issue.memo = s.ta.value = v === 'mine' ? mine : v === 'both' ? joinMemo(theirs, mine) : theirs;
    fitTa(s.ta, 480);
    s.dirty = s.ta.value !== theirs;
    s.st.className = 'save'; s.st.textContent = '';
    if (s.dirty) saveDoneMemo(key);
  }));
  s.conf.hidden = false;
}
async function saveDoneMemo(key) {
  const s = doneSaves.get(key);
  if (!s || s.conflict) return;
  if (s.inflight) { s.again = true; return; }
  s.inflight = true; s.dirty = false;
  const memo = s.issue.memo || '', lost = s.sent;
  s.sent = memo;
  s.st.className = 'save saving'; s.st.textContent = '저장 중…';
  try {
    const saved = await api(`/api/issues/${encodeURIComponent(key)}/meta`, { method: 'PUT', body: { memo, base_memo: s.base || '' } });
    s.base = memo; s.sent = null; s.savedAt = performance.now();
    if (saved && saved.updated_at) s.issue.meta_updated_at = saved.updated_at;
    s.st.className = 'save ok'; s.st.textContent = '저장됨'; s.st.title = '';
  } catch (e) {
    if (e.status === 409 && e.data && e.data.memo === lost) { s.base = lost; s.dirty = s.again = true; return; }
    if (e.status === 409 && e.data) { s.sent = null; showDoneConflict(key, e.data.memo || ''); return; }
    s.dirty = true;
    s.st.className = 'save fail'; s.st.textContent = '저장 실패'; s.st.title = e.message;
  } finally {
    s.inflight = false;
    if (s.again) { s.again = false; saveDoneMemo(key); }
  }
}
function renderDone() {
  if (!state.doneLoaded) return;
  // keep typing intact across re-renders (refresh / filter change)
  const act = document.activeElement;
  const focusKey = act && act.classList && act.classList.contains('d-memo-input') ? act.dataset.key : null;
  const sel = focusKey ? [act.selectionStart, act.selectionEnd] : null;
  setTimeout(() => {
    if (!focusKey) return;
    const ta = document.querySelector(`.d-memo-input[data-key="${CSS.escape(focusKey)}"]`);
    if (ta) { ta.focus(); try { ta.setSelectionRange(sel[0], sel[1]); } catch (_) { /* ignore */ } }
  }, 0);
  const all = state.done.issues || [];
  const q = $('d-text').value.trim().toLowerCase(), y = $('d-year').value, t = $('d-type').value, r = $('d-res').value;
  const vis = all.filter((i) => {
    if ((doneSaves.get(i.key) || {}).conflict) return true; // never hide text that is saved nowhere
    const day = kstDate(i.resolved) || '';
    if (y && !day.startsWith(y)) return false;
    if (t && i.type !== t) return false;
    if (r && i.resolution !== r) return false;
    const hay = `${i.key} ${i.summary} ${i.memo || ''} ${(i.planned_versions || []).join(' ')} ${(i.fix_versions || []).join(' ')}`.toLowerCase();
    return !q || hay.includes(q);
  });
  $('done-count').textContent = vis.length === all.length ? `${all.length}건` : `${vis.length} / ${all.length}건`;
  const list = $('done-list');
  if (!vis.length) { list.replaceChildren(el('div', { class: 'empty', text: all.length ? '조건에 맞는 완료 업무가 없습니다.' : '완료된 업무가 없습니다.' })); return; }
  const groups = new Map();
  for (const i of vis) { const m = (kstDate(i.resolved) || '날짜 없음').slice(0, 7); if (!groups.has(m)) groups.set(m, []); groups.get(m).push(i); }
  const frag = document.createDocumentFragment();
  for (const [m, items] of groups) {
    const ul = el('ul', { class: 'done-rows' });
    for (const i of items) {
      const tc = TYPE_CLASS[(i.type || '').toLowerCase()] || '';
      const vers = [...new Set([...(i.fix_versions || []), ...(i.planned_versions || [])])];
      const fixed = /^(fixed|done|completed)$/i.test(i.resolution || '');
      ul.append(el('li', { class: 'done-row', 'data-type': tc },
        el('span', { class: 'd-date', text: (kstDate(i.resolved) || '').slice(5) }),
        el('a', { class: 'key', href: safeUrl(i.url), target: '_blank', rel: 'noopener noreferrer', text: i.key }),
        el('span', { class: 'badge type ' + tc, text: i.type || '' }),
        el('span', { class: 'd-sum', title: i.summary || '', text: i.summary || '' }),
        vers.length ? el('span', { class: 'badge ver', text: vers.join(', ') }) : null,
        el('span', { class: 'badge ' + (fixed ? 'res-ok' : 'res-other'), text: i.resolution || i.status || '' }),
        ...(state.prsByKey.get(i.key) || []).map(({ pr, kind }) => chipFor(pr, kind)),
        (i.auto_log || []).length ? el('span', { class: 'd-auto', title: i.auto_log.slice().reverse().map((x) => `${shortTime(x.at)} ${hostServer(x.host)} ${x.text}`).join('\n'), text: '로그: ' + (i.auto_log.filter((x) => x.kind !== 'turn').pop() || i.auto_log[i.auto_log.length - 1]).text }) : null,
        doneMemo(i)));
    }
    frag.append(el('section', { class: 'done-group' }, el('h3', {}, el('span', { text: m }), el('span', { class: 'n', text: `${items.length}건` })), ul));
  }
  list.replaceChildren(frag);
}

/* ---------- notifications (Claude sessions) ---------- */
const ev = { stateErr: null, rev: null, lastId: null, items: [], unread: 0 };
function notiLabel(x) { return `${x.server || hostServer(x.host)} · ${x.key || x.title || '세션'}`; }
function notiText(x) {
  return { head: x.head || '결정 필요', body: (x.text || '').replace(/\s+/g, ' ').slice(0, 220) };
}
function showCard(c) {
  if (state.view !== 'board') location.hash = '#board';
  setTimeout(() => { c.root.scrollIntoView({ block: 'center', behavior: 'smooth' }); c.root.classList.add('flash'); setTimeout(() => c.root.classList.remove('flash'), 1600); }, 60);
}
function openNoti(x) {
  api('/api/notifications/read', { method: 'POST', body: { ids: [x.id] } }).then(pollEvents).catch(() => {});
  const c = x.key && state.cards.get(x.key);
  if (c) showCard(c);
  togglePanel(false);
}
function notiItem(x, tag) {
  const t = notiText(x);
  return el(tag, { class: `noti k-${x.kind}${x.read ? '' : ' unread'}`, title: x.title || '' },
    el('div', { class: 'n-top' }, el('span', { class: 'n-kind', text: t.head }), el('b', { text: notiLabel(x) }), el('span', { class: 'n-time', text: ago(x.at) })),
    t.body ? el('div', { class: 'n-body', text: t.body }) : null);
}
function renderBell() {
  const n = ev.unread;
  $('bell-n').textContent = n > 99 ? '99+' : String(n); $('bell-n').hidden = !n;
  $('btn-bell').classList.toggle('has', n > 0);
  $('btn-bell').setAttribute('aria-label', `알림 ${n}건`);
  document.title = (n ? `(${n}) ` : '') + 'CJ Work Board';
  if (!$('noti-panel').hidden) renderPanel();
}
function renderPanel() {
  const ul = $('noti-list');
  ul.replaceChildren(...(ev.items.length ? ev.items.map((x) => { const li = notiItem(x, 'li'); li.tabIndex = 0; li.addEventListener('click', () => openNoti(x)); li.addEventListener('keydown', (e) => { if (e.key === 'Enter') openNoti(x); }); return li; })
    : [el('li', { class: 'n-empty', text: '알림이 없습니다' })]));
}
function togglePanel(open) {
  const p = $('noti-panel');
  p.hidden = open === undefined ? !p.hidden : !open;
  $('btn-bell').setAttribute('aria-expanded', String(!p.hidden));
  if (!p.hidden) renderPanel();
}
function toast(x) {
  const t = notiItem(x, 'div'); t.classList.add('toast');
  t.addEventListener('click', () => { openNoti(x); t.remove(); });
  $('toasts').append(t);
  setTimeout(() => t.remove(), 30000);
}
let audioCtx = null;
function beep() {
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    [880, 660, 880].forEach((f, i) => {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain(), t0 = audioCtx.currentTime + i * 0.16;
      o.frequency.value = f; g.gain.setValueAtTime(0.0001, t0); g.gain.exponentialRampToValueAtTime(0.15, t0 + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.14);
      o.connect(g).connect(audioCtx.destination); o.start(t0); o.stop(t0 + 0.15);
    });
  } catch (_) { /* audio blocked until the page gets a click */ }
}
// Every session that is stopped on a question, including those without a card on the board.
function renderWaiting(sessions) {
  const list = sessions.filter((s) => s.state === 'waiting');
  $('waiting').hidden = !list.length;
  $('waiting').replaceChildren(el('b', { text: `결정 대기 ${list.length}` }), ...list.map((s) => {
    const c = s.key && state.cards.get(s.key);
    return el('span', { class: 'w-item', title: `${s.title || ''}\n${s.ask || ''}`.trim() },
      el('button', { type: 'button', class: 'w-go', disabled: !c, onclick: () => { showCard(c); if (c.issue.autopilot && c.issue.autopilot.id && (s.session_id || '').startsWith(c.issue.autopilot.id)) openChat(c.key); } }, el('b', { text: `${s.server || s.host} · ${s.key || s.title || '세션'}` }), ' ' + (s.ask || '').replace(/\s+/g, ' ')),
      el('button', { type: 'button', class: 'w-x', text: '×', 'aria-label': '이 대기 표시 지우기', title: '이 대기 표시 지우기', onclick: () => api('/api/sessions/dismiss', { method: 'POST', body: { session_id: s.session_id } }).then(pollEvents).catch(() => {}) }));
  }));
}
// A new version was deployed: this tab still runs the old page. Reload, but never under something being typed or read.
function busyTab() {
  const a = document.activeElement;
  return !!(chat.key || document.querySelector('dialog[open]') || (a && /^(TEXTAREA|INPUT|SELECT)$/.test(a.tagName))
    || [...doneSaves.values(), ...state.cards.values()].some((x) => x.dirty || x.inflight || x.pending || x.conflict));
}
function checkVersion(v) {
  if (!ev.version) ev.version = v;
  if (!v || v === ev.version) return;
  if (busyTab()) setBanner('version', '새 버전이 배포됐습니다. 하던 일을 마치면 자동으로 새로고침합니다.');
  else window.location.reload();
}
async function pollEvents() {
  let d;
  try { d = await api('/api/events'); } catch (_) { return; }
  checkVersion(d.version);
  const maxId = d.items.reduce((m, x) => Math.max(m, x.id), 0);
  if (ev.lastId !== null) {
    const fresh = d.items.filter((x) => x.id > ev.lastId && !x.read).reverse();
    fresh.slice(-4).forEach(toast);
    if (fresh.length) beep();
  }
  ev.lastId = Math.max(ev.lastId || 0, maxId);
  const stateErr = d.state_error || null;
  if (stateErr !== ev.stateErr) {  // only on change, so a dismissed banner stays dismissed
    ev.stateErr = stateErr;
    setBanner('state', stateErr ? `메모·서버·진행상태 파일을 읽지 못했습니다. 고칠 때까지 값이 비어 보일 수 있고 저장되지 않습니다. (${stateErr})` : null, 'err');
    if (!stateErr) { loadBoard(); if (state.doneLoaded) loadDone(); }
  }
  ev.items = d.items; ev.unread = d.unread; renderBell(); renderWaiting(d.sessions || []);
  if (ev.rev !== null && d.rev !== ev.rev) {
    loadBoard();
    if (state.doneLoaded) {  // the done list is rebuilt on render: never under a memo being typed
      const a = document.activeElement;
      if (a && a.classList && a.classList.contains('d-memo-input')) { if (!ev.doneDeferred) { ev.doneDeferred = true; a.addEventListener('blur', () => { ev.doneDeferred = false; loadDone(); }, { once: true }); } }
      else loadDone();
    }
    if (state.month) loadPrs();
  }
  ev.rev = d.rev;
}

/* ---------- autopilot: status on the card, chat with the session ---------- */
const AUTO_LABEL = { queued: '대기중', starting: '세션 여는 중', running: '진행', paused: '일시정지', done: '종료', error: '실패' };
const VIEW_LABEL = { working: '작업중', dialog: '확인 창에서 대기', idle: '차례를 마치고 대기' };
function autoText(j) {
  const what = j.asked && j.view !== 'working' ? '답변 기다리는 중' : j.state === 'running' ? VIEW_LABEL[j.view] || '진행' : AUTO_LABEL[j.state] || j.state;
  return [j.host, what, j.attached ? '터미널 접속중' : '', j.why, j.error].filter(Boolean).join(' · ');
}
function paintAuto(c) {
  const j = c.issue.autopilot, startable = /^CBRD-/.test(c.key) && c.issue.column === 'ANALYSIS';
  c.auto.hidden = !j && !startable;
  c.auto.className = 'auto' + (j && j.error ? ' bad' : '');
  const btn = (text, fn) => el('button', { type: 'button', class: 'btn sm', text, onclick: fn });
  const start = (text) => btn(text, () => autoPost(`/${c.key}/start`, {}).then(loadBoard).catch((e) => window.alert(e.message)));
  c.auto.replaceChildren(el('b', { text: '자동' }), el('span', { text: j ? autoText(j) : '맡기지 않음' }),
    !j ? start('맡기기') : j.state === 'error' ? start('다시 시도') : j.id ? btn('대화', () => openChat(c.key)) : '');
}
async function openPlan(c) {
  const d = $('plan'), key = c.key;
  d.dataset.key = key;
  $('plan-key').textContent = `${key} 문제점·구현 계획`; $('plan-at').textContent = c.issue.summary || '';
  $('plan-chat').hidden = !(c.issue.autopilot && c.issue.autopilot.id);
  $('plan-body').replaceChildren(el('p', { text: '불러오는 중…' }));
  if (!d.open) d.showModal();
  let kids;
  try {
    const r = await api(`/api/issues/${key}/plan`);
    kids = window.mdNodes(r.text);
    if (d.dataset.key === key) $('plan-at').textContent = `${shortTime(r.at)} ${hostServer(r.host)} · ${c.issue.summary || ''}`;
  } catch (e) { kids = [el('p', { class: 'chat-err', text: '계획을 불러오지 못했습니다: ' + e.message })]; }
  if (d.dataset.key === key) { $('plan-body').replaceChildren(...kids); $('plan-body').scrollTop = 0; }
}
function paintAutoSwitch() {
  const a = state.board && state.board.autopilot, b = $('btn-auto');
  if (!a) return;
  b.setAttribute('aria-pressed', String(a.enabled));
  b.textContent = a.enabled ? `자동 배분 켜짐 · ${a.limit}건` : '자동 배분 꺼짐';
}
// Asks for the password when the server wants a login, then repeats the request once.
async function autoCall(path, opts) {
  try { return await api('/api/autopilot' + path, opts); } catch (e) {
    if (e.status !== 401) throw e;
    if (!await askLogin()) throw new Error('로그인이 필요합니다');
    return api('/api/autopilot' + path, opts);
  }
}
const autoPost = (path, body) => autoCall(path, { method: 'POST', body });
let loginWait = null;
function askLogin() {
  if (loginWait) return loginWait;
  loginWait = new Promise((done) => {
    const d = $('login'), end = (ok) => { d.onclose = null; if (d.open) d.close(); $('login-pw').value = ''; loginWait = null; done(ok); };
    $('login-err').textContent = '';
    d.onclose = () => end(false);
    $('login-cancel').onclick = () => end(false);
    $('login-form').onsubmit = async (e) => {
      e.preventDefault();
      try { await api('/api/autopilot/login', { method: 'POST', body: { password: $('login-pw').value } }); end(true); } catch (x) { $('login-err').textContent = x.message; }
    };
    d.showModal(); $('login-pw').focus();
  });
  return loginWait;
}
const chat = { key: null, offset: 0, timer: 0, busy: false, drafts: new Map() };
function openChat(key) {
  if (chat.key === key) { $('chat-text').focus(); return; }
  if (chat.key) chat.drafts.set(chat.key, $('chat-text').value);
  Object.assign(chat, { key, offset: 0 });
  $('chat-key').textContent = key; $('chat-state').textContent = '불러오는 중…'; $('chat-err').textContent = '';
  $('chat-log').replaceChildren(); $('chat-attach-row').hidden = true; $('chat-pause').hidden = true;
  $('chat-text').value = chat.drafts.get(key) || ''; $('chat-now').checked = false;
  $('chat').hidden = false; document.body.classList.add('chatting'); $('chat-text').focus();
  pollChat();
}
function closeChat() {
  if (chat.key) chat.drafts.set(chat.key, $('chat-text').value);
  chat.key = null; clearTimeout(chat.timer); $('chat').hidden = true; document.body.classList.remove('chatting');
}
const WHO = { user: '나', board: '보드', agent: '에이전트' };
function chatLine(m) {
  if (m.role === 'tool') return el('div', { class: 'm by-tool', text: m.text });
  const body = m.role === 'user' ? el('div', { class: 'm-body', text: m.text }) : el('div', { class: 'm-body md' }, ...window.mdNodes(m.text));
  const last = body.lastElementChild;
  if (m.role === 'agent' && last && last.tagName === 'P' && /[?？]$/.test(last.textContent.trim())) last.className = 'ask'; // what the user has to answer
  const head = el('div', { class: 'm-head', text: `${WHO[m.role]} · ${m.wait ? '전달 대기' : shortTime(m.at)}` });
  if (m.role !== 'board' || m.text.length < 300) return el('div', { class: `m by-${m.role}${m.wait ? ' wait' : ''}` }, head, body);
  return el('details', { class: 'm by-board' }, el('summary', { text: `보드 · ${shortTime(m.at)} · ${m.text.slice(0, 80)}…` }), body);
}
async function pollChat() {
  const key = chat.key;
  clearTimeout(chat.timer);
  if (!key) return;
  if (chat.busy) { chat.timer = setTimeout(pollChat, 500); return; }
  chat.busy = true;
  let again = 3000;
  try {
    const first = chat.offset === 0, r = await autoCall(`/${key}/chat?offset=${chat.offset}`);
    if (key !== chat.key) return;
    const log = $('chat-log'), stick = first || log.scrollHeight - log.scrollTop - log.clientHeight < 60;
    if (r.offset < chat.offset) log.replaceChildren();
    for (const w of log.querySelectorAll('.wait')) w.remove();
    log.append(...r.messages.map(chatLine), ...r.outbox.map((m) => chatLine(Object.assign({ role: 'user', wait: true }, m))));
    chat.offset = r.offset;
    if (stick) log.scrollTop = log.scrollHeight;
    $('chat-state').textContent = autoText(r.job);
    $('chat-attach').textContent = r.attach; $('chat-attach-row').hidden = !r.attach;
    const p = $('chat-pause'), paused = r.job.state === 'paused';
    p.hidden = !paused && r.job.state !== 'running'; p.textContent = paused ? '다시 진행' : '일시정지'; p.dataset.act = paused ? 'resume' : 'pause';
    $('chat-now-row').hidden = r.job.view !== 'working';
    if (chat.pollErr) { chat.pollErr = false; $('chat-err').textContent = ''; }
  } catch (e) {
    if (key !== chat.key) return;
    chat.pollErr = true; $('chat-err').textContent = e.message; again = 10000;
    if (e.message === '로그인이 필요합니다') { closeChat(); return; }
  } finally { chat.busy = false; if (key === chat.key) chat.timer = setTimeout(pollChat, again); }
}
async function sendChat() {
  const key = chat.key, text = $('chat-text').value.trim();
  if (!key || !text || chat.sending) return;
  chat.sending = true; $('chat-err').textContent = '';
  try {
    await autoPost(`/${key}/say`, { text, interrupt: !$('chat-now-row').hidden && $('chat-now').checked });
    chat.drafts.delete(key);
    if (key === chat.key) { $('chat-text').value = ''; $('chat-now').checked = false; $('chat-log').scrollTop = $('chat-log').scrollHeight; pollChat(); }
  } catch (e) { $('chat-err').textContent = '보내지 못했습니다: ' + e.message; } finally { chat.sending = false; }
}
function initAuto() {
  $('btn-auto').addEventListener('click', async () => {
    const a = state.board && state.board.autopilot;
    if (!a) return;
    if (!window.confirm(a.enabled ? '자동 배분을 끌까요? 이미 진행 중인 세션은 계속됩니다.' : 'Analysis 이슈를 자동으로 서버에 맡길까요?')) return;
    try { await autoPost('', { enabled: !a.enabled }); loadBoard(); } catch (e) { window.alert(e.message); }
  });
  $('chat-close').addEventListener('click', closeChat);
  $('plan-close').addEventListener('click', () => $('plan').close());
  $('plan').addEventListener('click', (e) => { if (e.target === $('plan')) $('plan').close(); }); // outside the box
  $('plan-chat').addEventListener('click', () => { $('plan').close(); openChat($('plan').dataset.key); });
  $('chat-pause').addEventListener('click', async (e) => {
    const act = e.target.dataset.act;
    if (act === 'pause' && !window.confirm('하던 작업을 멈추고 일시정지할까요?')) return;
    try { await autoPost(`/${chat.key}/${act}`, {}); pollChat(); } catch (x) { $('chat-err').textContent = x.message; }
  });
  $('chat-form').addEventListener('submit', (e) => { e.preventDefault(); sendChat(); });
  $('chat-text').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendChat(); } });
}

/* ---------- init ---------- */
function init() {
  initAuto();
  for (const t of document.querySelectorAll('.tab')) t.addEventListener('click', () => {
    location.hash = t.dataset.view === 'prs' ? `#prs/${state.month || todayKst().slice(0, 7)}` : '#board';
  });
  $('btn-refresh').addEventListener('click', refreshAll);
  $('m-prev').addEventListener('click', () => setMonth(shiftMonth(state.month, -1), true));
  $('m-next').addEventListener('click', () => setMonth(shiftMonth(state.month, 1), true));
  $('m-today').addEventListener('click', () => setMonth(todayKst().slice(0, 7), true));
  const setTopbarH = () => document.documentElement.style.setProperty('--topbar-h', document.querySelector('.topbar').offsetHeight + 'px');
  setTopbarH(); window.addEventListener('resize', setTopbarH);
  for (const id of ['f-text', 'f-server', 'f-progress', 'f-version']) $(id).addEventListener('input', () => state.boardLoaded && renderBoard());
  $('f-reset').addEventListener('click', () => { $('f-text').value = ''; $('f-server').value = ''; $('f-progress').value = ''; $('f-version').value = ''; if (state.boardLoaded) renderBoard(); });
  for (const id of ['d-text', 'd-year', 'd-type', 'd-res']) $(id).addEventListener('input', renderDone);
  window.addEventListener('hashchange', onHash);
  window.addEventListener('beforeunload', () => { for (const [key, d] of doneSaves) if (d.dirty && !d.inflight && !d.conflict) { d.sent = d.issue.memo || ''; try { fetch(`/api/issues/${encodeURIComponent(key)}/meta`, { method: 'PUT', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ memo: d.issue.memo || '', base_memo: d.base || '' }) }); } catch (_) { /* ignore */ } } });
  window.addEventListener('beforeunload', () => { for (const c of state.cards.values()) if (c.dirty && !c.inflight && !c.conflict) { c.sent = c.memo.value; try { fetch(`/api/issues/${encodeURIComponent(c.key)}/meta`, { method: 'PUT', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ memo: c.memo.value, base_memo: c.base }) }); } catch (_) { /* ignore */ } } });
  window.addEventListener('beforeunload', (e) => { // text not known to be saved (just typed, failed or in conflict)
    if ([...doneSaves.values(), ...state.cards.values()].some((x) => x.conflict || x.dirty)) { e.preventDefault(); e.returnValue = ''; }
  });
  $('btn-bell').addEventListener('click', (e) => { e.stopPropagation(); togglePanel(); });
  $('noti-readall').addEventListener('click', (e) => { e.stopPropagation(); api('/api/notifications/read', { method: 'POST', body: { all: true } }).then(pollEvents).catch(() => {}); });
  document.addEventListener('click', (e) => { if (!$('noti-panel').hidden && !$('noti-panel').contains(e.target)) togglePanel(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') togglePanel(false); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) pollEvents(); });
  window.addEventListener('resize', () => { for (const c of state.cards.values()) fitTa(c.memo, 480); });
  renderBoard();
  onHash();
  loadBoard();
  pollEvents(); setInterval(pollEvents, POLL_MS);
  setInterval(() => { for (const c of state.cards.values()) if (c.issue) paintSessions(c); }, 60000); // refresh "n분 전"
}
init();
})();
