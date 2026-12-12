// 话题对话、大厅分段取数（T1081，契约 K2、K3）和“没变的对象沿用上一次的”（lib/stable.ts）。纯函数，不碰网络。
// 跑：npm run test:feedpage
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as P from '../client/src/data/feedPage.ts';
import { equalTo, shallowEqual, stableList } from '../client/src/lib/stable.ts';

const turn = (seq, extra = {}) => ({ key: `k${seq}`, seq, role: seq % 2 ? 'owner' : 'agent', status: 'done', body: `b${seq}`, started_at: 1000 + seq, ended_at: 1000 + seq, artifacts: [], ...extra });
const turns = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => turn(from + i));
const topic = { key: 't1', title: 't', updated_at: 1, state: '空闲', kind: 'topic', workspace: '', project_title: null };
const resp = (ts, extra = {}) => ({ topic, turns: ts, question: null, outbox: [], ...extra });

test('增量（after）并进来：按 key 合并、按 seq 排，游标不进缓存，has_more 沿用上一份', () => {
  const prev = resp(turns(11, 40), { has_more: true });
  const res = resp([turn(40, { body: '新' }), turn(41)], { cursor: 'c9' });
  const m = P.mergeTurnsInc(prev, res);
  assert.deepEqual(m.turns.map((t) => t.seq), turns(11, 41).map((t) => t.seq));
  assert.equal(m.turns.find((t) => t.seq === 40).body, '新');
  assert.equal(m.turns[0], prev.turns[0], '没变的轮次沿用原来的对象');
  assert.equal(m.has_more, true);
  assert.equal('cursor' in m, false, '游标不进缓存（它每次都变，放进去对话会每秒整段重画）');
  assert.equal('cursor' in P.mergeTurnsInc(undefined, res), false);
});

test('增量里什么都没变：轮次数组沿用上一份（依赖它的分组、行组件不重算）', () => {
  const prev = resp(turns(1, 30));
  const m = P.mergeTurnsInc(prev, resp([], { cursor: 'c2' }));
  assert.equal(m.turns, prev.turns);
});

test('服务端按 last_seq 删掉的轮次（推丢了的旧“在跑”行），增量带回 last_seq 后页面也剪掉；响应里带回的行照收', () => {
  const ghost = turn(42, { status: 'running', body: '' });
  const prev = resp([...turns(30, 41), ghost], { has_more: true });
  const m = P.mergeTurnsInc(prev, resp([], { cursor: 'c3', last_seq: 41 }));
  assert.deepEqual(m.turns.map((t) => t.seq), turns(30, 41).map((t) => t.seq));
  assert.equal(m.turns.some((t) => t.status === 'running'), false, '幽灵“在跑”行不留');
  assert.equal(m.turns[0], prev.turns[0], '没剪的行沿用原来的对象');
  assert.equal(m.last_seq, 41);
  // 回答落在更前的编号上：同一次增量带回新的 41，旧的 42 剪掉
  const moved = P.mergeTurnsInc(resp([...turns(30, 40), ghost]), resp([turn(41, { body: '答完' })], { last_seq: 41 }));
  assert.deepEqual(moved.turns.map((t) => t.seq), turns(30, 41).map((t) => t.seq));
  assert.equal(moved.turns.at(-1).body, '答完');
  // 响应里比 last_seq 还大的行服务端还有（话题条目和轮次分批到的空当），照收，下一拍再看
  assert.deepEqual(P.mergeTurnsInc(prev, resp([turn(43)], { last_seq: 41 })).turns.map((t) => t.seq).slice(-2), [41, 43]);
});

test('没有要剪的、旧服务端不带 last_seq：照旧，什么都没变时还是沿用上一份', () => {
  const prev = resp(turns(1, 30));
  assert.equal(P.mergeTurnsInc(prev, resp([], { last_seq: 30 })).turns, prev.turns);
  assert.equal(P.mergeTurnsInc(prev, resp([])).turns, prev.turns);
  assert.equal(P.cutAfter(prev.turns, undefined), prev.turns);
  assert.equal(P.cutAfter(prev.turns, 30), prev.turns);
  assert.deepEqual(P.cutAfter(prev.turns, 0), []);
});

