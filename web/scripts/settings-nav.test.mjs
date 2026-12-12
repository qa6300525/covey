// 设置页方案 A（单层分组左栏 + 3 大组目录 + 扩展与通用搜索 + 自定义时间格式校验）单测
// 跑：node --import ./scripts/alias.mjs --test scripts/settings-nav.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as N from '../client/src/cv/settingsNav.ts';
import * as S from '../client/src/cv/settingsSearch.ts';
const { validateTimeInput } = N;
const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (rel) => readFileSync(join(CV, rel), 'utf8');

test('composeSettingsTabs 与 groupSettingsTabs：3 大组顺序固定，“能做什么”在有更新页时并入更新页，无更新页时退回“关于”', () => {
  const base = [
    { key: 'config', label: '模型' },
    { key: 'workspace', label: '工作空间' },
    { key: 'memory', label: '记忆' },
    { key: 'proxy', label: '代答' },
  ];
  const withUp = N.composeSettingsTabs({
    baseTabs: base,
    autonomyTab: N.AUTONOMY_TAB,
    quotaTab: { key: 'quota', label: '账号额度' },
    upgradeTab: { key: 'upgrade', label: '更新' },
    aboutTab: { key: 'about', label: '关于' },
  });
  assert.deepEqual(withUp.map((t) => t.key), ['general', 'config', 'autonomy', 'workspace', 'memory', 'proxy', 'usage', 'quota', 'upgrade']);
  const groups = N.groupSettingsTabs(withUp);
  assert.deepEqual(groups.map((g) => [g.label, g.tabs.map((t) => t.label)]), [
    ['常规与偏好', ['通用', '模型', '托管与等待', '代答']],
    ['环境与记忆', ['工作空间', '记忆']],
    ['运行与系统', ['用量', '账号额度', '更新']],
  ]);
  for (const g of groups) {
    for (const t of g.tabs) {
      assert.ok(Array.from(t.label).length >= 2 && Array.from(t.label).length <= 5, `菜单名长度应在 2–5 字：${t.label}`);
    }
  }
  assert.equal(N.aboutTargetPath(true), '/settings/upgrade?at=about');
  assert.equal(N.aboutTargetPath(false), '/settings/about');

  const noUp = N.composeSettingsTabs({
    baseTabs: base,
    autonomyTab: N.AUTONOMY_TAB,
    quotaTab: null,
    upgradeTab: null,
    aboutTab: { key: 'about', label: '关于' },
  });
  assert.ok(noUp.some((t) => t.key === 'about'));
  assert.equal(N.tabGroupOf('general'), 'prefs');
  assert.equal(N.tabGroupOf('autonomy'), 'prefs');
  assert.equal(N.tabGroupOf('workspace'), 'work');
  assert.equal(N.tabGroupOf('quota'), 'system');
});

test('设置搜索覆盖通用、扩展（任意会话 /agent）、记住的工作区以及并入更新页的关于与能力', () => {
  const row = (key, label, text, when = '') => ({ key, kind: `k_${key}`, label, current: text, text, options: [], editable: true, ...(when ? { when } : {}) });
  const tabs = [
    { key: 'general', label: '通用' },
    { key: 'config', label: '模型' },
    { key: 'autonomy', label: '托管与等待' },
    { key: 'proxy', label: '代答' },
    { key: 'workspace', label: '工作空间' },
    { key: 'memory', label: '记忆' },
    { key: 'usage', label: '用量' },
    { key: 'quota', label: '账号额度' },
    { key: 'upgrade', label: '更新' },
  ];
  const data = {
    tabs: [],
    feishu: '',
    config: {
      summary: '',
      locked: '',
      more_note: '',
      topic: {
        title: '新话题',
        rows: [row('t_model', '模型', 'Opus'), row('reply_doc', '长回答', '直接发卡片')],
        trusted: [{ key: 'ws1', text: '/work/demo' }],
      },
      reminders: [row('digest_times', '早晚汇总', '09:30,23:30'), row('quiet_hours', '夜间免打扰', '跟随早晚汇总')],
      auto_upgrade: row('auto_upgrade', '定时自动升级', '05:00'),
      extensions: [
        {
          key: 'agent_anywhere',
          tab: 'proxy',
          title: '任意会话的 /agent',
          note: '在任意飞书会话里触发',
          rows: [{ id: 'prefix', label: '触发词', kind: 'text', value: '/agent' }],
          model_rows: [row('e_model', '模型', 'Gemini')],
        },
      ],
      more: [],
    },
    proxy: { summary: '', enabled: true, group: '', login_ok: true, problems: [], rows: [row('p_model', '模型', 'Gemini')], contacts: [] },
    repos: { home: { tail: 'work' }, items: [], worktrees: { total: 0, prunable: [] } },
    about: { host: 'dev', harnesses: ['Antigravity'], down: [], groups: [], features: [{ name: '看板', group: '', good: '', on: true, line: '', switch: '' }], extensions: ['covey_internal'], state_dir: '' },
  };
  const groups = S.searchGroups(data, tabs);
  assert.ok(S.filterGroups(groups, '外观').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '话题排序').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '早晚汇总').some((g) => g.tab === 'autonomy'));
  assert.ok(S.filterGroups(groups, '夜间免打扰').some((g) => g.tab === 'autonomy'));
  assert.ok(S.filterGroups(groups, '定时自动升级').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '长回答').some((g) => g.tab === 'general'));
  assert.ok(S.filterGroups(groups, '/agent').some((g) => g.tab === 'proxy' && g.look === 'ext'));
  assert.ok(S.filterGroups(groups, '已授权目录').some((g) => g.tab === 'workspace'));
  const aboutHit = S.filterGroups(groups, '关于本机').find((g) => g.id === 'about:all');
  assert.ok(aboutHit);
  assert.equal(aboutHit.tab, 'upgrade');
  assert.equal(aboutHit.items[0].to, '/settings/upgrade?at=about');
});

