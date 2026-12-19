// W50 UI-B4′：设置页 3 组导航/搜索/手机首页、自动回退条与只读卡、ConfigBar Portal/Sheet 与负责人两态强切测试
// 在基线 d3cda3b7 上失败，在 UI-B4′ 代码上全部通过。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(ROOT, 'client', 'src', 'cv');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

test('UI-B4′ #1：settingsNav 将分页稳定组织为 4 组 8 页并生成手机首页摘要与诊断角标计数', async () => {
  const nav = await import('../client/src/cv/settingsNav.ts');
  const data = {
    tabs: [
      { key: 'config', label: '配置' },
      { key: 'workspace', label: '工作区' },
      { key: 'redaction', label: '脱敏' },
      { key: 'nodes', label: '设备' },
      { key: 'groups', label: '群聊' },
      { key: 'proxy', label: '代答' },
    ],
    feishu: '',
    worker_health: [{ name: 'web-pass', consecutive_failures: 2, backoff_seconds: 30, last_error: 'timeout' }],
    project_memory_health: { scanned: 5, over_waterline_count: 1, needs_archive_count: 2, flagged_count: 3, over_waterline: [], needs_archive: [] },
    auto_fallback: { enabled: true, retries: 3, harness: 'agy', model: 'gemini-4-neon', effort: 'medium', target_label: 'agy · gemini-4-neon · medium', editable: true, source: 'settings' },
    config: { summary: '新话题：Claude Opus 5.5', topic: { title: '新话题', rows: [] }, more: [] },
    groups: { summary: '3 个群 · 已启用 2', items: [] },
    nodes: { summary: '2 台设备', items: [] },
    proxy: { summary: '代答未开启', enabled: false, login_ok: true, rows: [], contacts: [] },
  };
  const tabs = nav.resolveSettingsTabs(data);
  assert.equal(tabs.length, 8, '标准部署应严格保持 8 个设置分页');
  assert.ok(tabs.some((t) => t.key === 'appearance'), '应自动补齐本地外观与配色分页');
  assert.ok(tabs.some((t) => t.key === 'council'), '应拆分出讨论室与容灾分页');
  assert.ok(tabs.some((t) => t.key === 'notifications'), '应拆分出提醒与静默分页');
  assert.ok(tabs.some((t) => t.key === 'channels'), '群聊/设备/代答应合并为 channels 分页');
  assert.ok(tabs.some((t) => t.key === 'diag'), '应补齐运行诊断独立分页');
  const groups = nav.buildSettingsNavGroups(tabs);
  assert.equal(groups.length, 4);
  assert.deepEqual(groups.map((g) => g.label), ['模型与对话', '提醒与外观', '工作环境', '连接与诊断']);
  assert.deepEqual(groups[0].items.map((i) => i.key), ['config', 'council']);
  assert.deepEqual(groups[1].items.map((i) => i.key), ['notifications', 'appearance']);
  assert.deepEqual(groups[2].items.map((i) => i.key), ['workspace', 'redaction']);
  assert.deepEqual(groups[3].items.map((i) => i.key), ['channels', 'diag']);
  assert.deepEqual(nav.canonicalSettingsTab('groups'), { tab: 'channels', sectionId: 'st-sec-groups' });
  assert.deepEqual(nav.canonicalSettingsTab('nodes'), { tab: 'channels', sectionId: 'st-sec-nodes' });
  assert.deepEqual(nav.canonicalSettingsTab('proxy'), { tab: 'channels', sectionId: 'st-sec-proxy' });
  assert.equal(nav.tabSummary(data, 'config', '默认'), '新话题：Claude Opus 5.5');
  assert.equal(nav.tabSummary(data, 'channels', '默认'), '3 个群 · 已启用 2 · 2 台设备 · 代答未开启');
  assert.equal(nav.diagAlertCount(data), 4);
  assert.match(nav.tabSummary(data, 'diag', '默认'), /4 项待关注提醒/u);
  assert.match(nav.tabSummary(data, 'council', '默认'), /自动切备已启用/u);
  assert.equal(nav.findNavGroupLabel(groups, 'redaction'), '工作环境');
  assert.equal(nav.findNavGroupLabel(groups, 'groups'), '连接与诊断');
  assert.equal(nav.findNavGroupLabel(groups, 'diag'), '连接与诊断');
});