test('冷启动从本地快照放进来的话题：第一次取最近一段、整份换掉（不按 after 并进去），之后才按 after 取增量', () => {
  const src = readFileSync(new URL('../client/src/hooks/use-turns.ts', import.meta.url), 'utf8');
  assert.match(src, /const seeded: boolean = !!prev && !fetchedTopics\.has\(key\);/u);
  assert.match(src, /const after: number \| null = seeded \? null : afterOf\(prev\);/u);
  assert.match(src, /fetchedTopics\.add\(key\);\n  const merged: TurnsWire = seeded\n    \? mergeTurnsInc\(undefined, res\)/u);
  assert.match(src, /return withCursor\(merged, res\.cursor \?\? null\);/u);
});

test('往上翻取到的更早一段：并在前面，话题和发件照上一份，has_more 照这一段；旧服务端（没有 has_more）就是到顶了', () => {
  const prev = resp(turns(31, 60), { has_more: true, outbox: [{ op_id: 'o' }] });
  const older = resp(turns(1, 30), { has_more: true, outbox: [] });
  const m = P.mergeTurnsOlder(prev, older);
  assert.deepEqual([m.turns[0].seq, m.turns.at(-1).seq, m.turns.length], [1, 60, 60]);
  assert.equal(m.outbox, prev.outbox);
  assert.equal(m.has_more, true);
  assert.equal(P.mergeTurnsOlder(prev, resp(turns(1, 30))).has_more, false, '旧服务端不认 before：回最近 200 轮、没有 has_more');
  assert.equal(P.mergeTurnsOlder(prev, resp([], { has_more: true })).has_more, false, '空的一段也算到顶');
  assert.equal(P.olderTurnsBefore(prev), 31);
  assert.equal(P.olderTurnsBefore(resp([])), null);
  assert.equal(P.hasOlder(prev), true);
  assert.equal(P.hasOlder(resp(turns(1, 3))), false);
});

test('大厅：增量按 key 合并、游标不进缓存；换了管家整份换掉；往上翻的起点是最早一轮的时刻（秒）', () => {
  const room = (ts, extra = {}) => ({ butler_key: 'b', turns: ts, outbox: [], cursor: null, ...extra });
  const prev = room([turn(1, { topic_key: 'b' }), turn(2, { topic_key: 'b' })], { has_more: true });
  const m = P.mergeRoomInc(prev, room([turn(3, { topic_key: 'b' })], { cursor: 'c1' }));
  assert.deepEqual(m.turns.map((t) => t.seq), [1, 2, 3]);
  assert.equal(m.cursor, null);
  assert.equal(m.has_more, true);
  assert.equal(P.mergeRoomInc(prev, room([], { cursor: 'c2' })).turns, prev.turns, '什么都没变沿用上一份');
  const other = P.mergeRoomInc(prev, room([turn(9)], { butler_key: 'x' }));
  assert.deepEqual(other.turns.map((t) => t.seq), [9]);
  assert.equal(P.olderRoomBefore(prev), 1001);
  const older = P.mergeRoomOlder(prev, room([turn(0, { topic_key: 'b', started_at: 900, ended_at: 900 })], { has_more: false }));
  assert.equal(older.turns.length, 3);
  assert.equal(older.has_more, false);
});

