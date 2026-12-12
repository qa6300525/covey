// 手机上展开的动态组、单条动态、过程和产物“过一会儿闪一下自己折起来”：动态组 key 沿用和本页展开记忆的单测。
// 跑 npm run test:feedfold
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as F from '../client/src/cv/feedRows.ts';
import * as C from '../client/src/cv/collab.ts';
import * as M from '../client/src/cv/foldMemory.ts';
import { computeFeedStart } from '../client/src/cv/topicSlot.ts';

const src = (p) => readFileSync(new URL(`../client/src/cv/${p}`, import.meta.url), 'utf8');

const L1 = 'lead1';
const subs = ['t1', 't2', 't3', 't4', 't5', 't6', 't7'];
const snap = {
  butler_key: 'butler',
  projects: [{ key: 'p1', title: '排期瓶颈', lead_topic_key: L1, status: '在做', started_at: 100, updated_at: 500 }],
  topics: subs.map((k, i) => ({ key: k, number: 1940 + i, title: k, kind: 'topic', project_key: 'p1', state: '在做', updated_at: 300 })),
};
const ctx = { mode: 'chat', room: { lead: { key: L1, project: 'p1' } }, topicKey: L1, butlerKey: 'butler', snap };
const BASE = 1796522400;
const mk = (topic_key, seq, role, off, extra = {}) => ({
  key: `${topic_key}:${seq}`, seq, role, status: 'done', body: `${topic_key}-${seq}`, job_id: role === 'agent' ? `j-${topic_key}-${seq}` : null,
  started_at: BASE + off, ended_at: BASE + off + 5, room_at: BASE + off, artifacts: [], topic_key, ...extra,
});
const relay = (i) => mk(subs[i % subs.length], 10 + i, 'agent', 1000 + i * 60, { relayed_at: BASE + 1000 + i * 60 });
const wake = (seq, off) => mk(L1, seq, 'event', off, { event: 'wake', wake: { why: '巡检', text: `巡检 ${seq}` } });

// 负责人页：几轮对话之后来了一串交回和调度（截图里那样），手机窗口 8 组，停在底部跟随
function leadRoom(nRelays) {
  const raw = [];
  for (let n = 0; n < 4; n += 1) {
    raw.push(mk(L1, 2 * n + 1, 'owner', n * 100), mk(L1, 2 * n + 2, 'agent', n * 100 + 10));
  }
  for (let i = 0; i < nRelays; i += 1) {
    raw.push(relay(i));
    if (i === 5) raw.push(wake(50, 1000 + i * 60 + 30));
  }
  return C.groupTurns(raw);
}
const shownRows = (groups, win = 8) => F.buildFeedRows(groups.slice(computeFeedStart(groups.length, win, -1)), ctx);
const clusterOf = (rows) => rows.find((r) => r.kind === 'cluster');

test('贴底跟随时来了新交回：窗口起点后挪把动态组第一条挤出去，组的 key 不变（不重挂、不折起）', () => {
  const before = shownRows(leadRoom(12));
  const after = shownRows(leadRoom(13));
  const a = clusterOf(before);
  const b = clusterOf(after);
  // 改前：key 按第一条定，第一条被挤出窗口 key 就变了
  assert.notEqual(a.key, b.key, '前提：两次画的动态组第一条不同');
  const kept = F.keepClusterKeys(before, after);
  assert.equal(clusterOf(kept).key, a.key, '沿用上一次的 key');
  // 连着来几条也一直是同一个 key
  let prev = before;
  for (let n = 13; n <= 18; n += 1) {
    prev = F.keepClusterKeys(prev, shownRows(leadRoom(n)));
    assert.equal(clusterOf(prev).key, a.key, `来到第 ${n} 条时 key 不变`);
  }
});

test('组被对话块拆成两段：只有一段沿用旧 key，另一段用自己的，key 不重复', () => {
  const prev = F.buildFeedRows(C.groupTurns([0, 1, 2, 3, 4, 5].map(relay)), ctx);
  assert.equal(prev.length, 1);
  const split = [relay(0), relay(1), relay(2), mk(L1, 99, 'agent', 1150, { source: 'wake', auto: true }), relay(3), relay(4), relay(5)];
  const next = F.keepClusterKeys(prev, F.buildFeedRows(C.groupTurns(split), ctx));
  const keys = next.map((r) => r.key);
  assert.equal(new Set(keys).size, keys.length, 'key 不重复');
  assert.equal(next.filter((r) => r.kind === 'cluster' && r.key === prev[0].key).length, 1, '旧 key 只给一段');
});