test('UI-B4′ #2：settingsSearch 支持中英文多词实时过滤并命中讨论室、静默、自动切备、群聊设备代答与运行诊断页', async () => {
  const nav = await import('../client/src/cv/settingsNav.ts');
  const search = await import('../client/src/cv/settingsSearch.ts');
  const data = {
    tabs: [
      { key: 'config', label: '配置' },
      { key: 'workspace', label: '工作区' },
      { key: 'redaction', label: '脱敏' },
      { key: 'groups', label: '群聊' },
      { key: 'nodes', label: '设备' },
      { key: 'proxy', label: '代答' },
    ],
    feishu: '',
    auto_fallback: { enabled: true, retries: 3, harness: 'agy', model: 'gpt-6.3-astra', effort: 'high', target_label: 'agy · gpt-6.3-astra · high' },
    project_memory_health: { scanned: 2, over_waterline_count: 0, needs_archive_count: 0, flagged_count: 0, over_waterline: [], needs_archive: [] },
    config: {
      summary: '配置摘要',
      steward: { title: '幕僚长', rows: [{ key: 's_model', kind: 's_model', label: '模型', current: 'test', text: 'Test', options: [], editable: true }] },
      topic: { title: '新话题', rows: [{ key: 't_model', kind: 't_model', label: '模型', current: 'claude:opus', text: 'Opus 5.5', options: [], editable: true }] },
      council: { title: '多模型讨论室', preset: 'debate', mode: 'chatroom', models: [] },
      lane_quiet: { enabled: true, start: '09:30', end: '18:30', days: [1, 2, 3, 4, 5], tz: 'Asia/Shanghai' },
      more: [],
    },
    workspace: { summary: '2 个工作区', items: [{ name: 'covey', path: '/repo/covey', tags: [], note: '主仓库', used: 1 }], notes: true, note_length: 100 },
    groups: { summary: '1 个群', items: [{ key: 'g1', name: '研发协作群', space: '群聊', free: '只有你' }] },
    nodes: { summary: '2 台设备', items: [{ alias: 'rubrics', title: '数据机 rubrics', line: '在线', local: false }] },
    proxy: { summary: '代答已开启', enabled: true, login_ok: true, rows: [], contacts: [{ key: 'c1', name: '张三', kind: '私聊', from: '项目群', paused: false }] },
  };
  const tabs = nav.resolveSettingsTabs(data);
  const groups = nav.buildSettingsNavGroups(tabs);
  const idx = search.buildSettingsSearchIndex(data, groups);
  assert.equal(search.searchSettings(idx, '').length, 0);
  assert.ok(search.searchSettings(idx, '幕僚长 模型').some((h) => h.sectionId === 'st-sec-steward'));

  const quietHits = search.searchSettings(idx, '静默 副线');
  assert.ok(quietHits.length >= 1 && quietHits[0].tab === 'notifications' && quietHits[0].sectionId === 'st-sec-lane-quiet');

  const themeHits = search.searchSettings(idx, 'obsidian');
  assert.ok(themeHits.some((h) => h.tab === 'appearance'));

  const fbHits = search.searchSettings(idx, '自动切备');
  assert.ok(fbHits.some((h) => h.tab === 'council' && h.sectionId === 'st-sec-failover'));

  const groupHits = search.searchSettings(idx, '研发协作群');
  assert.ok(groupHits.some((h) => h.tab === 'channels' && h.sectionId === 'st-sec-groups'));

  const nodeHits = search.searchSettings(idx, 'rubrics');
  assert.ok(nodeHits.some((h) => h.tab === 'channels' && h.sectionId === 'st-sec-nodes'));

  const proxyHits = search.searchSettings(idx, '张三 代答');
  assert.ok(proxyHits.some((h) => h.tab === 'channels' && h.sectionId === 'st-sec-proxy'));

  const diagHits = search.searchSettings(idx, '水位 诊断');
  assert.ok(diagHits.some((h) => h.tab === 'diag' && h.sectionId === 'st-sec-diag-memory'));

  const runningHits = search.searchSettings(idx, '运行中 卡住');
  assert.ok(runningHits.some((h) => h.tab === 'diag' && h.sectionId === 'st-sec-diag-running'));

  const wsHits = search.searchSettings(idx, 'covey');
  assert.ok(wsHits.some((h) => h.tab === 'workspace'));

  // 回归：精简 config 快照缺少 topic 字段时不得抛 TypeError
  const partialIdx = search.buildSettingsSearchIndex(
    { tabs: [{ key: 'config', label: '配置' }], feishu: '', config: { summary: '', more: [], more_note: '', locked: '' } },
    groups,
  );
  assert.ok(Array.isArray(partialIdx) && partialIdx.length > 0);
});

