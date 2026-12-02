// 置顶（v59，client/src/data/topicPins.ts）：主人在网页侧栏钉住的话题，按置顶先后排；先显示结果（opTrack.optimisticTopic），
// 首屏缓存留下置顶的（snapCache.pickTopics），手机「话题」页最上面一节置顶（topicsList.topicsView）。跑：npm run test:topic-pins
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { PIN_LIMIT, PIN_SHOWN, canPinTopic, isPinned, pinnedTopics, pinsShown } from '../client/src/data/topicPins.ts';
import { applyOptimistic, optimisticTopic, pullPlan, undoOptimistic } from '../client/src/cv/opTrack.ts';
import { pickTopics } from '../client/src/data/snapCache.ts';
import { topicsView } from '../client/src/cv/topicsList.ts';
import { registerPeerSnapshot, resetPeerRegistry } from '../client/src/api/peer.ts';

const topic = (key, n, extra = {}) => ({
  key,
  kind: 'topic',
  number: n,
  title: `话题${n}`,
  tone: 'done',
  state: '空闲',
  unseen: false,
  latest: '',
  updated_at: 1000 + n,
  project_key: null,
  ...extra,
});

test('置顶的按置顶先后排，新的在最后；只有普通话题，最多 PIN_LIMIT 个', () => {
  const ts = [
    topic('a', 1, { pinned_at: 300 }),
    topic('b', 2, { pinned_at: 100 }),
    topic('c', 3),
    topic('d', 4, { pinned_at: 200 }),
    { ...topic('e', 5, { pinned_at: 50 }), kind: 'butler' },
  ];
  assert.deepEqual(pinnedTopics(ts).map((t) => t.key), ['b', 'd', 'a']);
  assert.equal(isPinned(ts[2]), false);
  const many = Array.from({ length: PIN_LIMIT + 3 }, (_, i) => topic(`k${i}`, i, { pinned_at: 100 + i }));
  assert.equal(pinnedTopics(many).length, PIN_LIMIT);
});

test('侧栏置顶区超过 PIN_SHOWN 个才折，只多一个不折；展开了全画', () => {
  assert.equal(pinsShown(PIN_SHOWN, false), PIN_SHOWN);
  assert.equal(pinsShown(PIN_SHOWN + 1, false), PIN_SHOWN + 1);
  assert.equal(pinsShown(PIN_SHOWN + 3, false), PIN_SHOWN);
  assert.equal(pinsShown(PIN_SHOWN + 3, true), PIN_SHOWN + 3);
});

test('先显示结果：置顶写上 pinned_at（撤销带回原来的 at），取消去掉；已经是这样、管家的不改；失败退回', () => {
  const t = topic('a', 1);
  assert.equal(optimisticTopic({ kind: 'topic_pin', payload: { pinned: true } }, t, 500).pinned_at, 500);
  assert.equal(optimisticTopic({ kind: 'topic_pin', payload: { pinned: true, at: 120 } }, t, 500).pinned_at, 120);
  const pinned = { ...t, pinned_at: 120 };
  assert.equal(optimisticTopic({ kind: 'topic_pin', payload: { pinned: true } }, pinned, 500), null);
  assert.equal('pinned_at' in optimisticTopic({ kind: 'topic_pin', payload: { pinned: false } }, pinned, 500), false);
  assert.equal(optimisticTopic({ kind: 'topic_pin', payload: { pinned: false } }, t, 500), null);
  assert.equal(optimisticTopic({ kind: 'topic_pin', payload: { pinned: true } }, { ...t, kind: 'butler' }, 500), null);
  assert.equal(optimisticTopic({ kind: 'topic_pin', payload: {} }, t, 500), null);
  const snap = { topics: [t, topic('b', 2)], projects: [], questions: [] };
  const got = applyOptimistic(snap, { kind: 'topic_pin', topic_key: 'a', payload: { pinned: true } });
  assert.equal(typeof got.snap.topics[0].pinned_at, 'number');
  assert.equal(undoOptimistic(got.snap, got.mark).topics[0].pinned_at, undefined);
  assert.deepEqual(pullPlan({ kind: 'topic_pin', topic_key: 'a', payload: { pinned: true } }), { all: [], follow: [] });
});

