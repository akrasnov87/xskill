// Фронтенд консоли xskill (P1, переписано): визуальная система Tailwind + SPA-lite hash-роутинг.
// Каждый эндпоинт грузится независимо, не блокируя другие; недосчитаемую метрику (знаменатель 0 / нет записей) показываем как — а не 0%.

// ── Базовые утилиты ─────────────────────────────────────────────────────
const _cache = {};
// Базовый путь развёртывания: поддерживает префикс (например /xskill/ за nginx).
// Для корня '' → поведение как раньше (обратная совместимость).
const _BASE = location.pathname.replace(/\/+$/, '');
const _fix = (u) => (u.startsWith('/') ? _BASE + u : u);
async function j(u) {
  const r = await fetch(_fix(u));
  if (!r.ok) throw new Error(u + ' ' + r.status);
  return r.json();
}
// Несколько рендерящих сторон одного эндпоинта делят один запрос
const jc = u => (_cache[u] ||= j(u));

function put(sel, val) {
  document.querySelectorAll(`[data-m="${sel}"]`).forEach(e => { e.textContent = val; });
}
function rows(bodyId, html, empty) {
  const tb = document.getElementById(bodyId);
  if (tb) tb.innerHTML = html
    || `<tr><td colspan="9" class="py-2 text-slate-400">${empty || 'Нет данных'}</td></tr>`;
}
const money = n => '$' + (Number(n) || 0).toFixed(4);
const tok = n => { n = Number(n) || 0; return n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'K' : '' + n; };
// Любое значение, запихиваемое в innerHTML, безусловно экранируется (имя model может быть `<synthetic>`)
const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
// ux — это 1–10 баллов; null/0 = оценок ещё нет, показываем —
const ux = v => (v == null || Number(v) === 0) ? '—' : v;
// Знаменатель 0 → — (нет данных ≠ 0%)
const pctOr = (rate, denom) => (denom > 0 ? rate + '%' : '—');
const fdate = ts => esc(String(ts || '').replace('T', ' ').slice(0, 16)) || '—';

// Кружок аватара пользователя: первые 2 символа имени + детерминированная расцветка (полные литералы имён классов для сканирования Tailwind)
const AV_COLORS = ['bg-indigo-100 dark:bg-indigo-900 text-indigo-700 dark:text-indigo-300', 'bg-sky-100 dark:bg-sky-900 text-sky-700 dark:text-sky-300',
  'bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300', 'bg-rose-100 dark:bg-rose-900 text-rose-700 dark:text-rose-300',
  'bg-emerald-100 dark:bg-emerald-900 text-emerald-700 dark:text-emerald-300', 'bg-violet-100 dark:bg-violet-900 text-violet-700 dark:text-violet-300'];
function avatar(name, size) {
  let h = 0;
  for (const ch of String(name || '?')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
  const cls = AV_COLORS[h % AV_COLORS.length];
  const sz = size === 'sm' ? 'w-5 h-5 text-[9px]' : 'w-6 h-6 text-[10px]';
  return `<span class="${sz} rounded-full ${cls} inline-flex items-center justify-center font-bold shrink-0">${esc(String(name || '?').slice(0, 2))}</span>`;
}
// Полоса доли
function bar(pct, color) {
  return `<div class="flex-1 h-1.5 rounded-full bg-slate-100 dark:bg-slate-950 min-w-[60px]"><div class="h-full rounded-full ${color || 'bg-teal-500'}" style="width:${Math.max(0, Math.min(100, pct)).toFixed(1)}%"></div></div>`;
}

// ── Обзор ─────────────────────────────────────────────────────────
async function loadOverview() {
  const o = await jc('api/v1/dashboard/overview');
  put('overview.trajs', o.trajs);
  put('overview.atoms', o.atoms);
  put('overview.avg_atoms_per_traj', o.avg_atoms_per_traj != null ? o.avg_atoms_per_traj : '—');
  put('overview.avg_ux', (o.ux_n > 0 && o.avg_ux != null) ? o.avg_ux : '—');
  put('overview.ux_n', o.ux_n > 0 ? `${o.ux_n} оценок использования` : 'Оценок использования пока нет');
  put('overview.retry_rate', o.trajs > 0 ? o.retry_rate + '%' : '—');
  put('overview.filtered', o.filtered > 0 ? `отфильтровано ${o.filtered}, не входит в знаменатель` : '');
  // Успешность считается по терминальным состояниям: знаменатель = done+error+filtered. done/error — в эндпоинте pipeline.
  try {
    const p = await jc('api/v1/dashboard/pipeline');
    const finished = (p.stages.done || 0) + (p.stages.error || 0) + (o.filtered || 0);
    put('overview.success_rate', finished > 0 ? o.success_rate + '%' : '—');
  } catch (e) {
    put('overview.success_rate', o.trajs > 0 ? o.success_rate + '%' : '—');
  }
  const h = o.price_health, el = document.getElementById('price-warn');
  if (el && h && h.ok === false) {
    const reason = { schema_changed: 'изменился формат источника', source_moved: 'адрес источника больше не работает', unreachable: 'источник недоступен' }[h.kind] || 'сбой обновления';
    el.innerHTML = `<div class="mt-2 rounded-xl bg-amber-50/70 dark:bg-amber-950/70 ring-1 ring-amber-100 dark:ring-amber-900 px-3.5 py-2 text-[11px] text-amber-700 dark:text-amber-300">Прайс ${h.stale_days != null ? h.stale_days + 'd' : 'никогда'} не обновлялся · ${reason} — используем старые цены</div>`;
  }
}

async function loadRates() {
  const r = await jc('api/v1/dashboard/rates');
  const recsTotal = (r.trigger.by_skill || []).reduce((a, s) => a + (s.recommended || 0), 0);
  put('rates.trigger', pctOr(r.trigger.overall, recsTotal));
  put('rates.adoption', pctOr(r.adoption.rate, r.adoption.total));
  put('rates.promotion', pctOr(r.promotion.rate, r.promotion.decided));
  put('rates.promotion2', pctOr(r.promotion.rate, r.promotion.decided));
  put('promotion.detail', r.promotion.decided > 0
    ? `${r.promotion.promoted}/${r.promotion.decided} вынесено решений` : 'Решений canary пока нет');
  rows('trigger-body', (r.trigger.by_skill || []).map(s =>
    `<tr><td class="py-2 font-medium text-slate-800 dark:text-slate-100">${esc(s.skill)}</td>`
    + `<td class="text-right tabular-nums">${s.recommended}</td>`
    + `<td class="text-right tabular-nums">${s.used}</td>`
    + `<td class="text-right"><div class="flex items-center gap-2 justify-end">${bar(s.rate)}<span class="tabular-nums text-[11px] text-slate-500 dark:text-slate-400 w-10 text-right">${pctOr(s.rate, s.recommended)}</span></div></td></tr>`).join(''),
    'Показов рекомендаций пока нет');
}

const STAGE_DEFS = [
  ['pending_split', 'к разбиению'], ['splitting', 'разбиение'],
  ['clustering', 'кластеризация'], ['done', 'завершено'], ['error', 'ошибка'],
];
async function loadPipeline() {
  const p = await jc('api/v1/dashboard/pipeline');
  const cells = STAGE_DEFS.map(([k, label]) => {
    const n = p.stages[k] || 0;
    const active = n > 0 && (k === 'splitting' || k === 'clustering');
    const isErr = k === 'error' && n > 0;
    if (active) return `<div class="flex-1 min-w-[92px] rounded-xl ring-1 ring-teal-200 dark:ring-teal-800 bg-teal-50/50 dark:bg-teal-950/50 px-3.5 py-3">
      <div class="text-[11px] text-teal-600 dark:text-teal-300 flex items-center gap-1.5"><span class="w-1.5 h-1.5 rounded-full bg-teal-500 animate-pulse"></span>${label}</div>
      <div class="mt-1 text-xl font-semibold tabular-nums text-teal-700 dark:text-teal-300">${n}</div></div>`;
    if (isErr) return `<div class="flex-1 min-w-[92px] rounded-xl ring-1 ring-rose-200 dark:ring-rose-800 bg-rose-50/50 dark:bg-rose-950/50 px-3.5 py-3">
      <div class="text-[11px] text-rose-600 dark:text-rose-300">${label}</div>
      <div class="mt-1 text-xl font-semibold tabular-nums text-rose-700 dark:text-rose-300">${n}</div></div>`;
    return `<div class="flex-1 min-w-[92px] rounded-xl ring-1 ring-slate-200 dark:ring-slate-700 px-3.5 py-3">
      <div class="text-[11px] text-slate-400">${label}</div>
      <div class="mt-1 text-xl font-semibold tabular-nums">${n}</div></div>`;
  }).join('<div class="self-center text-slate-300 dark:text-slate-400 shrink-0">→</div>');
  document.getElementById('pipe-stages').innerHTML = cells;
  // Барьер холодного старта: signal не существует (null) — весь блок не рендерится
  const cold = document.getElementById('pipe-cold');
  cold.innerHTML = (p.cold_start && p.cold_start.active)
    ? `<div class="mt-4 rounded-xl bg-slate-50 dark:bg-slate-800 ring-1 ring-slate-100 dark:ring-slate-800 px-4 py-3 flex items-center gap-2">
        <span class="w-1.5 h-1.5 rounded-full bg-teal-500 animate-pulse"></span>
        <span class="text-xs font-medium text-slate-600 dark:text-slate-300">Барьер холодного старта активен</span>
        <span class="text-[11px] text-slate-400">После накопления — общая дистилляция, чтобы навыки не дробились</span></div>`
    : '';
  const cands = document.getElementById('pipe-cands');
  if (!(p.candidates || []).length) { cands.innerHTML = ''; return; }
  cands.innerHTML = `<div class="text-[11px] text-slate-400 mb-2">Прогрев кандидатов · при weightscore ≥ ${esc(p.candidates[0].threshold)} — дистилляция</div>
    <div class="space-y-3">` + p.candidates.map(c => `
      <div>
        <div class="flex items-baseline justify-between">
          <span class="font-medium text-slate-800 dark:text-slate-100 text-xs">${esc(c.skill)}</span>
          <span class="text-[11px] tabular-nums ${c.progress >= 0.8 ? 'text-teal-700 dark:text-teal-300' : 'text-slate-600 dark:text-slate-300'} font-semibold">${esc(c.weightscore)} <span class="text-slate-300 dark:text-slate-400 font-normal">/ ${esc(c.threshold)}</span></span>
        </div>
        <div class="mt-1.5 h-2 rounded-full bg-slate-100 dark:bg-slate-950 overflow-hidden"><div class="h-full rounded-full bg-teal-500" style="width:${(c.progress * 100).toFixed(0)}%"></div></div>
        <div class="mt-1 text-[10.5px] text-slate-400">${c.atoms} атомов в вкладе</div>
      </div>`).join('') + '</div>';
}

function shareBars(elId, arr, key) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!(arr || []).length) { el.innerHTML = '<span class="text-slate-400">Нет данных</span>'; return; }
  const total = arr.reduce((a, r) => a + (r.trajs || 0), 0) || 1;
  const max = Math.max(...arr.map(r => r.trajs || 0)) || 1;
  el.innerHTML = arr.map(r => `
    <div class="flex items-center gap-2.5">
      <span class="w-24 text-slate-600 dark:text-slate-300 text-xs text-right truncate" title="${esc(r[key])}">${esc(r[key])}</span>
      ${bar(r.trajs / max * 100)}
      <span class="tabular-nums text-slate-500 dark:text-slate-400 w-9 text-right text-[11px]">${Math.round(r.trajs / total * 100)}%</span>
      <span class="tabular-nums text-slate-400 w-20 text-right text-[11px]">${r.trajs} · ${r.atoms} атомов</span>
    </div>`).join('');
}
async function loadDomain() {
  const d = await jc('api/v1/dashboard/by-domain');
  shareBars('eco-bars', d.by_ecosystem, 'ecosystem');
  shareBars('model-bars', d.by_model, 'model');
}

async function loadCost() {
  const c = await jc('api/v1/dashboard/cost');
  put('cost.today', money(c.today_usd));
  put('cost.total', money(c.total_usd));
  put('cost.tokens', tok(c.total_tokens));
  put('cost.calls', c.total_calls);
  rows('cost-model-body', (c.by_model || []).map(m =>
    `<tr><td class="py-2">${esc(m.model)}</td><td class="text-right tabular-nums">${tok(m.tokens)}</td><td class="text-right tabular-nums">${m.calls}</td><td class="text-right tabular-nums">${money(m.cost)}</td></tr>`).join(''),
    'Записей вызовов пока нет');
  rows('cost-step-body', (c.by_step || []).map(s =>
    `<tr><td class="py-2">${esc(s.step)}</td><td class="text-right tabular-nums">${tok(s.tokens)}</td><td class="text-right tabular-nums">${money(s.cost)}</td></tr>`).join(''),
    'Записей вызовов пока нет');
}

// ── Библиотека навыков ───────────────────────────────────────────────────
const STATE_BADGE = {
  main: 'bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-300 ring-1 ring-emerald-200 dark:ring-emerald-800',
  staging: 'bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-200 dark:ring-amber-800',
  baby: 'bg-sky-50 dark:bg-sky-950 text-sky-700 dark:text-sky-300 ring-1 ring-sky-200 dark:ring-sky-800',
  unknown: 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400',
};
const stateBadge = s =>
  `<span class="px-2 py-0.5 rounded-md text-[11px] font-medium ${STATE_BADGE[s] || STATE_BADGE.unknown}">${esc(s)}</span>`;

// Бейдж источника: сторонним навыкам skillhub — заметная метка «сторонний» с указанием hub-источника; собственным — бледная метка «собственный».
const sourceBadge = s => s.source === 'skillhub'
  ? `<span class="ml-2 inline-block px-2 py-0.5 rounded-md text-[11px] font-medium bg-indigo-100 dark:bg-indigo-900 text-indigo-700 dark:text-indigo-300">сторонний · skillhub</span>`
    + (s.hub ? `<span class="ml-2 inline-block text-[11px] text-slate-400">${esc(s.hub)}</span>` : '')
  : s.source === 'native'
    ? `<span class="ml-2 inline-block px-2 py-0.5 rounded-md text-[11px] font-medium bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400">свой</span>`
    : '';

// Пагинация при огромном числе навыков (например, 10 тысяч): за раз тянем/рендерим только одну страницу, не даём фронту отрендерить 10 тысяч DOM-строк сразу — взорвётся.
let skillsPage = 0;
let skillsQ = '';
let _skillsQTimer = null;
const SKILLS_PAGE_SIZE = 10;

function libRelationHtml(s) {
  if (s.pinned) {
    return `<span class="text-[10px] px-1.5 py-0.5 rounded ${BUCKET_CHIP.pinned}">${esc(bucketLabel({
      bucket: 'pinned', pin_scope: s.pin_scope, user_removable: s.user_removable,
    }))}</span>`;
  }
  if (s.in_push) {
    const cls = BUCKET_CHIP[s.bucket] || 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400';
    return `<span class="text-[10px] px-1.5 py-0.5 rounded ${cls}">мне</span>`;
  }
  return '';
}

function libStarHtml(s) {
  if (s.pinned && !s.user_removable) {
    return `<span class="inline-flex items-center justify-center w-7 h-7 text-amber-400 dark:text-amber-300 opacity-70" title="pin админа/глобальный, снять нельзя">${_myStarSvg(true)}</span>`;
  }
  if (s.pinned) {
    return `<button type="button" class="lib-star inline-flex items-center justify-center w-7 h-7 rounded-md text-amber-400 dark:text-amber-300 hover:text-amber-500 hover:bg-slate-50 dark:hover:bg-slate-800"
      data-skill="${esc(s.name)}" data-act="clear" title="pin установлен · кликните, чтобы снять" aria-label="снять pin">${_myStarSvg(true)}</button>`;
  }
  return `<button type="button" class="lib-star inline-flex items-center justify-center w-7 h-7 rounded-md text-slate-300 dark:text-slate-400 hover:text-amber-300 hover:bg-slate-50 dark:hover:bg-slate-800"
    data-skill="${esc(s.name)}" data-act="pin" title="без pin · кликните, чтобы добавить в ленту рекомендаций" aria-label="pin">${_myStarSvg(false)}</button>`;
}

async function loadSkills() {
  const off = skillsPage * SKILLS_PAGE_SIZE;
  const qEl = document.getElementById('skills-q');
  if (qEl && qEl.value !== skillsQ) skillsQ = qEl.value;
  const q = (skillsQ || '').trim();
  const sp = new URLSearchParams({
    limit: String(SKILLS_PAGE_SIZE),
    offset: String(off),
  });
  if (q) sp.set('q', q);
  const d = await j(`api/v1/dashboard/skills?${sp}`);
  const bs = d.by_state || {};
  const parts = Object.keys(bs).sort().map(k => `${k} ${bs[k]}`).join(' · ');
  put('skills.summary', `${q ? 'Найдено' : 'Всего'} ${d.total} навыков${parts ? ' · ' + parts : ''}`);
  const canPin = !!(d.viewer && d.viewer.can_pin);
  rows('skills-body', (d.skills || []).map(s =>
    `<tr class="hover:bg-slate-50 dark:hover:bg-slate-800 cursor-pointer" data-skill-row="${esc(s.name)}">`
    + (canPin ? `<td class="py-2.5 w-8">${libStarHtml(s)}</td>` : '<td class="py-2.5 w-8"></td>')
    + `<td class="py-2.5 font-medium text-teal-700 dark:text-teal-300"><span class="inline-flex items-center gap-1.5 flex-wrap">${esc(s.name)}${sourceBadge(s)}${libRelationHtml(s)}</span></td>`
    + `<td>${stateBadge(s.state)}</td>`
    + `<td class="text-slate-500 dark:text-slate-400 max-w-[480px] truncate" title="${esc(s.description)}">${esc(s.description) || '—'}</td>`
    + `<td class="text-right tabular-nums">v${esc(s.version)}</td>`
    + `<td class="text-right tabular-nums">${s.candidates || 0}</td></tr>`).join(''),
    q ? 'Нет подходящих навыков' : 'Библиотека навыков пуста');
  renderSkillsPager(d.total || 0);
}

function renderSkillsPager(total) {
  const pager = document.getElementById('skills-pager');
  if (!pager) return;
  const pages = Math.max(1, Math.ceil(total / SKILLS_PAGE_SIZE));
  if (pages <= 1) { pager.innerHTML = ''; return; }
  if (skillsPage > pages - 1) skillsPage = pages - 1;
  const btn = (label, page, disabled) =>
    `<button class="px-2 py-0.5 rounded border border-slate-200 dark:border-slate-700 ${disabled ? 'opacity-40 cursor-not-allowed' : 'hover:bg-slate-50 dark:hover:bg-slate-800'}"`
    + `${disabled ? ' disabled' : ` data-skills-page="${page}"`}>${label}</button>`;
  pager.innerHTML = btn('‹ Назад', skillsPage - 1, skillsPage <= 0)
    + `<span>Стр. ${skillsPage + 1} / ${pages} · всего ${total}</span>`
    + btn('Вперёд ›', skillsPage + 1, skillsPage >= pages - 1);
  pager.querySelectorAll('[data-skills-page]').forEach(b => {
    b.onclick = () => { skillsPage = parseInt(b.getAttribute('data-skills-page'), 10) || 0; loadSkills(); };
  });
}

// Путь эволюции: построчный вид в стиле git-log (mockup ①). Лента main x=22, staging/rejected x=64.
function renderGraph(g) {
  const all = (g.nodes || []).slice();
  // API отдаёт по убыванию ts; коммиты в одну и ту же секунду (частый случай в автоматических цепочках) имеют равный ts — далее порядок
  // определяется топологической глубиной родительства (потомки впереди) — иначе HEAD может встать ниже предка.
  const bySha = new Map(all.map(n => [n.sha, n]));
  const gen = new Map();
  const depth = sha => {
    if (!bySha.has(sha)) return 0;
    if (gen.has(sha)) return gen.get(sha);
    gen.set(sha, 0); // защита от циклов
    const d = 1 + Math.max(0, ...(bySha.get(sha).parents || []).map(depth));
    gen.set(sha, d);
    return d;
  };
  all.forEach(n => depth(n.sha));
  all.sort((a, b) => (b.ts - a.ts) || (gen.get(b.sha) - gen.get(a.sha)));
  const nodes = all.slice(0, 30);
  if (!nodes.length) return '<div class="text-slate-400 text-xs mt-3">Истории коммитов пока нет</div>';
  const ROW = 48, top = 24;
  const xOf = n => (n.lanes || []).includes('main') ? 22 : 64;
  const hasStg = nodes.some(n => xOf(n) === 64);
  const laneRows = x => nodes.map((n, i) => xOf(n) === x ? i : -1).filter(i => i >= 0);
  const laneLine = x => {
    const rs = laneRows(x);
    if (rs.length < 2) return '';
    return `<line x1="${x}" y1="${top + rs[0] * ROW}" x2="${x}" y2="${top + rs[rs.length - 1] * ROW}" stroke="var(--ui-slate-200)" stroke-width="2"/>`;
  };
  const dots = nodes.map((n, i) => {
    const y = top + i * ROW, x = xOf(n);
    if (n.decision === 'promoted') return `<circle cx="${x}" cy="${y}" r="6.5" fill="#10b981"/>`;
    if (n.decision === 'rejected') return `<circle cx="${x}" cy="${y}" r="6.5" fill="#f43f5e"/>`;
    if (n.is_head_staging) return `<circle cx="${x}" cy="${y}" r="6.5" fill="#fbbf24"/>`;
    return `<circle cx="${x}" cy="${y}" r="6.5" fill="var(--ui-surface)" stroke="var(--ui-slate-400)" stroke-width="2"/>`;
  }).join('');
  const svg = `<svg width="88" height="${top + (nodes.length - 1) * ROW + 24}" class="shrink-0">
    <text x="22" y="10" font-size="9.5" fill="var(--ui-slate-400)" text-anchor="middle">main</text>
    ${hasStg ? '<text x="64" y="10" font-size="9.5" fill="var(--ui-slate-400)" text-anchor="middle">staging</text>' : ''}
    ${laneLine(22)}${laneLine(64)}${dots}</svg>`;
  const rowsHtml = nodes.map(n => {
    let sub = '', subCls = 'text-slate-400', rowCls = '';
    if (n.decision === 'promoted') {
      const d = n.decision_detail || {};
      sub = `Повышение${d.staging_avg != null && d.main_avg != null ? ` · ${d.staging_avg} > ${d.main_avg}` : ''}${n.is_head_main ? ' · main HEAD' : ''}`;
      subCls = 'text-emerald-600 dark:text-emerald-300';
    } else if (n.decision === 'rejected') {
      const d = n.decision_detail || {};
      sub = `Откат${d.staging_avg != null && d.main_avg != null ? ` · ${d.staging_avg} < ${d.main_avg}` : ''}`;
      subCls = 'text-rose-600 dark:text-rose-300';
    } else if (n.is_head_staging) {
      sub = 'Наблюдение canary · staging HEAD'; subCls = 'text-amber-700 dark:text-amber-300';
      rowCls = 'bg-amber-50/60 dark:bg-amber-950/60 ring-1 ring-amber-100 dark:ring-amber-900';
    } else if (n.is_head_main) {
      sub = 'main HEAD'; subCls = 'text-slate-500 dark:text-slate-400';
    } else {
      sub = (n.lanes || []).includes('main') ? 'коммит main' : 'коммит staging';
    }
    const rej = (n.lanes || []).includes('rejected') && n.decision !== 'rejected'
      ? ' <span class="px-1.5 py-0.5 rounded bg-rose-50 dark:bg-rose-950 text-rose-600 dark:text-rose-300 text-[10px]">rejected</span>' : '';
    return `<div class="h-12 flex items-center justify-between gap-2 rounded-lg px-2 -mx-2 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800 ${rowCls}" data-gnode="${esc(n.sha)}" data-gside="${n.is_head_staging ? 'staging' : (n.is_head_main ? 'main' : '')}">
      <div class="min-w-0"><div class="font-medium truncate">${esc(n.subject) || '(без описания коммита)'}${rej}</div>
        <div class="text-[11px] ${subCls}">${esc(sub)}${n.is_head_staging ? ' · клик — получатели' : (n.is_head_main ? ' · клик — получатели' : '')}</div></div>
      <code class="text-[11px] text-slate-400 shrink-0">${esc(n.sha.slice(0, 7))}</code></div>`;
  }).join('');
  const unloc = (g.decisions_unlocated || []).length;
  return `<div class="flex mt-3">${svg}<div class="flex-1 min-w-0" style="padding-top:2px">${rowsHtml}</div></div>
    <div class="flex gap-4 mt-3 pt-3 border-t border-slate-100 dark:border-slate-800 text-[11px] text-slate-500 dark:text-slate-400 flex-wrap">
      <span class="flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-emerald-500"></span>Повышение</span>
      <span class="flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-rose-500"></span>Откат</span>
      <span class="flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-amber-400"></span>Наблюдение (клик по жёлтой точке — получатели)</span>
      <span class="flex items-center gap-1.5"><span class="w-2.5 h-2.5 rounded-full bg-white dark:bg-slate-900 ring-2 ring-slate-300 dark:ring-slate-600"></span>Обычный коммит</span>
      ${(g.nodes || []).length > 30 ? '<span class="text-slate-400">Показаны только последние 30 узлов</span>' : ''}
    </div>
    ${unloc ? `<div class="mt-2 rounded-lg bg-slate-50 dark:bg-slate-800 px-3 py-2 text-[11px] text-slate-400">${unloc} исторических решений не привязаны к узлам</div>` : ''}`;
}

// Тренд оценок: две линии main/staging (main — сплошная blue-600 / staging — пунктирная emerald-500)
function renderDual(daily) {
  const pts = (daily || []).filter(d => d.avg_ux != null);
  if (!pts.length) return '<div class="text-slate-400 text-xs mt-3">Оценок использования пока нет</div>';
  const dates = [...new Set(pts.map(p => p.date))].sort();
  const W = 620, H = 200, L = 34, R = 12, T = 16, B = 26;
  const xOf = d => dates.length > 1
    ? L + dates.indexOf(d) / (dates.length - 1) * (W - L - R) : (L + W - R) / 2;
  const yOf = v => T + (10 - v) / 10 * (H - T - B);
  const series = side => pts.filter(p => p.side === side)
    .sort((a, b) => a.date < b.date ? -1 : 1);
  const line = (arr, color, dash) => {
    if (!arr.length) return '';
    const path = arr.map((p, i) => `${i ? 'L' : 'M'}${xOf(p.date).toFixed(1)} ${yOf(p.avg_ux).toFixed(1)}`).join(' ');
    return `<path d="${path}" fill="none" stroke="${color}" stroke-width="2"${dash ? ' stroke-dasharray="5 4"' : ''}/>`
      + arr.map(p => `<circle class="trend-pt cursor-pointer" data-day="${esc(p.date)}" data-side="${esc(p.side)}" cx="${xOf(p.date).toFixed(1)}" cy="${yOf(p.avg_ux).toFixed(1)}" r="4.5" fill="${color}" stroke="var(--ui-surface)" stroke-width="1.5"><title>${esc(p.date)} ${esc(p.side)} ${p.avg_ux} · ${p.n} оценок · клик — атомы за день</title></circle>`).join('');
  };
  const grid = [2, 4, 6, 8, 10].map(v =>
    `<line x1="${L}" y1="${yOf(v)}" x2="${W - R}" y2="${yOf(v)}" stroke="var(--ui-slate-100)"/>`
    + `<text x="${L - 5}" y="${yOf(v) + 3}" font-size="10" fill="var(--ui-slate-400)" text-anchor="end">${v}</text>`).join('');
  const step = Math.max(1, Math.ceil(dates.length / 6));
  const xlabels = dates.filter((_, i) => i % step === 0 || i === dates.length - 1).map(d =>
    `<text x="${xOf(d).toFixed(1)}" y="${H - 8}" font-size="10" fill="var(--ui-slate-400)" text-anchor="middle">${esc(d.slice(5))}</text>`).join('');
  return `<div class="flex gap-4 text-[11px] text-slate-500 dark:text-slate-400 mt-2">
      <span class="flex items-center gap-1.5"><span class="w-4 h-0.5 bg-blue-600 rounded"></span>main</span>
      <span class="flex items-center gap-1.5"><svg width="16" height="2"><line x1="0" y1="1" x2="16" y2="1" stroke="#10b981" stroke-width="2" stroke-dasharray="4 3"/></svg>staging</span>
    </div>
    <svg viewBox="0 0 ${W} ${H}" class="w-full mt-1" style="max-height:220px">${grid}
      <line x1="${L}" y1="${H - B + 4}" x2="${W - R}" y2="${H - B + 4}" stroke="var(--ui-slate-200)"/>${xlabels}
      ${line(series('main'), 'var(--ui-chart-blue)', false)}${line(series('staging'), '#10b981', true)}</svg>
    <div id="trend-drill"></div>`;
}

// C4: спуск в точку тренда — берём поштучные оценки этого навыка (/ux/atoms), показываем с фильтром по дате+side
async function drillTrendDay(skill, day, side) {
  const box = document.getElementById('trend-drill');
  if (!box) return;
  box.innerHTML = '<div class="text-slate-400 text-[11px] mt-2">Загружаем атомы за день…</div>';
  let data;
  try {
    data = await j('api/v1/dashboard/skill/' + encodeURIComponent(skill)
      + '/ux/atoms?days=365' + (side ? '&side=' + encodeURIComponent(side) : ''));
  } catch (e) {
    box.innerHTML = `<div class="text-rose-600 dark:text-rose-300 text-[11px] mt-2">Не удалось детализировать: ${esc(e.message)}</div>`;
    return;
  }
  const rows_ = (data.scores || []).filter(r => (r.scored_at || '').slice(0, 10) === day);
  if (!rows_.length) {
    box.innerHTML = `<div class="text-slate-400 text-[11px] mt-2">${esc(day)} · ${esc(side)}: нет поштучных записей</div>`;
    return;
  }
  box.innerHTML = `<div class="mt-2 rounded-xl ring-1 ring-slate-100 dark:ring-slate-800 divide-y divide-slate-50 dark:divide-slate-800">
    <div class="px-3 py-1.5 text-[11px] text-slate-400">${esc(day)} · ${esc(side)} · ${rows_.length} оценок</div>
    ${rows_.map(r => `<div class="px-3 py-2 flex items-center gap-2 text-xs">
      <span class="atom-jump font-mono text-teal-700 dark:text-teal-300 cursor-pointer" data-atom="${esc(r.atom_id || r.traj_id || '')}">${esc(r.atom_id || r.traj_id || '?')}</span>
      <span class="text-slate-400 flex-1 truncate">${esc((r.atom && r.atom.intent) || r.reasons || '')}</span>
      <span class="px-2 py-0.5 rounded-md bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 text-[11px] font-semibold tabular-nums shrink-0">${r.score}</span>
    </div>`).join('')}
  </div>`;
}

