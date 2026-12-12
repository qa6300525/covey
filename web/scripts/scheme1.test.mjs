// 方案 1（常驻专项树 + 顶部多话题标签页）核心纯函数与 4 项痛点修复单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/scheme1.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as WT from '../client/src/cv/workTabs.ts';
import * as SL from '../client/src/cv/splitLayout.ts';
import { dateDividerLabel } from '../client/src/cv/format.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as U from '../client/src/cv/upgrade.ts';
import * as G from '../client/src/cv/groups.ts';
import * as P from '../client/src/cv/sidePrefs.ts';
import { anchorPop } from '../client/src/cv/popPlace.ts';
import { projectAvatarShape, projectRenameShape, topicMoveShape } from '../server/modules/workbench/workbench.outbox-check.ts';
import { PROJECT_AVATARS, PROJECT_TITLE_MAX } from '../shared/api.interface.ts';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('工作标签栏：解析路由、增删标签、关闭激活标签回落相邻项、上限裁剪与快照清理', () => {
  assert.deepEqual(WT.parseWorkRoute('/topics/t1'), { type: 'topic', key: 't1' });
  assert.deepEqual(WT.parseWorkRoute('/projects/p1/memory'), { type: 'project', key: 'p1' });
  assert.deepEqual(WT.parseWorkRoute('/'), { type: 'board', key: 'board' });
  assert.equal(WT.parseWorkRoute('/settings/workspace'), null);
  assert.equal(WT.isSettingsPath('/settings/workspace'), true);
  assert.equal(WT.isSettingsPath('/topics/t1'), false);

  let tabs = [];
  tabs = WT.addTab(tabs, { type: 'topic', key: 't1' });
  tabs = WT.addTab(tabs, { type: 'project', key: 'p1' });
  tabs = WT.addTab(tabs, { type: 'topic', key: 't2' });
  // 重复加入不改原顺序
  assert.deepEqual(WT.addTab(tabs, { type: 'project', key: 'p1' }), tabs);
  // 关标签走窗格分组状态机：看板默认保留在窗格里，关闭非当前标签不切页，关闭当前标签切到相邻项，其余全关后回到看板 /
  let st = SL.createInitialPaneLayout();
  for (const t of tabs) st = SL.openTabPure(st, t).state;
  const at = (state) => SL.paneTargetPath(SL.focusedPaneOf(state).target);
  assert.equal(at(st), '/topics/t2');
  const r1 = SL.closeTabPure(st, 'project:p1');
  assert.equal(at(r1), '/topics/t2');
  assert.deepEqual(SL.allTabsOf(r1).map(WT.tabId), ['board', 'topic:t1', 'topic:t2']);
  const r2 = SL.closeTabPure(r1, 'topic:t2');
  assert.equal(at(r2), '/topics/t1');
  const r3 = SL.closeTabPure(r2, 'topic:t1');
  assert.equal(at(r3), '/');
  assert.deepEqual(SL.allTabsOf(r3), [{ type: 'board', key: 'board' }]);
  // 上限裁剪
  let many = [];
  for (let i = 1; i <= 15; i += 1) many = WT.addTab(many, { type: 'topic', key: `t${i}` }, 12);
  assert.equal(many.length, 12);
  assert.equal(many[0].key, 't4');
  // 清理不存在项与持久化解析
  const pruned = WT.pruneTabs([{ type: 'topic', key: 't1' }, { type: 'topic', key: 'gone' }, { type: 'project', key: 'p1' }], new Set(['t1']), new Set(['p1']));
  assert.deepEqual(pruned.map(WT.tabId), ['topic:t1', 'project:p1']);
  assert.deepEqual(WT.parseStoredTabs(JSON.stringify([{ type: 'topic', key: 't1' }, { type: 'bad', key: 'x' }, { type: 'topic', key: 't1' }])), [{ type: 'topic', key: 't1' }]);
});

test('跨天日期分隔线：今天 / 昨天 / 同年月-日 / 跨年完整日期（上海时区）', () => {
  const now = Date.parse('2026-12-04T14:00:00+08:00') / 1000;
  assert.equal(dateDividerLabel(Date.parse('2026-12-04T09:10:00+08:00') / 1000, now), '今天 12-04');
  assert.equal(dateDividerLabel(Date.parse('2026-12-03T22:30:00+08:00') / 1000, now), '昨天 12-03');
  assert.equal(dateDividerLabel(Date.parse('2026-11-28T11:00:00+08:00') / 1000, now), '11-28');
  assert.equal(dateDividerLabel(Date.parse('2025-12-31T23:59:00+08:00') / 1000, now), '2025-12-31');
});

test('乐观更新与失败回滚：stop 立即标 stopping，answer 立即移走待答问题并切状态，失败时无损恢复', () => {
  const runningTopic = { key: 't1', kind: 'topic', tone: 'running', progress: { phase: '跑单测' } };
  const snap1 = { topics: [runningTopic], projects: [], questions: [] };
  const optStop = K.applyOptimistic(snap1, { kind: 'stop', topic_key: 't1', payload: {} });
  assert.ok(optStop);
  assert.equal(optStop.snap.topics[0].progress?.stopping, true);
  const rolled1 = K.undoOptimistic(optStop.snap, optStop.mark);
  assert.equal(rolled1?.topics[0], runningTopic);

  const waitTopic = { key: 't2', kind: 'topic', tone: 'waiting' };
  const q = { token: 'tk-1', topic_key: 't2', state: 'open', questions: [] };
  const snap2 = { topics: [waitTopic], projects: [], questions: [q] };
  const optAns = K.applyOptimistic(snap2, { kind: 'answer', topic_key: 't2', payload: { token: 'tk-1', answers: { a: '1' } } });
  assert.ok(optAns);
  assert.equal(optAns.snap.topics[0].tone, 'running');
  assert.equal(optAns.snap.questions.length, 0);
  const rolled2 = K.undoOptimistic(optAns.snap, optAns.mark);
  assert.equal(rolled2?.topics[0], waitTopic);
  assert.deepEqual(rolled2?.questions, [q]);
});

test('更新页 lastLine 与摘要：正常状态与 partial 不再误标红，真失败才标红', () => {
  const now = Date.parse('2026-12-04T13:00:00+08:00') / 1000;
  const base = { live: 'a', latest: 'b', available: false, bridge: true, web: { kind: 'miaoda', current: true, manual: false }, count: 2, changes: [
    { repo: 'covey', sha: '11112222', subject: '网页工作台重构', at: now },
    { repo: 'covey-internal', sha: '33334444', subject: '扩展修复', at: now },
  ], checked_at: now, checking: false, error: '', blocked: '', running: null, last: null };
  for (const st of ['done', 'ok', 'success', 'noop', 'current', 'up_to_date', 'skipped']) {
    const r = U.lastLine({ ...base, last: { state: st, message: '', at: now - 60, log: '', tail: [] } }, now);
    assert.equal(r?.bad, false, `状态 ${st} 不应标红`);
    assert.equal(r?.tone, 'ok');
  }
  const part = U.lastLine({ ...base, last: { state: 'partial', message: '网页待发布', at: now - 60, log: '', tail: [] } }, now);
  assert.equal(part?.bad, false);
  assert.equal(part?.tone, 'warn');
  const fail = U.lastLine({ ...base, last: { state: 'failed', message: '拉取失败', at: now - 60, log: '', tail: [] } }, now);
  assert.equal(fail?.bad, true);
  assert.equal(fail?.tone, 'bad');
  assert.match(U.summarizeChanges({ ...base, core_count: 1, ext_count: 1, web_count: 1 }), /共 2 项更新.*核心 1 项 · 扩展 1 项.*网页工作台改动 1 项/u);
  assert.equal(U.summarizeChanges(base), '共 2 项更新（核心 1 项 · 扩展 1 项）');
});

test('群聊权限（T1274 对齐）：活跃群话题省略 ops 全放行，退群后按 ops 限制并给出清晰文案', () => {
  const activeGroup = { chat: { key: 'c1', name: '推理群', left: false }, ops: undefined };
  assert.equal(G.isLeftGroup(activeGroup), false);
  assert.equal(G.topicAllows(activeGroup, 'say'), true);
  assert.equal(G.topicAllows(activeGroup, 'answer'), true);
  const leftGroup = { chat: { key: 'c1', name: '推理群', left: true }, ops: ['seen', 'dismiss', 'topic_pin', 'topic_rename'] };
  assert.equal(G.isLeftGroup(leftGroup), true);
  assert.equal(G.topicAllows(leftGroup, 'say'), false);
  assert.equal(G.topicAllows(leftGroup, 'topic_pin'), true);
  assert.match(G.readonlyWords(leftGroup), /机器人已不在该群/u);
});

test('侧栏拖拽排序纯函数（自定义顺序、重排与持久化解析）', () => {
  const items = [{ k: 'a' }, { k: 'b' }, { k: 'c' }, { k: 'd' }];
  assert.deepEqual(P.applySavedOrder(items, (x) => x.k, ['c', 'a']).map((x) => x.k), ['c', 'a', 'b', 'd']);
  assert.deepEqual(P.reorderKeys(['a', 'b', 'c', 'd'], 'd', 'b', 'before'), ['a', 'd', 'b', 'c']);
  assert.deepEqual(P.reorderKeys(['a', 'b', 'c', 'd'], 'a', 'c', 'after'), ['b', 'c', 'a', 'd']);
  assert.deepEqual(P.reorderKeys(['a', 'b', 'c'], 'b', 'b', 'before'), ['a', 'b', 'c']);
  assert.deepEqual(P.parseKeyList('["p2","p1","p2","",123]'), ['p2', 'p1']);
  assert.deepEqual(P.parseTopicOrderMap('{"p1":["t2","t1"],"bad":1}'), { p1: ['t2', 't1'] });
});

test('v66 契约形状校验与乐观更新回滚（topic_move / project_rename / project_avatar）', () => {
  assert.deepEqual(topicMoveShape({ project_key: 'p01ui001' }, 't1', ''), { project_key: 'p01ui001' });
  assert.deepEqual(topicMoveShape({ project_key: null }, 't1', ''), { project_key: null });
  assert.deepEqual(topicMoveShape({ project_key: '' }, 't1', ''), { project_key: null });
  assert.ok('error' in topicMoveShape({ project_key: 'bad id!' }, 't1', ''));
  assert.ok('error' in topicMoveShape({ project_key: null, extra: 1 }, 't1', ''));
  assert.ok('error' in topicMoveShape({ project_key: 'p01ui001' }, '', 'p01ui001'));

  assert.deepEqual(projectRenameShape({ title: '  新专项   名称  ' }, '', 'p01ui001'), { title: '新专项 名称' });
  assert.ok('error' in projectRenameShape({ title: '   ' }, '', 'p01ui001'));
  assert.ok('error' in projectRenameShape({ title: '长'.repeat(PROJECT_TITLE_MAX + 1) }, '', 'p01ui001'));
  assert.ok('error' in projectRenameShape({ title: 'x', extra: 1 }, '', 'p01ui001'));
  assert.ok('error' in projectRenameShape({ title: 'x' }, 't1', 'p01ui001'));

  assert.deepEqual(projectAvatarShape({ avatar: PROJECT_AVATARS[0] }, '', 'p01ui001'), { avatar: PROJECT_AVATARS[0] });
  assert.ok('error' in projectAvatarShape({ avatar: 'bad-pic' }, '', 'p01ui001'));
  assert.ok('error' in projectAvatarShape({ avatar: PROJECT_AVATARS[0], x: 1 }, '', 'p01ui001'));

  const proj = { key: 'p01ui001', title: '旧专项', avatar: 'G-1' };
  const topic = { key: 't1', kind: 'topic', project_key: null };
  const snap = { topics: [topic], projects: [proj], questions: [] };
  const optMove = K.applyOptimistic(snap, { kind: 'topic_move', topic_key: 't1', payload: { project_key: 'p01ui001' } });
  assert.equal(optMove?.snap.topics[0].project_key, 'p01ui001');
  assert.equal(K.undoOptimistic(optMove?.snap, optMove.mark)?.topics[0], topic);

  const optRename = K.applyOptimistic(snap, { kind: 'project_rename', project_key: 'p01ui001', payload: { title: '新专项' } });
  assert.equal(optRename?.snap.projects[0].title, '新专项');
  assert.equal(K.undoOptimistic(optRename?.snap, optRename.mark)?.projects[0], proj);

  const optAv = K.applyOptimistic(snap, { kind: 'project_avatar', project_key: 'p01ui001', payload: { avatar: 'meme-chill-guy' } });
  assert.equal(optAv?.snap.projects[0].avatar, 'meme-chill-guy');
  assert.equal(K.undoOptimistic(optAv?.snap, optAv.mark)?.projects[0], proj);
});

