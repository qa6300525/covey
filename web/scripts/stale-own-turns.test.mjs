// 飞书上答完题以后，网页对话区不能再挂着旧问题卡，也不能拿冻住的轮次缓存当实时数据（负责人页、纯管家页、普通话题页、冷启）。
// 跑：npm run test:stale-own
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import * as C from '../client/src/cv/convState.ts';
import * as R from '../client/src/cv/room.ts';
import * as S from '../client/src/cv/topicSlot.ts';
import * as M from '../client/src/data/snapshotMerge.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

const LEAD = 'lead-1';
const BUTLER = 'butler-1';

const openQ = (token, extra = {}) => ({
  token, topic_key: LEAD, turn_key: null, state: 'open', answer: null,
  questions: [{ id: 'merge', question: '是否批准合并 625 号合并请求？', options: [] }], ...extra,
});

/** 上次负责人有题时取下的那份轮次缓存：题还开着、负责人一轮还在跑、排着一条消息 */
const frozenLead = (extra = {}) => ({
  topic: { key: LEAD, kind: 'lead', ver: 10, queued_jobs: [{ job_id: '88', body: '旧排队' }], queued_total: 1, workspace: 'ws-old' },
  turns: [{ key: 'l9', seq: 9, role: 'agent', status: 'running', job_id: '77', topic_key: LEAD }],
  question: openQ('q625'),
  outbox: [{ op_id: 'stale-stop', kind: 'stop', topic_key: LEAD, state: 'new' }],
  ...extra,
});

/** 飞书答完以后专项房间里已经落地的负责人轮次：那一轮跑完了 */
const roomAfter = [
  { key: 'l9', seq: 9, role: 'agent', status: 'done', job_id: '77', topic_key: LEAD },
  { key: 'l10', seq: 10, role: 'owner', status: 'done', job_id: null, topic_key: LEAD },
];

/** 飞书答完以后的快照：负责人页头切成“在做”，快照里不再有开着的题，排队清空，话题版本往前走了 */
const snapLeadAfter = { key: LEAD, kind: 'lead', ver: 12, queued_jobs: [], queued_total: 0 };

test('负责人页开着时飞书答完：不再拉负责人轮次后，缓存里那张旧题不再挂出来', () => {
  const need = C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: false });
  assert.equal(need, false, '快照里没有开着的题、本页没在交回答、本次拉到的轮次里也没有这道题：负责人页不拉自己的轮次');
  const own = C.liveOwnTurns(need, { data: frozenLead(), isPlaceholderData: false });
  assert.equal(own.data, undefined, '不拉取时 React Query 照样还缓存，那份是冻住的，不能当实时数据');
  assert.equal(own.ready, false);
  const ask = R.roomQuestion(true, own.data, []);
  assert.equal(ask.question, null);
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, fromTurns: ask.question, fromSnap: null }), null, '问题卡消失');
});

test('负责人页：自己的轮次、排队和发件不被冻住的缓存盖住，跟着房间轮次和快照走', () => {
  const own = C.liveOwnTurns(false, { data: frozenLead(), isPlaceholderData: false });
  const rt = C.selectOwnRuntime({ kind: 'lead', activity: false, own, turns: roomAfter, roomTurns: roomAfter, roomFetched: true, topicKey: LEAD, topic: snapLeadAfter });
  assert.deepEqual(rt.ownTurns.map((t) => [t.key, t.status]), [['l9', 'done'], ['l10', 'done']], '用房间里负责人自己的轮次，不用缓存里还在跑的那一轮');
  assert.equal(rt.ownTurnsReady, true);
  assert.deepEqual(rt.queuedJobs, [], '排队跟快照清空');
  assert.equal(rt.queuedTotal, 0);
  const state = C.resolveRoomRuntimeState({ kind: 'lead', topicKey: LEAD, ownTurnsReady: rt.ownTurnsReady, ownTurns: rt.ownTurns, roomTurns: roomAfter, topic: snapLeadAfter });
  assert.equal(state.running, false, '不被缓存里那条 running 拉回“在跑”');
  assert.equal(state.liveJobId, '');
  assert.deepEqual(C.mergeRoomOutbox(own.data?.outbox, [{ op_id: 'hall', kind: 'say', state: 'done' }]).map((o) => o.op_id), ['hall'], '冻住的发件（旧停止）不混进来');
});

