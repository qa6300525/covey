// 设置里的「工作空间」（B1，原来「记忆」的「路径与设备」一段，T985）：设置目录怎么排、旧地址跳到哪、两处角标各算哪几条、常用设备收不收成一行、
// 常用路径每行的标签、⌘K 里的常用路径和设备命中；再读页面源码核对设置页摘掉了两个页签、记忆页没有两段切换、工作空间嵌着路径与设备。
// 跑：node --import ./scripts/alias.mjs --test scripts/paths-devices.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as P from '../client/src/cv/pathsDevices.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (f) => readFileSync(join(CV, f), 'utf8');
/** 外壳：Shell.tsx 和拆出去的侧栏、手机切换圆钮、切换面板、页头、共用的导航零件，接起来读 */
const shellSrc = () => ['Shell.tsx', 'Sidebar.tsx', 'TabBar.tsx', 'Head.tsx', 'shellNav.tsx'].map(src).join('\n');
const item = (extra = {}) => ({ name: 'demo-app', tail: 'work/demo-app', note: '', status: 'active', write_mode: 'worktree', branch: 'main', rules: [], live_topics: 0, ...extra });
const repos = (items, devices) => ({ home: { tail: 'absolute/work' }, items, worktrees: { total: 0, prunable: [] }, ...(devices ? { devices } : {}) });
const row = (extra = {}) => ({ alias: 'gpu-a', title: '训练机 A', note: '', access: 'read', listed: true, ssh: 'me@gpu-a', runs: true, link: null,
  node: null, check: null, checking: null, local: false, ...extra });
const LOCAL = row({ alias: 'local', title: '本机', listed: false, ssh: '', runs: false, local: true });
const nodes = (rows, extra = {}) => ({ summary: '', items: [], rows, can_add: true, can_add_device: true, adding: [], joins: [], ...extra });

test('设置目录：模型 · 工作空间 · 记忆，其余照 Covey 的顺序；旧 Covey 推的「工作区」页不再插新的', () => {
  assert.equal(P.MEMORY_TO, '/settings/memory');
  assert.equal(P.WORKSPACE_TO, '/settings/workspace');
  assert.deepEqual([P.WORKSPACE_TAB.key, P.WORKSPACE_TAB.label], ['workspace', '工作空间']);
  const cov = [{ key: 'config', label: '模型' }, { key: 'proxy', label: '代答' }];
  assert.deepEqual(P.settingsTabs(cov, { workspace: true, memory: true }).map((t) => t.label), ['模型', '工作空间', '记忆', '代答']);
  assert.deepEqual(P.settingsTabs(cov, { workspace: true, memory: false }).map((t) => t.key), ['config', 'workspace', 'proxy'], '记忆关着');
  assert.deepEqual(P.settingsTabs(cov, { workspace: false, memory: true }).map((t) => t.key), ['config', 'memory', 'proxy']);
  const old = [{ key: 'config', label: '配置' }, { key: 'workspace', label: '工作区' }, { key: 'groups', label: '群聊' }];
  assert.deepEqual(P.settingsTabs(old, { workspace: true, memory: true }).map((t) => t.label), ['配置', '记忆', '工作区', '群聊'], '旧 Covey 的工作区页照旧');
  assert.equal(P.workspaceOn(null), false);
  assert.equal(P.workspaceOn({}), false);
  assert.equal(P.workspaceOn({ repos: repos([]) }), true);
  assert.equal(P.workspaceOn({ nodes: { error: 'x' } }), true);
  assert.equal(P.workspaceOn({ home: { path: '/absolute/work' } }), true, '只推了主目录块');
});

test('设置页的旧地址：常用路径去工作空间，设备页去它的本机与设备，/settings/memory/paths 这些也去工作空间；别的不跳', () => {
  assert.equal(P.movedTo('repos'), '/settings/workspace');
  assert.equal(P.movedTo('nodes'), '/settings/workspace?at=devices');
  assert.equal(P.movedTo('devices'), '/settings/workspace?at=devices');
  assert.equal(P.movedTo('workspace'), null, '现在就是工作空间');
  assert.equal(P.movedTo('memory', 'paths'), '/settings/workspace');
  assert.equal(P.movedTo('memory', 'repos'), '/settings/workspace');
  assert.equal(P.movedTo('memory', 'devices'), '/settings/workspace?at=devices');
  assert.equal(P.movedTo('memory', 'nodes'), '/settings/workspace?at=devices');
  for (const sub of [undefined, 'review', 'log']) assert.equal(P.movedTo('memory', sub), null, String(sub));
  for (const t of ['config', 'groups', 'proxy', 'quota', 'upgrade', 'memory', 'usage', undefined]) assert.equal(P.movedTo(t), null, String(t));
  const tabs = [{ key: 'config', label: '配置' }, { key: 'repos', label: '常用路径' }, { key: 'groups', label: '群聊' }, { key: 'nodes', label: '设备' }, { key: 'proxy', label: '代答' }];
  assert.deepEqual(P.settingsTabsLeft(tabs).map((t) => t.key), ['config', 'groups', 'proxy']);
});