test('大厅与负责人增量合并：butler_key 暂缺（null）或从 null 恢复时不丢弃已有历史，且仅在恢复或真换管家时补拉整页', () => {
  const room = (ts, extra = {}) => ({ butler_key: 'b', turns: ts, outbox: [], cursor: null, ...extra });
  const prev = room([turn(1, { topic_key: 'lead1' }), turn(2, { topic_key: 'lead1' })], { has_more: true });
  // 增量轮询遇 butler_key 暂缺（null）：零变更直接沿用 prev，不清空负责人历史也不丢 has_more
  const blinkEmpty = P.mergeRoomInc(prev, room([], { butler_key: null, cursor: 'c2' }));
  assert.equal(blinkEmpty, prev);
  assert.equal(P.roomNeedsFullRefetch(prev, { butler_key: null }), false);
  // butler_key 暂缺期间负责人有新轮次：正常合并并保留 butler_key 与 has_more
  const blinkNew = P.mergeRoomInc(prev, room([turn(3, { topic_key: 'lead1' })], { butler_key: null, cursor: 'c3' }));
  assert.equal(blinkNew.butler_key, 'b');
  assert.deepEqual(blinkNew.turns.map((t) => t.seq), [1, 2, 3]);
  assert.equal(blinkNew.has_more, true);
  // 首屏在 butler_key=null 时载入，随后 butler_key 恢复为 b：不清空已有负责人轮次，且标记需补拉整页
  const withoutButler = room([turn(1, { topic_key: 'lead1' })], { butler_key: null, has_more: true });
  assert.equal(P.roomNeedsFullRefetch(withoutButler, { butler_key: 'b' }), true);
  const recovered = P.mergeRoomInc(withoutButler, room([turn(2, { topic_key: 'b' })], { butler_key: 'b', has_more: false }));
  assert.equal(recovered.butler_key, 'b');
  assert.deepEqual(recovered.turns.map((t) => t.seq), [1, 2]);
  assert.equal(recovered.has_more, true);
  // 两端均有非空 butler_key 且不同：视为换管家并要求增量路径补拉整页
  assert.equal(P.roomNeedsFullRefetch(prev, { butler_key: 'b' }), false);
  assert.equal(P.roomNeedsFullRefetch(prev, { butler_key: 'x' }), true);
  const hookSrc = readFileSync(new URL('../client/src/hooks/use-turns.ts', import.meta.url), 'utf8');
  assert.match(hookSrc, /roomNeedsFullRefetch\(cur, res\)/u);
  assert.match(hookSrc, /fetchRoom\(null, \{ limit: roomLimit, intent: 'poll', \.\.\.baseOpts \}\)/u);
});

test('没变的对象沿用上一次的：浅相等就用旧对象；大厅每次新建的 targets、routeView 按有限深度比', () => {
  const a = { key: 'a', n: 1, targets: ['x'], routeView: { to: ['x'] } };
  const b = { key: 'b', n: 2 };
  const prev = [a, b];
  const same = stableList(prev, [{ ...a, targets: ['x'], routeView: { to: ['x'] } }, { ...b }], (x) => x.key, 3);
  assert.equal(same, prev, '整份一样返回上一份数组');
  const changed = stableList(prev, [{ ...a, n: 5 }, { ...b }], (x) => x.key, 3);
  assert.notEqual(changed, prev);
  assert.equal(changed[1], b, '没变的那一项沿用');
  assert.notEqual(changed[0], a);
  assert.equal(stableList(prev, [{ ...a, targets: ['x'] }], (x) => x.key, 1)[0] === a, false, '深度 1 时新建的数组不算相等');
  assert.equal(stableList(prev, [{ ...a }], (x) => x.key, 1)[0], a, '同一个数组对象算相等');
  assert.equal(equalTo({ x: [1, { y: 2 }] }, { x: [1, { y: 2 }] }, 3), true);
  assert.equal(equalTo({ x: [1, { y: 2 }] }, { x: [1, { y: 3 }] }, 3), false);
  assert.equal(shallowEqual({ a: 1 }, { a: 1, b: undefined }), false);
});

test('零变更短路（T1081 二期）：增量什么都没回（没有新轮次，话题头、问题、发件都一样）直接还上一份对象，不再逐层深比较', () => {
  const prev = resp(turns(1, 30), { has_more: true, outbox: [{ op_id: 'o1', state: 'done' }] });
  const same = P.mergeTurnsInc(prev, resp([], { cursor: 'c2', topic: { ...topic }, outbox: [{ op_id: 'o1', state: 'done' }] }));
  assert.equal(same, prev, '同一个对象');
  const changed = P.mergeTurnsInc(prev, resp([], { cursor: 'c2', outbox: [{ op_id: 'o1', state: 'failed' }] }));
  assert.notEqual(changed, prev, '发件状态变了就不短路');
  assert.equal(changed.turns, prev.turns);
  const q = P.mergeTurnsInc(prev, resp([], { question: { token: 't' } }));
  assert.notEqual(q, prev, '来了问题不短路');
  const room = { butler_key: 'b', turns: [turn(1)], outbox: [{ op_id: 'x' }], cursor: null };
  assert.equal(P.mergeRoomInc(room, { butler_key: 'b', turns: [], outbox: [{ op_id: 'x' }], cursor: 'c3' }), room);
  assert.notEqual(P.mergeRoomInc(room, { butler_key: 'b', turns: [], outbox: [], cursor: 'c3' }), room);
});