test('自定义时间输入前端预检与后端契约对齐（早晚汇总、夜间免打扰、定时自动升级）', () => {
  assert.equal(validateTimeInput('digest_times', '09:30,21:30'), '');
  assert.equal(validateTimeInput('digest_times', '9:30，21:30'), '');
  assert.equal(validateTimeInput('digest_times', 'off'), '');
  assert.notEqual(validateTimeInput('digest_times', ''), '');
  assert.notEqual(validateTimeInput('digest_times', '09:30 21:30'), '');
  assert.notEqual(validateTimeInput('digest_times', '08:00,09:00,10:00,11:00,12:00,13:00,14:00'), '');
  assert.notEqual(validateTimeInput('digest_times', '25:00'), '');
  assert.equal(validateTimeInput('quiet_hours', '23:00-08:30'), '');
  assert.equal(validateTimeInput('quiet_hours', '23:00～8:30'), '');
  assert.equal(validateTimeInput('quiet_hours', ''), '');
  assert.notEqual(validateTimeInput('quiet_hours', '22:00-22:00'), '');
  assert.notEqual(validateTimeInput('quiet_hours', '23点到8点'), '');
  assert.equal(validateTimeInput('auto_upgrade', '05:00'), '');
  assert.equal(validateTimeInput('auto_upgrade', '5:00'), '');
  assert.equal(validateTimeInput('auto_upgrade', ''), '');
  assert.notEqual(validateTimeInput('auto_upgrade', '05:99'), '');
});

test('静态能力位驱动左栏：冷启 loading 期与异步接口加载后菜单结构完全不变，不插队、不改名', () => {
  const settingsData = {
    ops: ['memory_edit', 'quota_refresh', 'upgrade', 'schedule_save'],
    about: {
      host: 'dev', harnesses: [], down: [], groups: [], extensions: [], state_dir: '',
      features: [{ name: '记忆', group: '', good: '', on: true, line: '', switch: '' }],
    },
  };
  const loadingFlags = N.resolveStaticNavFlags(settingsData, 'loading');
  const loadedFlags = N.resolveStaticNavFlags(settingsData, 'v43');
  assert.deepEqual(loadingFlags, { memory: true, quota: true, upgrade: true, schedules: true });
  assert.deepEqual(loadedFlags, loadingFlags);

  // about 明确关闭记忆或异步返回 off 时不显示记忆项
  const memOffData = { ...settingsData, about: { ...settingsData.about, features: [{ name: '记忆', group: '', good: '', on: false, line: '', switch: '' }] } };
  assert.equal(N.resolveStaticNavFlags(memOffData, 'loading').memory, false);
  assert.equal(N.resolveStaticNavFlags(settingsData, 'off').memory, false);

  // 无升级与额度能力位时，直接落到“关于”而不先画后删
  const bareFlags = N.resolveStaticNavFlags({ ops: ['settings'], about: null }, 'loading');
  assert.deepEqual(bareFlags, { memory: false, quota: false, upgrade: false, schedules: false });
});