test('UI-B4′ #3：popPlace 与 anchorPop 严格夹紧视口边界，避免贴边与溢出裁切', async () => {
  const P = await import('../client/src/cv/popPlace.ts');
  const placed = P.popPlace({ top: 760, left: 1180, width: 320 }, 900, 8, 8, 1440, 380);
  assert.equal(placed.width, 380);
  assert.equal(placed.left, 1440 - 8 - 380);
  assert.equal(placed.bottom, 900 - 760 + 8);
  assert.equal(placed.room, 760 - 8 - 8);

  const narrow = P.popPlace({ top: 200, left: -20, width: 500 }, 800, 8, 8, 360, 380);
  assert.ok(narrow.left >= 8 && narrow.left + narrow.width <= 352);

  const flipped = P.anchorPop({
    trigger: { left: 900, right: 980, top: 820, bottom: 860 },
    width: 320,
    height: 260,
    viewport: { width: 1000, height: 900 },
  });
  assert.equal(flipped.side, 'above');
  assert.ok(flipped.left >= 8 && flipped.left + flipped.width <= 992);
});

test('UI-B4′ #4：switchConfig 保留原 switchBlock 并提供负责人运行中两态切换纯函数校验', async () => {
  const S = await import('../client/src/cv/switchConfig.ts');
  const m = (key, extra = {}) => ({
    key, harness: key.split(':')[0], harness_title: key.split(':')[0], provider: '', provider_title: '自带', label: key,
    budgets: [{ value: 'high', text: '高' }, { value: 'low', text: '低' }], default_budget: 'high', start_budget: 'high',
    redaction: true, work_modes: [], ...extra,
  });
  const L = {
    models: [m('claude:opus', { bridge_tools: true }), m('codex:gpt', { bridge_tools: true }), m('pi:gpt')],
    workspaces: [{ name: 'covey', device: '', harnesses: [] }],
    run_modes: [{ value: 'direct', text: '原目录' }],
    preselect: { model: 'claude:opus', effort: 'high', work_mode: '', redaction: 'off', workspace: 'covey', run_mode: 'direct' },
  };
  const base = S.fromConfig(L, L.preselect);
  assert.equal(S.canLeadRunningSwitch(L, base, { ...base, model: 'codex:gpt' }, true, true), true);
  assert.equal(S.canLeadRunningSwitch(L, base, { ...base, model: 'codex:gpt' }, false, true), false);
  assert.equal(S.canLeadRunningSwitch(L, base, { ...base, model: 'codex:gpt' }, true, false), false);
  assert.equal(S.canLeadRunningSwitch(L, base, { ...base, model: 'pi:gpt' }, true, true), false);
  assert.equal(S.leadRunningBlock(L, base, { ...base, model: 'pi:gpt' }), S.LEAD_ONLY);
  // 既有契约不变
  assert.equal(S.switchBlock(L, base, { ...base, effort: 'low' }, true, true), '负责人在做时不能换，请先停止');
});