test('认不出的组照旧用自己第一条的 key，和别的组撞了换一个没人用的', () => {
  const it = (k) => ({ kind: 'act', key: k, actKind: 'relay', tier: 2, pinned: false, bucket: 'relay', turn: {}, group: {}, at: 1 });
  const cl = (...ks) => ({ kind: 'cluster', key: `cl:${ks[0]}`, items: ks.map(it), summary: '', fromAt: 1, toAt: 1, at: 1 });
  const dialog = { kind: 'dialog', key: 'd', group: {}, autoReport: false, at: 1 };
  // 上一次 [q, r] 是一组（cl:q）；这一次 [p, r] 认出 r 拿走 cl:q，[q, s] 自己第一条也是 q
  const next = F.keepClusterKeys([cl('q', 'r')], [cl('p', 'r'), dialog, cl('q', 's')]);
  assert.equal(next[0].key, 'cl:q');
  assert.notEqual(next[2].key, 'cl:q');
  assert.equal(new Set(next.map((r) => r.key)).size, 3);
  // 没有可沿用的就原样返回同一个数组
  const plain = [cl('a', 'b')];
  assert.equal(F.keepClusterKeys(null, plain), plain);
  assert.equal(F.keepClusterKeys([dialog], plain), plain);
  assert.equal(F.keepClusterKeys([cl('a', 'b')], plain), plain);
});

test('本页展开记忆：按条记，组里任一条记成开就是开，换页互不影响，同一页回来还在', () => {
  const s = M.foldScope('lead:fold-test');
  assert.equal(s.any(['cl|a', 'cl|b']), undefined, '没动过照默认');
  s.set(['cl|a', 'cl|b', 'cl|c'], true);
  // 第一条 a 被挤出窗口，新来 d：剩下的 b、c 还认得出是开着的组
  assert.equal(s.any(['cl|b', 'cl|c', 'cl|d']), true);
  s.set(['cl|b', 'cl|c', 'cl|d'], false);
  assert.equal(s.any(['cl|b', 'cl|c', 'cl|d']), false);
  // 单条时点开（ActRow 顺手记 cl|x），之后和调度并成组，组也开着
  s.set('cl|x', true);
  assert.equal(s.any(['cl|x', 'cl|w']), true);
  assert.equal(M.foldScope('lead:fold-test'), s, '进二级页再回来是同一份');
  assert.notEqual(M.foldScope('topic:other'), s);
  let hits = 0;
  const off = s.subscribe(['act|k'], () => { hits += 1; });
  s.set('act|k', true);
  s.set('act|k', true);
  off();
  s.set('act|k', false);
  assert.equal(hits, 1, '值没变不通知，退订后不通知');
});

test('本页展开记忆有上限：条数和页数超了丢最旧的', () => {
  const s = M.foldScope('lead:fold-cap');
  for (let i = 0; i < M.FOLD_MAX + 10; i += 1) s.set(`act|${i}`, true);
  assert.equal(s.get('act|0'), undefined);
  assert.equal(s.get(`act|${M.FOLD_MAX + 9}`), true);
  const first = M.foldScope('cap:0');
  for (let i = 1; i <= M.FOLD_PAGES; i += 1) M.foldScope(`cap:${i}`);
  assert.notEqual(M.foldScope('cap:0'), first, '最旧的页被丢掉后重新建');
});

