// 话题页换配置（T616，Covey v20）：初值、有没有变化、网页上换不了的情况。跑：npm run test:switch
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as S from '../client/src/cv/switchConfig.ts';
import { configWhere } from '../client/src/cv/launchRepos.ts';

const m = (key, extra = {}) => ({
  key, harness: key.split(':')[0], harness_title: key.split(':')[0], provider: '', provider_title: '自带', label: key,
  budgets: [{ value: 'high', text: '高' }, { value: 'low', text: '低' }], default_budget: 'high', start_budget: 'high',
  work_modes: [], ...extra,
});
const D = {
  models: [m('claude:opus'), m('codex:gpt', { work_modes: ['auto', 'fast'], start_budget: 'low' })],
  workspaces: [{ name: 'covey', device: '', harnesses: [] }, { name: 'ws-root', device: '', harnesses: [] }],
  run_modes: [{ value: 'direct', text: '原目录' }, { value: 'worktree', text: '独立 worktree' }],
  preselect: { model: 'claude:opus', effort: 'high', work_mode: '', workspace: 'covey', run_mode: 'direct' },
};
const C = { model: 'claude:opus', effort: 'high', work_mode: '', workspace: 'covey', run_mode: 'direct' };

test('初值补成模型能选的', () => {
  assert.deepEqual(S.fromConfig(D, C), C);
  assert.equal(S.fromConfig(D, { ...C, effort: 'max' }).effort, 'high');
  const g = S.fromConfig(D, { ...C, model: 'codex:gpt', effort: 'zzz' });
  assert.deepEqual([g.effort, g.work_mode], ['low', 'auto']);
  assert.equal(S.fromConfig(D, { ...C, model: 'gone:x' }).model, 'gone:x');
  // TopicConfig 附带的只读 pending_switch 不得透进表单初值，避免再次提交时带出多余字段
  const withPending = S.fromConfig(D, { ...C, pending_switch: { label: 'Codex · gpt-6', force: false, at: 100 } });
  assert.equal('pending_switch' in withPending, false);
});

test('没动过不算变化，只补齐也不算', () => {
  const base = S.fromConfig(D, { ...C, effort: 'max' });
  assert.deepEqual(S.changedFields(base, { ...base }), []);
  assert.deepEqual(S.changedFields(base, { ...base, effort: 'low', workspace: 'ws-root' }), ['effort', 'workspace']);
});

test('换不了的情况', () => {
  const base = S.fromConfig(D, C);
  assert.equal(S.switchBlock(D, base, { ...base, effort: 'low' }, false), '');
  assert.equal(S.switchBlock(D, base, { ...base, effort: 'low' }, true), '运行中暂不可切换，请先停止');
  assert.match(S.switchBlock(D, base, { ...base, run_mode: 'worktree' }, false), /飞书端操作/u);
  const wt = { ...base, run_mode: 'worktree' };
  assert.equal(S.switchBlock(D, wt, { ...wt, effort: 'low' }, false), '');
  assert.match(S.switchBlock(D, wt, { ...wt, workspace: 'ws-root' }, false), /飞书端操作/u);
  assert.equal(S.switchBlock(D, wt, { ...wt, run_mode: 'direct' }, false), '');
  const gone = { ...base, model: 'gone:x' };
  assert.match(S.switchBlock(D, gone, gone, false), /重新选择/u);
});

// v36：专项负责人的换配置（同飞书专项卡上的「换配置」）：只列能当负责人的模型（bridge_tools），不查 worktree，在做时等它做完
const L = {
  ...D,
  models: [m('claude:opus', { bridge_tools: true }), m('codex:gpt', { bridge_tools: true }), m('pi:gpt')],
};

test('负责人的目录只留能当负责人的模型', () => {
  assert.deepEqual(S.leadData(L).models.map((x) => x.key), ['claude:opus', 'codex:gpt']);
  assert.deepEqual(S.leadData(D).models, []);
  // 别的字段原样（面板的工作区、运行方式等照旧从它取）
  assert.equal(S.leadData(L).workspaces, L.workspaces);
  assert.equal(L.models.length, 3);
});

