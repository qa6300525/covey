import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import * as SL from '../client/src/cv/splitLayout.ts';
import {
  AUTO_MINI_SIDE_MAX_W,
  BOARD_TAB_ID,
  MAX_CLOSED_TABS,
  MAX_PANE_GROUPS,
  MAX_WORK_TABS,
  MIN_PANE_H,
  MIN_PANE_W,
  MIN_SPLIT_VIEWPORT_W,
  PANE_LAYOUT_KEY,
  RATIO_MAX,
  RATIO_MIN,
  SPLIT_SESSION_V1_KEY,
  allTabsOf,
  bottomRightGroupIdOf,
  canMergeGroup,
  canSplitActive,
  canSplitTo,
  clampSplitRatio,
  closeGroupPure,
  closeOtherTabsInGroupPure,
  closeTabPure,
  closeTabsPure,
  closeTabsToRightInGroupPure,
  collectFetchingTopicKeys,
  cornerOfGroup,
  createInitialPaneLayout,
  dragHoverAt,
  dropOnGroupPure,
  dropOnTabBarPure,
  evictedTabsBetween,
  findLeaf,
  focusGroupPure,
  focusedPaneOf,
  formatEvictedToast,
  formatReopenEvictedToast,
  hasReopenableClosedTab,
  hitTestTabBar,
  leafTargetOf,
  leavesOf,
  loadPaneLayout,
  matchSplitShortcut,
  mergeGroupPure,
  migratePaneLayoutV1,
  moveFocusByDirectionPure,
  moveTabPure,
  neighborGroupId,
  nextMenuFocusIndex,
  openBesidePure,
  openBoardPure,
  openTabPure,
  openTargetPure,
  paneGeometry,
  paneMoreCapabilities,
  paneSlotKey,
  paneTargetHash,
  paneTargetId,
  paneTargetPath,
  paneTargetSearch,
  paneViewOf,
  parseClosedTabHistory,
  parsePaneLayout,
  parsePaneTarget,
  parseTargetObj,
  promoteTabPure,
  pruneClosedTabHistoryPure,
  pruneGroupTabsPure,
  recordClosedTabsPure,
  reopenClosedTabPure,
  resetSplitRatioPure,
  resolveDropPure,
  resolveDropZone,
  resolvePaneLocation,
  resolveShortcutActiveTabId,
  rootSplitDirOf,
  serializePaneLayout,
  setSplitRatioPure,
  setTabPinnedPure,
  shouldAutoMiniSideForSplit,
  splitActiveRightPure,
  splitRatioVar,
  targetToWorkTab,
  toggleMaximizeGroupPure,
  toggleTabPinnedPure,
  visibleGroupsOf,
  visiblePanesOf,
  workTabToTarget,
} from '../client/src/cv/splitLayout.ts';
import { WORK_TABS_KEY, computeInlineTabDrag, computeTabStripFlip, createPreviewScrollTracker, isInModalOverlay, matchTabShortcut, mightBeWorkBarShortcut, parseStoredTabs, parseWorkRoute, pruneTabs, reorderTabs, tabId, tabPath } from '../client/src/cv/workTabs.ts';
import { stripOneShotSearchParams } from '../client/src/cv/topicSlot.ts';
import { shouldAdvanceReadCursor, shouldAutoFollowPull } from '../client/src/cv/scrollFollow.ts';
import {
  clearMentionEnv,
  getMentionEnv,
  onMentionRequest,
  requestMention,
  setMentionEnv,
} from '../client/src/cv/mentionEnv.ts';
import {
  FOREGROUND_STAGGER_MS,
  UNFOCUSED_POLL_MS,
  changedTopicSignals,
  panePollInterval,
  pickPollPage,
  planStaggeredRefetch,
} from '../client/src/data/snapshotMerge.ts';
import { JUMP_RAIL_MIN_OVERFLOW, JUMP_RAIL_MIN_WIDTH, shouldShowJumpRail } from '../client/src/cv/jumpMarks.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

function makeTopic(key, overrides = {}) {
  return {
    key,
    kind: 'topic',
    title: `话题 ${key}`,
    state: '静着',
    tone: 'idle',
    round: 1,
    number: 100,
    updated_at: 1000,
    started_at: 900,
    project_key: null,
    ver: 1,
    ...overrides,
  };
}

function makeSnap(overrides = {}) {
  return {
    butler_key: 'butler-1',
    topics: [
      makeTopic('butler-1', { kind: 'butler', title: '管家', updated_at: 900 }),
      makeTopic('t-wait', { state: '等你', tone: 'waiting', updated_at: 2000, number: 101 }),
      makeTopic('t-run', { state: '在做', tone: 'running', updated_at: 1900, number: 102 }),
      makeTopic('t-idle', { state: '静着', tone: 'idle', updated_at: 1500, number: 103 }),
      makeTopic('t-done', { state: '完成', tone: 'done', updated_at: 1200, number: 104 }),
    ],
    projects: [
      { key: 'p-alpha', title: '专项 Alpha', updated_at: 2100, lead_topic_key: 'lead-alpha', counts: { topics: 2, waiting: 0, running: 1 } },
    ],
    questions: [{ token: 'q1', topic_key: 't-wait', state: 'open', questions: [] }],
    asks: [],
    synced_at: null,
    ...overrides,
  };
}

/* ---------- 窗格分组二叉树状态机：用例里常用的小工具 ---------- */

const T = (key, extra = {}) => ({ type: 'topic', key, ...extra });
const leaf = (id, tabs, active) => ({ type: 'leaf', id, tabs, activeTabId: active ?? (tabs.length ? tabId(tabs[0]) : BOARD_TAB_ID) });
const split = (id, dir, a, b, ratio = 0.5) => ({ type: 'split', id, dir, ratio, a, b });
const layout = (root, focusedGroupId = leavesOf(root)[0].id, extra = {}) => ({ version: 2, root, focusedGroupId, maximizedGroupId: null, flashGroupId: null, flashSeq: 0, ...extra });
const shape = (st) => leavesOf(st.root).map((l) => [l.id, l.tabs.map(tabId), l.activeTabId]);
const urlOf = (st) => paneTargetPath(focusedPaneOf(st).target);
const EDGES = ['left', 'right', 'top', 'bottom'];

/** 状态机不变量：每一步操作之后都必须成立 */
function assertInvariants(st, msg = '') {
  const leaves = leavesOf(st.root);
  assert.ok(leaves.length >= 1 && leaves.length <= MAX_PANE_GROUPS, `${msg} 分组数须在 1..4，实际 ${leaves.length}`);
  const nodeIdSeen = new Set();
  const walk = (n) => {
    assert.ok(!nodeIdSeen.has(n.id), `${msg} 节点 id 重复：${n.id}`);
    nodeIdSeen.add(n.id);
    if (n.type === 'split') {
      assert.ok(n.ratio >= RATIO_MIN - 1e-9 && n.ratio <= RATIO_MAX + 1e-9, `${msg} 比例越界 ${n.ratio}`);
      assert.ok(n.dir === 'row' || n.dir === 'col');
      walk(n.a);
      walk(n.b);
    }
  };
  walk(st.root);
  const tabSeen = new Set();
  let boards = 0;
  for (const l of leaves) {
    assert.ok(l.tabs.length <= 12, `${msg} 单组标签超上限`);
    assert.ok(l.tabs.filter((t) => t.preview).length <= 1, `${msg} 分组 ${l.id} 出现两个预览签`);
    let seenUnpinned = false;
    for (const t of l.tabs) {
      assert.ok(!tabSeen.has(tabId(t)), `${msg} 标签 ${tabId(t)} 同时出现在两个分组`);
      assert.ok(!(t.pinned && t.preview), `${msg} 标签 ${tabId(t)} 不能同时为锁定签和预览签`);
      if (t.pinned) assert.ok(!seenUnpinned, `${msg} 分组 ${l.id} 锁定签须靠左归组`);
      else seenUnpinned = true;
      tabSeen.add(tabId(t));
    }
    if (l.activeTabId === BOARD_TAB_ID) boards += 1;
    else assert.ok(l.tabs.some((t) => tabId(t) === l.activeTabId), `${msg} 分组 ${l.id} 的当前标签不在它自己的标签里`);
    if (leaves.length > 1) assert.ok(l.tabs.length > 0 || l.activeTabId === BOARD_TAB_ID, `${msg} 多分组时出现空格 ${l.id}`);
  }
  assert.ok(boards <= 1, `${msg} 看板同时出现在 ${boards} 格`);
  assert.ok(leaves.some((l) => l.id === st.focusedGroupId), `${msg} 聚焦分组不存在`);
  if (st.maximizedGroupId !== null) {
    assert.ok(leaves.length > 1 && leaves.some((l) => l.id === st.maximizedGroupId), `${msg} 最大化分组无效`);
  }
  // 几何：各分组铺满舞台、互不重叠
  const geo = paneGeometry(st.root);
  const area = geo.leaves.reduce((acc, g) => acc + g.rect.w * g.rect.h, 0);
  assert.ok(Math.abs(area - 1) < 1e-9, `${msg} 分组面积之和须为 1，实际 ${area}`);
  for (const g of geo.leaves) {
    assert.ok(g.rect.x >= -1e-9 && g.rect.y >= -1e-9 && g.rect.x + g.rect.w <= 1 + 1e-9 && g.rect.y + g.rect.h <= 1 + 1e-9, `${msg} 分组越出舞台`);
  }
  for (let i = 0; i < geo.leaves.length; i += 1) {
    for (let j = i + 1; j < geo.leaves.length; j += 1) {
      const a = geo.leaves[i].rect;
      const b = geo.leaves[j].rect;
      const ox = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x);
      const oy = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
      assert.ok(ox <= 1e-9 || oy <= 1e-9, `${msg} 分组 ${geo.leaves[i].id} 与 ${geo.leaves[j].id} 重叠`);
    }
  }
  assert.equal(geo.sashes.length, leaves.length - 1, `${msg} 分割线数须等于劈分次数`);
  // 托管水印：任何视口下可见分组里恰好一格贴右下角，且它的几何确实碰到右下角
  for (const vw of [1440, 800]) {
    const vis = visibleGroupsOf(st, vw);
    const corners = vis.filter((l) => cornerOfGroup(st, l.id, vw) === 'bottom-right');
    assert.equal(corners.length, 1, `${msg} 视口 ${vw} 下右下角分组须唯一`);
    if (paneViewOf(st, vw) === 'split') {
      const r = geo.leaves.find((g) => g.id === corners[0].id).rect;
      assert.ok(Math.abs(r.x + r.w - 1) < 1e-9 && Math.abs(r.y + r.h - 1) < 1e-9, `${msg} 右下角分组几何不在右下角`);
    }
  }
}

/** 可复现的伪随机数（mulberry32） */
function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

test('路由解析与规范标识：看板、管家、话题（含 query）、专项子视图与预留的内置网页标签', () => {
  assert.deepEqual(parsePaneTarget('/'), { kind: 'board' });
  assert.deepEqual(parsePaneTarget('/butler'), { kind: 'butler' });
  assert.deepEqual(parsePaneTarget('/topics/t-1', '?seq=3'), { kind: 'topic', key: 't-1', search: '?seq=3' });
  assert.deepEqual(parsePaneTarget('/projects/p1/brief'), { kind: 'project', key: 'p1', sub: '/brief' });
  assert.equal(parsePaneTarget('/settings'), null);
  assert.equal(parsePaneTarget('/search'), null);

  assert.equal(paneTargetPath({ kind: 'project', key: 'p1', sub: '/memory' }), '/projects/p1/memory');
  assert.equal(paneTargetId({ kind: 'topic', key: 't-1' }), 'topic:t-1');
  assert.equal(paneSlotKey({ kind: 'board' }), '/');
  assert.equal(paneSlotKey({ kind: 'butler' }), '/butler');
  assert.equal(paneSlotKey({ kind: 'topic', key: 't-1' }), 'dyn:topic:t-1');
  assert.equal(paneSlotKey({ kind: 'project', key: 'p1', sub: '/brief' }), 'dyn:project:p1');

  // 内置网页 / CUA 标签：类型层与路由、保活槽位、持久化都已就位，网址与操作方记在标签上
  const web = { kind: 'browser', key: 'w-1', url: 'https://example.invalid/a', controlMode: 'cua', boundTopicKey: 't-1' };
  assert.equal(paneTargetPath(web), '/browser/w-1');
  assert.equal(paneTargetId(web), 'browser:w-1');
  assert.equal(paneSlotKey(web), 'dyn:browser:w-1');
  assert.deepEqual(parsePaneTarget('/browser/w-1'), { kind: 'browser', key: 'w-1', url: '', controlMode: 'human' });
  const webTab = targetToWorkTab(web);
  assert.deepEqual(webTab, { type: 'browser', key: 'w-1', browser: { url: 'https://example.invalid/a', controlMode: 'cua', boundTopicKey: 't-1' } });
  assert.deepEqual(workTabToTarget(webTab), web);
  assert.equal(tabPath(webTab), '/browser/w-1');
  assert.deepEqual(parseWorkRoute('/browser/w-1'), { type: 'browser', key: 'w-1' });
  assert.deepEqual(parseTargetObj(web), web);
  assert.deepEqual(parseStoredTabs(JSON.stringify([{ type: 'browser', key: 'w-1', browser: { url: 'https://example.invalid/a', controlMode: 'bogus' } }])),
    [{ type: 'browser', key: 'w-1', browser: { url: 'https://example.invalid/a', controlMode: 'human' } }], '操作方不认识时按人自己操作');
  // 地址栏只认出是哪一页网页会话：已开着的网页签沿用标签上记着的网址
  const opened = openTabPure(createInitialPaneLayout(), webTab).state;
  const again = openTargetPure(opened, parsePaneTarget('/browser/w-1')).state;
  assert.equal(focusedPaneOf(again).target.url, 'https://example.invalid/a');
  assert.equal(focusedPaneOf(again).target.controlMode, 'cua');
});

test('打开标签：已开的不复制第二份、在别组就切过去轻闪；每组只有一个预览签，别组的预览签不受影响', () => {
  let st = createInitialPaneLayout();
  assert.equal(urlOf(st), '/', '默认打开看板');
  st = openTabPure(st, T('a')).state;
  st = openTabPure(st, T('b'), { preview: true }).state;
  st = openTabPure(st, T('c'), { preview: true }).state;
  assert.deepEqual(shape(st), [['g1', ['board', 'topic:a', 'topic:c'], 'topic:c']], '看板保活且预览签原地顶替这一组唯一的预览签');
  assert.equal(allTabsOf(st)[2].preview, true);

  // 从地址栏回到已有的预览签不会顺手转正（保持原样）；明确要常驻（双击侧栏）才转正
  const kept = openTabPure(st, T('c')).state;
  assert.equal(allTabsOf(kept)[2].preview, true);
  const promoted = openTabPure(st, T('c'), { preview: false }).state;
  assert.equal(allTabsOf(promoted)[2].preview, undefined);
  assert.equal(promoteTabPure(st, 'topic:c').root.tabs[2].preview, undefined, '双击标签、正文交互转正');
  assert.equal(promoteTabPure(promoted, 'topic:c'), promoted, '已是常驻签原样返回');

  // 两组各自有预览签：在 g2 再开预览签只顶替 g2 自己的
  let two = layout(split('s1', 'row', leaf('g1', [T('a'), T('p1', { preview: true })], 'topic:p1'), leaf('g2', [T('b'), T('p2', { preview: true })], 'topic:p2')), 'g2');
  two = openTabPure(two, T('p3'), { preview: true }).state;
  assert.deepEqual(shape(two), [['g1', ['topic:a', 'topic:p1'], 'topic:p1'], ['g2', ['topic:b', 'topic:p3'], 'topic:p3']]);

  // 已在别组打开：不复制，切焦过去并轻闪
  const res = openTabPure(two, T('a'));
  assert.equal(res.focusedExisting, true);
  assert.equal(res.state.focusedGroupId, 'g1');
  assert.equal(res.state.flashGroupId, 'g1');
  assert.equal(res.state.flashSeq, two.flashSeq + 1);
  assert.equal(allTabsOf(res.state).length, allTabsOf(two).length);

  // 看板全站只出现在一格：别格已在看看板时回看板 = 切过去
  const withBoard = layout(split('s1', 'row', leaf('g1', [], BOARD_TAB_ID), leaf('g2', [T('x')])), 'g2');
  const toBoard = openBoardPure(withBoard);
  assert.equal(toBoard.focusedExisting, true);
  assert.equal(toBoard.state.focusedGroupId, 'g1');
  // 非聚焦格自动跳回看板（它那页已失效）而看板已在别格：直接关掉那一页，不抢焦点也不出第二个看板
  const silentBoard = openBoardPure(layout(split('s1', 'row', leaf('g1', [], BOARD_TAB_ID), leaf('g2', [T('gone')])), 'g1'), { groupId: 'g2', preserveFocus: true });
  assert.deepEqual(shape(silentBoard.state), [['g1', [], BOARD_TAB_ID]]);
  assert.equal(silentBoard.state.focusedGroupId, 'g1');

  // 标签带停留位置：专项子视图切走再切回回到原处，地址栏以这次为准
  let proj = openTargetPure(createInitialPaneLayout(), parsePaneTarget('/projects/p1/brief')).state;
  assert.equal(urlOf(proj), '/projects/p1/brief');
  proj = openTargetPure(proj, { kind: 'topic', key: 'z' }).state;
  assert.equal(paneTargetPath(workTabToTarget(allTabsOf(proj)[1])), '/projects/p1/brief');
  proj = openTargetPure(proj, parsePaneTarget('/projects/p1')).state;
  assert.equal(urlOf(proj), '/projects/p1', '从地址栏进来以地址栏为准');

  // 每组标签上限 12，超出挤掉最早打开且未受保护的那张（看板签本身不挤掉）
  let many = createInitialPaneLayout();
  for (let i = 1; i <= 15; i += 1) many = openTabPure(many, T(`m${i}`)).state;
  assert.equal(allTabsOf(many).length, 12);
  assert.equal(allTabsOf(many)[0].type, 'board', '满 12 张继续开签时看板签不被挤掉');
  assert.equal(allTabsOf(many)[1].key, 'm5');
  assert.equal(allTabsOf(many)[11].key, 'm15');
  assertInvariants(many);
});

test('单标签约束：只剩 1 张时不拆空格、拖到自己边缘不给落位预览；从侧栏拖入另一项才劈出第二格', () => {
  const one = createInitialPaneLayout(T('a'));
  assert.equal(canSplitActive(one), false, '仅 1 张时不显示「向右拆分」');
  assert.equal(splitActiveRightPure(one), one, '⌥\\ 原样返回，不凑数');
  for (const zone of EDGES) {
    assert.equal(canSplitTo(one, T('a'), 'g1'), false);
    assert.equal(resolveDropPure(one, T('a'), 'g1', zone), null, `拖唯一标签到自己 ${zone} 边缘不亮落位框`);
    assert.equal(dropOnGroupPure(one, T('a'), 'g1', zone), one, '松手无副作用');
  }
  assert.equal(resolveDropPure(one, T('a'), 'g1', 'center'), null, '拖回自己中央也不亮框');
  assert.equal(resolveDropPure(one, null, 'g1', 'right'), null, '空目标拖不动');

  // 侧栏拖入另一项到右边缘：劈出第二格并聚焦新格
  assert.deepEqual(resolveDropPure(one, T('b'), 'g1', 'right'), { kind: 'split', zone: 'right' });
  const two = dropOnGroupPure(one, T('b'), 'g1', 'right');
  assert.deepEqual(shape(two), [['g1', ['topic:a'], 'topic:a'], ['g2', ['topic:b'], 'topic:b']]);
  assert.equal(two.focusedGroupId, 'g2');
  assert.equal(two.root.dir, 'row');

  // 拖到上边缘：上下劈分，新格在上
  const top = dropOnGroupPure(one, T('b'), 'g1', 'top');
  assert.equal(top.root.dir, 'col');
  assert.equal(top.root.a.tabs[0].key, 'b');

  // 只看看板也能从侧栏拖入劈出第二格：左看板、右新页
  const board = dropOnGroupPure(createInitialPaneLayout(), T('b'), 'g1', 'right');
  assert.deepEqual(shape(board), [['g1', ['board'], BOARD_TAB_ID], ['g2', ['topic:b'], 'topic:b']]);
  assertInvariants(board);

  // 至少 2 张时 ⌥\ 把当前标签拆到右边，原组保留其余标签
  const pair = openTabPure(one, T('b')).state;
  assert.equal(canSplitActive(pair), true);
  const right = splitActiveRightPure(pair);
  assert.deepEqual(shape(right), [['g1', ['topic:a'], 'topic:a'], ['g2', ['topic:b'], 'topic:b']]);
});

test('关标签与合拢：关掉某组最后一张就剪掉那一格、兄弟撑满，焦点落到顶替它的分组；全站关光回看板', () => {
  // 左 a | 右（上 b,c / 下 d）
  const st = layout(split('s1', 'row', leaf('g1', [T('a')]), split('s2', 'col', leaf('g2', [T('b'), T('c')], 'topic:c'), leaf('g3', [T('d')]))), 'g3');
  assertInvariants(st);
  // 关当前标签切到右邻，再到左邻
  const c1 = closeTabPure(st, 'topic:c');
  assert.deepEqual(shape(c1)[1], ['g2', ['topic:b'], 'topic:b']);
  // 关掉 g3 最后一张：g3 剪掉，g2 撑满右列，焦点落到 g2
  const c2 = closeTabPure(st, 'topic:d');
  assert.deepEqual(shape(c2), [['g1', ['topic:a'], 'topic:a'], ['g2', ['topic:b', 'topic:c'], 'topic:c']]);
  assert.equal(c2.focusedGroupId, 'g2');
  assert.equal(c2.root.type, 'split');
  assert.equal(c2.root.b.id, 'g2', '兄弟顶替被剪掉的那片叶子的父节点位置');
  // 关掉左边唯一一张：剩下右边两组变成新的根
  const c3 = closeTabPure(st, 'topic:a');
  assert.equal(c3.root.type, 'split');
  assert.equal(c3.root.dir, 'col');
  // 全部关光：回看板（保留真实看板标签）
  const all = closeTabsPure(st, ['topic:a', 'topic:b', 'topic:c', 'topic:d']);
  assert.deepEqual(shape(all), [[all.root.id, ['board'], BOARD_TAB_ID]]);
  assert.equal(urlOf(all), '/');
  assert.equal(all.maximizedGroupId, null);

  // 这组正在看看板时关掉它的最后一张后台标签：保留只看看板的这一格，不剪掉用户正在看的看板
  const boardBg = layout(split('s1', 'row', leaf('g1', [T('a')], BOARD_TAB_ID), leaf('g2', [T('b')])), 'g1');
  assert.deepEqual(shape(closeTabPure(boardBg, 'topic:a')), [['g1', ['board'], BOARD_TAB_ID], ['g2', ['topic:b'], 'topic:b']]);
  // 关掉这一格的看板视图：没有标签可切时剪掉这一格
  assert.deepEqual(shape(closeTabPure(closeTabPure(boardBg, 'topic:a'), BOARD_TAB_ID, 'g1')), [['g2', ['topic:b'], 'topic:b']]);

  // 关整组（⌥⇧W）：连同标签一起关；合并分组：标签一张不丢挪到相邻组
  const closedGroup = closeGroupPure(st, 'g2');
  assert.deepEqual(allTabsOf(closedGroup).map(tabId), ['topic:a', 'topic:d']);
  const merged = mergeGroupPure(layout(split('s1', 'row', leaf('g1', [T('a'), T('p', { preview: true })], 'topic:p'), leaf('g2', [T('b'), T('q', { preview: true })])), 'g2'), 'g2');
  assert.deepEqual(shape(merged), [['g1', ['topic:a', 'topic:p', 'topic:b', 'topic:q'], 'topic:b']]);
  assert.equal(merged.root.tabs.filter((t) => t.preview).length, 1, '并入后一组仍只有一个预览签');
  assert.equal(mergeGroupPure(createInitialPaneLayout(T('a')), 'g1').root.id, 'g1', '只有一组时没有可并的相邻组');

  // 最大化的那组被剪掉时最大化自动解除
  const maxed = { ...st, maximizedGroupId: 'g3' };
  assert.equal(closeTabPure(maxed, 'topic:d').maximizedGroupId, null);
});