// Родословная: источники вкладов (полоса долей пользователей + чипы моделей) и список вкладывших атомов
function renderLineage(lin) {
  const byUser = lin.by_user || [];
  const maxU = Math.max(...byUser.map(u => u.atoms), 1);
  const userRows = byUser.map(u => `
    <div class="flex items-center gap-2.5">
      ${avatar(u.user)}<span class="w-16 text-slate-600 dark:text-slate-300 truncate" title="${esc(u.user)}">${esc(u.user)}</span>
      ${bar(u.atoms / maxU * 100)}
      <span class="tabular-nums text-slate-700 dark:text-slate-200 font-medium w-6 text-right">${u.atoms}</span>
    </div>`).join('') || '<span class="text-slate-400 text-xs">Атомов-вкладов пока нет</span>';
  const modelChips = (lin.by_model || []).map(m =>
    `<span class="px-2.5 py-1 rounded-lg bg-slate-100 dark:bg-slate-950 text-xs text-slate-600 dark:text-slate-300">${esc(m.model)} <b class="text-slate-800 dark:text-slate-100">${m.atoms}</b></span>`).join(' ');
  const atomRows = (lin.atoms || []).map(a => {
    const clickable = !a.source_cleaned && a.traj_id;
    const title = a.source_cleaned
      ? '<span class="text-slate-400">Источник очищен <span class="text-[11px]">(файлы атомов удалены по сроку, записи сохранены)</span></span>'
      : `<span class="text-slate-800 dark:text-slate-100">${esc(a.intent) || esc(a.atom_id)}</span>`;
    const st = a.state === 'adopted'
      ? '<span class="text-[10.5px] text-emerald-600 dark:text-emerald-300">Принято</span>'
      : '<span class="text-[10.5px] text-amber-600 dark:text-amber-300">Кандидат</span>';
    return `<div class="py-2.5 flex items-center justify-between gap-2 ${clickable ? 'cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800 rounded-lg px-2 -mx-2' : ''}"
        ${clickable ? `data-atom-jump="${esc(a.traj_id)}/${esc(a.atom_id)}"` : ''}>
      <div class="min-w-0"><div class="truncate">${title}</div>
        <div class="text-[11px] ${a.source_cleaned ? 'text-slate-300 dark:text-slate-400' : 'text-slate-400'}">${esc(a.user)} · ${esc(a.model)} ${st}</div></div>
      <span class="px-2 py-0.5 rounded-md ${a.source_cleaned ? 'bg-slate-50 dark:bg-slate-800 text-slate-400' : 'bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300'} text-[11px] font-semibold tabular-nums shrink-0">${a.weightscore != null ? esc(a.weightscore) : '—'}</span>
    </div>`;
  }).join('') || '<div class="text-slate-400 text-xs py-2">Атомов-вкладов пока нет</div>';
  return { userRows, modelChips, atomRows };
}

function renderDiff(diff) {
  if (!diff) return '<span class="text-slate-400">Нет diff</span>';
  return '<pre class="text-[11.5px] leading-relaxed overflow-x-auto">' + diff.split('\n').map(line => {
    const e = esc(line);
    if (line.startsWith('+') && !line.startsWith('+++')) return `<span class="block bg-emerald-50 dark:bg-emerald-950 text-emerald-800 dark:text-emerald-300">${e}</span>`;
    if (line.startsWith('-') && !line.startsWith('---')) return `<span class="block bg-rose-50 dark:bg-rose-950 text-rose-800 dark:text-rose-300">${e}</span>`;
    if (line.startsWith('@@')) return `<span class="block text-violet-600 dark:text-violet-300">${e}</span>`;
    return e;
  }).join('\n') + '</pre>';
}

let _curSkill = null;
let _skillBackHash = null; // При входе из графа вкладов «Моего» возвращаемся на #my
// Определение: навык собственный (native) или сторонний (skillhub) — берём из payload
// payload списка библиотеки навыков (список рендерится другим путём, эта функция только читает). jc уже кэширует этот эндпоинт, дополнительных запросов нет.
// Не удалось получить source / запрос упал → безопасный откат: считаем собственным; из-за отсутствующего поля никогда не падаем.
async function skillSource(name) {
  try {
    // Целевой запрос именно этой записи (?name=), не тянем все 10 тысяч навыков ради определения source.
    const d = await jc('api/v1/dashboard/skills?name=' + encodeURIComponent(name));
    const hit = (d.skills || []).find(s => s.name === name);
    return (hit && hit.source === 'skillhub') ? 'skillhub' : 'native';
  } catch (_e) {
    return 'native';
  }
}

async function openSkill(name) {
  _curSkill = name;
  const box = document.getElementById('skill-detail');
  const back = _skillBackHash === 'my'
    ? `<a href="#my" class="text-teal-700 dark:text-teal-300 hover:underline">Моё</a>`
    : 'Библиотека навыков';
  box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-slate-400">Загрузка ${esc(name)} …</div>`;
  // У сторонних навыков нет git / staging — идём на отдельный эндпоинт skillhub (detail собственных для них даёт 404).
  if (await skillSource(name) === 'skillhub') { await renderSkillhubDetail(name, box); return; }
  const [dR, gR, uR, lR, tR] = await Promise.allSettled([
    jc('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/detail'),
    jc('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/graph'),
    jc('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/ux/daily'),
    jc('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/lineage'),
    jc('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/tree'),
  ]);
  if (dR.status === 'rejected') {
    box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-rose-600 dark:text-rose-300">Ошибка загрузки: ${esc(dR.reason)}</div>`;
    return;
  }
  const d = dR.value;
  const g = gR.status === 'fulfilled' ? gR.value : null;
  const daily = uR.status === 'fulfilled' ? uR.value.daily : [];
  const lin = lR.status === 'fulfilled' ? lR.value : { atoms: [], by_user: [], by_model: [], uses: 0, avg_ux: null };
  const tree = tR.status === 'fulfilled' ? tR.value : { files: [] };

  const heads = (g && g.heads) || {};
  const headChips = [
    heads.main ? `<span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-white dark:bg-slate-900 ring-1 ring-slate-200 dark:ring-slate-700 text-xs font-medium text-slate-600 dark:text-slate-300">main <code class="text-slate-400">${esc(heads.main.slice(0, 7))}</code></span>` : '',
    heads.staging ? `<span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-amber-50 dark:bg-amber-950 ring-1 ring-amber-200 dark:ring-amber-800 text-xs font-medium text-amber-700 dark:text-amber-300"><span class="w-1.5 h-1.5 rounded-full bg-amber-400"></span>staging · canary <code class="opacity-60">${esc(heads.staging.slice(0, 7))}</code></span>` : '',
  ].join(' ');
  const sc = d.scripting || {};
  let scriptBtn = '';
  if (typeof IDENT !== 'undefined' && IDENT && IDENT.role === 'admin') {
    const disabled = !sc.enabled;
    const title = sc.reason || 'Переписать навык из main в исполняемый скрипт';
    scriptBtn = `<button type="button" class="px-2.5 py-1 rounded-lg text-xs ring-1 ${disabled ? 'bg-slate-50 dark:bg-slate-800 text-slate-400 ring-slate-200 dark:ring-slate-700 cursor-not-allowed' : 'bg-white dark:bg-slate-900 text-teal-800 dark:text-teal-300 ring-teal-200 dark:ring-teal-800 hover:bg-teal-50 dark:hover:bg-teal-950'}" data-skill-scripting="${esc(name)}" ${disabled ? 'disabled' : ''} title="${esc(title)}">Скриптование (экспериментально)</button>`;
  }

  const vrows = (d.versions || []).map(v =>
    `<tr><td class="py-2"><code class="text-[11px]">${esc((v.sha || '').slice(0, 8))}</code></td>`
    + `<td class="text-right tabular-nums">${v.triggers}</td>`
    + `<td class="text-right tabular-nums">${ux(v.avg_ux)}</td>`
    + `<td class="text-right tabular-nums">${v.atoms}</td>`
    + `<td class="text-slate-500 dark:text-slate-400 pl-4">${fdate(v.first_ts).slice(0, 10)}</td></tr>`).join('')
    || '<tr><td colspan="5" class="py-2 text-slate-400">Данных о триггерах версий пока нет</td></tr>';
  const byUserRows = (d.by_user || []).map(u =>
    `<tr><td class="py-2"><span class="flex items-center gap-2">${avatar(u.user, 'sm')}${esc(u.user)}</span></td>`
    + `<td class="text-right tabular-nums">${u.triggers}</td>`
    + `<td class="text-right tabular-nums">${ux(u.avg_ux)}</td></tr>`).join('')
    || '<tr><td colspan="3" class="py-2 text-slate-400">Записей о срабатываниях пока нет</td></tr>';

  const L = renderLineage(lin);
  const fileItems = (tree.files || []).map(f =>
    `<a href="javascript:void(0)" class="skf block px-2 py-1 rounded hover:bg-slate-50 dark:hover:bg-slate-800 text-xs text-slate-600 dark:text-slate-300" data-skill="${esc(name)}" data-path="${esc(f.path)}">${esc(f.path)} <span class="text-slate-300 dark:text-slate-400">(${f.size})</span></a>`).join('')
    || '<span class="text-slate-400 text-xs px-2">Пустой каталог</span>';
  const gitItems = (d.versions_git || []).map(v =>
    `<a href="javascript:void(0)" class="skd block px-2 py-1 rounded hover:bg-slate-50 dark:hover:bg-slate-800 text-xs text-slate-600 dark:text-slate-300" data-skill="${esc(name)}" data-sha="${esc(v.sha)}"><code class="text-[11px] text-slate-400">${esc(v.short)}</code> ${esc(v.subject)}</a>`).join('')
    || '<span class="text-slate-400 text-xs px-2">Не git-репозиторий</span>';

  box.innerHTML = `
  <div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
    <div class="text-xs text-slate-400 mb-1.5">${back} <span class="mx-1">/</span> <span class="text-slate-600 dark:text-slate-300">${esc(name)}</span></div>
    <div class="flex items-start justify-between gap-3 flex-wrap">
      <div>
        <h2 class="text-lg font-bold tracking-tight">${esc(name)}</h2>
        <div class="text-slate-500 dark:text-slate-400 text-xs mt-1">Всего срабатываний <b class="text-slate-800 dark:text-slate-100 tabular-nums">${d.total_triggers}</b>
          · Атомов-вкладов <b class="text-slate-800 dark:text-slate-100 tabular-nums">${(lin.atoms || []).length}</b>
          ${lin.avg_ux != null ? `· средний ux вклада <b class="text-slate-800 dark:text-slate-100 tabular-nums">${lin.avg_ux}</b>` : ''}</div>
      </div>
      <div class="flex gap-2 items-center flex-wrap">${headChips}${scriptBtn}</div>
    </div>

    <div class="grid grid-cols-12 gap-4 mt-4">
      <div class="col-span-12 lg:col-span-5 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
        <div class="flex items-baseline justify-between">
          <h3 class="font-semibold text-sm">Эволюция</h3>
          <span class="text-[11px] text-slate-400">клик по жёлтой точке / main HEAD — получатели; по другим узлам — diff</span>
        </div>
        ${g ? renderGraph(g) : '<div class="text-slate-400 text-xs mt-3">Не git-репозиторий, эволюция недоступна</div>'}
      </div>
      <div class="col-span-12 lg:col-span-7 space-y-4">
        <div id="skill-routing" class="hidden"></div>
        <div class="rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
          <h3 class="font-semibold text-sm">Динамика оценок <span class="font-normal text-[11px] text-slate-400 ml-2">средний ux по дням · наведите на узел — выборка за день</span></h3>
          ${renderDual(daily)}
        </div>
        <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div class="rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
            <h3 class="font-semibold text-sm">Источники вклада <span class="font-normal text-[11px] text-slate-400 ml-1">${(lin.atoms || []).length} атомов</span></h3>
            <div class="mt-3 space-y-2.5">${L.userRows}</div>
            ${L.modelChips ? `<div class="mt-4 pt-3 border-t border-slate-100 dark:border-slate-800 text-[11px] text-slate-400">Модели-источники</div><div class="mt-2 flex gap-2 flex-wrap">${L.modelChips}</div>` : ''}
          </div>
          <div class="rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
            <h3 class="font-semibold text-sm">Атомы-вклады <span class="font-normal text-[11px] text-slate-400 ml-1">клик — детали атома</span></h3>
            <div class="mt-1 divide-y divide-slate-100 dark:divide-slate-800 max-h-72 overflow-y-auto">${L.atomRows}</div>
          </div>
        </div>
      </div>
    </div>

    <div class="grid grid-cols-12 gap-4 mt-4">
      <div class="col-span-12 lg:col-span-7">
        <h3 class="font-semibold text-sm">Статистика версий <span class="font-normal text-[11px] text-slate-400 ml-1">триггеры / UX / уникальные атомы / первое исп.</span></h3>
        <div class="overflow-x-auto"><table class="w-full mt-1 text-[12.5px]">
          <thead><tr class="text-[11px] text-slate-400 border-b border-slate-100 dark:border-slate-800"><th class="text-left font-medium py-2">Версия</th><th class="text-right font-medium">Триггеры</th><th class="text-right font-medium">UX</th><th class="text-right font-medium">Атомы</th><th class="text-left font-medium pl-4">Первое исп.</th></tr></thead>
          <tbody class="divide-y divide-slate-50 dark:divide-slate-800">${vrows}</tbody></table></div>
      </div>
      <div class="col-span-12 lg:col-span-5">
        <h3 class="font-semibold text-sm">По пользователям</h3>
        <div class="overflow-x-auto"><table class="w-full mt-1 text-[12.5px]">
          <thead><tr class="text-[11px] text-slate-400 border-b border-slate-100 dark:border-slate-800"><th class="text-left font-medium py-2">Пользователь</th><th class="text-right font-medium">Триггеры</th><th class="text-right font-medium">UX</th></tr></thead>
          <tbody class="divide-y divide-slate-50 dark:divide-slate-800">${byUserRows}</tbody></table></div>
      </div>
    </div>

    <div class="grid grid-cols-12 gap-4 mt-4">
      <div class="col-span-12 md:col-span-4">
        <h3 class="font-semibold text-sm">Каталог файлов</h3>
        <div class="mt-1 max-h-44 overflow-y-auto rounded-xl ring-1 ring-slate-100 dark:ring-slate-800 py-1">${fileItems}</div>
        <h3 class="font-semibold text-sm mt-3">Версии (клик — diff)</h3>
        <div class="mt-1 max-h-36 overflow-y-auto rounded-xl ring-1 ring-slate-100 dark:ring-slate-800 py-1">${gitItems}</div>
      </div>
      <div class="col-span-12 md:col-span-8">
        <h3 class="font-semibold text-sm">Просмотр / diff</h3>
        <div id="skill-preview" class="mt-1 rounded-xl ring-1 ring-slate-100 dark:ring-slate-800 p-3 max-h-80 overflow-auto"><span class="text-slate-400 text-xs">Кликните по файлу/версии слева или узлу эволюции</span></div>
      </div>
    </div>

    <div id="skill-trigger" class="mt-4"><div class="text-slate-400 text-xs">Загружаем офлайн-оценку срабатываний…</div></div>
  </div>`;
  box.scrollIntoView({ behavior: 'smooth' });
  loadTriggerPanel(name).catch(console.error);
  loadSkillRouting(name).catch(console.error);
}

const ROUTE_PAGE_SIZE = 6;
function _routeColState() {
  return { page: 0, users: [], total: 0, seq: 0 };
}
let _routeState = {
  skill: null, meta: null, focusSide: null,
  cols: { staging: _routeColState(), main: _routeColState() },
  q: '', suggest: [], suggestSeq: 0,
};
let _routeSuggestTimer = null;

function _routeUsersUrl(extra) {
  const sp = new URLSearchParams(extra);
  return 'api/v1/dashboard/skill/' + encodeURIComponent(_routeState.skill) + '/routing/users?' + sp.toString();
}

function _routePushPill(u) {
  return u.in_manifest
    ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-300 ring-1 ring-emerald-100 dark:ring-emerald-900 shrink-0">отправлено</span>`
    : `<span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400 ring-1 ring-slate-200 dark:ring-slate-700 shrink-0">не отправлено</span>`;
}

function _routeCanEdit(user) {
  if (!IDENT) return false;
  if (IDENT.role === 'admin') return true;
  return IDENT.user === user;
}

function _routeUserRowHtml(u) {
  const skill = _routeState.skill || '';
  const hasStaging = !!(_routeState.meta && _routeState.meta.has_staging);
  const curSide = u.side || 'main';
  const canEdit = _routeCanEdit(u.user);
  let sideCtl;
  if (hasStaging && canEdit) {
    const sideBtn = (side, label) => {
      const on = curSide === side;
      return `<button type="button" class="route-row-side px-1.5 py-0.5 ${on ? (side === 'staging' ? 'bg-amber-400 text-white' : 'bg-teal-600 text-white') : 'bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'}"
        data-user="${esc(u.user)}" data-side="${side}" data-skill="${esc(skill)}" title="pin к ${label}">${label}</button>`;
    };
    sideCtl = `<div class="inline-flex rounded-md ring-1 ring-slate-200 dark:ring-slate-700 overflow-hidden text-[10px]">${sideBtn('main', 'main')}${sideBtn('staging', 'staging')}</div>`;
  } else if (hasStaging) {
    sideCtl = `<span class="text-[10px] px-1.5 py-0.5 rounded-md ${curSide === 'staging' ? 'bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-200 dark:ring-amber-800' : 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${esc(curSide)}</span>`;
  } else {
    sideCtl = `<span class="text-[10px] text-slate-400 px-1">main</span>`;
  }
  const starCls = !u.pinned
    ? 'text-slate-300 dark:text-slate-400' + (canEdit ? ' hover:text-amber-300' : '')
    : (u.overridden ? 'text-violet-500' + (canEdit ? ' hover:text-violet-600 dark:hover:text-violet-300' : '') : 'text-amber-400 dark:text-amber-300' + (canEdit ? ' hover:text-amber-500' : ''));
  const starSvg = u.pinned
    ? `<svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 1.2l1.76 3.56 3.93.57-2.84 2.77.67 3.91L8 10.16l-3.52 1.85.67-3.91L2.3 5.33l3.93-.57L8 1.2z"/></svg>`
    : `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><path d="M8 1.2l1.76 3.56 3.93.57-2.84 2.77.67 3.91L8 10.16l-3.52 1.85.67-3.91L2.3 5.33l3.93-.57L8 1.2z"/></svg>`;
  let starBtn;
  if (!canEdit) {
    starBtn = `<span class="inline-flex items-center justify-center w-7 h-7 ${starCls} opacity-70" title="${u.pinned ? 'pin установлен (только чтение)' : 'без pin (только чтение)'}">${starSvg}</span>`;
  } else if (u.pinned) {
    starBtn = `<button type="button" class="route-row-unpin inline-flex items-center justify-center w-7 h-7 rounded-md hover:bg-slate-50 dark:hover:bg-slate-800 ${starCls}"
        data-user="${esc(u.user)}" data-skill="${esc(skill)}" title="pin установлен · кликните, чтобы снять" aria-label="снять pin">${starSvg}</button>`;
  } else {
    starBtn = `<button type="button" class="route-row-pin inline-flex items-center justify-center w-7 h-7 rounded-md hover:bg-slate-50 dark:hover:bg-slate-800 ${starCls}"
        data-user="${esc(u.user)}" data-side="${esc(curSide)}" data-skill="${esc(skill)}" title="без pin · кликните, чтобы запинить на текущий side" aria-label="pin">${starSvg}</button>`;
  }
  return `<div class="route-user-row flex items-center gap-2 py-2 border-b border-slate-50 last:border-0" data-user="${esc(u.user)}">
    ${avatar(u.user, 'sm')}
    <div class="min-w-0 flex-1">
      <div class="text-[12.5px] font-medium flex items-center gap-1.5 flex-wrap">
        <span>${esc(u.user)}</span>
        ${_routePushPill(u)}
        ${u.overridden ? '<span class="text-[10px] px-1.5 py-0.5 rounded bg-violet-100 dark:bg-violet-900 text-violet-700 dark:text-violet-300">pinned</span>' : ''}
        ${u.auto_canary && !u.overridden ? '<span class="text-[10px] px-1.5 py-0.5 rounded bg-sky-50 dark:bg-sky-950 text-sky-700 dark:text-sky-300 ring-1 ring-sky-100 dark:ring-sky-900">авто-canary</span>' : ''}
      </div>
      <div class="text-[10.5px] text-slate-400 mt-0.5 flex items-center gap-1.5">
        ${u.sha ? `<code>${esc(String(u.sha).slice(0, 7))}</code>` : '<span>—</span>'}
        ${u.in_manifest ? '' : '<span>вне manifest</span>'}
      </div>
    </div>
    <div class="shrink-0 flex items-center gap-1.5">
      ${sideCtl}
      ${starBtn}
    </div>
  </div>`;
}

async function _routePref(user, action, side) {
  const skill = _routeState.skill;
  if (!skill || !user) return;
  if (!_routeCanEdit(user)) {
    throw new Error('Недостаточно прав: настраивать других пользователей может только админ, обычный пользователь — только себя');
  }
  const body = { user_key: user, skill_name: skill, action };
  if (side) body.side = side;
  if (IDENT && IDENT.role === 'admin') {
    await jpost('/api/v1/dashboard/admin/prefs', body);
  } else {
    await jpost('/api/v1/dashboard/my/prefs', body);
  }
  const sg = document.getElementById('route-suggest');
  if (sg) { sg.classList.add('hidden'); sg.innerHTML = ''; }
  await loadSkillRouting(skill, _routeState.focusSide);
  if (IDENT && IDENT.role === 'admin' && typeof loadAdmin === 'function') {
    await loadAdmin().catch(() => {});
  }
}

function _paintColPager(col) {
  const st = _routeState.cols[col];
  if (!st) return;
  const pages = Math.max(1, Math.ceil(st.total / ROUTE_PAGE_SIZE));
  const atFirst = st.page <= 0;
  const atLast = st.page >= pages - 1;
  const box = document.getElementById('route-pager-' + col);
  if (!box) return;
  const mk = (dir, label, disabled, title) =>
    `<button type="button" data-route-col="${col}" data-route-page="${dir}" title="${title}" ${disabled ? 'disabled' : ''}
      class="route-page-btn w-6 h-6 inline-flex items-center justify-center rounded-md ring-1 ring-slate-200 dark:ring-slate-700 text-[11px] leading-none
      ${disabled ? 'text-slate-300 dark:text-slate-400 cursor-not-allowed' : 'text-slate-700 dark:text-slate-200 hover:bg-white dark:hover:bg-slate-900'}">${label}</button>`;
  box.innerHTML = `
    ${mk('up', '▲', atFirst, 'предыдущая страница')}
    <span class="text-[10.5px] text-slate-500 dark:text-slate-400 tabular-nums px-1">${st.page + 1}/${pages}</span>
    ${mk('down', '▼', atLast, 'следующая страница')}
    <span class="text-[10px] text-slate-400 ml-1">${st.total} польз.</span>`;
  box.querySelectorAll('.route-page-btn').forEach(btn => {
    btn.onclick = (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      if (btn.disabled) return;
      _routeGoColPage(col, btn.dataset.routePage === 'up' ? -1 : 1);
    };
  });
}

function _paintColList(col) {
  const st = _routeState.cols[col];
  const body = document.getElementById('route-list-' + col);
  if (!body || !st) return;
  body.innerHTML = (st.users || []).map(_routeUserRowHtml).join('')
    || `<div class="text-[11px] text-slate-400 py-3">Текущая ${col === 'staging' ? 'canary' : 'main'}-версия никому не отправлена</div>`;
  _paintColPager(col);
}

function _routeGoColPage(col, delta) {
  const st = _routeState.cols[col];
  if (!st) return;
  const pages = Math.max(1, Math.ceil(st.total / ROUTE_PAGE_SIZE));
  const next = Math.max(0, Math.min(pages - 1, st.page + delta));
  if (next === st.page) return;
  st.page = next;
  _fetchRouteCol(col).catch(console.error);
}

async function _fetchRouteCol(col) {
  if (!_routeState.skill || !_routeState.cols[col]) return;
  const st = _routeState.cols[col];
  const seq = ++st.seq;
  const body = document.getElementById('route-list-' + col);
  if (body) body.innerHTML = `<div class="text-[11px] text-slate-400 py-3">Загрузка…</div>`;
  try {
    const d = await j(_routeUsersUrl({
      filter: col,
      offset: String(st.page * ROUTE_PAGE_SIZE),
      limit: String(ROUTE_PAGE_SIZE),
    }));
    if (seq !== st.seq) return;
    st.users = d.users || [];
    st.total = d.total || 0;
    const pages = Math.max(1, Math.ceil(st.total / ROUTE_PAGE_SIZE));
    if (st.page >= pages) {
      st.page = pages - 1;
      return _fetchRouteCol(col);
    }
    _paintColList(col);
  } catch (err) {
    if (seq !== st.seq) return;
    if (body) body.innerHTML = `<div class="text-[11px] text-rose-600 dark:text-rose-300 py-3">${esc(err.message)}</div>`;
  }
}

async function _fetchRouteCols() {
  const jobs = [_fetchRouteCol('main')];
  if (_routeState.meta && _routeState.meta.has_staging) jobs.unshift(_fetchRouteCol('staging'));
  await Promise.all(jobs);
}

async function _fetchRouteSuggest(q) {
  const box = document.getElementById('route-suggest');
  if (!box || !_routeState.skill) return;
  q = (q || '').trim();
  if (q.length < 1) {
    box.classList.add('hidden');
    box.innerHTML = '';
    _routeState.suggest = [];
    return;
  }
  const seq = ++_routeState.suggestSeq;
  box.classList.remove('hidden');
  box.innerHTML = `<div class="px-3 py-2 text-[11px] text-slate-400">Идёт поиск…</div>`;
  try {
    const d = await j(_routeUsersUrl({ q, limit: '8' }));
    if (seq !== _routeState.suggestSeq) return;
    _routeState.suggest = d.users || [];
    if (!_routeState.suggest.length) {
      box.innerHTML = `<div class="px-3 py-2 text-[11px] text-slate-400">Нет совпадений (максимум 8)</div>`;
      return;
    }
    box.innerHTML = `<div class="px-2">${_routeState.suggest.map(_routeUserRowHtml).join('')}</div>`;
  } catch (err) {
    if (seq !== _routeState.suggestSeq) return;
    box.innerHTML = `<div class="px-3 py-2 text-[11px] text-rose-600 dark:text-rose-300">${esc(err.message)}</div>`;
  }
}

async function loadSkillRouting(name, focusSide) {
  const box = document.getElementById('skill-routing');
  if (!box) return;
  let meta;
  try {
    meta = await j('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/routing');
  } catch (_e) {
    box.classList.add('hidden');
    box.innerHTML = '';
    return;
  }
  const keep = _routeState.skill === name;
  _routeState.skill = name;
  _routeState.meta = meta;
  _routeState.suggest = [];
  _routeState.focusSide = (focusSide === 'staging' || focusSide === 'main') ? focusSide : null;
  if (!keep) {
    _routeState.q = '';
    _routeState.cols = { staging: _routeColState(), main: _routeColState() };
  }
  const c = meta.counts || {};
  const focusCls = (side) => (_routeState.focusSide === side
    ? (side === 'staging' ? 'ring-2 ring-amber-200 dark:ring-amber-800 bg-amber-50 dark:bg-amber-950' : 'ring-2 ring-slate-300 dark:ring-slate-600 bg-slate-50 dark:bg-slate-800')
    : '');
  box.classList.remove('hidden');
  box.innerHTML = `
    <div class="rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5" id="skill-routing-card" data-skill="${esc(name)}">
      <div class="flex items-baseline justify-between flex-wrap gap-2">
        <h3 class="font-semibold text-sm">Текущие получатели</h3>
        <span class="text-[11px] text-slate-400">${meta.has_staging
          ? `staging ${c.staging || 0} · main ${c.main || 0} · manifest ${c.in_manifest || 0}/${c.users || 0}`
          : `Нет staging · только main ${c.main || 0}`}</span>
      </div>

      <div class="mt-3 relative max-w-md">
        <div class="text-[11px] text-slate-400 mb-1">Поиск пользователей <span class="text-slate-300 dark:text-slate-400">· ${
          IDENT && IDENT.role === 'admin'
            ? 'Админ: pin / настройка side за пользователя · ≤8'
            : 'Только свои настройки · чужие — только чтение · ≤8'
        }</span></div>
        <input id="route-user-q" value="${esc(_routeState.q)}" autocomplete="off" placeholder="Запрос, например alice / user-0"
          class="w-full ring-1 ring-slate-200 dark:ring-slate-700 rounded-lg px-2.5 py-1.5 text-[12.5px] outline-none focus:ring-teal-500 bg-white dark:bg-slate-900">
        <div id="route-suggest" class="hidden absolute z-20 left-0 right-0 mt-1 bg-white dark:bg-slate-900 rounded-xl ring-1 ring-slate-200 dark:ring-slate-700 shadow-lg max-h-72 overflow-y-auto"></div>
      </div>

      <div class="grid grid-cols-1 ${meta.has_staging ? 'md:grid-cols-2' : ''} gap-4 mt-4">
        ${meta.has_staging ? `<div id="route-panel-staging" class="rounded-xl p-1 ${focusCls('staging')}">
          <div class="flex items-center justify-between gap-2 px-2 mb-1">
            <div class="text-[11px] font-medium text-slate-600 dark:text-slate-300 flex items-center gap-1.5">
              <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-200 dark:ring-amber-800">
                <span class="w-1.5 h-1.5 rounded-full bg-amber-400"></span>staging
              </span>
              <span>canary-версия для</span>
            </div>
            <div id="route-pager-staging" class="flex items-center"></div>
          </div>
          <div id="route-list-staging" class="rounded-xl ring-1 ring-amber-200 dark:ring-amber-800 bg-amber-50 dark:bg-amber-950 px-3 min-h-[8rem]"></div>
        </div>` : ''}
        <div id="route-panel-main" class="rounded-xl p-1 ${focusCls('main')}">
          <div class="flex items-center justify-between gap-2 px-2 mb-1">
            <div class="text-[11px] font-medium text-slate-600 dark:text-slate-300 flex items-center gap-1.5">
              <span class="inline-flex items-center px-1.5 py-0.5 rounded-md bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300 ring-1 ring-slate-200 dark:ring-slate-700">main</span>
              <span>main-версия для</span>
            </div>
            <div id="route-pager-main" class="flex items-center"></div>
          </div>
          <div id="route-list-main" class="rounded-xl ring-1 ring-slate-200 dark:ring-slate-700 bg-white dark:bg-slate-900 px-3 min-h-[8rem]"></div>
        </div>
      </div>
    </div>`;
  await _fetchRouteCols();
  if (_routeState.focusSide) {
    const panel = document.getElementById('route-panel-' + _routeState.focusSide);
    if (panel) panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }
  const qEl = document.getElementById('route-user-q');
  if (qEl) {
    qEl.oninput = () => {
      _routeState.q = qEl.value;
      clearTimeout(_routeSuggestTimer);
      _routeSuggestTimer = setTimeout(() => _fetchRouteSuggest(_routeState.q), 180);
    };
    qEl.onkeydown = (ev) => {
      if (ev.key === 'Escape') {
        const sg = document.getElementById('route-suggest');
        if (sg) { sg.classList.add('hidden'); sg.innerHTML = ''; }
      }
    };
  }
}