test('首屏缓存放不下时先留置顶的', () => {
  const ts = [topic('a', 1), topic('b', 2), topic('c', 3, { pinned_at: 100 })];
  assert.deepEqual(pickTopics(ts, 1).map((t) => t.key), ['c']);
});

test('手机话题页：「全部」下置顶在最上面，其余话题里不再列它；筛选和搜索照旧', () => {
  const waiting = topic('k7', 7, { tone: 'waiting', state: '等你' });
  const pinnedWaiting = topic('k6', 6, { tone: 'waiting', state: '等你', pinned_at: 200 });
  const pinnedOld = topic('k2', 2, { pinned_at: 100, updated_at: 10 });
  const other = topic('k3', 3);
  const snap = { projects: [], questions: [], topics: [waiting, pinnedWaiting, pinnedOld, other] };
  const a = { waiting: [waiting, pinnedWaiting], stopped: [], stuck: [], projects: [], proposals: [] };
  const v = topicsView(snap, a, [], 'all', '', (t) => t.tone, () => '');
  assert.deepEqual(v.sections.map((s) => s.key), ['pinned', 'act', 'recent']);
  assert.deepEqual(v.sections[0].rows.map((r) => r.key), ['k2', 'k6']);
  assert.ok(v.sections[1].rows.some((r) => r.key === 'k6'), '置顶的等你照样在要你处理里（和看板的数一致）');
  assert.deepEqual(v.sections[2].rows.map((r) => r.key), ['k3']);
  assert.deepEqual(topicsView(snap, a, [], 'act', '', (t) => t.tone, () => '').sections.map((s) => s.key), ['act']);
  assert.deepEqual(topicsView(snap, a, [], 'all', '话题2', (t) => t.tone, () => '').sections[0].rows.map((r) => r.key), ['k2']);
});

test('点了还没回执：按点的画，到点不再盖，没有要盖的原样返回', async () => {
  const { withPinIntents, INTENT_MS } = await import('../client/src/data/topicPins.ts');
  const ts = [topic('a', 1), topic('b', 2, { pinned_at: 100 }), { ...topic('c', 3), kind: 'butler' }];
  assert.equal(withPinIntents(ts, new Map(), 0), ts);
  const now = 10_000;
  const intents = new Map([
    ['a', { pinned: true, at: 300, t: now }],
    ['b', { pinned: false, at: 0, t: now }],
    ['c', { pinned: true, at: 1, t: now }],
  ]);
  const got = withPinIntents(ts, intents, now + 10);
  assert.equal(got[0].pinned_at, 300);
  assert.equal('pinned_at' in got[1], false);
  assert.equal(got[2], ts[2], '管家不能置顶');
  assert.equal(withPinIntents(ts, intents, now + INTENT_MS), ts, '过了 INTENT_MS 照快照画');
  const agree = new Map([['b', { pinned: true, at: 100, t: now }]]);
  assert.equal(withPinIntents(ts, agree, now), ts, '快照已经是这样就不盖');
});

test('多节点置顶能力判断：按本机与数据机各自 ops 判断 topic_pin，非普通话题不可置顶', () => {
  resetPeerRegistry();
  const peer = { label: '数据机 rubrics', url: 'node:rubrics' };
  const localT = topic('local-1', 1);
  const peerT = topic('peer-1', 2);
  registerPeerSnapshot({ projects: [], topics: [peerT], questions: [], butler_key: null, synced_at: null }, peer);

  assert.equal(canPinTopic(localT, ['topic_pin'], []), true);
  assert.equal(canPinTopic(localT, ['say'], ['topic_pin']), false);
  assert.equal(canPinTopic(peerT, ['topic_pin'], ['say']), false);
  assert.equal(canPinTopic(peerT, ['say'], ['topic_pin']), true);
  assert.equal(canPinTopic({ ...localT, kind: 'lead' }, ['topic_pin'], ['topic_pin']), false);
  resetPeerRegistry();
});