test('挪动与拖放：同组换位、跨组移签（拖动即转正，原组拿空就合拢）、四周 28% 边缘劈分、满 4 格退为并入', () => {
  const st = layout(split('s1', 'row', leaf('g1', [T('a'), T('b'), T('c')]), leaf('g2', [T('d', { preview: true })])), 'g1');
  // 同组换位
  const re = moveTabPure(st, 'topic:c', 'g1', 0);
  assert.deepEqual(shape(re)[0][1], ['topic:c', 'topic:a', 'topic:b']);
  assert.equal(moveTabPure(st, 'topic:a', 'g1', 0), st, '位置不变原样返回');
  // 跨组移签：插到指定位置、转正、切焦过去
  const across = moveTabPure(st, 'topic:b', 'g2', 0);
  assert.deepEqual(shape(across), [['g1', ['topic:a', 'topic:c'], 'topic:a'], ['g2', ['topic:b', 'topic:d'], 'topic:b']]);
  assert.equal(across.focusedGroupId, 'g2');
  assert.equal(allTabsOf(across).find((t) => t.key === 'b').preview, undefined);
  // 把 g2 唯一的预览签拖进 g1 中央：转正并入，g2 合拢
  assert.deepEqual(resolveDropPure(st, T('d'), 'g1', 'center'), { kind: 'into' });
  const into = dropOnGroupPure(st, T('d', { preview: true }), 'g1', 'center');
  assert.deepEqual(shape(into), [['g1', ['topic:a', 'topic:b', 'topic:c', 'topic:d'], 'topic:d']]);
  assert.equal(into.root.tabs[3].preview, undefined, '拖动即转正');
  // 把 g1 的 b 拖到 g2 下边缘：劈出新格
  const below = dropOnGroupPure(st, T('b'), 'g2', 'bottom');
  assert.equal(leavesOf(below.root).length, 3);
  assert.equal(below.root.b.type, 'split');
  assert.equal(below.root.b.dir, 'col');
  assert.equal(leavesOf(below.root)[2].tabs[0].key, 'b');
  // g2 唯一的 d 拖到 g1 右边缘：g2 拿空剪掉、在 g1 右边劈出新格，总格数不变
  const moved = dropOnGroupPure(st, T('d'), 'g1', 'right');
  assert.equal(leavesOf(moved.root).length, 2);
  assert.deepEqual(leavesOf(moved.root).map((l) => l.tabs.map(tabId)), [['topic:a', 'topic:b', 'topic:c'], ['topic:d']]);

  // 4 格已满：边缘拖入不再劈分，退为并入目标组（落位框显示「移入此窗格」）；已满时把某组唯一的标签拆到别处仍可（净增为 0）
  const four = layout(split('s1', 'row', split('s2', 'col', leaf('g1', [T('a'), T('a2')]), leaf('g3', [T('c')])), split('s3', 'col', leaf('g2', [T('b')]), leaf('g4', [T('d')]))), 'g1');
  assertInvariants(four);
  assert.equal(canSplitTo(four, T('new'), 'g2'), false);
  assert.deepEqual(resolveDropPure(four, T('new'), 'g2', 'right'), { kind: 'into' });
  assert.equal(leavesOf(dropOnGroupPure(four, T('new'), 'g2', 'right').root).length, 4);
  assert.equal(canSplitTo(four, T('d'), 'g1'), true, 'g4 唯一的标签挪走后 g4 合拢，净增为 0');
  assert.equal(leavesOf(dropOnGroupPure(four, T('d'), 'g1', 'left').root).length, 4);
  assert.equal(canSplitTo(four, T('a2'), 'g1'), false, '从 g1 自己拆出会变成 5 格');
  assert.equal(resolveDropPure(four, T('a2'), 'g1', 'right'), null, '自己这组且拆不了时不亮框');
});

test('在旁边打开（⌥ 点击 / ⌘K ⌥回车）：已开就切过去，已分组就开在相邻组，只有一组就在右边劈出', () => {
  const one = createInitialPaneLayout(T('a'));
  const s2 = openBesidePure(one, { kind: 'topic', key: 'b' });
  assert.deepEqual(shape(s2), [['g1', ['topic:a'], 'topic:a'], ['g2', ['topic:b'], 'topic:b']]);
  assert.equal(s2.focusedGroupId, 'g2');
  // 已分组：从左组 ⌥ 点开新页，开在右边相邻组
  const fromLeft = openBesidePure({ ...s2, focusedGroupId: 'g1' }, { kind: 'topic', key: 'c' });
  assert.deepEqual(shape(fromLeft), [['g1', ['topic:a'], 'topic:a'], ['g2', ['topic:b', 'topic:c'], 'topic:c']]);
  assert.equal(fromLeft.focusedGroupId, 'g2');
  // 已在别组打开：切过去并轻闪，不复制
  const existing = openBesidePure(s2, { kind: 'topic', key: 'a' });
  assert.equal(existing.focusedGroupId, 'g1');
  assert.equal(existing.flashGroupId, 'g1');
  assert.equal(allTabsOf(existing).length, 2);
  // 看着看板时 ⌥ 点开：左看板、右新页
  const fromBoard = openBesidePure(createInitialPaneLayout(), { kind: 'topic', key: 'x' });
  assert.deepEqual(shape(fromBoard), [['g1', ['board'], BOARD_TAB_ID], ['g2', ['topic:x'], 'topic:x']]);
  // 看板 ⌥ 点开到旁边：单组时劈出看看板的一格
  const boardBeside = openBesidePure(one, { kind: 'board' });
  assert.deepEqual(shape(boardBeside), [['g1', ['topic:a'], 'topic:a'], ['g2', ['board'], BOARD_TAB_ID]]);
  assertInvariants(boardBeside);
});

test('几何与托管水印：任意拓扑下二叉树最右最下的叶子唯一挂 bottom-right；窄屏、最大化时随可见那格走', () => {
  // 左 a | 右（上 b / 下 c）
  const tri = layout(split('s1', 'row', leaf('g1', [T('a')]), split('s2', 'col', leaf('g2', [T('b')]), leaf('g3', [T('c')]), 0.4), 0.6));
  const geo = paneGeometry(tri.root);
  const near = (r, x, y, w, h) => [r.x - x, r.y - y, r.w - w, r.h - h].every((d) => Math.abs(d) < 1e-9);
  const rectOf = (id) => geo.leaves.find((g) => g.id === id).rect;
  assert.ok(near(rectOf('g1'), 0, 0, 0.6, 1));
  assert.ok(near(rectOf('g2'), 0.6, 0, 0.4, 0.4));
  assert.ok(near(rectOf('g3'), 0.6, 0.4, 0.4, 0.6));
  // 平铺定位用劈分比例变量表达：拖分割线只改变量，不重画
  assert.equal(geo.leaves[0].css.width, `calc(var(${splitRatioVar('s1')}, 0.6) * 100%)`);
  assert.match(geo.leaves[2].css.top, /var\(--sr-s2, 0\.4\)/u);
  assert.deepEqual(geo.sashes.map((s) => [s.id, s.dir]), [['s1', 'row'], ['s2', 'col']]);
  assert.equal(bottomRightGroupIdOf(tri.root), 'g3');
  assert.deepEqual(['g1', 'g2', 'g3'].map((id) => cornerOfGroup(tri, id, 1440)), ['other', 'other', 'bottom-right']);
  // 左（上 a / 下 b）| 右 c：右边通高那格是右下角
  const tri2 = layout(split('s1', 'row', split('s2', 'col', leaf('g1', [T('a')]), leaf('g2', [T('b')])), leaf('g3', [T('c')])), 'g1');
  assert.equal(bottomRightGroupIdOf(tri2.root), 'g3');
  // 最大化时只有最大化那格；窄屏软退时只有聚焦那格
  assert.equal(cornerOfGroup({ ...tri, maximizedGroupId: 'g1' }, 'g1', 1440), 'bottom-right');
  assert.equal(cornerOfGroup({ ...tri, maximizedGroupId: 'g1' }, 'g3', 1440), 'other');
  assert.equal(cornerOfGroup({ ...tri, focusedGroupId: 'g2' }, 'g2', 800), 'bottom-right');
  assert.deepEqual(visibleGroupsOf({ ...tri, focusedGroupId: 'g2' }, 800).map((l) => l.id), ['g2'], `<${MIN_SPLIT_VIEWPORT_W}px 软退单屏只露聚焦那格`);
  assert.deepEqual(visibleGroupsOf(tri, 1024).map((l) => l.id), ['g1', 'g2', 'g3'], '拉宽后无损恢复');
  assert.equal(paneViewOf(tri, 800), 'single');
  assert.equal(paneViewOf({ ...tri, maximizedGroupId: 'g2' }, 1440), 'maximized');
  assert.equal(rootSplitDirOf(tri.root), 'row');

  // 1024 档分屏自动收 52px 图标轨；单屏与 1200+ 不收
  assert.equal(shouldAutoMiniSideForSplit(tri, 1024), true);
  assert.equal(shouldAutoMiniSideForSplit(tri, AUTO_MINI_SIDE_MAX_W + 1), false);
  assert.equal(shouldAutoMiniSideForSplit(createInitialPaneLayout(T('a')), 1024), false);
  assert.equal(shouldAutoMiniSideForSplit({ ...tri, maximizedGroupId: 'g1' }, 1024), false);
});

test('方向切焦按屏幕几何找相邻分组、临时最大化不卸载、分割线比例夹紧与双击复位 50/50', () => {
  // 2×2：左列（g1 上 / g3 下），右列（g2 上 / g4 下）
  const four = layout(split('s1', 'row', split('s2', 'col', leaf('g1', [T('a')]), leaf('g3', [T('c')])), split('s3', 'col', leaf('g2', [T('b')]), leaf('g4', [T('d')]))), 'g1');
  const right = moveFocusByDirectionPure(four, 'right');
  assert.equal(right.focusedGroupId, 'g2');
  const down = moveFocusByDirectionPure(right, 'down');
  assert.equal(down.focusedGroupId, 'g4');
  const left = moveFocusByDirectionPure(down, 'left');
  assert.equal(left.focusedGroupId, 'g3');
  assert.equal(moveFocusByDirectionPure(left, 'left'), left, '那个方向没有分组时原样返回');
  // 左通高 | 右（上 / 下）：从右下往左回到通高那格，从左往右落到中心最对齐的那格
  const tri = layout(split('s1', 'row', leaf('g1', [T('a')]), split('s2', 'col', leaf('g2', [T('b')]), leaf('g3', [T('c')]), 0.3)), 'g3');
  assert.equal(moveFocusByDirectionPure(tri, 'left').focusedGroupId, 'g1');
  assert.equal(neighborGroupId(tri.root, 'g1', 'right'), 'g3', '右侧下格占的高度多，中心更对齐');
  assert.equal(moveFocusByDirectionPure({ ...four, maximizedGroupId: 'g1' }, 'right').focusedGroupId, 'g1', '最大化时不切焦');

  // 最大化 / 还原：只改 maximizedGroupId 与焦点，树不动（窗格零卸载）
  const maxed = toggleMaximizeGroupPure(four, 'g3');
  assert.equal(maxed.maximizedGroupId, 'g3');
  assert.equal(maxed.focusedGroupId, 'g3');
  assert.equal(maxed.root, four.root);
  assert.equal(toggleMaximizeGroupPure(maxed, 'g3').maximizedGroupId, null);
  assert.equal(toggleMaximizeGroupPure(createInitialPaneLayout(T('a'))).maximizedGroupId, null, '单组不能最大化');
  assert.equal(focusGroupPure(maxed, 'g1').maximizedGroupId, null, '切到别的分组时还原最大化');

  // 比例：落盘夹紧 30%–70%；拖动时按像素再夹紧 >=360x300；双击复位 50/50
  assert.equal(setSplitRatioPure(four, 's1', 0.05).root.ratio, RATIO_MIN);
  assert.equal(setSplitRatioPure(four, 's1', 0.99).root.ratio, RATIO_MAX);
  assert.equal(setSplitRatioPure(four, 's1', 0.5), four, '比例没变原样返回');
  const skewed = setSplitRatioPure(setSplitRatioPure(four, 's2', 0.62), 's1', 0.4);
  assert.equal(resetSplitRatioPure(skewed, 's2').root.a.ratio, 0.5);
  assert.equal(resetSplitRatioPure(skewed, 's2').root.ratio, 0.4, '只复位双击的那一条');
  assert.equal(resetSplitRatioPure(skewed).root.ratio, 0.5);
  assert.equal(clampSplitRatio(0.1, 1200, MIN_PANE_W), 0.3);
  assert.equal(clampSplitRatio(0.95, 1200, MIN_PANE_W), 0.7);
  assert.equal(clampSplitRatio(0.32, 800, MIN_PANE_W), 0.45);
  assert.equal(clampSplitRatio(0.68, 800, MIN_PANE_W), 0.55);
  assert.ok(clampSplitRatio(0.31, 700, MIN_PANE_H) >= 300 / 700 - 1e-6);

  // 28% 边缘热区与中央判定
  const box = { left: 100, top: 100, width: 500, height: 400 };
  assert.equal(resolveDropZone(120, 300, box), 'left');
  assert.equal(resolveDropZone(580, 300, box), 'right');
  assert.equal(resolveDropZone(350, 120, box), 'top');
  assert.equal(resolveDropZone(350, 480, box), 'bottom');
  assert.equal(resolveDropZone(350, 300, box), 'center');
});

test('快捷键：⌥⇧1..4 四格模板键下线，⌥\\ 拆到右边、⌥ 方向键切焦、⌥⇧回车最大化、⌥⇧W 关整组；输入框与组字期豁免', () => {
  const base = { key: '', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false };
  for (const code of ['Digit1', 'Digit2', 'Digit3', 'Digit4']) {
    assert.equal(matchSplitShortcut({ ...base, shiftKey: true, code }), null, `⌥⇧${code.slice(5)} 已下线`);
    assert.equal(mightBeWorkBarShortcut({ ...base, shiftKey: true, code }, true), false, `⌥⇧${code.slice(5)} 不再被快筛当作快捷键`);
  }
  assert.deepEqual(matchSplitShortcut({ ...base, code: 'Backslash' }), { type: 'split-right' });
  assert.deepEqual(matchSplitShortcut({ ...base, code: 'ArrowRight' }), { type: 'focus-dir', dir: 'right' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'Enter' }), { type: 'toggle-maximize' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'KeyW' }), { type: 'close-group' });
  assert.equal(matchSplitShortcut({ ...base, code: 'Backslash' }, true), null, '编辑态豁免');
  assert.equal(matchSplitShortcut({ ...base, code: 'Backslash', isComposing: true }, false), null, '组字态豁免');
  assert.equal(matchSplitShortcut({ key: 'ArrowLeft', code: 'ArrowLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, true), null, '输入框内 Option+方向键跳词保持豁免');

  // 固定看板（activeId=''）按 Option+W 不触发关闭；输入框编辑态按 Option+W 直接关闭当前签
  const tabs = [T('t1'), T('t2')];
  const wEvt = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  assert.equal(matchTabShortcut(wEvt, tabs, '', true, false), null, '看板不被 Option+W 关闭');
  assert.deepEqual(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true), { type: 'close', tab: T('t1') }, '输入框聚焦时 Option+W 关闭当前签');
  assert.equal(matchTabShortcut({ ...wEvt, isComposing: true }, tabs, 'topic:t1', true, true), null, '输入法组字期豁免');

  // 单屏 / 分屏（含副窗格焦点、看板窗格）与专项子页的激活工作签解析
  const twoPanes = [
    { id: 'g1', target: { kind: 'topic', key: 't1' } },
    { id: 'g2', target: { kind: 'project', key: 'proj1', sub: '/brief' } },
  ];
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: false, visiblePanes: [], focusedPaneId: 'g1' }), 'topic:t1');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/projects/proj1/brief', inSplitView: false, visiblePanes: [], focusedPaneId: 'g1' }), 'project:proj1');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/', inSplitView: false, visiblePanes: [], focusedPaneId: 'g1' }), 'board');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/settings/general', inSplitView: false, visiblePanes: [], focusedPaneId: 'g1' }), '');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: true, visiblePanes: twoPanes, focusedPaneId: 'g2' }), 'project:proj1');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: true, visiblePanes: twoPanes, focusedPaneId: 'g1', targetPaneId: 'g2' }), 'project:proj1', '焦点落在副窗格输入框时按副窗格关闭');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: true, visiblePanes: [{ id: 'g1', target: { kind: 'board' } }, twoPanes[0]], focusedPaneId: 'g1' }), 'board', '分屏聚焦看板窗格时定位看板签，不误关其他窗格工作签');

  const barSrc = read('cv/PaneTabBar.tsx');
  assert.match(barSrc, /window\.addEventListener\('keydown',\s*onKey,\s*true\)/u, 'PaneShortcuts 必须在捕获阶段拦截 Option+W，防止输入框敲出 ∑');
  assert.match(barSrc, /if\s*\(act\.type === 'close' && editing\)\s*e\.stopPropagation\(\)/u, '输入框聚焦触发关闭时应阻止事件继续落进编辑区');
  assert.match(barSrc, /matchTabShortcut\(e, leafTabs,/u, 'Ctrl+Tab / ⌥1..9 只在事件所在（或聚焦）分组自己的标签里转');
  assert.match(barSrc, /splitAct\.type === 'split-right'[\s\S]*?splitActiveGroupRight\(\)/u);
});

test('强塞凑数、四格模板与旧全局顶栏/36px窗格头/1..4数字角标彻底下线', () => {
  for (const gone of ['smartFillTargets', 'smartRefillOtherPanes', 'smartRefillOtherPanesPure', 'setSplitModePure', 'setSplitMode', 'modePaneCount', 'paneGridPlacement', 'canUseMode', 'closeTabAcrossPanesPure', 'dockTargetToPanePure', 'createInitialSplitState', 'reorderWorkTabs']) {
    assert.equal(gone in SL, false, `splitLayout 不得再导出 ${gone}`);
  }
  for (const rel of ['cv/splitLayout.ts', 'cv/Shell.tsx', 'cv/SplitChrome.tsx', 'cv/PaneTabBar.tsx', 'cv/Sidebar.tsx']) {
    const src = read(rel);
    assert.doesNotMatch(src, /smartFill|smartRefill|SplitSwitcher|split-btn-|setSplitMode|SplitPaneHeader|wt-pidx|sp-idx|side-pane-idx/u, `${rel} 不得残留强塞凑数、四格模板、36px 窗格头或 1..4 数字角标`);
  }
  const shell = read('cv/Shell.tsx');
  assert.doesNotMatch(shell, /for \(const p of [a-zA-Z.]*panes\)[\s\S]{0,200}openWorkTabPermanent/u, 'Shell 不再把窗格内容反向写进常驻签');
  assert.doesNotMatch(shell, /mode-\$\{|paneGridPlacement|paneCornerOf|WorkTabBar|ConnectedSplitPaneHeader/u, '舞台不再套固定网格模板或旧全局顶栏/窗格头');
  assert.match(shell, /cornerOfGroup\(paneState, pane\.id, viewportWidth\)/u, '水印角由二叉树几何决定');
  assert.match(shell, /paneGeometry\(paneState\.root\)/u, '各分组按二叉树几何绝对定位');
  assert.match(shell, /<PaneTabBar/u, '每分组渲染独立 38px PaneTabBar');
  assert.match(shell, /<PaneShortcuts \/>/u, 'Shell 统一挂载一次快捷键');
  assert.match(shell, /<SplitSashes root=\{paneState\.root\}/u);
  const css = read('cv/split-pane.css');
  assert.doesNotMatch(css, /\.sp-stage\.mode-split|\.sp-sw\b|\.sp-hd\b|\.wt-pidx\b|\.sp-idx\b|\.side-pane-idx\b|\.sp-div-c1|\.sp-div-c2|\.sp-div-hr|\.sp-div-cross|--wt-sw-bg/u, '样式不再残留模板网格、四格切换器、旧窗格头与废弃令牌');
  assert.match(css, /--ptb-h:\s*38px;/u, '每窗格标签栏统一高度变量 38px');
  assert.match(css, /\.sp-stage\.is-split > \.kp\[data-sp="1"\]\s*\{[^}]*position:\s*absolute;[^}]*padding-top:\s*var\(--ptb-h\);/u);
});

test('保活池零卸载：分组只换位置不换父节点，标签换组时同一份 DOM 原地挪过去', () => {
  const ka = read('lib/keepAlive.tsx');
  assert.match(ka, /key=\{s\.path\}/u, '静态槽位按路径作 key');
  assert.match(ka, /key=\{`dyn:\$\{slotKey\}`\}/u, '动态槽位按标签作 key，不按分组');
  assert.match(ka, /data-corner=\{slot \? slot\.corner : undefined\}/u, '托管态水印避让读 data-corner');
  assert.match(ka, /style=\{active \? slot\?\.style : undefined\}/u, '位置只经行内样式给到窗格');
  // 同一个标签在劈分、挪组、最大化前后保活槽位 key 不变
  const one = openTabPure(openTabPure(createInitialPaneLayout(), T('a')).state, T('b')).state;
  const slotOf = (st, key) => visiblePanesOf(st, 1440).map((p) => paneSlotKey(p.target)).find((k) => k.endsWith(key));
  const before = slotOf(one, ':b');
  const splitOut = splitActiveRightPure(one);
  assert.equal(slotOf(splitOut, ':b'), before);
  const movedBack = moveTabPure(splitOut, 'topic:b', 'g1');
  assert.equal(slotOf(movedBack, ':b'), before);
  const shell = read('cv/Shell.tsx');
  assert.match(shell, /slotKey: paneSlotKey\(pane\.target\)/u);
  assert.match(shell, /style: view === 'split' \? boxOf\.get\(pane\.id\) : view === 'maximized' \? FULL_BOX : undefined/u);
});