function focusSkillRouting(side) {
  if (!_curSkill) return;
  loadSkillRouting(_curSkill, side).catch(console.error);
}

// Детали стороннего (skillhub) навыка: нет git / нет canary-staging / нет пути эволюции — только
// средний ux по версиям, агрегированным по content_sha, и связанные атомы с оценками. Поэтому не рендерим блоки,
// существующие лишь у собственных навыков: путь эволюции / canary-staging / продвижение / офлайн-пробы — показываем только доступные стороне skillhub факты об оценках.
async function renderSkillhubDetail(name, box) {
  const [vR, aR] = await Promise.allSettled([
    jc('api/v1/dashboard/skillhub/' + encodeURIComponent(name) + '/ux?days=30'),
    jc('api/v1/dashboard/skillhub/' + encodeURIComponent(name) + '/ux/atoms?days=30'),
  ]);
  if (vR.status === 'rejected') {
    box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-rose-600 dark:text-rose-300">Ошибка загрузки: ${esc(vR.reason)}</div>`;
    return;
  }
  const d = vR.value;
  const at = aR.status === 'fulfilled' ? aR.value : { scores: [], atom_lookup: 'unavailable' };
  const versions = d.versions || [];
  const curSha = (d.current_version && d.current_version.content_sha) || '';
  const totalSamples = versions.reduce((n, v) => n + (v.count || 0), 0);

  const vrows = versions.map(v => {
    const isCur = curSha && v.commit_sha === curSha;
    return `<tr><td class="py-2"><code class="text-[11px]">${esc((v.commit_sha || '').slice(0, 8))}</code>`
      + `${isCur ? ' <span class="px-1.5 py-0.5 rounded bg-sky-50 dark:bg-sky-950 text-sky-700 dark:text-sky-300 ring-1 ring-sky-200 dark:ring-sky-800 text-[10px] font-medium">текущая</span>' : ''}</td>`
      + `<td class="text-right tabular-nums">${v.count}</td>`
      + `<td class="text-right tabular-nums">${ux(v.avg)}</td>`
      + `<td class="text-slate-500 dark:text-slate-400 pl-4">${fdate(v.first_scored_at).slice(0, 10)}</td>`
      + `<td class="text-slate-500 dark:text-slate-400 pl-4">${fdate(v.last_scored_at).slice(0, 10)}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="py-2 text-slate-400">Данных об ux-оценках пока нет</td></tr>';

  const scores = at.scores || [];
  const atomUnavailable = (at.atom_lookup !== 'ok');
  const arows = scores.map(s =>
    `<div class="py-2.5">
      <div class="flex items-center justify-between gap-2">
        <span class="flex items-center gap-2 min-w-0">
          <code class="text-[11px] text-slate-400 shrink-0">${esc((s.commit_sha || '').slice(0, 7))}</code>
          <span class="text-[11px] text-slate-400 truncate">${esc(s.user_model) || '—'} · ${fdate(s.scored_at).slice(0, 10)}</span>
        </span>
        <span class="px-2 py-0.5 rounded-md bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 text-[11px] font-semibold tabular-nums shrink-0">${s.score != null ? esc(s.score) : '—'}</span>
      </div>
      ${s.reasons ? `<div class="text-[11px] text-slate-500 dark:text-slate-400 mt-1">${esc(s.reasons)}</div>` : ''}
    </div>`).join('') || '<div class="py-2 text-slate-400 text-xs">Связанных атомов оценок пока нет</div>';

  box.innerHTML = `
  <div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
    <div class="text-xs text-slate-400 mb-1.5">Библиотека навыков <span class="mx-1">/</span> <span class="text-slate-600 dark:text-slate-300">${esc(name)}</span></div>
    <div class="flex items-start justify-between gap-3 flex-wrap">
      <div>
        <div class="flex items-center gap-2 flex-wrap">
          <h2 class="text-lg font-bold tracking-tight">${esc(name)}</h2>
          <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-sky-50 dark:bg-sky-950 ring-1 ring-sky-200 dark:ring-sky-800 text-xs font-medium text-sky-700 dark:text-sky-300">сторонний · skillhub</span>
        </div>
        <div class="text-slate-500 dark:text-slate-400 text-xs mt-1">Агрегация по content_sha · всего выборок <b class="text-slate-800 dark:text-slate-100 tabular-nums">${totalSamples}</b>
          ${curSha ? `· текущая версия <code class="text-[11px] text-slate-400">${esc(curSha.slice(0, 8))}</code>` : ''}</div>
      </div>
      <div class="text-[11px] text-slate-400 max-w-[280px]">У сторонних навыков нет git / staging — поэтому нет разделов эволюции, повышений и canary-решений.</div>
    </div>

    <div class="grid grid-cols-12 gap-4 mt-4">
      <div class="col-span-12 lg:col-span-7">
        <h3 class="font-semibold text-sm">Статистика версий <span class="font-normal text-[11px] text-slate-400 ml-1">агрегация по content_sha · выборки / UX / первая–последняя оценка</span></h3>
        <div class="overflow-x-auto"><table class="w-full mt-1 text-[12.5px]">
          <thead><tr class="text-[11px] text-slate-400 border-b border-slate-100 dark:border-slate-800"><th class="text-left font-medium py-2">Версия</th><th class="text-right font-medium">Выборки</th><th class="text-right font-medium">UX</th><th class="text-left font-medium pl-4">Первая</th><th class="text-left font-medium pl-4">Последняя</th></tr></thead>
          <tbody class="divide-y divide-slate-50 dark:divide-slate-800">${vrows}</tbody></table></div>
      </div>
      <div class="col-span-12 lg:col-span-5 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
        <h3 class="font-semibold text-sm">Связанные атомы оценок <span class="font-normal text-[11px] text-slate-400 ml-1">${scores.length} шт.</span></h3>
        ${atomUnavailable ? '<div class="text-[11px] text-slate-400 mt-1">Не team server: содержимое атомов недоступно (только оценки)</div>' : ''}
        <div class="mt-1 divide-y divide-slate-100 dark:divide-slate-800 max-h-80 overflow-y-auto">${arows}</div>
      </div>
    </div>
  </div>`;
  box.scrollIntoView({ behavior: 'smooth' });
}

// Панель срабатываемости офлайн-проб (сигнал качества описаний; отличается от «общих срабатываний» — реальной онлайн-используемости)
function pctf(x) { return Math.round((Number(x) || 0) * 100) + '%'; }
async function loadTriggerPanel(name) {
  const el = document.getElementById('skill-trigger');
  if (!el) return;
  let hist = { history: [] }, cases = { cases: [], exp: null };
  try { hist = await j('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/trigger'); } catch (e) { /* пусто */ }
  try { cases = await j('api/v1/dashboard/skill/' + encodeURIComponent(name) + '/trigger/cases'); } catch (e) { /* пусто */ }
  const hrows = (hist.history || []).map(h =>
    `<tr><td class="py-2"><code class="text-[11px]">${esc((h.version_sha || '—').slice(0, 8))}</code></td>`
    + `<td class="text-right tabular-nums">${pctf(h.test_score)}</td>`
    + `<td class="text-right tabular-nums">${pctf(h.train_score)}</td>`
    + `<td class="text-right tabular-nums">${h.n_cases}</td>`
    + `<td class="text-right tabular-nums">${h.catalog_size}</td>`
    + `<td class="text-slate-500 dark:text-slate-400 pl-4">${fdate(h.ts)}</td></tr>`).join('')
    || '<tr><td colspan="6" class="py-2 text-slate-400">Офлайн-оценка срабатываний ещё не проводилась</td></tr>';
  const crows = (cases.cases || []).map(c =>
    `<tr><td class="py-2 max-w-[280px] truncate" title="${esc(c.query)}">${esc(c.query)}</td>`
    + `<td class="text-center">${c.should_trigger ? 'да' : 'нет'}</td>`
    + `<td class="text-center">${c.did_trigger ? 'сработал' : 'не сработал'}</td>`
    + `<td class="text-center">${c.passed
      ? '<span class="px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-300 text-[10.5px] font-medium">пройден</span>'
      : '<span class="px-1.5 py-0.5 rounded bg-rose-50 dark:bg-rose-950 text-rose-600 dark:text-rose-300 text-[10.5px] font-medium">не пройден</span>'}</td>`
    + `<td class="text-slate-400 text-[11px] max-w-[200px] truncate" title="${esc((c.catalog || []).join(', '))}">${esc((c.catalog || []).join(', '))}</td>`
    + `<td class="text-right"><button class="trig-rerun px-2.5 py-1 rounded-lg ring-1 ring-slate-200 dark:ring-slate-700 text-[11px] text-slate-600 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800" data-skill="${esc(name)}" data-query="${esc(c.query)}">Перезапуск</button></td></tr>`).join('')
    || '<tr><td colspan="6" class="py-2 text-slate-400">Нет кейсов (оптимизация срабатываний для этого навыка ещё не запускалась)</td></tr>';
  el.innerHTML = `<h3 class="font-semibold text-sm">Частота срабатываний офлайн-пробника <span class="font-normal text-[11px] text-slate-400 ml-1">сигнал качества описаний — агент реально проверяет срабатывание навыка из семантически близкого списка; в отличие от «всего срабатываний» реального онлайн-использования</span></h3>
    <div class="overflow-x-auto"><table class="w-full mt-1 text-[12.5px]">
      <thead><tr class="text-[11px] text-slate-400 border-b border-slate-100 dark:border-slate-800"><th class="text-left font-medium py-2">Версия</th><th class="text-right font-medium">test-срабатывания</th><th class="text-right font-medium">train</th><th class="text-right font-medium">cases</th><th class="text-right font-medium">Приманок</th><th class="text-left font-medium pl-4">Время</th></tr></thead>
      <tbody class="divide-y divide-slate-50 dark:divide-slate-800">${hrows}</tbody></table></div>
    <h3 class="font-semibold text-sm mt-3">По кейсам <span class="font-normal text-[11px] text-slate-400 ml-1">эксперимент ${esc(cases.exp || '—')} · клик «Перезапуск» — реальный прогон пробника с текущим описанием</span></h3>
    <div class="overflow-x-auto"><table class="w-full mt-1 text-[12.5px]">
      <thead><tr class="text-[11px] text-slate-400 border-b border-slate-100 dark:border-slate-800"><th class="text-left font-medium py-2">query</th><th class="text-center font-medium">Должен сработать</th><th class="text-center font-medium">Факт</th><th class="text-center font-medium">Вердикт</th><th class="text-left font-medium">Приманки</th><th></th></tr></thead>
      <tbody class="divide-y divide-slate-50 dark:divide-slate-800">${crows}</tbody></table></div>`;
}

// ── Траектории и атомы ──────────────────────────────────────────────────
let _curTraj = null;
async function openTraj(trajId, atomId) {
  _curTraj = trajId;
  const box = document.getElementById('traj-detail');
  box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-slate-400">Загрузка ${esc(trajId)} …</div>`;
  let meta, atoms;
  try {
    [meta, atoms] = await Promise.all([
      jc('api/v1/dashboard/traj/' + encodeURIComponent(trajId)),
      jc('api/v1/dashboard/traj/' + encodeURIComponent(trajId) + '/atoms'),
    ]);
  } catch (e) {
    box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-rose-600 dark:text-rose-300">Не удалось загрузить траекторию: ${esc(e.message)}</div>`;
    return;
  }
  const list = atoms.atoms || [];
  const steps = list.map((a, i) => {
    const orphan = a.chain === 'orphan';
    const num = String(i + 1).padStart(2, '0');
    return `<div class="flex flex-col items-center w-36 shrink-0 text-center cursor-pointer atom-step" data-atom="${esc(a.atom_id)}" ${orphan ? 'title="Цепочка разорвана, сортировка по позиции"' : ''}>
      <div class="w-9 h-9 rounded-full ${orphan ? 'bg-amber-400 ring-4 ring-amber-100 dark:ring-amber-900 text-white' : 'bg-white dark:bg-slate-900 ring-2 ring-slate-300 dark:ring-slate-600 text-slate-500 dark:text-slate-400'} flex items-center justify-center text-[11px] font-semibold z-10 atom-dot">${num}</div>
      <div class="mt-2.5 font-medium text-slate-700 dark:text-slate-200 text-xs line-clamp-2" title="${esc(a.intent)}">${esc(a.intent) || esc(a.atom_id)}</div>
      <div class="text-[11px] text-slate-400 mt-0.5">${a.ux_score != null ? 'ux ' + esc(a.ux_score) : ''}</div>
    </div>`;
  }).join('');
  box.innerHTML = `
  <div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-6">
    <div class="text-xs text-slate-400 mb-1.5">Траектории и атомы <span class="mx-1">/</span> <span class="text-slate-600 dark:text-slate-300 font-mono">${esc(trajId)}</span></div>
    <div class="flex items-start justify-between gap-3 flex-wrap">
      <h2 class="text-lg font-bold tracking-tight font-mono break-all">${esc(trajId)}</h2>
      <div class="flex gap-2 text-xs flex-wrap">
        <span class="px-2.5 py-1 rounded-lg bg-white dark:bg-slate-900 ring-1 ring-slate-200 dark:ring-slate-700 text-slate-600 dark:text-slate-300">${esc(meta.harness) || '?'} · ${esc(meta.model) || '?'}</span>
        <span class="px-2.5 py-1 rounded-lg bg-white dark:bg-slate-900 ring-1 ring-slate-200 dark:ring-slate-700 text-slate-600 dark:text-slate-300">${esc(meta.user)}</span>
        <span class="px-2.5 py-1 rounded-lg ${meta.status === 'done' ? 'bg-emerald-50 dark:bg-emerald-950 ring-1 ring-emerald-200 dark:ring-emerald-800 text-emerald-700 dark:text-emerald-300' : meta.status === 'error' ? 'bg-rose-50 dark:bg-rose-950 ring-1 ring-rose-200 dark:ring-rose-800 text-rose-700 dark:text-rose-300' : 'bg-slate-100 dark:bg-slate-950 ring-1 ring-slate-200 dark:ring-slate-700 text-slate-600 dark:text-slate-300'} font-medium">${esc(meta.status)}</span>
        <span class="px-2.5 py-1 rounded-lg bg-white dark:bg-slate-900 ring-1 ring-slate-200 dark:ring-slate-700 text-slate-600 dark:text-slate-300">Атомы <b class="tabular-nums">${meta.atoms}</b></span>
        <span class="px-2.5 py-1 rounded-lg bg-white dark:bg-slate-900 ring-1 ring-slate-200 dark:ring-slate-700 text-slate-600 dark:text-slate-300">${fdate(meta.discovered_at)}</span>
      </div>
    </div>
    <h3 class="font-semibold text-sm mt-6">Хронология атомов <span class="font-normal text-[11px] text-slate-400 ml-2">порядок цепочки pre/post_atom_id · клик по узлу — детали</span></h3>
    ${list.length ? `<div class="relative mt-6 overflow-x-auto pb-2">
      <div class="relative flex gap-2 min-w-max px-2">
        <div class="absolute left-6 right-6 top-[17px] h-0.5 bg-slate-200 dark:bg-slate-700"></div>
        ${steps}
      </div></div>` : '<div class="text-slate-400 text-xs mt-3">Из этой траектории атомы ещё не извлечены</div>'}
    ${relationGraph(trajId, list)}
    <div id="atom-detail" class="mt-4"></div>
  </div>`;
  if (atomId) openAtom(trajId, atomId).catch(console.error);
  else if (list.length) openAtom(trajId, list[0].atom_id).catch(console.error);
}

// D5: двудольный граф связей traj—atom—skill (ярусный layout; рёбра вкладов утолщены, подписан weightscore)
function relationGraph(trajId, atoms) {
  if (!atoms.length) return '';
  const skills = [];
  atoms.forEach(a => (a.destinations || []).forEach(d => {
    if (!skills.includes(d.skill)) skills.push(d.skill);
  }));
  const rowH = 52, H = Math.max(atoms.length, skills.length || 1) * rowH + 24;
  const ay = i => 24 + i * rowH + (Math.max(0, skills.length - atoms.length) * rowH) / 2;
  const sy = i => 24 + i * rowH + (Math.max(0, atoms.length - skills.length) * rowH) / 2;
  const midY = 12 + (H - 24) / 2;
  const edges = atoms.map((a, i) =>
    `<path d="M96 ${midY} C 140 ${midY} 140 ${ay(i)} 168 ${ay(i)}" fill="none" stroke="var(--ui-slate-200)" stroke-width="1.5"/>`).join('')
    + atoms.flatMap((a, i) => (a.destinations || []).map(d => {
      const si = skills.indexOf(d.skill);
      return `<path d="M186 ${ay(i)} C 250 ${ay(i)} 250 ${sy(si)} 300 ${sy(si)}" fill="none" stroke="var(--ui-chart-node)" stroke-width="2.5"/>
        <text x="243" y="${(ay(i) + sy(si)) / 2 - 6}" font-size="9.5" fill="var(--ui-slate-400)" text-anchor="middle">${d.weightscore != null ? 'ws ' + esc(d.weightscore) : ''}</text>`;
    })).join('');
  const atomNodes = atoms.map((a, i) =>
    `<g class="atom-jump cursor-pointer" data-atom="${esc(a.atom_id)}">
      <circle cx="177" cy="${ay(i)}" r="${(a.destinations || []).length ? 11 : 9}" fill="${(a.destinations || []).length ? 'var(--ui-chart-node)' : 'var(--ui-slate-200)'}"/>
      <text x="177" y="${ay(i) + 3.5}" font-size="10" font-family="ui-monospace,monospace" text-anchor="middle" fill="${(a.destinations || []).length ? '#fff' : 'var(--ui-slate-600)'}">${esc(a.atom_id.slice(-2))}</text>
    </g>`).join('');
  const skillNodes = skills.map((sk, i) =>
    `<g class="skill-jump cursor-pointer" data-skill="${esc(sk)}">
      <rect x="300" y="${sy(i) - 15}" width="150" height="30" rx="9" fill="var(--ui-teal-50)" stroke="var(--ui-teal-200)"/>
      <text x="375" y="${sy(i) + 4}" font-size="10.5" text-anchor="middle" fill="var(--ui-teal-700)" font-weight="600">${esc(sk.length > 22 ? sk.slice(0, 21) + '…' : sk)}</text>
    </g>`).join('');
  return `<h3 class="font-semibold text-sm mt-6">Граф связей <span class="font-normal text-[11px] text-slate-400 ml-2">traj — atom — skill · рёбра помечены weightscore · клик по узлу — переход</span></h3>
    ${skills.length ? '' : '<div class="text-[11px] text-slate-400 mt-1">Атомы этой траектории ещё не вошли ни в один навык (нет рёбер вклада)</div>'}
    <svg viewBox="0 0 470 ${H}" class="mt-2" style="max-width:470px">
      <rect x="10" y="${midY - 16}" width="86" height="32" rx="9" fill="#134e4a"/>
      <text x="53" y="${midY + 4}" font-size="10" fill="#fff" text-anchor="middle" font-family="ui-monospace,monospace">${esc(trajId.length > 12 ? trajId.slice(0, 11) + '…' : trajId)}</text>
      ${edges}${atomNodes}${skillNodes}
    </svg>`;
}

async function openAtom(trajId, atomId) {
  const el = document.getElementById('atom-detail');
  if (!el) return;
  el.innerHTML = '<div class="text-slate-400 text-xs">Загрузка атомов…</div>';
  // Подсветка выбранного узла
  document.querySelectorAll('.atom-step .atom-dot').forEach(d => {
    d.classList.remove('bg-teal-600', 'ring-4', 'ring-teal-100', 'dark:ring-teal-900', 'text-white');
  });
  const sel = document.querySelector(`.atom-step[data-atom="${CSS.escape(atomId)}"] .atom-dot`);
  if (sel && !sel.classList.contains('bg-amber-400')) {
    sel.classList.remove('bg-white', 'dark:bg-slate-900', 'ring-2', 'ring-slate-300',
      'dark:ring-slate-600', 'text-slate-500', 'dark:text-slate-400');
    sel.classList.add('bg-teal-600', 'ring-4', 'ring-teal-100', 'dark:ring-teal-900', 'text-white');
  }
  let a;
  try {
    a = await jc('api/v1/dashboard/traj/' + encodeURIComponent(trajId) + '/atom/' + encodeURIComponent(atomId));
  } catch (e) {
    el.innerHTML = `<div class="text-rose-600 dark:text-rose-300 text-xs">Ошибка загрузки атома: ${esc(e.message)}</div>`;
    return;
  }
  const chips = arr => (arr || []).map(t =>
    `<span class="px-2 py-0.5 rounded-md bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300 text-[11px]">${esc(t)}</span>`).join(' ') || '<span class="text-slate-300 dark:text-slate-400">—</span>';
  const skillChips = (a.used_skills || []).map(s =>
    `<span class="skill-jump px-2 py-0.5 rounded-md bg-teal-50 dark:bg-teal-950 ring-1 ring-teal-200 dark:ring-teal-800 text-teal-700 dark:text-teal-300 text-[11px] font-medium cursor-pointer" data-skill="${esc(s)}">${esc(s)}</span>`).join(' ') || '<span class="text-slate-300 dark:text-slate-400">—</span>';
  const dest = (a.destinations || []).map(d =>
    `<span class="skill-jump text-teal-700 dark:text-teal-300 font-medium underline decoration-teal-200 dark:decoration-teal-800 underline-offset-2 cursor-pointer" data-skill="${esc(d.skill)}">${esc(d.skill)}</span>
     <span class="text-slate-500 dark:text-slate-400">(weightscore ${d.weightscore != null ? esc(d.weightscore) : '—'} · ${d.state === 'adopted' ? 'Принято' : 'Кандидат'})</span>`).join('<br>')
    || '<span class="text-slate-400">Ещё не входит ни в один навык</span>';
  const rawBlock = a.raw_status === 'source_cleaned'
    ? '<div class="rounded-xl bg-slate-900 p-4 font-mono text-[11.5px] text-rose-400 dark:text-rose-300">Источник очищен (исходный текст траектории удалён, записи атомов сохранены)</div>'
    : `<div class="rounded-xl bg-slate-900 p-4 font-mono text-[11.5px] leading-relaxed text-slate-300 dark:text-slate-400 whitespace-pre-wrap max-h-80 overflow-auto">${esc(a.raw || '')}${a.raw_total_chars > 8000 ? `\n<span class="text-slate-500 dark:text-slate-400">(показано 8000/${a.raw_total_chars} символов)</span>` : ''}</div>`;
  el.innerHTML = `
  <div class="rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
    <div class="flex items-center justify-between">
      <h3 class="font-semibold text-sm font-mono break-all">${esc(a.atom_id)}</h3>
      ${a.ux_score != null ? `<span class="px-2 py-0.5 rounded-md bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 text-[11px] font-semibold tabular-nums">ux ${esc(a.ux_score)}</span>` : ''}
    </div>
    <dl class="mt-4 space-y-3">
      <div class="flex gap-4"><dt class="w-20 text-slate-400 shrink-0">intent</dt><dd class="text-slate-800 dark:text-slate-100">${esc(a.intent) || '—'}</dd></div>
      <div class="flex gap-4"><dt class="w-20 text-slate-400 shrink-0">summary</dt><dd class="text-slate-800 dark:text-slate-100">${esc(a.summary) || '—'}</dd></div>
      <div class="flex gap-4"><dt class="w-20 text-slate-400 shrink-0">tags</dt><dd class="flex gap-1.5 flex-wrap">${chips(a.tags)}</dd></div>
      <div class="flex gap-4"><dt class="w-20 text-slate-400 shrink-0">used_skills</dt><dd class="flex gap-1.5 flex-wrap">${skillChips}</dd></div>
      <div class="flex gap-4"><dt class="w-20 text-slate-400 shrink-0">Назначение</dt><dd class="text-slate-800 dark:text-slate-100">${dest}</dd></div>
      <div class="flex gap-4"><dt class="w-20 text-slate-400 shrink-0">offset</dt><dd class="tabular-nums text-slate-600 dark:text-slate-300">строки ${a.offset_start} – ${a.offset_end}</dd></div>
    </dl>
    <div class="text-[11px] text-slate-400 mt-5 mb-1.5">Фрагмент исходника (строки по offset · только чтение)</div>
    ${rawBlock}
  </div>`;
}

async function loadDirs() {
  const d = await jc('api/v1/dashboard/dirs');
  rows('dirs-body', (d.dirs || []).map(x =>
    `<tr><td class="py-2"><span class="px-2 py-0.5 rounded-md bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 text-[11px] font-medium">${esc(x.ecosystem || 'manual')}</span></td>`
    + `<td class="text-right tabular-nums">${x.traj_count}</td>`
    + `<td class="text-right tabular-nums">${x.indexed_count}</td>`
    + `<td class="pl-6 text-slate-500 dark:text-slate-400 font-mono text-[11px]">${x.path ? esc(x.path) : 'путь скрыт (изолированный инстанс только чтение)'}</td></tr>`).join(''),
    'Зарегистрированных каталогов пока нет');
}

// ── Пользователи и профили ──────────────────────────────────────────────────
async function loadUsersStatus() {
  const d = await jc('api/v1/dashboard/users/status');
  const users = d.users || [];
  put('users.online', `В сети ${d.online} / ${users.length}`);
  const rEl = document.getElementById('users-reason');
  if (d.reason) rEl.innerHTML = `<div class="mt-2 rounded-xl bg-slate-50 dark:bg-slate-800 ring-1 ring-slate-100 dark:ring-slate-800 px-3.5 py-2 text-[11px] text-slate-400">${esc(d.reason)}</div>`;
  rows('ustatus-body', users.map(u => {
    const hs = (u.harness || []).slice(0, 2).map(h =>
      `<span class="px-1.5 py-0.5 rounded bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 text-[10.5px]">${esc(h.harness)} ${h.pct}%</span>`).join(' ') || '<span class="text-slate-300 dark:text-slate-400">—</span>';
    const topM = (u.models || [])[0];
    const model = u.trajs <= 1
      ? '<span class="text-slate-400">Мало данных</span>'
      : topM ? `${esc(topM.model)} <span class="text-slate-400">${topM.pct}%</span>` : '<span class="text-slate-300 dark:text-slate-400">—</span>';
    return `<tr data-uid="${esc(u.user)}" class="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800">
      <td class="py-2.5"><span class="flex items-center gap-2">${avatar(u.user)}<b>${esc(u.user)}</b></span></td>
      <td title="${u.heartbeat_age_s != null
        ? `Хартбит занятости: ${u.heartbeat_age_s} с назад`
        : 'Клиент не репортит хартбит (старая версия) — статус по последнему sync'}">${u.online
        ? '<span class="inline-flex items-center gap-1.5 text-emerald-600 dark:text-emerald-300 font-medium text-xs"><span class="w-2 h-2 rounded-full bg-emerald-500"></span>в сети</span>'
        : '<span class="inline-flex items-center gap-1.5 text-slate-400 text-xs"><span class="w-2 h-2 rounded-full bg-slate-300"></span>не в сети</span>'}</td>
      <td class="text-slate-500 dark:text-slate-400 text-xs">${fdate(u.last_activity || u.last_seen)}</td>
      <td class="text-xs">${u.client_version
        ? `${esc(u.client_version)}${u.version_stale ? ' <span class="px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300 text-[10px]">отстаёт</span>' : ''}`
        : '<span class="text-slate-300 dark:text-slate-400">не сообщалась</span>'}</td>
      <td class="text-right tabular-nums text-slate-600 dark:text-slate-300">${u.trajs} · ${u.atoms}</td>
      <td class="pl-6">${hs}</td>
      <td class="text-slate-600 dark:text-slate-300 text-xs">${model}</td></tr>`;
  }).join(''), 'Нет пользователей команды (не team server или клиенты ещё не подключались)');
}

async function loadTags() {
  const d = await jc('api/v1/dashboard/tags');
  const el = document.getElementById('tagcloud');
  const tags = d.tags || [];
  if (!el) return;
  if (!tags.length) { el.innerHTML = '<span class="text-slate-400">Нет тегов (в траекториях ещё нет атомов с tags)</span>'; return; }
  const max = Math.max(...tags.map(t => t.count)), min = Math.min(...tags.map(t => t.count));
  el.innerHTML = tags.map(t => {
    const sz = (12 + (max > min ? (t.count - min) / (max - min) * 16 : 4)).toFixed(0);
    const users = (t.users || []).map(esc).join(' ');
    return `<span class="tagchip inline-block px-2 py-0.5 rounded-lg bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 mr-2 mb-1" data-users="${users}" title="${esc(t.count)} раз" style="font-size:${sz}px">${esc(t.tag)}</span>`;
  }).join(' ');
}

// Связка пользователь ⇄ теги: наведение (или клик-pin) на строку пользователя → подсветить его теги вклада, остальные приглушить
let _pinnedUid = null;
function highlightUser(uid) {
  document.querySelectorAll('#tagcloud .tagchip').forEach(ch => {
    const us = (ch.dataset.users || '').split(' ').filter(Boolean);
    const on = uid && us.includes(uid);
    ch.classList.toggle('hot', !!on);
    ch.classList.toggle('dim', !!uid && !on);
  });
  document.querySelectorAll('#ustatus-body tr[data-uid]').forEach(tr => {
    const on = !!uid && tr.dataset.uid === uid;
    tr.classList.toggle('bg-teal-50/40', on);
    tr.classList.toggle('dark:bg-teal-950/40', on);
  });
}
document.addEventListener('mouseover', e => {
  const tr = e.target.closest('#ustatus-body tr[data-uid]');
  if (tr && !_pinnedUid) highlightUser(tr.dataset.uid);
});
document.addEventListener('mouseout', e => {
  const tr = e.target.closest('#ustatus-body tr[data-uid]');
  if (tr && !_pinnedUid) highlightUser(null);
});

// ── Canary ──────────────────────────────────────────────────────────────────
async function loadCanary() {
  const c = await jc('api/v1/dashboard/canary');
  rows('canary-body', (c.sides || []).map(s =>
    `<tr><td class="py-2">${s.side === 'staging'
      ? '<span class="px-2 py-0.5 rounded-md bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-200 dark:ring-amber-800 text-[11px] font-medium">staging</span>'
      : `<span class="px-2 py-0.5 rounded-md bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300 text-[11px] font-medium">${esc(s.side)}</span>`}</td>`
    + `<td class="text-right tabular-nums">${s.uses}</td>`
    + `<td class="text-right tabular-nums">${ux(s.avg_ux)}</td></tr>`).join(''),
    'Использований canary пока нет');
}

// ═════════════ Монитор конвейера (четыре колонки — фиксированные слоты: две последние делят пул edit) ═════════════
// Данные: pipeline/live (формовка state-файла agent-worker только на чтение, гранулярность ~5s), опрос каждые 3s;
// после выбора слота/задачи pipeline/log опрашивает хвост лога. Fallback запрещён: отсутствие state-файла,
// отсутствие лога, опустевший слот — всюду явное пустое состояние, ничего не выдумываем.
// Клиентские задачи (ai_on_clients) показываются в основных лентах колонок
// с атрибутикой клиента; их drawer показывает атрибуты без журнала (он на клиенте).
const PM_POOLS = [
  { key: 'split', title: 'Split', subtitle: 'Траектории', weight: true, batch: false },
  { key: 'cluster', title: 'Cluster', subtitle: 'партии атомов', weight: true, batch: true },
  { key: 'edit', title: 'SkillEditAgent', subtitle: 'переходы A→B', weight: true, batch: true },
  { key: 'generate', title: 'GenerateAgent', subtitle: 'общие слоты со SkillEdit', weight: true, batch: false, shared: 'edit' },
];
const PM_XFER = {
  baby_main: { from: 'baby', to: 'main', tip: 'graduate после усвоения накопленного' },
  main_staging: { from: 'main', to: 'staging', tip: 'производит canary-кандидатов' },
  staging_main: { from: 'staging', to: 'main', tip: 'Jam принудительно откатывает в main' },
  main_scripting: { from: 'main', to: 'scripting', tip: 'Скриптование навыков main (экспериментально)', label: 'main scripting' },
};
const PM_POLL_MS = 3000, PM_LOG_MS = 2500;
let pmState = null;      // Последний ответ live
let pmFetchAt = 0;       // Локальный момент прибытия ответа (возраст слота тикает локально между двумя опросами)
let pmSelected = null;   // {pool, seat}: стабильная identity — именно номер слота (по завершении задачи очищается только это место)
let pmPollTimer = null, pmLogTimer = null, pmLogKey = null;

function pmAgeText(sec) {
  sec = Math.max(0, Math.round(sec));
  if (sec < 60) return sec + 's';
  if (sec < 3600) return (sec / 60).toFixed(1) + 'm';
  return (sec / 3600).toFixed(1) + 'h';
}
// Цвет слота: светлый = только что стартовал, тёмный = давно (насыщение ~0→120s): #99f6e4 → #0f766e → #042f2e
function pmSeatColor(ageSec) {
  const t = Math.max(0, Math.min(1, ageSec / 120));
  const stops = [[153, 246, 228], [15, 118, 110], [4, 47, 46]];
  const [a, b, local] = t < 0.5
    ? [stops[0], stops[1], t / 0.5]
    : [stops[1], stops[2], (t - 0.5) / 0.5];
  const rgb = a.map((v, i) => Math.round(v + (b[i] - v) * local));
  return 'rgb(' + rgb.join(',') + ')';
}
function pmSeatAge(seat) {
  if (!pmState || !seat || !seat.started_at) return 0;
  return Math.max(0, (pmState.heartbeat_at || 0) - seat.started_at)
    + (Date.now() - pmFetchAt) / 1000;
}
function pmOccupied(pool) { return (pool.seats || []).filter(Boolean); }

function pmRenderBubbles() {
  const d = pmState, el = document.getElementById('pm-bubbles');
  if (!d) { el.innerHTML = ''; return; }
  if (!d.pools) {  // Явное пустое состояние при running:false (нет state-файла / пустой отчёт)
    el.innerHTML = `<div class="pm-bubble bad ring-1 ring-slate-200 dark:ring-slate-700"><span class="pm-dot"></span><span class="k">heartbeat</span><span class="v">остановлен</span></div>`
      + `<div class="pm-bubble ring-1 ring-slate-200 dark:ring-slate-700"><span class="k">${esc(d.message || 'agent-worker не запущен')}</span></div>`;
    return;
  }
  const llm = d.llm || {};
  const quotaWait = (llm.rate_limit_waiting || 0) + (llm.retry_waiting || 0);
  const failed = PM_POOLS.filter(p => !p.shared).reduce(
    (n, p) => n + ((d.pools[p.key] || {}).failed || 0), 0);
  const hbAge = Math.max(0, Date.now() / 1000 - (d.heartbeat_at || 0));
  let html = `<div class="pm-bubble ${d.running && d.ok !== false ? '' : 'bad'} ring-1 ring-slate-200 dark:ring-slate-700">`
    + `<span class="pm-dot"></span><span class="k">heartbeat</span>`
    + `<span class="v">${d.running ? pmAgeText(hbAge) + ' назад' : 'остановлен'}</span></div>`;
  html += `<div class="pm-bubble ring-1 ring-slate-200 dark:ring-slate-700"><span class="k">запросы к LLM</span><span class="v">${llm.inflight || 0}</span></div>`;
  if (quotaWait > 0) html += `<div class="pm-bubble warn ring-1 ring-slate-200 dark:ring-slate-700"><span class="pm-dot"></span><span class="k">ожидание квоты</span><span class="v">${quotaWait}</span></div>`;
  html += `<div class="pm-bubble ring-1 ring-slate-200 dark:ring-slate-700"><span class="k">атомы без кластера</span><span class="v">${d.pending_atoms || 0}</span></div>`;
  const reverseSync = d.reverse_sync || {};
  const reverseFailures = Array.isArray(reverseSync.failures) ? reverseSync.failures : [];
  if (reverseFailures.length > 0) {
    const detail = reverseFailures.map(f => `${f.skill || 'неизвестный навык'} · ${f.ecosystem || 'неизвестная экосистема'} · ${f.error_type || 'REVERSE_SYNC_FAILED'}`).join('\n');
    html += `<div class="pm-bubble bad ring-1 ring-slate-200 dark:ring-slate-700" title="${esc(detail)}"><span class="pm-dot"></span><span class="k">сбои реверса</span><span class="v">${reverseFailures.length}</span></div>`;
  }
  if (failed > 0) html += `<div class="pm-bubble bad ring-1 ring-slate-200 dark:ring-slate-700"><span class="pm-dot"></span><span class="k">ошибки</span><span class="v">${failed}</span></div>`;
  for (const p of PM_POOLS) {
    const pool = d.pools[p.key] || {};
    html += `<div class="pm-bubble ring-1 ring-slate-200 dark:ring-slate-700"><span class="k">${p.title}</span><span class="v">${pmOccupied(pool).length}/${pool.workers || 0}</span></div>`;
  }
  // Агрегат клиентской обработки (статус-хартбит ActivityReporter): серверные
  // пулы пусты by design (ai_on_clients), реальная занятость — у клиентов.
  const ca = d.client_activity || null;
  if (ca && (ca.clients || []).length) {
    const clients = ca.clients;
    const onlineN = clients.filter(c => !c.offline).length;
    let busyN = 0, doneN = 0;
    for (const c of clients) {
      const s = ((c.payload || {}).split) || {};
      busyN += ((s.running || []).length);
      doneN += (s.completed_today || 0);
    }
    html += `<div class="pm-bubble ${onlineN ? '' : 'bad'} ring-1 ring-slate-200 dark:ring-slate-700"><span class="k">Split на клиентах</span><span class="v">${onlineN} онлайн · ${busyN} в работе · ${doneN} сегодня</span></div>`;
  }
  el.innerHTML = html;
}

function pmTaskCard(task, poolKey, selKey) {
  const sel = selKey ? ' sel' : '';
  // Превью очереди нельзя нажать (нет слота, нет лога): не отправляем data-pm-open, курсор по умолчанию
  const queued = String(task._seat).startsWith('q');
  const open = queued ? '' : ` data-pm-open="${poolKey}:${task._seat}"`;
  const style = queued ? ' style="cursor:default"' : '';
  if (task.kind === 'skill') {
    const x = PM_XFER[task.xfer];
    const xferHtml = x
      ? (x.label
        ? `<div class="pm-xfer pm-xfer-${task.xfer}">${esc(x.label)}</div>`
        : `<div class="pm-xfer pm-xfer-${task.xfer}">${x.from} <span class="arrow">→</span> ${x.to}</div>`)
      : '';
    const stateTxt = queued ? 'в очереди' : 'в работе';
    const ownerTxt = task._owner
      ? ` · владелец <b>${esc(task._owner)}</b>`
      : ' · владелец <b>—</b>';
    return `<div class="pm-card${sel}"${open}${style}>
      <div class="nm font-mono">${esc(task.skill_name)}</div>
      ${xferHtml}
      <div class="inf"><span class="${queued ? 'pm-badge' : 'pm-badge pm-badge-run'}">${stateTxt}</span> · исполнитель: сервер (SkillEditAgent)${ownerTxt}</div>
      <div class="inf">${task.candidates != null ? `cand <b>${esc(task.candidates)}</b> · ` : ''}${task.weightscore != null ? `ws <b>${esc(task.weightscore)}</b> · ` : ''}${task._age != null ? pmAgeText(task._age) : 'в очереди'}</div>
    </div>`;
  }
  if (task.kind === 'atom_batch') {
    const ids = task.atom_ids || [];
    const preview = ids.slice(0, 4).map(a => `<code class="font-mono" style="font-size:10px;color:var(--ui-teal-700)">${esc(a)}</code>`).join(' ');
    return `<div class="pm-card${sel}"${open}${style}>
      <div class="nm">В партии ${ids.length} атомов</div>
      <div class="inf">${task._age != null ? pmAgeText(task._age) : 'в очереди'}</div>
      <div class="mt-1 flex flex-wrap gap-1">${preview}${ids.length > 4 ? `<span class="inf">+${ids.length - 4}</span>` : ''}</div>
    </div>`;
  }
  if (task.kind === 'generate') {
    const preview = task.instruction || '';
    return `<div class="pm-card${sel}"${open}${style}>
      <div class="nm font-mono">${esc(task.user_id || task.job_id || '?')}</div>
      <div class="inf">${preview ? esc(preview) + ' · ' : ''}${task._age != null ? pmAgeText(task._age) : 'в очереди'}</div>
    </div>`;
  }
  // traj (у разбивающего агента нет имени задачи, есть только id траектории)
  return `<div class="pm-card${sel}"${open}${style}>
    <div class="nm font-mono">${esc(task.traj_id || '?')}</div>
    <div class="inf">${esc(task.watch_dir || '')}${task._age != null ? ' · ' + pmAgeText(task._age) : ' · в очереди'}</div>
  </div>`;
}

// ═════════ Клиентские задачи в основных лентах (ai_on_clients) ═════════
// Серверные пулы могут быть пусты by design — реальная работа идёт на
// клиентах. Задачи клиентов рендерятся в основных лентах «В работе» /
// «в очереди» с атрибутикой клиента; клик по карточке открывает нижний
// drawer (выбор ключуется job_id, а не индексом слота — индексы плывут при
// завершении задач). Журналов клиентских задач на сервере нет (хартбит несёт
// только счётчики и id) — drawer показывает атрибуты и явную заметку,
// никаких fallback'ов. Источники: client_edit_jobs / client_cluster_jobs
// (серверные очереди edit_jobs.db / cluster_jobs.db) и client_activity
// (статус-хартбиты ActivityReporter — для split).
const PM_CLIENT_STATE_RU = { pending: 'ждёт клиента', leased: 'в работе', completed: 'готово', failed: 'ошибка', expired: 'истёк', stale: 'устарел' };
const PM_CLIENT_MAX_PENDING = 8;

function pmClientSel(attr) {
  return pmSelected && pmSelected.cjob === attr ? ' sel' : '';
}

function pmClientJobCard(j, kind) {
  const attr = `${kind}:${j.job_id || ''}`;
  const badge = `<span class="${j.state === 'leased' ? 'pm-badge pm-badge-run' : 'pm-badge'}">${esc(PM_CLIENT_STATE_RU[j.state] || j.state || '')}</span>`;
  const title = kind === 'edit'
    ? `<span class="font-mono">${esc(j.skill_name || j.job_id || '—')}</span>`
    : `${j.atoms_count != null ? esc(j.atoms_count) + ' атом(ов)' : 'атомы'}`;
  const attrs = [];
  if (j.client) attrs.push(`клиент <b>${esc(j.client)}</b>`);
  if (j.owner) attrs.push(`владелец <b>${esc(j.owner)}</b>`);
  if (j.attempts) attrs.push(`попытка ${esc(j.attempts)}`);
  const extra = [];
  if (kind === 'edit' && j.branch) extra.push(`ветка <span class="font-mono">${esc(j.branch)}</span>`);
  if (kind === 'cluster') {
    const ts = (j.trajs || []).slice(0, 2).join(', ');
    if (ts) extra.push(`<span class="font-mono">${esc(ts)}</span>`);
  }
  if (j.error) extra.push(esc(j.error));
  return `<div class="pm-card${pmClientSel(attr)}" data-pm-cjob="${esc(attr)}">
    <div class="nm">${title}</div>
    <div class="inf">${badge}${attrs.length ? ' · ' + attrs.join(' · ') : ''}</div>
    ${extra.length ? `<div class="inf">${extra.join(' · ')}</div>` : ''}
  </div>`;
}

function pmClientSplitEntries(d) {
  // Запущенные split-задачи всех онлайн-клиентов (flatten хартбитов).
  // У офлайн-клиентов список running устарел (хартбит остановлен) — не
  // показываем; офлайн учтён в сводной строке.
  const ca = d.client_activity || null;
  const clients = (ca && ca.clients) || [];
  const nowTs = (ca && ca.generated_at) || (Date.now() / 1000);
  const out = [];
  for (const c of clients) {
    if (c.offline) continue;
    const s = ((c.payload || {}).split) || {};
    for (const r of (s.running || [])) out.push({ c, r, nowTs });
  }
  return out;
}

function pmClientSplitCard(e) {
  const cid = e.c.client_id || e.c.client || '';
  const cname = e.c.client || e.c.client_id || '?';
  const attr = `split:${cid}:${e.r.job_id || ''}`;
  const age = e.r.started_ts != null ? pmAgeText(Math.max(0, e.nowTs - e.r.started_ts)) : '';
  return `<div class="pm-card${pmClientSel(attr)}" data-pm-cjob="${esc(attr)}">
    <div class="nm font-mono">${esc(e.r.label || e.r.job_id || '?')}</div>
    <div class="inf"><span class="pm-badge pm-badge-run">в работе</span> · клиент <b>${esc(cname)}</b></div>
    <div class="inf">${age ? age + ' · ' : ''}<span class="font-mono">${esc(e.r.job_id || '')}</span></div>
  </div>`;
}

function pmClientLaneData(kind, d) {
  // Клиентская часть колонки: карточки для основных лент «В работе» /
  // «в очереди» + компактная сводная строка под футером.
  const empty = { active: '', activeN: 0, queue: '', queueN: 0, summary: '' };
  if (kind === 'split') {
    const ca = d.client_activity || null;
    const clients = (ca && ca.clients) || [];
    if (!clients.length) {
      return { ...empty, summary: 'Split на клиентах: нет данных — клиенты не отчитываются (демон xskill connect шлёт хартбит раз в 10 с)' };
    }
    const entries = pmClientSplitEntries(d);
    let online = 0, offline = 0, queued = 0, done = 0, atoms = 0;
    for (const c of clients) {
      if (c.offline) { offline++; continue; }
      online++;
      const s = ((c.payload || {}).split) || {};
      queued += (s.queued || 0);
      done += (s.completed_today || 0);
      atoms += (s.atoms_today || 0);
    }
    const summary = `На клиентах: ${online} онлайн${offline ? ` · ${offline} офлайн` : ''}`
      + ` · ${entries.length} в работе · ${queued} в очереди · сегодня ${done} трасс / ${atoms} атомов`;
    return { active: entries.map(pmClientSplitCard).join(''), activeN: entries.length, queue: '', queueN: 0, summary };
  }
  const src = kind === 'edit' ? (d.client_edit_jobs || null) : (d.client_cluster_jobs || null);
  if (!src) return empty;
  const activeList = src.active || [];
  const leased = activeList.filter(j => j.state === 'leased');
  const pending = activeList.filter(j => j.state === 'pending');
  const recent = src.recent || [];
  const completed = recent.filter(j => j.state === 'completed').length;
  const failed = recent.filter(j => j.state === 'failed').length;
  const cap = list => list.slice(0, PM_CLIENT_MAX_PENDING).map(j => pmClientJobCard(j, kind)).join('');
  const more = n => (n > PM_CLIENT_MAX_PENDING
    ? `<div class="text-[10.5px] text-slate-400">… и ещё ${n - PM_CLIENT_MAX_PENDING} ждут клиента</div>`
    : '');
  const summary = `На клиентах: в работе ${leased.length} · ждут ${pending.length}`
    + ` · сегодня готово ${completed} · ошибок ${failed}`;
  return {
    active: cap(leased), activeN: leased.length,
    queue: cap(pending) + more(pending.length), queueN: pending.length,
    summary,
  };
}

function pmFindClientJob(attr) {
  // Поиск задачи по ключу карточки для drawer'а: "edit:<job_id>" /
  // "cluster:<job_id>" / "split:<client_id>:<job_id>".
  const d = pmState;
  if (!d) return null;
  const parts = String(attr).split(':');
  const kind = parts[0];
  if (kind === 'edit' || kind === 'cluster') {
    const src = (kind === 'edit' ? d.client_edit_jobs : d.client_cluster_jobs) || {};
    const id = parts.slice(1).join(':');
    const all = [...(src.active || []), ...(src.recent || [])];
    const j = all.find(x => x && String(x.job_id || '') === id);
    return j ? { kind, j } : null;
  }
  if (kind === 'split') {
    const ca = d.client_activity || {};
    const cid = parts[1] || '';
    const jid = parts.slice(2).join(':');
    const c = (ca.clients || []).find(x => x && String(x.client_id || '') === cid);
    if (!c) return null;
    const s = ((c.payload || {}).split) || {};
    const r = (s.running || []).find(x => x && String(x.job_id || '') === jid);
    if (!r) return null;
    const nowTs = ca.generated_at || (Date.now() / 1000);
    return { kind, j: r, clientName: c.client || c.client_id || '?',
             age: r.started_ts != null ? pmAgeText(Math.max(0, nowTs - r.started_ts)) : '' };
  }
  return null;
}

function pmRenderClientJobDrawer(dr) {
  const found = pmFindClientJob(pmSelected.cjob);
  if (!found) {
    pmStopLog();
    dr.className = 'pm-drawer empty ring-1 ring-slate-200 dark:ring-slate-700';
    dr.innerHTML = 'Клиентская задача завершена или уже не в снапшоте <button type="button" class="pm-btn ghost" data-pm-close>Закрыть</button>';
    pmSelected = null;
    return;
  }
  const { kind, j } = found;
  const poolTitle = kind === 'edit' ? 'SkillEditAgent' : kind === 'cluster' ? 'Cluster' : 'Split';
  const running = kind === 'split' || j.state === 'leased';
  let name, stateTxt;
  if (kind === 'split') {
    name = j.label || j.job_id || '?';
    stateTxt = 'в работе';
  } else {
    name = kind === 'edit' ? (j.skill_name || j.job_id || '?')
      : (j.atoms_count != null ? j.atoms_count + ' атом(ов)' : 'атомы');
    stateTxt = PM_CLIENT_STATE_RU[j.state] || j.state || '';
  }
  const attrs = [];
  const clientName = found.clientName || j.client;
  if (clientName) attrs.push(`клиент <b>${esc(clientName)}</b>`);
  if (j.owner) attrs.push(`владелец <b>${esc(j.owner)}</b>`);
  if (j.attempts) attrs.push(`попытка <b>${esc(j.attempts)}</b>`);
  if (found.age) attrs.push(`в работе ${esc(found.age)}`);
  if (j.branch) attrs.push(`ветка <span class="font-mono">${esc(j.branch)}</span>`);
  const nowTs = Date.now() / 1000;
  if (j.updated_at) attrs.push(`обновлена ${esc(pmAgeText(Math.max(0, nowTs - j.updated_at)))} назад`);
  if (j.created_at) attrs.push(`создана ${esc(pmAgeText(Math.max(0, nowTs - j.created_at)))} назад`);
  const paneInner = (j.error ? `<div class="err">${esc(j.error)}</div>` : '')
    + '<div class="dim">Задача выполняется на клиенте: её журнал остаётся на машине клиента и на сервер не передаётся — здесь показаны атрибуты очереди.</div>';
  dr.className = 'pm-drawer ring-1 ring-slate-200 dark:ring-slate-700';
  dr.innerHTML = `<div class="flex items-start justify-between gap-2"><div class="min-w-0">
    <h2 class="font-mono text-sm font-semibold break-all">${esc(name)}</h2>
    <div class="text-[11px] text-slate-400 mt-0.5">${esc(poolTitle)} · <span class="${running ? 'pm-badge pm-badge-run' : 'pm-badge'}">${esc(stateTxt)}</span></div>
    ${attrs.length ? `<div class="text-[11px] text-slate-500 dark:text-slate-400 mt-1">${attrs.join(' · ')}</div>` : ''}
  </div>
  <button type="button" class="pm-btn ghost shrink-0" data-pm-close>Закрыть</button></div>
  <div class="pm-log" style="min-height:60px">${paneInner}</div>`;
}

function pmRenderStages() {
  const wrap = document.getElementById('pm-stages');
  const d = pmState;
  if (!d || !d.pools) {
    wrap.innerHTML = `<div class="pm-stage ring-1 ring-slate-200 dark:ring-slate-700" style="align-items:center;justify-content:center;min-height:160px">
      <span class="text-slate-400 text-xs">${esc((d && d.message) || 'agent-worker не запущен')}</span></div>`;
    return;
  }
  const ejAll = d.client_edit_jobs || {};
  const ownerBySkill = {};
  [...(ejAll.active || []), ...(ejAll.recent || [])].forEach(j => {
    if (j && j.skill_name && j.owner && !(j.skill_name in ownerBySkill)) ownerBySkill[j.skill_name] = j.owner;
  });
  wrap.innerHTML = PM_POOLS.map(def => {
    const pool = d.pools[def.key] || {};
    const seats = pool.seats || [];
    const queue = pool.queue || [];
    const chips = [];
    const admin = typeof IDENT !== 'undefined' && IDENT && IDENT.role === 'admin' && !def.shared;
    const seatOn = pmChipEdit && pmChipEdit.pool === def.key && pmChipEdit.field === 'workers' ? ' on' : '';
    const seatChip = admin
      ? `<button type="button" class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-950${seatOn}" data-pm-pool="${def.key}" data-pm-field="workers" title="Кликните, чтобы изменить число слотов">Слотов ${pool.workers ?? '—'}</button>`
      : `<span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300" title="${def.shared ? 'общие слоты со SkillEdit' : 'pools.' + def.key + '.workers'}">Слотов ${pool.workers ?? '—'}</span>`;
    chips.push(seatChip);
    if (def.shared) {
      chips.push(`<span class="text-[10px] px-1.5 py-0.5 rounded bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300" title="Когда есть ожидающий Generate, слот LLM сначала ему">приоритет LLM</span>`);
    } else if (def.weight && pool.llm_weight != null) {
      const weightOn = pmChipEdit && pmChipEdit.pool === def.key && pmChipEdit.field === 'llm_weight' ? ' on' : '';
      const weightChip = admin
        ? `<button type="button" class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-950${weightOn}" data-pm-pool="${def.key}" data-pm-field="llm_weight" title="Кликните, чтобы изменить соотношение квот">Доля квоты ${esc(pool.llm_weight)}</button>`
        : `<span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300" title="pools.${def.key}.llm_weight">Доля квоты ${esc(pool.llm_weight)}</span>`;
      chips.push(weightChip);
    }
    if (def.batch && pool.batch_size != null) chips.push(`<span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300" title="pools.${def.key}.batch_size (пока только чтение)">Партия ${esc(pool.batch_size)}</span>`);
    const seatHtml = seats.map((seat, i) => {
      if (!seat) return `<button type="button" class="pm-seat" title="Слот ${i + 1} · свободен"></button>`;
      const task = { ...(seat.task || {}), _seat: i, _age: pmSeatAge(seat) };
      const sel = pmSelected && pmSelected.pool === def.key && pmSelected.seat === i;
      const color = pmSeatColor(task._age);
      return `<button type="button" class="pm-seat busy${sel ? ' sel' : ''}" data-pm-open="${def.key}:${i}"
        title="Слот ${i + 1} · в работе ${pmAgeText(task._age)}" style="background:${color};border-color:${color}"></button>`;
    }).join('');
    const activeCards = seats.map((seat, i) => seat && { ...(seat.task || {}), _seat: i, _age: pmSeatAge(seat), _owner: ownerBySkill[(seat.task || {}).skill_name] })
      .filter(Boolean).map(t => pmTaskCard(t, def.key,
        pmSelected && pmSelected.pool === def.key && pmSelected.seat === t._seat)).join('');
    const queueCards = queue.map((t, i) => pmTaskCard({ ...t, _seat: 'q' + i, _age: null, _owner: ownerBySkill[(t || {}).skill_name] }, def.key, false)).join('');
    const cd = pmClientLaneData(def.key, d);
    const qlabel = def.key === 'cluster'
      ? `без кластера ${d.pending_atoms || 0} · в очереди ${pool.queued || queue.length}`
      : `в очереди ${pool.queued || queue.length}`;
    return `<section class="pm-stage ring-1 ring-slate-200 dark:ring-slate-700">
      <div class="flex items-baseline justify-between gap-1.5">
        <div><div class="font-semibold text-[13px]">${def.title}</div>
        <div class="text-[10.5px] text-slate-400">${def.subtitle}</div></div>
        <div class="flex flex-wrap gap-1 justify-end">${chips.join('')}</div>
      </div>
      <div class="pm-seats">${seatHtml}</div>
      <div class="text-[10.5px] text-slate-400 font-medium">В работе ${pmOccupied(pool).length}${cd.activeN ? ` · на клиентах ${cd.activeN}` : ''}</div>
      <div class="pm-lane">${(activeCards + cd.active) || '<div class="text-[11px] text-slate-400">—</div>'}</div>
      <div class="text-[10.5px] text-slate-400 font-medium">${qlabel}${cd.queueN ? ` · ждут клиента ${cd.queueN}` : ''}</div>
      <div class="pm-lane">${(queueCards + cd.queue) || '<div class="text-[11px] text-slate-400">—</div>'}</div>
      <div class="pm-foot"><span>Готово ${pool.completed || 0}</span><span>Ошибок ${pool.failed || 0}</span></div>
      ${cd.summary ? `<div class="mt-2 pt-2 border-t border-slate-100 dark:border-slate-800 text-[10.5px] text-slate-400">${cd.summary}</div>` : ''}
    </section>`;
  }).join('');
}

function pmSelectedSeat() {
  if (!pmSelected || !pmState || !pmState.pools) return null;
  const pool = (pmState.pools[pmSelected.pool] || {});
  return (pool.seats || [])[pmSelected.seat] || null;
}

// Прижат ли лог-блок к низу: за новыми строками следим только прижатием; после прокрутки пользователя вверх опрос не отбирает позицию
function pmLogNearBottom(el, pad) {
  if (!el) return true;
  pad = pad == null ? 48 : pad;
  return el.scrollHeight - el.scrollTop - el.clientHeight <= pad;
}

function pmRenderDrawer() {
  const dr = document.getElementById('pm-drawer');
  if (pmSelected && pmSelected.cjob) { pmRenderClientJobDrawer(dr); return; }
  const seat = pmSelectedSeat();
  if (!pmSelected || !seat) {
    pmStopLog();
    dr.className = 'pm-drawer empty ring-1 ring-slate-200 dark:ring-slate-700';
    dr.innerHTML = pmSelected
      ? 'Задача в этом слоте завершена <button type="button" class="pm-btn ghost" data-pm-close>Закрыть</button>'
      : 'Кликните по задаче в работе, чтобы увидеть живой журнал';
    if (pmSelected) pmSelected = null;
    return;
  }
  const task = seat.task || {};
  const age = pmAgeText(pmSeatAge(seat));
  const def = PM_POOLS.find(p => p.key === pmSelected.pool);
  // Ящик перерисовывается вместе с live-опросом: содержимое лога и позиция прокрутки той же задачи должны сохраняться, иначе каждые 3s будет вспышка/прыжок вниз
  const hasStream = task.kind === 'skill' || task.kind === 'traj' || task.kind === 'generate';
  const existingEl = (hasStream && pmLogKey) ? document.getElementById('pm-log') : null;
  const existingLog = existingEl ? existingEl.innerHTML : '';
  const stickBottom = pmLogNearBottom(existingEl);
  const savedScroll = existingEl ? existingEl.scrollTop : 0;
  const logPane = `<div class="pm-log" id="pm-log">${existingLog || '<div class="dim">Загрузка журнала…</div>'}</div>`;
  let head = '', logHtml = '';
  if (task.kind === 'skill') {
    const x = PM_XFER[task.xfer];
    const xferHead = x
      ? (x.label
        ? `<span class="pm-xfer pm-xfer-${task.xfer}" style="margin-top:0">${esc(x.label)}</span>`
        : `<span class="pm-xfer pm-xfer-${task.xfer}" style="margin-top:0">${x.from} <span class="arrow">→</span> ${x.to}</span>`)
      : '';
    head = `<h2 class="font-mono text-sm font-semibold break-all">${esc(task.skill_name)}</h2>
      <div class="text-[11px] text-slate-400 mt-0.5">${def.title} · слот ${pmSelected.seat + 1} · в работе ${age}</div>
      ${x ? `<div class="flex items-center gap-2 flex-wrap mt-1">${xferHead}<span class="text-xs text-slate-500 dark:text-slate-400">${x.tip}</span>
      <span class="text-[11px] text-slate-400">${task.candidates != null ? `cand ${esc(task.candidates)} · ` : ''}${task.weightscore != null ? `ws ${esc(task.weightscore)}` : ''}</span></div>` : ''}`;
    logHtml = logPane;
  } else if (task.kind === 'traj') {
    head = `<h2 class="font-mono text-sm font-semibold break-all">${esc(task.traj_id || '?')}</h2>
      <div class="text-[11px] text-slate-400 mt-0.5">${def.title} · ${esc(task.watch_dir || '')} · слот ${pmSelected.seat + 1} · в работе ${age}</div>`;
    logHtml = logPane;
  } else if (task.kind === 'generate') {
    head = `<h2 class="font-mono text-sm font-semibold break-all">${esc(task.user_id || task.job_id || '?')}</h2>
      <div class="text-[11px] text-slate-400 mt-0.5">${def.title} · слот ${pmSelected.seat + 1} · в работе ${age}</div>
      <div class="text-xs text-slate-600 dark:text-slate-300 mt-1">${esc(task.instruction || '')}</div>`;
    logHtml = logPane;
  } else {  // atom_batch: у батча Cluster нет отдельного лога — показываем список атомов этой партии (семантика концепт-макета)
    const ids = (task.atom_ids || []).map(a => `<code class="font-mono text-[11px] text-teal-700 dark:text-teal-300">${esc(a)}</code>`).join(' · ');
    head = `<h2 class="text-sm font-semibold">В партии ${(task.atom_ids || []).length} атомов</h2>
      <div class="text-[11px] text-slate-400 mt-0.5">${def.title} · слот ${pmSelected.seat + 1} · в работе ${age}</div>
      <div class="flex flex-wrap gap-1.5 mt-1">${ids || '<span class="text-[11px] text-slate-400">—</span>'}</div>`;
    logHtml = '<div class="pm-log" style="min-height:60px"><div class="dim">У партий Cluster нет отдельного журнала (trace по раундам — у задач split/edit)</div></div>';
  }
  dr.className = 'pm-drawer ring-1 ring-slate-200 dark:ring-slate-700';
  dr.innerHTML = `<div class="flex items-start justify-between gap-2"><div class="min-w-0">${head}</div>
    <button type="button" class="pm-btn ghost shrink-0" data-pm-close>Закрыть</button></div>${logHtml}`;
  const newLog = document.getElementById('pm-log');
  if (newLog && existingLog) {
    newLog.scrollTop = stickBottom ? newLog.scrollHeight : savedScroll;
  }
  if (task.kind === 'skill' || task.kind === 'traj') pmStartLog(task.kind, task.kind === 'skill' ? task.skill_name : task.traj_id);
  else if (task.kind === 'generate') pmStartLog('generate', task.job_id);
  else pmStopLog();
}

function pmLogClassify(line) {
  if (/ERROR|失败|超时|Traceback|溢出|停滞/.test(line)) return 'err';
  if (/graduate|commit|split_done|clustered|完成|成功/.test(line)) return 'okl';
  if (/→|Candidates|staging|Jam|baby|main|TURN|ROUND/.test(line)) return 'hl';
  return '';
}
async function pmPollLog() {
  if (!pmLogKey) return;
  const { kind, name } = pmLogKey;
  try {
    const r = await j('api/v1/dashboard/pipeline/log?kind=' + encodeURIComponent(kind)
      + '&name=' + encodeURIComponent(name) + '&tail=300');
    const log = document.getElementById('pm-log');
    if (!log) return;
    if (!r.exists) { log.innerHTML = `<div class="dim">${esc(r.message || 'Для этой задачи нет журнала')}</div>`; return; }
    const stickBottom = pmLogNearBottom(log);
    log.innerHTML = (r.lines || []).map(l => {
      const cls = pmLogClassify(l);
      return cls ? `<div class="${cls}">${esc(l)}</div>` : `<div>${esc(l)}</div>`;
    }).join('') || '<div class="dim">(журнал пуст)</div>';
    if (r.truncated) log.insertAdjacentHTML('afterbegin', '<div class="dim">… (показан только хвост журнала)</div>');
    if (stickBottom) log.scrollTop = log.scrollHeight;
  } catch (e) {
    const log = document.getElementById('pm-log');
    if (log) log.innerHTML = `<div class="err">Ошибка чтения журнала: ${esc(e.message)}</div>`;
  }
}
function pmStartLog(kind, name) {
  // pmLogKey — это {kind,name}, со строковым ключом сравнивать через === нельзя (иначе при каждой перерисовке ящика опрос перезапускается и принудительно прижимает вниз)
  if (pmLogKey && pmLogKey.kind === kind && pmLogKey.name === name) return;
  pmStopLog();
  pmLogKey = { kind, name };
  pmPollLog();
  pmLogTimer = setInterval(pmPollLog, PM_LOG_MS);
}
function pmStopLog() {
  pmLogKey = null;
  if (pmLogTimer) { clearInterval(pmLogTimer); pmLogTimer = null; }
}

const PM_CHIP_COPY = {
  workers: {
    title: 'Слоты',
    hint: {
      split: 'Сколько траекторий разбиваются одновременно. Когда всё занято, новые траектории ждут. Применяется на следующем проходе, без перезапуска.',
      cluster: 'Сколько партий атомов обрабатываются одновременно. Когда всё занято, новые партии ждут. Применяется на следующем проходе, без перезапуска.',
      edit: 'SkillEdit и Generate используют эти слоты совместно. Когда всё занято, новые задачи ждут. Применяется на следующем проходе, без перезапуска.',
    },
  },
  llm_weight: {
    title: 'Соотношение квот',
    hint: {
      split: 'Разбиение, кластеризация и редактирование делят общий лимит параллельных запросов к LLM. Чем больше число, тем раньше получает свободный слот. Ожидающий Generate всё равно обслуживается первым.',
      cluster: 'Разбиение, кластеризация и редактирование делят общий лимит параллельных запросов к LLM. Чем больше число, тем раньше получает свободный слот. Ожидающий Generate всё равно обслуживается первым.',
      edit: 'Разбиение, кластеризация и редактирование делят общий лимит параллельных запросов к LLM. Чем больше число, тем раньше получает свободный слот. Ожидающий Generate всё равно обслуживается первым.',
    },
  },
};
let pmChipEdit = null;  // {pool, field, saving}

function pmChipPopEl() { return document.getElementById('pm-chip-pop'); }
function pmChipInput() { return document.getElementById('pm-chip-pop-n'); }

function pmChipReadValue() {
  const raw = String((pmChipInput() || {}).value || '').trim();
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 1) return null;
  return n;
}

function pmChipSetError(msg) {
  const el = document.getElementById('pm-chip-pop-err');
  if (el) el.textContent = msg || '';
}

function pmPlaceChipPop() {
  const pop = pmChipPopEl();
  if (!pop || pop.hidden || !pmChipEdit) return;
  const chip = document.querySelector(
    '[data-pm-pool="' + pmChipEdit.pool + '"][data-pm-field="' + pmChipEdit.field + '"]');
  if (!chip) return;
  const r = chip.getBoundingClientRect();
  const w = pop.offsetWidth || 248;
  const h = pop.offsetHeight || 160;
  let left = r.right - w;
  if (left < 12) left = 12;
  if (left + w > window.innerWidth - 12) left = Math.max(12, window.innerWidth - w - 12);
  let top = r.bottom + 8;
  if (top + h > window.innerHeight - 12) top = Math.max(12, r.top - h - 8);
  pop.style.left = left + 'px';
  pop.style.top = top + 'px';
}

function pmCloseChipPop() {
  if (pmChipEdit && pmChipEdit.saving) return;
  pmChipEdit = null;
  const pop = pmChipPopEl();
  if (pop) pop.hidden = true;
  const chipOn = document.querySelector('[data-pm-field].on');
  if (chipOn) chipOn.classList.remove('on');
}

function pmOpenChipPop(pool, field) {
  if (!IDENT || IDENT.role !== 'admin') return;
  if (pool === 'generate') return;
  const pop = pmChipPopEl();
  const input = pmChipInput();
  if (!pop || !input) return;
  if (pmChipEdit && pmChipEdit.pool === pool && pmChipEdit.field === field && !pop.hidden) {
    pmCloseChipPop();
    return;
  }
  const live = (pmState && pmState.pools && pmState.pools[pool]) || {};
  const current = field === 'workers' ? live.workers : live.llm_weight;
  const copy = PM_CHIP_COPY[field] || PM_CHIP_COPY.workers;
  pmChipEdit = { pool, field, saving: false };
  document.getElementById('pm-chip-pop-title').textContent = copy.title;
  document.getElementById('pm-chip-pop-hint').textContent =
    (copy.hint && copy.hint[pool]) || '';
  pmChipSetError('');
  const saveBtn = pop.querySelector('[data-pm-chip-save]');
  if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = 'Сохранить'; }
  input.disabled = false;
  input.value = current == null ? '' : String(current);
  pop.hidden = false;
  pmRenderStages();
  pmPlaceChipPop();
  requestAnimationFrame(() => { input.focus(); input.select(); pmPlaceChipPop(); });
}

