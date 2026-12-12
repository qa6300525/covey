// 设置页的搜索与生效时机（T970）：哪些段能搜、怎么过滤、命中的段整段列出，生效时机怎么写成一行。跑：npm run test:settings-search
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as S from '../client/src/cv/settingsSearch.ts';

const row = (key, label, text, when = '') => ({ key, kind: `k_${key}`, label, current: text, text, options: [], editable: true, ...(when ? { when } : {}) });
const TABS = [{ key: 'config', label: '配置' }, { key: 'groups', label: '群聊' }, { key: 'proxy', label: '代答' }];
const DATA = {
  tabs: TABS, feishu: '',
  config: {
    summary: '', locked: '', more_note: '主模型派出去分头搜代码、查资料的子 Agent 用哪个模型；改文件和拿主意仍由主模型做。',
    topic: { title: '新话题', note: '你自己开的、管家开的话题都照这些预选', rows: [row('t_harness', 'Harness', 'Claude Code', '之后新开的话题生效，已有的话题不变'), row('t_model', '模型', 'Opus 5.5', '之后新开的话题生效，已有的话题不变')] },
    main: { title: '管家和负责人', on: true, note: '管家和各专项的负责人都用这一套', rows: [row('harness', 'Harness', 'Antigravity', '管家和负责人手上这一轮做完后换，各开新会话'), row('model', '模型', 'Gemini 4 Neon', '管家和负责人下一轮起生效'), row('compact', '压缩阈值', '15 万', '管家和负责人下一轮起生效')] },
    assist: { title: '辅助模型', note: '分流、整理专项、记忆自己长这些后台活都用这一个；自动就和管家一样', words: '现在：Antigravity · gemini-4-neon · xhigh。', recent: [], rows: [row('assist', 'Harness', 'Antigravity', '后台活下一次起生效')] },
    more: [row('subagent', 'Claude Code 子 Agent', '轻量（Sonnet，搜索用 Haiku）', '用 Claude Code 的话题、管家和负责人下一轮起生效')],
  },
  groups: { summary: '', items: [{ key: 'g1', name: 'demo 项目群', space: '工作群', state: { text: '已启用', tone: 'green' }, free: '关闭', switch: 'off', when: '停用、启用和免@ 马上生效' }] },
  proxy: { summary: '开着 · 白名单 1 个', enabled: true, group: '代答', login_ok: true, problems: [], rows: [row('p_model', '模型', 'Gemini 4 Neon', '新的联系人话题马上用，已有的空闲时换过去')],
    contacts: [{ key: 'c1', name: '张三', kind: '私聊', paused: false }] },
};

const ids = (found) => found.map((g) => `${g.id}:${g.items.map((i) => i.key).join(',')}`);

test('能搜的段：配置的新话题、管家、辅助模型、子 Agent，代答的开关、模型、白名单，旧群聊的群；不在页签里的页不搜', () => {
  const all = S.searchGroups(DATA, TABS);
  assert.deepEqual(all.map((g) => g.id), ['config:topic', 'config:main', 'config:assist', 'config:more', 'proxy:switch', 'proxy:model', 'proxy:contacts', 'groups:list']);
  assert.deepEqual(S.searchGroups(DATA, [{ key: 'config', label: '配置' }]).map((g) => g.tab), ['config', 'config', 'config', 'config']);
  assert.deepEqual(S.searchGroups({ ...DATA, config: { error: '读不出来' } }, TABS).map((g) => g.tab).includes('config'), false);
});

test('按名字、当前值、生效时机过滤；大小写不论；没有词不列', () => {
  const g = S.searchGroups(DATA, TABS);
  assert.deepEqual(ids(S.filterGroups(g, 'sonnet')), ['config:more:subagent']);
  assert.deepEqual(ids(S.filterGroups(g, '压缩')), ['config:main:compact']);
  assert.deepEqual(ids(S.filterGroups(g, '马上')), ['proxy:model:p_model', 'groups:list:g1']);
  assert.deepEqual(S.filterGroups(g, '   '), []);
  assert.deepEqual(S.filterGroups(g, '找不到的东西'), []);
});

test('几个词都要中，可以落在段名上：“管家 模型”只找到管家那段的模型', () => {
  const g = S.searchGroups(DATA, TABS);
  assert.deepEqual(ids(S.filterGroups(g, '管家 模型')), ['config:main:model']);
  assert.deepEqual(ids(S.filterGroups(g, '代答 模型')), ['proxy:model:p_model']);
});