test('以前的记忆页地址一步到位：/memory、/memory/<页签> 进设置里的「记忆」，路径与设备的几个去工作空间，设备的再滚到本机与设备', () => {
  assert.equal(P.memoryMoved(undefined), '/settings/memory');
  assert.equal(P.memoryMoved(''), '/settings/memory');
  assert.equal(P.memoryMoved('paths'), '/settings/workspace');
  assert.equal(P.memoryMoved('repos'), '/settings/workspace');
  assert.equal(P.memoryMoved('devices'), '/settings/workspace?at=devices');
  assert.equal(P.memoryMoved('nodes'), '/settings/workspace?at=devices');
  assert.equal(P.memoryMoved('review'), '/settings/memory/review');
  assert.equal(P.memoryMoved('log'), '/settings/memory/log');
});

test('两处角标：常用路径建议和 AGENTS.md 建议归工作空间（counts.workspace），记忆是其余的（迁移项都不算），「设置」上是两者之和；点「设置」固定进 /settings 不劫持跳走', () => {
  const c = { rule: 1, decision: 0, note: 0, pending: 7, migrate: 2, workspace: 3 };
  assert.equal(P.workspacePending(c), 3);
  assert.equal(P.memoryPending(c), 2);
  assert.equal(P.memoryPending({ pending: 4, migrate: 1 }), 3, '旧 Covey 没有 workspace：全算记忆');
  assert.equal(P.workspacePending({ pending: 4 }), 0);
  assert.equal(P.memoryPending({ pending: 2, migrate: 0, workspace: 5 }), 0, '不出负数');
  assert.equal(P.memoryPending(null) + P.workspacePending(undefined), 0);
  assert.equal(P.splitsWorkspace(c), true);
  assert.equal(P.splitsWorkspace({ pending: 1 }), false);
  assert.equal(P.settingsTo(1, 3, '有新版本'), '/settings');
  assert.equal(P.settingsTo(0, 3, '有新版本'), '/settings');
  assert.equal(P.settingsTo(0, 0, '有新版本'), '/settings');
  assert.equal(P.settingsTo(0, 0, ''), '/settings');
});

test('跳转不丢参数：原地址的参数全带上，目标自带的（at=devices）留着，同名的以原地址为准', () => {
  assert.deepEqual(P.withSearch('/settings/memory', '?code=RK7M2Q'), { pathname: '/settings/memory', search: '?code=RK7M2Q' });
  assert.deepEqual(P.withSearch('/settings/memory', ''), { pathname: '/settings/memory', search: '' });
  assert.deepEqual(P.withSearch('/settings/workspace', '?path=covey'), { pathname: '/settings/workspace', search: '?path=covey' });
  assert.deepEqual(P.withSearch('/settings/workspace?at=devices', '?device=gpu-a'), { pathname: '/settings/workspace', search: '?at=devices&device=gpu-a' });
  assert.deepEqual(P.withSearch('/settings/workspace?at=devices', '?at=devices'), { pathname: '/settings/workspace', search: '?at=devices' }, '/settings/memory/paths?at=devices');
  assert.deepEqual(P.withSearch('/settings/workspace?at=devices', '?at=x'), { pathname: '/settings/workspace', search: '?at=x' });
  const many = P.withSearch('/settings/memory', '?scope=p%3Aabc&view=log&code=R1');
  assert.equal(many.pathname, '/settings/memory');
  assert.deepEqual(Object.fromEntries(new URLSearchParams(many.search)), { scope: 'p:abc', view: 'log', code: 'R1' });
  // 中文名字也原样
  assert.equal(new URLSearchParams(P.withSearch(P.WORKSPACE_TO, `?path=${encodeURIComponent('推荐服务')}`).search).get('path'), '推荐服务');
});