function pmChipNudge(delta) {
  if (!pmChipEdit || pmChipEdit.saving) return;
  const input = pmChipInput();
  const cur = pmChipReadValue() || 1;
  input.value = String(Math.max(1, cur + delta));
  pmChipSetError('');
}

async function pmSaveChipPop() {
  if (!pmChipEdit || pmChipEdit.saving) return;
  const n = pmChipReadValue();
  if (n == null) {
    pmChipSetError('Укажите целое число больше 0');
    const input = pmChipInput();
    if (input) input.focus();
    return;
  }
  const { pool, field } = pmChipEdit;
  const live = (pmState && pmState.pools && pmState.pools[pool]) || {};
  const current = field === 'workers' ? live.workers : live.llm_weight;
  if (n === Number(current)) { pmCloseChipPop(); pmRenderStages(); return; }
  pmChipEdit.saving = true;
  pmChipSetError('');
  const pop = pmChipPopEl();
  const input = pmChipInput();
  const saveBtn = pop && pop.querySelector('[data-pm-chip-save]');
  if (input) input.disabled = true;
  pop.querySelectorAll('button').forEach(b => { b.disabled = true; });
  if (saveBtn) saveBtn.textContent = 'Сохранение…';
  try {
    const r = await fetch('api/v1/dashboard/admin/pipeline/pools', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pool, [field]: n }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      const detail = body.detail;
      throw new Error(typeof detail === 'string' ? detail : (r.status + ''));
    }
    pmChipEdit.saving = false;
    pmCloseChipPop();
    await pmFetchLive();
  } catch (err) {
    pmChipEdit.saving = false;
    if (input) input.disabled = false;
    pop.querySelectorAll('button').forEach(b => { b.disabled = false; });
    if (saveBtn) saveBtn.textContent = 'Сохранить';
    pmChipSetError('Не удалось сохранить: ' + (err && err.message ? err.message : err));
  }
}