test('归档话题的 config（T1082 二期 compact=1 下快照不带）：快照没有就用轮次接口回的；快照有就用快照的；都没有原样', () => {
  const full = { key: 't1', config: { model: 'm-full' } };
  const snapNo = { key: 't1', title: 'x' };
  const got = P.withTurnsConfig(snapNo, full);
  assert.deepEqual(got.config, { model: 'm-full' });
  assert.equal(got.title, 'x');
  const snapHas = { key: 't1', config: { model: 'm-snap' } };
  assert.equal(P.withTurnsConfig(snapHas, full), snapHas, '快照有 config：原样（同一个对象）');
  assert.equal(P.withTurnsConfig(snapNo, undefined), snapNo, '轮次还没到：原样');
  assert.equal(P.withTurnsConfig(undefined, full), undefined);
  const src = (f) => readFileSync(new URL(`../client/src/cv/${f}`, import.meta.url), 'utf8');
  assert.match(src('Conversation.tsx'), /withTurnsConfig\(snapTopic, fullTopic\)/u);
  assert.match(src('TopicPage.tsx'), /withTurnsConfig\(snap\?\.topics\.find\(\(x: SnapshotTopic\) => x\.key === key\), data\?\.topic\)/u);
});

test('往上翻的起点不被增量带回的旧行拉低：话题按 seq、大厅和专项对话按时刻，中间那一段照样取得到', () => {
  // 话题：首屏 31–60 轮，增量带回改过的第 5 轮（7 天后去掉过程、产物链接更新都会重推旧轮）和新的第 61 轮
  const page = resp(turns(31, 60), { has_more: true });
  const inc = P.mergeTurnsInc(page, resp([turn(5, { body: '旧轮重推' }), turn(61)], { cursor: 'c1' }));
  assert.equal(inc.turns.length, 32);
  assert.equal(P.olderTurnsBefore(inc), 31, '以前是 5：6–30 轮再也不取');
  assert.equal(P.olderTurnsBefore(P.mergeTurnsInc(inc, resp([turn(3)], { cursor: 'c2' }))), 31, '再来一次也一样');
  const older = P.mergeTurnsOlder(inc, resp(turns(11, 30), { has_more: true }));
  assert.equal(P.olderTurnsBefore(older), 11, '往上翻取到的一段把下界挪下去');
  assert.equal(P.olderTurnsBefore(P.mergeTurnsInc(older, resp([turn(62)]))), 11);
  // 大厅和专项对话（T1144 那一份）：首屏最早的时刻 1031，增量带回一条时刻 505 的旧行
  const room = (ts, extra = {}) => ({ butler_key: 'b', turns: ts, outbox: [], cursor: null, ...extra });
  const first = room(turns(31, 60).map((t) => ({ ...t, topic_key: 'lead' })), { has_more: true });
  const merged = P.mergeRoomInc(first, room([turn(5, { topic_key: 'lead', body: '重推' }), turn(61, { topic_key: 'lead' })], { cursor: 'c3' }));
  assert.equal(merged.turns.length, 32);
  assert.equal(P.olderRoomBefore(merged), 1031, '以前是 1005：1006–1030 再也不取');
  const back = P.mergeRoomOlder(merged, room(turns(11, 30).map((t) => ({ ...t, topic_key: 'lead' })), { has_more: true }));
  assert.equal(P.olderRoomBefore(back), 1011);
  assert.equal(P.olderRoomBefore(P.mergeRoomInc(back, room([turn(1, { topic_key: 'lead' })], { cursor: 'c4' }))), 1011);
  // 没有下界（首屏本身、旧缓存）照旧按已有行的最早处
  assert.equal(P.olderRoomBefore(first), 1031);
  assert.equal(P.olderTurnsBefore(page), 31);
});