test('UI-B4′ #5：workbench.v4 configOf 透传只读 fallback 与 pending_switch（零 SQL 迁移）', async () => {
  const { createRequire } = await import('node:module');
  const req = createRequire(import.meta.url);
  const ts = req('typescript');
  const transpile = (rel) => ts.transpileModule(readWeb(rel), {
    fileName: rel,
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const utilMod = {};
  new Function('exports', 'require', transpile('server/modules/workbench/workbench.util.ts'))(utilMod, req);
  const sharedMod = {};
  new Function('exports', 'require', transpile('shared/api.interface.ts'))(sharedMod, req);
  const liveStageMod = {};
  new Function('exports', 'require', transpile('shared/liveStage.ts'))(liveStageMod, req);
  const V4 = {};
  new Function('exports', 'require', transpile('server/modules/workbench/workbench.v4.ts'))(V4, (id) => {
    if (id === './workbench.util') return utilMod;
    if (id === '@shared/api.interface') return sharedMod;
    if (id === '@shared/liveStage') return liveStageMod;
    return req(id);
  });
  const parsed = V4.configOf({
    model: 'agy:gpt-6.3-astra',
    effort: 'high',
    work_mode: '',
    workspace: 'covey',
    run_mode: 'direct',
    redaction: 'off',
    fallback: {
      active: true,
      origin_model: 'claude:opus-5-5',
      origin_effort: 'high',
      origin_label: 'Claude Code · Opus 5.5',
      current_label: 'Antigravity · GPT-6.3 Astra',
      at: 1790000000,
    },
    pending_switch: {
      mode: 'stop_and_switch',
      force: true,
      model: 'codex:gpt-6.3-astra',
      effort: 'medium',
      label: 'Codex · GPT-6.3 Astra',
      at: 1790000100,
    },
  });
  assert.ok(parsed?.fallback?.active === true);
  assert.equal(parsed?.fallback?.origin_model, 'claude:opus-5-5');
  assert.equal(parsed?.pending_switch?.mode, 'stop_and_switch');
  assert.equal(parsed?.pending_switch?.force, true);

  // 非法或未激活字段自动丢弃
  const clean = V4.configOf({
    model: 'claude:opus',
    workspace: 'covey',
    fallback: { active: false, origin_model: 'x', origin_label: 'x' },
    pending_switch: { mode: 'next_turn', model: '', at: -1 },
  });
  assert.equal(clean?.fallback, undefined);
  assert.equal(clean?.pending_switch, undefined);
});

test('UI-B4′ #6：组件接线与文件护栏（WorkerFailoverBar 仅挂 TopicPage、ConfigBar 用 Portal+Sheet、绝不碰 Conversation/Sheet/Composer）', () => {
  const topicPage = readWeb('client/src/cv/TopicPage.tsx');
  const conv = readWeb('client/src/cv/Conversation.tsx');
  const cfgBar = readWeb('client/src/cv/ConfigBar.tsx');
  const settings = readWeb('client/src/cv/Settings.tsx');
  const fbBar = readWeb('client/src/cv/WorkerFailoverBar.tsx');
  const fbCard = readWeb('client/src/cv/WorkerFailoverCard.tsx');

  assert.match(topicPage, /<WorkerFailoverBar\b/u);
  assert.doesNotMatch(conv, /WorkerFailoverBar/u);
  assert.match(fbBar, /kind:\s*'switch'/u);
  assert.doesNotMatch(fbCard, /postOutbox|sendOp|useOutboxOp/u);
  assert.match(cfgBar, /createPortal\(/u);
  assert.match(cfgBar, /popPlace\(/u);
  assert.match(cfgBar, /closest\(['"]\.composer['"]\)/u);
  assert.doesNotMatch(cfgBar, /closest\(['"]\.comp['"]\)/u);
  assert.match(cfgBar, /<Sheet\b/u);
  assert.match(cfgBar, /position:\s*'fixed'/u);
  assert.match(cfgBar, /cfg-lead-next-turn/u);
  assert.match(cfgBar, /cfg-lead-stop-switch/u);
  assert.match(cfgBar, /onOpenSwitch\(/u);
  assert.match(cfgBar, /config-node-badge/u);
  const pickerCss = readWeb('client/src/cv/picker.css');
  assert.match(pickerCss, /\.cv\s+\.cv-cfg-portal-root\s+\.cfg-pop\.cfg-pop-portal/u);
  assert.match(settings, /<SettingsHome\b/u);
  assert.match(settings, /<WorkerFailoverCard\b/u);
  assert.match(settings, /<ProjectMemoryHealthCard health=\{data\.project_memory_health\} showWhenOk \/>/u);
  assert.match(settings, /useSettings\(true\)/u);
});
