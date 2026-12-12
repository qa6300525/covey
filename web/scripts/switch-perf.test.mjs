// 切页、切标签不卡的回归测试：手机大厅先画两屏再补齐、行 memo、屏外行跳过渲染；保活页露出不重播入场动画；
// 新步骤不按下标等；通知条不在切页时强制重算样式；侧栏悬停同一行不重复量；快切跳页时弹窗当场消失。纯函数加源码接线检查，不起浏览器。
// 跑：npm run test:switch-perf
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { LOBBY_FIRST_ROWS, lobbyRowsShown, sameLobbyRow } from '../client/src/cv/mobileLobby.ts';
import { firstStagger } from '../client/src/cv/firstStagger.ts';
import { finishReplayedAnimations } from '../client/src/lib/revealAnimations.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');
const row = (key, kind, more = {}) => ({ key, kind, to: `/x/${key}`, name: key, preview: '', tone: 'done', word: '', at: 1, unread: 0, ...more });

test('大厅换筛选先画前一段：几百行的「全部」只画前 LOBBY_FIRST_ROWS 行，放开后画全量', () => {
  const head = Array.from({ length: 10 }, (_, i) => row(`project:p${i}`, 'project'));
  const topics = Array.from({ length: 300 }, (_, i) => row(`t${i}`, 'topic'));
  const view = { feed: [...head, ...topics], earlierProjects: [] };
  const first = lobbyRowsShown(view, 'all', false);
  assert.equal(first.truncated, true);
  assert.equal(first.headFeed.length, 10);
  assert.equal(first.topicFeed.length, LOBBY_FIRST_ROWS - 10);
  assert.equal(first.allHead.length, 10, '历史专项入口按全量头部判断要不要出');
  const all = lobbyRowsShown(view, 'all', true);
  assert.equal(all.truncated, false);
  assert.equal(all.headFeed.length + all.topicFeed.length, 310);
});

test('大厅短列表不截：总行数不超过 LOBBY_FIRST_ROWS 时第一帧就画全，后面几节（群聊、历史专项）不往后挪', () => {
  const view = { feed: Array.from({ length: 5 }, (_, i) => row(`t${i}`, 'topic')), earlierProjects: [] };
  const shown = lobbyRowsShown(view, 'running', false);
  assert.equal(shown.truncated, false);
  assert.equal(shown.shownFeed.length, 5);
});

test('大厅「专项」档把历史专项算进总数：活跃少、历史多也先只画前一段，历史专项等补齐了再出', () => {
  const view = { feed: Array.from({ length: 6 }, (_, i) => row(`project:a${i}`, 'project')),
    earlierProjects: Array.from({ length: 40 }, (_, i) => row(`project:h${i}`, 'project')) };
  const shown = lobbyRowsShown(view, 'projects', false);
  assert.equal(shown.truncated, true);
  assert.equal(shown.shownFeed.length, 6);
});

test('大厅行比较：快照刷新后新建的同字段行对象不重画，字段或别的入参变了才重画', () => {
  const topic = { key: 't1' };
  const a = { item: row('t1', 'topic', { topic }), now: 100 };
  assert.equal(sameLobbyRow(a, { item: { ...a.item }, now: 100 }), true, '只是对象换了一个');
  assert.equal(sameLobbyRow(a, { item: { ...a.item, preview: '新的一句' }, now: 100 }), false);
  assert.equal(sameLobbyRow(a, { item: { ...a.item, topic: { key: 't1' } }, now: 100 }), false, '话题对象换了（快照里它变了）');
  assert.equal(sameLobbyRow(a, { item: { ...a.item }, now: 130 }), false, '时钟走了，时间字要重算');
  assert.equal(sameLobbyRow(a, { item: { ...a.item }, now: 100, onActivityAction: () => {} }), false);
});