test('顶部标签页快捷键：Ctrl+Tab、Cmd+1..9、macOS Option 物理键 e.code（防 ¡™£¢ 误判）与输入法组词保护', () => {
  const tabs = Array.from({ length: 10 }, (_, i) => ({ type: i === 0 ? 'project' : 'topic', key: `k${i + 1}` }));
  const id0 = WT.tabId(tabs[0]);
  const id9 = WT.tabId(tabs[9]);
  // Ctrl+Tab / Ctrl+Shift+Tab 循环切页
  assert.deepEqual(WT.matchTabShortcut({ key: 'Tab', code: 'Tab', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, tabs, id0, true), { type: 'switch', tab: tabs[1] });
  assert.deepEqual(WT.matchTabShortcut({ key: 'Tab', code: 'Tab', ctrlKey: true, metaKey: false, altKey: false, shiftKey: true }, tabs, id0, true), { type: 'switch', tab: tabs[9] });
  // macOS Cmd+2 与 Cmd+9（9 跳末项）
  assert.deepEqual(WT.matchTabShortcut({ key: '2', code: 'Digit2', ctrlKey: false, metaKey: true, altKey: false, shiftKey: false }, tabs, id0, true), { type: 'switch', tab: tabs[1] });
  assert.deepEqual(WT.matchTabShortcut({ key: '9', code: 'Digit9', ctrlKey: false, metaKey: true, altKey: false, shiftKey: false }, tabs, id0, true), { type: 'switch', tab: tabs[9] });
  // macOS Option+1 产出 e.key='¡'、Option+9 产出 e.key='ª'，靠物理键 e.code 仍精准命中
  assert.deepEqual(WT.matchTabShortcut({ key: '¡', code: 'Digit1', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, tabs, id9, true), { type: 'switch', tab: tabs[0] });
  assert.deepEqual(WT.matchTabShortcut({ key: 'ª', code: 'Digit9', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, tabs, id0, true), { type: 'switch', tab: tabs[9] });
  // Option+[ / Option+] / Option+W（物理键 BracketLeft / BracketRight / KeyW）
  assert.deepEqual(WT.matchTabShortcut({ key: '“', code: 'BracketLeft', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, tabs, id0, true), { type: 'switch', tab: tabs[9] });
  assert.deepEqual(WT.matchTabShortcut({ key: '‘', code: 'BracketRight', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, tabs, id0, true), { type: 'switch', tab: tabs[1] });
  assert.deepEqual(WT.matchTabShortcut({ key: '∑', code: 'KeyW', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, tabs, id0, true), { type: 'close', tab: tabs[0] });
  // 全平台 Ctrl+1..9：1..8 切第 1..8 张，9 跳最后一张（macOS 与非 macOS 均生效，输入框聚焦时仍可切签）
  for (const mac of [true, false]) {
    assert.deepEqual(WT.matchTabShortcut({ key: '1', code: 'Digit1', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, tabs, id9, mac, true), { type: 'switch', tab: tabs[0] });
    assert.deepEqual(WT.matchTabShortcut({ key: '3', code: 'Digit3', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, tabs, id0, mac, false), { type: 'switch', tab: tabs[2] });
    assert.deepEqual(WT.matchTabShortcut({ key: '8', code: 'Digit8', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, tabs, id0, mac, false), { type: 'switch', tab: tabs[7] });
    assert.deepEqual(WT.matchTabShortcut({ key: '9', code: 'Digit9', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, tabs, id0, mac, false), { type: 'switch', tab: tabs[9] });
    assert.equal(WT.mightBeWorkBarShortcut({ key: '1', code: 'Digit1', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, mac), true);
    assert.equal(WT.matchTabShortcut({ key: '1', code: 'Digit1', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false, isComposing: true }, tabs, id9, mac, true), null);
    assert.equal(WT.matchTabShortcut({ key: '1', code: 'Digit1', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, tabs, id9, mac, false, true), null);
  }
  // 锁定选项卡受关闭快捷键保护，返回 close-locked
  const lockedTabs = [{ type: 'board', key: 'board', pinned: true }, tabs[0], tabs[1]];
  assert.deepEqual(WT.matchTabShortcut({ key: '∑', code: 'KeyW', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, lockedTabs, 'board', true, false), { type: 'close-locked', tab: lockedTabs[0] });
  assert.deepEqual(WT.matchTabShortcut({ key: 'w', code: 'KeyW', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, lockedTabs, 'board', true, true), { type: 'close-locked', tab: lockedTabs[0] });
  // 恢复关闭的选项卡：macOS Cmd+Shift+T、全平台 Ctrl+Shift+T 与备用键 Option/Alt+Shift+T
  assert.deepEqual(WT.matchTabShortcut({ key: 'T', code: 'KeyT', ctrlKey: false, metaKey: true, altKey: false, shiftKey: true }, tabs, id0, true, false), { type: 'reopen-closed' });
  assert.deepEqual(WT.matchTabShortcut({ key: 'T', code: 'KeyT', ctrlKey: true, metaKey: false, altKey: false, shiftKey: true }, tabs, id0, false, false), { type: 'reopen-closed' });
  assert.deepEqual(WT.matchTabShortcut({ key: 'ˇ', code: 'KeyT', ctrlKey: false, metaKey: false, altKey: true, shiftKey: true }, tabs, id0, true, true), { type: 'reopen-closed' });
  // 输入法组词中一律不拦截
  assert.equal(WT.matchTabShortcut({ key: '¡', code: 'Digit1', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false, isComposing: true }, tabs, id9, true), null);
  // 悬停提示文案
  assert.equal(WT.tabShortcutHint(0, 10, true), '（Ctrl+1 / ⌥1）');
  assert.equal(WT.tabShortcutHint(9, 10, true), '（Ctrl+9 / ⌥9）');
  assert.equal(WT.tabShortcutHint(8, 10, true), '');
  assert.equal(WT.tabShortcutHint(0, 5, false), '（Ctrl+1 / Alt+1）');
});

test('浮层安全边界定位 anchorPop：桌面 1440 / 窄屏 1000 / 手机 390 下自动翻转夹紧，不被侧栏或屏幕裁切', () => {
  // 1440px 专项负责人对话页：左侧边栏宽 264px（安全左界 272），胶囊偏左（440..524），360px 浮层按 right 对齐会撞侧栏，自动翻转为左对齐（440..800）
  const p1440 = anchorPop({
    trigger: { left: 440, right: 524, top: 96, bottom: 126 },
    width: 360,
    height: 260,
    viewport: { width: 1440, height: 900 },
    bounds: { left: 272, right: 1432 },
    align: 'right',
  });
  assert.equal(p1440.left, 440);
  assert.equal(p1440.width, 360);
  assert.ok(p1440.left >= 272 && p1440.left + p1440.width <= 1432);

  // 1000px 窄电脑：安全左界 64，右侧触发器保持右对齐不越右界
  const p1000 = anchorPop({
    trigger: { left: 910, right: 984, top: 48, bottom: 78 },
    width: 340,
    height: 280,
    viewport: { width: 1000, height: 800 },
    bounds: { left: 64, right: 992 },
    align: 'right',
  });
  assert.ok(p1000.left >= 64 && p1000.left + p1000.width <= 992);

  // 390px 手机：自动收缩并严格夹在 [8, 382] 内
  const p390 = anchorPop({
    trigger: { left: 20, right: 100, top: 80, bottom: 110 },
    width: 440,
    height: 240,
    viewport: { width: 390, height: 844 },
    bounds: { left: 8, right: 382 },
    align: 'right',
  });
  assert.equal(p390.left, 8);
  assert.equal(p390.width, 374);
  assert.ok(p390.left >= 8 && p390.left + p390.width <= 382);
});

test('专项页对话优先（无冗余开关与对话态停 report）、侧栏跨专项拖放/改名/性能隔离与保活接线', () => {
  const proj = readCv('ProjectPage.tsx');
  assert.doesNotMatch(proj, /project-default-view-toggle/u);
  assert.match(proj, /useReport\(key,\s*needReport\)/u);
  assert.match(proj, /data-testid="project-head-avatar"/u);
  assert.match(proj, /if \(rest\.startsWith\('\/rail'\)\) return <Navigate to=\{\{ pathname: `\$\{base\}\/brief`, hash: `#\$\{RESOURCES_ID\}` \}\} replace \/>;/u);
  assert.match(proj, /data-testid="project-ended-readonly-bar"/u);
  const st = readCv('Settings.tsx');
  assert.doesNotMatch(st, /settings-project-default-view/u);
  const side = readCv('Sidebar.tsx');
  assert.doesNotMatch(side, /data-testid="side-rename-btn"|data-testid="side-project-rename-btn"/u);
  assert.doesNotMatch(side, /startRename\(/u);
  assert.match(side, /openWorkTabPermanent\(tab\)/u);
  assert.match(side, /data-testid="side-topic-more-btn"/u);
  assert.match(side, /data-testid="side-project-more-btn"/u);
  assert.match(side, /data-testid="side-butler-more-btn"/u);
  const sideMenu = readCv('SideMenu.tsx');
  assert.match(sideMenu, /data-testid="side-menu-topic-rename"/u);
  assert.match(sideMenu, /data-testid="side-menu-project-rename"/u);
  assert.match(side, /data-testid="side-loose-dropzone"/u);
  assert.match(side, /data-testid="side-drop-into-pill"/u);
  assert.match(side, /useTopicDragCls\(/u);
  assert.match(side, /saveProjectOrder\(reorderKeys\(/u);
  assert.match(side, /savePinOrder\(reorderKeys\(/u);
  assert.match(side, /saveTopicOrder\(/u);
  assert.match(side, /data-testid="side-pin-dropzone"/u);
  const sh = readCv('Shell.tsx');
  assert.match(sh, /dynamic=\{dynamicKeep\}/u);
  assert.match(sh, /<ProjectAvatarPicker \/>/u);
  const ct = readCv('chatTurn.tsx');
  const wf = readCv('Waterfall.tsx');
  assert.match(ct, /<ProcessStream\b/u);
  assert.match(wf, /live-progress-notes/u);
  assert.match(wf, /data-testid="steps-truncated-note"/u);
});

test('运行态进展说明分块与总步数截断统计（v66）', async () => {
  const { splitLiveProgress, turnStats, turnTotalSteps } = await import('../client/src/cv/lib.ts');
  const mkSteps = (n, thinks = 0) => Array.from({ length: n }, (_, i) => ({
    id: `s${i}`,
    kind: i < thinks ? 'think' : 'command',
    label: `执行命令：step ${i}`,
    started_at: 1000 + i,
    ended_at: 1001 + i,
    status: 'done',
  }));

  // 未截断或旧快照（缺省 total_steps）：完全回退 steps.length
  const plainTurn = { steps: mkSteps(12, 2), seconds: 30 };
  assert.equal(turnTotalSteps(plainTurn), 12);
  assert.deepEqual(turnStats(plainTurn), { tools: 10, thinks: 2, total: 12, shown: 12, truncated: false, seconds: 30 });

  // 80 步截断（共 251 步）：展示真实总步数并标出截断
  const truncTurn = { steps: mkSteps(80, 3), total_steps: 251, seconds: 3600 };
  assert.equal(turnTotalSteps(truncTurn), 251);
  assert.deepEqual(turnStats(truncTurn), { tools: 251, thinks: 0, total: 251, shown: 80, truncated: true, seconds: 3600 });

  // 运行态进展说明：3 条以内全展；108 条默认露出最新 3 条、其余折叠
  const few = splitLiveProgress('第一条进展\n\n第二条进展', 3);
  assert.deepEqual(few, { blocks: ['第一条进展', '第二条进展'], earlier: [], recent: ['第一条进展', '第二条进展'] });

  const manyBody = Array.from({ length: 108 }, (_, i) => `第 ${i + 1} 条进展说明`).join('\n\n');
  const many = splitLiveProgress(manyBody, 3);
  assert.equal(many.blocks.length, 108);
  assert.equal(many.earlier.length, 105);
  assert.deepEqual(many.recent, ['第 106 条进展说明', '第 107 条进展说明', '第 108 条进展说明']);

  // 围栏代码块里的空行不被拆散
  const withCode = splitLiveProgress('开始排查\n\n```ts\nconst a = 1;\n\nconst b = 2;\n```\n\n完成检查', 2);
  assert.equal(withCode.blocks.length, 3);
  assert.equal(withCode.earlier.length, 1);
  assert.match(withCode.recent[0], /const a = 1;\n\nconst b = 2;/u);
});

test('方案 A v2 全站降饱和轻彩 Txxx 胶囊由 badge.css + tokens.css 统一提供，不被洗成透明灰字或白字', () => {
  const badgeCss = readCv('badge.css');
  const tokensCss = readCv('tokens.css');
  const roomCss = readCv('room.css');
  assert.match(badgeCss, /\.cv\s+\.a-tbadge\s*\{/u, 'badge.css 须定义 .cv .a-tbadge 轻彩胶囊基类');
  assert.match(badgeCss, /background:\s*var\(--tid-bg,/u, 'badge.css 须读取 --tid-bg 降饱和淡底');
  assert.match(badgeCss, /color:\s*var\(--tid-fg,/u, 'badge.css 须读取 --tid-fg 同色相高可读字色');
  assert.match(tokensCss, /--ui-tid-0-bg:/u);
  assert.match(tokensCss, /--ui-tid-11-fg:/u);
  assert.doesNotMatch(roomCss, /\.a-tbadge\{[^}]*color:\s*#fff/u, 'room.css 不得把轻彩 T 号胶囊文字硬写成白字');
  assert.doesNotMatch(readCv('board-v4.css'), /\.nb-board[^{]*\.a-tbadge[^{]*\{[^}]*background:\s*transparent/u);
  assert.doesNotMatch(readCv('chat-v4.css'), /\.qs-row\.on[^{]*\.a-tbadge[^{]*\{[^}]*background:\s*transparent/u);
  assert.doesNotMatch(readCv('chat-v4.css'), /\.cv\s+\.msg\s+\.who\s+span\s*\{/u, 'chat-v4.css 不得用宽泛 span 覆写对话消息头 .a-tbadge 字色');
  assert.match(readCv('Sidebar.tsx'), /<TopicBadge\s+number=\{n\}\s*\/>/u, 'Sidebar.tsx 全宽与收起侧栏均须复用 TopicBadge');
  assert.match(readCv('PaneTabBar.tsx'), /<TopicBadge\s+number=\{t\.number\}\s+className="wt-code"\s*\/>/u, 'PaneTabBar.tsx 话题签须复用 TopicBadge');
  assert.doesNotMatch(readCv('desktop-v4.css'), /\.cv:not\(\.m\)\s+\.wt-code\s*\{[^}]*color:/u, 'desktop-v4.css 不得把 .wt-code 写死为灰字');
});

test('工作标签栏菜单操作与拖拽排序纯函数（关闭其他/右侧/全部、reorderTabs 与快捷键随顺序生效）', () => {
  const base = [
    { type: 'topic', key: 't1' },
    { type: 'project', key: 'p1' },
    { type: 'topic', key: 't2' },
    { type: 'topic', key: 't3' },
  ];
  // 拖拽重排：把 t3 移到第 1 位，边界夹紧，无变化返回原引用
  const moved = WT.reorderTabs(base, 'topic:t3', 0);
  assert.deepEqual(moved.map(WT.tabId), ['topic:t3', 'topic:t1', 'project:p1', 'topic:t2']);
  assert.equal(WT.reorderTabs(base, 'topic:t1', 0), base);
  assert.deepEqual(WT.reorderTabs(base, 'topic:t1', 99).map(WT.tabId), ['project:p1', 'topic:t2', 'topic:t3', 'topic:t1']);
  // 快捷键按新顺序生效
  const hit1 = WT.matchTabShortcut({ key: '1', code: 'Digit1', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, moved, 'topic:t1', true);
  assert.deepEqual(hit1, { type: 'switch', tab: { type: 'topic', key: 't3' } });

  // 菜单的关闭其他 / 右侧 / 全部按分组算：当前页被关时切到保留的标签，全关回看板
  const group = (active) => ({ version: 2, root: { type: 'leaf', id: 'g1', tabs: base, activeTabId: active }, focusedGroupId: 'g1', maximizedGroupId: null, flashGroupId: null, flashSeq: 0 });
  const at = (state) => SL.paneTargetPath(SL.focusedPaneOf(state).target);
  const o1 = SL.closeOtherTabsInGroupPure(group('topic:t3'), 'g1', 'project:p1');
  assert.deepEqual(SL.allTabsOf(o1).map(WT.tabId), ['project:p1']);
  assert.equal(at(o1), '/projects/p1');
  const o2 = SL.closeOtherTabsInGroupPure(group('topic:t1'), 'g1', 'topic:t1');
  assert.equal(at(o2), '/topics/t1');

  const r1 = SL.closeTabsToRightInGroupPure(group('topic:t3'), 'g1', 'project:p1');
  assert.deepEqual(SL.allTabsOf(r1).map(WT.tabId), ['topic:t1', 'project:p1']);
  assert.equal(at(r1), '/projects/p1');
  const unchanged = group('topic:t3');
  assert.equal(SL.closeTabsToRightInGroupPure(unchanged, 'g1', 'topic:t3'), unchanged, '已在末尾时原样返回');

  const all = SL.closeTabsPure(group('topic:t2'), base.map(WT.tabId));
  assert.deepEqual(SL.allTabsOf(all), [{ type: 'board', key: 'board' }]);
  assert.equal(at(all), '/');

  // 组件与样式防回归：去掉裸字“清其余”，换成 Base UI 图标菜单 + 右键菜单 + 双击固定 + 滚轮横滑
  const bar = readCv('PaneTabBar.tsx');
  assert.doesNotMatch(bar, /清其余/u);
  assert.match(bar, /data-testid="work-tab-more"/u);
  assert.match(bar, /data-testid="pane-tab-ctx-menu"/u);
  assert.match(bar, /onContextMenu/u);
  assert.match(bar, /onDoubleClick/u);
  assert.match(bar, /addEventListener\('wheel'/u);
});

test('负责人对话运行态接通 liveTopic 与快轮询，且侧栏/标签栏恢复旋转转圈动画', () => {
  const conv = readCv('Conversation.tsx');
  assert.match(conv, /roomKey=\{rt\.key\}[\s\S]{0,120}liveTopic=\{isRunningTurn\(ag\) \? turnTopic\(rt\.topic_key\) : undefined\}/u);
  const turnsHook = readFileSync(join(CV, '..', 'hooks', 'use-turns.ts'), 'utf8');
  assert.match(turnsHook, /export function useRoomTurns[\s\S]*refetchInterval:\s*\(q\)/u);
  assert.match(turnsHook, /t\.project_key === roomProject && \(t\.kind === 'lead' \|\| t\.kind === 'topic'\) && t\.state === '在做'/u);

  const baseCss = readCv('base-shell.css');
  const dCss = readCv('desktop-v4.css');
  // 侧栏与全局的 tone-running 必须是旋转加载环，不得把默认态压平为 border: 0 实心点
  const baseSpin = baseCss.match(/\.cv\s+\.dot\.tone-running[\s\S]*?\}/u);
  assert.ok(baseSpin, 'base-shell.css tone-running 规则应存在');
  assert.match(baseSpin[0], /animation:\s*spin-l/u);
  assert.match(baseSpin[0], /background:\s*transparent/u);
  assert.doesNotMatch(baseSpin[0], /border:\s*0/u);
  const sideSpin = dCss.match(/\.cv:not\(\.m\)\s+\.a-side\s+\.a-tlogo\s+\.dot\.tone-running[\s\S]*?\}/u);
  assert.ok(sideSpin, 'desktop-v4.css 侧栏 tone-running 规则应存在');
  assert.match(sideSpin[0], /animation:\s*spin-l/u);
  assert.match(sideSpin[0], /border:\s*2px solid/u);
  assert.doesNotMatch(sideSpin[0], /border:\s*0/u);
  assert.match(dCss, /\.cv:not\(\.m\)\s+\.a-side\s+\.a-project-avatar\s+i\.tone-running[\s\S]*animation:\s*spin-l/u);
});

test('方案 1 叙事主线交织流（v69）：时间交织归组、慢步骤筛选、超长折叠、旧快照回退与无嵌套滚框守卫', async () => {
  const PS = await import('../client/src/cv/processStream.ts');
  const S = await import('../server/modules/workbench/workbench.shapes.ts');

  // 1. 服务端 progressNotesOf 外边界校验：过滤空项、裁剪 40 条、无效 at 归 null
  assert.equal(S.progressNotesOf(undefined), undefined);
  assert.equal(S.progressNotesOf([{ id: 'x', text: '   ' }]), undefined);
  const cleaned = S.progressNotesOf([
    { id: 'n1', at: 1000.5, text: ' 先看日志 ' },
    { id: '', at: 'bad', text: '继续排查' },
    'invalid',
  ]);
  assert.deepEqual(cleaned, [
    { id: 'n1', at: 1000.5, text: '先看日志' },
    { id: 'pn-2', at: null, text: '继续排查' },
  ]);

  // 2. 带时间戳 progress_notes 与 steps 因果交织（含前置工具段 + 慢步骤 23.5 秒）
  const T0 = 1796390000;
  const steps = [
    { id: 's0', kind: 'read', label: '读取文件：/a/b/c.py', started_at: T0 - 20, ended_at: T0 - 19.5, status: 'done' },
    { id: 's1', kind: 'command', label: '执行命令：检查本机状态', detail: 'ps aux', started_at: T0 + 1, ended_at: T0 + 1.2, status: 'done' },
    { id: 's2', kind: 'command', label: '执行命令：检索飞书群', detail: 'python3 search.py', started_at: T0 + 26, ended_at: T0 + 49.5, status: 'done' },
    { id: 's3', kind: 'command', label: '执行命令：实测冷启动', started_at: T0 + 60, ended_at: null, status: 'running' },
  ];
  const pnotes = [
    { id: 'n1', at: T0, text: '先查开机自启方案' },
    { id: 'n2', at: T0 + 25, text: '查到本机重启线索，继续检索飞书群' },
    { id: 'n3', at: T0 + 58, text: '现在做纯本机冷启动实测' },
  ];
  const m = PS.buildProcessModel({
    steps,
    progressNotes: pnotes,
    live: true,
    startedAt: T0 - 20,
    elapsed: 94,
    now: T0 + 74,
  });
  assert.equal(m.mode, 'narrative');
  assert.equal(m.chapters.length, 4); // 1 前置工具段 + 3 进展章节
  assert.equal(m.chapters[0].lead, true);
  assert.deepEqual(m.chapters[0].steps.map((x) => x.key), ['s0']);
  assert.deepEqual(m.chapters[1].steps.map((x) => x.key), ['s1']);
  assert.deepEqual(m.chapters[2].steps.map((x) => x.key), ['s2']);
  assert.equal(m.chapters[2].slowestSec, 23.5);
  assert.equal(m.chapters[3].hasRunning, true);
  assert.equal(m.slowCount, 1);

  // 3. 仅慢步骤筛选：只保留含 ≥5 秒慢步骤或运行中的章节
  const slowChs = PS.filterChaptersSlow(m.chapters, true);
  assert.deepEqual(slowChs.map((c) => c.id), ['n2', 'n3']);
  assert.equal(PS.fmtStepDur(23.5), '23.5 秒');
  assert.equal(PS.fmtStepDur(14.0), '14 秒');
  assert.equal(PS.fmtStepDur(0.2), '0.2 秒');

  // 4. 超长 24 段进展折叠：结束态默认展最近 4 段，展开后全展（无嵌套滚框）
  const manyChs = Array.from({ length: 24 }, (_, i) => ({
    id: `c${i}`, at: T0 + i * 10, text: `第 ${i + 1} 段`, steps: [{ key: `k${i}` }],
    toolSec: 1, slowestSec: 1, hasRunning: false, hasSlow: false, hasFailed: false,
  }));
  const slDone = PS.sliceChapters(manyChs, { live: false, expandedEarlier: false, slowOnly: false });
  assert.equal(slDone.shown.length, 4);
  assert.equal(slDone.earlierCount, 20);
  assert.equal(slDone.earlierSteps, 20);
  const slLive = PS.sliceChapters(manyChs, { live: true, expandedEarlier: false, slowOnly: false });
  assert.equal(slLive.shown.length, 3, '运行中非简略模式默认展示最近 3 段进展提升单屏信息密度');
  assert.equal(slLive.earlierCount, 21);
  const slLiveBrief = PS.sliceChapters(manyChs, { live: true, brief: true, expandedEarlier: false, slowOnly: false });
  assert.equal(slLiveBrief.shown.length, 1);
  const slAll = PS.sliceChapters(manyChs, { live: false, expandedEarlier: true, slowOnly: false });
  assert.equal(slAll.shown.length, 24);
  assert.equal(slAll.earlierCount, 0);

  // 5. 向后兼容：旧运行态无 progress_notes 时从 liveBody 拆章节；无进展纯工具进 steps-only
  const legacyLive = PS.buildProcessModel({
    steps: steps.slice(1, 3),
    liveBody: '第一段中文进展\n\n第二段中文进展',
    live: true,
    elapsed: 60,
    now: T0 + 60,
  });
  assert.equal(legacyLive.mode, 'narrative');
  assert.equal(legacyLive.chapters.length, 2);
  assert.equal(legacyLive.chapters[1].steps.length, 2);

  const toolsOnly = PS.buildProcessModel({
    steps: steps.slice(0, 3),
    live: false,
    elapsed: 60,
    now: T0 + 60,
  });
  assert.equal(toolsOnly.mode, 'steps-only');
  assert.equal(toolsOnly.steps.length, 3);

  // 6. 慢步骤筛选边界：0.2 秒的快速失败步骤不算进 slowCount，5 秒整不算 >5 秒，5.1 秒才算慢步骤
  const edgeModel = PS.buildProcessModel({
    steps: [
      { id: 'f1', kind: 'command', label: '快速失败命令', started_at: T0, ended_at: T0 + 0.2, status: 'failed' },
      { id: 'e5', kind: 'command', label: '刚好五秒命令', started_at: T0 + 1, ended_at: T0 + 6, status: 'done' },
      { id: 's6', kind: 'command', label: '六秒慢命令', started_at: T0 + 7, ended_at: T0 + 13, status: 'done' },
    ],
    live: false,
    elapsed: 13,
    now: T0 + 13,
  });
  assert.equal(edgeModel.slowCount, 1);
  assert.deepEqual(PS.filterChaptersSlow(edgeModel.chapters, true)[0].steps.map((x) => x.key), ['s6']);

  // 7. 样式硬约束防回归：对齐 740px 对话列宽、彻底消灭 280px 嵌套滚动框、零左侧蓝竖条、全角括号文案
  const css = readCv('chat-v4.css');
  const wf = readCv('Waterfall.tsx');
  assert.match(css, /\.cv \.a-topic \.col \{\s*max-width:\s*740px;/u);
  assert.match(css, /\.cv \.ps-card[\s\S]*?max-width:\s*100%/u);
  assert.doesNotMatch(css, /\.cv \.ps-srow\.is-live[\s\S]*?border-left:\s*2px solid var\(--run\)/u);
  assert.doesNotMatch(css, /max-height:\s*280px/u);
  assert.doesNotMatch(css, /\.live-tl\.expanded/u);
  assert.doesNotMatch(wf, /ps-card\$\{[^}]*'\s*live'/u);
  assert.doesNotMatch(wf, /ps-srow\$\{[^}]*'\s*live'/u);
  assert.match(wf, /仅慢步骤（&gt;\{SLOW_STEP_SEC\} 秒）/u);
});

test('顶部标签栏 Option/Alt +1..+9 角标、拖拽防误切、?fetch=1 豁免、侧栏跨区语义与零散边界回归守卫', async () => {
  const WT = await import('../client/src/cv/workTabs.ts');
  const SP = await import('../client/src/cv/sidePrefs.ts');
  const MC = await import('../client/src/cv/memoryCenter.ts');
  const PD = await import('../client/src/cv/pathsDevices.ts');

  // 1. +1..+9 角标与按住触发条件（仅 Option/Alt，排除 Cmd/Ctrl/Shift/组字）
  assert.equal(WT.tabShortcutBadge(0, 4), '+1');
  assert.equal(WT.tabShortcutBadge(3, 4), '+4');
  assert.equal(WT.tabShortcutBadge(7, 10), '+8');
  assert.equal(WT.tabShortcutBadge(8, 10), '');
  assert.equal(WT.tabShortcutBadge(9, 10), '+9');
  assert.equal(WT.isTabHintTrigger({ key: 'Alt', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }), true);
  assert.equal(WT.isTabHintTrigger({ key: 'Meta', altKey: false, ctrlKey: false, metaKey: true, shiftKey: false }), false);
  assert.equal(WT.isTabHintTrigger({ key: 'Alt', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: true }), false);
  assert.equal(WT.isTabHintTrigger({ key: 'Alt', altKey: true, ctrlKey: true, metaKey: false, shiftKey: false }), false);

  // 2. pruneTabs 豁免正在 ?fetch=1 取回的归档老话题
  const pruned = WT.pruneTabs(
    [{ type: 'topic', key: 'live1' }, { type: 'topic', key: 'old99' }, { type: 'topic', key: 'gone' }],
    new Set(['live1']),
    new Set(),
    new Set(['old99']),
  );
  assert.deepEqual(pruned.map((t) => t.key), ['live1', 'old99']);

  // 3. PaneTabBar 源码守卫：intentProps 在前不覆盖 onTabLinkClick；双击把预览签转正（不再关闭）；失焦/切页清角标；单窗格 0 签仍留标签栏
  const bar = readCv('PaneTabBar.tsx');
  assert.match(bar, /\{\.\.\.ip\}\s*onClick=\{\(e: React\.MouseEvent<HTMLAnchorElement>\) => \{\s*onTabLinkClick\(target, e\);/u);
  assert.match(bar, /const onDoubleClickTab = [\s\S]*?promoteWorkTab\(tb\);\s*\};/u);
  assert.match(bar, /onDoubleClick=\{\(e: React\.MouseEvent\) => onDoubleClickTab\(tb, e\)\}/u, '全部工作标签通过统一渲染绑定双击固定');
  assert.match(readCv('Shell.tsx'), /collectFetchingTopicKeys\(/u);
  assert.match(bar, /window\.addEventListener\('blur', clear\)/u);
  assert.match(bar, /document\.addEventListener\('visibilitychange', onVis\)/u);
  assert.match(bar, /data-testid="wt-shortcut-badge"/u);
  assert.doesNotMatch(bar, /data-testid="wt-shortcut-hint"/u);
  assert.doesNotMatch(bar, /if \(isSettingsPath\(loc\.pathname\) \|\| !tabs\.length\) return null;/u);

  // 4. 已置顶项跨区拖拽语义：拖到专项子话题行/独立话题行按真实归属 reparent，不再画排序线后静默取消置顶
  const canDrop = (pk) => pk === 'p2';
  assert.equal(SP.topicDropMode({
    srcKey: 't1', srcZone: 'pinned', srcProjectKey: undefined, srcHasProject: false, srcIsChat: false,
    targetKey: 't2', targetZone: 'project', targetProjectKey: 'p2', canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'reparent');
  assert.equal(SP.topicDropMode({
    srcKey: 't1', srcZone: 'pinned', srcProjectKey: undefined, srcHasProject: true, srcIsChat: false,
    targetKey: 't3', targetZone: 'loose', targetProjectKey: undefined, canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'reparent');
  assert.equal(SP.topicDropMode({
    srcKey: 't1', srcZone: 'pinned', srcProjectKey: undefined, srcHasProject: false, srcIsChat: false,
    targetKey: 't3', targetZone: 'loose', targetProjectKey: undefined, canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'none');
  assert.equal(SP.topicDropMode({
    srcKey: 't1', srcZone: 'loose', srcProjectKey: undefined, srcHasProject: false, srcIsChat: false,
    targetKey: 't2', targetZone: 'pinned', targetProjectKey: undefined, canPin: false, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'none');

  // 5. 本地多词拆词搜索（记忆标题、常用路径、常用设备）
  const memHits = MC.searchTitles([['R12AB', '修改代码先跑前端单测', 'global:1', 'rule', 'global']], '代码 单测');
  assert.equal(memHits.length, 1);
  const pathHits = PD.searchPaths({ items: [{ name: 'covey-web', note: '前端工作台仓库', tail: 'work/covey' }] }, 'covey 工作台');
  assert.equal(pathHits.length, 1);
  const devHits = PD.searchDevices({ rows: [{ alias: 'office-mac', title: '办公 Mac', note: '跑浏览器验收', local: false, access: 'write' }] }, 'mac 验收');
  assert.equal(devHits.length, 1);

  // 6. ActRow 去内部词、Workspace 深链含 advOpen、侧栏精简「只看活跃」与零位移放置区
  assert.doesNotMatch(readCv('ActRow.tsx'), /Bridge/u);
  assert.match(readCv('ActRow.tsx'), /hl = false/u);
  assert.match(readCv('Workspace.tsx'), /\[target, ready, advOpen,/u);
  assert.match(readCv('Sidebar.tsx'), /<span>只看活跃<\/span>/u);
  assert.doesNotMatch(readCv('Sidebar.tsx'), /<span>失败<\/span>/u);
  assert.match(readCv('Sidebar.tsx'), /a-pin-drop-float/u);
  assert.match(readCv('Sidebar.tsx'), /a-loose-pill/u);

  // 7. 终轮复审 5 项缺陷与 5 处打磨守卫
  assert.equal(WT.isTabHintTrigger({ key: 'Alt', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, true), false, '输入框聚焦时 Option 跳词不触发顶栏标签角标');
  assert.equal(WT.isEditableElement({ tagName: 'TEXTAREA' }), true);
  assert.equal(WT.isEditableElement({ tagName: 'DIV', isContentEditable: true }), true);
  assert.equal(WT.isEditableElement({ tagName: 'BUTTON', isContentEditable: false }), false);
  const fw = readCv('useFeedWindow.ts');
  assert.match(fw, /getAttribute\('data-topic-key'\) === topicKey/u);
  assert.match(readCv('Conversation.tsx'), /hl=\{isHlMatch\(hl, rt\)\}/u);
  assert.match(readCv('Waterfall.tsx'), /model\.steps\.filter\(\(s: ProcessStepItem\) => s\.slow \|\| s\.running\)/u);
  assert.match(readCv('m/mobile-v4.css'), /\.mcomp-bar\s+\.mcfg\s+\.cfg-busy-note\s*\{\s*display:\s*none/u);
  assert.match(readCv('Sidebar.tsx'), /openWorkTabPermanent\(\{ type: 'project', key: p\.key \}\)/u);
  assert.match(readCv('SideMenu.tsx'), /pFlags\.rename \?/u);
  const d4css = readCv('desktop-v4.css');
  assert.doesNotMatch(d4css, /\.a-tp\.dim \.a-tlogo \.a-tbadge:not\(\.none\)[\s\S]{0,60}opacity:\s*0\.72/u);
  assert.doesNotMatch(d4css, /\.cv \.wt-x\s*\{[^}]*opacity:\s*0\.7/u);
  assert.doesNotMatch(d4css, /\.cv \.wt-kbd-hint\.on\s*\{[^}]*font-weight:\s*600/u);

  // 8. 第三轮复核守卫：外部 ?seq= 走 resolveRoomSeqTarget 原始序号映射；JumpRail 走 resolveMarkTops 不回退无 topicKey；清理 m/mobile-v4.css/pageMotion 边角
  assert.match(fw, /resolveRoomSeqTarget\(roomTurns, fetchTopicKey, wantSeq\)/u);
  assert.match(readCv('JumpRail.tsx'), /resolveMarkTops\(marks, nodes\)/u);
  assert.doesNotMatch(readCv('JumpRail.tsx'), /atBySeq\.get\(m\.seq\)/u);
  assert.match(readCv('pageMotion.ts'), /\[contenteditable=""\]/u);
  assert.doesNotMatch(readCv('m/mobile-v4.css'), /\.mdock-row/u);
  assert.doesNotMatch(readCv('m/mobile-v4.css'), /\.cv\.m\.kb-open \.mcomp/u);
});

test('长任务按需加载（v70 steps_fetch）：664 步实时合并、真实序号 1..664、分段展开与旧版/离线优雅退回守卫', async () => {
  const PS = await import('../client/src/cv/processStream.ts');
  const OT = await import('../client/src/cv/opTrack.ts');
  const T0 = 1776000000;

  const mkStep = (i, dur = 1, status = 'done') => ({
    id: `s${i}`,
    kind: i % 2 === 0 ? 'command' : 'read',
    label: `执行命令：第 ${i} 步`,
    started_at: T0 + i * 2,
    ended_at: status === 'running' ? null : T0 + i * 2 + dur,
    status,
  });

  // 1. 截断态（80 / 664）：步骤序号对齐到 585..664
  const synced80 = Array.from({ length: 80 }, (_, idx) => mkStep(585 + idx, idx === 79 ? 0 : 1, idx === 79 ? 'running' : 'done'));
  const truncModel = PS.buildProcessModel({ steps: synced80, totalSteps: 664, live: true, now: T0 + 1400 });
  assert.equal(truncModel.truncated, true);
  assert.equal(truncModel.steps[0].index, 585);
  assert.equal(truncModel.steps[79].index, 664);

  // 2. 按需拉取 664 步后，运行态继续推来 664 完成 + 新增 665/666：无缝合并，1..666 连续且慢步骤统计覆盖全量
  const fetched664 = {
    steps: Array.from({ length: 664 }, (_, idx) => mkStep(idx + 1, idx === 9 || idx === 600 ? 8.5 : 0.8, idx === 663 ? 'running' : 'done')),
    total_steps: 664,
    progress_notes: Array.from({ length: 30 }, (_, idx) => ({ id: `pn-${idx + 1}`, at: T0 + idx * 44, text: `阶段 ${idx + 1}` })),
    complete: true,
  };
  const newerLive = [mkStep(664, 1.2, 'done'), mkStep(665, 9.0, 'done'), mkStep(666, 0, 'running')];
  const merged = PS.mergeFullProcess(fetched664, newerLive, 666, [{ id: 'pn-31', at: T0 + 1330, text: '阶段 31' }]);
  assert.equal(merged.steps.length, 666);
  assert.equal(merged.totalSteps, 666);
  assert.equal(merged.steps[0].id, 's1');
  assert.equal(merged.steps[663].status, 'done');
  assert.equal(merged.steps[665].status, 'running');
  assert.equal(merged.progressNotes.length, 31);

  const fullModel = PS.buildProcessModel({
    steps: merged.steps,
    totalSteps: merged.totalSteps,
    progressNotes: merged.progressNotes,
    live: true,
    now: T0 + 1340,
  });
  assert.equal(fullModel.truncated, false);
  assert.equal(fullModel.shownSteps, 666);
  assert.equal(fullModel.steps[0].index, 1);
  assert.equal(fullModel.steps[665].index, 666);
  assert.equal(fullModel.slowCount, 3, '慢步骤统计覆盖第 10、601、665 步全量');

  // 3. 分段展开：纯工具 666 步按 maxShown=80 分段，避免手机端一次渲染 666 行
  const p1 = PS.slicePlainSteps(fullModel.steps, { expandedEarlier: true, slowOnly: false, maxShown: 80 });
  assert.equal(p1.shown.length, 80);
  assert.equal(p1.earlierCount, 586);
  assert.equal(p1.shown[0].index, 587);
  const pAll = PS.slicePlainSteps(fullModel.steps, { expandedEarlier: true, slowOnly: false, maxShown: 666 });
  assert.equal(pAll.shown.length, 666);
  assert.equal(pAll.earlierCount, 0);
  assert.equal(pAll.shown[0].index, 1);

  // 4. 章节与单章内分段展开
  const c1 = PS.sliceChapters(fullModel.chapters, { live: true, expandedEarlier: true, slowOnly: false, maxShown: 16 });
  assert.equal(c1.shown.length, 16);
  assert.equal(c1.earlierCount, fullModel.chapters.length - 16);
  const bigBucket = PS.sliceChapterSteps(fullModel.steps.slice(0, 200), 80);
  assert.equal(bigBucket.shown.length, 80);
  assert.equal(bigBucket.hidden, 120);

  // 5. opTrack：steps_fetch 不触发常规快照/轮次轮询，且 trackReceipt 原样透传 data
  assert.deepEqual(OT.pullPlan({ kind: 'steps_fetch', topic_key: 't1', payload: { job_id: '1' } }, true), { all: [], follow: [] });
  let clock = 0;
  const rec = await OT.trackReceipt({
    now: () => clock,
    sleep: async (ms) => { clock += ms; },
    status: async () => ({ state: 'done', message: '已加载全部 664 步', data: fetched664 }),
  }, 'op-sf');
  assert.equal(rec.phase, 'done');
  assert.equal(rec.data?.steps.length, 664);

  // 6. 前端接线守卫：chatTurn 传 topicKey/jobId，Waterfall 具备按需拉取、降级文案与 content-visibility
  const ct = readCv('chatTurn.tsx');
  const wf = readCv('Waterfall.tsx');
  assert.match(ct, /<ProcessStream[\s\S]*?topicKey=\{effectiveTopicKey\}[\s\S]*?jobId=\{turn\.job_id\}/u);
  assert.match(wf, /kind: 'steps_fetch'/u);
  assert.match(wf, /canDo\(ops, 'steps_fetch'\)/u);
  assert.match(wf, /当前 Covey 版本暂不支持加载更早步骤/u);
  assert.match(readCv('chat-v4.css'), /content-visibility:\s*auto/u);
});

test('第四轮审查修复守卫：>80 步断层不漂移序号、无 id 步骤去重、叙事总预算、状态机/滚屏锚定/无指标旧轮与 CSS 变量', async () => {
  const PS = await import('../client/src/cv/processStream.ts');
  const T0 = 1776100000;
  const mkStep = (i, withId = true, status = 'done') => ({
    ...(withId ? { id: `s${i}` } : {}),
    kind: i % 2 === 0 ? 'command' : 'read',
    label: `执行命令：步骤 ${i}`,
    started_at: T0 + i * 2,
    ended_at: status === 'running' ? null : T0 + i * 2 + 1,
    status,
  });

  // 1. 运行态在全量 1..664 之后推进超 80 步（synced 仅剩 681..760，totalSteps=760）：识别中间断层，绝不跨断层拼接或漂移第 1 步序号
  const fetched664 = {
    steps: Array.from({ length: 664 }, (_, i) => mkStep(i + 1)),
    total_steps: 664,
    complete: true,
  };
  const syncedTail80 = Array.from({ length: 80 }, (_, i) => mkStep(681 + i, true, i === 79 ? 'running' : 'done'));
  const gapped = PS.mergeFullProcess(fetched664, syncedTail80, 760, undefined);
  assert.equal(gapped.gap, true);
  assert.equal(gapped.staleNewCount, 96);
  assert.equal(gapped.startIndex, 1);
  assert.equal(gapped.steps.length, 664, '不把 681..760 跨断层拼到 664 后面');
  assert.equal(gapped.totalSteps, 760);
  const gapModel = PS.buildProcessModel({
    steps: gapped.steps,
    totalSteps: gapped.totalSteps,
    startIndex: gapped.startIndex,
    live: true,
    now: T0 + 2000,
  });
  assert.equal(gapModel.truncated, true);
  assert.equal(gapModel.steps[0].index, 1, '第 1 步保持序号 1，绝不漂移为 17');
  assert.equal(gapModel.steps[663].index, 664);

  // 2. 缺少可选 StepView.id 的步骤通过 stepMatchKey 稳定去重与就地更新状态，零重复行
  const noIdFetched = {
    steps: Array.from({ length: 10 }, (_, i) => mkStep(i + 1, false, i === 9 ? 'running' : 'done')),
    total_steps: 10,
    complete: true,
  };
  const noIdSynced = [
    mkStep(8, false, 'done'),
    mkStep(9, false, 'done'),
    mkStep(10, false, 'done'),
    mkStep(11, false, 'running'),
  ];
  const mergedNoId = PS.mergeFullProcess(noIdFetched, noIdSynced, 11, undefined);
  assert.equal(mergedNoId.gap, false);
  assert.equal(mergedNoId.steps.length, 11, '缺 id 步骤不产生重复行');
  assert.equal(mergedNoId.steps[9].status, 'done');
  assert.equal(mergedNoId.steps[10].status, 'running');

  // 3. 叙事模式 16 章 × 80 步 = 1,280 步受 NARRATIVE_TOTAL_STEP_BUDGET (160) 约束，不再一次挂载 1,280 行
  const heavySteps = [];
  const heavyNotes = [];
  for (let c = 0; c < 16; c++) {
    const chStart = T0 + c * 200;
    heavyNotes.push({ id: `ch-${c + 1}`, at: chStart, text: `第 ${c + 1} 阶段` });
    for (let s = 0; s < 80; s++) {
      heavySteps.push({
        id: `c${c}-s${s}`,
        kind: 'command',
        label: `执行命令：c${c}-s${s}`,
        started_at: chStart + 1 + s * 2,
        ended_at: chStart + 2 + s * 2,
        status: 'done',
      });
    }
  }
  const heavyModel = PS.buildProcessModel({
    steps: heavySteps,
    totalSteps: heavySteps.length,
    progressNotes: heavyNotes,
    live: false,
  });
  const budgeted = PS.sliceChapters(heavyModel.chapters, {
    live: false,
    expandedEarlier: true,
    slowOnly: false,
    maxShown: 16,
    stepBudget: PS.NARRATIVE_TOTAL_STEP_BUDGET,
  });
  const mountedRows = budgeted.shown.reduce((sum, ch) => sum + Math.min(ch.steps.length, PS.CHAPTER_STEP_PAGE), 0);
  assert.ok(mountedRows <= PS.NARRATIVE_TOTAL_STEP_BUDGET + PS.CHAPTER_STEP_PAGE, `初始挂载受预算控制，实测 ${mountedRows}`);
  assert.ok(budgeted.earlierCount > 0, '超出预算的较早章节保持折起');

  // 4. 源码守卫：加载中禁点、retryable:false 不重发、滚屏锚定与 unfollow、hlTimer 独立、无指标旧轮与外层摘要刷新、sendOp 跟踪去重 op_id、CSS 变量修正
  const wf = readCv('Waterfall.tsx');
  assert.match(wf, /disabled=\{fetchState\.status === 'loading'\}/u);
  assert.match(wf, /const blockedFallback: boolean = fetchState\.status === 'fallback' && !fetchState\.retryable;/u);
  assert.match(wf, /covey:feed-unfollow/u);
  assert.match(wf, /LIVE_CACHE_TTL_MS/u);
  assert.match(wf, /onStepsLoaded\(/u);
  assert.match(readCv('useFeedScroll.ts'), /addEventListener\('covey:feed-unfollow'/u);
  assert.match(readCv('useFeedWindow.ts'), /hlTimer/u);
  const ct = readCv('chatTurn.tsx');
  assert.match(ct, /canLoadOlderSteps/u);
  assert.match(ct, /onStepsLoaded=\{onStepsLoaded\}/u);
  assert.match(ct, /查看执行过程/u);
  assert.match(readCv('sendOp.ts'), /posted\?\.op_id/u);
  const css = readCv('chat-v4.css');
  assert.doesNotMatch(css, /var\(--ac\)/u);
  assert.doesNotMatch(css, /var\(--bg-surface\)/u);
  assert.match(css, /minmax\(56px,\s*max-content\)/u);
  assert.match(css, /minmax\(52px,\s*max-content\)/u);
  assert.match(css, /\.ps-fold-btn\s*\{[^}]*text-align:\s*left/u);
  assert.match(css, /contain-intrinsic-size:\s*auto 44px/u);
});

test('侧栏最近话题不因历史拖拽缓存冻结：自动丢弃 loose 脏桶、新话题排前且按真实 updated_at 降序', async () => {
  const { byRecent } = await import('../client/src/cv/lib.ts');

  // 1. parseTopicOrderMap 自动丢弃历史遗留的 loose 冻结列表，保留各专项顺序
  assert.deepEqual(
    P.parseTopicOrderMap('{"loose":["t1289","t1121","t1177"],"p1":["t2","t1"],"bad":1}'),
    { p1: ['t2', 't1'] },
  );

  // 2. saveTopicOrder 拒绝写入 loose 桶
  P.saveTopicOrder('loose', ['t1289', 't1121']);
  assert.equal(P.getSideOrder().topics.loose, undefined);

  // 3. topicDropMode 禁止最近话题区内拖拽冻结，同时保留拖去置顶、拖进专项与从专项移出
  const canDrop = (pk) => pk === 'p1';
  assert.equal(P.topicDropMode({
    srcKey: 't1', srcZone: 'loose', srcProjectKey: undefined, srcHasProject: false, srcIsChat: false,
    targetKey: 't2', targetZone: 'loose', targetProjectKey: undefined, canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'none');
  assert.equal(P.topicDropMode({
    srcKey: 't1', srcZone: 'loose', srcProjectKey: undefined, srcHasProject: false, srcIsChat: false,
    targetKey: 't9', targetZone: 'pinned', targetProjectKey: undefined, canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'reorder');
  assert.equal(P.topicDropMode({
    srcKey: 't1', srcZone: 'loose', srcProjectKey: undefined, srcHasProject: false, srcIsChat: false,
    targetKey: 't8', targetZone: 'project', targetProjectKey: 'p1', canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'reparent');
  assert.equal(P.topicDropMode({
    srcKey: 't8', srcZone: 'project', srcProjectKey: 'p1', srcHasProject: true, srcIsChat: false,
    targetKey: 't1', targetZone: 'loose', targetProjectKey: undefined, canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
  }), 'reparent');

  // 4. applySavedOrder：默认 newFirst=false（置顶区新项排后），newFirst=true（专项/子话题新项排前不被折叠掩埋）
  const topics = [{ k: 't1325' }, { k: 't1320' }, { k: 't1289' }, { k: 't1177' }];
  assert.deepEqual(
    P.applySavedOrder(topics, (x) => x.k, ['t1289', 't1177'], { newFirst: true }).map((x) => x.k),
    ['t1325', 't1320', 't1289', 't1177'],
  );
  assert.deepEqual(
    P.applySavedOrder(topics, (x) => x.k, ['t1289', 't1177']).map((x) => x.k),
    ['t1289', 't1177', 't1325', 't1320'],
  );

  // 5. 最近话题真实时间戳排序：今天新完成的 T1325/T1320 与今天重活跃的 T1177 均排在 12-04 的 T1289/T1286 前面
  const sample = [
    { key: 'k1286', number: 1286, updated_at: 1796370784 }, // 12-04 15:53
    { key: 'k1289', number: 1289, updated_at: 1796399284 }, // 12-04 23:48
    { key: 'k1177', number: 1177, updated_at: 1796436588 }, // 12-05 10:09
    { key: 'k1320', number: 1320, updated_at: 1796442627 }, // 12-05 11:50
    { key: 'k1325', number: 1325, updated_at: 1796443120 }, // 12-05 11:58
  ];
  assert.deepEqual([...sample].sort(byRecent).map((t) => t.number), [1325, 1320, 1177, 1289, 1286]);

  // 6. Sidebar.tsx 源码守卫：最近话题不再套 sideOrder.topics.loose；不写 saveTopicOrder('loose')；专项热态前置且新话题排前；跨区拖入不冻结未手排专项
  const side = readCv('Sidebar.tsx');
  assert.doesNotMatch(side, /sideOrder\.topics\.loose/u);
  assert.doesNotMatch(side, /saveTopicOrder\('loose'/u);
  assert.match(side, /applySavedOrder\(calmTopics,\s*\(t: SnapshotTopic\) => t\.key,\s*topicOrder,\s*\{\s*newFirst:\s*true\s*\}\)/u);
  assert.match(side, /applySavedOrder\(view\.live,\s*\(x: SideProject\) => x\.p\.key,\s*sideOrder\.projects,\s*\{\s*newFirst:\s*true\s*\}\)/u);
  assert.match(side, /if \(d\.topicOrder\[targetGrp\.p\.key\]\?\.length\)/u);
});

test('侧栏四档话题排序（状态优先 / 最近活动 / 编号倒序 / 编号正序）、在跑防抖、手排清除与源码守卫', () => {
  // 1. parseTopicSort 边界校验
  assert.equal(P.parseTopicSort(null), 'status');
  assert.equal(P.parseTopicSort(''), 'status');
  assert.equal(P.parseTopicSort('unknown'), 'status');
  assert.equal(P.parseTopicSort('status'), 'status');
  assert.equal(P.parseTopicSort('recent'), 'recent');
  assert.equal(P.parseTopicSort('number_desc'), 'number_desc');
  assert.equal(P.parseTopicSort('number_asc'), 'number_asc');
  assert.equal(P.SIDE_TOPIC_SORT_OPTIONS.length, 4);

  // 2. sideTopicTone：qKeys 归 waiting，stoppedKeys 归 stopped，撤下看板的停住项折算 cancelled
  const qKeys = new Set(['k_q']);
  const stoppedKeys = new Set(['k_stop']);
  assert.equal(P.sideTopicTone({ key: 'k_q', state: '做完', unseen: false, tone: 'done', board: '' }, { qKeys, stoppedKeys }), 'waiting');
  assert.equal(P.sideTopicTone({ key: 'k_stop', state: '失败', unseen: false, tone: 'stopped', board: 'stopped' }, { qKeys, stoppedKeys }), 'stopped');
  assert.equal(P.sideTopicTone({ key: 'k_old_stop', state: '失败', unseen: false, tone: 'stopped', board: '' }, { qKeys, stoppedKeys }), 'cancelled');
  assert.equal(P.sideTopicTone({ key: 'k_legacy_stop', state: '失败', unseen: false, tone: 'stopped' }, { qKeys, stoppedKeys }), 'stopped');

  // 3. topicActivityAt：在跑/排队/卡住话题取本轮 started_at 防心跳抖动，缺 running.started_at 时退回首次 started_at 或 0，绝不回落到 updated_at
  assert.equal(
    P.topicActivityAt({ state: '在做', unseen: false, tone: 'running', updated_at: 9000, running: { started_at: 5000, step_label: '', step_kind: 'read', plan_done: 0, plan_total: 0 } }),
    5000,
  );
  assert.equal(
    P.topicActivityAt({ state: '在做', unseen: false, tone: 'running', updated_at: 9000, started_at: 4200, running: null }),
    4200,
  );
  assert.equal(
    P.topicActivityAt({ state: '在做', unseen: false, tone: 'running', updated_at: 9000, running: null }),
    0,
  );
  assert.equal(
    P.topicActivityAt({ state: '在做', unseen: false, tone: 'queued', updated_at: 9100, running: null }),
    0,
  );

  // 4. 四档排序完整核对
  const mk = (key, number, tone, updated_at, extra = {}) => ({
    key,
    number,
    state: tone === 'waiting' ? '等你' : tone === 'running' ? '在做' : tone === 'stopped' ? '失败' : tone === 'done' || tone === 'result' ? '做完' : '空闲',
    unseen: tone === 'result',
    tone,
    updated_at,
    running: null,
    ...extra,
  });
  const list = [
    mk('k_idle', 100, 'idle', 5000),
    mk('k_done_new', 1320, 'done', 9500),
    mk('k_result', 1200, 'result', 6000),
    mk('k_run_early', 1300, 'running', 9999, { running: { started_at: 7000, step_label: '', step_kind: 'read', plan_done: 0, plan_total: 0 } }),
    mk('k_run_late', 1250, 'running', 9800, { running: { started_at: 8000, step_label: '', step_kind: 'read', plan_done: 0, plan_total: 0 } }),
    mk('k_stop', 1100, 'stopped', 4000, { board: 'stopped' }),
    mk('k_wait', 1050, 'waiting', 3000),
    mk('k_nonum', null, 'done', 9600),
    mk('k_dismissed', 1080, 'stopped', 8500, { board: '' }),
  ];
  const ctx = { stoppedKeys: new Set(['k_stop']), qKeys: new Set() };

  // 状态优先：waiting -> stopped -> running（按 started_at 倒序，不受 9999 vs 9800 抖动影响）-> result -> done -> cancelled -> idle
  assert.deepEqual(
    P.sortSideTopics(list, 'status', ctx).map((t) => t.key),
    ['k_wait', 'k_stop', 'k_run_late', 'k_run_early', 'k_result', 'k_nonum', 'k_done_new', 'k_dismissed', 'k_idle'],
  );

  // 最近活动（纯时间倒序，不强制热态置顶，且在跑项按 started_at 稳定）
  assert.deepEqual(
    P.sortSideTopics(list, 'recent', ctx).map((t) => t.key),
    ['k_nonum', 'k_done_new', 'k_dismissed', 'k_run_late', 'k_run_early', 'k_result', 'k_idle', 'k_stop', 'k_wait'],
  );

  // 编号倒序：T 号从大到小，未编号沉底
  assert.deepEqual(
    P.sortSideTopics(list, 'number_desc', ctx).map((t) => t.key),
    ['k_done_new', 'k_run_early', 'k_run_late', 'k_result', 'k_stop', 'k_dismissed', 'k_wait', 'k_idle', 'k_nonum'],
  );

  // 编号正序：T 号从小到大，未编号仍沉底不抢 T100 前面
  assert.deepEqual(
    P.sortSideTopics(list, 'number_asc', ctx).map((t) => t.key),
    ['k_idle', 'k_wait', 'k_dismissed', 'k_stop', 'k_result', 'k_run_late', 'k_run_early', 'k_done_new', 'k_nonum'],
  );

  // 4b. 在跑话题混入缺 running.started_at 项时保持严格弱序传递性（6 种输入排列输出完全一致）
  const rA = mk('ra', 300, 'running', 9000, { running: { started_at: 1000, step_label: '', step_kind: 'read', plan_done: 0, plan_total: 0 } });
  const rB = mk('rb', 200, 'running', 9100, { running: null });
  const rC = mk('rc', 100, 'running', 9200, { running: { started_at: 2000, step_label: '', step_kind: 'read', plan_done: 0, plan_total: 0 } });
  const perms = [
    [rA, rB, rC], [rA, rC, rB], [rB, rA, rC], [rB, rC, rA], [rC, rA, rB], [rC, rB, rA],
  ];
  for (const perm of perms) {
    assert.deepEqual(P.sortSideTopics(perm, 'status', ctx).map((t) => t.key), ['rb', 'rc', 'ra']);
  }

  // 5. 显式非状态排序时禁同专项拖拽重排，跨专项归属/置顶/移出不受影响
  const canDrop = (pk) => pk === 'p1' || pk === 'p2';
  assert.equal(P.topicDropMode({
    srcKey: 't1', srcZone: 'project', srcProjectKey: 'p1', srcHasProject: true, srcIsChat: false,
    targetKey: 't2', targetZone: 'project', targetProjectKey: 'p1', canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
    canReorderProject: false,
  }), 'none');
  assert.equal(P.topicDropMode({
    srcKey: 't1', srcZone: 'project', srcProjectKey: 'p1', srcHasProject: true, srcIsChat: false,
    targetKey: 't3', targetZone: 'project', targetProjectKey: 'p2', canPin: true, canMoveTopic: true, canDropIntoProject: canDrop,
    canReorderProject: false,
  }), 'reparent');

  // 6. 运行时 store：切换排序与清除专项手排顺序
  P.saveTopicSort('number_desc');
  assert.equal(P.getSideTopicSort(), 'number_desc');
  P.saveTopicSort('status');
  assert.equal(P.getSideTopicSort(), 'status');
  P.saveTopicOrder('p1', ['t2', 't1']);
  assert.deepEqual(P.getSideOrder().topics.p1, ['t2', 't1']);
  P.clearTopicOrders();
  assert.deepEqual(P.getSideOrder().topics, {});

  // 7. 源码守卫：筛选条旁排序按钮、浮层菜单、四档项、清除手排与样式均到位
  const side = readCv('Sidebar.tsx');
  assert.match(side, /data-testid="side-sort-btn"/u);
  assert.match(side, /data-testid="side-sort-menu"/u);
  assert.match(side, /data-testid=\{`side-sort-opt-\$\{opt\.key\}`\}/u);
  assert.match(side, /data-testid="side-sort-clear-manual"/u);
  assert.match(side, /holdStill\(300\)/u);
  assert.match(side, /useSideTopicSort\(\)/u);
  assert.match(side, /canReorderProject:/u);
  const css = readCv('desktop-v4.css');
  assert.match(css, /\.cv:not\(\.m\)\s+\.a-side\s+\.qf-sort\b/u);
  assert.match(css, /\.cv\s+\.side-sort-opt\b/u);
});

test('管家与全部分组统一减法规则（活的全露、最近 3 条微退让、绝不折 1 条、+25 无上限展开、范围筛选与移动端同口径，U46）', async () => {
  const G = await import('../client/src/cv/sideGroupTopics.ts');
  const mk = (i, extra = {}) => ({
    key: `loose_${i}`, kind: 'topic', number: 1000 - i, title: `散话题 ${i}`,
    updated_at: 10000 - i, state: '做完', tone: 'done', unseen: false, project_key: null, ...extra,
  });

  // 1. 605 个散话题（2 活 + 603 已完结）：默认露 5 条（2 活 + 3 近期已完结），其余 600 条收进单行「更早的 600 个」
  const many = Array.from({ length: 605 }, (_, i) => mk(i, i < 2 ? { state: '在做', tone: 'running' } : {}));
  const hot2 = new Set(['loose_0', 'loose_1']);
  const overview = G.selectGroupTopics({ ordered: many, hotKeys: hot2, activeKey: '', extraShown: 0 });
  assert.equal(overview.shown.length, 2 + G.GROUP_CALM_DEFAULT);
  assert.equal(overview.hiddenCount, 600);
  assert.equal(overview.isExpanded, false);
  assert.equal(overview.nextStepCount, G.GROUP_EXPAND_STEP);
  assert.equal(overview.nextExtra, G.GROUP_EXPAND_STEP);

  // 2. 19 个活话题：活话题始终全露绝不截断（无 8 条硬上限）+ 最近 3 条已完结
  const hot19 = new Set(many.slice(0, 19).map((t) => t.key));
  const busy = G.selectGroupTopics({ ordered: many, hotKeys: hot19, activeKey: '', extraShown: 0 });
  assert.equal(busy.shown.length, 19 + G.GROUP_CALM_DEFAULT);
  assert.equal(busy.hiddenCount, 605 - 22);

  // 3. 当前打开的旧话题保底外露，不挤占前 3 条近期已完结名额
  const active = G.selectGroupTopics({ ordered: many, hotKeys: hot2, activeKey: 'loose_200', extraShown: 0 });
  assert.equal(active.shown.length, 2 + G.GROUP_CALM_DEFAULT + 1);
  assert.equal(active.shown.at(-1).key, 'loose_200');
  assert.equal(active.hiddenCount, 599);

  // 4. 绝不折 1 条（Orca 规则）：总共 4 条已完结直接全露，不出现「更早的 1 个」；29 条已完结首展 26 条一步展全
  const calm4 = Array.from({ length: 4 }, (_, i) => mk(i));
  const noFold1 = G.selectGroupTopics({ ordered: calm4, hotKeys: new Set(), activeKey: '', extraShown: 0 });
  assert.equal(noFold1.shown.length, 4);
  assert.equal(noFold1.hiddenCount, 0);
  const calm29 = Array.from({ length: 29 }, (_, i) => mk(i));
  const nearStep = G.selectGroupTopics({ ordered: calm29, hotKeys: new Set(), activeKey: '', extraShown: 0 });
  assert.equal(nearStep.hiddenCount, 26);
  assert.equal(nearStep.nextStepCount, 26);
  const afterNear = G.selectGroupTopics({ ordered: calm29, hotKeys: new Set(), activeKey: '', extraShown: nearStep.nextExtra });
  assert.equal(afterNear.shown.length, 29);
  assert.equal(afterNear.hiddenCount, 0);

  // 5. 原地 +25 无上限展开（无 20 条上限）：25 -> 50 -> 75 连续步进并产出展开分割线 key
  const exp1 = G.selectGroupTopics({ ordered: many, hotKeys: hot2, activeKey: '', extraShown: 25 });
  assert.equal(exp1.shown.length, 2 + G.GROUP_CALM_DEFAULT + 25);
  assert.equal(exp1.expandedCount, 25);
  assert.equal(exp1.expandedDividerKey, 'loose_5');
  assert.equal(exp1.hiddenCount, 575);
  assert.equal(exp1.isExpanded, true);
  const exp2 = G.selectGroupTopics({ ordered: many, hotKeys: hot2, activeKey: '', extraShown: exp1.nextExtra });
  assert.equal(exp2.shown.length, 2 + G.GROUP_CALM_DEFAULT + 50);
  assert.equal(exp2.expandedCount, 50);
  assert.equal(exp2.hiddenCount, 550);

  // 5b. 保底 activeKey 恰在第 4 条（calmList[3]）时，展开分割线跳过已露出的 activeKey 且 expandedCount 只计新增条数
  const calm7 = Array.from({ length: 7 }, (_, i) => mk(i));
  const atFourth = G.selectGroupTopics({ ordered: calm7, hotKeys: new Set(), activeKey: 'loose_3', extraShown: 25 });
  assert.equal(atFourth.expandedCount, 3);
  assert.equal(atFourth.expandedDividerKey, 'loose_4');

  // 6. 「只看活跃」模式：隐藏已完结话题并汇报 hiddenCalmCount，当前打开的已完结话题仍保底可见
  const actOnly = G.selectGroupTopics({ ordered: many, hotKeys: hot2, activeKey: 'loose_200', activeOnly: true });
  assert.deepEqual(actOnly.shown.map((t) => t.key), ['loose_0', 'loose_1', 'loose_200']);
  assert.equal(actOnly.hiddenCalmCount, 602);

  // 7. sortHotTopics：等你 > 停住了 > 在做 > 有结果未读，同档按 T 号倒序
  const hotSorted = G.sortHotTopics(
    [mk(1, { tone: 'running', state: '在做' }), mk(2, { tone: 'stopped', state: '失败' }), mk(3, { tone: 'waiting', state: '等你' }), mk(4, { tone: 'result', unseen: true })],
    new Set(['loose_3']),
    new Set(['loose_2']),
  );
  assert.deepEqual(hotSorted.map((t) => t.key), ['loose_3', 'loose_2', 'loose_1', 'loose_4']);

  // 8. 顶栏工作标签支持管家，动态保活池排除 butler 避免和 KEEP_DESKTOP 重挂
  assert.deepEqual(WT.parseWorkRoute('/butler'), { type: 'butler', key: 'butler' });
  assert.equal(WT.tabPath({ type: 'butler', key: 'butler' }), '/butler');
  assert.deepEqual(WT.parseStoredTabs('[{"type":"butler","key":"butler"},{"type":"topic","key":"t1"}]'), [
    { type: 'butler', key: 'butler' },
    { type: 'topic', key: 't1' },
  ]);
  assert.equal(WT.pruneTabs([{ type: 'butler', key: 'butler' }], new Set(), new Set(), undefined, true).length, 1);
  assert.equal(WT.pruneTabs([{ type: 'butler', key: 'butler' }], new Set(), new Set(), undefined, false).length, 0);
  const shell = readCv('Shell.tsx');
  assert.match(shell, /parsed && parsed\.type !== 'board' && parsed\.type !== 'butler' && parsed\.type !== 'activity' \? tabId\(parsed\) : null/u);

  // 9. 关键界面接线：统一分组、去除 /topics?scope=butler 跳转、保留管家页头与新话题草稿、补齐范围筛选与一键折叠
  const side = readCv('Sidebar.tsx');
  assert.doesNotMatch(side, /side-butler-all-link|scope=butler|butlerSide/u);
  assert.match(side, /data-testid="side-scope-btn"/u);
  assert.match(side, /data-testid="side-collapse-all-btn"/u);
  assert.match(side, /data-testid="side-filter-active"/u);
  assert.match(side, /data-testid="side-group-more"/u);
  assert.match(side, /data-testid="side-group-search"/u);
  assert.match(side, /onOpenHistory=\{\(\) => openQuickSwitch\(p\.key\)\}/u);
  assert.match(side, /onOpenHistory=\{\(\) => openQuickSwitch\('butler'\)\}/u);
  assert.match(side, /data-testid="side-group-hide-calm"/u);
  assert.match(readCv('PaneTabBar.tsx'), /isQuickSwitchOpen\(\)/u);
  assert.doesNotMatch(readCv('ButlerPage.tsx'), /data-testid="butler-scope-toggle"/u);
  assert.doesNotMatch(readCv('ButlerPage.tsx'), /launch=\{/u);
  assert.match(readCv('NewTopic.tsx'), /data-testid="new-topic-target"/u);
  assert.doesNotMatch(readCv('NewTopic.tsx'), /<Navigate to="\/butler"/u);
  const projPage = readCv('ProjectsPage.tsx');
  assert.match(projPage, /data-testid="projects-butler-card"/u);
  assert.match(projPage, /data-testid="projects-card-new-btn"/u);
  assert.match(projPage, /data-testid="projects-active-toggle"/u);
  assert.doesNotMatch(projPage, /scope=butler/u);
  assert.match(readCv('ProjectPage.tsx'), /data-testid="project-new-topic-btn"/u);
  assert.match(readCv('TopicsPage.tsx'), /scope === 'butler'\) return <Navigate to="\/butler" replace \/>/u);
});

test('方案 A v2 12 色降饱和轻彩 T 号胶囊在深浅主题均满足 WCAG AA（≥ 4.5:1），静默态不被洗灰', async () => {
  const { default: postcss } = await import('postcss');
  const { TOPIC_COLORS, topicColor } = await import('../client/src/cv/look.gen.ts');

  const tagsCss = readCv('tags.css');
  assert.doesNotMatch(tagsCss, /\.a-tp\.dim[^{]*\.a-tbadge[^{]*\{[^}]*(?:opacity:\s*0\.|background:\s*transparent)/u);
  const desktopCss = readCv('desktop-v4.css');
  assert.doesNotMatch(desktopCss, /\.a-tp\.dim[^{]*\.a-tbadge[^{]*\{[^}]*(?:opacity:\s*0\.|background:\s*transparent)/u);

  const tokensRoot = postcss.parse(readCv('tokens.css'));
  const collectTokens = (selector) => {
    const out = {};
    tokensRoot.walkRules(selector, (rule) => {
      rule.walkDecls((decl) => {
        out[decl.prop] = decl.value.trim();
      });
    });
    return out;
  };
  const darkTk = collectTokens('.cv');
  const lightTk = collectTokens('.cv.light');

  const hex2rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const lum = (rgb) => {
    const ch = (v) => {
      const n = v / 255;
      return n <= 0.03928 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2]);
  };
  const ratio = (a, b) => {
    const [la, lb] = [lum(a), lum(b)];
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  };
  for (let i = 0; i < TOPIC_COLORS.length; i += 1) {
    assert.ok(ratio(hex2rgb(darkTk[`--ui-tid-${i}-fg`]), hex2rgb(darkTk[`--ui-tid-${i}-bg`])) >= 4.5, `深色模式 --ui-tid-${i} 对比度不足 4.5:1`);
    assert.ok(ratio(hex2rgb(lightTk[`--ui-tid-${i}-fg`]), hex2rgb(lightTk[`--ui-tid-${i}-bg`])) >= 4.5, `浅色模式 --ui-tid-${i} 对比度不足 4.5:1`);
  }
  assert.ok(topicColor(1314), '带编号话题应直接按编号产出确定性颜色');
});

test('输入框运行中底栏守卫：停止/排队/发送不收缩折行，桌面与手机左右分栏按优先级省略左侧信息', async () => {
  const { default: postcss } = await import('postcss');
  const declsOf = (file, selector) => {
    const out = {};
    postcss.parse(readCv(file)).walkRules((r) => {
      if (r.parent?.type === 'atrule' && r.parent.name === 'container') return;
      if (r.selector.split(',').map((s) => s.trim()).includes(selector)) {
        r.each((d) => { if (d.type === 'decl') out[d.prop] = d.value.trim(); });
      }
    });
    return out;
  };
  const stopb = declsOf('base-shell.css', '.cv .stopb');
  assert.equal(stopb.flex, 'none', '停止按钮不可被底栏挤窄');
  assert.equal(stopb['white-space'], 'nowrap', '停止按钮文字不可折行');
  assert.equal(declsOf('base-shell.css', '.cv .stopb svg').flex, 'none');
  assert.equal(declsOf('base-shell.css', '.cv .send').flex, 'none');
  assert.equal(declsOf('composer.css', '.cv .composer .bar .cp-left')['min-width'], '0');
  assert.equal(declsOf('composer.css', '.cv .composer .bar .cp-right').flex, 'none');
  assert.equal(declsOf('m/mobile-v4.css', '.cv.m .mcomp .mcomp-bar .cp-right').flex, 'none');
  assert.equal(declsOf('m/mobile-v4.css', '.cv.m .mcomp .mcomp-bar .stopb')['white-space'], 'nowrap');
});

test('已停止话题不被协作事件行锁死为运行中（U3）：运行态判定统一排除 role===event', async () => {
  const { isRunningTurn } = await import('../client/src/cv/lib.ts');
  assert.equal(isRunningTurn({ role: 'event', status: 'running' }), false);
  assert.equal(isRunningTurn({ role: 'agent', status: 'running' }), true);
  assert.equal(isRunningTurn({ role: 'agent', status: 'failed' }), false);

  // opTrack.expectation 的 stop 在仅余 role='event', status='running' 时认定已停下
  const stopExp = K.expectation({ op_id: 'op1', kind: 'stop', topic_key: 't168', payload: {} }, new Set(), '已请 #2 停下');
  assert.ok(stopExp);
  assert.equal(stopExp({
    turns: {
      topic: { key: 't168', state: '已停止' },
      turns: [
        { key: 't168:1', seq: 1, role: 'agent', status: 'failed', job_id: '2', body: '' },
        { key: 't168:collab-c1', seq: 1, role: 'event', status: 'running', job_id: '', body: '正在协助 T166' },
      ],
      question: null,
    },
  }), true);

  // 源码守卫：Conversation / TopicPage / useConvStop / opTrack / reportData / use-turns 均通过 isRunningTurn 判定运行轮次
  for (const file of ['Conversation.tsx', 'TopicPage.tsx', 'useConvStop.ts', 'opTrack.ts', 'reportData.ts']) {
    const src = readCv(file);
    assert.match(src, /\bisRunningTurn\b/u, `${file} 应使用 isRunningTurn 排除 event 行`);
  }
  const useTurnsSrc = readFileSync(new URL('../client/src/hooks/use-turns.ts', import.meta.url), 'utf8');
  assert.match(useTurnsSrc, /\bisRunningTurn\b/u, 'use-turns.ts 应使用 isRunningTurn 排除 event 行');
  assert.doesNotMatch(useTurnsSrc, /t\.status === 'running'/u);
  assert.doesNotMatch(readCv('Conversation.tsx'), /turns\.some\(\(t: TurnView\) => t\.status === 'running'\)/u);
  assert.match(readCv('Conversation.tsx'), /const askMounted: boolean = !!question && \(hold \|\| \(!!data && !isPlaceholderData\)\);/u);
  assert.doesNotMatch(readCv('TopicPage.tsx'), /turns\.some\(\(x: TurnView\) => x\.status === 'running'\)/u);
  assert.doesNotMatch(readCv('useConvStop.ts'), /t\.status === 'running'/u);
  assert.doesNotMatch(readCv('ProjectBriefOne.tsx'), /t\.status === 'running'/u);
  assert.doesNotMatch(readCv('reportData.ts'), /t\.status === 'running'/u);
  assert.match(readCv('ProjectsPage.tsx'), /openQuestionKeys\(snap\)/u);
});

test('窄桌面看板结论带防竖排塌陷（U4）与右栏多池额度样式守卫（U6）', async () => {
  const { default: postcss } = await import('postcss');
  const b4 = readCv('board-v4.css');
  assert.match(b4, /\.nb-band\s*\{[^}]*container-type:\s*inline-size/u);
  assert.match(b4, /\.nb-w\s*\{[^}]*white-space:\s*nowrap/u);
  assert.match(b4, /@container\s*\(max-width:\s*600px\)\s*\{[\s\S]*\.cv \.nb-main\s*\{\s*flex-direction:\s*column/u);
  const railCss = readCv('boardrail.css');
  assert.doesNotMatch(railCss, /minmax\(0,76px\)/u);
  assert.match(railCss, /\.cv \.br-qah\{/u);
  assert.match(readCv('BoardRail.tsx'), /quotaGroups\(s, now\)/u);

  // 右栏额度行防溢出：普通行保持单池 88px 与多池 8px+80px 进度条左沿严格对齐，右列用 minmax(0,auto) + 省略收敛；
  // 用完态（.off）隐藏空进度条改为两列 fit-content + minmax(0,1fr)，避免跨天长恢复时间戳出卡片右边框
  const declsOf = (cssText, selector, inMedia = false) => {
    const out = {};
    postcss.parse(cssText).walkRules((r) => {
      const underMedia = r.parent?.type === 'atrule' && r.parent.name === 'media';
      if (underMedia !== inMedia) return;
      if (r.selector.split(',').map((s) => s.trim()).includes(selector)) {
        r.each((d) => { if (d.type === 'decl') out[d.prop] = d.value.trim(); });
      }
    });
    return out;
  };
  const brQ = declsOf(railCss, '.cv .br-q');
  const brQgQ = declsOf(railCss, '.cv .br-qg .br-q');
  const brQOff = declsOf(railCss, '.cv .br-q.off');
  const brQgQOff = declsOf(railCss, '.cv .br-qg .br-q.off');
  const brQOffBar = declsOf(railCss, '.cv .br-q.off .br-qb');
  const brQn = declsOf(railCss, '.cv .br-qn');
  const brQr = declsOf(railCss, '.cv .br-qr');
  assert.equal(brQ['grid-template-columns'], '88px minmax(44px,1fr) minmax(0,auto)');
  assert.equal(brQgQ['padding-left'], '8px');
  assert.equal(brQgQ['grid-template-columns'], '80px minmax(44px,1fr) minmax(0,auto)');
  assert.equal(brQOff['grid-template-columns'], 'fit-content(88px) minmax(0,1fr)');
  assert.equal(brQgQOff['grid-template-columns'], 'fit-content(80px) minmax(0,1fr)');
  assert.equal(brQOffBar.display, 'none');
  assert.equal(brQn['min-width'], '0');
  assert.equal(brQr['min-width'], '0');
  assert.equal(brQr.overflow, 'hidden');
  assert.equal(brQr['text-overflow'], 'ellipsis');
  assert.equal(brQr['text-align'], 'right');

  // 设置页额度来源旁「运维台」外链改为 inline-flex，防止 SVG block 默认样式把外链图标挤换行
  const quotaCss = readCv('quota.css');
  const mqLink = declsOf(quotaCss, '.cv .mq-link');
  assert.equal(mqLink.display, 'inline-flex');
  assert.equal(mqLink['align-items'], 'center');
  assert.equal(declsOf(quotaCss, '.cv .mq-link svg').flex, 'none');
});

test('桌面侧栏只看活跃与分组计数纳入有待答或运行中的专项负责人（U7）', async () => {
  const SG = await import('../client/src/cv/sideGroupTopics.ts');
  const mk = (key, extra = {}) => ({
    key, kind: 'topic', number: 1, title: key, updated_at: 1000, state: '做完', tone: 'done', unseen: false, project_key: 'p1', ...extra,
  });
  const leadWait = mk('lead-p1', { kind: 'lead', number: 0, state: '等你', tone: 'waiting' });
  const leadWaitByQ = mk('lead-p2', { kind: 'lead', number: 0, state: '空闲', tone: 'idle' });
  const leadRun = mk('lead-p3', { kind: 'lead', number: 0, state: '在做', tone: 'running' });
  const leadIdle = mk('lead-p4', { kind: 'lead', number: 0, state: '空闲', tone: 'idle' });
  const qKeys = new Set(['lead-p2']);

  assert.deepEqual(SG.leadActivity(leadWait, qKeys), { waiting: true, running: true, live: true });
  assert.deepEqual(SG.leadActivity(leadWaitByQ, qKeys), { waiting: true, running: true, live: true });
  assert.deepEqual(SG.leadActivity(leadRun, qKeys), { waiting: false, running: true, live: true });
  assert.deepEqual(SG.leadActivity(leadIdle, qKeys), { waiting: false, running: false, live: false });

  // 专项下无活跃子话题，仅负责人有待答问题：分组 waiting 必须计 1、leadLive 为真
  const c1 = SG.projectGroupCounts([mk('t1')], leadWait, new Set(), qKeys);
  assert.deepEqual(c1, { waiting: 1, stopped: 0, stuck: 0, running: 1, leadWaiting: true, leadRunning: true, leadLive: true });
  // 负责人运行中 + 子话题在跑：running 合并计 2；普通卡住话题独立计 stuck，不混入 running
  const c2 = SG.projectGroupCounts(
    [mk('t2', { state: '在做', tone: 'running' }), mk('t3', { state: '可能卡住', tone: 'stuck' })],
    leadRun,
    new Set(),
    qKeys,
  );
  assert.deepEqual(c2, { waiting: 0, stopped: 0, stuck: 1, running: 2, leadWaiting: false, leadRunning: true, leadLive: true });

  // 「只看活跃 N」在全量与单专项作用域均计入有待答/运行中的负责人
  const projects = [
    { key: 'p1', topicLive: 0, leadLive: true },
    { key: 'p2', topicLive: 3, leadLive: false },
    { key: 'p3', topicLive: 1, leadLive: true },
  ];
  assert.equal(SG.countScopeLive({ scope: 'all', looseLive: 0, allTopicLive: 4, projects }), 6);
  assert.equal(SG.countScopeLive({ scope: 'p1', looseLive: 0, allTopicLive: 4, projects }), 1);
  assert.equal(SG.countScopeLive({ scope: 'p2', looseLive: 0, allTopicLive: 4, projects }), 3);
  assert.equal(SG.countScopeLive({ scope: 'butler', looseLive: 2, allTopicLive: 4, projects }), 2);

  // Sidebar.tsx 源码守卫：qKeys 统一经 openQuestionKeys 只算 open，分组计数/只看活跃/搜索过滤均接上 leadLive
  const side = readCv('Sidebar.tsx');
  assert.match(side, /openQuestionKeys\(data\)/u);
  assert.match(side, /projectGroupCounts\(own, lead, stoppedKeys, qKeys(?:,\s*snapLive)?\)/u);
  assert.match(side, /countScopeLive\(\{/u);
  assert.match(side, /x\.topics\.some\(hot\) \|\| x\.leadLive/u);
});

test('processStream 空值保护：缺 label、detail 或 progressNotes[].text 时不抛错', async () => {
  const PS = await import('../client/src/cv/processStream.ts');
  assert.equal(PS.plainStepText(undefined), '');
  assert.equal(PS.plainStepText(null), '');
  assert.equal(PS.plainStepText('读取文件：COVEY\\_CORE &amp; test'), '读取文件：COVEY_CORE & test');
  const badStep = { id: '', kind: 'command', label: undefined, detail: null, started_at: 100, ended_at: 101, status: 'done' };
  assert.deepEqual(PS.stepParts(badStep), { name: '', tag: '', verb: '', more: '' });
  assert.equal(PS.stepMatchKey(badStep), 'fp:command|100|');
  const model = PS.buildProcessModel({
    steps: [badStep, null],
    progressNotes: [{ id: 'n1', at: 100, text: undefined }, { id: 'n2', at: 101, text: '继续排查' }],
    live: false,
    now: 120,
  });
  assert.equal(model.shownSteps, 1);
  assert.equal(model.chapters.length, 1);
  assert.equal(model.chapters[0].text, '继续排查');
});

test('看板等你卡长选项按钮折行、专项记忆页只读隐藏计数与防位移、设置页模型名人类可读格式化', async () => {
  const { default: postcss } = await import('postcss');
  const MC = await import('../client/src/cv/memoryCenter.ts');
  const MN = await import('../client/src/cv/modelName.ts');
  const SS = await import('../client/src/cv/settingsSearch.ts');
  const { engineText } = await import('../client/src/cv/lib.ts');

  const declsOf = (cssText, selector, inMedia = false) => {
    const out = {};
    postcss.parse(cssText).walkRules((r) => {
      const underMedia = r.parent?.type === 'atrule' && r.parent.name === 'media';
      if (underMedia !== inMedia) return;
      if (r.selector.split(',').map((s) => s.trim()).includes(selector)) {
        r.each((d) => { if (d.type === 'decl') out[d.prop] = d.value.trim(); });
      }
    });
    return out;
  };

  // 1. 窄桌面（1024 px）与手机（390 px）看板等你卡快速选项按钮：支持多行折行、左对齐且零横向溢出
  const b4 = readCv('board-v4.css');
  const optsBox = declsOf(b4, '.cv .nb-opts');
  const optsBtn = declsOf(b4, '.cv .nb-opts .btn');
  assert.equal(optsBox['min-width'], '0');
  assert.equal(optsBox['max-width'], '100%');
  assert.equal(optsBtn['max-width'], '100%');
  assert.equal(optsBtn.height, 'auto');
  assert.equal(optsBtn['white-space'], 'normal');
  assert.equal(optsBtn['text-align'], 'left');
  assert.equal(optsBtn['overflow-wrap'], 'anywhere');
  assert.equal(optsBtn.flex, '0 1 auto');
  const mobileCss = readCv('m/mobile-v4.css');
  const mOptsBtn = declsOf(mobileCss, '.cv.m .nb-opts .btn');
  assert.equal(mOptsBtn['white-space'], 'normal');
  assert.equal(mOptsBtn['max-width'], '100%');
  assert.equal(mOptsBtn['min-height'], 'var(--hit)');

  // 2. 专项记忆页：只读态隐藏字数计数、仅编辑态或未保存修改显示；首帧未收齐专项键前保持骨架态防止加载位移
  assert.equal(MC.projectMemoryLoading({
    revs: { 'memory:global': 'r1', 'memory:p:demo01': 'r2' },
    projectKey: 'demo01',
    loaded: { 'memory:global': { entries: [{}] } },
    fetching: true,
    mineCount: 0,
    reviewCount: 0,
  }), true, '仅全局键已缓存而专项键未到时，必须继续保持加载骨架态');
  assert.equal(MC.projectMemoryLoading({
    revs: { 'memory:global': 'r1', 'memory:p:demo01': 'r2' },
    projectKey: 'demo01',
    loaded: { 'memory:global': { entries: [] }, 'memory:p:demo01': { entries: [] } },
    fetching: true,
    mineCount: 1,
    reviewCount: 0,
  }), false, '核心键已齐且有内容时可立即渲染');
  assert.equal(MC.projectMemoryLoading({
    revs: { 'memory:global': 'r1' },
    projectKey: 'empty01',
    loaded: { 'memory:global': { entries: [] } },
    fetching: false,
    mineCount: 0,
    reviewCount: 0,
  }), false, '请求全部结束后不卡在骨架态');

  const mcvCss = readCv('memorycanvas.css');
  assert.equal(declsOf(mcvCss, '.cv .mcv-count').display, 'none');
  assert.equal(declsOf(mcvCss, '.cv .ProseMirror-focused .mcv-item.cur .mcv-count.show').display, 'inline');
  assert.equal(declsOf(mcvCss, '.cv .mcv-item.is-dirty .mcv-count.show').display, 'inline');
  assert.equal(declsOf(mcvCss, '.cv .mcv-foot')['min-height'], '28px');
  assert.equal(declsOf(mcvCss, '.cv .mcv-foot', true)['min-height'], '42px');
  assert.equal(declsOf(readCv('memorycenter.css'), '.cv .pm-scroll')['scrollbar-gutter'], 'stable');
  assert.match(readCv('canvasItem.ts'), /body\.append\(this\.contentDOM, this\.tags, this\.count\)/u);
  assert.match(readCv('canvasKeys.ts'), /if \(dirty && V\.chars\(V\.clean\(it\.text\)\) > bus\.limit\) cls\.push\('is-over'\)/u);
  const pmSrc = readCv('ProjectMemory.tsx');
  assert.match(pmSrc, /projectMemoryLoading\(/u);
  assert.match(pmSrc, /className="mc-skel"/u);
  assert.match(pmSrc, /<Body key=\{p\.key\} p=\{p\} index=\{index\} \/>/u);

  // 3. 模型展示名统一格式化：覆盖管家和负责人、辅助模型等全部展示位，底层配置键值保持不变
  for (const [raw, want] of [
    ['gemini-4-neon 261118', 'Gemini 4 Neon'],
    ['flux/gemini-4-neon-261118', 'Gemini 4 Neon'],
    ['team-plan:86:gemini-4-neon-261118', 'Gemini 4 Neon'],
    ['gemini-4-neon', 'Gemini 4 Neon'],
    ['Gemini 4 Neon 261118', 'Gemini 4 Neon'],
    ['gemini-4-neon-2026-11-18', 'Gemini 4 Neon'],
    ['claude-opus-5-5', 'Opus 5.5'],
    ['router/claude-opus-5-5', 'Opus 5.5'],
    ['claude-opus-4-7[1m]', 'Opus 4.7'],
    ['acme/gpt-6-astra', 'GPT-6 Astra'],
    ['gpt-6-astra_reasoning_xhigh', 'GPT-6 Astra'],
    ['gpt56_sol_reasoning_max', 'GPT-5.6 Sol'],
    ['ali-deepseek-v4.1-flash', 'DeepSeek V4.1 Flash'],
    ['系统默认：gemini-4-neon 261118', '系统默认：Gemini 4 Neon'],
    ['跟上次一样: gemini-4-neon 261118', '跟上次一样: Gemini 4 Neon'],
    ['Gemini 4 Neon', 'Gemini 4 Neon'],
    ['Opus 5.5', 'Opus 5.5'],
    ['V4', 'V4'],
    ['默认', '默认'],
    ['未选', '未选'],
    ['自动（跟随管家）', '自动（跟随管家）'],
  ]) {
    assert.equal(MN.formatModelName(raw), want, raw);
  }
  assert.equal(
    MN.formatModelSentence('现在：Antigravity · gemini-4-neon 261118 · xhigh。'),
    '现在：Antigravity · Gemini 4 Neon · xhigh。',
  );
  assert.equal(
    MN.formatModelSentence('现在：跟随管家，Codex · gpt-6-astra · ultra。'),
    '现在：跟随管家，Codex · GPT-6 Astra · ultra。',
  );
  assert.equal(
    MN.formatModelSentence('现在：轻的判断用 Codex · gpt-6-luna，整理用 Codex · gpt-6-astra。'),
    '现在：轻的判断用 Codex · GPT-6 Luna，整理用 Codex · GPT-6 Astra。',
  );
  assert.equal(MN.formatModelName('gpt-6-astra_reasoning_ultra'), 'GPT-6 Astra');
  assert.equal(MN.formatModelName('gpt-6-astra_reasoning_ultracode'), 'GPT-6 Astra');

  // formatModelRow：保留 current 与 option.value 底层键值，单版本去日期、重名多版本按日期或原始差异消歧不塌缩
  const mainRow = MN.formatModelRow({
    key: 'model',
    kind: 'bridge_main_model',
    label: '模型',
    current: 'flux/gemini-4-neon-261118',
    text: 'gemini-4-neon 261118',
    editable: true,
    options: [
      { value: 'flux/gemini-4-neon-261118', text: 'gemini-4-neon 261118' },
      { value: 'claude-opus-5-5', text: 'claude-opus-5-5' },
    ],
  });
  assert.equal(mainRow.current, 'flux/gemini-4-neon-261118');
  assert.equal(mainRow.text, 'Gemini 4 Neon');
  assert.deepEqual(mainRow.options, [
    { value: 'flux/gemini-4-neon-261118', text: 'Gemini 4 Neon' },
    { value: 'claude-opus-5-5', text: 'Opus 5.5' },
  ]);

  const dupRow = MN.formatModelRow({
    key: 'a_model',
    kind: 'bridge_main_assist_model',
    label: '模型',
    current: 'flux/gemini-4-neon-261118',
    text: 'gemini-4-neon 261118',
    editable: true,
    options: [
      { value: 'flux/gemini-4-neon-261118', text: 'gemini-4-neon 261118' },
      { value: 'flux/gemini-4-neon-261201', text: 'gemini-4-neon 261201' },
    ],
  });
  assert.equal(dupRow.current, 'flux/gemini-4-neon-261118');
  assert.equal(dupRow.text, 'Gemini 4 Neon (261118)');
  assert.deepEqual(dupRow.options.map((o) => [o.value, o.text]), [
    ['flux/gemini-4-neon-261118', 'Gemini 4 Neon (261118)'],
    ['flux/gemini-4-neon-261201', 'Gemini 4 Neon (261201)'],
  ]);

  // 非日期差异（如带 [1m] 上下文窗口）与日期后带 [1m] 的重名消歧
  const ctxDup = MN.formatModelOptions([
    { value: 'claude-opus-4-7', text: 'claude-opus-4-7' },
    { value: 'claude-opus-4-7[1m]', text: 'claude-opus-4-7[1m]' },
  ]);
  assert.deepEqual(ctxDup.map((o) => o.text), ['claude-opus-4-7', 'claude-opus-4-7[1m]']);
  const dateCtxDup = MN.formatModelOptions([
    { value: 'claude-opus-4-7-20260401[1m]', text: 'claude-opus-4-7-20260401[1m]' },
    { value: 'claude-opus-4-7-20260501[1m]', text: 'claude-opus-4-7-20260501[1m]' },
  ]);
  assert.deepEqual(dateCtxDup.map((o) => o.text), ['Opus 4.7 (20260401)', 'Opus 4.7 (20260501)']);

  // 只读模型行源码守卫：RowView 与 SelectControl 的只读分支均输出 displayRow.text
  const partsSrc = readCv('settings/parts.tsx');
  assert.match(partsSrc, /<span className="st-val" title=\{`\$\{displayRow\.text\}（网页上只读/u);
  assert.match(partsSrc, /<span className="st-one" title=\{`\$\{displayRow\.text\}（网页上只读/u);

  assert.equal(engineText({ harness: 'agy', harness_title: 'Antigravity', model: 'flux/gemini-4-neon-261118' }), 'Antigravity · Gemini 4 Neon');
  const namedAssist = SS.searchGroups({
    tabs: [{ key: 'config', label: '模型' }],
    feishu: '',
    config: {
      summary: '', locked: '', more_note: '', more: [],
      topic: { title: '新话题', rows: [{ key: 't_model', kind: 'k1', label: '模型', current: 'gemini-4-neon', text: 'Gemini 4 Neon', options: [], editable: true }] },
      main: { title: '管家和负责人', on: true, rows: [{ key: 'model', kind: 'k2', label: '模型', current: 'flux/gemini-4-neon-261118', text: 'gemini-4-neon 261118', options: [], editable: true }] },
      assist: { title: '辅助模型', rows: [{ key: 'a_model', kind: 'k3', label: '模型', current: 'flux/gemini-4-neon-261118', text: 'gemini-4-neon 261118', options: [], editable: true }] },
    },
  }, [{ key: 'config', label: '模型' }]);
  assert.deepEqual(SS.filterGroups(namedAssist, 'Gemini 4 Neon').map((g) => g.id), ['config:topic', 'config:main', 'config:assist']);
  const autoAssist = SS.searchGroups({
    tabs: [{ key: 'config', label: '模型' }],
    feishu: '',
    config: {
      summary: '', locked: '', more_note: '', more: [],
      topic: { title: '新话题', rows: [] },
      assist: { title: '辅助模型', words: '现在：Antigravity · gemini-4-neon 261118 · xhigh。', rows: [{ key: 'assist', kind: 'k3', label: 'Harness', current: 'auto', text: '自动（跟随管家）', options: [], editable: true }] },
    },
  }, [{ key: 'config', label: '模型' }]);
  assert.deepEqual(SS.filterGroups(autoAssist, '辅助模型 Gemini 4 Neon').map((g) => g.id), ['config:assist']);
});

test('侧栏专项拖拽调序：紧邻去死区、展开组体接落点、分屏 copyMove 兼容、原生链接防劫持与桌面层指示线守卫', () => {
  // 1. resolveProjectDropEdge：同项返回 null；紧邻项消去无操作死区；跨项按标题行中线划分（展开子话题区归 after）
  assert.equal(typeof P.resolveProjectDropEdge, 'function', 'sidePrefs.ts 须导出 resolveProjectDropEdge');
  const keys = ['p1', 'p2', 'p3', 'p4'];
  const hdr = { top: 200, height: 32 };
  assert.equal(P.resolveProjectDropEdge(keys, 'p2', 'p2', 210, hdr), null);
  // 紧邻后一项（p1 -> p2）：无论落标题上半、下半还是展开子话题区，均直接落到 after
  assert.equal(P.resolveProjectDropEdge(keys, 'p1', 'p2', 204, hdr), 'after');
  assert.equal(P.resolveProjectDropEdge(keys, 'p1', 'p2', 228, hdr), 'after');
  assert.equal(P.resolveProjectDropEdge(keys, 'p1', 'p2', 360, hdr), 'after');
  // 紧邻前一项（p3 -> p2）：无论落展开子话题区还是标题下半，均直接落到 before
  assert.equal(P.resolveProjectDropEdge(keys, 'p3', 'p2', 360, hdr), 'before');
  assert.equal(P.resolveProjectDropEdge(keys, 'p3', 'p2', 228, hdr), 'before');
  assert.equal(P.resolveProjectDropEdge(keys, 'p3', 'p2', 204, hdr), 'before');
  // 非紧邻跨项（p1 -> p3 / p4 -> p1）：标题上半 before、下半与展开体 after
  assert.equal(P.resolveProjectDropEdge(keys, 'p1', 'p3', 206, hdr), 'before');
  assert.equal(P.resolveProjectDropEdge(keys, 'p1', 'p3', 224, hdr), 'after');
  assert.equal(P.resolveProjectDropEdge(keys, 'p1', 'p3', 340, hdr), 'after');
  assert.equal(P.resolveProjectDropEdge(keys, 'p4', 'p1', 206, hdr), 'before');
  assert.equal(P.resolveProjectDropEdge(keys, 'p4', 'p1', 224, hdr), 'after');
  // 只看活跃子集（隐藏 p2 后 visible=['p1', 'p3']）：p1 拖到 p3 上半同样判为 after，且底层 live 保留 p2
  assert.equal(P.resolveProjectDropEdge(['p1', 'p3'], 'p1', 'p3', 204, hdr), 'after');
  assert.deepEqual(P.reorderKeys(['p1', 'p2', 'p3'], 'p1', 'p3', 'after'), ['p2', 'p3', 'p1']);

  // 2. Sidebar.tsx 与 RoleAvatar.tsx 接线守卫
  const side = readCv('Sidebar.tsx');
  assert.doesNotMatch(side, /effectAllowed\s*=\s*'move'/u, '侧栏拖拽源不得锁死 effectAllowed=move，须用 copyMove 兼容分屏舞台 copy 停靠');
  assert.match(side, /effectAllowed\s*=\s*'copyMove'/u, '侧栏专项与话题拖拽源须声明 effectAllowed=copyMove');
  assert.match(side, /draggable=\{canDragProj \? false : undefined\}/u, '可拖拽专项行内 Link 须禁原生链接拖拽，非拖拽态保留分屏拖拽');
  assert.match(side, /draggable=\{canDrag \? false : undefined\}/u, '可拖拽话题行内 Link 须禁原生链接拖拽');
  assert.match(side, /className=\{`a-grp\$\{show \? ' open' : ''\}\$\{projDragCls\}`\}\s+data-project-key=\{p\.key\}\s+onDragEnter=\{onProjectDragOver\}\s+onDragOver=\{onProjectDragOver\}/u, '专项整组 .a-grp 须同时承接 dragEnter 与 dragOver，首帧即亮线且覆盖展开子话题区');
  assert.match(side, /resolveProjectEdge\(/u, '专项拖拽须走 resolveProjectEdge 计算落点');
  assert.match(side, /onDragLeave=\{onAsideDragLeave\}/u, '侧栏外层须在离开时清理残留拖拽悬停态');
  assert.match(side, /const onAsideDragOver\b[\s\S]{0,260}hold\.bind\.onDragOver\(\)[\s\S]{0,260}!e\.defaultPrevented/u, '侧栏外层 onDragOver 须保留 useHeld 续期并在非落点区清零残留指示线');
  assert.match(side, /const onAsideDragEnd\b[\s\S]{0,160}dragActions\.end\(\)/u, 'onAsideDragEnd 须兜底清理 dragSnap 防止半透明残留');
  assert.match(side, /dropOnProject:[\s\S]{0,220}holdStill\(/u, '专项落位重排须调用 holdStill 避免子话题与组头错拍滑动');

  assert.match(side, /if \(!dragEnabled\)\s*\{\s*dragActions\.end\(\);/u, '侧栏收起或禁拖时须立刻清空 dragSnap，避免 1024 分屏自动收起卸载源节点导致残留');
  assert.match(side, /window\.addEventListener\('dragend',\s*clearStaleDrag\)/u, '侧栏须在全局兜底清理脱离文档树后的残留拖拽态');

  const avatarSrc = readCv('RoleAvatar.tsx');
  assert.match(avatarSrc, /className="a-avatar"[\s\S]{0,180}draggable=\{false\}/u, '侧栏头像 img 须禁原生图片拖拽');

  // 3. desktop-v4.css（@layer desktop）拖拽指示线与归入框守卫
  const desktopCss = readCv('desktop-v4.css');
  assert.match(desktopCss, /\.cv:not\(\.m\)\s+\.a-side\s+\.a-grp\.drag-before::before,\s*\.cv:not\(\.m\)\s+\.a-side\s+\.a-grp\.drag-after::after,\s*\.cv:not\(\.m\)\s+\.a-side\s+\.a-tpw\.drag-before::before,\s*\.cv:not\(\.m\)\s+\.a-side\s+\.a-tpw\.drag-after::after\s*\{[^}]*background:\s*var\(--ui-brand\)/u);
  assert.match(desktopCss, /\.cv:not\(\.m\)\s+\.a-side\s+\.a-grp\.drag-into\s*>\s*\.a-grph\s*\{[^}]*box-shadow:\s*inset 0 0 0 1\.5px var\(--ui-brand\)/u);
  assert.match(desktopCss, /\.cv:not\(\.m\)\s+\.a-side\s+\.a-grph:not\(\.a-proj-editing\)\s*\{[^}]*user-select:\s*none/u);
});

test('数据约定 v88（artifact_fetch）：产物只留合法编号、发件形状严格、回执结果只留认得的四种、回执后不刷新列表', async () => {
  const { artifactsOf, ARTIFACT_TEXT_MAX_BYTES } = await import('../shared/api.interface.ts');
  const { artifactFetchResultOf } = await import('../server/modules/workbench/workbench.shapes.ts');
  const { artifactFetchShape } = await import('../server/modules/workbench/workbench.outbox-check.ts');
  const key = 'ab'.repeat(12);

  // 1. 产物列表：合法 key 留下，不合法的丢掉；本机路径字段一律不认
  assert.deepEqual(artifactsOf([{ name: 'a.md', key, size: 12, path: '/abs/a.md' }, { name: 'b.md', key: '../b' }]), [
    { name: 'a.md', key, size: 12 },
    { name: 'b.md' },
  ]);

  // 2. 发件形状：key 和 name 二选一、mode 默认 preview、多余字段和 project_key 拒收
  assert.deepEqual(artifactFetchShape({ job_id: 7, key }, 't9', ''), { job_id: '7', key, mode: 'preview' });
  assert.deepEqual(artifactFetchShape({ job_id: '7', name: 'run.log', mode: 'tail' }, 't9', ''), { job_id: '7', name: 'run.log', mode: 'tail' });
  for (const [payload, topicKey, projectKey] of [
    [{ job_id: '7' }, 't9', ''],
    [{ job_id: '7', key, name: 'a.md' }, 't9', ''],
    [{ job_id: '7', key: '/etc/passwd' }, 't9', ''],
    [{ job_id: '7', key, mode: 'exec' }, 't9', ''],
    [{ job_id: '7', key, path: '/etc/passwd' }, 't9', ''],
    [{ job_id: 'x', key }, 't9', ''],
    [{ job_id: '7', key }, '', ''],
    [{ job_id: '7', key }, 't9', 'p1'],
    [{ job_id: '7', name: 'n'.repeat(201) }, 't9', ''],
  ]) {
    assert.ok('error' in artifactFetchShape(payload, topicKey, projectKey), JSON.stringify(payload));
  }

  // 3. 回执结果：四种各留各的字段，多余字段丢掉，编号不对、文本超限、形状不对当没有
  const base = { key, name: 'run.log', ext: '.log', size: 600000 };
  assert.deepEqual(
    artifactFetchResultOf({ ...base, kind: 'text', text: '末尾\n', encoding: 'utf-8', truncated: true, slice: 'tail', shown_bytes: 7, path: '/abs' }),
    { ...base, kind: 'text', text: '末尾\n', encoding: 'utf-8', truncated: true, slice: 'tail', shown_bytes: 7 },
  );
  assert.equal(artifactFetchResultOf({ ...base, kind: 'text', text: 'x'.repeat(ARTIFACT_TEXT_MAX_BYTES + 1), slice: 'head' }), undefined);
  assert.equal(artifactFetchResultOf({ ...base, kind: 'text', text: 'x', slice: 'middle' }), undefined);
  assert.deepEqual(artifactFetchResultOf({ ...base, kind: 'image', image_id: 'c'.repeat(32), w: 4, h: 3, mime: 'image/png' }),
    { ...base, kind: 'image', image_id: 'c'.repeat(32), w: 4, h: 3, mime: 'image/png' });
  assert.equal(artifactFetchResultOf({ ...base, kind: 'image', image_id: '../x' }), undefined);
  assert.deepEqual(artifactFetchResultOf({ ...base, kind: 'file', file_id: 'd'.repeat(24), mime: 'text/plain' }),
    { ...base, kind: 'file', file_id: 'd'.repeat(24), mime: 'text/plain' });
  assert.equal(artifactFetchResultOf({ ...base, kind: 'file', file_id: 'nope' }), undefined);
  assert.equal(artifactFetchResultOf({ ...base, kind: 'fallback', reason: 'weird', message: '设备不在线' }).reason, 'unreadable');
  assert.equal(artifactFetchResultOf({ ...base, kind: 'html', text: '<script>' }), undefined);
  assert.equal(artifactFetchResultOf({ ...base, key: 'bad', kind: 'fallback', reason: 'too_large', message: '太大' }).key, '');

  // 4. opTrack：只读拉取不触发常规快照、轮次轮询
  assert.deepEqual(K.pullPlan({ kind: 'artifact_fetch', topic_key: 't1', payload: { job_id: '1', key } }, true), { all: [], follow: [] });
});

test('数据约定 v93（im_assist）：发件不带话题和专项、形状严格、字数按码点数、整体限 64 KiB，回执结果只留认得的字段', async () => {
  const API = await import('../shared/api.interface.ts');
  const { imAssistShape, checkOutbox } = await import('../server/modules/workbench/workbench.outbox-check.ts');
  const { imAssistResultOf } = await import('../server/modules/workbench/workbench.shapes.ts');
  const { ON_DEMAND_KINDS, OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  assert.ok(API.OUTBOX_KINDS.includes('im_assist'));
  assert.ok(ON_DEMAND_KINDS.includes('im_assist'), '按需回包：不进话题的最近发件，_data 十分钟后清');
  const msg = (over = {}) => ({ sender: '林屿', text: '周三能上线吗？', ...over });
  const shape = (payload, topicKey = '', projectKey = '') => imAssistShape(payload, topicKey, projectKey);
  const bad = (payload, topicKey = '', projectKey = '') => 'error' in shape(payload, topicKey, projectKey);

  // 1. 通过：文字去首尾空白，可选字段原样带上，空的可选文字当没带
  assert.deepEqual(
    shape({
      mode: 'summary',
      messages: [msg({ sender: ' 林屿 ', text: ' 周三能上线吗？\n', at: 1765400000.5, msg_id: ' m1 ', is_self: false }), msg({ sender: '我', text: '可以', is_self: true })],
      chat_title: ' 发布群 ',
      chat_kind: 'group',
    }),
    {
      mode: 'summary',
      messages: [{ sender: '林屿', text: '周三能上线吗？', at: 1765400000.5, msg_id: 'm1', is_self: false }, { sender: '我', text: '可以', is_self: true }],
      chat_title: '发布群',
      chat_kind: 'group',
    },
  );
  assert.deepEqual(
    shape({ mode: 'draft', messages: [msg({ msg_id: 'm1', at: 0 })], reply_to_msg_id: ' m1 ', intent: ' 委婉推到下周三 ', chat_kind: 'dm' }),
    { mode: 'draft', messages: [{ sender: '林屿', text: '周三能上线吗？', at: 0, msg_id: 'm1' }], chat_kind: 'dm', reply_to_msg_id: 'm1', intent: '委婉推到下周三' },
  );
  assert.deepEqual(shape({ mode: 'draft', messages: [msg()], chat_title: '  ', intent: '' }), { mode: 'draft', messages: [{ sender: '林屿', text: '周三能上线吗？' }] });
  assert.equal(shape({ mode: 'summary', messages: Array.from({ length: API.IM_ASSIST_MESSAGES_MAX }, (_, i) => msg({ text: `第${i}条` })) }).messages.length, 200);

  // 2. 字数按码点数（emoji 算一个字）：正好到上限的收，多一个不收
  const emoji = (n) => '😀'.repeat(n);
  assert.equal(shape({ mode: 'summary', messages: [msg({ text: emoji(API.IM_ASSIST_TEXT_MAX_CHARS) })] }).messages[0].text.length, 4000);
  assert.ok(bad({ mode: 'summary', messages: [msg({ text: emoji(API.IM_ASSIST_TEXT_MAX_CHARS + 1) })] }));
  assert.ok(!bad({ mode: 'summary', messages: [msg({ sender: emoji(80) })] }));
  assert.ok(bad({ mode: 'summary', messages: [msg({ sender: emoji(81) })] }));
  assert.ok(!bad({ mode: 'summary', messages: [msg()], chat_title: emoji(120) }));
  assert.ok(bad({ mode: 'summary', messages: [msg()], chat_title: emoji(121) }));
  assert.ok(!bad({ mode: 'draft', messages: [msg()], intent: emoji(API.IM_ASSIST_INTENT_MAX_CHARS) }));
  assert.ok(bad({ mode: 'draft', messages: [msg()], intent: emoji(API.IM_ASSIST_INTENT_MAX_CHARS + 1) }));
  assert.ok(!bad({ mode: 'summary', messages: [msg({ msg_id: 'm'.repeat(128) })] }));
  assert.ok(bad({ mode: 'summary', messages: [msg({ msg_id: 'm'.repeat(129) })] }));

  // 3. 整个 payload 按 UTF-8 不超过 64 KiB：10 条 2000 个汉字（约 60 KB）收，11 条不收
  assert.equal(API.IM_ASSIST_PAYLOAD_MAX_BYTES, 64 * 1024);
  const big = (n) => ({ mode: 'summary', messages: Array.from({ length: n }, () => msg({ text: '中'.repeat(2000) })) });
  assert.ok(!bad(big(10)));
  assert.match(shape(big(11)).error, /64 KB/u);

  // 4. 拒收
  for (const [payload, topicKey, projectKey] of [
    [{ mode: 'summary', messages: [msg()] }, 't1', ''],
    [{ mode: 'summary', messages: [msg()] }, '', 'p1'],
    [{ messages: [msg()] }],
    [{ mode: 'translate', messages: [msg()] }],
    [{ mode: 'summary' }],
    [{ mode: 'summary', messages: [] }],
    [{ mode: 'summary', messages: 'hi' }],
    [{ mode: 'summary', messages: Array.from({ length: 201 }, () => msg()) }],
    [{ mode: 'summary', messages: ['hi'] }],
    [{ mode: 'summary', messages: [null] }],
    [{ mode: 'summary', messages: [msg({ avatar: 'k' })] }],
    [{ mode: 'summary', messages: [{ text: 'hi' }] }],
    [{ mode: 'summary', messages: [msg({ sender: '  ' })] }],
    [{ mode: 'summary', messages: [{ sender: '林屿' }] }],
    [{ mode: 'summary', messages: [msg({ text: ' \n ' })] }],
    [{ mode: 'summary', messages: [msg({ text: 3 })] }],
    [{ mode: 'summary', messages: [msg({ text: 'a\u0000b' })] }],
    [{ mode: 'summary', messages: [msg({ at: -1 })] }],
    [{ mode: 'summary', messages: [msg({ at: Number.NaN })] }],
    [{ mode: 'summary', messages: [msg({ at: Number.POSITIVE_INFINITY })] }],
    [{ mode: 'summary', messages: [msg({ at: '1765400000' })] }],
    [{ mode: 'summary', messages: [msg({ is_self: 'yes' })] }],
    [{ mode: 'summary', messages: [msg({ msg_id: '' })] }],
    [{ mode: 'summary', messages: [msg({ msg_id: 7 })] }],
    [{ mode: 'summary', messages: [msg()], chat_kind: 'channel' }],
    [{ mode: 'summary', messages: [msg()], chat_title: 7 }],
    [{ mode: 'summary', messages: [msg()], intent: '概括一下' }],
    [{ mode: 'summary', messages: [msg()], intent: '' }],
    [{ mode: 'summary', messages: [msg()], reply_to_msg_id: 'm1' }],
    [{ mode: 'draft', messages: [msg()], reply_to_msg_id: '' }],
    [{ mode: 'draft', messages: [msg()], reply_to_msg_id: 'm'.repeat(129) }],
    [{ mode: 'draft', messages: [msg()], intent: 3 }],
    [{ mode: 'summary', messages: [msg()], topic_key: 't1' }],
  ]) {
    assert.ok(bad(payload, topicKey, projectKey), `${JSON.stringify(payload).slice(0, 80)} ${topicKey ?? ''}${projectKey ?? ''}`);
  }

  // 4.1 拟草稿点名的那条不在带上的消息里（已撤回、没文字、太早没加载）直说找不到，不改回最近一条；msg_id 重复不收
  const { IM_ASSIST_TARGET_MISSING } = await import('../server/modules/workbench/workbench.outbox-check.ts');
  assert.match(IM_ASSIST_TARGET_MISSING, /^要回的那条消息没在带上的聊天记录里/u);
  assert.equal(shape({ mode: 'draft', messages: [msg({ msg_id: 'm2' })], reply_to_msg_id: 'm1' }).error, IM_ASSIST_TARGET_MISSING);
  assert.equal(shape({ mode: 'draft', messages: [msg()], reply_to_msg_id: 'm1' }).error, IM_ASSIST_TARGET_MISSING);
  assert.match(shape({ mode: 'summary', messages: [msg({ msg_id: 'm1' }), msg({ msg_id: 'm1', text: '又一次' })] }).error, /msg_id 有重复/u);
  assert.equal(shape({ mode: 'draft', messages: [msg({ msg_id: 'm1' }), msg({ msg_id: 'm2' })], reply_to_msg_id: 'm1' }).reply_to_msg_id, 'm1');

  // 5. checkOutbox：存进发件箱的是理过的 payload，形状不对抛 400
  const payload = { mode: 'summary', messages: [msg({ text: ' 好 ' })] };
  checkOutbox('im_assist', payload, { op_id: 'as1', kind: 'im_assist', payload });
  assert.deepEqual(payload, { mode: 'summary', messages: [{ sender: '林屿', text: '好' }] });
  assert.throws(() => checkOutbox('im_assist', { mode: 'summary', messages: [msg()] }, { op_id: 'as2', kind: 'im_assist', topic_key: 't1' }), /不带 topic_key/u);
  assert.throws(() => checkOutbox('im_assist', { mode: 'summary', messages: [msg()], intent: 'x' }, { op_id: 'as3', kind: 'im_assist' }), /draft/u);

  // 6. 回执结果：只留认得的字段（Covey 不回 via，带了也丢掉），可选字段形状不对的单独丢掉
  assert.deepEqual(
    imAssistResultOf({ ok: true, mode: 'summary', text: '- 要点：周三上线', via: 'Claude Code', ms: 1234, truncated: true, used: 120, extra: 1 }),
    { ok: true, mode: 'summary', text: '- 要点：周三上线', ms: 1234, truncated: true, used: 120 },
  );
  assert.deepEqual(imAssistResultOf({ ok: false, mode: 'draft', error_code: 'off', error_text: '辅助模型设成了不用模型' }), {
    ok: false, mode: 'draft', error_code: 'off', error_text: '辅助模型设成了不用模型',
  });
  assert.deepEqual(API.IM_ASSIST_ERROR_CODES, ['off', 'failed']);
  assert.deepEqual(
    imAssistResultOf({ ok: false, mode: 'summary', error_code: 'weird', error_text: '长'.repeat(241), ms: -1, used: 1.5, truncated: 'yes' }),
    { ok: false, mode: 'summary' },
  );
  assert.equal(imAssistResultOf({ ok: true, mode: 'draft', text: emoji(8000) }).text.length, 16000, '正文按码点数限 8000 字');
  for (const v of [
    null, [], 'x', { mode: 'summary', text: 'x' }, { ok: 'true', mode: 'summary', text: 'x' }, { ok: true, mode: 'translate', text: 'x' },
    { ok: true, mode: 'summary' }, { ok: true, mode: 'summary', text: '  ' }, { ok: true, mode: 'summary', text: emoji(8001) },
    { ok: false, mode: 'summary', text: 3 },
  ]) {
    assert.equal(imAssistResultOf(v), undefined, JSON.stringify(v)?.slice(0, 60));
  }

  // 7. 页面按 op_id 取回执时，data 过一遍 imAssistResultOf
  const db = {
    execute: async () => [{
      op_id: 'as1', kind: 'im_assist', state: 'done', message: '', created_at: '2026-12-11T00:00:00Z', acked_at: '2026-12-11T00:00:01Z',
      action: null, patched: null, data: { ok: true, mode: 'summary', text: '要点', via: 'Codex', ms: 900 },
    }],
  };
  const status = await new OutboxStore(db).outboxStatus('as1');
  assert.deepEqual(status.data, { ok: true, mode: 'summary', text: '要点', ms: 900 });
});