test('设置左栏顶部返回按钮避让宿主顶带与通纸样式守卫', () => {
  const settings = readCv('Settings.tsx');
  assert.match(settings, /import '\.\/settings-paper\.css';/u);
  assert.ok(settings.indexOf("import './settings-paper.css'") > settings.indexOf("import './settings.css'"), 'settings-paper.css 须在 legacy settings.css 之后加载');
  assert.match(settings, /className="st-back" title=\{backLabel\} data-testid="settings-back"/u, '返回按钮 tooltip 不泄露内部路由路径');

  const css = readCv('settings-paper.css');
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b/iu, 'settings-paper.css 禁止裸 hex 色值');
  const railTop = css.match(/\.cv:not\(\.m\) \.st-rail-top\s*\{([^}]*)\}/u)?.[1] ?? '';
  assert.match(railTop, /padding:\s*calc\(var\(--sa-t\)\s*\+\s*36px\)/u, '左栏顶部须带 --sa-t 与至少 36px 避让，彻底躲开 0–28px 宿主/窗口拖拽区');
  const backRule = css.match(/\.cv:not\(\.m\) \.st-back\s*\{([^}]*)\}/u)?.[1] ?? '';
  assert.match(backRule, /position:\s*relative/u);
  assert.match(backRule, /z-index:\s*1/u);
  assert.match(backRule, /display:\s*flex/u);
  assert.match(backRule, /height:\s*36px/u);
  assert.match(css, /\.cv:not\(\.m\) \.st-back > svg\s*\{[^}]*pointer-events:\s*none/u, '返回按钮图标不拦截点击');
  assert.match(css, /\.cv:not\(\.m\) \.st-back > span\s*\{[^}]*pointer-events:\s*none/u, '返回按钮文字不拦截点击');
  assert.match(css, /\.cv\.m \.dm-tiles\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/u, '手机端设备监控卡片须单列纵向排布');
});

test('工作空间布局降噪与去 AI 味文案回归守卫', () => {
  const ws = readCv('Workspace.tsx');
  assert.match(ws, /rangeSwitch:\s*range1/u, '1 小时 / 24 小时范围切换改由展开后的趋势图承载，不再在折叠态占块头');
  const headSec = ws.slice(ws.indexOf('id="ws-devices"'), ws.indexOf('<Receipt s={rs}'));
  assert.doesNotMatch(headSec, /\{range1\}/u, '本机与设备块头不再常驻渲染时间范围切换');

  const mc = readCv('MachineCard.tsx');
  assert.match(mc, /className="ws-mon-bar"\{?>\{c\.rangeSwitch\}/u);
  assert.match(mc, /t !== '可写' && t !== '只读'/u, '右侧已有只读/可写开关时不再重复画状态胶囊');

  const rr = readCv('RoleRules.tsx');
  assert.match(rr, /l\.kind === 'home'[\s\S]*?>去上面改<\/button>/u, '指向 AGENTS.md 的跳转链接方向正确');

  const copyFiles = [
    'Settings.tsx',
    'Workspace.tsx',
    'HomeDoc.tsx',
    'EnvCard.tsx',
    'RoleRules.tsx',
    'Upgrade.tsx',
    'Quota.tsx',
    'settings/GeneralTab.tsx',
    'settings/AutonomyTab.tsx',
    'settings/AutonomyBoundaryPopover.tsx',
    'AutoControlActions.tsx',
    'settings/ConfigTab.tsx',
    'settings/ProxyTab.tsx',
    'settings/AboutTab.tsx',
    'settings/SearchResults.tsx',
  ];
  const banned = [
    '高级配置与调试',
    '判断为环境说明的原因',
    '我的追加的历史',
    '这一页的配置还没同步过来',
    '暂不支持显示此页面',
    '立即切换当前浏览器主题',
    '该时段内暂缓非紧急推送',
    '当前运行版本正常',
    '当前未配置额度来源',
    '自动回复发出前检查有无敏感或不妥内容',
  ];
  const joined = copyFiles.map(readCv).join('\n');
  for (const phrase of banned) {
    assert.ok(!joined.includes(phrase), `旧 AI 味/官腔文案不应回潮：${phrase}`);
  }
});
