// 置顶（v59，client/src/data/topicPins.ts）：用户在网页侧栏钉住的话题，按置顶先后排；先显示结果（opTrack.optimisticTopic），
// 首屏缓存留下置顶的（snapCache.pickTopics），手机「话题」页最上面一节置顶（topicsList.topicsView）。跑：npm run test:pins
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as TP from '../client/src/data/topicPins.ts';
import { PIN_SHOWN, isPinned, pinnedTopics, pinsShown } from '../client/src/data/topicPins.ts';
import { applyOptimistic, optimisticTopic, pullPlan, undoOptimistic } from '../client/src/cv/opTrack.ts';
import { pickTopics } from '../client/src/data/snapCache.ts';
import { topicsView } from '../client/src/cv/topicsList.ts';

const topic = (key, n, extra = {}) => ({ key, kind: 'topic', number: n, title: `话题${n}`, tone: 'done', state: 'done', unseen: false, latest: '', updated_at: 1000 + n, project_key: null, ...extra });

test('置顶的按置顶先后排，新的在最后；只有普通话题，不设数量上限', () => {
  const ts = [topic('a', 1, { pinned_at: 300 }), topic('b', 2, { pinned_at: 100 }), topic('c', 3), topic('d', 4, { pinned_at: 200 }),
    { ...topic('e', 5, { pinned_at: 50 }), kind: 'butler' }];
  assert.deepEqual(pinnedTopics(ts).map((t) => t.key), ['b', 'd', 'a']);
  assert.equal(isPinned(ts[2]), false);
  const many = Array.from({ length: 25 }, (_, i) => topic(`k${i}`, i, { pinned_at: 100 + i }));
  assert.equal(pinnedTopics(many).length, 25);
  assert.deepEqual(pinnedTopics(many).map((t) => t.key), many.map((t) => t.key));
  assert.equal('PIN_LIMIT' in TP, false, '置顶不再保留前端数量上限常量');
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
  const waiting = topic('k7', 7, { tone: 'waiting', state: 'waiting' });
  const pinnedWaiting = topic('k6', 6, { tone: 'waiting', state: 'waiting', pinned_at: 200 });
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
  const intents = new Map([['a', { pinned: true, at: 300, t: now }], ['b', { pinned: false, at: 0, t: now }], ['c', { pinned: true, at: 1, t: now }]]);
  const got = withPinIntents(ts, intents, now + 10);
  assert.equal(got[0].pinned_at, 300);
  assert.equal('pinned_at' in got[1], false);
  assert.equal(got[2], ts[2], '管家不能置顶');
  assert.equal(withPinIntents(ts, intents, now + INTENT_MS), ts, '过了 INTENT_MS 照快照画');
  const agree = new Map([['b', { pinned: true, at: 100, t: now }]]);
  assert.equal(withPinIntents(ts, agree, now), ts, '快照已经是这样就不盖');
});

test('改名（v60）：新名字先显示、标成主人起的；恢复自动标题等 Covey 推回来；管家的不改；回执后不另取数', () => {
  const t = topic('a', 1, { title: '在 /mnt/x 接着做' });
  const got = optimisticTopic({ kind: 'topic_rename', payload: { title: '  月底   对账 ' } }, t);
  assert.equal(got.title, '月底 对账');
  assert.equal(got.title_custom, true);
  assert.equal(optimisticTopic({ kind: 'topic_rename', payload: { title: '' } }, t), null);
  assert.equal(optimisticTopic({ kind: 'topic_rename', payload: { title: '月底 对账' } }, { ...t, title: '月底 对账', title_custom: true }), null);
  assert.equal(optimisticTopic({ kind: 'topic_rename', payload: { title: 'x' } }, { ...t, kind: 'butler' }), null);
  assert.deepEqual(pullPlan({ kind: 'topic_rename', topic_key: 'a', payload: { title: 'x' } }), { all: [], follow: [] });
});