test('段名中了整段列出（命中的分组展开）；一项都没中时，说明中了的段整段列出', () => {
  const g = S.searchGroups(DATA, TABS);
  assert.deepEqual(ids(S.filterGroups(g, '辅助模型')), ['config:assist:assist']);
  assert.deepEqual(ids(S.filterGroups(g, '新话题')), ['config:topic:t_harness,t_model']);
  assert.deepEqual(ids(S.filterGroups(g, '后台活')), ['config:assist:assist']); // 生效时机中了
  assert.deepEqual(ids(S.filterGroups(g, '白名单')), ['proxy:contacts:c1']);
  assert.deepEqual(ids(S.filterGroups(g, '免@')), ['groups:list:g1']);
  assert.deepEqual(ids(S.filterGroups(g, '主模型')), ['config:more:subagent']); // 只有说明里有
  assert.deepEqual(ids(S.filterGroups(g, '预选')), ['config:topic:t_harness,t_model']);
});

test('页签上的数：每个页签命中几项', () => {
  const g = S.searchGroups(DATA, TABS);
  assert.deepEqual(S.countByTab(S.filterGroups(g, 'harness')), { config: 3 });
  assert.deepEqual(S.countByTab(S.filterGroups(g, '代答')), { proxy: 3 });
});

test('生效时机一行：都一样写一句；不一样时多的在前，其余写“哪几项：什么时候”；没有就空', () => {
  assert.equal(S.whenLine(DATA.config.topic.rows), '之后新开的话题生效，已有的话题不变');
  assert.equal(S.whenLine(DATA.config.main.rows), '管家和负责人下一轮起生效；Harness：管家和负责人手上这一轮做完后换，各开新会话');
  assert.equal(S.whenLine([row('x', 'X', 'x')]), '');
  assert.equal(S.sameWhen([{ when: '马上生效' }, { when: '马上生效' }, {}]), '马上生效');
});

test('工作空间（B1）：主目录、产物目录、缓存和临时文件、AGENTS.md、角色规则（U31）、搜索排除、技能、常用路径、本机与设备都能搜，点了去工作空间那一块', () => {
  const home = { path: '/absolute/work', kind: 'adopted', free: null, config: { runs_template: '{home}/tasks/runs/{date}-{slug}/{run}', sessions_template: '', cache_env: true, run_scope: 'topic_day', configured: true },
    agents: { size: 10, mtime: 1, sha: 'x', rules: null, own_lines: 0, claude: 'absent' }, ignore: { sha: 'y', text: 'data/\n', lines: 1 }, skills: [{ name: 'a', desc: '', depth: 1 }], switch: null, can: { switch: false, edit: true } };
  const data = { ...DATA, tabs: [...TABS, { key: 'workspace', label: '工作空间' }], home, repos: { home: { tail: 'absolute/work' }, items: [{ name: 'covey' }], worktrees: { total: 0, prunable: [] } }, nodes: { summary: '', items: [], rows: [{ alias: 'local' }, { alias: 'gpu-a' }] } };
  const tabs = [...TABS, { key: 'workspace', label: '工作空间' }];
  const g = S.searchGroups(data, tabs).find((x) => x.tab === 'workspace');
  assert.deepEqual(g.items.map((it) => it.label), ['主目录', '产物目录', '缓存和临时文件', 'AGENTS.md', '角色规则', '搜索排除', '技能', '常用路径', '本机与设备']);
  const hit = (q) => S.filterGroups(S.searchGroups(data, tabs), q).flatMap((x) => x.items).map((it) => it.label ?? it.key);
  assert.deepEqual(hit('主目录'), ['主目录']);
  assert.deepEqual(hit('缓存'), ['缓存和临时文件']);
  assert.deepEqual(hit('tmpdir'), ['缓存和临时文件'], '别的叫法也能搜到');
  assert.deepEqual(hit('agents.md'), ['AGENTS.md']);
  assert.deepEqual(hit('.ignore'), ['搜索排除']);
  assert.deepEqual(hit('技能'), ['技能']);
  const item = (label) => g.items.find((it) => it.label === label);
  assert.equal(item('主目录').value, '/absolute/work · 已有目录');
  assert.equal(item('主目录').to, '/settings/workspace?at=home');
  assert.equal(item('AGENTS.md').value, '整份由你维护');
  assert.equal(item('AGENTS.md').to, '/settings/workspace?at=agents');
  assert.equal(item('缓存和临时文件').value, '放在产物目录');
  assert.equal(item('本机与设备').value, '2 台');
  assert.equal(item('本机与设备').to, '/settings/workspace?at=devices');
  // 没推主目录块的 Covey：只有主目录一行（取常用路径页上的尾巴）和常用路径、设备
  const older = S.workspaceItems({ repos: data.repos });
  assert.deepEqual(older.map((it) => [it.label, it.value]), [['主目录', '…/absolute/work'], ['常用路径', '1 条']]);
  // 旧 Covey 推的「工作区」页（没推 repos）不是这一页，不搜
  assert.equal(S.searchGroups({ ...DATA, tabs, workspace: { items: [] } }, tabs).some((x) => x.tab === 'workspace'), false);
  // 不在页签里（没推工作空间）不搜
  assert.equal(S.searchGroups(data, TABS).some((x) => x.tab === 'workspace'), false);
});