test('负责人换不了的情况', () => {
  const base = S.fromConfig(L, C);
  assert.equal(S.switchBlock(L, base, { ...base, effort: 'low' }, false, true), '');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'codex:gpt' }, false, true), '');
  // 负责人运行中允许选「下一轮生效」或「停止本轮并切换」，不再在前端拦死
  assert.equal(S.switchBlock(L, base, { ...base, effort: 'low' }, true, true), '');
  // 普通话题运行中仍需先手动停止
  assert.equal(S.switchBlock(L, base, { ...base, effort: 'low' }, true, false), '运行中暂不可切换，请先停止');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false, true), S.LEAD_ONLY);
  // 负责人现在的模型不能当负责人（Harness 换过能力）：没改也说清为什么
  const pi = S.fromConfig(L, { ...C, model: 'pi:gpt' });
  assert.equal(S.switchBlock(L, pi, pi, false, true), S.LEAD_ONLY);
  assert.match(S.switchBlock(L, base, { ...base, model: 'gone:x' }, false, true), /重新选择/u);
  // 工作区、运行方式面板上不画，不查 worktree（Covey 那边拒绝换）
  const wt = { ...base, run_mode: 'worktree' };
  assert.equal(S.switchBlock(L, wt, { ...wt, effort: 'low' }, false, true), '');
  // 普通话题照旧：不看 bridge_tools
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false), '');
  assert.equal(S.switchBlock(L, base, { ...base, model: 'pi:gpt' }, false, false), '');
});

test('负责人运行中两档负载、同引擎判断与按 force 区分待切文案', () => {
  const base = S.fromConfig(L, C);
  const raw = { model: 'codex:gpt', effort: 'low', work_mode: 'auto' };
  assert.deepEqual(S.leadBusySubmitPayload(raw, true, true, false), { ...raw, force: false });
  assert.deepEqual(S.leadBusySubmitPayload(raw, true, true, true), { ...raw, force: true });
  // 空闲负责人与普通话题均不携带 force
  assert.equal('force' in S.leadBusySubmitPayload(raw, true, false, true), false);
  assert.equal('force' in S.leadBusySubmitPayload(raw, false, true, true), false);
  assert.equal('force' in S.leadBusySubmitPayload(raw, false, false), false);

  // 同引擎同工作模式可热写下一轮生效；换引擎或换工作模式需挂待切
  assert.equal(S.isSameLeadEngine(L, base, { ...base, effort: 'low' }), true);
  assert.equal(S.isSameLeadEngine(L, base, { ...base, model: 'codex:gpt', work_mode: 'auto' }), false);
  const codexBase = S.fromConfig(L, { ...C, model: 'codex:gpt', work_mode: 'auto' });
  assert.equal(S.isSameLeadEngine(L, codexBase, { ...codexBase, work_mode: 'fast' }), false);
  assert.equal(S.isSameLeadEngine(L, codexBase, { ...codexBase, effort: 'high' }), true);

  // 按 config.pending_switch.force 严格区分两种待切提示（完整口径 + 配置栏紧凑口径）
  assert.equal(S.describePendingSwitch(undefined), null);
  assert.equal(S.describePendingSwitch({ label: '   ' }), null);
  assert.deepEqual(S.describePendingSwitch({ label: 'Codex · gpt-6', force: true, at: 100 }), {
    label: 'Codex · gpt-6',
    force: true,
    mode: 'force',
    text: '停稳后将切换为 Codex · gpt-6',
    shortText: '停稳切到 Codex · gpt-6',
  });
  assert.deepEqual(S.describePendingSwitch({ label: 'Codex · gpt-6', force: false, at: 100 }), {
    label: 'Codex · gpt-6',
    force: false,
    mode: 'defer',
    text: '本轮做完后切换为 Codex · gpt-6',
    shortText: '下轮切到 Codex · gpt-6',
  });
  // 旧版未推 force 字段时按停稳后切换兼容
  assert.deepEqual(S.describePendingSwitch({ label: 'Claude · Opus', at: 100 }), {
    label: 'Claude · Opus',
    force: true,
    mode: 'force',
    text: '停稳后将切换为 Claude · Opus',
    shortText: '停稳切到 Claude · Opus',
  });
});