test('接线：动态组、单条动态、过程、全文、产物明细的展开态都走本页记忆，对话区沿用动态组 key', () => {
  const act = src('ActRow.tsx');
  assert.match(act, /useFold\(`act\|\$\{t\.key\}`, hl\)/u);
  assert.match(act, /useFold\(`proc\|\$\{t\.key\}`, false\)/u);
  assert.match(act, /if \(!inCluster\) fold\?\.set\(`cl\|\$\{t\.key\}`, v\)/u);
  assert.match(act, /useFoldAny\(ids\)/u);
  assert.match(act, /`cl\|\$\{item\.key\}`/u);
  assert.doesNotMatch(act, /const \[open, setOpen\] = useState/u, 'ActRow、ActCluster 不再把开没开放在组件 state 里');
  const chat = src('chatTurn.tsx');
  assert.match(chat, /useFold\(`proc\|\$\{turn\.key\}`, false\)/u);
  assert.match(chat, /useFold\(`whole\|\$\{turn\.key\}`, false\)/u);
  const foot = src('AnswerFoot.tsx');
  for (const k of ['art', 'deliv', 'crit']) assert.match(foot, new RegExp(`useFold\\(\`${k}\\|\\$\\{turn\\.key\\}\``, 'u'));
  const conv = src('Conversation.tsx');
  assert.match(conv, /keepClusterKeys\(prevFeedRows\.current, buildFeedRows\(shown,/u);
  assert.match(conv, /<FoldContext\.Provider value=\{fold\}>/u);
});

test('对话块 key 按第一句原话：回答出来前后 key 不变，你刚说的那句不重挂', () => {
  // useFeedWindow 的 groupKey 和对话块用同一条规则（它导入了整个取数层，单测里按源码核对）
  assert.match(src('useFeedWindow.ts'), /export const groupKey = \(g: Group\): string => \(g\.owner\.length \? `o:\$\{g\.owner\[0\]\.key\}` : \(g\.agent\?\.key \?\? ''\)\);/u);
  const ownerOnly = C.groupTurns([mk(L1, 1, 'owner', 10)]);
  const answered = C.groupTurns([mk(L1, 1, 'owner', 10), mk(L1, 2, 'agent', 20)]);
  const a = F.buildFeedRows(ownerOnly, ctx)[0];
  const b = F.buildFeedRows(answered, ctx)[0];
  assert.equal(a.kind, 'dialog');
  assert.equal(a.key, b.key);
  // 没有原话的（负责人自己醒来汇报）按回答 key
  const auto = F.buildFeedRows(C.groupTurns([mk(L1, 3, 'agent', 30, { source: 'wake', auto: true })]), ctx);
  assert.equal(auto[0].key, `${L1}:3`);
});

test('图片缓存池：取到的图能同步拿到，失效后拿不到（重挂第一帧就画，不先空一格）', async () => {
  const { createImagePool } = await import('../client/src/cv/imageGot.ts');
  const revoked = [];
  const pool = createImagePool({
    fetchImage: async (id) => ({ got: { url: `blob:${id}`, w: 10, h: 10 } }),
    revoke: (u) => revoked.push(u),
  });
  assert.equal(pool.peek('a:thumb'), null);
  const lease = pool.acquire('a:thumb', 'a');
  assert.equal(pool.peek('a:thumb'), null, '还没取到');
  const res = await lease.promise;
  assert.equal(pool.peek('a:thumb'), res.got, '取到以后同步拿到同一个对象');
  lease.release();
  assert.equal(pool.peek('a:thumb'), res.got, '没人用了但还在表里，重挂还能直接画');
  pool.invalidate('a:thumb', 'blob:a');
  assert.equal(pool.peek('a:thumb'), null);
});

test('接线：回看窗口、看历史时来新组、图片、画布、运行中过程卡都不再先空一帧或复位', () => {
  const win = src('useFeedWindow.ts');
  assert.match(win, /getScroll\(topicKey\)\?\.bottom === false/u, '上次读到一半离开，第一帧就按整窗画');
  assert.match(win, /return resumeMid \? FEED_WINDOW_PHONE : FEED_WINDOW_PHONE_FIRST;/u);
  assert.match(win, /const \[lenWas, setLenWas\] = useState<number>\(groups\.length\);\n\s*if \(lenWas !== groups\.length\) \{/u, '新组到来当次渲染就撑大窗口');
  assert.doesNotMatch(win, /const lenWas = useRef/u, '不再放到提交以后的 effect 里补');
  const img = src('TurnImages.tsx');
  assert.match(img, /const hit: Got \| null = id \? targetPool\.peek\(`\$\{id\}:\$\{v\}`\) : null;/u);
  assert.match(img, /return \[id \? \(got \?\? hit\) : 'gone', again, onBroken\];/u);
  assert.doesNotMatch(img, /setGot\(null\);\n\s*const go = /u, '重挂不先把图清空');
  const canvas = src('SandboxCanvas.tsx');
  assert.match(canvas, /measuredHeights\.get\(heightKey\)/u);
  assert.match(canvas, /rememberHeight\(heightKeyRef\.current, h\)/u);
  assert.match(src('Waterfall.tsx'), /onCardToggle\?\.\(next\);/u);
  assert.match(src('chatTurn.tsx'), /collapsible=\{true\}[\s\S]{0,120}onCardToggle=\{handleLiveCardToggle\}/u);
});