test('v1 → v2 持久化迁移：五种旧模板换成等价二叉树，旧标签一张不丢；坏数据、空存储不抛异常', () => {
  const tabsV1 = JSON.stringify([T('a'), T('b', { preview: true }), { type: 'project', key: 'p' }, T('c'), { type: 'bad', key: 'x' }]);
  // 只有旧标签、没有分屏会话：全部归进一组，补入看板真实标签并停在看板（地址栏随后会把当前页同步进来）
  const onlyTabs = migratePaneLayoutV1(tabsV1, null);
  assert.deepEqual(shape(onlyTabs), [['g1', ['board', 'topic:a', 'topic:b', 'project:p', 'topic:c'], BOARD_TAB_ID]]);
  assert.equal(onlyTabs.root.tabs[2].preview, true, '预览态照搬');
  assertInvariants(onlyTabs);

  const sess = (mode, panes, extra = {}) => JSON.stringify({ mode, split2Dir: extra.split2Dir ?? 'row', panes, focusedPaneId: extra.focused ?? panes[0].id, maximizedPaneId: extra.max ?? null, ratios: extra.ratios ?? { col: 0.5, row: 0.5, rowR: 0.5, cols3: [1 / 3, 1 / 3] } });
  const P = (id, target) => ({ id, target });

  // 双开左右
  const two = migratePaneLayoutV1(tabsV1, sess('split-2', [P('p1', { kind: 'topic', key: 'a' }), P('p2', { kind: 'topic', key: 'c', search: '?seq=4' })], { focused: 'p2', ratios: { col: 0.6, row: 0.5, rowR: 0.5, cols3: [0.33, 0.33] } }));
  assert.equal(two.root.dir, 'row');
  assert.equal(two.root.ratio, 0.6);
  assert.deepEqual(shape(two), [['g1', ['topic:a'], 'topic:a'], ['g2', ['topic:b', 'project:p', 'topic:c'], 'topic:c']], '没上屏的旧标签归进旧版聚焦的那一格');
  assert.equal(two.focusedGroupId, 'g2');
  assert.equal(urlOf(two), '/topics/c?seq=4', '每格停在哪一页（含查询参数）照搬');
  assert.deepEqual(new Set(allTabsOf(two).map(tabId)), new Set(['topic:a', 'topic:b', 'project:p', 'topic:c']), '不丢已开标签');
  // 双开上下
  const col = migratePaneLayoutV1(null, sess('split-2', [P('p1', { kind: 'board' }), P('p2', { kind: 'topic', key: 'z' })], { split2Dir: 'col' }));
  assert.equal(col.root.dir, 'col');
  assert.deepEqual(shape(col), [['g1', ['board'], BOARD_TAB_ID], ['g2', ['topic:z'], 'topic:z']], '看板格补成真实看板签；旧会话里上屏的页即使不在标签栏也补成标签');
  // 主次 1+2：左通高，右侧上下
  const tri = migratePaneLayoutV1(tabsV1, sess('split-3', [P('p1', { kind: 'topic', key: 'a' }), P('p2', { kind: 'board' }), P('p3', { kind: 'project', key: 'p', sub: '/brief' })], { ratios: { col: 0.52, row: 0.5, rowR: 0.4, cols3: [0.33, 0.33] } }));
  assert.equal(tri.root.dir, 'row');
  assert.equal(tri.root.b.dir, 'col');
  assert.equal(tri.root.b.ratio, 0.4);
  assert.equal(paneTargetPath(leafTargetOf(leavesOf(tri.root)[2])), '/projects/p/brief');
  assert.equal(bottomRightGroupIdOf(tri.root), 'g3', '旧版右下格仍是右下角');
  // 三列：第一列 c1，后两列在剩下宽度里按 c2 分
  const cols = migratePaneLayoutV1(null, sess('split-3-cols', [P('p1', { kind: 'topic', key: 'a' }), P('p2', { kind: 'topic', key: 'b' }), P('p3', { kind: 'topic', key: 'c' })], { ratios: { col: 0.5, row: 0.5, rowR: 0.5, cols3: [0.34, 0.33] } }));
  const colGeo = paneGeometry(cols.root).leaves.map((g) => g.rect);
  assert.ok(Math.abs(colGeo[0].w - 0.34) < 1e-6 && Math.abs(colGeo[1].w - 0.33) < 1e-3, '三列宽度照搬');
  // 2×2：旧索引 0 左上、1 右上、2 左下、3 右下
  const four = migratePaneLayoutV1(null, sess('split-4', ['a', 'b', 'c', 'd'].map((k, i) => P(`p${i + 1}`, { kind: 'topic', key: k })), { max: 'p2', focused: 'p2' }));
  const fourGeo = Object.fromEntries(paneGeometry(four.root).leaves.map((g) => [g.id, g.rect]));
  assert.deepEqual([fourGeo.g1.x, fourGeo.g1.y, fourGeo.g2.x, fourGeo.g2.y, fourGeo.g3.x, fourGeo.g3.y, fourGeo.g4.x, fourGeo.g4.y], [0, 0, 0.5, 0, 0, 0.5, 0.5, 0.5]);
  assert.equal(four.maximizedGroupId, 'g2');
  assert.equal(bottomRightGroupIdOf(four.root), 'g4');
  for (const st of [two, col, tri, cols, four]) assertInvariants(st, '迁移结果');

  // 坏数据与空存储：不抛异常
  assert.equal(migratePaneLayoutV1(null, null), null);
  assert.equal(migratePaneLayoutV1('not json', '{bad'), null);
  assert.equal(migratePaneLayoutV1('[]', JSON.stringify({ mode: 'split-2', panes: [] })), null);
  assert.deepEqual(shape(migratePaneLayoutV1(tabsV1, '{bad')), shape(onlyTabs), '分屏会话坏了照样迁移标签');
  const dupTargets = migratePaneLayoutV1(null, sess('split-2', [P('p1', { kind: 'board' }), P('p2', { kind: 'board' })]));
  assert.deepEqual(shape(dupTargets), [['g1', ['board'], BOARD_TAB_ID]], '旧会话里重复的看板只留一格');
});

test('v2 持久化：读取顺序（会话存档 → 本地存档 → v1 升级 → 空白看板）、往返无损与坏数据收口', () => {
  const st = layout(split('s1', 'row', leaf('g1', [T('a'), T('b', { preview: true, title: '临时', route: { search: '?fetch=1' } })], 'topic:b'), leaf('g2', [{ type: 'browser', key: 'w', browser: { url: 'https://example.invalid', controlMode: 'cua' } }])), 'g2', { maximizedGroupId: 'g2' });
  const raw = serializePaneLayout(st);
  const back = parsePaneLayout(raw);
  assert.deepEqual(back, { ...st, flashGroupId: null, flashSeq: 0 });

  const store = (session, local) => ({ session: (k) => session[k] ?? null, local: (k) => local[k] ?? null });
  const v1Tabs = JSON.stringify([T('old')]);
  assert.deepEqual(loadPaneLayout(store({ [PANE_LAYOUT_KEY]: raw }, { [PANE_LAYOUT_KEY]: serializePaneLayout(createInitialPaneLayout(T('other'))) })).state.root, st.root, '本浏览器标签页的会话存档优先');
  const fromLocal = loadPaneLayout(store({}, { [PANE_LAYOUT_KEY]: raw, [WORK_TABS_KEY]: v1Tabs }));
  assert.deepEqual(fromLocal.state.root, st.root, '新开的浏览器标签页沿用本地存档');
  assert.equal(fromLocal.state.maximizedGroupId, null, '新开的浏览器标签页不带最大化');
  const migrated = loadPaneLayout(store({ [SPLIT_SESSION_V1_KEY]: JSON.stringify({ mode: 'single', panes: [{ id: 'p1', target: { kind: 'topic', key: 'old' } }] }) }, { [WORK_TABS_KEY]: v1Tabs }));
  assert.equal(migrated.migrated, true, '只有旧版存储时升级，并标记需要落盘');
  assert.deepEqual(shape(migrated.state), [['g1', ['topic:old'], 'topic:old']]);
  assert.deepEqual(loadPaneLayout(store({}, {})), { state: createInitialPaneLayout(), migrated: false });
  assert.deepEqual(loadPaneLayout(store({ [PANE_LAYOUT_KEY]: '{oops' }, { [PANE_LAYOUT_KEY]: 'null' })).state, createInitialPaneLayout(), '坏数据退回空白看板');

  // 坏掉的 v2：超过 4 格丢多出的，重复标签只留第一次，看板只留一格，空格剪掉，节点 id 坏了重新编号
  const messy = JSON.stringify({
    version: 2,
    root: split('s1', 'row',
      split('s2', 'col', leaf('g1', [T('a')], BOARD_TAB_ID), leaf('g2', [T('a'), T('b')])),
      split('s2', 'col', leaf('g3', [], BOARD_TAB_ID), split('s4', 'row', leaf('g4', [T('c')]), leaf('g5', [T('d')])))),
    focusedGroupId: 'g9',
    maximizedGroupId: 'g9',
  });
  const fixed = parsePaneLayout(messy);
  assertInvariants(fixed, '修过的坏存档');
  assert.ok(leavesOf(fixed.root).length <= 4);
  assert.equal(allTabsOf(fixed).filter((t) => t.key === 'a').length, 1);
  assert.equal(fixed.maximizedGroupId, null);
  assert.equal(parsePaneLayout(JSON.stringify({ version: 1, root: leaf('g1', []) })), null, '不认识的版本返回 null');
  assert.equal(parsePaneLayout(JSON.stringify({ version: 2, root: { type: 'weird' } })), null);
  assert.equal(parsePaneLayout(null), null);
});

test('随机操作序列：每一步后不变量都成立（分组 1..4、标签不重不丢、单签不拆、右下角唯一、几何铺满），存档往返无损', () => {
  const KEYS = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j', 'k', 'l', 'm', 'n', 'o', 'p'];
  const ZONES = ['left', 'right', 'top', 'bottom', 'center'];
  const DIRS = ['left', 'right', 'up', 'down'];
  let ops = 0;
  for (let seed = 1; seed <= 300; seed += 1) {
    const r = rng(seed);
    const pick = (arr) => arr[Math.floor(r() * arr.length)];
    let st = createInitialPaneLayout();
    for (let step = 0; step < 60; step += 1) {
      const leaves = leavesOf(st.root);
      const g = pick(leaves).id;
      const k = pick(KEYS);
      const before = new Set(allTabsOf(st).map(tabId));
      const destLeaf = findLeaf(st.root, g);
      const homeLeaf = leaves.find((l) => l.tabs.some((t) => tabId(t) === `topic:${k}`));
      const op = Math.floor(r() * 17);
      let next = st;
      let keepsTabs = false;
      switch (op) {
        case 0: next = openTabPure(st, T(k), { preview: r() < 0.5 ? true : undefined }).state; break;
        case 1: next = openTabPure(st, T(k), { groupId: g, preview: false }).state; break;
        case 2: next = closeTabPure(st, `topic:${k}`); break;
        case 3: {
          const z = pick(ZONES);
          next = dropOnGroupPure(st, T(k), g, z);
          keepsTabs = before.has(`topic:${k}`) && (z !== 'center' || !destLeaf || homeLeaf?.id === g || destLeaf.tabs.length < MAX_WORK_TABS);
          break;
        }
        case 4:
          next = moveTabPure(st, `topic:${k}`, g, Math.floor(r() * 4));
          keepsTabs = !homeLeaf || homeLeaf.id === g || !destLeaf || destLeaf.tabs.length < MAX_WORK_TABS;
          break;
        case 5: next = splitActiveRightPure(st); keepsTabs = true; break;
        case 6: next = openBesidePure(st, r() < 0.15 ? { kind: 'board' } : { kind: 'topic', key: k }); break;
        case 7: next = mergeGroupPure(st, g); keepsTabs = true; break;
        case 8: next = closeGroupPure(st, g); break;
        case 9: next = moveFocusByDirectionPure(st, pick(DIRS)); keepsTabs = true; break;
        case 10: next = toggleMaximizeGroupPure(st, g); keepsTabs = true; break;
        case 11: next = st.root.type === 'split' ? setSplitRatioPure(st, st.root.id, r()) : st; keepsTabs = true; break;
        case 12: next = openBoardPure(st, { groupId: g, preserveFocus: r() < 0.3 }).state; break;
        case 13: next = pruneGroupTabsPure(st, new Set(KEYS.filter(() => r() < 0.8)), new Set()); break;
        case 14: next = promoteTabPure(st, `topic:${k}`); keepsTabs = true; break;
        case 15: next = closeTabPure(st, BOARD_TAB_ID, g); break;
        default: next = toggleTabPinnedPure(st, r() < 0.2 ? BOARD_TAB_ID : `topic:${k}`); keepsTabs = true; break;
      }
      ops += 1;
      const msg = `seed=${seed} step=${step} op=${op}`;
      assertInvariants(next, msg);
      if (keepsTabs) {
        assert.deepEqual(new Set(allTabsOf(next).map(tabId)), before, `${msg} 挪动类操作不得丢标签或多出标签`);
      }
      // 单签约束：任何只剩 1 张标签的分组，把它拖到自己边缘都不给落位
      for (const l of leavesOf(next.root)) {
        if (l.tabs.length !== 1) continue;
        for (const zone of EDGES) assert.equal(resolveDropPure(next, l.tabs[0], l.id, zone), null, `${msg} 单签 ${l.id} 不得自拆`);
      }
      // 落位预览与真正落下是同一份判断：不亮框的地方松手原样返回
      const probe = T(pick(KEYS));
      const zone = pick(ZONES);
      if (!resolveDropPure(next, probe, g, zone) && findLeaf(next.root, g)) {
        assert.equal(dropOnGroupPure(next, probe, g, zone), next, `${msg} 不能放的地方松手必须原样返回`);
      }
      const roundTrip = parsePaneLayout(serializePaneLayout(next));
      assert.deepEqual(roundTrip.root, next.root, `${msg} 存档往返`);
      assert.equal(roundTrip.focusedGroupId, next.focusedGroupId);
      st = next;
    }
  }
  assert.equal(ops, 300 * 60);
});

test('mentionEnv 按 paneId 严格隔离：卸载或广播互不串扰', () => {
  const env1 = { info: new Map(), summarizer: 'a', canSet: true, setIntegrator: () => undefined, remove: () => undefined };
  const env2 = { info: new Map(), summarizer: 'b', canSet: false, setIntegrator: () => undefined, remove: () => undefined };
  setMentionEnv(env1, 'p1');
  setMentionEnv(env2, 'p2');
  assert.equal(getMentionEnv('p1').summarizer, 'a');
  assert.equal(getMentionEnv('p2').summarizer, 'b');

  const got1 = [];
  const got2 = [];
  const u1 = onMentionRequest((m) => got1.push(m.key), 'p1');
  const u2 = onMentionRequest((m) => got2.push(m.key), 'p2');
  requestMention({ key: 'k1', kind: 'topic', label: 'T1' }, 'p1');
  assert.deepEqual(got1, ['k1']);
  assert.deepEqual(got2, [], '向 p1 插 @ 绝不广播到 p2');

  clearMentionEnv('p1');
  assert.equal(getMentionEnv('p1').summarizer, null);
  assert.equal(getMentionEnv('p2').summarizer, 'b', '卸载 p1 不清空 p2 环境');
  clearMentionEnv('p2');
  u1();
  u2();
});

test('三级轮询控量、多窗格节拍合并、快照 diff 按需刷新与切回前台 150ms 错峰补拉', () => {
  // setPollPages 最紧急胜出
  assert.equal(pickPollPage(['/topics/a', '/']), 'board');
  assert.equal(pickPollPage(['/topics/a', '/settings']), 'conv');
  assert.equal(pickPollPage(['/settings', '/memory']), 'quiet');

  // 三级活跃度间隔
  assert.equal(panePollInterval('focused', true, false), 1000);
  assert.equal(panePollInterval('focused', false, false), 2000);
  assert.equal(panePollInterval('focused', true, true), 2000);
  assert.equal(panePollInterval('focused', false, true), 5000);
  assert.equal(panePollInterval('visible', true, false), UNFOCUSED_POLL_MS);
  assert.ok(UNFOCUSED_POLL_MS >= 2500 && UNFOCUSED_POLL_MS <= 3000);
  assert.equal(panePollInterval('visible', false, false), false, '非聚焦空闲窗格停定时轮询');
  assert.equal(panePollInterval('hidden', true, false), false, '隐藏窗格零轮询');

  // 快照 diff 识别变化话题、负责人与管家
  const prev = makeSnap();
  const next = makeSnap({
    topics: prev.topics.map((t) => (t.key === 't-idle' ? { ...t, updated_at: 9999, ver: 2 } : t)),
  });
  const diff = changedTopicSignals(prev, next);
  assert.deepEqual(diff.topicKeys, ['t-idle']);
  assert.deepEqual(diff.leadProjects, []);
  assert.equal(diff.butlerChanged, false);

  // 切回前台错峰补拉：聚焦格 0ms，其余可见格按 150ms 递增
  const plan = planStaggeredRefetch(['q-focus', 'q-bg1', 'q-bg2', 'q-bg3'], (x) => x === 'q-focus');
  assert.deepEqual(plan, [
    { item: 'q-focus', delayMs: 0 },
    { item: 'q-bg1', delayMs: FOREGROUND_STAGGER_MS },
    { item: 'q-bg2', delayMs: FOREGROUND_STAGGER_MS * 2 },
    { item: 'q-bg3', delayMs: FOREGROUND_STAGGER_MS * 3 },
  ]);
});

test('JumpRail 溢出与宽屏守卫：短对话或窄分屏不画悬空黑横线', () => {
  assert.equal(shouldShowJumpRail(2, { scrollHeight: 500, clientHeight: 500, clientWidth: 1100 }), false, '无溢出短对话不渲染左侧刻度条');
  assert.equal(shouldShowJumpRail(2, { scrollHeight: 500 + JUMP_RAIL_MIN_OVERFLOW, clientHeight: 500, clientWidth: 1100 }), false, '轻微误差不渲染');
  assert.equal(shouldShowJumpRail(4, { scrollHeight: 1600, clientHeight: 600, clientWidth: JUMP_RAIL_MIN_WIDTH - 20 }), false, '窄分屏窗格不渲染以免压正文');
  assert.equal(shouldShowJumpRail(1, { scrollHeight: 1600, clientHeight: 600, clientWidth: 1100 }), false, '少于 2 条不渲染');
  assert.equal(shouldShowJumpRail(3, { scrollHeight: 1600, clientHeight: 600, clientWidth: JUMP_RAIL_MIN_WIDTH }), true, '长对话宽屏正常显示');
});