test('有没有路径与设备：推了 repos 或 nodes（错误条目也算），都没推就没有', () => {
  assert.equal(P.hasPaths(null), false);
  assert.equal(P.hasPaths({}), false);
  assert.equal(P.hasPaths({ repos: repos([]) }), true);
  assert.equal(P.hasPaths({ nodes: { error: 'x' } }), true);
  assert.equal(P.reposOf({ repos: { error: 'x' } }), null);
  assert.equal(P.errorOf({ error: '读不出来' }), '读不出来');
  assert.equal(P.errorOf(nodes([], { error: 'devices.json 坏了' })), '', '页里带 error 的设备页不是错误条目');
  assert.notEqual(P.nodesOf({ nodes: nodes([], { error: 'devices.json 坏了' }) }), null);
});

test('链接：?path= 指常用路径，?device= 指设备，?at=devices 滚到常用设备；太长的截断', () => {
  const q = (o) => ({ get: (k) => o[k] ?? null });
  assert.deepEqual(P.parsePathsLink(q({ path: ' covey ' })), { path: 'covey', device: '', at: '' });
  assert.equal(P.parsePathsLink(q({ path: 'x'.repeat(200) })).path.length, 64);
  assert.equal(P.pathHref('a b/c'), '/settings/workspace?path=a%20b%2Fc');
  assert.equal(P.deviceHref('gpu-a'), '/settings/workspace?device=gpu-a');
  assert.equal(P.atHref('suggest'), '/settings/workspace?at=suggest');
  assert.equal(P.homeLine(repos([])), '…/absolute/work');
  assert.equal(P.homeLine(null), '');
});

test('常用设备：没开多设备、只有本机、没有在加的，收成一行；有远端机器、有在加的、devices.json 坏了都展开', () => {
  assert.equal(P.devicesFolded(null), true, '没推设备页（没开多设备也没节点）');
  assert.equal(P.devicesFolded(nodes([LOCAL])), true, '只有 Covey 自己这台');
  assert.equal(P.devicesFolded(nodes([])), true);
  assert.equal(P.devicesFolded(nodes([LOCAL, row()])), false);
  assert.equal(P.devicesFolded(nodes([LOCAL], { adding: [{ alias: 'x', state: 'checking', message: '' }] })), false);
  assert.equal(P.devicesFolded(nodes([LOCAL], { adding: [{ alias: 'x', state: 'done', message: '' }] })), true);
  assert.equal(P.devicesFolded(nodes([LOCAL], { error: 'bad' })), false);
  // 旧 Covey（v45 及以前）没有 rows：看节点列表里有没有远端的
  assert.equal(P.devicesFolded({ summary: '', items: [{ alias: 'local', title: '本机', line: '', grey: false, local: true }] }), true);
  assert.equal(P.devicesFolded({ summary: '', items: [{ alias: 'b', title: 'b', line: '', grey: false, local: false }] }), false);
  assert.deepEqual(P.remoteRows(nodes([LOCAL, row()])).map((r) => r.alias), ['gpu-a']);
  assert.equal(P.canAddDevice(null), false);
  assert.equal(P.canAddDevice(nodes([], { can_add_device: false })), false);
  assert.equal(P.canAddDevice(nodes([])), true);
  assert.equal(P.canAddDevice({ summary: '', items: [] }), true, '旧 Covey 的节点页默认能加节点');
  assert.match(P.NO_DEVICES, /多设备功能/u);
});

test('常用路径每行：所在设备（有设备才写）、类型、状态（可用 / 只读 / 已冻结）', () => {
  const local = repos([item(), item({ name: 'notes', kind: 'dir', status: 'readonly' }), item({ name: 'old', status: 'frozen' })]);
  assert.deepEqual(P.rowTags(local.items[0], local), [{ text: '仓库', tone: 'queued' }, { text: '可用', tone: 'result' }]);
  assert.deepEqual(P.rowTags(local.items[1], local).map((t) => t.text), ['目录', '只读']);
  assert.deepEqual(P.rowTags(local.items[2], local), [{ text: '仓库', tone: 'queued' }, { text: '已冻结', tone: 'stopped' }]);
  const far = repos([item(), item({ name: 'logs', kind: 'dir', device: 'gpu-a' }), item({ name: 'gone', device: 'gone' })], [{ alias: 'gpu-a', title: '训练机 A', access: 'read' }]);
  assert.deepEqual(far.items.map((it) => P.rowTags(it, far)[0].text), ['本机', '训练机 A', 'gone']);
  assert.equal(P.showPlace(local), false);
  assert.equal(P.showPlace(far), true);
});