async function pmFetchLive() {
  try {
    pmState = await j('api/v1/dashboard/pipeline/live');  // Не через jc: каждый раунд нужны свежие данные
    pmFetchAt = Date.now();
  } catch (e) {
    pmState = { running: false, message: 'Не удалось прочитать статус конвейера: ' + e.message };
  }
  pmRenderBubbles();
  if (pmChipEdit) {
    pmPlaceChipPop();
    return;
  }
  pmRenderStages();
  pmRenderDrawer();
  pmPlaceChipPop();
}
function pmSetActive(on) {
  if (on) {
    if (pmPollTimer) return;
    pmFetchLive();
    pmPollTimer = setInterval(pmFetchLive, PM_POLL_MS);
  } else {
    if (pmPollTimer) { clearInterval(pmPollTimer); pmPollTimer = null; }
    pmStopLog();
    pmCloseChipPop();
  }
}
// Выбор слота/задачи кликом + закрытие ящика (делегирование событий — при перерисовке не теряется)
document.addEventListener('click', e => {
  if (e.target.closest('[data-pm-chip-save]')) {
    e.preventDefault();
    pmSaveChipPop();
    return;
  }
  if (e.target.closest('[data-pm-chip-cancel]')) {
    e.preventDefault();
    if (pmChipEdit) pmChipEdit.saving = false;
    pmCloseChipPop();
    pmRenderStages();
    return;
  }
  const step = e.target.closest('[data-pm-step]');
  if (step) {
    e.preventDefault();
    pmChipNudge(Number(step.dataset.pmStep) || 0);
    return;
  }
  if (e.target.closest('#pm-chip-pop')) return;
  const chip = e.target.closest('[data-pm-field]');
  if (chip) {
    e.preventDefault();
    e.stopPropagation();
    pmOpenChipPop(chip.dataset.pmPool, chip.dataset.pmField);
    return;
  }
  if (pmChipEdit && !pmChipEdit.saving) {
    pmCloseChipPop();
    pmRenderStages();
  }
  const cjob = e.target.closest('[data-pm-cjob]');
  if (cjob) {
    // Клиентская задача: выбор ключуется job_id (стабильнее индекса слота);
    // журнал у клиентских задач на сервере — в drawer'е только атрибуты.
    const attr = cjob.dataset.pmCjob;
    const same = pmSelected && pmSelected.cjob === attr;
    pmSelected = same ? null : { cjob: attr };
    pmStopLog();
    pmRenderStages();
    pmRenderDrawer();
    return;
  }
  const open = e.target.closest('[data-pm-open]');
  if (open) {
    const [pool, seat] = open.dataset.pmOpen.split(':');
    if (seat.startsWith('q')) return;   // Превью очереди нельзя нажать (нет лога/деталей)
    const key = { pool, seat: Number(seat) };
    const same = pmSelected && pmSelected.pool === key.pool && pmSelected.seat === key.seat;
    pmSelected = same ? null : key;
    pmStopLog();
    pmRenderStages();
    pmRenderDrawer();
    return;
  }
  if (e.target.closest('[data-pm-close]')) {
    pmSelected = null;
    pmStopLog();
    pmRenderStages();
    pmRenderDrawer();
  }
});
document.addEventListener('keydown', e => {
  if (!pmChipEdit) return;
  if (e.key === 'Escape') {
    if (pmChipEdit.saving) return;
    pmCloseChipPop();
    pmRenderStages();
  } else if (e.key === 'Enter' && e.target && e.target.id === 'pm-chip-pop-n') {
    e.preventDefault();
    pmSaveChipPop();
  }
});
window.addEventListener('resize', pmPlaceChipPop);

// ── SPA-lite роутинг (hash) ─────────────────────────────────────────
const NAMES = { overview: 'Обзор', skills: 'Библиотека навыков', pipeline: 'Конвейер', distillation: 'Режим дистилляции', traj: 'Траектории и атомы', users: 'Пользователи и профили', canary: 'Canary', download: 'Загрузка клиента', my: 'Моё', admin: 'Управление', settings: 'Настройки' };
function showPage(pg) {
  if (!document.getElementById('pg-' + pg)) pg = 'overview';
  document.querySelectorAll('.sec-page').forEach(s => s.classList.remove('on'));
  document.getElementById('pg-' + pg).classList.add('on');
  document.querySelectorAll('#nav .nav-link').forEach(n => {
    const on = n.dataset.pg === pg;
    n.classList.toggle('bg-teal-50', on);
    n.classList.toggle('dark:bg-teal-950', on);
    n.classList.toggle('text-teal-800', on);
    n.classList.toggle('dark:text-teal-300', on);
    n.classList.toggle('font-semibold', on);
    n.classList.toggle('text-slate-500', !on);
    n.classList.toggle('dark:text-slate-400', !on);
  });
  document.getElementById('pgname').textContent = NAMES[pg] || 'Обзор';
  window.scrollTo(0, 0);
  pmSetActive(pg === 'pipeline');   // Опрашиваем только на странице конвейера, ушли — остановились
}
function route() {
  const h = decodeURIComponent(location.hash.replace(/^#/, ''));
  const parts = h.split('/').filter(Boolean);
  if (parts[0] === 'traj' && parts[1]) {
    showPage('traj');
    openTraj(parts[1], parts[2]).catch(console.error);
    return;
  }
  if (parts[0] === 'skill' && parts[1]) {
    showPage('skills');
    openSkill(parts[1]).catch(console.error);
    return;
  }
  // #174: Только при «нет hash» обычный пользователь по умолчанию попадает в «Моё»; явный #overview / клик по обзору должен открываться — больше не перехватываем
  let pg = parts[0] || '';
  if (!pg) {
    pg = (IDENT && IDENT.role !== 'admin') ? 'my' : 'overview';
  }
  showPage(pg);
}
window.addEventListener('hashchange', route);

// ── Глобальное делегирование кликов ────────────────────────────────────────
document.addEventListener('click', async e => {
  const tp = e.target.closest('.trend-pt');
  if (tp && _curSkill) { drillTrendDay(_curSkill, tp.dataset.day, tp.dataset.side).catch(console.error); return; }
  const ajump = e.target.closest('.atom-jump');
  if (ajump && ajump.dataset.atom && ajump.dataset.atom.startsWith('atom_')) {
    const abody = ajump.dataset.atom.slice(5); const aidx = abody.lastIndexOf('_');
    if (aidx > 0) { location.hash = '#traj/' + abody.slice(0, aidx) + '/' + ajump.dataset.atom; }
    return;
  }
  const libStar = e.target.closest('.lib-star');
  if (libStar) {
    const name = libStar.dataset.skill;
    const act = libStar.dataset.act;
    if (!name || (act !== 'pin' && act !== 'clear')) return;
    try {
      await jpost('/api/v1/dashboard/my/prefs', { skill_name: name, action: act });
      await loadSkills();
      if (IDENT) loadMy().catch(console.error);
    } catch (err) { alert(err.message); }
    return;
  }
  const row = e.target.closest('[data-skill-row]');
  if (row) { _skillBackHash = null; location.hash = 'skill/' + encodeURIComponent(row.dataset.skillRow); return; }
  const sj = e.target.closest('.skill-jump');
  if (sj) { _skillBackHash = null; location.hash = 'skill/' + encodeURIComponent(sj.dataset.skill); return; }
  const aj = e.target.closest('[data-atom-jump]');
  if (aj) { location.hash = 'traj/' + aj.dataset.atomJump; return; }
  const step = e.target.closest('.atom-step');
  if (step && _curTraj) { openAtom(_curTraj, step.dataset.atom).catch(console.error); return; }
  const gn = e.target.closest('[data-gnode]');
  if (gn && _curSkill) {
    const side = gn.dataset.gside;
    if (side === 'staging' || side === 'main') {
      focusSkillRouting(side);
    }
    const pv = document.getElementById('skill-preview');
    if (pv) {
      pv.innerHTML = '<span class="text-slate-400 text-xs">Загрузка diff…</span>';
      try {
        const r = await j('api/v1/dashboard/skill/' + encodeURIComponent(_curSkill) + '/diff?sha=' + encodeURIComponent(gn.dataset.gnode));
        pv.innerHTML = renderDiff(r.diff);
      } catch (err) { pv.innerHTML = `<span class="text-rose-600 dark:text-rose-300 text-xs">${esc(err.message)}</span>`; }
      if (!(side === 'staging' || side === 'main')) {
        pv.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    }
    return;
  }
  const fl = e.target.closest('.skf');
  if (fl) {
    const r = await j('api/v1/dashboard/skill/' + encodeURIComponent(fl.dataset.skill) + '/file?path=' + encodeURIComponent(fl.dataset.path));
    const pv = document.getElementById('skill-preview');
    if (pv) pv.innerHTML = r.content != null
      ? `<pre class="text-[11.5px] whitespace-pre-wrap">${esc(r.content)}</pre>`
      : `<span class="text-rose-600 dark:text-rose-300 text-xs">${esc(r.error || 'error')}</span>`;
    return;
  }
  const dl = e.target.closest('.skd');
  if (dl) {
    const r = await j('api/v1/dashboard/skill/' + encodeURIComponent(dl.dataset.skill) + '/diff?sha=' + encodeURIComponent(dl.dataset.sha));
    const pv = document.getElementById('skill-preview');
    if (pv) pv.innerHTML = renderDiff(r.diff);
    return;
  }
  // «Перезапуск» по каждому case: реально прогоняем пробу с текущим описанием, результат подставляем обратно в кнопку
  const rb = e.target.closest('.trig-rerun');
  if (rb) {
    rb.disabled = true; rb.textContent = 'Запуск…';
    try {
      const resp = await fetch('api/v1/dashboard/skill/' + encodeURIComponent(rb.dataset.skill) + '/trigger/rerun',
        { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query: rb.dataset.query }) });
      const data = await resp.json();
      rb.classList.remove('ring-slate-200', 'dark:ring-slate-700', 'text-slate-600', 'dark:text-slate-300');
      if (data.error) {
        rb.textContent = 'Ошибка';
        rb.classList.add('ring-rose-200', 'dark:ring-rose-800', 'text-rose-600', 'dark:text-rose-300');
      } else if (data.did_trigger) {
        rb.textContent = 'Сработал';
        rb.classList.add('ring-emerald-200', 'dark:ring-emerald-800', 'text-emerald-700', 'dark:text-emerald-300');
      } else {
        rb.textContent = 'Не сработал';
        rb.classList.add('ring-slate-200', 'dark:ring-slate-700', 'text-slate-400');
      }
      rb.title = 'Приманки: ' + ((data.catalog || []).join(', ') || 'пусто');
    } catch (err) { rb.textContent = 'Ошибка'; }
    rb.disabled = false;
    return;
  }
  const scriptBtn = e.target.closest('[data-skill-scripting]');
  if (scriptBtn && !scriptBtn.disabled) {
    scriptBtn.disabled = true;
    scriptBtn.textContent = 'В очереди…';
    jpost('api/v1/dashboard/skill/' + encodeURIComponent(scriptBtn.dataset.skillScripting) + '/scripting', {})
      .then(() => { scriptBtn.textContent = 'Скриптование идёт'; })
      .catch(err => {
        scriptBtn.disabled = false;
        scriptBtn.textContent = 'Скриптование (экспериментально)';
        scriptBtn.title = String(err && err.message ? err.message : err);
      });
    return;
  }
  const pinTr = e.target.closest('#ustatus-body tr[data-uid]');
  if (pinTr) {
    _pinnedUid = (_pinnedUid === pinTr.dataset.uid) ? null : pinTr.dataset.uid;
    highlightUser(_pinnedUid);
    // P3: клик по строке заодно открывает детали профиля (scatter)
    openUserProfile(pinTr.dataset.uid).catch(console.error);
  }
});

// Поле ввода траектории
document.getElementById('traj-open').addEventListener('click', () => {
  const v = document.getElementById('traj-input').value.trim().replace(/\.md$/, '');
  if (v) location.hash = 'traj/' + encodeURIComponent(v);
});
document.getElementById('traj-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') document.getElementById('traj-open').click();
});

// ═════════════ P2: вход/роли + Моё/Админ/Настройки ═════════════
// IDENT обязан инициализироваться до первого route(): route() читает его, чтобы определить целевую страницу по умолчанию
// (обычный пользователь → Моё). Если поставить после route(), при старте сразу ReferenceError, и все последующие
// load* и initIdent оборвутся — выглядит как пустой скелет без входа, работает только страница конвейера.
let IDENT = null;   // {user, role} | null

// ── Старт: каждый эндпоинт грузится независимо, одиночный сбой не топит всю страницу ───────────────────
route();
for (const f of [loadOverview, loadRates, loadPipeline, loadDomain, loadCost,
  loadSkills, loadDirs, loadUsersStatus, loadTags, loadCanary]) {
  f().catch(e => console.error(e));
}