test('7 类单例清理源码守卫与 split-pane.css 层序/零裸 hex/水印局部避让守卫', () => {
  const conv = read('cv/Conversation.tsx');
  assert.doesNotMatch(conv, /id="a-question"/u, '取消硬编码全局 id="a-question"');
  assert.match(conv, /data-question-anchor="1"/u);
  assert.match(conv, /!paneActive \|\| !pageVisible \|\| !topicUnread \|\| !paneFocused/u, 'seen 严格要求聚焦且前屏');

  const feedScroll = read('cv/useFeedScroll.ts');
  assert.match(feedScroll, /shouldAdvanceReadCursor\(/u, '读游标严格按聚焦门控纯函数判定');
  // 贴底走 followPull：它先按 shouldAutoFollowPull 判跟不跟（非焦点分屏也跟），再看手指按着、惯性没停就等停稳
  assert.match(feedScroll, /F\.followPull\(\{/u, '非焦点分屏贴底自动跟随走纯函数判定');
  assert.match(read('cv/scrollFollow.ts'), /if \(!shouldAutoFollowPull\(p\)\) return 'skip';/u, 'followPull 先过 shouldAutoFollowPull');

  const qs = read('cv/QuickSwitch.tsx');
  assert.match(qs, /data-testid="qs-split-btn"/u);
  assert.match(qs, /旁边打开/u, 'QuickSwitch 行尾按钮与底栏提示应改用「旁边打开」文案');
  assert.match(qs, /e\.altKey && !e\.metaKey/u);

  const css = read('cv/split-pane.css');
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, 'split-pane.css 禁止裸 hex');
  assert.doesNotMatch(css, /--badge-lift|--badge-safe|usePlatformBadge/u);
  assert.doesNotMatch(css, /@media\b/u, 'split-pane.css 不新增 @media 断点，全用 @container pane');
  assert.match(css, /@layer desktop/u);
  assert.match(css, /\[data-corner="bottom-right"\][\s\S]*padding-right:\s*var\(--wm-clear\)/u);
  assert.match(css, /\[data-corner="other"\][\s\S]*padding-right:\s*0/u);
  assert.match(css, /\.side\.a-side\.mini\.split-mini[\s\S]*width:\s*52px/u);
  assert.match(css, /\.ptb\.is-multi:not\(\.is-focused\)\s*\{[^}]*background:\s*var\(--ui-inset\)/u, '非聚焦窗格标签栏应退至 --ui-inset');
  assert.match(css, /\.ptb\.is-multi\.is-focused::before\s*\{[^}]*height:\s*2px;[^}]*background:\s*var\(--ui-brand\)/u, '聚焦窗格标签栏顶沿应轻描 2px --ui-brand 细线');
  assert.match(css, /\.wt-tab\.drop-before::before[\s\S]*background:\s*var\(--ui-brand\)/u, '标签栏内应渲染 2px 品牌插入线');
  assert.match(css, /\.wt-tab\.drop-after::before[\s\S]*background:\s*var\(--ui-brand\)/u);
  const moreMenu = read('cv/SplitPaneMoreMenu.tsx');
  assert.match(moreMenu, /id: 'chat', sub: '', label: '对话'[\s\S]*id: 'brief', sub: '\/brief', label: '简报'[\s\S]*id: 'memory', sub: '\/memory', label: '记忆'/u);
  assert.doesNotMatch(moreMenu, /id: 'rail'/u, '专项视图统一为 3 页签，不再保留独立 rail 页签');
});

test('分屏窗格路由 1 帧过渡隔离：切焦或点顶栏标签时绝不把错配顶层 loc 传进另一页', async () => {
  const splitMod = await import('../client/src/cv/splitLayout.ts');
  assert.equal(typeof splitMod.resolvePaneLocation, 'function', 'splitLayout 必须导出 resolvePaneLocation');

  const p1 = { id: 'p1', target: { kind: 'topic', key: 't-demo' } };
  const p2 = { id: 'p2', target: { kind: 'project', key: 'p-alpha' } };
  const p2Brief = { id: 'p2', target: { kind: 'project', key: 'p-alpha', sub: '/brief' } };
  const p1Query = { id: 'p1', target: { kind: 'topic', key: 't-demo', search: '?seq=3' } };
  const cache = new Map();

  // 场景 A：点右格窗格 2，focusedPaneId 已切 p2，但顶层 loc 仍停留在 /topics/t-demo
  const staleTopicLoc = { pathname: '/topics/t-demo', search: '', hash: '', state: null, key: 'k-topic' };
  const locForP2 = splitMod.resolvePaneLocation(p2, 'p2', staleTopicLoc, cache);
  assert.equal(locForP2.pathname, '/projects/p-alpha', '点右格 1 帧过渡期内 p2 必须保持自己的专项路径');
  assert.notEqual(locForP2, staleTopicLoc);
  assert.equal(splitMod.resolvePaneLocation(p2, 'p2', staleTopicLoc, cache), locForP2, '同一目标必须复用缓存对象保持引用稳定');

  // 场景 B：点顶栏标签 2，顶层 loc 已切 /projects/p-alpha，但 focusedPaneId 仍在 p1
  const newProjLoc = { pathname: '/projects/p-alpha', search: '', hash: '', state: null, key: 'k-proj' };
  const locForP1 = splitMod.resolvePaneLocation(p1, 'p1', newProjLoc, cache);
  assert.equal(locForP1.pathname, '/topics/t-demo', '点顶栏标签 1 帧过渡期内 p1 必须保持自己的话题路径');
  assert.notEqual(locForP1, newProjLoc);

  // 场景 C：pathname 一致但 search 不一致时也不透传顶层 loc
  const otherSearchLoc = { pathname: '/topics/t-demo', search: '?seq=9', hash: '', state: null, key: 'k-q9' };
  const locForP1Q = splitMod.resolvePaneLocation(p1Query, 'p1', otherSearchLoc, cache);
  assert.equal(locForP1Q.pathname, '/topics/t-demo');
  assert.equal(locForP1Q.search, '?seq=3');
  assert.notEqual(locForP1Q, otherSearchLoc);

  // 场景 D：聚焦且 pathname/search 均一致时直接复用顶层 loc（保留 hash/key）
  const matchedBriefLoc = { pathname: '/projects/p-alpha/brief', search: '', hash: '#bo-timeline', state: null, key: 'k-brief' };
  assert.equal(splitMod.resolvePaneLocation(p2Brief, 'p2', matchedBriefLoc, cache), matchedBriefLoc);

  // 场景 E：非聚焦格不透传顶层 loc
  const nonFocusedLoc = splitMod.resolvePaneLocation(p2Brief, 'p1', matchedBriefLoc, cache);
  assert.notEqual(nonFocusedLoc, matchedBriefLoc);
  assert.equal(nonFocusedLoc.pathname, '/projects/p-alpha/brief');

  // Shell.tsx 必须接入 resolvePaneLocation，不能仅凭 pane.id === paneState.focusedGroupId 透传 loc
  const shell = read('cv/Shell.tsx');
  assert.doesNotMatch(shell, /if\s*\(\s*pane\.id\s*===\s*paneState\.focusedGroupId\s*\)\s*return\s+loc\s*;/u);
  assert.match(shell, /resolvePaneLocation\s*\(\s*pane,\s*paneState\.focusedGroupId,\s*loc,\s*paneLocCache\.current\s*\)/u);
});

test('ProjectPage 与 TopicPage 跨路由防御：非本页路径绝不误触发跳回看板 /', async () => {
  const projMod = await import('../client/src/cv/projectData.ts');
  const topicMod = await import('../client/src/cv/topicSlot.ts');
  assert.equal(typeof projMod.projectKeyOfPath, 'function', 'projectData 必须导出 projectKeyOfPath');
  assert.equal(typeof topicMod.shouldTreatTopicMissing, 'function', 'topicSlot 必须导出 shouldTreatTopicMissing');

  // 专项路径解析：仅 /projects/<非空key> 才解出 key，绝不把话题或根路径当作专项 key
  assert.equal(projMod.projectKeyOfPath('/projects/p-alpha'), 'p-alpha');
  assert.equal(projMod.projectKeyOfPath('/projects/p-alpha/brief'), 'p-alpha');
  assert.equal(projMod.projectKeyOfPath('/topics/t-demo'), '');
  assert.equal(projMod.projectKeyOfPath('/projects/'), '');
  assert.equal(projMod.projectKeyOfPath('/'), '');

  // 话题路径缺失判定
  const baseTopicCheck = {
    hasTopic: false,
    snapReady: true,
    snapLive: true,
    fetchWanted: false,
    turnsLoading: false,
    turnsError: false,
    hasTurnsTopic: false,
  };
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/projects/p-alpha' }), false, '专项路径传进话题页绝不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/' }), false, '看板路径传进话题页绝不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/topics/' }), false, '空 key 话题路径绝不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/topics/t-gone', fetchWanted: true }), false, '?fetch=1 取回归档话题时不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/topics/t-gone' }), true, '线上确认话题不存在时才判缺失');

  // 源码守卫：ProjectPage 不再混入顶层 useParams().key，且在 !rawProj 跳转前以 !key 早返回拦截非专项路径
  const projSrc = read('cv/ProjectPage.tsx');
  assert.doesNotMatch(projSrc, /useParams\s*\(/u, 'ProjectPage 禁止读顶层 useParams 混入话题 key');
  assert.match(projSrc, /const key:\s*string\s*=\s*projectKeyOfPath\(loc\.pathname\);/u);
  const guardPos = projSrc.indexOf('if (!key) return null;');
  const navPos = projSrc.indexOf('if (!rawProj)');
  assert.ok(guardPos > 0 && navPos > guardPos, 'ProjectPage 必须在 !rawProj 跳转之前拦截空 key');

  const topicSrc = read('cv/TopicPage.tsx');
  assert.match(topicSrc, /shouldTreatTopicMissing\s*\(/u);
  assert.match(topicSrc, /if\s*\(\s*!key\s*\)\s*return\s+null\s*;/u);
});

test('PaneTabBar 切签、单签隐藏拆分钮、Base UI 右键菜单、browser 标签预留与标签栏插入线拖拽', () => {
  const barSrc = read('cv/PaneTabBar.tsx');
  assert.match(barSrc, /openTargetInGroup\(target, \{ groupId: leaf\.id/u, '点击本组标签应直接切到该组目标并同步聚焦');
  assert.match(barSrc, /focusPaneGroup\(leaf\.id\)/u, '点击非聚焦窗格标签栏空位直接切焦');
  assert.match(barSrc, /canSplitGroup && activeTab \?/u, '单签或满 4 格时隐藏右端向右拆分图标');
  assert.match(barSrc, /data-testid="pane-tab-ctx-menu"/u, '标签右键菜单使用 Base UI Menu');
  assert.match(barSrc, /tb\.type === 'browser'/u, '标签栏须支持 browser 预留类型渲染');
  assert.match(barSrc, /wt-kind-pill/u, 'browser 标签须带 CUA / 网页模式胶囊');

  // dropOnTabBarPure：同组精确换位、原地相邻不触发、跨组按缝隙插入、侧栏新项按缝隙常驻插入
  const s0 = layout(split('s1', 'row', leaf('g1', [T('a'), T('b'), T('c')], 'topic:a'), leaf('g2', [T('d')], 'topic:d')), 'g1');
  assert.equal(dropOnTabBarPure(s0, T('a'), 'g1', 0), s0, '拖到自己左侧缝隙无操作');
  assert.equal(dropOnTabBarPure(s0, T('a'), 'g1', 1), s0, '拖到自己右侧缝隙无操作');
  const reordered = dropOnTabBarPure(s0, T('a'), 'g1', 2);
  assert.deepEqual(findLeaf(reordered.root, 'g1').tabs.map(tabId), ['topic:b', 'topic:a', 'topic:c'], 'a 拖到 b 后落到索引 1');
  const movedEnd = dropOnTabBarPure(s0, T('c'), 'g1', 0);
  assert.deepEqual(findLeaf(movedEnd.root, 'g1').tabs.map(tabId), ['topic:c', 'topic:a', 'topic:b'], 'c 拖到最前落到索引 0');
  const across = dropOnTabBarPure(s0, T('b', { preview: true }), 'g2', 0);
  assert.deepEqual(findLeaf(across.root, 'g1').tabs.map(tabId), ['topic:a', 'topic:c']);
  assert.deepEqual(findLeaf(across.root, 'g2').tabs.map(tabId), ['topic:b', 'topic:d']);
  assert.equal(findLeaf(across.root, 'g2').tabs[0].preview, undefined, '跨组移入自动转正');
  assert.equal(across.focusedGroupId, 'g2');
  const fromSide = dropOnTabBarPure(s0, T('e'), 'g2', 0);
  assert.deepEqual(findLeaf(fromSide.root, 'g2').tabs.map(tabId), ['topic:e', 'topic:d'], '侧栏新项可插到目标组标签栏开头');
  assertInvariants(reordered);
  assertInvariants(across);
  assertInvariants(fromSide);
});

test('分屏态关签在所在分组内收尾（不再从别处顺补无关页），双击标签只转正不关闭', () => {
  const st = layout(split('s1', 'row', leaf('g1', [T('t1')]), leaf('g2', [T('t2', { preview: true }), T('t3')], 'topic:t2')), 'g2');
  // 关掉 g2 的当前预览签：g2 切到组内相邻的 t3，双开保持
  const filled = closeTabPure(st, 'topic:t2');
  assert.deepEqual(shape(filled), [['g1', ['topic:t1'], 'topic:t1'], ['g2', ['topic:t3'], 'topic:t3']]);
  // 再关 t3：g2 拿空合拢回单屏，绝不从别处挑页面补进来
  const shrunk = closeTabPure(filled, 'topic:t3');
  assert.deepEqual(shape(shrunk), [['g1', ['topic:t1'], 'topic:t1']]);
  assert.equal(shrunk.focusedGroupId, 'g1');
  // 关掉另一组不在屏的后台标签：只动那一组，焦点与布局不变
  const bg = closeTabPure(st, 'topic:t3');
  assert.equal(bg.focusedGroupId, 'g2');
  assert.equal(leavesOf(bg.root).length, 2);

  // 源码守卫：双击回调只转正，不再关闭
  const barSrc = read('cv/PaneTabBar.tsx');
  const dbl = barSrc.match(/const onDoubleClickTab = \(tb: WorkTab, e: React\.MouseEvent\): void => \{[\s\S]*?\n\s*\};/u);
  assert.ok(dbl, 'PaneTabBar 应保留 onDoubleClickTab');
  assert.match(dbl[0], /promoteWorkTab\(tb\);/u);
  assert.doesNotMatch(dbl[0], /closeTabSynced|closePaneTab/u);
  assert.match(barSrc, /const closeTabSynced = useCallback\(\(id: string\): void => \{\s*syncSplitUrl\(closePaneTab\(id, leaf\.id\), multiGroup\);/u, '关签交给分组状态机、地址栏跟聚焦分组走');
});

test('非焦点底贴分屏自动跟随（S8）：在屏停底继续跟新输出，已读游标严格只归聚焦格', () => {
  assert.equal(shouldAutoFollowPull({ restored: true, follow: true, paneActive: true }), true, '在屏且停在底部时应跟随（不要求 paneFocused）');
  assert.equal(shouldAutoFollowPull({ restored: true, follow: false, paneActive: true }), false, '用户上翻看历史后不强拉');
  assert.equal(shouldAutoFollowPull({ restored: true, follow: true, paneActive: false }), false, '保活隐藏格不拉滚动条');
  assert.equal(shouldAutoFollowPull({ restored: false, follow: true, paneActive: true }), false, '尚未恢复定位前不提前拉底');

  assert.equal(shouldAdvanceReadCursor({ pageVisible: true, paneActive: true, paneFocused: true }), true);
  assert.equal(shouldAdvanceReadCursor({ pageVisible: true, paneActive: true, paneFocused: false }), false, '非聚焦格绝不推进读游标');
  assert.equal(shouldAdvanceReadCursor({ pageVisible: false, paneActive: true, paneFocused: true }), false, '后台标签页不推进读游标');
  assert.equal(shouldAdvanceReadCursor({ pageVisible: true, paneActive: false, paneFocused: true }), false, '保活隐藏格不推进读游标');
});

test('分屏路由保留 query 与 hash（#13）：管家、专项与话题往返解析/反序列化/隔离 location 零丢失', () => {
  const b = parsePaneTarget('/butler?seq=18#m-18');
  assert.deepEqual(b, { kind: 'butler', search: '?seq=18', hash: '#m-18' });
  assert.equal(paneTargetPath(b), '/butler?seq=18#m-18');
  assert.equal(paneTargetSearch(b), '?seq=18');
  assert.equal(paneTargetHash(b), '#m-18');
  assert.deepEqual(parseTargetObj(b), b);

  const p = parsePaneTarget('/projects/p-alpha/brief', '?turn=5', '#bo-timeline');
  assert.deepEqual(p, { kind: 'project', key: 'p-alpha', sub: '/brief', search: '?turn=5', hash: '#bo-timeline' });
  assert.equal(paneTargetPath(p), '/projects/p-alpha/brief?turn=5#bo-timeline');
  assert.deepEqual(parseTargetObj(p), p);

  const cache = new Map();
  const topLoc = { pathname: '/topics/t-1', search: '', hash: '', state: null, key: 'top' };
  const loc1 = resolvePaneLocation({ id: 'p2', target: p }, 'p1', topLoc, cache);
  const loc2 = resolvePaneLocation({ id: 'p2', target: { ...p, search: '?turn=6' } }, 'p1', topLoc, cache);
  assert.equal(loc1.search, '?turn=5');
  assert.equal(loc1.hash, '#bo-timeline');
  assert.notEqual(loc1.key, loc2.key, '不同 query 参数的合成 location key 必须区分');
});

test('分屏非焦点静默替换（#14）与归档保活豁免（#15）：不抢焦点、不误删后台取回中的归档话题', () => {
  const st = layout(split('s1', 'row', leaf('g1', [T('t1')]), leaf('g2', [T('t-old', { route: { search: '?fetch=1' } })])), 'g1');

  // #15：顶层在 t1（无 fetch），非聚焦组 g2 正在 ?fetch=1 取回 t-old，另有一个后台请求 t-bg
  const keep = collectFetchingTopicKeys('/topics/t1', '', allTabsOf(st), new Set(['t-bg']));
  assert.ok(keep?.has('t-old') && keep?.has('t-bg'));
  const pruned = pruneGroupTabsPure(st, new Set(['t1']), new Set(), keep, true);
  assert.equal(pruned, st, '非聚焦组正在取回的归档话题不得被快照裁剪');
  const prunedTabs = pruneTabs([T('t1'), T('t-old'), T('t-gone')], new Set(['t1']), new Set(), keep, true);
  assert.deepEqual(prunedTabs.map((t) => t.key), ['t1', 't-old']);

  // #14：非聚焦组 g2 取回完毕去掉 ?fetch=1，preserveFocus=true 原地更新 g2 且不抢 g1 焦点
  const silent = openTargetPure(st, { kind: 'topic', key: 't-old' }, { groupId: 'g2', preserveFocus: true, flash: false }).state;
  assert.equal(silent.focusedGroupId, 'g1', '非聚焦组静默替换绝不抢焦点');
  assert.equal(paneTargetSearch(leafTargetOf(findLeaf(silent.root, 'g2'))), '');

  // #14：g1 已是看板，非聚焦组 g2 缺失话题静默回退 '/' 时直接关掉那一页（g2 合拢），不产生双看板或抢焦点
  const boardAndGone = layout(split('s1', 'row', leaf('g1', [], BOARD_TAB_ID), leaf('g2', [T('t-gone')])), 'g1');
  const fallback = openTargetPure(boardAndGone, { kind: 'board' }, { groupId: 'g2', preserveFocus: true, flash: false }).state;
  assert.deepEqual(shape(fallback), [['g1', [], BOARD_TAB_ID]]);
  assert.equal(fallback.focusedGroupId, 'g1');
});

test('批量关闭标签同步分组（#16）与单屏最大化防卡死（#18）', () => {
  const st = layout(split('s1', 'row', leaf('g1', [T('t1'), T('t4')]), split('s2', 'col', leaf('g2', [T('t2')]), leaf('g3', [T('t3')]))), 'g2', { maximizedGroupId: 'g1' });
  // 关闭其他（只留 t1）：g2、g3 拿空合拢回单屏，maximizedGroupId 归零不死锁
  const closeOthers = closeTabsPure(st, ['topic:t2', 'topic:t3', 'topic:t4']);
  assert.deepEqual(shape(closeOthers), [['g1', ['topic:t1'], 'topic:t1']]);
  assert.equal(closeOthers.maximizedGroupId, null, '收缩回单屏必须清空 maximizedGroupId');
  // 关闭右侧（关掉 t3、t4）：g3 合拢，剩双开
  const closeRight = closeTabsPure(st, ['topic:t3', 'topic:t4']);
  assert.deepEqual(shape(closeRight), [['g1', ['topic:t1'], 'topic:t1'], ['g2', ['topic:t2'], 'topic:t2']]);
  // 关闭全部：退回单屏看板（保留真实看板标签）
  const closeAll = closeTabsPure(st, ['topic:t1', 'topic:t2', 'topic:t3', 'topic:t4']);
  assert.equal(urlOf(closeAll), '/');
  assert.equal(closeAll.maximizedGroupId, null);
  assert.deepEqual(allTabsOf(closeAll).map(tabId), ['board']);

  // #18：快照清理与反序列化收缩为单屏时必须清除 maximizedGroupId
  const pruned = pruneGroupTabsPure(st, new Set(['t1']), new Set(), undefined, true);
  assert.equal(leavesOf(pruned.root).length, 1);
  assert.equal(pruned.maximizedGroupId, null, '裁剪回单屏绝不残留 maximizedGroupId');
  const restoredSingle = parsePaneLayout(JSON.stringify({ version: 2, root: leaf('g1', [T('t1')]), focusedGroupId: 'g1', maximizedGroupId: 'g1' }));
  assert.equal(restoredSingle?.maximizedGroupId, null, '反序列化单组状态绝不带入 maximizedGroupId');
});

test('跨平台 Alt+方向键防劫持（#17）与程序滚动不误转正预览签（#19）', () => {
  const bareAltLeft = { key: 'ArrowLeft', code: 'ArrowLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  const shiftAltLeft = { key: 'ArrowLeft', code: 'ArrowLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: true };
  assert.deepEqual(matchSplitShortcut(bareAltLeft, false, true), { type: 'focus-dir', dir: 'left' }, 'macOS Option+← 切焦');
  assert.equal(matchSplitShortcut(bareAltLeft, false, false), null, 'Win/Linux 裸 Alt+← 放行给浏览器后退');
  assert.deepEqual(matchSplitShortcut(shiftAltLeft, false, false), { type: 'focus-dir', dir: 'left' }, 'Win/Linux 用 Alt+Shift+← 切焦');

  // #19：自动贴底/续载等程序滚动（即使在进页 5 秒后）绝不误转正预览签；真实用户输入 + >40px 才转正
  const tracker = createPreviewScrollTracker(40, 800);
  const scroller = {};
  assert.equal(tracker.onScroll(scroller, 0, 1000), false);
  assert.equal(tracker.onScroll(scroller, 600, 6000), false, '5 秒后程序自动滚到底绝不误转正');
  tracker.markUserInput(6100, scroller, 600);
  assert.equal(tracker.onScroll(scroller, 580, 6200), false, '滚动不足 40px 暂不转正');
  assert.equal(tracker.onScroll(scroller, 520, 6300), true, '用户主动滚动超过 40px 才转正');
  assert.equal(tracker.onScroll(scroller, 100, 8000), false, '超出用户输入时间窗后的程序滚动只刷新基准不转正');
});

test('分屏 36px 窗格头「⋯」更多菜单能力判定（1B）', () => {
  assert.equal(paneMoreCapabilities({ kind: 'board' }).showButton, false, '看板窗格不画更多按钮');
  assert.equal(paneMoreCapabilities({ kind: 'topic', hasTarget: false }).showButton, false, '未加载出话题实体时不画更多按钮');

  const topicCaps = paneMoreCapabilities({
    kind: 'topic',
    hasTarget: true,
    hasDrawer: true,
    hasHeadAction: true,
    canPin: true,
    canRename: true,
    canOpenProject: true,
    hasFeishuUrl: true,
    hasSession: true,
    canCopyLink: true,
  });
  assert.equal(topicCaps.showButton, true);
  for (const need of ['headAction', 'drawer', 'pin', 'rename', 'toProject', 'openFeishu', 'session', 'copyLink']) {
    assert.ok(topicCaps.items.includes(need), `话题更多菜单应包含 ${need}`);
  }

  const projCaps = paneMoreCapabilities({
    kind: 'project',
    hasTarget: true,
    canNewTopic: true,
    canRename: true,
    canAvatar: true,
    hasSession: true,
    hasProjectOps: true,
    canCopyLink: true,
  });
  assert.equal(projCaps.showButton, true);
  for (const need of ['newTopic', 'rename', 'avatar', 'session', 'projectOps', 'copyLink']) {
    assert.ok(projCaps.items.includes(need), `专项更多菜单应包含 ${need}`);
  }

  const butlerCaps = paneMoreCapabilities({
    kind: 'butler',
    hasMembers: true,
    canNewTopic: true,
    hasSession: true,
    canCopyLink: true,
  });
  assert.equal(butlerCaps.showButton, true);
  for (const need of ['members', 'newTopic', 'session', 'copyLink']) {
    assert.ok(butlerCaps.items.includes(need), `管家更多菜单应包含 ${need}`);
  }
});

test('一次性深链参数（?seq/?turn/?switch/?collab）消费后静默清理：分屏切焦不再重复跳楼或重弹换模型面板', () => {
  // 精准剥离一次性参数，保留非一次性参数（rail/f）与 hash
  assert.equal(
    stripOneShotSearchParams({ pathname: '/topics/t1', search: '?seq=12&rail=files', hash: '#m-12' }, ['seq', 'turn']),
    '/topics/t1?rail=files#m-12',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/topics/t1', search: '?turn=t1:3&seq=3', hash: '' }, ['seq', 'turn']),
    '/topics/t1',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/projects/p1/chat', search: '?switch=1&f=open', hash: '' }, ['switch']),
    '/projects/p1/chat?f=open',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/butler', search: '?collab=c9', hash: '' }, ['collab']),
    '/butler',
  );
  // 不含目标参数时返回 null，避免无意义 replace 循环
  assert.equal(stripOneShotSearchParams({ pathname: '/topics/t1', search: '?rail=files', hash: '' }, ['seq', 'turn']), null);
  assert.equal(stripOneShotSearchParams({ pathname: '/topics/t1', search: '', hash: '' }, ['switch']), null);

  // 分屏双开演练：g1 带 ?seq=12&switch=1 打开，消费并静默 replace 清理后，切焦 g2 再切回 g1 时 location.search 为空
  const s0 = layout(split('s1', 'row', leaf('g1', [T('t1', { route: { search: '?seq=12&switch=1' } })]), leaf('g2', [T('t2')])), 'g1');
  const cache = new Map();
  const topLoc1 = { pathname: '/topics/t1', search: '?seq=12&switch=1', hash: '', state: null, key: 'k-1' };
  const p1InitialLoc = resolvePaneLocation(visiblePanesOf(s0)[0], 'g1', topLoc1, cache);
  const afterSeq = stripOneShotSearchParams(p1InitialLoc, ['seq', 'turn']);
  assert.equal(afterSeq, '/topics/t1?switch=1');
  const tAfterSeq = parsePaneTarget('/topics/t1', '?switch=1');
  assert.ok(tAfterSeq);
  const s1 = openTargetPure(s0, tAfterSeq, { groupId: 'g1', preserveFocus: true, flash: false }).state;
  const afterSwitch = stripOneShotSearchParams({ pathname: '/topics/t1', search: paneTargetSearch(visiblePanesOf(s1)[0].target), hash: '' }, ['switch']);
  assert.equal(afterSwitch, '/topics/t1');
  const tClean = parsePaneTarget('/topics/t1');
  assert.ok(tClean);
  const s2 = openTargetPure(s1, tClean, { groupId: 'g1', preserveFocus: true, flash: false }).state;

  // 切焦到 g2 再切回 g1，g1 不再携带 ?seq 或 ?switch
  const focusedP2 = openTargetPure(s2, { kind: 'topic', key: 't2' }).state;
  assert.equal(focusedP2.focusedGroupId, 'g2');
  const backP1 = openTargetPure(focusedP2, { kind: 'topic', key: 't1' }).state;
  assert.equal(backP1.focusedGroupId, 'g1');
  assert.equal(paneTargetSearch(visiblePanesOf(backP1)[0].target), '');
  const backLoc = resolvePaneLocation(visiblePanesOf(backP1)[0], 'g1', { pathname: '/topics/t1', search: '', hash: '', state: null, key: 'k-back' }, cache);
  assert.equal(backLoc.search, '');

  // 接线与预览签不误转正守卫
  const fw = read('cv/useFeedWindow.ts');
  assert.match(fw, /stripOneShotSearchParams\(location,\s*\['seq',\s*'turn'\]\)/u);
  assert.match(fw, /stripOneShotSearchParams\(location,\s*\['collab'\]\)/u);
  assert.match(fw, /paneNavRef\.current\(cleanUrl,\s*\{\s*replace:\s*true\s*\}\)/u);
  const cfg = read('cv/ConfigBar.tsx');
  assert.match(cfg, /stripOneShotSearchParams\(loc,\s*\['switch'\]\)/u);
  assert.match(cfg, /paneNav\(cleanUrl,\s*\{\s*replace:\s*true\s*\}\)/u);
  const shell = read('cv/Shell.tsx');
  assert.match(shell, /const samePaneTarget:\s*boolean\s*=\s*paneTargetId\(target\)\s*===\s*paneTargetId\(pane\.target\);/u);
  assert.match(shell, /if\s*\(wt && !\(samePaneTarget && options\?\.replace\)\)\s*openWorkTabPermanent\(wt\);/u, '同目标静默 replace 清理 query 不得把预览签误转正');
});

test('SplitPaneMoreMenu 键盘漫游、焦点回落与菜单区防穿透双击最大化', () => {
  // 键盘漫游纯函数：上下回绕、Home/End、首入聚焦与空列表安全
  assert.equal(nextMenuFocusIndex(-1, 4, 'ArrowDown'), 0);
  assert.equal(nextMenuFocusIndex(-1, 4, 'ArrowUp'), 3);
  assert.equal(nextMenuFocusIndex(0, 4, 'ArrowDown'), 1);
  assert.equal(nextMenuFocusIndex(3, 4, 'ArrowDown'), 0);
  assert.equal(nextMenuFocusIndex(0, 4, 'ArrowUp'), 3);
  assert.equal(nextMenuFocusIndex(2, 4, 'Home'), 0);
  assert.equal(nextMenuFocusIndex(1, 4, 'End'), 3);
  assert.equal(nextMenuFocusIndex(1, 4, 'Enter'), null);
  assert.equal(nextMenuFocusIndex(0, 0, 'ArrowDown'), null);

  // SplitPaneMoreMenu 键盘漫游、专项视图切换与防穿透守卫
  const menu = read('cv/SplitPaneMoreMenu.tsx');
  assert.match(menu, /nextMenuFocusIndex\(/u, '菜单必须用 nextMenuFocusIndex 驱动上下键与 Home/End 漫游');
  assert.match(menu, /onKeyDown=\{onPopKeyDown\}/u, '菜单容器绑定键盘漫游监听');
  assert.match(menu, /if \(e\.key === 'Escape'\)[\s\S]{0,120}close\(\{\s*restoreFocus:\s*true\s*\}\)/u, 'Esc 关闭菜单并将焦点交回触发按钮');
  assert.match(menu, /if \(e\.key === 'Tab'\)[\s\S]{0,120}close\(\{\s*restoreFocus:\s*true\s*\}\)/u, 'Tab 关闭菜单并将焦点交回触发按钮');
  assert.match(menu, /openRef\.current = false;/u, '外部点击同步置位避免 blur 抢焦');
  assert.match(menu, /onDoubleClick=\{\(e: React\.MouseEvent\) => e\.stopPropagation\(\)\}/u, '触发钮与菜单根容器均阻断双击冒泡防窗格最大化');
  assert.match(menu, /className="sp-more-subtabs"/u, '分屏更多菜单应内置专项三视图切换');
  assert.match(menu, /data-testid="split-more-merge-group"/u, '分屏更多菜单应提供合并到相邻窗格');
});

test('弹层与模态框内聚焦输入框按 Option+W 不误关底层工作签，正文输入框仍正常响应', () => {
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
  ];
  const wEvt = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  const tab1Evt = { key: '¡', code: 'Digit1', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };

  // 模拟弹层内与普通页面内元素
  const makeTarget = (matchedSelector) => ({
    closest: (sel) => (matchedSelector && sel.includes(matchedSelector) ? {} : null),
  });
  assert.equal(isInModalOverlay(makeTarget('[role="dialog"]')), true);
  assert.equal(isInModalOverlay(makeTarget('[aria-modal="true"]')), true);
  assert.equal(isInModalOverlay(makeTarget('[role="alertdialog"]')), true);
  assert.equal(isInModalOverlay(makeTarget('[role="menu"]')), true);
  assert.equal(isInModalOverlay(makeTarget('.sp-more-pop')), true);
  assert.equal(isInModalOverlay(makeTarget('[data-radix-popper-content-wrapper]')), true);
  assert.equal(isInModalOverlay(makeTarget('.lb')), true);
  assert.equal(isInModalOverlay(makeTarget(null)), false);
  assert.equal(isInModalOverlay(null), false);

  // 弹层内输入框按 Option+W / Option+1 一律拦截放行，不误关底层工作签
  assert.equal(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, true), null, '弹层输入框内 Option+W 不关闭底层标签');
  assert.equal(matchTabShortcut(tab1Evt, tabs, 'topic:t1', true, false, true), null, '弹层打开时 Option+数字不切底层标签');
  // 正常话题正文输入框（非弹层）仍照常关闭当前工作签
  assert.deepEqual(
    matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, false),
    { type: 'close', tab: { type: 'topic', key: 't1' } },
  );

  // PaneShortcuts 接线守卫
  const bar = read('cv/PaneTabBar.tsx');
  assert.match(bar, /const inOverlay:\s*boolean\s*=\s*isInModalOverlay\(e\.target,\s*document\)\s*\|\|\s*isInModalOverlay\(document\.activeElement\);/u);
  assert.match(bar, /if \(inOverlay\) return;/u, '弹层打开或聚焦其中时提前拦截分屏与标签快捷键');
  assert.match(bar, /matchTabShortcut\(e,\s*leafTabs,\s*shortcutActiveId,\s*mac,\s*editing,\s*inOverlay\)/u);
});

test('保活隐藏页与 inert/aria-hidden 内的确认框或抽屉不锁死当前页快捷键，当前可见模态弹层仍拦截 Option+W', () => {
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
  ];
  const wEvt = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  const tab2Evt = { key: '™', code: 'Digit2', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };

  // 最小 DOM 树模拟器：真实支持 closest、getAttribute、querySelector 与 querySelectorAll
  const matchesSingle = (node, sel) => {
    const s = sel.trim();
    if (!s) return false;
    if (s.startsWith('.')) return (node.classes ?? []).includes(s.slice(1));
    const attr = /^\[([^=\]]+)(?:="([^"]*)")?\]$/u.exec(s);
    if (attr) {
      const val = node.attrs?.[attr[1]];
      if (attr[2] === undefined) return val !== undefined && val !== null;
      return val === attr[2];
    }
    return false;
  };
  const matchesAny = (node, selectorList) => selectorList.split(',').some((s) => matchesSingle(node, s));
  const mkNode = ({ classes = [], attrs = {}, hidden = false, inert = false } = {}, children = []) => {
    const node = {
      classes,
      attrs: { ...(inert ? { inert: '' } : {}), ...attrs },
      hidden,
      inert,
      parent: null,
      children,
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      },
      closest(sel) {
        let cur = this;
        while (cur) {
          if (matchesAny(cur, sel)) return cur;
          cur = cur.parent;
        }
        return null;
      },
    };
    for (const c of children) c.parent = node;
    return node;
  };
  const mkDoc = (root) => {
    const walk = (n, out) => {
      out.push(n);
      for (const c of n.children) walk(c, out);
    };
    const all = [];
    walk(root, all);
    return {
      querySelector: (sel) => all.find((n) => matchesAny(n, sel)) ?? null,
      querySelectorAll: (sel) => all.filter((n) => matchesAny(n, sel)),
    };
  };

  // 场景 1：保活隐藏页（.kp-off + inert + aria-hidden）里留着未点掉的停止确认与抽屉，当前可见页按键不受影响
  const hiddenConfirm = mkNode({ attrs: { role: 'alertdialog' } });
  const hiddenModal = mkNode({ attrs: { role: 'dialog', 'aria-modal': 'true' } });
  const hiddenModalInput = mkNode();
  hiddenModal.children.push(hiddenModalInput);
  hiddenModalInput.parent = hiddenModal;
  const hiddenPane = mkNode({ classes: ['kp', 'kp-off'], attrs: { 'aria-hidden': 'true' }, inert: true }, [
    hiddenConfirm,
    hiddenModal,
  ]);
  const activeInput = mkNode();
  const activePane = mkNode({ classes: ['kp'] }, [activeInput]);
  const docHiddenOnly = mkDoc(mkNode({}, [hiddenPane, activePane]));

  const inHiddenDoc = isInModalOverlay(activeInput, docHiddenOnly);
  assert.equal(inHiddenDoc, false, '保活隐藏页里的 alertdialog / aria-modal 不得锁死当前页快捷键');
  assert.deepEqual(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, inHiddenDoc), { type: 'close', tab: tabs[0] });
  assert.deepEqual(matchTabShortcut(tab2Evt, tabs, 'topic:t1', true, false, inHiddenDoc), { type: 'switch', tab: tabs[1] });
  assert.equal(isInModalOverlay(hiddenModalInput, docHiddenOnly), false, '隐藏保活页内的残余焦点节点也不得误拦当前页');

  // 场景 2：仅标记 [inert] 或 [aria-hidden="true"] 的容器内残留模态框同样排除
  const inertWrap = mkNode({ inert: true }, [mkNode({ attrs: { 'aria-modal': 'true' } })]);
  assert.equal(isInModalOverlay(activeInput, mkDoc(mkNode({}, [inertWrap, activePane]))), false);
  const ariaHiddenWrap = mkNode({ attrs: { 'aria-hidden': 'true' } }, [mkNode({ attrs: { 'aria-modal': 'true' } })]);
  assert.equal(isInModalOverlay(activeInput, mkDoc(mkNode({}, [ariaHiddenWrap, activePane]))), false);

  // 场景 3：当前可见模态弹层（即使排在隐藏保活页之后）仍必须拦截 Option+W / Option+2
  const visibleModal = mkNode({ attrs: { role: 'dialog', 'aria-modal': 'true' } });
  const docWithVisibleModal = mkDoc(mkNode({}, [hiddenPane, activePane, visibleModal]));
  assert.equal(isInModalOverlay(activeInput, docWithVisibleModal), true, '当前可见 aria-modal 必须继续拦截整页快捷键');
  assert.equal(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, true), null);

  // 场景 4：分屏另一格可见的内联 role="alertdialog"（非 aria-modal）——焦点在确认条内拦，在另一格不误拦
  const confirmBtn = mkNode();
  const inlineConfirm = mkNode({ attrs: { role: 'alertdialog' } }, [confirmBtn]);
  const leftPane = mkNode({ classes: ['kp'] }, [inlineConfirm]);
  const rightInput = mkNode();
  const rightPane = mkNode({ classes: ['kp'] }, [rightInput]);
  const docSplit = mkDoc(mkNode({}, [leftPane, rightPane]));
  assert.equal(isInModalOverlay(confirmBtn, docSplit), true, '焦点在内联确认框内时仍应拦截 Option+W');
  assert.equal(isInModalOverlay(rightInput, docSplit), false, '另一分屏窗格有内联确认框时不得锁死当前窗格快捷键');
});