test('纯管家页：从不拉管家自己的轮次，缓存里有旧的也不用', () => {
  const need = C.ownTurnsNeeded({ room: true, lead: false, answering: false, snapAsks: true, following: true });
  assert.equal(need, false);
  const cached = { topic: { key: BUTLER, kind: 'butler', queued_jobs: [{ job_id: '5', body: '旧' }], queued_total: 1 }, turns: [{ key: 'b1', seq: 1, role: 'agent', status: 'running', job_id: '5', topic_key: BUTLER }], question: null, outbox: [] };
  const own = C.liveOwnTurns(need, { data: cached, isPlaceholderData: false });
  const roomTurns = [{ key: 'b1', seq: 1, role: 'agent', status: 'done', job_id: '5', topic_key: BUTLER }, { key: 'x', seq: 2, role: 'agent', status: 'running', job_id: '6', topic_key: 'other' }];
  const rt = C.selectOwnRuntime({ kind: 'butler', activity: false, own, turns: roomTurns, roomTurns, roomFetched: true, topicKey: BUTLER, topic: { key: BUTLER, kind: 'butler', queued_jobs: [], queued_total: 0 } });
  assert.deepEqual(rt.ownTurns.map((t) => t.key), ['b1'], '只认房间里管家自己的轮次');
  assert.deepEqual(rt.queuedJobs, []);
});

test('普通话题页照旧拉自己的轮次并以它为准；全部动态没有单一主角', () => {
  assert.equal(C.ownTurnsNeeded({ room: false, lead: false, answering: false, snapAsks: false, following: false }), true);
  const data = { topic: { key: 't1', queued_jobs: [{ job_id: '9' }], queued_total: 3 }, turns: [{ key: 'a', seq: 1, role: 'agent', status: 'done', topic_key: 't1' }], question: null, outbox: [] };
  const own = C.liveOwnTurns(true, { data, isPlaceholderData: false });
  assert.equal(own.data, data);
  assert.equal(own.ready, true);
  const rt = C.selectOwnRuntime({ kind: 'topic', activity: false, own, turns: data.turns, roomTurns: [], roomFetched: false, topicKey: 't1', topic: { key: 't1', queued_jobs: [], queued_total: 0 } });
  assert.equal(rt.ownTurns, data.turns);
  assert.deepEqual(rt.queuedJobs.map((j) => j.job_id), ['9'], '话题页排队以自己的轮次接口为准');
  assert.equal(rt.queuedTotal, 3);
  const placeholder = C.liveOwnTurns(true, { data, isPlaceholderData: true });
  assert.equal(placeholder.ready, false, '占位（快照头部）不算就绪');
  const act = C.selectOwnRuntime({ kind: 'butler', activity: true, own, turns: [], roomTurns: [], roomFetched: true, topicKey: 'activity', topic: undefined });
  assert.deepEqual(act, { ownTurnsReady: false, ownTurns: [], queuedJobs: [], queuedTotal: undefined });
});

test('负责人页保留正常体验：本页在交回答时、本次拉到的轮次里还有这道题（开着或能撤销）时，照旧拉自己的轮次', () => {
  assert.equal(C.ownTurnsNeeded({ room: true, lead: true, answering: true, snapAsks: false, following: false }), true, '本页交回答期间快照叠加已经把题去掉，照样要跟着');
  assert.equal(C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: true, following: false }), true);
  assert.equal(C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: true }), true, '快照不列能撤销的题，只能靠负责人自己的轮次跟到它被带走');
  const skipped = openQ('q1', { state: 'skipped', restorable: true });
  const own = C.liveOwnTurns(true, { data: frozenLead({ question: skipped }), isPlaceholderData: false });
  const ask = R.roomQuestion(true, own.data, []);
  const ctx = { snapLive: true, fetching: false, snapTopicVer: 12, turnsTopicVer: 10, snapOpen: [], answering: [] };
  assert.equal(S.answeredElsewhere(ask.question, ctx), false, '能撤销的题不是开着的，不按快照判它过期');
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: false, fromTurns: ask.question, fromSnap: null }), skipped);
});

test('点了“不处理”那一帧：答题操作按新数据收敛、本来要停拉，刚拉到的“能撤销”照样画出来并接着拉', () => {
  const skipped = openQ('q1', { state: 'skipped', restorable: true });
  const tq = { data: frozenLead({ question: skipped }), isPlaceholderData: false, isFetchedAfterMount: true };
  const need = C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: false });
  assert.equal(need, false, '操作收敛、快照里也没有开着的题：单看这几条已经不拉了');
  const follow = C.ownAskFollowed(tq);
  assert.equal(follow, true, '本次挂载后刚拉到的题能撤销');
  const own = C.liveOwnTurns(need || follow, tq);
  assert.equal(R.roomQuestion(true, own.data, []).question, skipped, '“撤销”那一行不闪掉');
  assert.equal(C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: follow }), true, '下一帧起接着拉，跟到它被带走');
  assert.equal(C.ownAskFollowed({ ...tq, isFetchedAfterMount: false }), false, '冷启本地恢复、这次还没拉过的不算');
  assert.equal(C.ownAskFollowed({ ...tq, isPlaceholderData: true }), false);
  assert.equal(C.ownAskFollowed({ ...tq, data: frozenLead({ question: openQ('q1') }) }), true, '拉到的题还开着：也接着跟，直到拉到的确认题没了');
  assert.equal(C.ownAskFollowed({ ...tq, data: frozenLead({ question: null }) }), false, '被下一轮带走了或答完了：停拉');
});