async function jpost(u, body, method) {
  const r = await fetch(_fix(u), { method: method || 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || (u + ' ' + r.status));
  return data;
}

function applyIdent() {
  const logged = !!IDENT, admin = logged && IDENT.role === 'admin';
  onDistillationIdentity(admin);
  document.querySelectorAll('.auth-user').forEach(e => e.classList.toggle('hidden', !logged));
  document.querySelectorAll('.auth-admin').forEach(e => e.classList.toggle('hidden', !admin));
  document.getElementById('who-anon').classList.toggle('hidden', logged);
  document.getElementById('who-user').classList.toggle('hidden', !logged);
  if (logged) {
    document.getElementById('who-name').textContent = IDENT.user;
    document.getElementById('who-role').textContent = IDENT.role;
  }
  document.getElementById('my-guard').classList.toggle('hidden', logged);
  document.getElementById('my-body').classList.toggle('hidden', !logged);
  document.getElementById('admin-guard').classList.toggle('hidden', admin);
  document.getElementById('admin-body').classList.toggle('hidden', !admin);
  document.getElementById('settings-guard').classList.toggle('hidden', admin);
  document.getElementById('settings-body').classList.toggle('hidden', !admin);
}

async function initIdent() {
  try { IDENT = await j('/api/v1/dashboard/me'); } catch { IDENT = null; }
  applyIdent();
  if (IDENT) { loadMy().catch(console.error); initEvents(); }
  if (IDENT && IDENT.role === 'admin') { loadAdmin().catch(console.error); loadSettings().catch(console.error); }
  // Если после входа целевого hash всё ещё нет, обычный пользователь по умолчанию попадает в «Моё» (явный #overview не отбираем)
  if (IDENT && IDENT.role !== 'admin') {
    const h = (location.hash || '').replace(/^#/, '');
    if (!h) location.hash = '#my';
  }
  loadSkills().catch(console.error);
}

// Модальное окно входа
const _lm = document.getElementById('login-modal');
document.getElementById('btn-login').addEventListener('click', () => { _lm.classList.remove('hidden'); document.getElementById('login-user').focus(); });
document.getElementById('login-cancel').addEventListener('click', () => _lm.classList.add('hidden'));
document.getElementById('login-submit').addEventListener('click', async () => {
  const user = document.getElementById('login-user').value.trim();
  const sec = document.getElementById('login-secret').value;
  const err = document.getElementById('login-err');
  err.textContent = '';
  try {
    IDENT = await jpost('/api/v1/dashboard/login', { user_name: user, secret: sec });
    _lm.classList.add('hidden');
    applyIdent();
    loadMy().catch(console.error);
    loadSkills().catch(console.error);
    initEvents();
    if (IDENT.role === 'admin') { loadAdmin().catch(console.error); loadSettings().catch(console.error); }
    else location.hash = '#my';
  } catch (e) { err.textContent = e.message; }
});
document.getElementById('login-secret').addEventListener('keydown', e => { if (e.key === 'Enter') document.getElementById('login-submit').click(); });
document.getElementById('btn-logout').addEventListener('click', async () => {
  await jpost('/api/v1/dashboard/logout').catch(() => {});
  IDENT = null; applyIdent(); location.hash = '#overview';
  loadSkills().catch(console.error);
});

// ── Моё ────────────────────────────────────────────────────────
const BUCKET_CHIP = {
  pinned: 'bg-violet-100 dark:bg-violet-900 text-violet-700 dark:text-violet-300',
  ranked: 'bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 ring-1 ring-teal-100 dark:ring-teal-900',
  recommended: 'bg-sky-100 dark:bg-sky-900 text-sky-700 dark:text-sky-300',
};
const TRAJ_PAGE = 5;
const RT_PAGE = 10;
const FEED_PAGE = 5;
let _rtRows = [];
let _rtPage = 0;
let _rtOpen = false;
let _contribOpen = true;
let _trajPage = 0;
let _contribTraj = null;
let _contribPayload = null; // {total, trajs, skill_meta}
let _contribPayloadOffset = null; // offset, соответствующий _contribPayload; при переключении внутри страницы запрос не повторяется
let _feedPages = []; // cached pages of events
let _feedPage = 0;
let _feedBefore = null;
let _feedExhausted = false;

function bucketLabel(s) {
  if (s.bucket !== 'pinned') return s.bucket;
  return s.pin_scope === 'global' ? 'pinned·глобальный' : (s.user_removable ? 'pinned·свой' : 'pinned·admin');
}
function mySourceBadge(s, withDetail) {
  const src = s.source || 'native';
  let b = `<span class="src-badge src-native">свой</span>`;
  if (src === 'skillhub') b = `<span class="src-badge src-hub">сторонний</span>`;
  else if (src === 'upload') b = `<span class="src-badge src-upload">загружено</span>`;
  if (src === 'native' && s.producer) {
    b += ` <span class="text-[10px] text-slate-500 dark:text-slate-400">Основной автор <b class="font-medium text-slate-700 dark:text-slate-200">${esc(s.producer)}</b></span>`;
    if (withDetail && s.producer_trajs != null) {
      const n = Number(s.producer_trajs) || 0;
      const mod10 = n % 10, mod100 = n % 100;
      const word = (mod10 === 1 && mod100 !== 11) ? 'траектория'
        : ((mod10 >= 2 && mod10 <= 4) && !(mod100 >= 12 && mod100 <= 14)) ? 'траектории'
        : 'траекторий';
      b += ` <span class="text-[10px] text-slate-500 dark:text-slate-400">· ${n} ${word}</span>`;
    }
  } else if (withDetail) {
    if (s.source_path) b += ` <span class="src-path">${esc(s.source_path)}</span>`;
  }
  return b;
}
function sparkline(vals, w, h) {
  vals = vals && vals.length ? vals : [0];
  w = w || 48; h = h || 18;
  const pad = 1;
  const min = Math.min(...vals), max = Math.max(...vals);
  const span = max - min || 1;
  const pts = vals.map((v, i) => {
    const x = pad + i * (w - 2 * pad) / Math.max(1, vals.length - 1);
    const y = h - pad - ((v - min) / span) * (h - 2 * pad);
    return x.toFixed(1) + ',' + y.toFixed(1);
  }).join(' ');
  const up = vals[vals.length - 1] >= vals[0];
  return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline fill="none" stroke="${up ? 'var(--ui-chart-node)' : 'var(--ui-rose-600)'}" stroke-width="1.5" points="${pts}"/></svg>`;
}

function contribRelationGraph(trajId, atoms) {
  if (!atoms.length) return { svg: '<span class="text-slate-400 text-xs">Нет атомов</span>', skills: [], H: 40, top: 18, rowH: 78, chipH: 68, atomN: 0, skillN: 0 };
  const skills = [];
  atoms.forEach(a => (a.destinations || []).forEach(d => {
    if (d.skill && !skills.includes(d.skill)) skills.push(d.skill);
  }));
  const rowH = 78, chipH = 68, top = 18;
  const H = Math.max(atoms.length, skills.length || 1) * rowH + 12;
  const ay = i => top + i * rowH + (Math.max(0, skills.length - atoms.length) * rowH) / 2;
  const sy = i => top + i * rowH + (Math.max(0, atoms.length - skills.length) * rowH) / 2;
  const midY = 8 + (H - 16) / 2;
  const W = 300;
  const edges = atoms.map((a, i) =>
    `<path d="M90 ${midY} C 132 ${midY} 132 ${ay(i)} 158 ${ay(i)}" fill="none" stroke="var(--ui-slate-300)" stroke-width="1.5"/>`).join('')
    + atoms.flatMap((a, i) => (a.destinations || []).map(d => {
      const si = skills.indexOf(d.skill);
      return `<path d="M176 ${ay(i)} C 228 ${ay(i)} 228 ${sy(si)} 280 ${sy(si)}" fill="none" stroke="#14b8a6" stroke-width="2"/>
        <text x="226" y="${(ay(i) + sy(si)) / 2 - 4}" font-size="9" fill="var(--ui-slate-400)" text-anchor="middle">${d.weightscore != null ? 'ws ' + esc(d.weightscore) : ''}</text>`;
    })).join('');
  const atomNodes = atoms.map((a, i) => {
    const hit = (a.destinations || []).length;
    return `<g>
      <circle cx="167" cy="${ay(i)}" r="${hit ? 10 : 8}" fill="${hit ? 'var(--ui-chart-node)' : 'var(--ui-slate-200)'}"/>
      <text x="167" y="${ay(i) + 3.2}" font-size="9.5" font-family="ui-monospace,monospace" text-anchor="middle" fill="${hit ? '#fff' : 'var(--ui-slate-500)'}">${esc(String(a.atom_id || '').slice(-2))}</text>
      <title>${esc(a.atom_id)}</title>
    </g>`;
  }).join('');
  const skillAnchors = skills.map((sk, i) =>
    `<circle cx="288" cy="${sy(i)}" r="4.5" fill="var(--ui-chart-node)"/>`).join('');
  const label = trajId.length > 12 ? trajId.slice(0, 11) + '…' : trajId;
  const svg = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" style="display:block">
      <rect x="8" y="${midY - 13}" width="80" height="26" rx="7" fill="#134e4a"/>
      <text x="48" y="${midY + 3.5}" font-size="9.5" fill="#fff" text-anchor="middle" font-family="ui-monospace,monospace">${esc(label)}</text>
      ${edges}${atomNodes}${skillAnchors}
    </svg>`;
  return { svg, skills, H, top, rowH, chipH, atomN: atoms.length, skillN: skills.length };
}
function contribSkillChips(skills, layout, metaMap) {
  if (!skills.length) return '<span class="text-[11px] text-slate-400 px-1">Нет связанных навыков</span>';
  const top = layout.top + (Math.max(0, layout.atomN - layout.skillN) * layout.rowH) / 2;
  const chipH = layout.chipH || 68;
  return `<div style="position:relative;height:${layout.H}px;width:268px">${skills.map((sk, i) => {
    const m = metaMap[sk] || {};
    const y = top + i * layout.rowH - chipH / 2;
    const recent = (m.recent || []).slice(0, 2).map(u => esc(u.user)).join(' · ');
    const topU = m.top || {};
    return `<button type="button" class="skill-chip graph-skill" data-skill="${esc(sk)}" style="position:absolute;left:0;top:${y}px">
      <div class="min-w-0 flex-1">
        <div class="nm">${esc(sk)}</div>
        <div class="meta">${mySourceBadge(m)}<span class="text-[10px] text-slate-500 dark:text-slate-400">ux <b class="tabular-nums text-slate-700 dark:text-slate-200">${m.ux != null ? esc(m.ux) : '—'}</b></span></div>
        <div class="text-[10px] text-slate-400 truncate leading-tight">Недавно ${recent || '—'} · макс. ${esc(topU.user || '—')}×${topU.count != null ? topU.count : 0}</div>
      </div>
      <div class="shrink-0 opacity-90">${sparkline(m.trend || [0])}</div>
    </button>`;
  }).join('')}</div>`;
}

async function renderContribDetail() {
  const listEl = document.getElementById('contrib-traj-list');
  const graphEl = document.getElementById('contrib-graph');
  const skillsEl = document.getElementById('contrib-skills');
  if (!listEl || !_contribOpen) return;
  const offset = _trajPage * TRAJ_PAGE;
  let d;
  if (_contribPayload && _contribPayloadOffset === offset) {
    d = _contribPayload;
  } else {
    try {
      d = await j(`/api/v1/dashboard/my/contributions/trajs?offset=${offset}&limit=${TRAJ_PAGE}`);
    } catch (e) {
      listEl.innerHTML = `<span class="text-[11px] text-rose-600 dark:text-rose-300">${esc(e.message)}</span>`;
      return;
    }
    _contribPayload = d;
    _contribPayloadOffset = offset;
  }
  const total = d.total || 0;
  const pages = Math.max(1, Math.ceil(total / TRAJ_PAGE));
  if (_trajPage >= pages) _trajPage = pages - 1;
  const trajs = d.trajs || [];
  if (!trajs.find(t => t.traj_id === _contribTraj) && trajs[0]) _contribTraj = trajs[0].traj_id;
  document.getElementById('traj-page-sum').textContent = `${total} шт.`;
  document.getElementById('traj-page-label').textContent = `${_trajPage + 1}/${pages}`;
  document.getElementById('traj-up').disabled = _trajPage === 0;
  document.getElementById('traj-down').disabled = _trajPage >= pages - 1;
  listEl.innerHTML = trajs.map(t => {
    const adopted = t.atoms.filter(a => (a.destinations || []).length).length;
    const on = t.traj_id === _contribTraj;
    return `<a href="javascript:void(0)" class="contrib-traj ${on ? 'on' : ''}" data-traj="${esc(t.traj_id)}">
      <code class="text-[11px]">${esc(t.traj_id)}</code>
      <span class="text-slate-400 ml-1">${t.atoms.length} атомов · ${adopted} принято</span>
    </a>`;
  }).join('') || '<span class="text-[11px] text-slate-400">Нет траекторий</span>';
  const cur = trajs.find(t => t.traj_id === _contribTraj) || trajs[0];
  if (!cur) {
    graphEl.innerHTML = '';
    skillsEl.innerHTML = '';
    return;
  }
  const g = contribRelationGraph(cur.traj_id, cur.atoms || []);
  graphEl.innerHTML = g.svg;
  skillsEl.innerHTML = contribSkillChips(g.skills, g, d.skill_meta || {});
}
let _myUploads = [];
let _myUploadSelected = null;

function renderMyUploadsList() {
  const box = document.getElementById('my-uploads-list');
  const sum = document.getElementById('my-uploads-sum');
  if (sum) sum.textContent = `${_myUploads.length} шт.`;
  if (!box) return;
  if (!_myUploads.length) {
    box.innerHTML = '<div class="text-[11px] text-slate-400 py-2">Вы ещё не загружали навыки</div>';
    return;
  }
  box.innerHTML = _myUploads.map(s => {
    const on = _myUploadSelected === s.name;
    return `<div class="flex items-stretch gap-1 rounded-lg ring-1 ${on ? 'ring-teal-200 dark:ring-teal-800 bg-teal-50 dark:bg-teal-950' : 'ring-slate-100 dark:ring-slate-800'}">
      <button type="button" class="skill-jump min-w-0 flex-1 text-left px-2.5 py-2 rounded-lg hover:bg-white/60 dark:hover:bg-slate-900/60" data-skill="${esc(s.name)}" title="Открыть детали навыка">
        <div class="text-[12.5px] font-medium text-teal-700 dark:text-teal-300 truncate">${esc(s.name)}</div>
        <div class="text-[10.5px] text-slate-400 mt-0.5 flex items-center gap-1.5 flex-wrap">
          <span class="src-badge src-upload">загружено</span>
          <span>${s.uses_30d ?? 0} раз · ${s.users_30d ?? 0} польз.</span>
          <span>ux <b class="text-slate-600 dark:text-slate-300 tabular-nums">${s.avg_ux != null ? esc(s.avg_ux) : '—'}</b></span>
        </div>
      </button>
      <button type="button" class="my-upload-usage shrink-0 px-2 text-[10.5px] text-slate-500 dark:text-slate-400 hover:text-teal-700 dark:hover:text-teal-300 hover:bg-white/70 dark:hover:bg-slate-900/70 rounded-r-lg" data-skill="${esc(s.name)}" title="Показать использование">Использ.</button>
    </div>`;
  }).join('');
}

async function loadMyUploadUsage(name) {
  const box = document.getElementById('my-uploads-usage');
  if (!box) return;
  if (!name) {
    box.innerHTML = '<div class="text-[11px] text-slate-400">Кнопка «Использ.» слева покажет, кто пользуется и атомы оценок</div>';
    return;
  }
  _myUploadSelected = name;
  renderMyUploadsList();
  box.innerHTML = `<div class="text-[11px] text-slate-400">Загрузка использования ${esc(name)}…</div>`;
  try {
    const d = await j('/api/v1/dashboard/my/uploads/' + encodeURIComponent(name) + '/usage');
    if (_myUploadSelected !== name) return;
    const s = d.summary || {};
    const rowsHtml = (d.recent || []).map(u => {
      const atoms = (u.atoms || []).map(a => {
        const jump = `${esc(a.traj_id)}/${esc(a.atom_id)}`;
        return `<button type="button" class="atom-score" data-atom-jump="${jump}" title="${esc(a.intent || a.atom_id)}">
          <span class="font-mono font-normal text-[10px] opacity-70">${esc(String(a.atom_id || '').slice(-4))}</span>
          <span>${a.score != null ? esc(a.score) : '—'}</span>
        </button>`;
      }).join(' ') || '<span class="text-[10.5px] text-slate-300 dark:text-slate-400">Нет детализации по атомам</span>';
      return `<div class="py-2 border-b border-slate-100 dark:border-slate-800 last:border-0">
        <div class="flex items-center justify-between gap-2">
          <span class="flex items-center gap-2 min-w-0">${avatar(u.user, 'sm')}<span class="font-medium truncate">${esc(u.user)}</span></span>
          <span class="text-[11px] text-slate-400 shrink-0 tabular-nums">${u.uses} раз · сред. ${u.avg_ux != null ? esc(u.avg_ux) : '—'}</span>
        </div>
        <div class="mt-1.5 flex flex-wrap gap-1.5">${atoms}</div>
        <div class="mt-1 text-[10.5px] text-slate-400">${fdate(u.last_used).slice(0, 10)}</div>
      </div>`;
    }).join('') || '<div class="py-3 text-slate-400 text-[11px]">За последние 30 дней использований нет</div>';
    box.innerHTML = `
      <div class="flex items-baseline justify-between flex-wrap gap-2">
        <div>
          <button type="button" class="skill-jump text-[13px] font-semibold text-teal-700 dark:text-teal-300 underline decoration-teal-200 dark:decoration-teal-800 underline-offset-2" data-skill="${esc(name)}">${esc(name)}</button>
          <div class="text-[11px] text-slate-400 mt-0.5">За ${s.days || 30} дн. · клик по бейджу оценки — страница атома</div>
        </div>
        <div class="flex gap-3 text-[11px] text-slate-500 dark:text-slate-400">
          <span>Использований <b class="text-slate-800 dark:text-slate-100 tabular-nums">${s.uses ?? 0}</b></span>
          <span>Пользователей <b class="text-slate-800 dark:text-slate-100 tabular-nums">${s.users ?? 0}</b></span>
          <span>Средняя оценка <b class="text-slate-800 dark:text-slate-100 tabular-nums">${s.avg_ux != null ? esc(s.avg_ux) : '—'}</b></span>
        </div>
      </div>
      <div class="mt-2 max-h-56 overflow-y-auto">${rowsHtml}</div>`;
  } catch (err) {
    box.innerHTML = `<div class="text-[11px] text-rose-600 dark:text-rose-300">${esc(err.message)}</div>`;
  }
}

async function loadMyUploads() {
  try {
    const d = await j('/api/v1/dashboard/my/uploads');
    _myUploads = d.skills || [];
  } catch {
    _myUploads = [];
  }
  if (_myUploadSelected && !_myUploads.some(s => s.name === _myUploadSelected)) {
    _myUploadSelected = null;
  }
  if (!_myUploadSelected && _myUploads[0]) _myUploadSelected = _myUploads[0].name;
  renderMyUploadsList();
  await loadMyUploadUsage(_myUploadSelected);
}

function commitStatusPill(c) {
  const st = c.status || 'live';
  let label = c.status_label;
  if (!label) {
    if (st === 'canary') label = 'в canary';
    else if (st === 'absorbed') {
      const into = (c.absorbed_into && c.absorbed_into.label) || ('main@' + String(c.sha || '').slice(0, 7));
      label = 'вошёл в ' + into;
    } else label = 'в проде';
  }
  const cls = st === 'canary' ? 'canary' : (st === 'absorbed' ? 'absorbed' : 'live');
  return `<span class="commit-pill ${cls}">${esc(label)}</span>`;
}

async function loadMyCommits() {
  const box = document.getElementById('my-commits-list');
  const sum = document.getElementById('my-commits-sum');
  if (!box) return;
  box.innerHTML = '<div class="text-[11px] text-slate-400">Загрузка…</div>';
  try {
    const d = await j('/api/v1/dashboard/my/commits');
    const list = d.commits || [];
    if (sum) sum.textContent = `${list.length} шт.`;
    if (!list.length) {
      box.innerHTML = '<div class="text-[11px] text-slate-400 py-2">Коммитов навыков в prod пока нет</div>';
      return;
    }
    box.innerHTML = list.map(c => `
      <div class="commit-row">
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2 flex-wrap">
            <button type="button" class="skill-jump font-medium text-teal-700 dark:text-teal-300 underline decoration-teal-200 dark:decoration-teal-800 underline-offset-2" data-skill="${esc(c.skill)}">${esc(c.skill)}</button>
            ${commitStatusPill(c)}
            <button type="button" class="skill-jump font-mono text-[11px] text-slate-500 dark:text-slate-400 hover:text-teal-700 dark:hover:text-teal-300" data-skill="${esc(c.skill)}" title="Открыть детали навыка">${esc(String(c.sha || '').slice(0, 7))}</button>
          </div>
          <div class="mt-1 text-[12.5px] text-slate-700 dark:text-slate-200 truncate" title="${esc(c.subject)}">${esc(c.subject || '—')}</div>
          <div class="mt-1 text-[10.5px] text-slate-400">${fdate(c.ts)} · правка → отправка</div>
        </div>
      </div>`).join('');
  } catch (err) {
    if (sum) sum.textContent = '—';
    box.innerHTML = `<div class="text-[11px] text-rose-600 dark:text-rose-300">${esc(err.message)}</div>`;
  }
}

function setContribOpen(on) {
  _contribOpen = on;
  const detail = document.getElementById('contrib-detail');
  const btn = document.getElementById('contrib-toggle');
  if (detail) detail.classList.toggle('hidden', !on);
  if (btn) btn.textContent = on ? 'Свернуть' : 'Развернуть';
  if (on) {
    renderContribDetail().catch(console.error);
    loadMyUploads().catch(console.error);
    loadMyCommits().catch(console.error);
  }
}

function renderRT() {
  const total = _rtRows.length;
  const pages = Math.max(1, Math.ceil(total / RT_PAGE));
  if (_rtPage >= pages) _rtPage = pages - 1;
  const start = _rtPage * RT_PAGE;
  const slice = _rtRows.slice(start, start + RT_PAGE);
  const VC = { '高价值': 'bg-emerald-100 dark:bg-emerald-900 text-emerald-700 dark:text-emerald-300', '正常': 'bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300' };
  const sum = document.getElementById('rt-sum');
  if (!_rtOpen) {
    if (sum) sum.textContent = `${total} шт.`;
    return;
  }
  rows('my-rt-body', slice.map(r => `<tr>
    <td class="py-2"><span class="skill-jump cursor-pointer text-teal-700 dark:text-teal-300" data-skill="${esc(r.skill)}">${esc(r.skill)}</span> ${mySourceBadge(r)}</td>
    <td class="text-right tabular-nums">${r.exposures}</td><td class="text-right tabular-nums">${r.triggers}</td>
    <td class="text-right tabular-nums">${pctf(r.rate)}</td>
    <td class="pl-6"><span class="text-[10px] px-1.5 py-0.5 rounded ${VC[r.verdict] || 'bg-rose-100 dark:bg-rose-900 text-rose-700 dark:text-rose-300'}">${esc(r.verdict)}</span></td></tr>`).join(''),
    'Записей о рекомендациях пока нет');
  if (sum) sum.textContent = total ? `${start + 1}–${start + slice.length} / ${total}` : '0 шт.';
  const lab = document.getElementById('rt-page-label');
  if (lab) lab.textContent = `${_rtPage + 1} / ${pages}`;
  const prev = document.getElementById('rt-prev');
  const next = document.getElementById('rt-next');
  if (prev) prev.disabled = _rtPage === 0;
  if (next) next.disabled = _rtPage >= pages - 1;
}
function setRtOpen(on) {
  _rtOpen = on;
  const body = document.getElementById('rt-body');
  const btn = document.getElementById('rt-toggle');
  if (body) body.classList.toggle('hidden', !on);
  if (btn) btn.textContent = on ? 'Свернуть' : 'Развернуть';
  renderRT();
}

let _mySlotsAll = [];
let _mySlotsQ = '';
let _mySlotsQTimer = null;
let _myBlocked = [];
let _myTotalSlots = 0;
let _myServerPushed = 0;
let _myServerQueue = [];
let _myServerPushDefault = 100;
let _myPrefSaving = false;
let _myPrefSaveTimer = null;

function _myStarSvg(filled) {
  return filled
    ? `<svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 1.2l1.76 3.56 3.93.57-2.84 2.77.67 3.91L8 10.16l-3.52 1.85.67-3.91L2.3 5.33l3.93-.57L8 1.2z"/></svg>`
    : `<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><path d="M8 1.2l1.76 3.56 3.93.57-2.84 2.77.67 3.91L8 10.16l-3.52 1.85.67-3.91L2.3 5.33l3.93-.57L8 1.2z"/></svg>`;
}

function _mySlotRowHtml(s) {
  const curSide = s.side || 'main';
  const pinned = s.bucket === 'pinned';
  const locked = pinned && !s.user_removable;
  const mutable = !!s.side_mutable;
  let sideCtl;
  if (mutable && !locked) {
    const sideBtn = (side, label) => {
      const on = curSide === side;
      return `<button type="button" class="my-row-side px-1.5 py-0.5 ${on ? (side === 'staging' ? 'bg-amber-400 text-white' : 'bg-teal-600 text-white') : 'bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'}"
        data-skill="${esc(s.skill_name)}" data-side="${side}" title="pin к ${label}">${label}</button>`;
    };
    sideCtl = `<div class="inline-flex rounded-md ring-1 ring-slate-200 dark:ring-slate-700 overflow-hidden text-[10px]">${sideBtn('main', 'main')}${sideBtn('staging', 'staging')}</div>`;
  } else {
    sideCtl = `<span class="text-[10px] px-1.5 py-0.5 rounded-md ${curSide === 'staging' ? 'bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-200 dark:ring-amber-800' : 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${esc(curSide)}</span>`;
  }
  let starBtn;
  if (locked) {
    starBtn = `<span class="inline-flex items-center justify-center w-7 h-7 text-amber-400 dark:text-amber-300 opacity-70" title="pin админа/глобальный, снять нельзя">${_myStarSvg(true)}</span>`;
  } else if (pinned) {
    starBtn = `<button type="button" class="my-row-unpin inline-flex items-center justify-center w-7 h-7 rounded-md text-amber-400 dark:text-amber-300 hover:text-amber-500 hover:bg-slate-50 dark:hover:bg-slate-800"
      data-skill="${esc(s.skill_name)}" title="pin установлен · кликните, чтобы снять" aria-label="снять pin">${_myStarSvg(true)}</button>`;
  } else {
    starBtn = `<button type="button" class="my-row-pin inline-flex items-center justify-center w-7 h-7 rounded-md text-slate-300 dark:text-slate-400 hover:text-amber-300 hover:bg-slate-50 dark:hover:bg-slate-800"
      data-skill="${esc(s.skill_name)}" data-side="${esc(curSide)}" title="без pin · кликните, чтобы запинить на текущий side" aria-label="pin">${_myStarSvg(false)}</button>`;
  }
  const rank = s.rank != null
    ? `<span class="text-[10px] text-slate-400 tabular-nums shrink-0">#${s.rank}</span>`
    : '';
  return `<div class="flex items-center gap-2.5 px-3 py-2.5 rounded-xl ring-1 ring-slate-100 dark:ring-slate-800 hover:bg-slate-50 dark:hover:bg-slate-800">
    ${rank}
    <div class="min-w-0 flex-1">
      <div class="flex items-center gap-2 flex-wrap">
        <span class="skill-jump cursor-pointer font-medium text-teal-700 dark:text-teal-300 underline decoration-teal-200 dark:decoration-teal-800 underline-offset-2" data-skill="${esc(s.skill_name)}">${esc(s.skill_name)}</span>
        <span class="text-[10px] px-1.5 py-0.5 rounded ${BUCKET_CHIP[s.bucket] || 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${bucketLabel(s)}</span>
        ${s.sha ? `<code class="text-[10px] text-slate-400">${esc(String(s.sha).slice(0, 7))}</code>` : ''}
      </div>
      <div class="mt-1 flex items-center gap-1.5 flex-wrap">${mySourceBadge(s, true)}</div>
    </div>
    <span class="shrink-0 text-[10px] px-1.5 py-0.5 rounded bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 tabular-nums">Мои срабатывания: ${s.my_triggers ?? 0}</span>
    <div class="shrink-0 flex items-center gap-1.5">
      ${sideCtl}
      ${starBtn}
      ${!pinned ? `<button type="button" class="my-pref text-[11px] px-1.5 py-0.5 rounded ring-1 ring-slate-200 dark:ring-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800 text-rose-600 dark:text-rose-300" data-skill="${esc(s.skill_name)}" data-act="block" title="больше не отправлять">✕</button>` : ''}
    </div>
  </div>`;
}

function applyTakeNToSlots(take) {
  const n = Math.max(0, Math.min(_myServerPushDefault, Math.floor(Number(take) || 0)));
  _myTotalSlots = n;
  _mySlotsAll = (_myServerQueue || []).slice(0, n).map((s, i) => ({
    ...s, rank: i + 1, installed: true,
  }));
  renderMySlots();
  return n;
}

function renderMySlots() {
  const q = (_mySlotsQ || '').trim().toLowerCase();
  const list = q
    ? _mySlotsAll.filter(s => String(s.skill_name || '').toLowerCase().includes(q)
      || String(s.display_name || '').toLowerCase().includes(q))
    : _mySlotsAll;
  const sum = document.getElementById('my-slot-sum');
  if (sum) {
    const srv = _myServerPushed || _myServerQueue.length || _myServerPushDefault;
    sum.textContent = q
      ? `Совпадений ${list.length} / ${_mySlotsAll.length} · установлено ${_mySlotsAll.length} / сервер ${srv}`
      : `Установлено ${_mySlotsAll.length} · сервер отправляет ${srv}`;
  }
  const box = document.getElementById('my-slots');
  if (box) {
    let empty = 'Установленных навыков пока нет';
    if (q) empty = 'Нет подходящих навыков';
    else if (_myTotalSlots === 0) empty = 'Установлено 0: сервер может отправлять, но на этой машине ничего не ставится';
    box.innerHTML = list.map(_mySlotRowHtml).join('')
      || `<span class="text-slate-400">${empty}</span>`;
  }
}

function syncPushStepper(push) {
  const n = Math.max(0, Math.min(_myServerPushDefault, Math.floor(Number(push) || 0)));
  const hidden = document.getElementById('my-push-count');
  const val = document.getElementById('my-push-val');
  const unit = document.getElementById('my-push-unit');
  const up = document.getElementById('my-push-up');
  const down = document.getElementById('my-push-down');
  if (hidden) hidden.value = String(n);
  if (val) {
    val.max = String(_myServerPushDefault);
    val.min = '0';
    if (document.activeElement !== val) val.value = String(n);
  }
  if (unit) unit.textContent = n === 0 ? 'шт. (без установки)' : 'навыка';
  if (up) up.disabled = n >= _myServerPushDefault;
  if (down) down.disabled = n <= 0;
  return n;
}

function commitPushValEdit() {
  const val = document.getElementById('my-push-val');
  let n = Number(val && val.value);
  if (!Number.isFinite(n) || n < 0) n = 0;
  n = syncPushStepper(n);
  applyTakeNToSlots(n);
  scheduleSaveMyPrefs({ take_n: n });
}

function applyMyPrefForm(st) {
  const max = st.server_slots != null ? st.server_slots
    : (st.max != null ? st.max : (st.server_default != null ? st.server_default : 100));
  _myServerPushDefault = max;
  if (st.server_pushed != null) _myServerPushed = st.server_pushed;
  const maxLabel = document.getElementById('my-push-max-label');
  const take = st.take_n != null ? st.take_n : (st.push_count != null ? st.push_count : max);
  syncPushStepper(take);
  if (maxLabel) maxLabel.textContent = `сервер skill_slots=${max} · клиент устанавливает первые N`;
  const step = document.getElementById('my-push-step');
  if (step) {
    step.title = `клиент берёт первые N из очереди сервера и устанавливает в harness (максимум = skill_slots сервера ${max}; 0 = не устанавливать)`;
  }
}

async function saveMyPrefs(partial) {
  const nEl = document.getElementById('my-push-count');
  let n = Number(partial && partial.take_n != null ? partial.take_n
    : (partial && partial.push_count != null ? partial.push_count : (nEl && nEl.value)));
  if (!Number.isFinite(n) || n < 0) n = 0;
  n = Math.min(_myServerPushDefault, Math.floor(n));
  const msg = document.getElementById('my-pref-msg');
  if (_myPrefSaving) return;
  _myPrefSaving = true;
  try {
    const saved = await jpost('/api/v1/dashboard/my/settings', { take_n: n });
    applyMyPrefForm(saved);
    applyTakeNToSlots(n);
    if (msg) {
      msg.textContent = n === 0 ? 'Сохранено: без установки' : 'Сохранено';
      msg.className = 'text-[11px] text-emerald-600 dark:text-emerald-300';
    }
  } catch (err) {
    if (msg) { msg.textContent = err.message || 'Не удалось сохранить'; msg.className = 'text-[11px] text-rose-600 dark:text-rose-300'; }
  } finally {
    _myPrefSaving = false;
  }
}

function scheduleSaveMyPrefs(partial) {
  clearTimeout(_myPrefSaveTimer);
  _myPrefSaveTimer = setTimeout(() => saveMyPrefs(partial).catch(console.error), 180);
}

async function loadMy() {
  if (!IDENT) return;
  const [m, ct, rt, pref] = await Promise.all([
    j('/api/v1/dashboard/my/manifest'),
    j('/api/v1/dashboard/my/contributions'),
    j('/api/v1/dashboard/my/reco-trigger'),
    j('/api/v1/dashboard/my/settings').catch(() => null),
  ]);
  _myServerQueue = (m.server_push && m.server_push.length)
    ? m.server_push.slice()
    : (m.slots || []).slice();
  _myBlocked = m.blocked || [];
  _myServerPushed = m.server_pushed != null ? m.server_pushed : _myServerQueue.length;
  _myServerPushDefault = m.server_slots != null ? m.server_slots : _myServerPushDefault;
  const take = (pref && pref.take_n != null) ? pref.take_n
    : (m.settings && m.settings.take_n != null) ? m.settings.take_n
    : (m.total_slots != null ? m.total_slots : _myServerPushDefault);
  const qEl = document.getElementById('my-slots-q');
  if (qEl) _mySlotsQ = qEl.value;
  applyMyPrefForm(pref || m.settings || {
    take_n: take,
    server_slots: _myServerPushDefault,
    server_pushed: _myServerPushed,
    max: _myServerPushDefault,
  });
  applyTakeNToSlots(take);
  document.getElementById('my-blocked').innerHTML = _myBlocked.map(b => `
    <span class="inline-flex items-center gap-1.5 text-[11px] px-2 py-1 rounded-lg bg-rose-50 dark:bg-rose-950 text-rose-700 dark:text-rose-300 ring-1 ring-rose-200 dark:ring-rose-800">${esc(b.skill_name)}
      <button class="my-pref font-medium" data-skill="${esc(b.skill_name)}" data-act="clear">Восстановить</button></span>`).join('')
    || '<span class="text-[11px] text-slate-400">нет</span>';
  const st = ct.steps;
  document.getElementById('my-steps').innerHTML =
    [['Траектории', st.trajs], ['Атомы', st.atoms], ['Принято', st.adopted_atoms], ['В навыках', st.skills]]
      .map(([k, v], i) => `${i ? '<span class="text-slate-300 dark:text-slate-400 text-xs">→</span>' : ''}
        <div class="px-3 py-1.5 rounded-lg bg-slate-50 dark:bg-slate-800 ring-1 ring-slate-100 dark:ring-slate-800 text-center min-w-[4.5rem]">
          <div class="text-base font-semibold tabular-nums leading-tight">${v}</div><div class="text-[10px] text-slate-400">${k}</div></div>`).join('');

  _rtRows = (rt.rows || []).slice().sort((a, b) =>
    (b.triggers - a.triggers) || (b.exposures - a.exposures) || String(a.skill).localeCompare(String(b.skill)));
  const slotSrc = Object.fromEntries((_mySlotsAll || []).map(s => [s.skill_name, s]));
  _rtRows.forEach(r => {
    const s = slotSrc[r.skill];
    if (s) { r.source = s.source; r.source_path = s.source_path; r.producer = s.producer; r.producer_trajs = s.producer_trajs; }
  });
  _rtPage = 0;
  setRtOpen(false);
  _trajPage = 0;
  _contribTraj = null;
  _contribPayload = null;
  _contribPayloadOffset = null;
  setContribOpen(true);
}
document.addEventListener('click', async e => {
  const side = e.target.closest('.my-row-side');
  if (side) {
    try {
      await jpost('/api/v1/dashboard/my/prefs', {
        skill_name: side.dataset.skill, action: 'pin', side: side.dataset.side || 'main',
      });
      await loadMy();
    } catch (err) { alert(err.message); }
    return;
  }
  const pin = e.target.closest('.my-row-pin');
  if (pin) {
    try {
      await jpost('/api/v1/dashboard/my/prefs', {
        skill_name: pin.dataset.skill, action: 'pin', side: pin.dataset.side || 'main',
      });
      await loadMy();
    } catch (err) { alert(err.message); }
    return;
  }
  const unpin = e.target.closest('.my-row-unpin');
  if (unpin) {
    try {
      await jpost('/api/v1/dashboard/my/prefs', { skill_name: unpin.dataset.skill, action: 'clear' });
      await loadMy();
    } catch (err) { alert(err.message); }
    return;
  }
  const b = e.target.closest('.my-pref');
  if (!b) return;
  try { await jpost('/api/v1/dashboard/my/prefs', { skill_name: b.dataset.skill, action: b.dataset.act }); await loadMy(); }
  catch (err) { alert(err.message); }
});
document.getElementById('contrib-toggle')?.addEventListener('click', () => setContribOpen(!_contribOpen));
document.getElementById('trigger-rate-toggle')?.addEventListener('click', () => {
  const body = document.getElementById('trigger-rate-body');
  const chev = document.getElementById('trigger-rate-chevron');
  const btn = document.getElementById('trigger-rate-toggle');
  if (!body) return;
  const open = body.classList.toggle('hidden') === false;
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (chev) chev.textContent = open ? '▼ Свернуть' : '▶ Развернуть';
});
document.getElementById('skills-q')?.addEventListener('input', e => {
  skillsQ = e.target.value;
  clearTimeout(_skillsQTimer);
  _skillsQTimer = setTimeout(() => {
    skillsPage = 0;
    loadSkills().catch(console.error);
  }, 180);
});
document.getElementById('contrib-traj-list')?.addEventListener('click', e => {
  const a = e.target.closest('.contrib-traj');
  if (!a) return;
  _contribTraj = a.dataset.traj;
  renderContribDetail().catch(console.error);
});
document.getElementById('my-uploads-list')?.addEventListener('click', e => {
  const usage = e.target.closest('.my-upload-usage');
  if (usage) {
    e.preventDefault();
    e.stopPropagation();
    loadMyUploadUsage(usage.dataset.skill).catch(console.error);
  }
});
function bumpPushCount(delta) {
  const cur = Number(document.getElementById('my-push-count')?.value) || 0;
  const next = syncPushStepper(cur + delta);
  applyTakeNToSlots(next);
  scheduleSaveMyPrefs({ take_n: next });
}
document.getElementById('my-push-up')?.addEventListener('click', () => bumpPushCount(1));
document.getElementById('my-push-down')?.addEventListener('click', () => bumpPushCount(-1));
document.getElementById('my-push-val')?.addEventListener('change', () => commitPushValEdit());
document.getElementById('my-push-val')?.addEventListener('focus', e => e.target.select());
document.getElementById('my-push-val')?.addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); e.target.blur(); }
  if (e.key === 'Escape') {
    e.preventDefault();
    syncPushStepper(document.getElementById('my-push-count')?.value);
    e.target.blur();
  }
});
document.getElementById('my-slots-q')?.addEventListener('input', e => {
  _mySlotsQ = e.target.value || '';
  clearTimeout(_mySlotsQTimer);
  _mySlotsQTimer = setTimeout(() => renderMySlots(), 80);
});
document.getElementById('contrib-skills')?.addEventListener('click', e => {
  const g = e.target.closest('.graph-skill');
  if (!g) return;
  _skillBackHash = 'my';
  location.hash = 'skill/' + encodeURIComponent(g.getAttribute('data-skill'));
});
document.getElementById('traj-up')?.addEventListener('click', () => {
  _trajPage--;
  _contribTraj = null;
  renderContribDetail().catch(console.error);
});
document.getElementById('traj-down')?.addEventListener('click', () => {
  _trajPage++;
  _contribTraj = null;
  renderContribDetail().catch(console.error);
});
document.getElementById('rt-toggle')?.addEventListener('click', () => setRtOpen(!_rtOpen));
document.getElementById('rt-prev')?.addEventListener('click', () => { _rtPage--; renderRT(); });
document.getElementById('rt-next')?.addEventListener('click', () => { _rtPage++; renderRT(); });