test('刚改的名字叠到侧栏冻住的快照上：有新名字就盖，恢复自动标题不盖，到点不再盖', async () => {
  const { withRenameIntents, RENAME_MS } = await import('../client/src/data/topicRename.ts');
  const ts = [topic('a', 1, { title: '旧名字' }), { ...topic('b', 2), kind: 'butler' }];
  assert.equal(withRenameIntents(ts, new Map(), 0), ts);
  const now = 5000;
  const got = withRenameIntents(ts, new Map([['a', { title: '新名字', t: now }], ['b', { title: 'x', t: now }]]), now + 1);
  assert.deepEqual([got[0].title, got[0].title_custom, got[1]], ['新名字', true, ts[1]]);
  assert.equal(withRenameIntents(ts, new Map([['a', { title: '', t: now }]]), now), ts);
  assert.equal(withRenameIntents(ts, new Map([['a', { title: '新名字', t: now }]]), now + RENAME_MS), ts);
});

test('置顶与取消置顶均给 5 秒即时撤销，手机端副文与提示不写“侧栏”，撤销回写不二次弹窗', () => {
  assert.equal(typeof TP.pinToastPlan, 'function', 'topicPins.ts 应导出 pinToastPlan');
  assert.equal(TP.PIN_UNDO_MS, 5000);
  // 1) 桌面端置顶：5 秒撤销 + 保留桌面侧栏指引
  const deskPin = TP.pinToastPlan({ name: 'T12 密度', pinned: true, desktop: true });
  assert.deepEqual(deskPin, {
    kind: 'success',
    title: '已置顶：T12 密度',
    description: '在侧栏最上面的「置顶」里',
    duration: 5000,
    undo: { pinned: false },
  });
  // 2) 手机端置顶：5 秒撤销 + 不出现“侧栏”字样
  const mobPin = TP.pinToastPlan({ name: 'T12 密度', pinned: true, desktop: false });
  assert.equal(mobPin.kind, 'success');
  assert.equal(mobPin.title, '已置顶：T12 密度');
  assert.equal(mobPin.duration, 5000);
  assert.deepEqual(mobPin.undo, { pinned: false });
  assert.ok(mobPin.description && !mobPin.description.includes('侧栏'), `手机端副文不应提侧栏：${mobPin.description}`);
  // 3) 取消置顶：保留 5 秒撤销并带回原置顶时间
  const unpin = TP.pinToastPlan({ name: 'T12 密度', pinned: false, wasPinnedAt: 1700, desktop: false });
  assert.deepEqual(unpin, {
    kind: 'message',
    title: '已取消置顶：T12 密度',
    duration: 5000,
    undo: { pinned: true, at: 1700 },
  });
  // 4) 点击「撤销」发起的反向操作不再二次弹提示
  assert.equal(TP.pinToastPlan({ name: 'T12 密度', pinned: false, wasPinnedAt: 1700, fromUndo: true, desktop: false }), null);
  assert.equal(TP.pinToastPlan({ name: 'T12 密度', pinned: true, at: 1700, fromUndo: true, desktop: true }), null);

  // 5) 组件接线：PinBits 用 useIsDesktop() 区分双端文案并挂撤销动作，PhoneActionSheet 读 pinnedNow 即时叠加态
  const cv = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
  const bits = readFileSync(join(cv, 'PinBits.tsx'), 'utf8');
  assert.match(bits, /useIsDesktop\(\)/u, 'PinBits 需按桌面/手机区分置顶副文');
  assert.match(bits, /pinToastPlan\(/u, 'PinBits 需走 pinToastPlan 统一生成置顶与取消置顶撤销提示');
  assert.match(bits, /在侧栏最上面的「置顶」里/u, '桌面端指引保留不变');
  assert.doesNotMatch(bits, /PIN_LIMIT|最多置顶/u, 'PinBits 不再按固定数量上限拦截置顶');
  const sheet = readFileSync(join(cv, 'm', 'PhoneActionSheet.tsx'), 'utf8');
  assert.match(sheet, /pinnedNow\(t\)/u, 'PhoneActionSheet 需读取 pendingOps 叠加后的即时置顶态');
});