test('负责人页重新挂上（切到简报再切回、刷新）：先拉一次，拉到之前缓存不算数，拉到能撤销的题就接着跟', () => {
  const skipped = openQ('q1', { state: 'skipped', restorable: true });
  const cachedOnly = { data: frozenLead({ question: skipped }), isPlaceholderData: false, isFetchedAfterMount: false };
  const need = C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: false });
  const probing = C.liveOwnTurns(need || C.ownAskFollowed(cachedOnly), cachedOnly);
  assert.equal(probing.data, undefined, '挂载先拉的那一次回来之前不用缓存（可能是飞书上早答完的旧题）');
  const fetched = { ...cachedOnly, isFetchedAfterMount: true };
  const own = C.liveOwnTurns(need || C.ownAskFollowed(fetched), fetched);
  assert.equal(R.roomQuestion(true, own.data, []).question, skipped, '拉到了：“撤销”那一行回来了');
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /const tq = useTurns\(topicKey, needOwnTurns \|\| \(!!room\?\.lead && !leadProbed\)\);/u, '负责人页挂载先拉一次');
  assert.match(conv, /if \(tq\.isFetchedAfterMount\) setLeadProbed\(true\);/u);
});

test('快照先把“不处理”操作收掉、在途那次拉取回来的还是旧的开着的题：接着拉，旧卡由更新的快照藏掉', () => {
  const stale = { data: frozenLead({ question: openQ('q625') }), isPlaceholderData: false, isFetchedAfterMount: true };
  const follow = C.ownAskFollowed(stale);
  assert.equal(follow, true, '拉到的数据还没确认题没了：不停拉，下一次就拿到“能撤销”');
  const own = C.liveOwnTurns(C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: false }) || follow, stale);
  const ask = R.roomQuestion(true, own.data, []).question;
  const ctx = { snapLive: true, fetching: false, snapTopicVer: 12, turnsTopicVer: 10, snapOpen: [], answering: [] };
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: S.answeredElsewhere(ask, ctx), fromTurns: ask, fromSnap: null }), null, '旧的开着的卡不挂');
});

test('负责人页点“撤销”：操作按轮次收敛、快照还没列出重新打开的题，卡照样留着', () => {
  const reopened = openQ('q1');
  const tq = { data: frozenLead({ question: reopened, topic: { key: LEAD, kind: 'lead', ver: 13 } }), isPlaceholderData: false, isFetchedAfterMount: true };
  const need = C.ownTurnsNeeded({ room: true, lead: true, answering: false, snapAsks: false, following: true });
  const own = C.liveOwnTurns(need || C.ownAskFollowed(tq), tq);
  const ask = R.roomQuestion(true, own.data, []).question;
  const ctx = { snapLive: true, fetching: false, snapTopicVer: 12, turnsTopicVer: 13, snapOpen: [], answering: [] };
  assert.equal(S.answeredElsewhere(ask, ctx), false, '轮次那份比快照新：信轮次');
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: false, fromTurns: ask, fromSnap: null }), reopened);
});

test('普通话题页点“不处理”：快照先把操作收掉、轮次正在补拉时，“等待刷新”那张卡不先闪掉', () => {
  const q = openQ('q1', { topic_key: 't1' });
  const ctx = { snapLive: true, fetching: true, snapTopicVer: 12, turnsTopicVer: 10, snapOpen: [], answering: [] };
  assert.equal(S.answeredElsewhere(q, ctx), false, '轮次正在拉：等它回来');
  assert.equal(S.answeredElsewhere(q, { ...ctx, fetching: false }), true, '拉完还是旧的才判过期');
});

test('轮次接口那份还没回新包：比它新的线上快照已经不再列这道题，就不挂它', () => {
  const q1 = openQ('q625');
  const ctx = { snapLive: true, snapTopicVer: 12, turnsTopicVer: 10, snapOpen: [], answering: [] };
  assert.equal(S.answeredElsewhere(q1, ctx), true, '快照比轮次新、快照里这题不开着了：飞书已经答完');
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: true, fromTurns: q1, fromSnap: null }), null);
  // 负责人换了一道新题：快照里开着的是新题，缓存里还是旧题，旧的也不挂（新题等轮次接口回来）
  assert.equal(S.answeredElsewhere(q1, { ...ctx, snapOpen: [openQ('q700')] }), true);
  // 普通话题页：快照里开着的新题直接顶上
  const q2 = openQ('q700');
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: true, fromTurns: q1, fromSnap: q2 }), q2);
});