test('ConfigBar 负责人运行中双按钮、未改动禁用态与两类待切提示守卫', async () => {
  const { readFileSync } = await import('node:fs');
  const bar = readFileSync(new URL('../client/src/cv/ConfigBar.tsx', import.meta.url), 'utf8');
  assert.match(bar, /data-testid="switch-confirm"[\s\S]{0,80}下一轮生效/u);
  assert.match(bar, /data-testid="switch-force"[\s\S]{0,80}停止本轮并切换/u);
  assert.match(bar, /onClick=\{\(\) => submitSwitch\(false\)\}/u);
  assert.match(bar, /onClick=\{\(\) => submitSwitch\(true\)\}/u);
  assert.match(bar, /className="btn sm cfg-force-btn"/u, '停止本轮并切换不得使用主按钮样式');
  assert.match(bar, /describePendingSwitch\(config\?\.pending_switch\)/u);
  assert.match(bar, /formatModelSentence\(rawPending\.label\)/u);
  assert.match(bar, /pendingSwitch\.shortText/u);
  assert.match(bar, /leadBusySubmitPayload\(payload, lead, busy, force\)/u);
  assert.match(bar, /与当前配置一致/u);
  assert.match(bar, /data-testid="config-pending-note"/u);
});

// T789：换配置面板按输入框的框固定定位（对话区 overflow:hidden，放大编辑时 absolute 的面板上半截被裁掉）
const P = await import('../client/src/cv/popPlace.ts');
test('面板贴着输入框上沿往上、和输入框一样宽，最多高到视口顶', () => {
  // 电脑 1440×900：输入框上沿 794，左 278 宽 800
  assert.deepEqual(P.popPlace({ top: 794, left: 278, width: 800 }, 900), { left: 278, width: 800, bottom: 114, room: 778 });
  // 放大编辑：输入框上沿 270（对话区里上面只剩 50 像素），面板照样能有 254 像素高，不靠对话区给地方
  assert.deepEqual(P.popPlace({ top: 270, left: 290, width: 800 }, 900), { left: 290, width: 800, bottom: 638, room: 254 });
  // 手机的配置栏一行，间隔 6
  assert.deepEqual(P.popPlace({ top: 690.4, left: 10, width: 370 }, 844, 6), { left: 10, width: 370, bottom: 160, room: 676 });
});

test('输入框跑出视口时面板不跟着跑出去：上沿按视口夹住，地方不会是负的', () => {
  assert.equal(P.popPlace({ top: -40, left: 0, width: 300 }, 800).room, 0);
  assert.equal(P.popPlace({ top: -40, left: 0, width: 300 }, 800).bottom, 808);
  assert.equal(P.popPlace({ top: 1200, left: 0, width: 300 }, 800).bottom, 8);
});