test('macOS Control+W 关签、中文输入法空闲态 keyCode=229 放行物理快捷键与 CSS/零尺寸隐藏模态框防死锁', async () => {
  const wt = await import('../client/src/cv/workTabs.ts');
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
    { type: 'butler', key: 'butler' },
  ];

  // 1. macOS Control+W：普通浏览态与输入框聚焦态均关闭当前工作签；非 macOS 放行给浏览器原生 Ctrl+W
  const ctrlW = { key: 'w', code: 'KeyW', altKey: false, ctrlKey: true, metaKey: false, shiftKey: false };
  const ctrlWCodeMissing = { key: '\u0017', code: '', altKey: false, ctrlKey: true, metaKey: false, shiftKey: false };
  assert.deepEqual(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', true, false, false), { type: 'close', tab: tabs[1] }, 'macOS 浏览态 Control+W 应关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', true, true, false), { type: 'close', tab: tabs[1] }, 'macOS 输入框聚焦态 Control+W 应关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(ctrlWCodeMissing, tabs, 'butler:butler', true, false, false), { type: 'close', tab: tabs[2] }, '缺少 code 但收到 Ctrl+W 控制字符时仍应关闭');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, '', true, false, false), null, '停在看板页时 Control+W 不关闭工作签');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', true, true, true), null, '可见弹层内 Control+W 不误关底层签');
  assert.equal(wt.matchTabShortcut({ ...ctrlW, shiftKey: true }, tabs, 'topic:t2', true, false, false), null, 'Ctrl+Shift+W 不误触发关签');
  assert.equal(wt.matchTabShortcut({ ...ctrlW, altKey: true }, tabs, 'topic:t2', true, false, false), null, 'Ctrl+Option+W 不误触发关签');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', false, false, false), null, '非 macOS（Win/Linux）Ctrl+W 必须放行给浏览器');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', false, true, false), null, '非 macOS 输入框 Ctrl+W 必须放行给浏览器');

  // 2. 中文输入法空闲态（搜狗/苹果拼音未组字：isComposing=false, key='Process', keyCode=229, code='KeyW'）
  const imeIdleOptW = { key: 'Process', code: 'KeyW', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleCtrlW = { key: 'Process', code: 'KeyW', keyCode: 229, altKey: false, ctrlKey: true, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleOpt2 = { key: 'Process', code: 'Digit2', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleSplit = { key: 'Process', code: 'Backslash', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleAltHint = { key: 'Process', code: 'AltLeft', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  assert.deepEqual(wt.matchTabShortcut(imeIdleOptW, tabs, 'topic:t1', true, false, false), { type: 'close', tab: tabs[0] }, '中文输入法空闲态 Option+W 必须关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(imeIdleOptW, tabs, 'topic:t1', true, true, false), { type: 'close', tab: tabs[0] }, '中文输入法空闲态输入框内 Option+W 必须关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(imeIdleCtrlW, tabs, 'topic:t1', true, true, false), { type: 'close', tab: tabs[0] }, '中文输入法空闲态输入框内 Control+W 必须关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(imeIdleOpt2, tabs, 'topic:t1', true, false, false), { type: 'switch', tab: tabs[1] }, '中文输入法空闲态 Option+2 必须切签');
  assert.deepEqual(matchSplitShortcut(imeIdleSplit, false, true), { type: 'split-right' }, '中文输入法空闲态 Option+\\ 必须能把当前标签拆到右边');
  assert.equal(wt.isTabHintTrigger(imeIdleAltHint, false), true, '中文输入法空闲态按住 Option 应正常显示编号角标');

  // 真正正在组字中（isComposing=true 或无物理键码）一律放行，不打断输入法候选
  assert.equal(wt.matchTabShortcut({ ...imeIdleOptW, isComposing: true }, tabs, 'topic:t1', true, true, false), null, '真正组字期 Option+W 必须放行');
  assert.equal(wt.matchTabShortcut({ ...imeIdleCtrlW, isComposing: true }, tabs, 'topic:t1', true, true, false), null, '真正组字期 Control+W 必须放行');
  assert.equal(wt.matchTabShortcut({ ...imeIdleOptW, code: '' }, tabs, 'topic:t1', true, true, false), null, '缺少物理键码的 Process/229 事件必须放行');
  assert.equal(matchSplitShortcut({ ...imeIdleSplit, isComposing: true }, false, true), null, '真正组字期分屏快捷键必须放行');
  assert.equal(wt.isTabHintTrigger({ ...imeIdleAltHint, isComposing: true }, false), false, '真正组字期不显示编号角标');

  // 3. CSS 类隐藏、Radix data-state="closed"、透明禁点与零尺寸/祖先隐藏的 aria-modal 不得锁死快捷键
  const mkDomEl = ({
    attrs = {},
    computed = {},
    rects = [{ width: 400, height: 300 }],
    bbox = { width: 400, height: 300 },
    checkVis,
    children = [],
  } = {}) => {
    const cs = { display: 'block', visibility: 'visible', opacity: '1', pointerEvents: 'auto', overflow: 'visible', ...computed };
    const view = { getComputedStyle: (target) => target.__cs ?? cs };
    const el = {
      nodeType: 1,
      attrs,
      __cs: cs,
      children,
      childElementCount: children.length,
      ownerDocument: { defaultView: view },
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      },
      closest(sel) {
        if (sel.includes('[data-state="closed"]') && this.attrs['data-state'] === 'closed') return this;
        if (sel.includes('[aria-modal="true"]') && this.attrs['aria-modal'] === 'true') return this;
        return null;
      },
      getClientRects: () => rects,
      getBoundingClientRect: () => bbox,
      ...(typeof checkVis === 'boolean' ? { checkVisibility: () => checkVis } : {}),
    };
    return el;
  };
  const activeTarget = { closest: () => null };
  const docWith = (...modals) => ({
    querySelector: () => modals[0] ?? null,
    querySelectorAll: () => modals,
  });

  // CSS class 设 display:none（无内联 style）
  const cssDisplayNone = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'none' }, rects: [], bbox: { width: 0, height: 0 }, checkVis: false });
  assert.equal(isInModalOverlay(activeTarget, docWith(cssDisplayNone)), false, 'CSS display:none 隐藏的 aria-modal 不得锁死快捷键');

  // CSS class 设 visibility:hidden
  const cssVisHidden = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { visibility: 'hidden' }, checkVis: false });
  assert.equal(isInModalOverlay(activeTarget, docWith(cssVisHidden)), false, 'CSS visibility:hidden 的 aria-modal 不得锁死快捷键');

  // 透明且不可交互（opacity:0 + pointer-events:none）
  const cssFadeOut = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { opacity: '0', pointerEvents: 'none' } });
  assert.equal(isInModalOverlay(activeTarget, docWith(cssFadeOut)), false, 'opacity:0 且 pointer-events:none 的残留模态框不得锁死快捷键');

  // Radix 闭合态 data-state="closed"
  const radixClosed = mkDomEl({ attrs: { 'aria-modal': 'true', 'data-state': 'closed' } });
  assert.equal(isInModalOverlay(activeTarget, docWith(radixClosed)), false, 'data-state="closed" 的残留模态框不得锁死快捷键');

  // 祖先 CSS display:none 导致自身 getClientRects() 为空
  const ancestorHidden = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'block' }, rects: [], bbox: { width: 0, height: 0 } });
  assert.equal(isInModalOverlay(activeTarget, docWith(ancestorHidden)), false, '祖先 CSS display:none 导致的零渲染盒模态框不得锁死快捷键');

  // 零尺寸与零高度空模态壳（0×0 / 1440×0）
  const zeroBox = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'block' }, rects: [{ width: 0, height: 0 }], bbox: { width: 0, height: 0 } });
  assert.equal(isInModalOverlay(activeTarget, docWith(zeroBox)), false, '0×0 无可见内容的空模态壳不得锁死快捷键');
  const zeroHeightBox = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'block' }, rects: [{ width: 1440, height: 0 }], bbox: { width: 1440, height: 0 } });
  assert.equal(isInModalOverlay(activeTarget, docWith(zeroHeightBox)), false, '1440×0 零高度空模态壳不得锁死快捷键');

  // 正例：真实可见模态框（含 0×0 overflow:visible 包装器内带可见子弹窗）仍必须拦截
  const realVisible = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'flex' }, rects: [{ width: 480, height: 320 }], bbox: { width: 480, height: 320 }, checkVis: true });
  assert.equal(isInModalOverlay(activeTarget, docWith(realVisible)), true, '真实可见 aria-modal 仍必须拦截快捷键');
  const zeroWrapperWithChild = mkDomEl({
    attrs: { 'aria-modal': 'true' },
    computed: { display: 'block', overflow: 'visible' },
    rects: [{ width: 0, height: 0 }],
    bbox: { width: 0, height: 0 },
    children: [mkDomEl({ computed: { display: 'block' }, rects: [{ width: 320, height: 240 }], bbox: { width: 320, height: 240 } })],
  });
  assert.equal(isInModalOverlay(activeTarget, docWith(zeroWrapperWithChild)), true, '0×0 外壳内包含可见子弹窗时仍必须拦截快捷键');

  // 4. PaneShortcuts 源码接线守卫：不再用裸 e.keyCode === 229 一刀切拦截，追踪 compositionstart/compositionend，且保留捕获阶段 preventDefault/stopPropagation
  const bar = read('cv/PaneTabBar.tsx');
  assert.doesNotMatch(bar, /e\.keyCode\s*===\s*229/u, 'PaneTabBar 不得用 e.keyCode === 229 一刀切拦截中文输入法空闲态快捷键');
  assert.match(bar, /compositionstart/u, 'PaneTabBar 应追踪真实 compositionstart/compositionend 组字态');
  assert.match(bar, /isShortcutBlockedByIme/u, 'PaneTabBar 应统一调用 isShortcutBlockedByIme 区分真实组字与中文输入法空闲态');

  // 5. composingRef 残留自愈与非快捷键跳过弹窗重排
  const mkKey = (extra = {}) => ({
    key: 'w', code: 'KeyW', keyCode: 87, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false, ...extra,
  });
  // 残留 composing=true 时，带 Alt/Ctrl/Meta 且非组字、非 229 立即自愈；真组字或 229 或无修饰键绝不误清
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true }), true), true);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ ctrlKey: true }), true), true);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ metaKey: true, key: 'c', code: 'KeyC' }), true), true);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true, isComposing: true }), true), false);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true, keyCode: 229 }), true), false);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: false, ctrlKey: false, metaKey: false }), true), false);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true }), false), false);

  // 非快捷键跳过弹窗重排快筛：普通打字与复制粘贴等无关组合键一律 false，全部标签/分屏快捷键一律 true
  for (const nonShortcut of [
    mkKey({ key: 'a', code: 'KeyA' }),
    mkKey({ key: 'Enter', code: 'Enter' }),
    mkKey({ key: 'Backspace', code: 'Backspace' }),
    mkKey({ key: 'ArrowDown', code: 'ArrowDown' }),
    mkKey({ key: 'c', code: 'KeyC', metaKey: true }),
    mkKey({ key: 'v', code: 'KeyV', ctrlKey: true }),
    mkKey({ key: 'k', code: 'KeyK', metaKey: true }),
  ]) {
    assert.equal(wt.mightBeWorkBarShortcut(nonShortcut, true), false, `非快捷键应跳过重排：${JSON.stringify(nonShortcut)}`);
    assert.equal(wt.mightBeWorkBarShortcut(nonShortcut, false), false, `非快捷键(非mac)应跳过重排：${JSON.stringify(nonShortcut)}`);
  }
  for (const [ev, mac] of [
    [mkKey({ key: '∑', code: 'KeyW', altKey: true }), true],
    [mkKey({ key: 'w', code: 'KeyW', ctrlKey: true }), true],
    [mkKey({ key: 'Tab', code: 'Tab', ctrlKey: true }), false],
    [mkKey({ key: '1', code: 'Digit1', metaKey: true }), true],
    [mkKey({ key: '¡', code: 'Digit1', altKey: true }), true],
    [mkKey({ key: '«', code: 'Backslash', altKey: true }), true],
    [mkKey({ key: 'ArrowLeft', code: 'ArrowLeft', altKey: true }), true],
    [mkKey({ key: 'ArrowRight', code: 'ArrowRight', altKey: true, shiftKey: true }), false],
    [mkKey({ key: 'Enter', code: 'Enter', altKey: true, shiftKey: true }), true],
  ]) {
    assert.equal(wt.mightBeWorkBarShortcut(ev, mac), true, `有效快捷键必须放行进入匹配：${JSON.stringify(ev)}`);
  }
  assert.equal(wt.mightBeWorkBarShortcut(mkKey({ key: 'w', code: 'KeyW', ctrlKey: true }), false), false, '非 macOS Ctrl+W 不应走工作签逻辑');
  assert.equal(wt.mightBeWorkBarShortcut(mkKey({ key: '!', code: 'Digit2', altKey: true, shiftKey: true }), true), false, '⌥⇧1..4 四格模板键已下线，不再进入匹配');

  // WorkTabBar 接线守卫：onKey 与 onDown 均须在调用 isInModalOverlay 前先做快筛并自愈 composingRef
  assert.match(bar, /if \(shouldHealStaleComposing\(e, composingRef\.current\)\) composingRef\.current = false;/u);
  assert.match(bar, /if \(!mightBeWorkBarShortcut\(e, mac\)\) return;/u);
  const onKeyIdx = bar.indexOf('const onKey = (e: KeyboardEvent)');
  const fastIdx = bar.indexOf('mightBeWorkBarShortcut(e, mac)', onKeyIdx);
  const overlayIdx = bar.indexOf('isInModalOverlay(e.target, document)', onKeyIdx);
  assert.ok(onKeyIdx > 0 && fastIdx > onKeyIdx && overlayIdx > fastIdx, 'onKey 须在调用 isInModalOverlay 之前先用 mightBeWorkBarShortcut 跳过非快捷键');
});