test('插件市场目录接入设置搜索（searchGroups 第 4 参数）：未装可定位 ?pick=、已装与别处托管跳过、暂不兼容写清原因', () => {
  const tabs = [...TABS, { key: 'plugins', label: '插件' }];
  const index = {
    v: 80,
    attention_count: 0,
    global_auto_upgrade: true,
    items: [
      {
        id: 'feishu-personal',
        name: '飞书个人消息',
        summary: '已装的个人飞书渠道',
        version: '1.0.0',
        source: 'private',
        capabilities: ['channel'],
        enabled: true,
        status: 'running',
        auth_state: 'signed_in',
        attention: false,
        updated_at: 1,
      },
    ],
    markets: [],
    active_ops: [],
    rev: 'r1',
  };
  const catalog = [
    {
      id: 'feishu-personal',
      name: '飞书个人消息',
      summary: '市场同名已装插件应去重',
      version: '1.0.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Covey Internal',
      category: 'channel',
      capabilities: ['channel'],
    },
    {
      id: 'call-pilot',
      name: '外呼小助手',
      summary: '自动外呼电话通知',
      version: '0.5.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Covey Internal',
      category: 'tool',
      capabilities: ['declarative'],
    },
    {
      id: 'legacy-ext',
      name: '别处托管插件',
      summary: '不应重复出现在可安装结果里',
      version: '1.0.0',
      source: 'official',
      market_id: 'official',
      market_name: '官方开源',
      publisher: 'Covey',
      category: 'connector',
      capabilities: ['connector'],
      managed_elsewhere: true,
    },
    {
      id: 'future-agent',
      name: '新版引擎桥接',
      summary: '需要更高内核版本',
      version: '2.0.0',
      source: 'official',
      market_id: 'official',
      market_name: '官方开源',
      publisher: 'Covey',
      category: 'agent',
      capabilities: ['acp_agent'],
      incompatible_reason: '需要更新 Covey',
    },
  ];
  const groups = S.searchGroups(DATA, tabs, index, catalog);
  const plgGroup = groups.find((g) => g.id === 'plugins:all');
  assert.ok(plgGroup, '应生成 plugins:all 分组');
  const keys = plgGroup.items.map((it) => it.key);
  assert.ok(keys.includes('plugin:feishu-personal'), '已安装插件保留');
  assert.ok(!keys.includes('plugin-market:team:feishu-personal'), '已安装插件不重复列入市场条目');
  assert.ok(!keys.includes('plugin-market:official:legacy-ext'), 'managed_elsewhere 跳过');
  assert.ok(keys.includes('plugin-market:team:call-pilot'), '未装市场插件纳入搜索');

  const hit = S.filterGroups(groups, '外呼');
  assert.equal(hit.length, 1);
  assert.equal(hit[0].tab, 'plugins');
  assert.equal(hit[0].items.length, 1);
  assert.equal(hit[0].items[0].label, '外呼小助手');
  assert.equal(hit[0].items[0].to, '/settings/plugins?pick=call-pilot');
  assert.match(hit[0].items[0].value, /^可安装/u);

  const incompat = S.filterGroups(groups, '新版引擎');
  assert.equal(incompat.length, 1);
  assert.equal(incompat[0].items[0].to, '/settings/plugins?pick=future-agent');
  assert.match(incompat[0].items[0].value, /^暂不兼容/u);
});