// T1156：手机上（输入区底座 .mdock 里）换配置是贴底的整宽抽屉加遮罩，格子一行一项。原来按配置栏那一格的框定位，
// 让出「请人一起看」后只有屏宽的 2/3，两列格子里 Harness、供应商、思考预算被截成“A…”“Antigr…”“x…”
test('手机上换配置是整宽贴底的抽屉，窄容器里格子一行一项，配置栏不压住「请人一起看」', async () => {
  const { readFileSync } = await import('node:fs');
  const cv = new URL('../client/src/cv/', import.meta.url);
  const read = (f) => readFileSync(new URL(f, cv), 'utf8');
  const bar = read('ConfigBar.tsx');
  assert.match(bar, /wrap\.current\?\.closest\('\.mdock'\)/u, '在底座里就是抽屉');
  assert.match(bar, /className="cfg-scrim"/u);
  assert.match(bar, /cfg-pop\$\{sheet \? ' sheet'/u);
  assert.doesNotMatch(bar, /closest<HTMLElement>\('[^']*\.mdock-row/u, '不再按配置栏那一格（让出「请人一起看」后的宽）定位');
  assert.match(bar, /className="cfg-where"[\s\S]*className="cfg-eng"/u, '放不下先截“在哪”，模型名留全');
  const composer = read('composer.css');
  assert.match(composer, /\.cv \.cfg-pop\.sheet\{position:fixed;left:0;right:0;bottom:0;/u);
  assert.match(composer, /\.cv \.cfg-pop\.sheet \.st-gr\.cfg>\.st-cell \.st-sel,[^{]*\{height:44px;line-height:44px;font-size:16px\}/u);
  const settings = read('settings.css');
  assert.match(settings, /@container \(max-width:519px\)\{\s*\.cv \.st-gr\.cfg\{grid-template-columns:minmax\(0,1fr\)\}/u);
  const mconv = read('m/conversation.css');
  // 只认 .mcfg 的直接子元素：抽屉里的格子组也叫 .st-gr.cfg，写成后代选择器会把它改成 flex、四格挤成一行
  assert.match(mconv, /\.cv\.m \.mcomp \.mcfg\s*>\s*\.cfg\s*\{[^}]*display:\s*flex[^}]*min-width:\s*0/u);
  assert.doesNotMatch(mconv, /\.mcfg\s+\.cfg\s*\{/u);
  assert.match(bar, /configWhere\(all, topic\?\.repos, config\?\.workspace \?\? workspace, lead\)/u);
  assert.doesNotMatch(bar, /['"`]主目录['"`]/u, '去工作区模式不再回退拼出“主目录 xxx”');
});

test('配置栏地点前缀：仓库模式未关联仓库与负责人不回退“主目录 xxx”，有仓库照常显示，旧工作区模式兼容', () => {
  const repoMode = { models: D.models, preselect: { model: 'claude:opus', effort: 'high', work_mode: '' } };
  const repos = [{ name: 'covey', mode: 'write', rules_read: true }];
  assert.equal(configWhere(repoMode, repos, 'workplace', false), '仓库 covey');
  assert.equal(configWhere(repoMode, [], 'workplace', false), '');
  assert.equal(configWhere(repoMode, undefined, 'workplace', false), '');
  assert.equal(configWhere(repoMode, repos, 'workplace', true), '', '负责人对话不显示仓库或主目录');
  assert.equal(configWhere(repoMode, undefined, 'workplace', true), '');
  // 设置尚未载入时不闪烁“工作区 workplace”，已有仓库则直接显示
  assert.equal(configWhere(undefined, undefined, 'workplace', false), '');
  assert.equal(configWhere(undefined, repos, 'workplace', false), '仓库 covey');
  // 旧工作区模式普通话题照旧显示工作区，负责人不显示
  assert.equal(configWhere(D, undefined, 'covey', false), '工作区 covey');
  assert.equal(configWhere(D, repos, 'covey', false), '仓库 covey');
  assert.equal(configWhere(D, undefined, 'covey', true), '');
});

test('远端执行工作区换配置按 harnesses 门禁拦截（含空数组 fail-closed 与 Codex 放开）', () => {
  const remoteData = {
    ...L,
    workspaces: [
      { name: 'covey', device: '', harnesses: [] },
      { name: 'rubrics', device: '', exec_node: 'rubrics', harnesses: ['agy', 'claude', 'codex'] },
      { name: 'no-codex', device: '', exec_node: 'no-codex', harnesses: ['agy', 'claude'] },
      { name: 'broken', device: '', exec_node: 'broken', harnesses: [] },
      { name: 'legacy', device: '', exec_node: 'legacy' },
    ],
  };
  const base = S.fromConfig(remoteData, C);
  // 默认远端目标（含 codex）：允许 claude 与 codex，拦 pi
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'rubrics', model: 'claude:opus' }, false), '');
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'rubrics', model: 'codex:gpt' }, false), '');
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'rubrics', model: 'pi:gpt' }, false), /暂不支持/u);
  // 显式限制不含 codex 的目标：拦 codex
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'no-codex', model: 'codex:gpt' }, false), /暂不支持/u);
  // 配置非法导致 harnesses=[]：所有 Harness 均 fail-closed 拦截
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'broken', model: 'claude:opus' }, false), /没有可用的 Harness/u);
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'broken', model: 'codex:gpt' }, false), /没有可用的 Harness/u);
  // 旧快照未带 harnesses 字段：沿用默认 ['agy', 'claude', 'codex']
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'legacy', model: 'claude:opus' }, false), '');
  assert.equal(S.switchBlock(remoteData, base, { ...base, workspace: 'legacy', model: 'codex:gpt' }, false), '');
  assert.match(S.switchBlock(remoteData, base, { ...base, workspace: 'legacy', model: 'pi:gpt' }, false), /暂不支持/u);
});