test('A1 阻断回归：两组合计超 12 张时禁止合并且零丢签，canMergeGroup 与两处菜单置灰提示同步', () => {
  const g1Tabs = Array.from({ length: 8 }, (_, i) => T(`a${i}`));
  const g2Tabs = Array.from({ length: 8 }, (_, i) => T(`b${i}`));
  const st16 = layout(split('s1', 'row', leaf('g1', g1Tabs, 'topic:a7'), leaf('g2', g2Tabs, 'topic:b7')), 'g2');
  assert.equal(canMergeGroup(st16, 'g2'), false, '8+8=16 超过 12 张上限，不可合并');
  assert.equal(canMergeGroup(st16, 'g1'), false, '反向 8+8 同样不可合并');
  assert.equal(mergeGroupPure(st16, 'g2'), st16, '超限调用 mergeGroupPure 必须原样返回不丢任何标签');
  assert.equal(allTabsOf(mergeGroupPure(st16, 'g2')).length, 16);

  // 关掉 4 张降到 8+4=12，恰好允许无损合并
  const st12 = closeTabsPure(st16, ['topic:b0', 'topic:b1', 'topic:b2', 'topic:b3']);
  assert.equal(canMergeGroup(st12, 'g2'), true, '8+4=12 允许无损合并');
  const merged = mergeGroupPure(st12, 'g2');
  assert.equal(leavesOf(merged.root).length, 1);
  assert.equal(allTabsOf(merged).length, 12);
  assertInvariants(merged, '8+4 合并后不变量');

  // 单组不可合并
  assert.equal(canMergeGroup(createInitialPaneLayout(T('a')), 'g1'), false);

  // 界面两处入口均接 canMergeGroup 并展示超限提示
  const barSrc = read('cv/PaneTabBar.tsx');
  const moreSrc = read('cv/SplitPaneMoreMenu.tsx');
  assert.match(barSrc, /canMergeGroup\(split, leaf\.id\)/u);
  assert.match(barSrc, /合并后会超过 12 张，先关几张再合并/u);
  assert.match(moreSrc, /disabled=\{!groupActions\.canMerge\}/u);
  assert.match(moreSrc, /split-more-merge-note/u);
});

test('A2/M2 阻断回归：点标签与键盘切签走 push 保留浏览器后退，纯切焦/布局改 replace，同地址拖放不重复入栈', () => {
  const barSrc = read('cv/PaneTabBar.tsx');
  const chromeSrc = read('cv/SplitChrome.tsx');
  // activateTab 必须 push（不得传 replace: true）
  const actMatch = barSrc.match(/const activateTab = useCallback\([\s\S]*?\n\s*\}, \[[^\]]*\]\);/u);
  assert.ok(actMatch, 'PaneTabBar 须定义 activateTab');
  assert.match(actMatch[0], /if \(nextUrl\) void nav\(nextUrl\);/u, '点标签地址变化时必须走 push');
  assert.doesNotMatch(actMatch[0], /replace:\s*true/u, 'activateTab 不得把切签写成 replace');

  // 键盘切签走 push（replace = false）
  assert.match(barSrc, /if \(act\.type === 'switch'\) \{\s*const res = openTargetInGroup[\s\S]*?syncSplitUrl\(res\.state, false, true\);/u, '键盘切签必须 push 历史');
  // 纯切焦、临时最大化、拆分继续 replace
  assert.match(barSrc, /syncSplitUrl\(focusPaneGroup\(leaf\.id\), true\)/u, '点标签栏空位纯切焦保持 replace');
  assert.match(barSrc, /syncSplitUrl\(toggleMaximizePaneGroup\(leaf\.id\), true\)/u, '临时最大化保持 replace');
  assert.match(barSrc, /syncSplitUrl\(splitTabFromGroup\(activeTab, leaf\.id, 'right'\), true\)/u, '拆分保持 replace');
  // 拖放结束按状态同步，地址未变不导航
  assert.match(barSrc, /onCommitState:\s*\(next: PaneLayoutStateV2\) => syncSplitUrl\(next, false, true\)/u);
  assert.match(chromeSrc, /if \(nextUrl !== prevUrl\) opts\.onCommitUrl\(nextUrl\);/u);
});