test('v76 轮次与大厅单调 ver 防旧覆新、墓碑删除与首屏轻快照全字段补齐', () => {
  const prev = resp([turn(1, { body: '新1', ver: 200 }), turn(2, { body: '待删2', ver: 150 })], {
    topic: { ...topic, title: '新头', ver: 200 },
    question: { token: 'q1', state: 'open', ver: 200 },
  });
  // 旧 ver 轮次、话题头、问题均不覆盖新 ver
  const guarded = P.mergeTurnsInc(prev, resp([turn(1, { body: '旧1', ver: 100 })], {
    cursor: 'c2',
    topic: { ...topic, title: '旧头', ver: 100 },
    question: { token: 'q1', state: 'open', ver: 100 },
  }));
  assert.equal(guarded.turns.find((t) => t.key === 'k1').body, '新1');
  assert.equal(guarded.topic.title, '新头');
  assert.equal(guarded.question.ver, 200);

  // 轮次与问题墓碑精准删除（高 ver 删、低 ver 不误删）且 deleted 不留缓存
  const deleted = P.mergeTurnsInc(prev, resp([], {
    cursor: 'c3',
    topic: { ...topic, title: '新头', ver: 200 },
    question: { token: 'q1', state: 'open', ver: 200 },
    deleted: [
      { type: 'turn', key: 'k1', ver: 150 },
      { type: 'turn', key: 'k2', ver: 200 },
      { type: 'question', key: 'q1', ver: 250 },
    ],
  }));
  assert.deepEqual(deleted.turns.map((t) => t.key), ['k1']);
  assert.equal(deleted.question, null);
  assert.equal('deleted' in deleted, false);

  // 大厅同样应用轮次墓碑与 ver 保护
  const roomPrev = { butler_key: 'b', turns: [turn(1, { topic_key: 'b', body: '大厅新', ver: 200 }), turn(2, { topic_key: 'b', ver: 150 })], outbox: [], cursor: null };
  const roomNext = P.mergeRoomInc(roomPrev, {
    butler_key: 'b',
    turns: [turn(1, { topic_key: 'b', body: '大厅旧', ver: 100 })],
    outbox: [],
    cursor: 'rc2',
    deleted: [{ type: 'turn', key: 'k2', ver: 200 }],
  });
  assert.deepEqual(roomNext.turns.map((t) => [t.key, t.body]), [['k1', '大厅新']]);
  assert.equal('deleted' in roomNext, false);

  // 首屏轻快照剥离的全部详情字段均由 withTurnsConfig 自动补齐
  const light = { key: 't1', title: '轻', context: null, gist: { essence: '短要点' } };
  const full = {
    key: 't1',
    config: { model: 'opus' },
    session: { rounds: 3 },
    repos: [{ name: 'covey' }],
    actions: ['steer'],
    context: { used: 1000, limit: 200000 },
    queued_jobs: [{ job_id: '9', text: '排队' }],
    queued_total: 2,
    progress: { phase: '运行中' },
    latest_failure: { title: '报错' },
    gist: { essence: '短要点', goal: '目标', involves: 'covey', changed: '改动' },
  };
  const hydrated = P.withTurnsConfig(light, full);
  assert.deepEqual(hydrated.config, full.config);
  assert.deepEqual(hydrated.session, full.session);
  assert.deepEqual(hydrated.repos, full.repos);
  assert.deepEqual(hydrated.actions, full.actions);
  assert.deepEqual(hydrated.context, full.context);
  assert.deepEqual(hydrated.queued_jobs, full.queued_jobs);
  assert.equal(hydrated.queued_total, 2);
  assert.deepEqual(hydrated.progress, full.progress);
  assert.deepEqual(hydrated.latest_failure, full.latest_failure);
  assert.deepEqual(hydrated.gist, full.gist);
  assert.equal(P.withTurnsConfig(hydrated, full), hydrated, '已完整时保持原对象引用不变');
});