test('判过期要有把握：快照不比轮次新、快照还是冷启缓存、版本缺失、本页正在交这道题，都照旧信轮次', () => {
  const q = openQ('q625');
  const base = { snapLive: true, snapTopicVer: 12, turnsTopicVer: 10, snapOpen: [], answering: [] };
  assert.equal(S.answeredElsewhere(q, { ...base, snapOpen: [openQ('q625')] }), false, '快照里还开着');
  assert.equal(S.answeredElsewhere(q, { ...base, snapTopicVer: 10 }), false, '同一版本：分不出谁新');
  assert.equal(S.answeredElsewhere(q, { ...base, snapTopicVer: 9, turnsTopicVer: 15 }), false, '新题先从轮次接口到：快照还旧，不能把它藏掉');
  assert.equal(S.answeredElsewhere(q, { ...base, snapLive: false }), false, '冷启本地快照只存了一部分题，不能拿它判');
  assert.equal(S.answeredElsewhere(q, { ...base, snapTopicVer: undefined }), false, '旧服务端没有版本号');
  assert.equal(S.answeredElsewhere(q, { ...base, turnsTopicVer: 0 }), false);
  assert.equal(S.answeredElsewhere(q, { ...base, answering: ['q625'] }), false, '本页正在交这道题：快照叠加先去掉了它，卡要留着显示提交中');
  assert.equal(S.answeredElsewhere(null, base), false);
});

test('冷启带着旧轮次缓存进话题页：本地快照里题还开着先照旧画，线上快照一到且更新就不再挂', () => {
  const q = openQ('q625', { topic_key: 't1' });
  const bootSnap = { snapLive: false, snapTopicVer: 10, turnsTopicVer: 10, snapOpen: [q], answering: [] };
  const stale0 = S.answeredElsewhere(q, bootSnap);
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: stale0, fromTurns: q, fromSnap: q }), q);
  const liveSnap = { snapLive: true, snapTopicVer: 14, turnsTopicVer: 10, snapOpen: [], answering: [] };
  const stale1 = S.answeredElsewhere(q, liveSnap);
  assert.equal(stale1, true);
  assert.equal(S.pickQuestion({ hold: false, turnsReady: true, turnsStale: stale1, fromTurns: q, fromSnap: null }), null);
});

test('快照里开着的题少了（飞书答完）而话题本身字段没变：开着的话题对话照样立刻补拉', () => {
  const topic = { key: 't1', kind: 'topic', updated_at: 100, ver: 5, state: '等你', round: 3, latest_job_id: '9', latest_status: 'waiting', unseen: false };
  const prev = { topics: [topic], questions: [openQ('q1', { topic_key: 't1' })] };
  const next = { topics: [topic], questions: [] };
  assert.deepEqual(M.changedTopicSignals(prev, next).topicKeys, ['t1']);
  const lead = { ...topic, key: LEAD, kind: 'lead', project_key: 'p1' };
  const leadPrev = { topics: [lead], questions: [openQ('q9')] };
  const leadNext = { topics: [lead], questions: [openQ('q10')] };
  assert.deepEqual(M.changedTopicSignals(leadPrev, leadNext).topicKeys, [LEAD], '换了一道题也算');
  assert.deepEqual(M.changedTopicSignals(next, next).topicKeys, [], '没变不补拉');
});

test('Conversation 只经 liveOwnTurns 读自己的轮次，不再直接读冻住的 tq.data', () => {
  const conv = read('cv/Conversation.tsx');
  assert.equal((conv.match(/tq\.data/gu) ?? []).length, 0, '任何地方都不直接读 tq.data');
  assert.match(conv, /const \{ data: ownData, ready: ownReady \} = liveOwnTurns\(needOwnTurns \|\| followNow, tq\);/u);
  assert.match(conv, /const followNow: boolean = !!room\?\.lead && ownAskFollowed\(tq\);/u);
  assert.match(conv, /roomQuestion\(!!room\.lead, ownData, /u);
  assert.match(conv, /answeredElsewhere\(/u);
  assert.match(conv, /selectOwnRuntime\(\{/u);
  assert.match(read('hooks/use-snapshot.ts'), /changedTopicSignals\(prev, out\)/u, '快照比较时带上问题（整份快照）');
});