// ── Администрирование ────────────────────────────────────────────────────
async function loadAdmin() {
  if (!IDENT || IDENT.role !== 'admin') return;
  loadClusterGraph().catch(console.error);
  const [um, sk] = await Promise.all([
    j('/api/v1/dashboard/admin/users-matrix'),
    j('/api/v1/dashboard/admin/skills'),
  ]);
  document.getElementById('admin-gpins').innerHTML = um.global_pinned.map(g => `
    <span class="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded bg-violet-100 dark:bg-violet-900 text-violet-700 dark:text-violet-300">${g}
      <button class="gpin-del font-bold" data-skill="${g}" title="Убрать глобальный pin">✕</button></span>`).join('') || '<span class="text-slate-400">нет</span>';
  rows('admin-users-body', um.users.map(u => {
    const pauseDetail = [u.ingest_paused_at, u.ingest_paused_by, u.ingest_pause_reason]
      .filter(Boolean).join(' · ');
    const ingestState = u.ingest_paused
      ? `<span class="text-[10px] px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300" title="${esc(pauseDetail)}">приостановлен</span>`
      : '<span class="text-[10px] px-1.5 py-0.5 rounded bg-emerald-100 dark:bg-emerald-900 text-emerald-700 dark:text-emerald-300">обрабатывается</span>';
    const cur = u.current_slots != null ? u.current_slots : '—';
    const stg = u.staging_slots != null ? u.staging_slots : '—';
    return `<tr>
      <td class="py-2 font-medium">${esc(u.user)}</td>
      <td>${u.client_version ? esc(u.client_version) : '<span class="text-slate-300 dark:text-slate-400">не сообщалась</span>'}</td>
      <td class="text-right tabular-nums">${cur}</td>
      <td class="text-right tabular-nums ${u.staging_slots ? 'text-amber-700 dark:text-amber-300' : ''}">${stg}</td>
      <td class="text-right tabular-nums">${u.rate === null ? '—' : pctf(u.rate)}</td>
      <td class="text-right tabular-nums">${u.pinned} · ${u.blocked}</td>
      <td class="pl-6">${ingestState}</td>
      <td class="pl-6">${u.stale_advice.map(a => `<span class="text-[10px] px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300 mr-2">${esc(a.skill)}</span>`).join('') || '<span class="text-slate-300 dark:text-slate-400">—</span>'}</td>
      <td class="text-right whitespace-nowrap">
        <button class="adm-ingest text-[11px] px-2 py-0.5 rounded ring-1 ${u.ingest_paused ? 'ring-emerald-200 dark:ring-emerald-800 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-50 dark:hover:bg-emerald-950' : 'ring-amber-200 dark:ring-amber-800 text-amber-700 dark:text-amber-300 hover:bg-amber-50 dark:hover:bg-amber-950'}" data-client-id="${esc(u.client_id)}" data-paused="${u.ingest_paused ? '1' : '0'}">${u.ingest_paused ? 'Возобновить траектории' : 'Приостановить траектории'}</button>
        <button class="adm-cfg text-[11px] px-2 py-0.5 rounded ring-1 ring-slate-200 dark:ring-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800 ml-1" data-user="${esc(u.user)}">Настроить…</button>
      </td></tr>`;
  }).join(''),
    'Клиентов пока нет');
  const ST = { active: ['в работе', 'bg-emerald-100 dark:bg-emerald-900 text-emerald-700 dark:text-emerald-300'], canary: ['canary', 'bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300'], retired: ['выведен', 'bg-rose-100 dark:bg-rose-900 text-rose-700 dark:text-rose-300'] };
  rows('admin-skills-body', sk.skills.map(s => {
    const [label, cls] = ST[s.state];
    return `<tr><td class="py-2 font-medium">${s.name}</td>
      <td><span class="text-[10px] px-1.5 py-0.5 rounded ${cls}">${label}</span></td>
      <td class="text-right tabular-nums">${s.usage_30d}</td>
      <td class="text-right">
        ${s.state === 'retired'
          ? `<button class="adm-life text-[11px] px-2 py-0.5 rounded ring-1 ring-slate-200 dark:ring-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800" data-skill="${s.name}" data-act="unretire">Вернуть в работу</button>
             <button class="adm-life text-[11px] px-2 py-0.5 rounded ring-1 ring-rose-200 dark:ring-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950 ml-1" data-skill="${s.name}" data-act="delete">Удалить…</button>`
          : `<button class="adm-life text-[11px] px-2 py-0.5 rounded ring-1 ring-slate-200 dark:ring-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800" data-skill="${s.name}" data-act="retire">Вывести</button>`}
      </td></tr>`;
  }).join(''), 'Навыков пока нет');
}
async function openAdminDrawer(user) {
  const d = document.getElementById('admin-drawer');
  const p = await j('/api/v1/dashboard/admin/user/' + encodeURIComponent(user) + '/prefs');
  let assign = { slots: [] };
  try {
    assign = await j('/api/v1/dashboard/admin/user/' + encodeURIComponent(user) + '/assignment');
  } catch (_e) { /* Когда бэкенд ещё не выкатан — показываем только предпочтения */ }
  const slotRows = (assign.slots || []).map(s => `
    <div class="flex items-center gap-2 px-2.5 py-2 rounded-lg ring-1 ring-slate-100 dark:ring-slate-800 bg-white dark:bg-slate-900">
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-1.5 flex-wrap">
          <span class="skill-jump cursor-pointer font-medium text-teal-700 dark:text-teal-300 text-[12px]" data-skill="${esc(s.skill_name)}">${esc(s.skill_name)}</span>
          <span class="text-[10px] px-1.5 py-0.5 rounded ${BUCKET_CHIP[s.bucket] || 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${esc(s.bucket || '')}</span>
          <span class="text-[10px] px-1.5 py-0.5 rounded ${s.side === 'staging' ? 'bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-100 dark:ring-amber-900' : 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${esc(s.side || 'main')}</span>
          ${s.sha ? `<code class="text-[10px] text-slate-400">${esc(String(s.sha).slice(0, 7))}</code>` : ''}
        </div>
      </div>
      ${s.side_mutable ? `<div class="shrink-0 inline-flex rounded-lg ring-1 ring-slate-200 dark:ring-slate-700 overflow-hidden text-[10px]">
          <button class="adm-side px-2 py-0.5 ${s.side === 'main' ? 'bg-teal-600 text-white' : 'bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'}" data-user="${esc(user)}" data-skill="${esc(s.skill_name)}" data-side="main">main</button>
          <button class="adm-side px-2 py-0.5 ${s.side === 'staging' ? 'bg-teal-600 text-white' : 'bg-white dark:bg-slate-900 text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'}" data-user="${esc(user)}" data-skill="${esc(s.skill_name)}" data-side="staging">staging</button>
        </div>` : ''}
    </div>`).join('')
    || '<span class="text-[11px] text-slate-400">Текущих отправок пока нет</span>';
  d.classList.remove('hidden');
  d.innerHTML = `<div class="flex items-baseline justify-between">
      <h3 class="font-medium text-[12.5px]">${esc(user)} · текущие отправки <span class="text-[10.5px] text-slate-400 font-normal ml-1">${(assign.slots || []).length} слотов · pinned=${p.effective.pinned.length} blocked=${p.effective.blocked.length}</span></h3>
      <div class="flex items-center gap-2">
        <button class="adm-history-toggle text-[11px] text-teal-700 dark:text-teal-300 hover:bg-teal-50 dark:hover:bg-teal-950 px-1.5 rounded" data-user="${esc(user)}" aria-expanded="false">История показов</button>
        <button id="adm-drawer-x" class="text-[11px] text-slate-400 hover:bg-slate-100 dark:hover:bg-slate-950 px-1.5 rounded">Свернуть</button>
      </div></div>
    <div class="mt-2 space-y-1.5 max-h-72 overflow-y-auto">${slotRows}</div>
    <div id="adm-history-panel" data-user="${esc(user)}" class="hidden mt-3 pt-3 border-t border-slate-200 dark:border-slate-700"></div>
    <div class="mt-3 pt-3 border-t border-slate-200 dark:border-slate-700">
      <div class="text-[11px] text-slate-400 mb-1.5">Предпочтения (pin / блокировка)</div>
      <div class="flex flex-wrap gap-1.5">${p.prefs.map(r => `
      <span class="inline-flex items-center gap-1 text-[10.5px] px-2 py-1 rounded-lg ${r.pref === 'pinned' ? 'bg-violet-100 dark:bg-violet-900 text-violet-700 dark:text-violet-300' : 'bg-rose-50 dark:bg-rose-950 text-rose-700 dark:text-rose-300'} ring-1 ring-slate-200 dark:ring-slate-700">
        ${esc(r.skill_name)} <span class="opacity-60">${esc(r.pref)}·${esc(r.set_by)}</span>
        <button class="adm-pref font-bold" data-user="${esc(user)}" data-skill="${esc(r.skill_name)}" data-act="clear">✕</button></span>`).join('') || '<span class="text-[11px] text-slate-400">нет</span>'}</div>
      <div class="mt-3 flex gap-2">
        <input id="adm-skill-in" class="ring-1 ring-slate-200 dark:ring-slate-700 rounded-lg px-2 py-1 outline-none focus:ring-teal-500 font-mono text-[11px] w-36" placeholder="имя навыка">
        <button class="adm-pref px-2 py-1 rounded-lg bg-teal-600 hover:bg-teal-700 text-white text-[11px]" data-user="${esc(user)}" data-act="pin">pin за юзера</button>
        <button class="adm-pref px-2 py-1 rounded-lg ring-1 ring-rose-200 dark:ring-rose-800 text-rose-700 dark:text-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950 text-[11px]" data-user="${esc(user)}" data-act="block">блок за юзера</button>
      </div>
    </div>`;
}

async function loadAdminRecommendationHistory(user, offset = 0) {
  const panel = document.getElementById('adm-history-panel');
  if (!panel || panel.dataset.user !== user) return;
  const limit = 20;
  panel.classList.remove('hidden');
  panel.innerHTML = '<span class="text-[11px] text-slate-400">Загрузка истории показов…</span>';
  const history = await j(
    '/api/v1/dashboard/admin/user/' + encodeURIComponent(user)
      + '/recommendations?offset=' + offset + '&limit=' + limit,
  );
  if (!panel.isConnected || panel.dataset.user !== user) return;
  const exposureRows = (history.exposures || []).map(row => `
    <div class="flex items-center gap-2 px-2.5 py-2 rounded-lg ring-1 ring-slate-100 dark:ring-slate-800 bg-white dark:bg-slate-900">
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-1.5 flex-wrap">
          <span class="skill-jump cursor-pointer font-medium text-teal-700 dark:text-teal-300 text-[12px]" data-skill="${esc(row.skill)}">${esc(row.skill)}</span>
          <span class="text-[10px] px-1.5 py-0.5 rounded ${BUCKET_CHIP[row.bucket] || 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${esc(row.bucket)}</span>
          <span class="text-[10px] px-1.5 py-0.5 rounded ${row.side === 'staging' ? 'bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-1 ring-amber-100 dark:ring-amber-900' : 'bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400'}">${esc(row.side || 'main')}</span>
          ${row.sha ? `<code class="text-[10px] text-slate-400">${esc(String(row.sha).slice(0, 7))}</code>` : ''}
        </div>
      </div>
      <time class="shrink-0 text-[10px] text-slate-400" title="${esc(row.ts)} UTC">${fdate(row.ts)}</time>
    </div>`).join('') || '<span class="text-[11px] text-slate-400">Истории показов пока нет</span>';
  const exposureCount = (history.exposures || []).length;
  const start = exposureCount ? history.offset + 1 : 0;
  const end = exposureCount ? history.offset + exposureCount : 0;
  panel.innerHTML = `<div class="flex items-baseline justify-between gap-2">
      <div><span class="text-[11px] text-slate-500 dark:text-slate-400">История показов</span><span class="text-[10px] text-slate-400 ml-1">по времени первого показа, по убыванию · ${start}-${end}/${history.total}</span></div>
      <div class="flex gap-1">
        <button class="adm-history-page text-[10px] px-1.5 py-0.5 rounded ring-1 ring-slate-200 dark:ring-slate-700 ${history.offset > 0 ? 'hover:bg-slate-50 dark:hover:bg-slate-800' : 'text-slate-300 dark:text-slate-400 cursor-not-allowed'}" data-user="${esc(user)}" data-offset="${Math.max(0, history.offset - history.limit)}" ${history.offset > 0 ? '' : 'disabled'}>Назад</button>
        <button class="adm-history-page text-[10px] px-1.5 py-0.5 rounded ring-1 ring-slate-200 dark:ring-slate-700 ${history.has_more ? 'hover:bg-slate-50 dark:hover:bg-slate-800' : 'text-slate-300 dark:text-slate-400 cursor-not-allowed'}" data-user="${esc(user)}" data-offset="${history.offset + history.limit}" ${history.has_more ? '' : 'disabled'}>Вперёд</button>
      </div>
    </div>
    <div class="mt-2 space-y-1.5 max-h-72 overflow-y-auto">${exposureRows}</div>`;
}
document.addEventListener('click', async e => {
  const ingest = e.target.closest('.adm-ingest');
  if (ingest) {
    const paused = ingest.dataset.paused === '1';
    const nextPaused = !paused;
    let reason = '';
    if (nextPaused) {
      const entered = prompt('После приостановки траектории по-прежнему принимаются и сохраняются, после возобновления обрабатываются автоматически. Можно указать причину: ', '');
      if (entered === null) return;
      reason = entered.trim();
    } else if (!confirm('Возобновить обработку траекторий этого пользователя? Накопленные за паузу траектории будут обработаны автоматически на следующем проходе.')) {
      return;
    }
    try {
      await jpost(
        '/api/v1/dashboard/admin/client/' + encodeURIComponent(ingest.dataset.clientId) + '/ingest',
        { paused: nextPaused, reason },
        'PUT',
      );
      await loadAdmin();
    } catch (err) { alert(err.message); }
    return;
  }
  const cfg = e.target.closest('.adm-cfg');
  if (cfg) { openAdminDrawer(cfg.dataset.user).catch(err => alert(err.message)); return; }
  if (e.target.id === 'adm-drawer-x') { document.getElementById('admin-drawer').classList.add('hidden'); return; }
  const historyToggle = e.target.closest('.adm-history-toggle');
  if (historyToggle) {
    const panel = document.getElementById('adm-history-panel');
    if (!panel) return;
    const opening = panel.classList.contains('hidden');
    historyToggle.setAttribute('aria-expanded', opening ? 'true' : 'false');
    historyToggle.textContent = opening ? 'Свернуть историю' : 'История показов';
    if (opening) loadAdminRecommendationHistory(historyToggle.dataset.user).catch(err => alert(err.message));
    else panel.classList.add('hidden');
    return;
  }
  const historyPage = e.target.closest('.adm-history-page');
  if (historyPage && !historyPage.disabled) {
    loadAdminRecommendationHistory(
      historyPage.dataset.user,
      Number(historyPage.dataset.offset || 0),
    ).catch(err => alert(err.message));
    return;
  }
  const ap = e.target.closest('.adm-pref');
  if (ap) {
    const skill = ap.dataset.skill || (document.getElementById('adm-skill-in') || {}).value;
    if (!skill) return;
    try {
      await jpost('/api/v1/dashboard/admin/prefs', { user_key: ap.dataset.user, skill_name: skill.trim(), action: ap.dataset.act });
      await openAdminDrawer(ap.dataset.user); await loadAdmin();
    } catch (err) { alert(err.message); }
    return;
  }
  const aside = e.target.closest('.adm-side');
  if (aside) {
    try {
      await jpost('/api/v1/dashboard/admin/prefs', {
        user_key: aside.dataset.user, skill_name: aside.dataset.skill,
        action: 'pin', side: aside.dataset.side,
      });
      await openAdminDrawer(aside.dataset.user); await loadAdmin();
    } catch (err) { alert(err.message); }
    return;
  }
  const rside = e.target.closest('.route-row-side');
  if (rside) {
    try { await _routePref(rside.dataset.user, 'pin', rside.dataset.side || 'main'); }
    catch (err) { alert(err.message); }
    return;
  }
  const rpin = e.target.closest('.route-row-pin');
  if (rpin) {
    try { await _routePref(rpin.dataset.user, 'pin', rpin.dataset.side || 'main'); }
    catch (err) { alert(err.message); }
    return;
  }
  const runpin = e.target.closest('.route-row-unpin');
  if (runpin) {
    try { await _routePref(runpin.dataset.user, 'clear'); }
    catch (err) { alert(err.message); }
    return;
  }
  const gd = e.target.closest('.gpin-del');
  if (gd) {
    try { await jpost('/api/v1/dashboard/admin/prefs', { user_key: '*global*', skill_name: gd.dataset.skill, action: 'clear' }); await loadAdmin(); }
    catch (err) { alert(err.message); }
    return;
  }
  const lf = e.target.closest('.adm-life');
  if (lf) {
    const name = lf.dataset.skill, act = lf.dataset.act;
    try {
      if (act === 'delete') {
        const typed = prompt(`Удаление необратимо: каталог навыка и git-история будут удалены.\nВведите имя навыка для подтверждения: ${name}`);
        if (typed === null) return;
        await jpost('/api/v1/dashboard/admin/skill/' + encodeURIComponent(name), { confirm_name: typed }, 'DELETE');
      } else {
        await jpost(`/api/v1/dashboard/admin/skill/${encodeURIComponent(name)}/${act}`);
      }
      await loadAdmin();
    } catch (err) { alert(err.message); }
  }
});
document.getElementById('gpin-add').addEventListener('click', async () => {
  const v = document.getElementById('gpin-input').value.trim();
  if (!v) return;
  try { await jpost('/api/v1/dashboard/admin/prefs', { user_key: '*global*', skill_name: v, action: 'pin' }); document.getElementById('gpin-input').value = ''; await loadAdmin(); }
  catch (err) { alert(err.message); }
});

// ── Настройки ────────────────────────────────────────────────────
async function loadSettings() {
  if (!IDENT || IDENT.role !== 'admin') return;
  const c = await j('/api/v1/dashboard/admin/config');
  document.getElementById('cfg-path').textContent = c.path;
  document.getElementById('cfg-editor').value = c.raw;
}
async function cfgAction(endpoint) {
  const res = document.getElementById('cfg-result');
  res.className = 'text-[12.5px] text-slate-500 dark:text-slate-400'; res.textContent = '…';
  try {
    const r = await jpost('/api/v1/dashboard/admin/config/' + endpoint, { raw: document.getElementById('cfg-editor').value });
    if (endpoint === 'validate') { res.className = 'text-[12.5px] text-emerald-700 dark:text-emerald-300'; res.textContent = '✓ Проверка пройдена'; }
    else {
      res.className = 'text-[12.5px] text-emerald-700 dark:text-emerald-300';
      res.textContent = `✓ Применено ${r.hot_reloaded.join('/') || 'без изменений'}` +
        (r.needs_restart.length ? `;⚠ ${r.needs_restart.join('/')} — нужна перезагрузка serve` : '');
      if (r.needs_restart.length) res.className = 'text-[12.5px] text-amber-700 dark:text-amber-300';
    }
  } catch (err) { res.className = 'text-[12.5px] text-rose-600 dark:text-rose-300'; res.textContent = '✗ ' + err.message; }
}
document.getElementById('cfg-validate').addEventListener('click', () => cfgAction('validate'));
document.getElementById('cfg-reload').addEventListener('click', () => cfgAction('reload'));

// ── Режим дистилляции одиночной консоли ───────────────────────────────────
const distillationUrl = _fix('/api/v1/dashboard/distillation');
const distillationModes = { auto: 'Автодистилляция', create_one: 'Создать указанный навык', update_only: 'Обновить указанный навык' };
const distillationPhases = { draining: 'Ожидаем завершения текущих задач…', stopping: 'Останавливаем старые задачи…', applying: 'Применяем настройки…', starting: 'Запускаем дистилляцию…' };
const distillationEl = name => document.getElementById('distillation-' + name);
const distillationForm = distillationEl('form');
let distillationState = null;
let distillationSession = 0;
let distillationPoll = null;
let distillationSearch = null;
let distillationStatusRequest = 0;
let distillationFormRevision = 0;
let distillationSubmitting = false;

function distillationProgress(message, error = false) {
  const el = distillationEl('progress');
  el.textContent = message;
  el.classList.toggle('text-rose-600', error);
  el.classList.toggle('dark:text-rose-300', error);
}

function syncDistillationFields() {
  const mode = distillationForm.elements.mode.value;
  distillationEl('create-fields').classList.toggle('hidden', mode !== 'create_one');
  distillationEl('update-fields').classList.toggle('hidden', mode !== 'update_only');
  distillationEl('name').required = mode === 'create_one';
  distillationEl('description').required = mode === 'create_one';
  distillationEl('target').required = mode === 'update_only';
}

function setDistillationBusy(busy) {
  distillationEl('fields').disabled = busy;
  distillationEl('apply').disabled = busy;
  distillationEl('apply').classList.toggle('opacity-40', busy);
}

function searchDistillationSkills() {
  distillationSearch?.abort();
  const request = new AbortController();
  distillationSearch = request;
  const input = distillationEl('target');
  const hint = distillationEl('search-status');
  const options = distillationEl('options');
  options.replaceChildren();
  hint.textContent = 'Ищем навыки…';
  const query = new URLSearchParams({ q: input.value.trim() });
  fetch(distillationUrl + '/skills?' + query, { signal: request.signal, cache: 'no-store' })
    .then(async response => {
      if (!response.ok) throw new Error('Список навыков временно недоступен');
      const data = await response.json();
      if (request.signal.aborted) return;
      options.replaceChildren(...data.skills.map(name => new Option(name, name)));
      hint.textContent = data.has_more ? 'Продолжайте ввод, чтобы сузить поиск.' : data.skills.length ? '' : 'Подходящих локальных навыков не найдено.';
    })
    .catch(error => {
      if (!request.signal.aborted) hint.textContent = error.message;
    });
}

async function refreshDistillation(resetForm) {
  clearTimeout(distillationPoll);
  if (IDENT?.role !== 'admin' || distillationSubmitting) return;
  const session = distillationSession;
  const request = ++distillationStatusRequest;
  const formRevision = distillationFormRevision;
  const response = await fetch(distillationUrl, { cache: 'no-store' });
  if (session !== distillationSession || request !== distillationStatusRequest) return;
  if (response.status === 404) {
    distillationEl('access').textContent = 'Режим дистилляции доступен только в одиночном нативном режиме.';
    return;
  }
  if (!response.ok) throw new Error('Не удалось прочитать статус дистилляции, обновите страницу и повторите');
  const status = await response.json();
  if (session !== distillationSession || request !== distillationStatusRequest) return;
  distillationState = status;
  document.getElementById('nav-distillation').classList.remove('hidden');
  distillationEl('access').classList.add('hidden');
  distillationEl('current').classList.remove('hidden');
  distillationForm.classList.remove('hidden');
  distillationEl('active-mode').textContent =
    distillationModes[status.mode] + (status.target ? ' · ' + status.target : '');
  if (resetForm && formRevision === distillationFormRevision) {
    distillationForm.elements.mode.value = status.mode;
    distillationEl('name').value = status.mode === 'create_one' ? status.target : '';
    distillationEl('description').value = status.description || '';
    distillationEl('target').value = status.mode === 'update_only' ? status.target : '';
    syncDistillationFields();
    if (status.mode === 'update_only' && location.hash === '#distillation') searchDistillationSkills();
  }
  const phaseText = distillationPhases[status.phase];
  setDistillationBusy(Boolean(phaseText));
  const cancel = distillationEl('cancel');
  cancel.classList.toggle('hidden', status.phase !== 'draining');
  cancel.disabled = status.phase !== 'draining';
  if (phaseText) {
    const waiting = status.phase === 'draining' && status.waiting?.length
      ? ' · ожидают: ' + status.waiting.join(', ') : '';
    distillationProgress(phaseText + waiting);
    if (location.hash === '#distillation') {
      distillationPoll = setTimeout(() => refreshDistillation(false).catch(showDistillationError), 750);
    }
  } else if (status.phase === 'failed') {
    distillationProgress('Переключение не удалось · ' + status.error, true);
  } else {
    const message = status.phase === 'ready' ? 'Дистилляция запущена в текущем режиме.'
      : status.phase === 'cancelled' ? 'Переключение отменено, фон продолжает работу в текущем режиме.' : '';
    distillationProgress(message);
  }
}

function showDistillationError(error) {
  if (IDENT?.role !== 'admin') return;
  if (!distillationState) distillationEl('access').textContent = error.message;
  else distillationProgress(error.message, true);
  const switching = Boolean(distillationPhases[distillationState?.phase]);
  setDistillationBusy(switching);
  if (switching && location.hash === '#distillation') {
    distillationPoll = setTimeout(() => refreshDistillation(false).catch(showDistillationError), 1500);
  }
}

function onDistillationIdentity(admin) {
  distillationSession += 1;
  distillationState = null;
  distillationSubmitting = false;
  clearTimeout(distillationPoll);
  clearTimeout(distillationSearchTimer);
  distillationSearch?.abort();
  document.getElementById('nav-distillation').classList.add('hidden');
  distillationEl('current').classList.add('hidden');
  distillationForm.classList.add('hidden');
  distillationEl('access').classList.remove('hidden');
  distillationEl('access').textContent = admin ? 'Загружаем режим дистилляции…' : 'Войдите как администратор.';
  if (admin) refreshDistillation(true).catch(showDistillationError);
}

window.addEventListener('hashchange', () => {
  clearTimeout(distillationPoll);
  if (location.hash === '#distillation') refreshDistillation(true).catch(showDistillationError);
});

distillationForm.addEventListener('input', () => { distillationFormRevision += 1; });
distillationForm.addEventListener('change', event => {
  if (event.target.name !== 'mode') return;
  syncDistillationFields();
  if (event.target.value === 'update_only') searchDistillationSkills();
});
let distillationSearchTimer;
distillationEl('target').addEventListener('input', () => {
  clearTimeout(distillationSearchTimer);
  distillationSearch?.abort();
  distillationSearchTimer = setTimeout(searchDistillationSkills, 200);
});

distillationEl('cancel').addEventListener('click', async () => {
  const switchId = distillationState?.switch_id;
  if (!switchId || distillationSubmitting) return;
  const session = distillationSession;
  distillationSubmitting = true;
  distillationStatusRequest += 1;
  clearTimeout(distillationPoll);
  distillationEl('cancel').disabled = true;
  try {
    await jpost(distillationUrl + '/cancel', { switch_id: switchId });
  } catch (error) {
    if (session === distillationSession) showDistillationError(error);
  } finally {
    if (session === distillationSession) {
      distillationSubmitting = false;
      await refreshDistillation(false).catch(showDistillationError);
    }
  }
});

distillationForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (!distillationState || distillationEl('apply').disabled) return;
  const mode = distillationForm.elements.mode.value;
  const payload = { mode, generation: distillationState.generation };
  if (mode === 'create_one') {
    payload.skill = distillationEl('name').value.trim();
    payload.description = distillationEl('description').value.trim();
  } else if (mode === 'update_only') {
    payload.skill = distillationEl('target').value.trim();
  }
  const session = distillationSession;
  distillationSubmitting = true;
  distillationStatusRequest += 1;
  clearTimeout(distillationPoll);
  setDistillationBusy(true);
  distillationProgress('Отправляем настройки дистилляции…');
  try {
    const response = await fetch(distillationUrl, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (session !== distillationSession) return;
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
      throw new Error(detail || 'Не удалось применить режим дистилляции');
    }
    distillationSubmitting = false;
    await refreshDistillation(false);
  } catch (error) {
    if (session === distillationSession) {
      distillationSubmitting = false;
      showDistillationError(error);
    }
  }
});

initIdent().catch(console.error);

// ═════════════ P3: поток событий (колокольчик/toast/системные уведомления/мировые сообщения) + визуализация профилей ═════════════