test('步骤逐条错开只给第一批：后到的新步骤延迟为 0，已有行的下标不随列表挪动变', () => {
  const s = firstStagger();
  assert.equal(s.at('a', 0), 0);
  assert.equal(s.at('b', 1), 1);
  assert.equal(s.at('c', 2), 2);
  s.seal();
  assert.equal(s.at('d', 7), 0, '新来的第 8 步不再等 700ms');
  assert.equal(s.at('b', 0), 1, '列表挪动后仍用第一次的下标，不会倒回透明');
});

test('保活页露出：有终点的动画放到终点，一直转的不动', () => {
  const calls = [];
  const anim = (end) => ({ effect: { getComputedTiming: () => ({ endTime: end }) }, finish: () => calls.push(end) });
  const root = { getAnimations: (opts) => (assert.deepEqual(opts, { subtree: true }), [anim(300), anim(Infinity), anim(950)]) };
  assert.equal(finishReplayedAnimations(root), 2);
  assert.deepEqual(calls, [300, 950]);
});

test('接线：大厅行 memo + 虚拟列表；保活池露出时收尾动画；过程流用 firstStagger', () => {
  const lobby = read('cv/MobileLobbyPage.tsx');
  assert.match(lobby, /const PinnedRow = React\.memo\(function PinnedRow[\s\S]*?\}, sameLobbyRow\);/u);
  assert.match(lobby, /const FeedRow = React\.memo\(function FeedRow[\s\S]*?\}, sameLobbyRow\);/u);
  assert.match(lobby, /<VirtualRows\b/u, '手机大厅长列表改用虚拟列表，不再一次把几百张卡全挂进 DOM');
  assert.doesNotMatch(lobby, /onActivityAction=\{item\.kind === 'activity' \? \(\) =>/u, '全部动态行的回调要稳定，不然 memo 挡不住');
  const ka = read('lib/keepAlive.tsx');
  assert.match(ka, /if \(active && !was && root && typeof root\.getAnimations === 'function'\) finishReplayedAnimations\(root\);/u);
  const wf = read('cv/Waterfall.tsx');
  assert.equal((wf.match(/staggerIndex=\{live && \w+\.shown\.length <= 8 \? stagger\.at\(item\.key, idx\) : undefined\}/gu) || []).length, 2);
});

test('接线：通知条显式传 dir 并 memo（缺省 dir 时 Sonner 每次重画都 getComputedStyle(<html>)，切页那一刻整页强制重算样式）', () => {
  const src = read('components/ui/sonner.tsx');
  assert.match(src, /const Toaster = React\.memo\(function Toaster/u);
  assert.match(src, /<Sonner\s+dir="ltr"/u);
});

test('接线：侧栏悬停同一行不再量位置、不再重画；快切跳页时弹窗不淡出', () => {
  const motion = read('components/ui/motion.tsx');
  assert.match(motion, /row === atRow\.current/u);
  assert.match(motion, /was\.on && was\.y === top && was\.h === h \? was :/u);
  const qs = read('cv/QuickSwitch.tsx');
  assert.match(qs, /className=\{jumping \? 'qs transition-none' : 'qs'\}/u);
  assert.match(qs, /backdropClassName=\{jumping \? 'qs-scrim transition-none' : 'qs-scrim'\}/u);
});

test('样式：侧栏话题行屏幕外跳过渲染；手机大厅改用虚拟列表不再对 .m-feed-card 设 content-visibility: auto', () => {
  const decls = (rel, selector) => {
    const out = {};
    postcss.parse(read(rel)).walkRules((r) => {
      if (r.selectors.some((s) => s.replace(/\s+/gu, ' ') === selector)) r.walkDecls((d) => { out[d.prop] = d.value; });
    });
    return out;
  };
  const lobby = decls('cv/m/lobby-history.css', '.cv.m .m-feed-card');
  assert.notEqual(lobby['content-visibility'], 'auto');
  const side = decls('cv/desktop-v4.css', '.cv:not(.m) .a-side .a-grpb > .a-tp');
  assert.equal(side['content-visibility'], 'auto');
  assert.match(side['contain-intrinsic-height'] || '', /^auto \d+px$/u);
});
