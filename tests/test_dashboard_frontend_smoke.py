"""test_dashboard_frontend_smoke.py —— 前端壳与取数脚本静态冒烟"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

STATIC = Path("src/xskill/dashboard/static")


def test_index_references_appjs_and_sections():
    """壳页面引用取数脚本，且五个分区容器齐全。"""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "app.js" in html
    assert 'id="pg-overview"' in html   # 分区容器存在
    for pg in ("pg-skills", "pg-traj", "pg-users", "pg-canary"):
        assert f'id="{pg}"' in html


def test_index_is_fully_vendored():
    """零外联：内网 headless 环境不允许任何会发起网络请求的外部引用。

    Tailwind 用构建期编译产物内联进 <style id="twcss">（后端只服务 / 与
    /app.js 两个路径，单独的 css 文件会 404，见 static/BUILD.md）。
    minified CSS 里的 MIT license 注释含 URL，不算外部引用。
    """
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for pat in ('src="http', "src='http", 'href="http', "href='http",
                "url(http", "@import"):
        assert pat not in html, f"external reference found: {pat}"
    assert "cdn.jsdelivr" not in html          # 旧 Tabler CDN 已移除
    assert 'id="twcss"' in html                # Tailwind 编译产物内联锚点
    assert "tailwindcss" in html               # 内联的确是编译产物


def test_appjs_fetches_overview_endpoint():
    """取数脚本以相对路径 fetch 核心端点。"""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    # 前端 fetch 用相对路径(去前导 /)以支持经 nginx 子路径反代；断言不带前导
    # 斜杠，对相对/绝对两种写法都成立。
    assert "api/v1/dashboard/overview" in js
    assert "api/v1/dashboard/by-domain" in js


def test_avg_atoms_display_uses_metric_nullability():
    js = (STATIC / "app.js").read_text(encoding="utf-8")

    assert "o.avg_atoms_per_traj != null" in js
    assert "o.trajs > 0 ? o.avg_atoms_per_traj" not in js


def test_avg_atoms_display_behavior_executes_load_overview():
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(
  {json.dumps(str(STATIC / "app.js"))},
  'utf8',
);
const end = source.indexOf('async function loadRates()');
if (end < 0) throw new Error('loadRates marker missing');
const overviewSource = source.slice(0, end)
  + '\\nthis.loadOverviewForTest = loadOverview;';

async function renderAverage(trajs, average) {{
  const elements = Object.create(null);
  const document = {{
    querySelectorAll(selector) {{
      if (!elements[selector]) {{
        let text = '';
        const element = {{}};
        Object.defineProperty(element, 'textContent', {{
          get() {{ return text; }},
          set(value) {{ text = String(value); }},
        }});
        elements[selector] = [element];
      }}
      return elements[selector];
    }},
    getElementById() {{ return null; }},
  }};
  const fetch = async url => ({{
    ok: true,
    status: 200,
    json: async () => url.endsWith('/overview')
      ? {{
          trajs,
          atoms: 0,
          avg_atoms_per_traj: average,
          avg_ux: null,
          ux_n: 0,
          retry_rate: 0,
          filtered: 0,
          success_rate: 0,
          price_health: null,
        }}
      : {{ stages: {{ done: 0, error: 0 }} }},
  }});
  const context = vm.createContext({{
    document,
    fetch,
    location: {{ pathname: '/' }},
    console: {{ error() {{}} }},
  }});
  vm.runInContext(overviewSource, context);
  await context.loadOverviewForTest();
  return elements['[data-m="overview.avg_atoms_per_traj"]'][0].textContent;
}}

(async () => {{
  const rendered = [];
  rendered.push(await renderAverage(8, null));
  rendered.push(await renderAverage(8, 0));
  rendered.push(await renderAverage(0, 2.75));
  process.stdout.write(JSON.stringify(rendered));
}})().catch(error => {{
  console.error(error);
  process.exit(1);
}});
"""
    result = subprocess.run(
        ["node", "-e", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert json.loads(result.stdout) == ["—", "0", "2.75"]


def test_avg_atoms_tooltip_describes_matching_split_scope():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    adjacent_hint = re.search(
        r'data-m="overview\.avg_atoms_per_traj"[^>]*>[^<]*</span>\s*'
        r'<span class="hint" title="([^"]+)">ⓘ</span>',
        html,
    )

    assert adjacent_hint is not None
    assert adjacent_hint.group(1) == (
        "Сумма атомов успешно разделённых траекторий ÷ число успешно разделённых траекторий."
    )


def test_appjs_routes_skillhub_detail_by_source():
    """技能详情按 source 分流：三方(skillhub)技能调 skillhub ux 端点，
    自产技能不受影响。断言存在 source==='skillhub' 分支与 skillhub ux
    端点调用（版本聚合 + 关联原子）。"""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    # 基于 source 的分流判定
    assert "source === 'skillhub'" in js
    assert "s.source === 'native'" in js
    # 调三方 ux 端点(版本聚合分)与关联原子端点，而非自产 detail
    assert "dashboard/skillhub/" in js
    assert "/ux?days=" in js
    assert "/ux/atoms?days=" in js


def test_admin_drawer_separates_current_push_from_history():
    """当前推送不回退成历史总数；历史曝光独立按需分页。"""
    js = (STATIC / "app.js").read_text(encoding="utf-8")

    assert "u.current_slots != null ? u.current_slots : '—'" in js
    assert "u.current_slots != null ? u.current_slots : u.exposures" not in js
    assert "adm-history-toggle" in js
    assert "async function loadAdminRecommendationHistory(" in js
    assert "/recommendations?offset=" in js
    assert "по времени первого показа, по убыванию" in js
    assert "adm-history-page" in js


def test_pipeline_log_scroll_is_sticky_not_forced():
    """#178: 流水线日志仅在贴底时跟随；pmStartLog 用 kind/name 比较，避免抽屉重渲染重启轮询。"""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "function pmLogNearBottom(" in js
    assert "if (stickBottom) log.scrollTop = log.scrollHeight" in js
    # 禁止无条件贴底（旧逻辑）
    assert re.search(
        r"if \(r\.truncated\).*?\n\s*log\.scrollTop = log\.scrollHeight",
        js,
        re.S,
    ) is None
    assert "pmLogKey.kind === kind && pmLogKey.name === name" in js
    assert "сбои реверса" in js
    assert "reverse_sync" in js
    # 抽屉重渲染后恢复滚动
    assert "stickBottom ? newLog.scrollHeight : savedScroll" in js


def test_pm_log_near_bottom_behavior():
    """pmLogNearBottom：贴底/上滚两种姿态。"""
    script = f"""
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync({json.dumps(str(STATIC / "app.js"))}, 'utf8');
const start = source.indexOf('function pmLogNearBottom(');
const end = source.indexOf('function pmRenderDrawer(');
if (start < 0 || end < 0) throw new Error('pmLogNearBottom marker missing');
const context = vm.createContext({{}});
vm.runInContext(source.slice(start, end) + '\\nthis.pmLogNearBottom = pmLogNearBottom;', context);
const near = context.pmLogNearBottom;
const bottom = {{ scrollHeight: 1000, scrollTop: 920, clientHeight: 80 }};
const mid = {{ scrollHeight: 1000, scrollTop: 200, clientHeight: 80 }};
process.stdout.write(JSON.stringify([near(null), near(bottom), near(mid)]));
"""
    result = subprocess.run(
        ["node", "-e", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert json.loads(result.stdout) == [True, True, False]


def test_download_section_wired():
    """Раздел «Загрузка»: пункт навигации, контейнер, wheel-кнопка, внешние ссылки через JS."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="pg-download"' in html          # контейнер секции
    assert 'data-pg="download"' in html        # пункт навигации
    assert 'id="dl-wheel"' in html             # кнопка скачивания wheel
    assert 'data-extlink="wiki_client"' in html
    # политика «ноль внешних ссылок» в index.html соблюдается (её проверяет
    # test_index_is_fully_vendored) — внешние URL и путь wheel проставляет app.js
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "download:" in js                                       # запись NAMES
    assert "_fix('/api/v1/dashboard/download/wheel')" in js        # кнопка wheel
    assert "EXT_LINKS" in js                                       # внешние ссылки


def test_pipeline_client_tasks_merged_into_main_lanes():
    """Клиентские задачи слиты в основные ленты: отдельные рейки убраны,
    карточки кликабельны по job_id, drawer клиентской задачи — без журнала."""
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    # старых отдельных рейек больше нет
    for gone in ("pmClientActivityLane", "pmClientEditLane", "pmClientClusterLane"):
        assert gone not in js, f"{gone} должна быть удалена"
    # новый механизм: кликабельные карточки, drawer по job_id, явная заметка
    # о том, что журнал клиентской задачи на сервере отсутствует
    assert "data-pm-cjob" in js
    assert "function pmRenderClientJobDrawer(" in js
    assert "журнал остаётся на машине клиента" in js
    # клиентские задачи входят в основные ленты и счётчики колонок
    assert "на клиентах ${cd.activeN}" in js
    assert "ждут клиента ${cd.queueN}" in js


def test_pipeline_client_lane_data_behavior():
    """pmClientLaneData / pmFindClientJob / pmRenderClientJobDrawer: карточки,
    атрибутика клиента, выделение выбранной, поиск и drawer-ветка."""
    script = """
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(__APPJS__, 'utf8');
const start = source.indexOf('const PM_CLIENT_STATE_RU');
const end = source.indexOf('function pmRenderStages(');
if (start < 0 || end < 0) throw new Error('client-lane markers missing');
const context = vm.createContext({
  esc: s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;'),
  pmAgeText: sec => Math.round(sec) + 's',
  pmStopLog() {},
  console: { error() {} },
});
vm.runInContext(
  'let pmSelected = null; let pmState = null;\\n'
  + source.slice(start, end)
  + '\\nthis.api = {'
  + ' pmClientLaneData, pmClientJobCard, pmFindClientJob, pmRenderClientJobDrawer,'
  + ' setSel(v) { pmSelected = v; },'
  + ' setState(v) { pmState = v; },'
  + ' getSel() { return pmSelected; } };',
  context,
);
const api = context.api;
const now = 1000000;
const state = {
  client_edit_jobs: {
    active: [
      { job_id: 'j1', skill_name: 'my_skill', state: 'leased', client: 'Ivan', owner: 'Maria', attempts: 1, branch: 'main' },
      { job_id: 'j2', skill_name: 'other', state: 'pending', client: null },
    ],
    recent: [{ job_id: 'j0', skill_name: 'done_skill', state: 'completed' }],
    by_client_completed: {},
  },
  client_cluster_jobs: { active: [], recent: [], by_client_completed: {} },
  client_activity: {
    generated_at: now,
    clients: [{
      client_id: 'c1', client: 'Ivan', offline: false, age: 1,
      payload: { split: { running: [{ job_id: 't1', started_ts: now - 60, label: 'traj-abc' }], queued: 2, completed_today: 5, atoms_today: 9 } },
    }],
  },
};
api.setState(state);
const out = {};
const edit = api.pmClientLaneData('edit', state);
out.editActive = edit.active.includes('data-pm-cjob="edit:j1"')
  && edit.active.includes('Ivan') && edit.active.includes('Maria')
  && edit.active.includes('в работе') && edit.active.includes('my_skill');
out.editActiveN = edit.activeN;
out.editQueue = edit.queue.includes('data-pm-cjob="edit:j2"') && edit.queue.includes('ждёт клиента');
out.editQueueN = edit.queueN;
out.editSummary = edit.summary.includes('в работе 1') && edit.summary.includes('ждут 1') && edit.summary.includes('готово 1');
const split = api.pmClientLaneData('split', state);
out.splitActiveN = split.activeN;
out.splitCard = split.active.includes('data-pm-cjob="split:c1:t1"')
  && split.active.includes('traj-abc') && split.active.includes('Ivan') && split.active.includes('60s');
out.splitSummary = split.summary.includes('1 онлайн') && split.summary.includes('2 в очереди') && split.summary.includes('5 трасс');
out.findEdit = api.pmFindClientJob('edit:j1') !== null;
out.findSplit = api.pmFindClientJob('split:c1:t1') !== null;
out.findMissing = api.pmFindClientJob('edit:nope') === null;
api.setSel({ cjob: 'edit:j1' });
out.selCard = api.pmClientJobCard(state.client_edit_jobs.active[0], 'edit').includes(' sel');
const dr = { className: '', innerHTML: '' };
api.pmRenderClientJobDrawer(dr);
out.drawer = dr.innerHTML.includes('my_skill') && dr.innerHTML.includes('Ivan')
  && dr.innerHTML.includes('журнал остаётся на машине клиента') && dr.innerHTML.includes('владелец');
api.setSel({ cjob: 'edit:gone' });
api.pmRenderClientJobDrawer(dr);
out.drawerGone = dr.innerHTML.includes('завершена') && api.getSel() === null;
process.stdout.write(JSON.stringify(out));
"""
    script = script.replace('__APPJS__', json.dumps(str(STATIC / "app.js")))
    result = subprocess.run(
        ["node", "-e", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert json.loads(result.stdout) == {
        "editActive": True, "editActiveN": 1,
        "editQueue": True, "editQueueN": 1, "editSummary": True,
        "splitActiveN": 1, "splitCard": True, "splitSummary": True,
        "findEdit": True, "findSplit": True, "findMissing": True,
        "selCard": True, "drawer": True, "drawerGone": True,
    }