test('B1–B8、B12、B14 回归：迁移保焦、同组拖转正、满栏插缝、过期 keepId、6px 边沿防抖与菜单命名统一', () => {
  // B2：旧版 12 张签 + 聚焦窗格页不在其中时，迁移必须用 capTabs 保住聚焦格当前签
  const old12 = Array.from({ length: 12 }, (_, i) => ({ type: 'topic', key: `t${i}`, title: `T${i}` }));
  const oldSplit = {
    mode: 'split',
    focusedPaneId: 'p1',
    panes: [
      { id: 'p1', target: { kind: 'topic', key: 'focus-extra' } },
      { id: 'p2', target: { kind: 'butler' } },
    ],
  };
  const mig = migratePaneLayoutV1(JSON.stringify(old12), JSON.stringify(oldSplit));
  assert.ok(mig);
  const g1 = findLeaf(mig.root, 'g1');
  assert.equal(g1.tabs.length, MAX_WORK_TABS);
  assert.equal(g1.activeTabId, 'topic:focus-extra');
  assert.ok(g1.tabs.some((t) => tabId(t) === 'topic:focus-extra'), '迁移后聚焦格当前签必须留在 12 张里');
  assertInvariants(mig, 'B2 满 12 张迁移');

  // B3：同组内拖动预览签换序自动转常驻签；beginDock 同步调 promoteWorkTab
  const stPreview = layout(leaf('g1', [T('a'), T('p', { preview: true }), T('c')], 'topic:p'), 'g1');
  const movedPreview = dropOnTabBarPure(stPreview, T('p', { preview: true }), 'g1', 0);
  assert.deepEqual(findLeaf(movedPreview.root, 'g1').tabs.map(tabId), ['topic:p', 'topic:a', 'topic:c']);
  assert.equal(findLeaf(movedPreview.root, 'g1').tabs[0].preview, undefined, '同组拖动预览签须转正');
  const barSrc = read('cv/PaneTabBar.tsx');
  assert.match(barSrc, /const beginDock = \(\): void => \{\s*if \(dockSession\) return;\s*if \(tb\.preview\) promoteWorkTab\(tb\);/u);

  // B5：满 12 张时从侧栏拖新项到缝隙 3，必须先插缝再 capTabs（准确落在 t2 与 t3 之间），且 evictedTabsBetween 检出被挤掉的 t0
  const full12 = layout(leaf('g1', Array.from({ length: 12 }, (_, i) => T(`k${i}`)), 'topic:k11'), 'g1');
  const dropped = dropOnTabBarPure(full12, T('brandnew'), 'g1', 3);
  const ids = findLeaf(dropped.root, 'g1').tabs.map(tabId);
  assert.equal(ids.length, MAX_WORK_TABS);
  assert.equal(ids.indexOf('topic:brandnew'), 2, 'k0 被挤掉后 brandnew 应紧邻 k2 与 k3（索引 2）');
  assert.equal(ids[1], 'topic:k2');
  assert.equal(ids[3], 'topic:k3');
  const evicted = evictedTabsBetween(full12, dropped);
  assert.deepEqual(evicted.map(tabId), ['topic:k0']);

  // B8：closeOtherTabsInGroupPure 对过期 keepId 原样返回，绝不误关整组
  const stB8 = layout(leaf('g1', [T('a'), T('b')], 'topic:a'), 'g1');
  assert.equal(closeOtherTabsInGroupPure(stB8, 'g1', 'topic:stale'), stB8);

  // B6：dragHoverAt 在本组标签栏下沿 6px 无操作缝隙内直接返回空，不穿透到底下正文区触发「拆到上方」
  const prevDoc = globalThis.document;
  try {
    const mkRect = (left, top, width, height) => ({ left, top, width, height, right: left + width, bottom: top + height });
    for (const l of leavesOf(SL.getPaneLayout().root)) SL.closePaneGroup(l.id);
    SL.openTargetInGroup({ kind: 'topic', key: 'a' }, { preview: false });
    SL.openTargetInGroup({ kind: 'topic', key: 'b' }, { preview: false });
    const curState = SL.getPaneLayout();
    const gid = leavesOf(curState.root)[0].id;
    const tabBoard = { dataset: { tabId: 'board' }, getBoundingClientRect: () => mkRect(180, 10, 80, 38) };
    const tabA = { dataset: { tabId: 'topic:a' }, getBoundingClientRect: () => mkRect(260, 10, 140, 38) };
    const tabB = { dataset: { tabId: 'topic:b' }, getBoundingClientRect: () => mkRect(400, 10, 140, 38) };
    const barEl = {
      dataset: { tabbarGroup: gid },
      getBoundingClientRect: () => mkRect(180, 10, 880, 38),
      querySelector: () => ({ querySelectorAll: () => [tabBoard, tabA, tabB] }),
    };
    const bodyEl = { getBoundingClientRect: () => mkRect(260, 48, 800, 700) };
    const paneEl = {
      dataset: { paneId: gid },
      getBoundingClientRect: () => mkRect(260, 10, 800, 738),
      querySelector: () => bodyEl,
    };
    globalThis.document = {
      querySelectorAll: (sel) => (sel.includes('data-tabbar-group') ? [barEl] : sel.includes('data-pane-id') ? [paneEl] : []),
    };
    // 指针在标签栏下沿 +4px（y=52，已进入 body 顶沿但在标签栏 6px 容差带内），且落在 tabA 自身无操作缝隙
    assert.equal(hitTestTabBar({ kind: 'topic', key: 'a' }, 310, 52), null);
    const hoverEdge = dragHoverAt({ kind: 'topic', key: 'a' }, 310, 52);
    assert.equal(hoverEdge.tabInsert, null);
    assert.equal(hoverEdge.plan, null, '标签栏下沿 6px 无操作缝隙不得穿透成正文拆顶蓝框');
    assert.equal(hoverEdge.hoverGroupId, null);
    // 离开下沿 6px 容差带（y=60）才落入正文顶边 28% 拆到上方
    const hoverBody = dragHoverAt({ kind: 'topic', key: 'a' }, 310, 60);
    assert.equal(hoverBody.hoverGroupId, gid);
    assert.equal(hoverBody.hoverZone, 'top');
  } finally {
    globalThis.document = prevDoc;
  }

  // B1、B4、B7、B12、B14 源码守卫
  const moreSrc = read('cv/SplitPaneMoreMenu.tsx');
  const chromeSrc = read('cv/SplitChrome.tsx');
  assert.match(moreSrc, /maxHeight:\s*popBox\.maxHeight/u, 'B1 必须把 anchorPop 算出的 maxHeight 挂上浮层');
  assert.match(moreSrc, /prefer:\s*'below'\s*\|\s*'above'/u, 'B1 下方放不下时优先向上翻');
  assert.match(barSrc, /pointerActivatedRef\.current = id;[\s\S]{0,120}activateTab\(paneTarget\)/u, 'B4 左键按下即切签防丢点击');
  assert.match(barSrc, /e\.pointerType !== 'touch'/u, '按下即切签仅限鼠标与触控笔，触屏仍等点击');
  assert.match(barSrc, /!nonSplitPage && activeTab && viewportAllowsSplit/u, 'B7 非分屏页隐藏/禁用拆分');
  assert.match(barSrc, /!nonSplitPage && ctxTab && viewportAllowsSplit/u, 'B7 非分屏页右键菜单禁用拆分');
  assert.match(chromeSrc, /只有这一张，不能再拆/u, 'B12 拖影提示改用大白话');
  assert.doesNotMatch(barSrc, /关闭本组/u, 'B14 统一去掉「关闭本组」旧叫法');
  assert.doesNotMatch(moreSrc, /关闭本组/u, 'B14 统一去掉「关闭本组」旧叫法');

  // 满 12 张挤签中文提示解析：话题/专项走快照标题，管家与全部动态用固定中文名，解析不到退回“已收起最早的一张”，绝不露 32 位 key 或 butler
  const fakeKey = '7'.repeat(32);
  const snap = { topics: [{ key: fakeKey, title: '给 demo-app 加登录页' }], projects: [{ key: 'p-1', title: '账号体系' }] };
  assert.equal(formatEvictedToast([], snap), null);
  assert.equal(
    formatEvictedToast([{ type: 'topic', key: fakeKey }], snap),
    '目标窗格已满 12 张，已收起最早的「给 demo-app 加登录页」',
  );
  assert.equal(
    formatEvictedToast([{ type: 'butler', key: 'butler' }], null),
    '目标窗格已满 12 张，已收起最早的「管家」',
  );
  assert.equal(
    formatEvictedToast([{ type: 'activity', key: 'activity' }], null),
    '目标窗格已满 12 张，已收起最早的「全部动态」',
  );
  assert.equal(
    formatEvictedToast([{ type: 'project', key: 'p-1' }], snap),
    '目标窗格已满 12 张，已收起最早的「账号体系」',
  );
  const unresolved = formatEvictedToast([{ type: 'topic', key: fakeKey }], null);
  assert.equal(unresolved, '目标窗格已满 12 张，已收起最早的一张');
  assert.ok(!unresolved.includes(fakeKey), '解析不到标题时绝不把 32 位 key 露给用户');
  assert.equal(
    formatEvictedToast([{ type: 'topic', key: 'missing' }, { type: 'doc', key: 'artifact:x' }], null),
    '目标窗格已满 12 张，已收起最早的 2 张',
  );
});

test('看板保活、标签锁定、满 12 张受保护挤签与 Ctrl+1..9 切页回归', () => {
  // 1. 看板保活：看板视图点话题保留看板标签在同窗格，单窗格仅剩看板时不可误关
  let st = createInitialPaneLayout();
  assert.deepEqual(shape(st), [['g1', ['board'], 'board']]);
  assert.equal(closeTabPure(st, 'board'), st, '单窗格仅剩看板签时不可关闭');
  st = openTabPure(st, T('t1'), { preview: false }).state;
  assert.deepEqual(shape(st), [['g1', ['board', 'topic:t1'], 'topic:t1']], '从看板点话题时保留看板标签');
  st = openTabPure(st, { type: 'activity', key: 'activity' }, { preview: true }).state;
  st = openTabPure(st, T('t2'), { preview: false }).state;
  assert.deepEqual(shape(st), [['g1', ['board', 'topic:t1', 'activity:activity', 'topic:t2'], 'topic:t2']], '全部动态与看板同时保活');

  // 2. 标签锁定：锁定自动转常驻并归组左侧；禁止关签、关闭其他、关闭右侧、关闭整组与 12 签挤出
  let pinSt = layout(leaf('g1', [
    { type: 'board', key: 'board' },
    T('a'),
    T('p', { preview: true }),
    T('b'),
  ], 'topic:p'), 'g1');
  pinSt = setTabPinnedPure(pinSt, 'topic:p', true);
  assert.deepEqual(findLeaf(pinSt.root, 'g1').tabs.map(tabId), ['topic:p', 'board', 'topic:a', 'topic:b'], '锁定后归组左侧');
  assert.equal(findLeaf(pinSt.root, 'g1').tabs[0].pinned, true);
  assert.equal(findLeaf(pinSt.root, 'g1').tabs[0].preview, undefined, '预览签锁定后自动转常驻');
  pinSt = toggleTabPinnedPure(pinSt, 'board');
  assert.deepEqual(findLeaf(pinSt.root, 'g1').tabs.map(tabId), ['topic:p', 'board', 'topic:a', 'topic:b']);
  assert.equal(findLeaf(pinSt.root, 'g1').tabs[1].pinned, true);

  // 分区拖拽排序：锁定签只能在锁定区内排，未锁定签不能跨进锁定区
  assert.deepEqual(reorderTabs(findLeaf(pinSt.root, 'g1').tabs, 'board', 0).map(tabId), ['board', 'topic:p', 'topic:a', 'topic:b']);
  assert.deepEqual(reorderTabs(findLeaf(pinSt.root, 'g1').tabs, 'topic:b', 0).map(tabId), ['topic:p', 'board', 'topic:b', 'topic:a']);

  // 防误关：单个关闭、关闭其他、关闭右侧、关闭整组均不关锁定签；仅服务端失效裁剪 force:true 才清理
  assert.equal(closeTabPure(pinSt, 'topic:p'), pinSt, '锁定签不可直接关闭');
  const afterOthers = closeOtherTabsInGroupPure(pinSt, 'g1', 'topic:a');
  assert.deepEqual(findLeaf(afterOthers.root, 'g1').tabs.map(tabId), ['topic:p', 'board', 'topic:a'], '关闭其他保留锁定签');
  const afterRight = closeTabsToRightInGroupPure(pinSt, 'g1', 'topic:p');
  assert.deepEqual(findLeaf(afterRight.root, 'g1').tabs.map(tabId), ['topic:p', 'board'], '关闭右侧保留右侧锁定签');
  const afterGroup = closeGroupPure(pinSt, 'g1');
  assert.deepEqual(findLeaf(afterGroup.root, 'g1').tabs.map(tabId), ['topic:p', 'board'], '关闭全部保留锁定签');
  const afterPrune = pruneGroupTabsPure(pinSt, new Set(['a', 'b']), new Set());
  assert.deepEqual(findLeaf(afterPrune.root, 'g1').tabs.map(tabId), ['board', 'topic:a', 'topic:b'], '服务端话题已删除时强制清理');

  // 2b. 12 张上限保护：未锁定的看板、锁定签、请你接手网页签和当前签均不被挤掉；12 张全受保护时不删旧签
  let boardCapSt = createInitialPaneLayout();
  for (let i = 1; i <= 11; i += 1) boardCapSt = openTabPure(boardCapSt, T(`b${i}`), { preview: false }).state;
  assert.equal(findLeaf(boardCapSt.root, 'g1').tabs.length, 12);
  // 切回未锁定的看板再点第 13 张话题：看板留在索引 0，挤掉最早的普通话题 b1
  boardCapSt = openBoardPure(boardCapSt).state;
  assert.equal(findLeaf(boardCapSt.root, 'g1').activeTabId, 'board');
  boardCapSt = openTabPure(boardCapSt, T('b12'), { preview: false }).state;
  const boardCapIds = findLeaf(boardCapSt.root, 'g1').tabs.map(tabId);
  assert.equal(boardCapIds.length, 12);
  assert.equal(boardCapIds[0], 'board', '未锁定看板在满 12 张时从看板点开新话题也绝不被挤掉');
  assert.equal(boardCapIds.includes('topic:b1'), false, '应挤掉最早的普通话题 b1');
  assert.equal(boardCapIds[11], 'topic:b12');

  // 12 张普通话题（无看板），当前正看最早的 cur0，新开第 13 张时优先保留当前签 cur0 而挤掉 cur1
  const curKeep0 = layout(leaf('g1', Array.from({ length: 12 }, (_, i) => T(`cur${i}`)), 'topic:cur0'), 'g1');
  const curKeep1 = openTabPure(curKeep0, T('cur12'), { preview: false }).state;
  const curKeepIds = findLeaf(curKeep1.root, 'g1').tabs.map(tabId);
  assert.equal(curKeepIds.includes('topic:cur0'), true, '优先跳过当前签 cur0');
  assert.equal(curKeepIds.includes('topic:cur1'), false, '挤掉 cur0 之外最早的普通签 cur1');

  // 11 张锁定 + 1 张未锁定：第 12 个普通槽位仍可替换打开新签
  const elevenPinned = layout(leaf('g1', [
    ...Array.from({ length: 11 }, (_, i) => T(`lp${i}`, { pinned: true })),
    T('free-slot'),
  ], 'topic:free-slot'), 'g1');
  const elevenOpen = openTabPure(elevenPinned, T('next-slot'), { preview: false });
  assert.equal(Boolean(elevenOpen.blocked), false);
  assert.equal(findLeaf(elevenOpen.state.root, 'g1').tabs.some((t) => tabId(t) === 'topic:next-slot'), true);
  assert.equal(findLeaf(elevenOpen.state.root, 'g1').tabs.filter((t) => t.pinned).length, 11);

  // 12 张全部受保护（11 张锁定 + 看板；或 12 张全锁定；或含请你接手网页签）：绝不悄悄删受保护签，返回 blocked: true
  const all12Board = layout(leaf('g1', [
    ...Array.from({ length: 11 }, (_, i) => T(`p${i}`, { pinned: true })),
    { type: 'board', key: 'board' },
  ], 'board'), 'g1');
  const blockedOpen = openTabPure(all12Board, T('extra'), { preview: false });
  assert.equal(blockedOpen.blocked, true, '12 张全受保护时拒绝挤掉受保护签');
  assert.equal(blockedOpen.state, all12Board);
  assert.equal(dropOnTabBarPure(all12Board, T('extra'), 'g1', 12), all12Board, '拖放落入全受保护满格时原样保留');
  const blockedReopen = reopenClosedTabPure(all12Board, [{ tab: T('closed-x'), groupId: 'g1', index: 11 }]);
  assert.equal(blockedReopen.blocked, true);
  assert.equal(blockedReopen.state, all12Board);
  assert.equal(blockedReopen.history.length, 1, '被拒时不得丢掉关闭历史记录');

  const all12LockedSplit = layout(split(
    's1',
    'row',
    leaf('g1', Array.from({ length: 12 }, (_, i) => T(`lk${i}`, { pinned: true })), 'topic:lk0'),
    leaf('g2', [T('from-g2')], 'topic:from-g2'),
  ), 'g2');
  assert.equal(moveTabPure(all12LockedSplit, 'topic:from-g2', 'g1', 12), all12LockedSplit, '跨组移入 12 张全锁定窗格时原样保留源签与锁定签');

  // 持久化往返与旧版 v2 存档无损兼容（无 pinned 字段、activeTabId='board' 但 tabs 为空）
  const round = parsePaneLayout(serializePaneLayout(pinSt));
  assert.deepEqual(round.root, pinSt.root, 'pinned 持久化往返无损');
  const legacyV2 = parsePaneLayout(JSON.stringify({
    version: 2,
    root: { type: 'leaf', id: 'g1', tabs: [{ type: 'topic', key: 'old' }], activeTabId: 'board' },
    focusedGroupId: 'g1',
    maximizedGroupId: null,
  }));
  assert.deepEqual(shape(legacyV2), [['g1', ['board', 'topic:old'], 'board']], '旧版 v2 存档自动补齐看板标签');

  // 3. Ctrl+1..9 快捷键与锁定关闭保护（含 macOS / 非 macOS、组字期与模态框豁免）
  const ten = Array.from({ length: 10 }, (_, i) => (i === 0 ? { type: 'board', key: 'board', pinned: true } : T(`k${i}`)));
  for (const mac of [true, false]) {
    assert.deepEqual(matchTabShortcut({ key: '1', code: 'Digit1', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, ten, 'topic:k5', mac, true), { type: 'switch', tab: ten[0] });
    assert.deepEqual(matchTabShortcut({ key: '4', code: 'Digit4', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, ten, 'board', mac, false), { type: 'switch', tab: ten[3] });
    assert.deepEqual(matchTabShortcut({ key: '9', code: 'Digit9', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, ten, 'board', mac, false), { type: 'switch', tab: ten[9] });
    assert.equal(matchTabShortcut({ key: 'Process', code: 'Digit2', keyCode: 229, isComposing: false, ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, ten, 'board', mac, true)?.tab.key, 'k1');
    assert.equal(matchTabShortcut({ key: '2', code: 'Digit2', isComposing: true, ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, ten, 'board', mac, true), null);
    assert.equal(matchTabShortcut({ key: '2', code: 'Digit2', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false }, ten, 'board', mac, false, true), null);
  }
  assert.deepEqual(
    matchTabShortcut({ key: 'w', code: 'KeyW', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false }, ten, 'board', false, false),
    { type: 'close-locked', tab: ten[0] },
  );

  // 4. 样式与交互源码守卫：短固定标签不截断、只读锁标记防双击误关、2px 清晰分隔线、细针指针关闭热区收敛、横向滚入不触发外层 scrollIntoView
  const dCss = read('cv/desktop-v4.css');
  const barSrc = read('cv/PaneTabBar.tsx');
  assert.match(dCss, /\.wt-tab\.wt-tab-fixed\s*\{[^}]*flex:\s*0 0 auto;/u, '短固定标签不可被压扁成省略号');
  assert.match(dCss, /@media\s*\(pointer:\s*fine\)\s*\{[\s\S]*?\.wt-x::after\s*\{[^}]*width:\s*100%;/u, '鼠标端关闭热区不得侵入标签文字');
  assert.match(dCss, /\.wt-tab\.pin-boundary::after\s*\{[^}]*width:\s*2px;[^}]*background:\s*var\(--ui-ink-3\);/u, '锁定区与普通区须有高对比度 2px 分隔线');
  assert.doesNotMatch(dCss, /\.wt-unlock-ic/u, '只读锁标记不切悬停解锁图标');
  assert.match(barSrc, /data-testid="pane-tab-ctx-pin"/u, '右键菜单须提供锁定/解锁入口');
  assert.match(barSrc, /if \(!el \|\| !barRef\.current\?\.contains\(el\)\) return;/u, '标签栏切焦与双击最大化须校验真实 DOM 归属，防 Portal 右键菜单点击冒泡误关菜单');
  assert.match(barSrc, /<span\s+className="wt-lock"\s+data-testid="wt-tab-lock-badge"/u, '锁图标须为只读 span 标记，双击绝不解锁误关');
  assert.doesNotMatch(barSrc, /data-testid="wt-tab-lock-btn"/u, '禁止在标签栏放单击解锁按钮');
  assert.doesNotMatch(barSrc, /el\?\.scrollIntoView\(/u, '标签条自动横滚不得调 scrollIntoView 触发外层容器跳动');
});

test('撤销关闭标签：20 条历史栈、批量关闭原序恢复、跳过已开签、窗格编号不复用与快捷键守卫', () => {
  // 1. 连关多页后按 LIFO 逐条恢复回原位，保留路由与标题，剥离临时预览态
  let st = layout(leaf('g1', [
    { type: 'board', key: 'board', pinned: true },
    { type: 'project', key: 'p1', title: '专项一', route: { sub: '/brief', search: '?v=1', hash: '#sec' } },
    T('a', { title: '话题 A' }),
    T('b', { preview: true, title: '话题 B' }),
  ], 'topic:b'), 'g1');
  let hist = [];

  // 尝试关闭锁定看板：未关闭，绝不计入历史栈
  const tryClosePinned = closeTabPure(st, 'board');
  hist = recordClosedTabsPure(hist, st, tryClosePinned);
  assert.equal(hist.length, 0, '锁定标签不得误计入关闭历史栈');

  // 网页签与「新话题」签关闭后不进恢复栈
  const withTransient = layout(leaf('g1', [
    { type: 'board', key: 'board' },
    { type: 'new', key: 'new' },
    { type: 'browser', key: 'br1', browser: { url: 'https://example.test', controlMode: 'human' } },
  ], 'browser:br1'), 'g1');
  const afterCloseTransient = closeTabsPure(withTransient, ['browser:br1', 'new:new']);
  assert.deepEqual(recordClosedTabsPure([], withTransient, afterCloseTransient), [], '网页签与新话题签关闭后不记入恢复栈');
  assert.deepEqual(
    parseClosedTabHistory(JSON.stringify([
      { tab: { type: 'browser', key: 'br1', browser: { url: 'https://example.test', controlMode: 'human' } }, groupId: 'g1', index: 1 },
      { tab: { type: 'new', key: 'new' }, groupId: 'g1', index: 2 },
      { tab: T('keep-ok'), groupId: 'g1', index: 1 },
    ])).map((r) => tabId(r.tab)),
    ['topic:keep-ok'],
    '读取历史栈时自动滤掉网页签与新话题签',
  );

  // 依次关闭 b（索引 3）、p1（索引 1）
  const afterCloseB = closeTabPure(st, 'topic:b');
  hist = recordClosedTabsPure(hist, st, afterCloseB);
  st = afterCloseB;
  const afterCloseP1 = closeTabPure(st, 'project:p1');
  hist = recordClosedTabsPure(hist, st, afterCloseP1);
  st = afterCloseP1;
  assert.deepEqual(hist.map((r) => tabId(r.tab)), ['topic:b', 'project:p1']);

  // 第一次恢复：回到 p1 原索引 1 且保留完整子视图路由
  const r1 = reopenClosedTabPure(st, hist);
  assert.equal(tabId(r1.reopened.tab), 'project:p1');
  assert.deepEqual(findLeaf(r1.state.root, 'g1').tabs.map(tabId), ['board', 'project:p1', 'topic:a']);
  assert.equal(urlOf(r1.state), '/projects/p1/brief?v=1#sec');
  assertInvariants(r1.state, '恢复 p1');

  // 第二次恢复：回到 b 且自动转为常驻签（非 preview）
  const r2 = reopenClosedTabPure(r1.state, r1.history);
  assert.equal(tabId(r2.reopened.tab), 'topic:b');
  assert.equal(r2.history.length, 0);
  assert.deepEqual(findLeaf(r2.state.root, 'g1').tabs.map(tabId), ['board', 'project:p1', 'topic:a', 'topic:b']);
  assert.equal(findLeaf(r2.state.root, 'g1').tabs[3].preview, undefined);
  assertInvariants(r2.state, '恢复 b');

  // 历史为空时原样返回
  const rEmpty = reopenClosedTabPure(r2.state, []);
  assert.equal(rEmpty.reopened, null);
  assert.equal(rEmpty.state, r2.state);

  // 1b. 批量关闭（关闭右侧 4 张签）按倒序压栈，连按 4 次撤销关闭严格还原原顺序
  const batch0 = layout(leaf('g1', [
    { type: 'board', key: 'board' },
    T('r1'),
    T('r2'),
    T('r3'),
    T('r4'),
  ], 'board'), 'g1');
  const batchClosed = closeTabsToRightInGroupPure(batch0, 'g1', 'board');
  let batchHist = recordClosedTabsPure([], batch0, batchClosed);
  assert.deepEqual(batchHist.map((r) => tabId(r.tab)), ['topic:r4', 'topic:r3', 'topic:r2', 'topic:r1']);
  let batchCur = batchClosed;
  for (let i = 0; i < 4; i += 1) {
    const step = reopenClosedTabPure(batchCur, batchHist);
    batchCur = step.state;
    batchHist = step.history;
  }
  assert.deepEqual(findLeaf(batchCur.root, 'g1').tabs.map(tabId), ['board', 'topic:r1', 'topic:r2', 'topic:r3', 'topic:r4'], '批量关闭右侧后逐条恢复须还原原始从左到右顺序');
  assert.equal(batchHist.length, 0);

  // 2. 跳过栈顶已手动重新打开的标签：关 A 再关 B，手动重新打开 B 后，按一次撤销关闭直接找回 A
  const stSkip0 = layout(leaf('g1', [{ type: 'board', key: 'board' }, T('sa'), T('sb')], 'topic:sb'), 'g1');
  const stSkip1 = closeTabPure(stSkip0, 'topic:sa');
  let skipHist = recordClosedTabsPure([], stSkip0, stSkip1);
  const stSkip2 = closeTabPure(stSkip1, 'topic:sb');
  skipHist = recordClosedTabsPure(skipHist, stSkip1, stSkip2);
  const stManualB = openTabPure(stSkip2, T('sb'), { preview: false }).state;
  assert.equal(hasReopenableClosedTab(stManualB, skipHist), true);
  const skipRes = reopenClosedTabPure(stManualB, skipHist);
  assert.equal(tabId(skipRes.reopened.tab), 'topic:sa', '栈顶 B 已打开时一次按键直接找回真正的下一张已关标签 A');
  assert.equal(skipRes.history.length, 0);
  assert.equal(hasReopenableClosedTab(skipRes.state, skipRes.history), false);

  // 历史栈里仅剩一张且已在后台打开：直接激活，绝不复制第二份
  const stWithDup = layout(leaf('g1', [T('x'), T('y')], 'topic:y'), 'g1');
  const dupRes = reopenClosedTabPure(stWithDup, [{ tab: T('x'), groupId: 'g1', index: 0 }]);
  assert.deepEqual(shape(dupRes.state), [['g1', ['topic:x', 'topic:y'], 'topic:x']]);
  assert.equal(dupRes.history.length, 0);

  // 3. 原窗格合拢后编号绝不复用：关掉 g2 后再劈出新格得 g3，撤销关闭原 g2 标签时落回当前聚焦窗格 g1 而非串进无关的 g3
  const split2 = layout(split('s1', 'row', leaf('g1', [T('left'), T('other')]), leaf('g2', [T('right')])), 'g2');
  const collapsed = closeTabPure(split2, 'topic:right');
  const hCollapsed = recordClosedTabsPure([], split2, collapsed);
  assert.equal(leavesOf(collapsed.root).length, 1, 'g2 最后一张关闭后合拢');
  assert.equal(collapsed.nextGroupNum, 3, '合拢后记录单调下限，不再复用 g2');
  const collapsedRound = parsePaneLayout(serializePaneLayout(collapsed));
  assert.equal(collapsedRound.nextGroupNum, 3, 'nextGroupNum 持久化往返保留');
  const resplit = SL.splitTabPure(collapsedRound, T('other'), 'g1', 'right');
  assert.deepEqual(leavesOf(resplit.root).map((l) => l.id), ['g1', 'g3'], '再次拆分分配 g3，不复用已合拢的 g2');
  const focusedLeft = focusGroupPure(resplit, 'g1');
  const reopenedToFocus = reopenClosedTabPure(focusedLeft, hCollapsed);
  assert.deepEqual(shape(reopenedToFocus.state), [
    ['g1', ['topic:left', 'topic:right'], 'topic:right'],
    ['g3', ['topic:other'], 'topic:other'],
  ], '原 g2 已合拢且新格为 g3，恢复时应落到当前聚焦窗格 g1');
  assertInvariants(reopenedToFocus.state, '原窗格合拢再拆分后恢复');

  const withMorePins = layout(leaf('g1', [{ type: 'board', key: 'board', pinned: true }, T('p2', { pinned: true })], 'board'), 'g1');
  const clamped = reopenClosedTabPure(withMorePins, [{ tab: T('old'), groupId: 'g1', index: 0 }]);
  assert.deepEqual(findLeaf(clamped.state.root, 'g1').tabs.map(tabId), ['board', 'topic:p2', 'topic:old'], '不破坏锁定签靠左归组');
  assertInvariants(clamped.state, '锁定区夹紧恢复');

  // 4. 上限 20 条裁剪、服务端失效裁剪（透传 browserTopicKeys）与 sessionStorage 序列化往返
  let capHist = [];
  for (let i = 1; i <= 25; i += 1) {
    const prevS = layout(leaf('g1', [{ type: 'board', key: 'board' }, T(`c${i}`)], `topic:c${i}`), 'g1');
    const nextS = closeTabPure(prevS, `topic:c${i}`);
    capHist = recordClosedTabsPure(capHist, prevS, nextS);
  }
  assert.equal(capHist.length, MAX_CLOSED_TABS);
  assert.equal(tabId(capHist[0].tab), 'topic:c6');
  assert.equal(tabId(capHist[capHist.length - 1].tab), 'topic:c25');
  const parsedHist = parseClosedTabHistory(JSON.stringify([...capHist, { tab: { type: 'bad', key: 'x' }, groupId: 'g1', index: 0 }]));
  assert.equal(parsedHist.length, MAX_CLOSED_TABS);
  const prunedHist = pruneClosedTabHistoryPure(parsedHist, new Set(['c25', 'c24']), new Set(), undefined, true, undefined, new Set());
  assert.deepEqual(prunedHist.map((r) => tabId(r.tab)), ['topic:c24', 'topic:c25']);

  // 5. 命令式关闭与恢复往返
  SL.clearClosedTabHistory();
  for (const l of leavesOf(SL.getPaneLayout().root)) SL.closePaneGroup(l.id);
  SL.clearClosedTabHistory();
  SL.openTargetInGroup({ kind: 'topic', key: 'imp-1' }, { preview: false });
  SL.openTargetInGroup({ kind: 'topic', key: 'imp-2' }, { preview: false });
  SL.closePaneTab('topic:imp-2');
  SL.closePaneTab('topic:imp-1');
  assert.deepEqual(SL.getClosedTabHistory().map((r) => tabId(r.tab)), ['topic:imp-2', 'topic:imp-1']);
  assert.equal(tabId(SL.reopenLastClosedTab().reopened.tab), 'topic:imp-1');
  assert.equal(tabId(SL.reopenLastClosedTab().reopened.tab), 'topic:imp-2');
  assert.equal(SL.getClosedTabHistory().length, 0);

  // 6. 快捷键识别与拦截守卫：macOS Cmd+Shift+T、全平台 Ctrl+Shift+T 与备用 Option/Alt+Shift+T
  const cmdShiftT = { key: 'T', code: 'KeyT', metaKey: true, ctrlKey: false, altKey: false, shiftKey: true };
  const ctrlShiftT = { key: 'T', code: 'KeyT', metaKey: false, ctrlKey: true, altKey: false, shiftKey: true };
  const altShiftT = { key: 'ˇ', code: 'KeyT', metaKey: false, ctrlKey: false, altKey: true, shiftKey: true };
  assert.equal(mightBeWorkBarShortcut(cmdShiftT, true), true);
  assert.equal(mightBeWorkBarShortcut(cmdShiftT, false), false, '非 macOS 不拦截 Meta+Shift+T');
  assert.deepEqual(matchTabShortcut(cmdShiftT, [], '', true, true, false), { type: 'reopen-closed' });
  assert.equal(matchTabShortcut(cmdShiftT, [], '', false, false, false), null);
  for (const mac of [true, false]) {
    assert.equal(mightBeWorkBarShortcut(ctrlShiftT, mac), true);
    assert.equal(mightBeWorkBarShortcut(altShiftT, mac), true);
    assert.deepEqual(matchTabShortcut(ctrlShiftT, [], '', mac, true, false), { type: 'reopen-closed' });
    assert.deepEqual(matchTabShortcut(altShiftT, [], '', mac, true, false), { type: 'reopen-closed' });
    assert.deepEqual(matchTabShortcut({ ...ctrlShiftT, key: 'Process', keyCode: 229, isComposing: false }, [], '', mac, true, false), { type: 'reopen-closed' });
    assert.equal(matchTabShortcut({ ...ctrlShiftT, isComposing: true }, [], '', mac, true, false), null, '组字期豁免');
    assert.equal(matchTabShortcut(ctrlShiftT, [], '', mac, false, true), null, '模态弹层豁免');
  }

  // 7. 菜单入口、自然口语与键盘空栈放行源码守卫
  const barSrc2 = read('cv/PaneTabBar.tsx');
  const moreSrc2 = read('cv/SplitPaneMoreMenu.tsx');
  assert.match(barSrc2, /data-testid="pane-tab-ctx-reopen"/u, '标签右键菜单须提供撤销关闭入口');
  assert.match(barSrc2, /data-testid="work-tab-menu-reopen"/u, '单窗格更多菜单须提供撤销关闭入口');
  assert.match(moreSrc2, /data-testid="split-more-reopen"/u, '多窗格更多菜单须提供撤销关闭入口');
  assert.match(barSrc2, /<span>撤销关闭<\/span>/u, '统一菜单文案为「撤销关闭」');
  assert.match(moreSrc2, /<span className="sp-more-tx">撤销关闭<\/span>/u, '多窗格菜单文案统一为「撤销关闭」');
  assert.match(barSrc2, /if \(!hasClosed\)\s*\{[\s\S]*?if \(e\.altKey\)\s*\{[\s\S]*?guardOptionChar\([^)]*'ˇ'\)[\s\S]*?没有能找回的标签了/u, '空栈时 Cmd/Ctrl+Shift+T 放行宿主，Alt+Shift+T 拦截防 ˇ 并给轻提示');
  assert.match(barSrc2, /这一格 12 张都留着，先解锁或关一张再开/u, '12 张全受保护时弹出轻提示');
});

test('应用页不再自动收窄外侧主栏、全站统一手动折叠按钮与 /new 分屏开新话题', () => {
  const appTab = { type: 'app', key: 'demo/messages' };
  const singleApp = createInitialPaneLayout(appTab);
  const splitAppTopic = openBesidePure(singleApp, { kind: 'topic', key: 't1' });

  // 1) 不再暴露应用页自动收窄逻辑；宽屏(1440px)打开应用页或应用分屏均保持用户手动状态，仅 1024 档分屏仍触发分屏自动收窄
  assert.equal('shouldAutoMiniSideForApp' in SL, false, '已取消进入应用页自动收窄外侧主栏');
  assert.equal('isAppInSplitView' in SL, false, '不再残留未使用的 isAppInSplitView');
  assert.equal(shouldAutoMiniSideForSplit(singleApp, 1440), false);
  assert.equal(shouldAutoMiniSideForSplit(splitAppTopic, 1440), false);
  assert.equal(shouldAutoMiniSideForSplit(splitAppTopic, 1024), true, '1024 档多窗格分屏自动收窄保留不动');

  // 2) /new 路由与工作签往返解析，支持从聊天应用在右侧分屏打开 /new?project=p1
  const newTarget = parsePaneTarget('/new', '?project=p1');
  assert.deepEqual(newTarget, { kind: 'new', search: '?project=p1' });
  assert.equal(SL.paneTargetPathname(newTarget), '/new');
  assert.equal(paneTargetPath(newTarget), '/new?project=p1');
  assert.equal(paneTargetId(newTarget), 'new:new');
  assert.equal(paneSlotKey(newTarget), 'dyn:new:new');
  const wt = targetToWorkTab(newTarget);
  assert.deepEqual(wt, { type: 'new', key: 'new', route: { search: '?project=p1' } });
  assert.deepEqual(workTabToTarget(wt), newTarget);
  const openedSplit = openBesidePure(singleApp, newTarget);
  const leaves = leavesOf(openedSplit.root);
  assert.equal(leaves.length, 2, '在聊天应用页点开新话题应在右侧拆出第二窗格');
  assert.equal(leaves[1].activeTabId, 'new:new');

  // 3) 源码接线守卫：全站统一走 userCollapsed + PanelLeftClose/PanelLeftOpen 清晰方向按钮、移除 appSideExpanded 与内联 style 遮盖
  const sidebarSrc = read('cv/Sidebar.tsx');
  assert.doesNotMatch(sidebarSrc, /shouldAutoMiniSideForApp|useAppSideExpanded|setAppSideExpanded|appAutoMini/u);
  assert.match(sidebarSrc, /e\.code !== 'KeyB'/u, 'Sidebar 须支持 Cmd/Ctrl+B 切换侧栏展开收起');
  assert.match(sidebarSrc, /data-testid="side-collapse-btn"/u);
  assert.match(sidebarSrc, /<PanelLeftOpen\b/u, '收起态折叠按钮须使用带向右箭头的 PanelLeftOpen');
  assert.match(sidebarSrc, /<PanelLeftClose\b/u, '展开态折叠按钮须使用带向左箭头的 PanelLeftClose');
  const toggleBtnBlock = sidebarSrc.slice(
    sidebarSrc.indexOf('className="side-toggle"'),
    sidebarSrc.indexOf('</button>', sidebarSrc.indexOf('className="side-toggle"')) + 9,
  );
  assert.doesNotMatch(toggleBtnBlock, /style=\{\{/u, '折叠按钮不再用内联 style 压死悬停底色与高亮');
  const storeSrc = read('cv/store.ts');
  assert.doesNotMatch(storeSrc, /appSideExpanded/u, 'store.ts 不再保留 appSideExpanded 状态或本地存储读写');
  const desktopCss = read('cv/desktop-v4.css');
  assert.match(
    desktopCss,
    /\.side\.a-side\.mini\s+\.brand\s*\{[^}]*flex-direction:\s*column/u,
    '收起窄轨顶部改为竖排，避免 Logo 与展开按钮横排拥挤',
  );
  const shellSrc = read('cv/Shell.tsx');
  assert.match(shellSrc, /if \(slotKey === 'new:new'\) return <NewTopicPage \/>;/u);
  const newTopicSrc = read('cv/NewTopic.tsx');
  assert.match(newTopicSrc, /usePaneLocation\(/u, 'NewTopic 须读窗格隔离路由，支持分屏内带 ?project=');
  assert.match(newTopicSrc, /usePaneNavigate\(/u);
});

test('单窗格命中已有非激活标签时 openBesidePure 拆移至右侧新窗格，openInSplit 按真实分屏返回布尔值', () => {
  const butlerTab = { type: 'butler', key: 'butler' };
  const appTab = { type: 'app', key: 'demo/messages' };
  const singleWithBoth = openTabPure(createInitialPaneLayout(butlerTab), appTab).state;
  assert.deepEqual(shape(singleWithBoth), [['g1', ['butler:butler', 'app:demo/messages'], 'app:demo/messages']]);

  // 单窗格内已有「管家」但当前在看聊天应用页：点转管家必须把管家拆移到右侧新窗格，左侧保住应用页且不重签
  const splitButler = openBesidePure(singleWithBoth, { kind: 'butler' });
  assertInvariants(splitButler);
  assert.deepEqual(shape(splitButler), [
    ['g1', ['app:demo/messages'], 'app:demo/messages'],
    ['g2', ['butler:butler'], 'butler:butler'],
  ]);
  assert.equal(splitButler.focusedGroupId, 'g2');
  assert.equal(allTabsOf(splitButler).length, 2, '拆移已有标签不得复制出重复标签');
  assert.equal(paneViewOf(splitButler, 1440), 'split');
  assert.notEqual(splitButler.focusedGroupId, singleWithBoth.focusedGroupId);
  assert.equal(shouldAutoMiniSideForSplit(splitButler, 1440), false, '宽屏应用分屏不再自动收窄外侧主栏');

  // 单窗格且目标就是当前唯一激活签：不会假拆出新窗格
  const onlyApp = createInitialPaneLayout(appTab);
  const sameApp = openBesidePure(onlyApp, { kind: 'app', key: 'demo/messages' });
  assertInvariants(sameApp);
  assert.equal(leavesOf(sameApp.root).length, 1);
  assert.equal(paneViewOf(sameApp, 1440), 'single');
  assert.equal(sameApp.focusedGroupId, onlyApp.focusedGroupId);

  // 多窗格下目标和当前页同在聚焦窗格：不强制改排用户多窗格，但焦点窗格未变化（据此不误弹「已在右侧分屏」）
  const twoPanesSameHome = layout(split('s1', 'row', leaf('g1', [butlerTab, appTab], 'app:demo/messages'), leaf('g2', [T('t1')])), 'g1');
  const switchedInPlace = openBesidePure(twoPanesSameHome, { kind: 'butler' });
  assertInvariants(switchedInPlace);
  assert.equal(switchedInPlace.focusedGroupId, 'g1');

  // 源码接线守卫：openInSplit 须返回 boolean，且 Shell 依据真实分屏结果返回
  const paneCtxSrc = read('cv/PaneContext.tsx');
  assert.match(paneCtxSrc, /openInSplit\?:\s*\(target:\s*PaneTarget\)\s*=>\s*boolean;/u);
  const keepAliveSrc = read('lib/keepAlive.tsx');
  assert.match(keepAliveSrc, /openInSplit\?:\s*\(target:\s*PaneTarget\)\s*=>\s*boolean;/u);
  const shellSrc = read('cv/Shell.tsx');
  assert.match(shellSrc, /const onOpenInSplit = useCallback\(\(target: PaneTarget\): boolean =>/u);
  assert.match(shellSrc, /paneViewOf\(next, viewportWidth\) === 'split' && next\.focusedGroupId !== beforeFocusedId/u);
});

test('同窗格标签栏横向拖拽让位与水平 FLIP 补位纯函数：不等宽换位、锁定分区隔离、滞回防抖与减弱动效守卫', () => {
  // 1. 不等宽标签（短固定「看板」72px 与宽话题签 210px）：宽签往左跨过窄签、窄签往右跨过宽签均能自然换位且不越界
  const mixed = [
    { id: 'board', left: 0, width: 72, pinned: false },
    { id: 'topic:a', left: 76, width: 210, pinned: false },
    { id: 'topic:b', left: 290, width: 140, pinned: false },
  ];
  // 拖动宽签 topic:a（宽 210）往左贴边（desiredLeft = -40 -> 夹紧到 0），跨过中点 38，board 向右让出 214px
  const wideLeft = computeInlineTabDrag(mixed, 'topic:a', -40, 1);
  assert.ok(wideLeft);
  assert.equal(wideLeft.targetIdx, 0, '宽签向左夹紧到 0 必须能跨过更窄的看板签');
  assert.equal(wideLeft.dragDx, -76);
  assert.equal(wideLeft.shifts.get('board'), 214);
  assert.equal(wideLeft.shifts.has('topic:b'), false);

  // 拖动窄签 board（宽 72）往右穿过 topic:a（中点 107）到达末位
  const narrowRight = computeInlineTabDrag(mixed, 'board', 360, 0);
  assert.ok(narrowRight);
  assert.equal(narrowRight.targetIdx, 2);
  assert.equal(narrowRight.shifts.get('topic:a'), -76);
  assert.equal(narrowRight.shifts.get('topic:b'), -76);

  // 中点附近 4px 滞回防抖：刚过中点 2px 不翻槽，超过 4px 才换位
  const nearMid = computeInlineTabDrag(mixed, 'board', 109, 0);
  assert.equal(nearMid.targetIdx, 0, '中点 107 + 2px 在滞回死区内不抖动翻槽');
  const pastMid = computeInlineTabDrag(mixed, 'board', 112, 0);
  assert.equal(pastMid.targetIdx, 1, '越过滞回阈后立刻让位');
  assert.equal(pastMid.shifts.get('topic:a'), -76);

  // 2. 锁定区与普通区严格隔离：普通签不能侵入锁定区，锁定签不能侵入普通区；单签分区返回 null 不做假拖动
  const zoned = [
    { id: 'board', left: 0, width: 72, pinned: true },
    { id: 'topic:p1', left: 76, width: 120, pinned: true },
    { id: 'topic:u1', left: 208, width: 140, pinned: false },
    { id: 'topic:u2', left: 352, width: 140, pinned: false },
  ];
  const unpinnedLeft = computeInlineTabDrag(zoned, 'topic:u2', 0, 3);
  assert.ok(unpinnedLeft);
  assert.equal(unpinnedLeft.targetIdx, 2, '普通签左拖最远停在普通区首位，绝不越过锁定分隔线');
  assert.equal(unpinnedLeft.dragDx, -144);
  assert.equal(unpinnedLeft.shifts.get('topic:u1'), 144);
  assert.equal(unpinnedLeft.shifts.has('board'), false);
  assert.equal(unpinnedLeft.shifts.has('topic:p1'), false);

  const pinnedRight = computeInlineTabDrag(zoned, 'board', 400, 0);
  assert.ok(pinnedRight);
  assert.equal(pinnedRight.targetIdx, 1, '锁定签右拖最远停在锁定区末位');
  assert.equal(pinnedRight.shifts.get('topic:p1'), -76);
  assert.equal(pinnedRight.shifts.has('topic:u1'), false);

  const soloPinned = [
    { id: 'board', left: 0, width: 72, pinned: true },
    { id: 'topic:u1', left: 84, width: 140, pinned: false },
  ];
  assert.equal(computeInlineTabDrag(soloPinned, 'board', 100, 0), null, '单签锁定区不启动同栏重排');
  assert.equal(computeInlineTabDrag(soloPinned, 'topic:u1', 0, 1), null, '单签普通区不启动同栏重排');

  // 3. 水平 FLIP 计划：首次挂载不动、锁定/关签/重排算准位移、批量新入超过 3 张克制静默
  assert.deepEqual(
    computeTabStripFlip(new Map(), new Map([['board', 0], ['topic:a', 76]])),
    { moves: new Map(), entered: [] },
    '首次挂载前无旧位置，不得播入场动画',
  );
  const flipPin = computeTabStripFlip(
    new Map([['board', 0], ['topic:a', 76], ['topic:b', 220]]),
    new Map([['topic:b', 0], ['board', 152], ['topic:a', 228], ['topic:c', 372]]),
  );
  assert.equal(flipPin.moves.get('topic:b'), 220);
  assert.equal(flipPin.moves.get('board'), -152);
  assert.equal(flipPin.moves.get('topic:a'), -152);
  assert.deepEqual(flipPin.entered, ['topic:c']);

  const bulkAdd = computeTabStripFlip(
    new Map([['board', 0]]),
    new Map([['board', 0], ['topic:1', 76], ['topic:2', 200], ['topic:3', 324], ['topic:4', 448]]),
  );
  assert.deepEqual(bulkAdd.entered, [], '单批新增超过 3 张不齐闪入场');

  // 3b. 横向滚动收回与超 1200px 长距离锁定归位（必改 2 + 放宽 maxDelta 回归）
  // 复现 A：12 张签滚最右（scrollLeft 214），关掉中间一张（宽 112px）后浏览器收回 scrollLeft 到 102：
  // 左侧标签视觉左沿右移 112px（dx = -112 平滑右滑），右侧标签内容左移 112 与滚动收回 112 抵消（视觉不动，不进 moves）
  const closeAtRight = computeTabStripFlip(
    new Map([['board', 0], ['topic:l1', 76], ['topic:l2', 188], ['topic:r1', 412], ['topic:r2', 524]]),
    new Map([['board', 0], ['topic:l1', 76], ['topic:l2', 188], ['topic:r1', 300], ['topic:r2', 412]]),
    { prevScrollLeft: 214, nextScrollLeft: 102 },
  );
  assert.equal(closeAtRight.moves.get('board'), -112);
  assert.equal(closeAtRight.moves.get('topic:l1'), -112);
  assert.equal(closeAtRight.moves.get('topic:l2'), -112);
  assert.equal(closeAtRight.moves.has('topic:r1'), false, '右侧签内容左移与滚动收回抵消，不得先右跳再滑回');
  assert.equal(closeAtRight.moves.has('topic:r2'), false);

  // 复现 B：分屏原窗格带滚动（scrollLeft 30）跨格拖走一张（宽 112px）后滚动归 0：
  // 左侧签 dx = -30，右侧签从视觉位 194 滑向 112（dx = +82，而非未扣滚动时的 +112）
  const crossPaneScroll = computeTabStripFlip(
    new Map([['board', 0], ['topic:r1', 224]]),
    new Map([['board', 0], ['topic:r1', 112]]),
    { prevScrollLeft: 30, nextScrollLeft: 0 },
  );
  assert.equal(crossPaneScroll.moves.get('board'), -30);
  assert.equal(crossPaneScroll.moves.get('topic:r1'), 82);

  // 12 张满条最右签锁定归位跨度超过 1200px 时默认不截断，仍平滑滑移
  const longPin = computeTabStripFlip(
    new Map([['board', 0], ['topic:end', 1280]]),
    new Map([['topic:end', 0], ['board', 120]]),
    { prevScrollLeft: 214, nextScrollLeft: 214 },
  );
  assert.equal(longPin.moves.get('topic:end'), 1280, '默认不设 1200px 上限，避免满条最右签锁定直接瞬移');
  assert.equal(longPin.moves.get('board'), -120);

  // 4. 源码与样式守卫：仅 transform/opacity/color 过渡、prefers-reduced-motion 降级、strip.scrollTo 平滑滚入且无 scrollIntoView
  const barSrc = read('cv/PaneTabBar.tsx');
  const dCss = read('cv/desktop-v4.css');
  assert.match(barSrc, /strip\.scrollTo\(\{ left: nextLeft, behavior: scrollBehavior\(\) \}\)/u, '激活签滚入视野须经 scrollBehavior 平滑横滚');
  assert.match(
    barSrc,
    /restLeft[\s\S]*?strip\.scrollTo\(\{ left: nextLeft, behavior: scrollBehavior\(\) \}\)[\s\S]*?\[activeTabId, activeTabPinned, draggingTabId, inlineDraggingId, syncFade\]/u,
    '激活签滚入视野须随 activeTabId/activeTabPinned 变化触发并扣除在途 FLIP 位移，锁定末尾签后自动滚回可见区且关非激活签不误拽回',
  );
  assert.match(
    barSrc,
    /computeTabStripFlip\(effectivePrev, nextLefts, \{ prevScrollLeft, nextScrollLeft \}\)/u,
    '水平 FLIP 须传入变化前后的 scrollLeft 换算视觉坐标',
  );
  assert.match(
    barSrc,
    /collectRestingStripLefts\(strip\)/u,
    '标签列表未变但单签宽度变化时须用去变换静置坐标刷新基线',
  );
  assert.match(
    barSrc,
    /for \(const tabEl of el\.querySelectorAll<HTMLElement>\('\.wt-tab\[data-tab-id\]'\)\) ro\.observe\(tabEl\)/u,
    'ResizeObserver 须同步监听每张标签宽度变化',
  );
  assert.doesNotMatch(barSrc, /\.scrollIntoView\(/u, '不得调用 scrollIntoView 引发看板或外层容器跳动');
  assert.match(barSrc, /prefersReducedMotion\(\)/u, 'JS FLIP 须尊重系统减弱动效设置');
  assert.match(dCss, /\.ptb\.is-inline-dragging\s+\.wt-tab:not\(\.dragging\)\s*\{[^}]*transition:\s*transform\s+var\(--ui-dur-glide\)/u);
  assert.match(dCss, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.wt-tab[\s\S]*?transition:\s*none;/u);
});

test('满 12 普通签撤销关闭补记挤掉签并提示，且收口菜单文案、悬停提示、无障碍与死代码清理', () => {
  // 1. 满 12 张普通签时撤销关闭：被挤掉的最早普通签补记进恢复历史并由 evicted 返回，再按一次可找回
  const full12 = layout(leaf('g1', [
    { type: 'board', key: 'board' },
    ...Array.from({ length: 11 }, (_, i) => T(`n${i + 1}`, { title: `话题 ${i + 1}` })),
  ], 'topic:n11'), 'g1');
  const closedOne = closeTabPure(full12, 'topic:n11');
  let hist = recordClosedTabsPure([], full12, closedOne);
  const refilled = openTabPure(closedOne, T('n12', { title: '话题 12' }), { preview: false }).state;
  assert.equal(findLeaf(refilled.root, 'g1').tabs.length, 12);

  const reopened = reopenClosedTabPure(refilled, hist);
  assert.equal(tabId(reopened.reopened.tab), 'topic:n11', '找回刚关掉的 n11');
  assert.deepEqual(reopened.evicted.map(tabId), ['topic:n1'], '满 12 签时返回被挤掉的最早普通签 n1');
  assert.deepEqual(reopened.history.map((r) => tabId(r.tab)), ['topic:n1'], '被挤掉的 n1 补记进关闭历史栈，不再永久丢失');
  const reopenedEvicted = reopenClosedTabPure(reopened.state, reopened.history);
  assert.equal(tabId(reopenedEvicted.reopened.tab), 'topic:n1', '再次撤销关闭可找回刚被挤掉的 n1');
  assertInvariants(reopenedEvicted.state, '满 12 签连续撤销关闭');

  // 命令式 reopenLastClosedTab 同样同步更新历史栈并返回 evicted
  SL.clearClosedTabHistory();
  for (const l of leavesOf(SL.getPaneLayout().root)) SL.closePaneGroup(l.id);
  SL.clearClosedTabHistory();
  for (let i = 1; i <= 11; i += 1) SL.openTargetInGroup({ kind: 'topic', key: `f${i}` }, { preview: false });
  SL.closePaneTab('topic:f11');
  SL.openTargetInGroup({ kind: 'topic', key: 'f12' }, { preview: false });
  const impReopen = SL.reopenLastClosedTab();
  assert.equal(tabId(impReopen.reopened.tab), 'topic:f11');
  assert.deepEqual(impReopen.evicted.map(tabId), ['topic:f1']);
  assert.deepEqual(SL.getClosedTabHistory().map((r) => tabId(r.tab)), ['topic:f1']);
  SL.clearClosedTabHistory();

  // 1b. 满 12 张撤销关闭挤出最早签时的轻提示：说明被收起的名称并提示再按快捷键可找回
  const fakeKey = '8'.repeat(32);
  const reopenSnap = { topics: [{ key: fakeKey, title: '给订单接口补集成测试' }] };
  assert.equal(formatReopenEvictedToast([], reopenSnap, '⌥⇧T'), null);
  assert.equal(
    formatReopenEvictedToast([{ type: 'topic', key: fakeKey }], reopenSnap, '⌥⇧T'),
    '这一格满 12 张了，先收起了「给订单接口补集成测试」，再按 ⌥⇧T 可以找回',
  );
  assert.equal(
    formatReopenEvictedToast([{ type: 'topic', key: fakeKey }], reopenSnap, 'Alt+Shift+T'),
    '这一格满 12 张了，先收起了「给订单接口补集成测试」，再按 Alt+Shift+T 可以找回',
  );
  const unnamedReopenToast = formatReopenEvictedToast([{ type: 'topic', key: fakeKey }], null, '⌥⇧T');
  assert.equal(unnamedReopenToast, '这一格满 12 张了，先收起了最早的一张，再按 ⌥⇧T 可以找回');
  assert.ok(!unnamedReopenToast.includes(fakeKey), '解析不到标题时绝不把 32 位 key 露给用户');
  assert.equal(
    formatReopenEvictedToast([{ type: 'new', key: 'new' }], reopenSnap, '⌥⇧T'),
    '这一格满 12 张了，先收起了「新话题」',
    '新话题签不进关闭历史，不得误提示再按快捷键可找回',
  );
  assert.equal(
    formatReopenEvictedToast(
      [{ type: 'browser', key: 'b1', title: '文档站', browser: { url: 'https://docs.example.com', controlMode: 'human' } }],
      reopenSnap,
      '⌥⇧T',
    ),
    '这一格满 12 张了，先收起了「文档站」',
    '普通网页签不进关闭历史，不得误提示再按快捷键可找回',
  );

  // 2. 文案、图标、无障碍、死代码与术语统一守卫
  const barSrc = read('cv/PaneTabBar.tsx');
  const splitSrc = read('cv/splitLayout.ts');
  const wtSrc = read('cv/workTabs.ts');
  assert.match(barSrc, /formatReopenEvictedToast\(/u, '撤销关闭挤掉普通签时须弹出带找回提示的轻提示');
  assert.doesNotMatch(barSrc, /锁定这张|解锁这张/u, '菜单文案须统一为锁定标签/解锁标签');
  assert.match(barSrc, /activeTab\.pinned \? '解锁标签' : '锁定标签'/u);
  assert.match(barSrc, /ctxTab\.pinned \? '解锁标签' : '锁定标签'/u);
  assert.match(barSrc, /预览中 · 双击保持打开/u);
  assert.doesNotMatch(barSrc, /<Pin\b/u, '保持打开不再复用易与锁定混淆的 Pin 图标');
  assert.match(barSrc, /data-testid="wt-tab-lock-badge"\s+role="img"/u, '只读锁标记补充 role="img" 便于读屏朗读');
  assert.doesNotMatch(barSrc, /\bBOARD_TAB_ID\b/u, '清理未使用的 BOARD_TAB_ID 导入');
  assert.equal('setPaneTabPinned' in SL, false, '清理无调用方的 setPaneTabPinned 死代码');
  assert.doesNotMatch(splitSrc, /选项卡/u, 'splitLayout.ts 统一称“标签”');
  assert.doesNotMatch(wtSrc, /选项卡/u, 'workTabs.ts 统一称“标签”');
});