test('缺省字段保护：config.topic、home.config、proxy.rows 或 contacts 缺失时不抛空指针崩溃', () => {
  const tabs = [
    { key: 'general', label: '通用' },
    { key: 'config', label: '模型' },
    { key: 'proxy', label: '代答' },
    { key: 'workspace', label: '工作空间' },
  ];
  const partialConfig = {
    tabs,
    feishu: '',
    ops: [],
    config: { more: [], more_note: '' },
    proxy: { enabled: false },
    home: { path: '/workspace', kind: 'existing' },
  };
  const groups = S.searchGroups(partialConfig, tabs);
  assert.ok(Array.isArray(groups));
  assert.ok(groups.some((g) => g.id === 'general:look'), '通用外观与浏览分组仍正常生成');
  const ws = groups.find((g) => g.id === 'workspace:all');
  assert.ok(ws, '缺 home.config 时工作空间分组仍正常生成');
  assert.ok(ws.items.some((it) => it.key === 'workspace:runs' && it.value.includes('未设置')), 'home.config 缺省时回退未设置文案');
  assert.ok(ws.items.some((it) => it.key === 'workspace:cache' && it.value === '系统默认'), 'home.config 缺省时缓存回退系统默认');
});

test('托管与等待独立页搜索：托管、等待、夜间免打扰、早晚汇总与超时提醒均归入 autonomy 页签', () => {
  const tabs = [
    { key: 'general', label: '通用' },
    { key: 'config', label: '模型' },
    { key: 'autonomy', label: '托管与等待' },
  ];
  const withAutonomy = {
    tabs,
    feishu: '',
    config: {
      ...DATA.config,
      reminders: [
        row('digest_times', '早晚汇总', '09:30,21:30'),
        row('quiet_hours', '夜间免打扰', '22:00–09:00'),
      ],
      night_auto_advance: row('night_auto_advance', '夜间自动推进', '关闭（默认）'),
      autonomy: {
        mode: 'busy',
        words: '忙碌托管中，到 16:00 回到夜间托管',
        busy_until: 1797062400,
        busy_return_mode: 'night',
        night_minutes: 10,
        busy_wait_minutes: 10,
        max_per_topic: 2,
        window: '22:00-09:00',
        rows: [
          row('autonomy', '托管模式', '忙碌托管中，到 16:00 回到夜间托管', '之后新发的问题卡照新模式'),
          row('busy_wait', '忙碌托管等待', '10 分钟没人回就按推荐项继续（默认）', '之后新发的问题卡生效'),
          row('auto_cap', '单话题上限', '每个话题每段最多 2 次（默认）', '之后新发的问题卡生效'),
        ],
        wait_remind: {
          ...row('wait_remind', '超时提醒', '等你超过 30 分钟就提醒一次', '立即生效'),
          minutes: 30,
        },
      },
    },
  };
  const groups = S.searchGroups(withAutonomy, tabs);
  const aut = groups.find((g) => g.id === 'autonomy:mode');
  assert.ok(aut, '有 autonomy 页签与 config.autonomy 时应生成 autonomy:mode 分组');
  assert.equal(aut.tab, 'autonomy');
  assert.deepEqual(aut.items.map((it) => it.key), ['autonomy', 'busy_wait', 'auto_cap', 'night_auto_advance', 'wait_remind']);
  for (const term of ['托管模式', '严格手动', '夜间托管', '忙碌托管', '忙碌托管等待', '单话题上限', '自动推进', '超时提醒', '等你回复']) {
    const found = S.filterGroups(groups, term);
    assert.ok(found.some((g) => g.tab === 'autonomy'), `搜「${term}」应命中 autonomy 页签`);
  }
  const rem = groups.find((g) => g.id === 'autonomy:reminders');
  assert.ok(rem && rem.tab === 'autonomy', '早晚汇总与夜间免打扰应归入 autonomy:reminders');
  assert.ok(S.filterGroups(groups, '早晚汇总').some((g) => g.id === 'autonomy:reminders'));
  assert.ok(S.filterGroups(groups, '夜间免打扰').some((g) => g.id === 'autonomy:reminders'));
  assert.equal(groups.some((g) => g.id === 'general:autonomy' || g.id === 'general:reminders'), false, '有独立托管页时通用页不重复索引托管与免打扰');

  // 旧后端缺 config.autonomy 时仍能在 autonomy 页签搜到 night_auto_advance
  const legacyGroups = S.searchGroups({
    tabs,
    feishu: '',
    config: { ...DATA.config, reminders: [], night_auto_advance: row('night_auto_advance', '夜间自动推进', '10 分钟') },
  }, tabs);
  assert.ok(S.filterGroups(legacyGroups, '夜间自动推进').some((g) => g.tab === 'autonomy'));
});