// ── Семантический рендер событий: колокольчик/toast/мировые сообщения используют одну и ту же систему формулировок ──────────────
const BAND_CLS = { '好评': 'bg-emerald-100 dark:bg-emerald-900 text-emerald-700 dark:text-emerald-300', '差劲': 'bg-rose-100 dark:bg-rose-900 text-rose-700 dark:text-rose-300', '一般': 'bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300' };
const CANARY_TXT = {
  promoted: ['Повышен', 'bg-emerald-100 dark:bg-emerald-900 text-emerald-700 dark:text-emerald-300'],
  rejected: ['Откачен', 'bg-rose-100 dark:bg-rose-900 text-rose-700 dark:text-rose-300'],
  timeout_discarded: ['Сброшен (таймаут)', 'bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300'],
};
function evParts(ev) {
  const p = ev.payload || {};
  const chip = `<span class="skill-jump px-1.5 py-0.5 rounded bg-teal-50 dark:bg-teal-950 text-teal-700 dark:text-teal-300 text-[11px] font-medium cursor-pointer" data-skill="${esc(ev.skill)}">${esc(ev.skill)}</span>`;
  if (ev.kind === 'feedback') {
    const badge = `<span class="px-1.5 py-0.5 rounded text-[10px] font-medium ${BAND_CLS[p.band] || BAND_CLS['一般']}">${esc(p.band || '')}</span>`;
    return { html: `${esc(ev.actor || 'Аноним')} сработал на ${chip} ${badge} <span class="text-slate-400">сред. ${esc(p.score_avg)} · атомов ${esc(p.n_atoms)}</span>`,
             plain: `${ev.actor || 'Аноним'} сработал на ${ev.skill}:${p.band} (сред. ${p.score_avg})` };
  }
  if (ev.kind === 'push_edit') {
    const diff = p.ref_sha ? ` <a href="javascript:void(0)" class="ev-diff text-teal-700 dark:text-teal-300 underline decoration-teal-200 dark:decoration-teal-800 underline-offset-2" data-skill="${esc(ev.skill)}" data-sha="${esc(p.ref_sha)}">смотреть diff</a>` : '';
    return { html: `${esc(ev.actor)} правил ${chip} вручную <span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-amber-100 dark:bg-amber-900 text-amber-700 dark:text-amber-300">правки</span> <span class="text-slate-400">${esc(p.branch || '')}</span>${diff}`,
             plain: `${ev.actor} отправил правки к ${ev.skill}` };
  }
  if (ev.kind === 'canary') {
    const [t, cls] = CANARY_TXT[p.action] || [p.action, 'bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-300'];
    return { html: `${chip} · canary-решение <span class="px-1.5 py-0.5 rounded text-[10px] font-medium ${cls}">${esc(t)}</span> <span class="text-slate-400">staging ${esc(p.staging_avg)} vs main ${esc(p.main_avg)}</span>`,
             plain: `${ev.skill} · canary: ${t}` };
  }
  if (ev.kind === 'pin') {
    const tgt = p.scope === 'global' ? 'глобально' : (p.target_user && p.target_user !== ev.actor ? `для ${p.target_user}` : '');
    return { html: `${esc(ev.actor)} запинил ${chip} <span class="px-1.5 py-0.5 rounded text-[10px] font-medium bg-violet-100 dark:bg-violet-900 text-violet-700 dark:text-violet-300">pin${tgt ? '·' + esc(tgt) : ''}</span>`,
             plain: `${ev.actor} запинил ${ev.skill}${tgt ? '(' + tgt + ')' : ''}` };
  }
  return { html: esc(ev.kind), plain: ev.kind };
}
// sqlite datetime('now') — это UTC — добавляем Z и локализуем
const evDate = ev => new Date(String(ev.ts || '').replace(' ', 'T') + 'Z');
function relTime(ev) {
  const m = Math.max(0, (Date.now() - evDate(ev).getTime()) / 60000);
  if (m < 1) return 'только что';
  if (m < 60) return Math.floor(m) + ' мин назад';
  if (m < 1440) return Math.floor(m / 60) + ' ч назад';
  return fdate(evDate(ev).toISOString());
}

// ── Глобальный колокольчик + опрос + toast + системные уведомления браузера (D10: усиление через HTTPS) ─────
let _evMaxSeen = 0, _evPollTimer = null, _evPrimed = false;
const EV_POLL_MS = 30000;

function initEvents() {
  if (_evPollTimer) return;
  pollEvents().catch(console.error);
  _evPollTimer = setInterval(() => pollEvents().catch(console.error), EV_POLL_MS);
  loadWorldFeed().catch(console.error);
}

async function pollEvents() {
  if (!IDENT) return;
  const d = await j('/api/v1/dashboard/events?scope=me&limit=10');
  const badge = document.getElementById('bell-badge');
  if (badge) {
    badge.classList.toggle('hidden', !d.unread);
    badge.textContent = d.unread > 99 ? '99+' : d.unread;
  }
  const fresh = (d.events || []).filter(ev => ev.id > _evMaxSeen && !ev.read);
  const maxId = Math.max(_evMaxSeen, ...(d.events || []).map(ev => ev.id));
  if (maxId > _evMaxSeen) _evMaxSeen = maxId;
  // Первый опрос только выравнивает watermark и ничего не показывает — обновление страницы не должно выплёвывать все исторические непрочитанные
  if (!_evPrimed) { _evPrimed = true; return; }
  fresh.slice(0, 3).reverse().forEach(ev => { toast(ev); sysNotify(ev); });
}

function toast(ev) {
  const box = document.getElementById('toasts');
  if (!box) return;
  const { html } = evParts(ev);
  const el = document.createElement('div');
  el.className = 'toast bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 px-4 py-3 text-xs flex items-start gap-2';
  el.innerHTML = `${avatar(ev.actor || 'xs', 'sm')}<div class="min-w-0 flex-1">${html}<div class="text-[10.5px] text-slate-400 mt-0.5">${relTime(ev)}</div></div>
    <button class="toast-x text-slate-300 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800 rounded px-1 shrink-0">✕</button>`;
  box.appendChild(el);
  el.querySelector('.toast-x').addEventListener('click', () => el.remove());
  setTimeout(() => el.remove(), 8000);
}

// Web Notifications существуют только в secure context (под интранетным http API нет, D10).
// Это разделение по возможностям: базовая линия = колокольчик + toast; системные уведомления только при HTTPS-деплое, вход — в выпадашке колокольчика.
function sysNotify(ev) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  if (!document.hidden) return; // Когда страница на переднем плане, toast уже достаточен — не тревожим дважды
  const n = new Notification('консоль xskill', { body: evParts(ev).plain, tag: 'xskill-ev-' + ev.id });
  n.onclick = () => { window.focus(); if (ev.skill) location.hash = 'skill/' + encodeURIComponent(ev.skill); n.close(); };
}
function updateSysNotifBtn() {
  const b = document.getElementById('bell-sysnotif');
  if (!b) return;
  b.classList.remove('hidden');
  if (!('Notification' in window)) { b.textContent = 'Системные уведомления требуют HTTPS'; b.disabled = true; return; }
  if (Notification.permission === 'granted') { b.textContent = '✓ Системные уведомления включены'; b.disabled = true; }
  else if (Notification.permission === 'denied') { b.textContent = 'Системные уведомления отклонены браузером'; b.disabled = true; }
  else {
    b.textContent = 'Включить системные уведомления'; b.disabled = false;
    b.onclick = () => Notification.requestPermission().then(updateSysNotifBtn);
  }
}

async function openBell() {
  const dd = document.getElementById('bell-dd');
  dd.classList.remove('hidden');
  updateSysNotifBtn();
  const list = document.getElementById('bell-list');
  let d;
  try { d = await j('/api/v1/dashboard/events?scope=me&limit=20'); }
  catch (e) { list.innerHTML = `<span class="text-[11px] text-rose-600 dark:text-rose-300 px-1">${esc(e.message)}</span>`; return; }
  list.innerHTML = (d.events || []).map(ev => `
    <div class="px-2 py-2 rounded-lg ${ev.read ? '' : 'bg-teal-50/40 dark:bg-teal-950/40'} hover:bg-slate-50 dark:hover:bg-slate-800 text-xs flex items-start gap-2">
      ${avatar(ev.actor || 'xs', 'sm')}
      <div class="min-w-0 flex-1">${evParts(ev).html}
        <div class="text-[10.5px] text-slate-400 mt-0.5">${relTime(ev)}</div></div>
    </div>`).join('') || '<div class="text-[11px] text-slate-400 px-1 py-2">Уведомлений пока нет</div>';
  const maxId = Math.max(0, ...(d.events || []).map(ev => ev.id));
  if (maxId) {
    await jpost('/api/v1/dashboard/events/read', { last_id: maxId }).catch(() => {});
    const badge = document.getElementById('bell-badge');
    if (badge) badge.classList.add('hidden');
  }
}
document.getElementById('bell-btn').addEventListener('click', e => {
  e.stopPropagation();
  const dd = document.getElementById('bell-dd');
  if (dd.classList.contains('hidden')) openBell().catch(console.error);
  else dd.classList.add('hidden');
});
document.addEventListener('click', e => {
  const dd = document.getElementById('bell-dd');
  if (dd && !dd.classList.contains('hidden') && !e.target.closest('#bell-wrap')) dd.classList.add('hidden');
});
// push-edit «смотреть diff»: после перехода на страницу навыка льём diff, на который ссылается эта ветка, в зону предпросмотра
document.addEventListener('click', async e => {
  const ed = e.target.closest('.ev-diff');
  if (!ed) return;
  location.hash = 'skill/' + encodeURIComponent(ed.dataset.skill);
  for (let i = 0; i < 20; i++) { // Ждём, пока openSkill отрендерит контейнер предпросмотра
    await new Promise(r => setTimeout(r, 250));
    const pv = document.getElementById('skill-preview');
    if (pv) {
      pv.innerHTML = '<span class="text-slate-400 text-xs">Загрузка diff правок…</span>';
      try {
        const r = await j('api/v1/dashboard/skill/' + encodeURIComponent(ed.dataset.skill) + '/diff?sha=' + encodeURIComponent(ed.dataset.sha));
        pv.innerHTML = renderDiff(r.diff);
      } catch (err) { pv.innerHTML = `<span class="text-rose-600 dark:text-rose-300 text-xs">${esc(err.message)}</span>`; }
      pv.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      return;
    }
  }
});

// ── Лента мировых сообщений (постранично треугольными стрелками, по 5 на страницу; различаем свои/чужие) ──────────────
function dayLabel(d) {
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const day = new Date(d); day.setHours(0, 0, 0, 0);
  const diff = Math.round((today - day) / 86400000);
  return diff <= 0 ? 'сегодня' : diff === 1 ? 'вчера' : `${day.getMonth() + 1}-${String(day.getDate()).padStart(2, '0')}`;
}
function paintFeedPage() {
  const el = document.getElementById('world-feed');
  if (!el) return;
  const pages = _feedPages.length;
  const sum = document.getElementById('feed-sum');
  const lab = document.getElementById('feed-page-label');
  const up = document.getElementById('feed-up');
  const down = document.getElementById('feed-down');
  if (!pages) {
    el.innerHTML = '<span class="text-slate-400 text-xs">Событий команды пока нет</span>';
    if (sum) sum.textContent = '';
    if (lab) lab.textContent = '0/0';
    if (up) up.disabled = true;
    if (down) down.disabled = true;
    return;
  }
  if (_feedPage >= pages) _feedPage = pages - 1;
  if (_feedPage < 0) _feedPage = 0;
  const evs = _feedPages[_feedPage] || [];
  let lastDay = null;
  el.innerHTML = '';
  evs.forEach(ev => {
    const dl = dayLabel(evDate(ev));
    if (dl !== lastDay) {
      el.insertAdjacentHTML('beforeend', `<div class="text-[10.5px] text-slate-400 font-medium mt-2.5 mb-1 first:mt-0">${esc(dl)}</div>`);
      lastDay = dl;
    }
    const mine = IDENT && ev.actor === IDENT.user;
    const ring = mine ? 'ring-teal-200 dark:ring-teal-800 bg-teal-50/40 dark:bg-teal-950/40' : 'ring-slate-100 dark:ring-slate-800';
    el.insertAdjacentHTML('beforeend', `
      <div class="flex items-start gap-2.5 px-3 py-2 rounded-xl ring-1 ${ring} hover:bg-slate-50 dark:hover:bg-slate-800 mb-1 text-xs">
        ${avatar(ev.actor || 'xs', 'sm')}
        <div class="min-w-0 flex-1">${evParts(ev).html}</div>
        <span class="text-[10.5px] text-slate-400 shrink-0" title="${esc(ev.ts)} UTC">${relTime(ev)}</span>
      </div>`);
  });
  const shownFrom = _feedPage * FEED_PAGE + 1;
  const shownTo = shownFrom + evs.length - 1;
  if (sum) sum.textContent = evs.length ? `${shownFrom}–${shownTo}` : '';
  if (lab) lab.textContent = `${_feedPage + 1}/${_feedExhausted ? pages : (pages + '+')}`;
  if (up) up.disabled = _feedPage === 0;
  if (down) down.disabled = _feedPage >= pages - 1 && _feedExhausted;
}
async function ensureFeedPage(idx) {
  while (_feedPages.length <= idx && !_feedExhausted) {
    const q = '/api/v1/dashboard/events?scope=world&limit=' + FEED_PAGE
      + (_feedBefore ? '&before_id=' + _feedBefore : '');
    const d = await j(q);
    const evs = d.events || [];
    if (!evs.length) { _feedExhausted = true; break; }
    _feedPages.push(evs);
    _feedBefore = evs[evs.length - 1].id;
    if (evs.length < FEED_PAGE) _feedExhausted = true;
  }
}
async function loadWorldFeed() {
  const el = document.getElementById('world-feed');
  if (!el || !IDENT) return;
  _feedPages = [];
  _feedPage = 0;
  _feedBefore = null;
  _feedExhausted = false;
  try {
    await ensureFeedPage(0);
    paintFeedPage();
  } catch (e) {
    el.innerHTML = `<span class="text-[11px] text-rose-600 dark:text-rose-300">${esc(e.message)}</span>`;
  }
}
document.getElementById('feed-up')?.addEventListener('click', () => {
  _feedPage--;
  paintFeedPage();
});
document.getElementById('feed-down')?.addEventListener('click', async () => {
  try {
    await ensureFeedPage(_feedPage + 1);
    if (_feedPages[_feedPage + 1]) _feedPage++;
    paintFeedPage();
  } catch (e) { console.error(e); }
});

// ── Scatter профилей (схема ③): проекция t-SNE (сохраняет окрестности, разделение кластеров заметно лучше линейного PCA), атомы = точки, окрашенные по кластеру, центры = ◆, навык = ▲ ──
const CLUSTER_COLORS = ['var(--ui-chart-teal)', 'var(--ui-chart-indigo)', '#f59e0b', '#f43f5e', 'var(--ui-chart-sky)'];
function scScale(pts, W, H, pad) {
  const xs = pts.map(p => p.x), ys = pts.map(p => p.y);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const sx = x1 > x0 ? (W - 2 * pad) / (x1 - x0) : 0, sy = y1 > y0 ? (H - 2 * pad) / (y1 - y0) : 0;
  return p => ({ x: pad + (sx ? (p.x - x0) * sx : (W - 2 * pad) / 2), y: pad + (sy ? (p.y - y0) * sy : (H - 2 * pad) / 2) });
}
// Выпуклая оболочка (монотонная цепь Andrew): для контурной обводки кластеров; число точек — десятки
function convexHull(pts) {
  if (pts.length < 3) return pts.slice();
  const s = pts.slice().sort((a, b) => a.x - b.x || a.y - b.y);
  const cross = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);
  const lower = [], upper = [];
  for (const p of s) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop();
    lower.push(p);
  }
  for (const p of s.reverse()) {
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop();
    upper.push(p);
  }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}
// Алгоритм снижения размерности scatter: в URL-пути есть umap → по умолчанию UMAP (подпуть dashboarddemoumap), иначе t-SNE.
// Кнопка переключения на странице в реальном времени меняет эту переменную и перерисовывает — на одних и тех же данных наглядно сравниваем две проекции.
let SCATTER_METHOD = location.pathname.includes('umap') ? 'umap' : 'tsne';
let _lastProfileUid = null;
const METHOD_LABEL = { tsne: 't-SNE', umap: 'UMAP' };
async function openUserProfile(uid, isRetry) {
  _lastProfileUid = uid;
  const box = document.getElementById('user-profile');
  if (!box) return;
  box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-slate-400">Загрузка профиля ${esc(uid)}…</div>`;
  let d;
  try { d = await j('api/v1/dashboard/user/' + encodeURIComponent(uid) + '/scatter?method=' + SCATTER_METHOD); }
  catch (e) {
    box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-slate-400 text-xs">${esc(uid)}:${esc(e.message)}</div>`;
    return;
  }
  // #106: эндпоинт только на чтение: если не материализовано — приходит pending, показываем заглушку и через 5s автоматически повторяем один раз (сложного опроса не делаем).
  if (d && d.status === 'pending') {
    box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5 text-slate-400 text-xs">Пересчёт проекции профиля ${esc(uid)}…${isRetry ? '' : '(обновится через пару секунд)'}</div>`;
    if (!isRetry) setTimeout(() => { if (_lastProfileUid === uid) openUserProfile(uid, true).catch(console.error); }, 5000);
    return;
  }
  if (!(d.points || []).length) {
    box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
      <h2 class="font-semibold text-sm">Профиль интересов ${esc(uid)}</h2>
      <div class="mt-2 text-xs text-slate-400">${esc(d.note || 'Нет атомов для проекции')}</div></div>`;
    return;
  }
  const W = 680, H = 400, pad = 34;
  const all = [...d.points, ...(d.centers || []), ...(d.skills || [])];
  const sc = scScale(all, W, H, pad);
  // Обводка кластеров: для кластера ≥3 точек рисуем контур выпуклой оболочки (полупрозрачная заливка + обводка цветом кластера) — группы узнаваемы с одного взгляда
  const byCluster = {};
  d.points.forEach(p => { (byCluster[p.cluster] = byCluster[p.cluster] || []).push(sc(p)); });
  const hullEls = Object.entries(byCluster).map(([cl, pts]) => {
    const hull = convexHull(pts);
    if (hull.length < 3) return '';
    const col = CLUSTER_COLORS[cl % CLUSTER_COLORS.length];
    const cx = hull.reduce((s, p) => s + p.x, 0) / hull.length;
    const cy = hull.reduce((s, p) => s + p.y, 0) / hull.length;
    const path = hull.map((p, i) => {  // Отбрасываем наружу от центроида на 12px — контур не липнет к точкам
      const dx = p.x - cx, dy = p.y - cy, m = Math.sqrt(dx * dx + dy * dy) || 1;
      const x = p.x + dx / m * 12, y = p.y + dy / m * 12;
      return `${i ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`;
    }).join(' ') + ' Z';
    return `<path class="sc-hull" d="${path}" fill="${col}" fill-opacity="0.07"
      stroke="${col}" stroke-opacity="0.45" stroke-width="1.5" stroke-linejoin="round" stroke-dasharray="5 4"/>`;
  }).join('');
  const ptEls = d.points.map(p => {
    const c = sc(p), col = CLUSTER_COLORS[p.cluster % CLUSTER_COLORS.length];
    return `<circle class="sc-pt atom-jump cursor-pointer" data-atom="${esc(p.atom_id)}"
      data-tip="${esc(p.atom_id)}|${esc(p.summary)}|${p.ux != null ? esc(p.ux) : '—'}"
      cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="5" fill="${col}" fill-opacity="0.72"/>`;
  }).join('');
  // Центры интереса: 💡 + теги кластера прямо на графике (слова из tag-словаря — с одного взгляда понятно, что это за кластер)
  const labByCluster = Object.fromEntries((d.clusters || []).map(cl => [cl.cluster, cl.label]));
  const ctEls = (d.centers || []).map(ct => {
    const c = sc(ct), col = CLUSTER_COLORS[ct.cluster % CLUSTER_COLORS.length];
    const lab = labByCluster[ct.cluster] || `кластер ${ct.cluster}`;
    return `<g class="sc-center">
      <circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="11" fill="${col}" fill-opacity="0.14" stroke="${col}" stroke-width="1.5"/>
      <text x="${c.x.toFixed(1)}" y="${(c.y + 4.5).toFixed(1)}" font-size="12" text-anchor="middle">💡</text>
      <text x="${c.x.toFixed(1)}" y="${(c.y + 26).toFixed(1)}" font-size="10.5" font-weight="700" fill="${col}" text-anchor="middle">${esc(lab)}</text>
      <title>Центр интересов · ${esc(lab)}</title></g>`;
  }).join('');
  const skEls = (d.skills || []).map(s => {
    const c = sc(s);
    const short = s.name.length > 14 ? s.name.slice(0, 13) + '…' : s.name;
    const hub = s.source === 'skillhub';         // Отличие стороннего навыка: янтарный ▲ + tooltip с меткой «сторонний»
    const fill = hub ? 'var(--ui-chart-amber)' : 'var(--ui-slate-900)';
    const tip = `${hub ? 'сторонний ' : ''}SKILL: ${esc(s.name)} · срабатываний ${esc(s.use_count)}`;
    return `<g class="skill-jump cursor-pointer" data-skill="${esc(s.name)}">
      <path d="M${c.x.toFixed(1)} ${(c.y - 7).toFixed(1)} l6.2 11 h-12.4 z" fill="${fill}"><title>${tip}</title></path>
      <text x="${c.x.toFixed(1)}" y="${(c.y + 17).toFixed(1)}" font-size="9.5" font-weight="600" fill="var(--ui-slate-700)" text-anchor="middle">SKILL:${esc(short)}</text></g>`;
  }).join('');
  const legend = (d.clusters || []).map(cl =>
    `<span class="inline-flex items-center gap-1 text-[11px] font-medium" style="color:${CLUSTER_COLORS[cl.cluster % CLUSTER_COLORS.length]}">💡${esc(cl.label)}</span>`).join('');
  const cur = d.method || SCATTER_METHOD;
  const seg = ['tsne', 'umap'].map(m =>
    `<button class="scatter-method px-2 py-0.5 rounded-md text-[11px] font-medium ${m === cur ? 'bg-teal-600 text-white' : 'text-slate-500 dark:text-slate-400 hover:bg-slate-50 dark:hover:bg-slate-800'}" data-method="${m}">${METHOD_LABEL[m]}</button>`).join('');
  box.innerHTML = `<div class="bg-white dark:bg-slate-900 rounded-2xl ring-1 ring-slate-200 dark:ring-slate-700 p-5">
    <div class="flex items-baseline justify-between flex-wrap gap-2">
      <h2 class="font-semibold text-sm flex items-center gap-2">${avatar(uid)} Профиль интересов ${esc(uid)}
        <span class="font-normal text-[11px] text-slate-400">${METHOD_LABEL[cur]} 2D-проекция · наведение — превью атома, клик — детали</span></h2>
      <div class="flex gap-3 flex-wrap items-center">
        <span class="inline-flex items-center gap-1 ring-1 ring-slate-200 dark:ring-slate-700 rounded-lg px-1 py-0.5">${seg}</span>
        ${legend}
        <span class="inline-flex items-center gap-1.5 text-[11px] text-slate-600 dark:text-slate-300"><svg width="11" height="11"><path d="M5.5 1 l4.5 8 h-9 z" fill="var(--ui-slate-900)"/></svg>SKILL: имя навыка</span></div>
    </div>
    <svg viewBox="0 0 ${W} ${H}" class="w-full mt-2" style="max-height:440px" id="scatter-svg">
      <rect x="0" y="0" width="${W}" height="${H}" rx="14" fill="var(--ui-slate-50)"/>
      ${hullEls}${ptEls}${ctEls}${skEls}
    </svg>
    <div class="text-[10.5px] text-slate-400 mt-1.5">Профиль обновлён ${fdate(d.updated_at)} · ${d.sampled ? `показано ${d.shown}/${d.total} атомов (стратифицированная выборка по центрам интересов)` : `${d.points.length} точек атомов`}${(d.skills || []).length ? '' : ' · индекс векторов навыков отсутствует, ▲ не показывается'}</div>
  </div>`;
  box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}
// Переключение алгоритма scatter: t-SNE ↔ UMAP — перерисовка тех же данных другим алгоритмом снижения размерности
document.addEventListener('click', e => {
  const btn = e.target.closest && e.target.closest('.scatter-method');
  if (!btn || btn.dataset.method === SCATTER_METHOD) return;
  SCATTER_METHOD = btn.dataset.method;
  if (_lastProfileUid) openUserProfile(_lastProfileUid).catch(console.error);
});
// Карточка предпросмотра при hover на scatter (кастомный tooltip, следует за мышью)
document.addEventListener('mousemove', e => {
  const tip = document.getElementById('scatter-tip');
  if (!tip) return;
  const pt = e.target.closest && e.target.closest('.sc-pt');
  if (!pt) { tip.classList.add('hidden'); return; }
  const [aid, summary, uxv] = (pt.dataset.tip || '').split('|');
  tip.innerHTML = `<div class="font-mono text-[10px] text-slate-400">${esc(aid)}</div>
    <div class="mt-0.5">${esc(summary) || '—'}</div>
    <div class="mt-0.5 text-slate-400">ux ${esc(uxv)}</div>`;
  tip.style.left = (e.clientX + 14) + 'px';
  tip.style.top = (e.clientY + 14) + 'px';
  tip.classList.remove('hidden');
});

// ── Graph кластеризации профилей admin (рукописный force-directed, пользователей — десятки) ──────
function forceLayout(nodes, edges, W, H) {
  const n = nodes.length;
  nodes.forEach((nd, i) => {  // Детерминированная инициализация: круговое расположение (без случайности, layout воспроизводим)
    const a = i / n * 2 * Math.PI;
    nd.x = W / 2 + Math.cos(a) * Math.min(W, H) / 3.4;
    nd.y = H / 2 + Math.sin(a) * Math.min(W, H) / 3.4;
  });
  const at = Object.fromEntries(nodes.map((nd, i) => [nd.user, i]));
  const ITER = 260, K = 100;
  for (let it = 0; it < ITER; it++) {
    const t = 1 - it / ITER;
    const fx = new Array(n).fill(0), fy = new Array(n).fill(0);
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {  // Отталкивание
      const dx = nodes[i].x - nodes[j].x, dy = nodes[i].y - nodes[j].y;
      const d2 = dx * dx + dy * dy || 1, d = Math.sqrt(d2);
      const f = K * K / d2 * 6;
      fx[i] += dx / d * f; fy[i] += dy / d * f;
      fx[j] -= dx / d * f; fy[j] -= dy / d * f;
    }
    edges.forEach(e2 => {  // Пружина: чем выше схожесть, тем короче идеальное ребро
      const i = at[e2.source], j2 = at[e2.target];
      if (i == null || j2 == null) return;
      const dx = nodes[j2].x - nodes[i].x, dy = nodes[j2].y - nodes[i].y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const ideal = K * (1.7 - e2.sim);
      const f = (d - ideal) * 0.05;
      fx[i] += dx / d * f; fy[i] += dy / d * f;
      fx[j2] -= dx / d * f; fy[j2] -= dy / d * f;
    });
    nodes.forEach((nd, i) => {  // Стягивание к центру + отжиг шага
      fx[i] += (W / 2 - nd.x) * 0.015; fy[i] += (H / 2 - nd.y) * 0.015;
      const cap = 8 * t + 0.5, m = Math.sqrt(fx[i] * fx[i] + fy[i] * fy[i]) || 1;
      nd.x += fx[i] / m * Math.min(m, cap);
      nd.y += fy[i] / m * Math.min(m, cap);
      nd.x = Math.max(40, Math.min(W - 40, nd.x));
      nd.y = Math.max(28, Math.min(H - 28, nd.y));
    });
  }
}
async function loadClusterGraph() {
  const el = document.getElementById('cluster-graph');
  if (!el || !IDENT || IDENT.role !== 'admin') return;
  let g;
  try { g = await j('/api/v1/dashboard/admin/cluster-graph'); }
  catch (e) { el.innerHTML = `<span class="text-slate-400 text-xs">${esc(e.message)}</span>`; return; }
  if (!(g.nodes || []).length) { el.innerHTML = '<span class="text-slate-400 text-xs">Профилей пользователей пока нет</span>'; return; }
  const W = 680, H = 380;
  forceLayout(g.nodes, g.edges || [], W, H);
  const at = Object.fromEntries(g.nodes.map(nd => [nd.user, nd]));
  const edgeEls = (g.edges || []).map(e2 => {
    const a = at[e2.source], b = at[e2.target];
    const wpx = 1.5 + (e2.sim - g.threshold) / Math.max(0.001, 1 - g.threshold) * 6;
    const tipTxt = `Схожесть ${e2.sim}${e2.common_tags.length ? ' · общие теги:' + e2.common_tags.join('/') : ''}${e2.common_skills.length ? ' · общие навыки:' + e2.common_skills.join('/') : ''}`;
    return `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}"
      stroke="#5eead4" stroke-width="${wpx.toFixed(1)}" stroke-linecap="round" class="cursor-help"><title>${esc(tipTxt)}</title></line>`;
  }).join('');
  const maxAtoms = Math.max(1, ...g.nodes.map(nd => nd.atoms));
  const nodeEls = g.nodes.map(nd => {
    const r = 10 + Math.sqrt(nd.atoms / maxAtoms) * 14;
    const fill = nd.isolated ? 'var(--ui-chart-cold)' : 'var(--ui-chart-node)';
    const tipTxt = `${nd.user} · ${nd.atoms} атомов${nd.top_tags.length ? ' · ' + nd.top_tags.join('/') : ''}${nd.isolated ? ' · холодный старт (нет похожих пользователей)' : ''}`;
    return `<g class="cg-node cursor-pointer" data-user="${esc(nd.user)}">
      <circle cx="${nd.x.toFixed(1)}" cy="${nd.y.toFixed(1)}" r="${r.toFixed(1)}" fill="${fill}" fill-opacity="0.88"><title>${esc(tipTxt)}</title></circle>
      <text x="${nd.x.toFixed(1)}" y="${(nd.y + 4).toFixed(1)}" font-size="10" fill="#fff" text-anchor="middle" font-weight="600">${esc(String(nd.user).slice(0, 2))}</text>
      <text x="${nd.x.toFixed(1)}" y="${(nd.y + r + 12).toFixed(1)}" font-size="9.5" fill="${nd.isolated ? 'var(--ui-slate-400)' : 'var(--ui-slate-600)'}" text-anchor="middle">${esc(nd.user)}${nd.isolated ? ' · холодный старт' : ''}</text>
    </g>`;
  }).join('');
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="w-full" style="max-height:420px">
    <rect x="0" y="0" width="${W}" height="${H}" rx="14" fill="var(--ui-slate-50)"/>${edgeEls}${nodeEls}</svg>
    <div class="text-[10.5px] text-slate-400 mt-1.5">Клик по узлу — проекция профиля пользователя · порог рёбер ${g.threshold}</div>`;
}
document.addEventListener('click', e => {
  const nd = e.target.closest('.cg-node');
  if (!nd) return;
  location.hash = '#users';
  openUserProfile(nd.dataset.user).catch(console.error);
});

// ── Страница «Загрузка»: внешние ссылки и кнопка wheel ─────────────────
// В index.html намеренно нет href="http…" — политика «zero external
// references» (tests/test_dashboard_frontend_smoke.py, air-gapped-среда).
// Внешние URL проставляются здесь; это click-only ссылки, фоновых запросов
// они не делают. Wheel-кнопка использует _fix() — тот же префикс развёртывания,
// что и у fetch (например /xskill за nginx).
const EXT_LINKS = {
  // __XSKILL_WIKI_BASE__ подставляется роутером при раздаче /app.js: JSON-строка
  // из dashboard.docs_wiki_base config.yaml сервера ('' — если не задан, ссылки
  // деградируют в подсказку). Внутренние адреса wiki в репозитории не
  // захардкожены (политика безопасности).
  wiki_lib: __XSKILL_WIKI_BASE__ ? __XSKILL_WIKI_BASE__ + '/pages/viewpage.action?pageId=62696762' : null,
  wiki_client: __XSKILL_WIKI_BASE__ ? __XSKILL_WIKI_BASE__ + '/pages/viewpage.action?pageId=62697122' : null,
  github: 'https://github.com/akrasnov87/xskill',
};
function initDownloadPage() {
  document.querySelectorAll('[data-extlink]').forEach((a) => {
    const url = EXT_LINKS[a.dataset.extlink];
    if (!url) {
      a.removeAttribute('href');
      a.title = 'Адрес не настроен на сервере (dashboard.docs_wiki_base в config.yaml)';
      return;
    }
    a.href = url;
    a.target = '_blank';
    a.rel = 'noopener';
  });
  const wheel = document.getElementById('dl-wheel');
  if (wheel) wheel.href = _fix('/api/v1/dashboard/download/wheel');
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initDownloadPage);
} else {
  initDownloadPage();
}