test('搜索：名字、用途、路径尾巴、所在设备都能搜到，名字开头一样的在前，最多 n 条', () => {
  const p = repos([
    item({ name: 'covey-internal', note: '公司扩展' }),
    item({ name: 'covey', note: 'Covey 核心' }),
    item({ name: 'edge', tail: 'work/edge-gateway', note: '演示网关' }),
    item({ name: 'logs', kind: 'dir', device: 'gpu-a', tail: 'data/train/logs' }),
  ], [{ alias: 'gpu-a', title: '训练机 A', access: 'read' }]);
  assert.deepEqual(P.searchPaths(p, 'covey').map((h) => h.name), ['covey', 'covey-internal']);
  assert.deepEqual(P.searchPaths(p, 'COVEY').map((h) => h.name), ['covey', 'covey-internal'], '不分大小写');
  assert.deepEqual(P.searchPaths(p, '网关').map((h) => h.name), ['edge']);
  assert.deepEqual(P.searchPaths(p, 'gateway').map((h) => h.name), ['edge'], '路径尾巴');
  assert.deepEqual(P.searchPaths(p, '训练机').map((h) => h.name), ['logs'], '所在设备');
  assert.equal(P.searchPaths(p, 'covey')[0].line, '本机 · 仓库 · Covey 核心');
  assert.equal(P.searchPaths(p, 'logs')[0].line, '训练机 A · 目录 · …/data/train/logs');
  assert.deepEqual(P.searchPaths(p, ''), []);
  assert.deepEqual(P.searchPaths(null, 'covey'), []);
  assert.equal(P.searchPaths(p, 'o', 2).length, 2);
});

test('⌘K 搜设备：别名、名字、用途都能搜到，本机写“本机”，别名或名字开头一样的在前；旧 Covey 只有 items 也认', () => {
  const p = nodes([LOCAL, row(), row({ alias: 'mac', title: 'Mac mini', note: '个人 Mac mini', access: 'write' })]);
  assert.deepEqual(P.searchDevices(p, 'gpu').map((h) => h.alias), ['gpu-a']);
  assert.deepEqual(P.searchDevices(p, '训练').map((h) => h.alias), ['gpu-a'], '名字');
  assert.equal(P.searchDevices(p, 'gpu')[0].line, '只读 · gpu-a');
  assert.equal(P.searchDevices(p, '个人')[0].line, '可写 · mac · 个人 Mac mini', '用途');
  assert.deepEqual(P.searchDevices(p, '本机').map((h) => h.alias), ['local']);
  assert.equal(P.searchDevices(p, '本机')[0].line, '本机 · local');
  assert.deepEqual(P.searchDevices(p, ''), []);
  assert.deepEqual(P.searchDevices(null, 'gpu'), []);
  const old = { summary: '', items: [{ alias: 'gpu-b', title: '训练机 B', line: '', grey: false, local: false }] };
  assert.deepEqual(P.searchDevices(old, 'gpu').map((h) => h.alias), ['gpu-b']);
});