test('首屏保底并入更早开工的在跑轮时，往上翻起点不被拉偏：服务端带 floor 优先采用，旧服务端无 floor 跳过在跑代理轮兜底', () => {
  const room = (ts, extra = {}) => ({ butler_key: 'b', turns: ts, outbox: [], cursor: null, ...extra });
  const now = 1765000000;
  const page1 = Array.from({ length: 10 }, (_, i) => turn(100 + i, {
    topic_key: 'b',
    started_at: now - 400 + i * 40,
    ended_at: now - 400 + i * 40 + 5,
  }));
  const pageMin = Math.min(...page1.map((t) => P.turnAt(t)));
  const earlyLive = {
    key: 'lead:7',
    topic_key: 'lead',
    seq: 7,
    role: 'agent',
    status: 'running',
    body: '还在跑',
    started_at: now - 3 * 3600,
    ended_at: 0,
    artifacts: [],
    job_id: '77',
  };

  // 1. 新服务端首屏带常规窗口下界 floor：首屏与增量合并后均锁定在 pageMin，翻历史一轮不漏
  const withFloor = P.mergeRoomInc(undefined, room([...page1, earlyLive], { has_more: true, floor: pageMin }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(withFloor), pageMin, '首屏有服务端 floor 时应直接锁定在常规分页下界');
  const afterInc = P.mergeRoomInc(withFloor, room([turn(110, { topic_key: 'b', started_at: now + 10, ended_at: now + 15 })], { cursor: 'c1' }), { scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(afterInc), pageMin, '增量合并后 floor 不应被早开工的在跑轮拉偏');
  const olderPage = [
    turn(98, { topic_key: 'b', started_at: pageMin - 80, ended_at: pageMin - 75 }),
    turn(99, { topic_key: 'b', started_at: pageMin - 40, ended_at: pageMin - 35 }),
  ];
  const mergedOlder = P.mergeRoomOlder(afterInc, room(olderPage, { has_more: true, floor: pageMin - 75 }));
  assert.equal(P.olderRoomBefore(mergedOlder), pageMin - 75, '往上翻后 floor 应精确推进到上一页下界');

  // 2. 常规窗口底部本身就是一条在跑轮时，服务端给出的 floor 仍应精确生效
  const edgeLive = { ...earlyLive, key: 'b:99', topic_key: 'b', seq: 99, started_at: pageMin - 20 };
  const withEdgeLive = P.mergeRoomInc(undefined, room([...page1, edgeLive], { has_more: true, floor: pageMin - 20 }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(withEdgeLive), pageMin - 20, '服务端 floor 应高于本地跳过 running 的兜底');

  // 3. 旧服务端未返回 floor：首屏与增量合并都跳过额外并入的在跑代理轮，避免拉偏到 3 小时前
  const legacyFirst = P.mergeRoomInc(undefined, room([...page1, earlyLive], { has_more: true }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(legacyFirst), pageMin, '无 floor 的首屏也不应被在跑轮拉早翻页起点');
  const legacyInc = P.mergeRoomInc(legacyFirst, room([], { cursor: 'c2', last_seq: 109, last_seqs: { b: 109, lead: 7 } }), { scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(legacyInc), pageMin, '零变更或增量合并后仍保持在常规窗口下界');
  const legacyRaw = room([...page1, earlyLive], { has_more: true });
  assert.equal(P.olderRoomBefore(legacyRaw), pageMin, '直接传入未带 floor 的对象也不应被在跑轮拉偏');

  // 4. 整页只有在跑轮且无 floor 时仍可回退到在跑轮开始时刻，不误判成 null
  const onlyLive = P.mergeRoomInc(undefined, room([earlyLive], { has_more: true }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(onlyLive), earlyLive.started_at);
});

test('旧服务端无 floor 时，首屏保底并入的早开工 waiting 轮次不拉早翻页下界，且不被 dedupeRoomRunning 与 opts.full 误清退', () => {
  const room = (ts, extra = {}) => ({ butler_key: 'b', turns: ts, outbox: [], cursor: null, ...extra });
  const now = 1765000000;
  const page1 = Array.from({ length: 10 }, (_, i) => turn(100 + i, {
    topic_key: 'b',
    started_at: now - 400 + i * 40,
    ended_at: now - 400 + i * 40 + 5,
  }));
  const pageMin = Math.min(...page1.map((t) => P.turnAt(t)));
  const earlyWaiting = {
    key: 'lead:8',
    topic_key: 'lead',
    seq: 8,
    role: 'agent',
    status: 'waiting',
    body: '等你拍板',
    started_at: now - 3 * 3600,
    ended_at: now - 3 * 3600 + 20,
    artifacts: [],
    job_id: '88',
  };

  // 1. 旧服务端无 floor：首屏合并、增量合并、未合并原对象与往上翻均跳过早开工 waiting 轮次
  const legacyFirst = P.mergeRoomInc(undefined, room([...page1, earlyWaiting], { has_more: true }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(legacyFirst), pageMin, '无 floor 的首屏不应被早开工 waiting 轮次拉早翻页起点');
  const legacyInc = P.mergeRoomInc(legacyFirst, room([turn(110, { topic_key: 'b', started_at: now + 10, ended_at: now + 15 })], { cursor: 'c1' }), { scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(legacyInc), pageMin, '增量合并后仍保持在常规窗口下界');
  const legacyRaw = room([...page1, earlyWaiting], { has_more: true });
  assert.equal(P.olderRoomBefore(legacyRaw), pageMin, '直接传入未带 floor 的对象也不应被 waiting 轮次拉早');
  const olderPage = [
    turn(98, { topic_key: 'b', started_at: pageMin - 80, ended_at: pageMin - 75 }),
    turn(99, { topic_key: 'b', started_at: pageMin - 40, ended_at: pageMin - 35 }),
  ];
  const mergedOlder = P.mergeRoomOlder(legacyRaw, room(olderPage, { has_more: true }));
  assert.equal(P.olderRoomBefore(mergedOlder), pageMin - 75, '往上翻合并时旧页下界也不应被 prev 的 waiting 轮次拉早');

  // 2. 新服务端常规页边本身就是 waiting 轮次时，显式 floor 仍优先于本地跳过兜底
  const edgeWaiting = { ...earlyWaiting, key: 'b:99', topic_key: 'b', seq: 99, started_at: pageMin - 20, ended_at: pageMin - 20 };
  const withEdgeWaiting = P.mergeRoomInc(undefined, room([...page1, edgeWaiting], { has_more: true, floor: pageMin - 20 }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(withEdgeWaiting), pageMin - 20, '服务端 floor 应高于本地跳过 waiting 的兜底');

  // 3. 整页只有 waiting 轮次且无 floor 时仍可回退到 waiting 轮次时刻，不误判成 null
  const onlyWaiting = P.mergeRoomInc(undefined, room([earlyWaiting], { has_more: true }), { full: true, scopeKey: 'b' });
  assert.equal(P.olderRoomBefore(onlyWaiting), P.turnAt(earlyWaiting));

  // 4. dedupeRoomRunning 不得误清退同轨多条 waiting 轮次，或与 running 共存的 waiting 轮次
  const secondWaiting = { ...earlyWaiting, key: 'lead:9', seq: 9, started_at: now - 1800, ended_at: now - 1790, job_id: '89' };
  const leadRunning = { ...earlyWaiting, key: 'lead:10', seq: 10, status: 'running', started_at: now - 60, ended_at: 0, job_id: '90' };
  const staleRunningSameJob = { ...earlyWaiting, key: 'lead:8-run', seq: 8, status: 'running', ended_at: 0, job_id: '88' };
  const deduped = P.dedupeRoomRunning([earlyWaiting, secondWaiting, leadRunning, staleRunningSameJob]);
  assert.deepEqual(
    deduped.map((t) => t.key),
    [earlyWaiting.key, secondWaiting.key, leadRunning.key],
    'dedupeRoomRunning 应保留全部 waiting 轮次与最新 running，并照常清退同 job_id 残留 running',
  );

  // 5. opts.full 整页刷新只清退不在响应中的旧 running 行，绝不误清退 waiting 轮次
  const staleRunning = { ...earlyWaiting, key: 'lead:6', seq: 6, status: 'running', started_at: now - 500, ended_at: 0, job_id: '66' };
  const prevWithBoth = room([...page1, earlyWaiting, staleRunning], { has_more: true });
  const fullRefreshed = P.mergeRoomInc(prevWithBoth, room([...page1], { has_more: true }), { full: true, scopeKey: 'b' });
  assert.equal(fullRefreshed.turns.some((t) => t.key === earlyWaiting.key), true, 'opts.full 刷新不得误清退 waiting 轮次');
  assert.equal(fullRefreshed.turns.some((t) => t.key === staleRunning.key), false, 'opts.full 刷新仍应清退不在首屏的陈旧 running 轮次');
});