test('页面：设置左侧目录模型下面是工作空间、记忆，各挂自己的角标；工作空间嵌路径与设备和归它的待审核，记忆页没有两段切换；旧地址带参数跳走', () => {
  const st = src('Settings.tsx');
  // 页签和零件拆进 settings/（T1171）：旧东西在整个设置页里都不许有
  const all = ['Settings.tsx', 'settings/parts.tsx', 'settings/ModelPicker.tsx', 'settings/ConfigTab.tsx', 'settings/LegacyTabs.tsx', 'settings/ProxyTab.tsx', 'settings/SearchResults.tsx'].map(src).join('\n');
  for (const gone of ['ReposTab', 'DevicesTab', 'NodesTab', 'RepoRow', 'DeviceAdd', "case 'repos'", "case 'nodes'", 'repoRedirect', 'to="/memory"', 'hasPaths(snap']) assert.ok(!all.includes(gone), gone);
  assert.match(st, /settingsTabsLeft\(RP\.tabsWithRepos\(/u);
  assert.match(st, /const moved: string \| null = movedTo\(tab, sub\);/u);
  assert.match(st, /if \(moved\) return <Navigate to=\{withSearch\(moved, loc\.search\)\} replace \/>;/u);
  assert.match(st, /settingsTabs\(covTabs, \{ workspace: workspaceOn\(snap\.data\), memory: memoryOn \}\)/u);
  assert.match(st, /<MemoryPane sub=\{sub\} \/>/u);
  assert.match(st, /<WorkspacePane \/>/u);
  assert.match(st, /mem\.mode === 'v37' \? <MainMemory \/>/u);
  assert.ok(st.includes('data-testid="settings-memory-pending"') && st.includes('data-testid="settings-workspace-pending"'));
  for (const f of ['Workspace.tsx', 'MachineCard.tsx', 'PathRows.tsx']) assert.ok(!src(f).includes("from './Settings'"), `${f}：设置页和工作空间不互相引用，共用的在 settingsOps.tsx`);
  const mc = src('MemoryCenter.tsx');
  for (const gone of ['SegBar', '<PathsDevices', '去路径与设备', 'segs']) assert.ok(!mc.includes(gone), gone);
  assert.match(mc, /PD\.searchPaths\(repos, q\)/u);
  assert.match(mc, /<ReviewBlock rows=\{reviewRows\} ctx=\{ctx\} elsewhere=\{elsewhere\} defaultOpen=\{link\.review\} \/>/u);
  assert.ok(mc.includes('data-testid="memory-review-elsewhere"'));
  assert.ok(!mc.includes('<Head'), '嵌在设置页里，不另画页头');
  assert.ok(mc.includes('mc mc-embed'));
  assert.ok(mc.includes('data-testid="memory-path-hit"'));
  const ws = src('Workspace.tsx');
  assert.ok(!ws.includes('PathsDevices'), 'B2：路径与设备拆成按机器分组的卡（MachineCard.tsx、PathRows.tsx）');
  assert.match(ws, /pool\.review\.filter\(isWorkspaceReview\)/u);
  assert.ok(ws.includes('id="ws-suggest-path"') && src('HomeDoc.tsx').includes('id="ws-suggest-env"') && src('EnvCard.tsx').includes('data-testid="workspace-review-env"'));
  const search = src('Search.tsx');
  for (const have of ['data-testid="search-path-hit"', 'data-testid="search-device-hit"', 'hrefIn(m.scope, m.code)']) assert.ok(search.includes(have), have);
  const pd = ws + src('MachineCard.tsx') + src('PathRows.tsx');
  for (const have of ['data-testid="paths-home"', '添加远端设备', '添加路径', 'id="ws-devices"', 'W.pathId(it.name)', "what: 'device_check'", 'DV.accessPayload', 'RP.repoSetPayload', 'RP.prunePayload']) assert.ok(pd.includes(have), have);
  const shell = shellSrc();
  assert.ok(!shell.includes('nav-memory') && !shell.includes('<span className="t">记忆</span>'), '侧栏主导航没有记忆');
  assert.ok(shell.includes('data-testid="settings-pending"'), '左下角「设置」透出待审核');
  assert.equal((shell.match(/settingsTo\(pend\.memory, pend\.workspace, /gu) ?? []).length, 1, '左下角的「设置」先去待处理的那一类');
  assert.match(shell, /return \{ memory, workspace, total: memory \+ workspace \};/u);
  const app = readFileSync(join(CV, '..', 'app.tsx'), 'utf8');
  assert.match(app, /<Route path="settings\/:tab\/:sub" element=\{<SettingsPage \/>\} \/>/u);
  assert.match(app, /<Route path="memory" element=\{<MemoryMoved \/>\} \/>/u);
  assert.match(app, /<Route path="memory\/:tab" element=\{<MemoryMoved \/>\} \/>/u);
});

test('样式：工作空间不写死颜色，不横向滚动；记忆页没有两段切换的样式了，手机专项索引名字长时时间不换行', () => {
  const css = src('workspace.css').replace(/rgba\([^)]*\)/gu, '');
  assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b/iu);
  assert.doesNotMatch(css, /overflow-x:\s*(auto|scroll)/u);
  assert.match(css, /prefers-reduced-motion/u);
  const mc = src('memorycenter.css');
  assert.ok(!mc.includes('.mc-seg'));
  assert.match(mc.slice(mc.indexOf('@media (max-width:767px)')), /\.cv \.mc-pidx-name\{flex:1 1 0\}/u);
});
