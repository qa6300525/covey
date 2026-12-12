import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as PO from '../client/src/data/pendingOps.ts';
import * as QS from '../client/src/cv/queuedState.ts';
import * as OT from '../client/src/cv/opTrack.ts';
import * as RS from '../client/src/cv/recallState.ts';
import * as OW from '../client/src/cv/opWords.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readSrc = (rel) => readFileSync(join(ROOT, 'client/src', rel), 'utf8');

function memoryStorage() {
  const kv = new Map();
  return {
    get: async (k) => kv.get(k),
    set: async (k, v) => { kv.set(k, structuredClone(v)); },
    del: async (k) => { kv.delete(k); },
    keys: async () => [...kv.keys()],
    clear: async () => { kv.clear(); },
  };
}

function makeQuestion(overrides = {}) {
  return {
    token: 'tok-1',
    topic_key: 't-ans',
    state: 'open',
    asked_at: 1000,
    questions: [
      {
        id: 'q1',
        header: '策略',
        question: '接下来怎么推进？',
        multiple: false,
        options: [
          { label: '方案 A（推荐）', description: '先补单测再发布' },
          { label: '方案 B', description: '先只看日志' },
        ],
      },
    ],
    ...overrides,
  };
}

function baseTopic(key, overrides = {}) {
  return {
    key,
    kind: 'topic',
    number: 1633,
    title: '排查答题卡顿',
    state: '等你',
    tone: 'waiting',
    updated_at: 1000,
    unseen: false,
    board: 'waiting',
    ...overrides,
  };
}

test('四种答题提交（单题手写、选选项带补充、多题跳过带补充、交给你定）均生成即时气泡，不处理与撤销不画气泡', () => {
  const q1 = makeQuestion();
  // 1) 单题直接在底部输入框手写回答（不点选项）
  const freeReq = {
    op_id: 'op-free',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '先核对真实日志再定' }, note: '' },
  };
  const freeIntent = PO.buildIntentFromOutbox(freeReq, { question: q1, includeAnswerBubble: true, baseSeq: 12 });
  assert.equal(freeIntent.type, 'answer');
  assert.equal(PO.isAnswerBubbleOp({ intent: freeIntent }), true);
  assert.deepEqual(freeIntent.answers, [{ question: '接下来怎么推进？', choice: '先核对真实日志再定' }]);
  assert.equal(freeIntent.restoreDraft, '先核对真实日志再定', '单题手写回答可放回底部输入框');

  // 2) 单题点选项 + 底部写补充说明
  const pickReq = {
    op_id: 'op-pick',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 A（推荐）' }, note: '顺手把截图也附上' },
  };
  const pickIntent = PO.buildIntentFromOutbox(pickReq, { question: q1, includeAnswerBubble: true, baseSeq: 12 });
  assert.deepEqual(pickIntent.answers, [{ question: '接下来怎么推进？', choice: '方案 A（推荐）' }]);
  assert.equal(pickIntent.note, '顺手把截图也附上');
  assert.equal(pickIntent.restoreDraft, '顺手把截图也附上');

  // 2b) 单题仅点选项不写补充：不把选项标签当作可放回输入框的草稿
  const optOnlyReq = {
    op_id: 'op-opt',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 A（推荐）' }, note: '' },
  };
  const optOnlyIntent = PO.buildIntentFromOutbox(optOnlyReq, { question: q1, includeAnswerBubble: true, baseSeq: 12 });
  assert.equal(optOnlyIntent.restoreDraft, undefined);

  // 3) 多题跳过全部只发补充说明
  const q2 = makeQuestion({
    token: 'tok-2',
    questions: [
      { id: 'a', header: '第一步', question: '先改哪块？', multiple: false, options: [{ label: '前端' }] },
      { id: 'b', header: '第二步', question: '要不要发版？', multiple: false, options: [{ label: '直接发' }] },
    ],
  });
  const skipReq = {
    op_id: 'op-skip',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-2', skip: true, answers: { a: { skip: true }, b: { skip: true } }, note: '这两题先都跳过，先跑压测' },
  };
  const skipIntent = PO.buildIntentFromOutbox(skipReq, { question: q2, includeAnswerBubble: true, baseSeq: 12 });
  assert.deepEqual(skipIntent.answers, [
    { question: '先改哪块？', choice: '没答' },
    { question: '要不要发版？', choice: '没答' },
  ]);
  assert.equal(skipIntent.note, '这两题先都跳过，先跑压测');
  assert.equal(skipIntent.restoreDraft, '这两题先都跳过，先跑压测');

  // 4) 一键「交给你定」+ 可选补充说明
  const delReq = {
    op_id: 'op-del',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', delegate: true, note: '注意别改环境变量' },
  };
  const delIntent = PO.buildIntentFromOutbox(delReq, { question: q1, includeAnswerBubble: true, baseSeq: 12 });
  assert.deepEqual(delIntent.answers, [{ question: '接下来怎么推进？', choice: '交给你定' }]);
  assert.equal(delIntent.note, '注意别改环境变量');

  // 5) 不处理（aside）与撤销（restore）不生成对话气泡
  const asideIntent = PO.buildIntentFromOutbox(
    { op_id: 'op-aside', kind: 'answer', topic_key: 't-ans', payload: { token: 'tok-1', aside: true } },
    { question: q1, includeAnswerBubble: true, baseSeq: 12 },
  );
  const restoreIntent = PO.buildIntentFromOutbox(
    { op_id: 'op-restore', kind: 'answer', topic_key: 't-ans', payload: { token: 'tok-1', restore: true } },
    { question: q1, includeAnswerBubble: true, baseSeq: 12 },
  );
  assert.equal(PO.isAnswerBubbleOp({ intent: asideIntent }), false);
  assert.equal(PO.isAnswerBubbleOp({ intent: restoreIntent }), false);
});

test('答题待发气泡立即上屏，问题先收起但新轮次未到时不消失，回显同帧无缝切换无重影', () => {
  let clock = 1_700_000_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const q = makeQuestion();
  const req = {
    op_id: 'op-ans-1',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '先看日志再修' }, note: '' },
  };
  const intent = PO.buildIntentFromOutbox(req, { question: q, includeAnswerBubble: true, baseSeq: 5 });
  store.upsert({
    opId: req.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'sending',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent,
  });

  // 1) 提交当下立刻进入 pendingSayOf 供 PendingList 渲染
  const pending0 = store.pendingSayOf('t-ans');
  assert.equal(pending0.length, 1);
  assert.equal(pending0[0].kind, 'answer');
  assert.equal(pending0[0].phase, 'sending');
  assert.deepEqual(pending0[0].answers, [{ question: '接下来怎么推进？', choice: '先看日志再修' }]);
  assert.equal(OW.bubbleWords(pending0[0]).text, '发送中…');

  // 2) POST 成功且服务端先收起问题（items=1），但新 owner 轮次还没推回：snapshot 和 turns 都不许提前清掉气泡
  clock += 1500;
  store.patch('op-ans-1', { phase: 'done', message: '回答已提交，正在处理', doneAt: clock });
  const snapClosed = {
    synced_at: 's1',
    butler_key: null,
    projects: [],
    topics: [baseTopic('t-ans', { state: '在做', tone: 'running', board: '' })],
    questions: [],
  };
  assert.deepEqual(store.reconcileSnapshot(snapClosed, clock + 500), [], '问题虽已收起，但 20 秒内 snapshot 不能提前收掉待发答题气泡');
  const turnsQuestionClosedOnly = {
    topic: { ...baseTopic('t-ans', { state: '在做', tone: 'running' }), workspace: '', project_title: null },
    turns: [{ key: 't-ans:5', seq: 5, role: 'agent', status: 'waiting', body: '请确认' }],
    question: { ...q, state: 'answered' },
    outbox: [{ seq: 1, op_id: 'op-ans-1', kind: 'answer', topic_key: 't-ans', project_key: null, payload: req.payload, state: 'done', message: '已提交', created_at: '' }],
  };
  assert.deepEqual(store.reconcileTurns('t-ans', turnsQuestionClosedOnly, clock + 1000).removed, [], '新用户轮次未到前气泡必须常驻，不出现空白断档');
  assert.equal(store.pendingSayOf('t-ans').length, 1);

  // 3) 新用户回答轮次推回（携带 source_op）：同帧 visiblePendingItems 立即隐藏待发气泡，零双气泡重影
  const echoedTurn = {
    key: 't-ans:6',
    seq: 6,
    role: 'owner',
    status: 'done',
    body: '用户补充回答：\n接下来怎么推进？\n先看日志再修',
    answers: [{ question: '接下来怎么推进？', choice: '先看日志再修' }],
    source_op: 'op-ans-1',
    started_at: Math.floor((clock + 2500) / 1000),
  };
  const visBeforeReconcile = QS.visiblePendingItems(store.pendingSayOf('t-ans'), {
    turns: [...turnsQuestionClosedOnly.turns, echoedTurn],
    queueBubbleOn: false,
  });
  assert.equal(visBeforeReconcile.length, 0, '同帧已有正式回答气泡时 PendingList 立刻隐去，无重影');

  const rec = store.reconcileTurns('t-ans', { ...turnsQuestionClosedOnly, turns: [...turnsQuestionClosedOnly.turns, echoedTurn] }, clock + 2500);
  assert.deepEqual(rec.removed, ['op-ans-1']);
  assert.equal(store.pendingSayOf('t-ans').length, 0);
});

test('旧后端无 source_op 时按新 owner 答题轮次兜底对账，不误伤无关旧轮次', () => {
  const p = {
    id: 'op-old-backend',
    kind: 'answer',
    text: '优先跑全量测试',
    note: '优先跑全量测试',
    answers: [{ question: '怎么做？', choice: '没答' }],
    baseSeq: 10,
    at: 1_700_000_000_000,
    phase: 'sent',
  };
  const oldTurns = [
    { key: 't:8', seq: 8, role: 'owner', body: '用户补充回答：\n旧题\n旧答案', answers: [{ question: '旧题', choice: '旧答案' }], started_at: 1_699_999_000 },
    { key: 't:11', seq: 11, role: 'owner', body: '普通发言', started_at: 1_700_000_005 },
  ];
  assert.equal(PO.findEchoedTurn(p, oldTurns), undefined, '普通发言与旧序号轮次不会误匹配');
  const legacyEcho = {
    key: 't:12',
    seq: 12,
    role: 'owner',
    body: '用户对当前提问的反馈：\n优先跑全量测试',
    answers: [{ question: '怎么做？', choice: '没答' }],
    note: '优先跑全量测试',
    started_at: 1_700_000_006,
  };
  assert.equal(PO.findEchoedTurn(p, [...oldTurns, legacyEcho])?.key, 't:12');
});

test('opTrack：提交回答收到 patched（问题收起）后不提前停拉，持续拉到新用户轮次推回并补刷快照', async () => {
  const req = { op_id: 'op-a1', kind: 'answer', topic_key: 't1', payload: { token: 'tk1', answers: { q1: 'A' }, note: '' } };
  assert.equal(OT.settleMs('answer', req.payload), 15000);
  assert.equal(OT.settleMs('answer', { token: 'tk1', aside: true }), OT.SETTLE_MS);
  assert.equal(OT.settleMs('answer', { token: 'tk1', restore: true }), OT.SETTLE_MS);

  const plan = OT.pullPlan(req, true);
  assert.deepEqual(plan.follow.map(OT.pullId), ['turns:t1']);
  assert.deepEqual((plan.done ?? []).map(OT.pullId), ['snapshot']);

  let now = 0;
  let pulls = 0;
  const pulled = [];
  let view = {
    turns: { question: { token: 'tk1', state: 'open' }, turns: [{ key: 't1:1', role: 'agent', body: '请问' }] },
    snap: { questions: [{ token: 'tk1' }], topics: [] },
  };
  const deps = {
    now: () => now,
    sleep: async (ms) => { now += ms; },
    pull: async (p) => {
      pulled.push(OT.pullId(p));
      if (p.t === 'turns') {
        pulls += 1;
        if (pulls === 1) {
          // 第一次拉取只看到问题收起（对应 ack items=1），新轮次还没生成
          view = { ...view, turns: { question: null, turns: [{ key: 't1:1', role: 'agent', body: '请问' }] } };
        } else if (pulls >= 3) {
          // 第三次拉取看到新用户回答轮次
          view = {
            ...view,
            turns: {
              question: null,
              turns: [
                { key: 't1:1', role: 'agent', body: '请问' },
                { key: 't1:2', role: 'owner', body: '用户补充回答', source_op: 'op-a1' },
              ],
            },
          };
        }
      }
    },
    view: () => view,
  };
  const exp = OT.expectation(req, new Set(['t1:1']));
  const ok = await OT.settle(deps, plan, { phase: 'done', message: '已提交', patched: true }, exp, OT.settleMs(req.kind, req.payload));
  assert.equal(ok, true, '必须等到新回答轮次回来才收敛');
  assert.equal(pulls, 3, 'patched=true 不会在仅问题收起时提前结束');
  assert.equal(pulled[pulled.length - 1], 'snapshot', '新轮次回来后补刷一次快照更新页头/侧栏');
});

test('失败恢复与持久化：unsent/failed 保留待发气泡可还原草稿，重提同题自动清旧失败气泡，跨刷新不丢', async () => {
  const st = memoryStorage();
  let clock = 1_700_000_100_000;
  const s1 = PO.createPendingOpsStore({ storage: () => st, now: () => clock });
  await s1.setScope('https://example.test', 'u1');
  const q = makeQuestion();
  const req1 = {
    op_id: 'op-fail-1',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 A（推荐）' }, note: '优先补单测' },
  };
  s1.upsert({
    opId: req1.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'unsent',
    message: '',
    error: 'Network Error',
    createdAt: clock,
    updatedAt: clock,
    settled: true,
    intent: PO.buildIntentFromOutbox(req1, { question: q, includeAnswerBubble: true, baseSeq: 3 }),
  });
  await s1.flush();

  // 刷新后恢复：失败的答题气泡与原始 payload、草稿完整保留
  const s2 = PO.createPendingOpsStore({ storage: () => st, now: () => clock + 1000 });
  const restored = await s2.prime('https://example.test', 'u1', 50);
  assert.equal(restored, 1);
  const p = s2.pendingSayOf('t-ans')[0];
  assert.equal(p.id, 'op-fail-1');
  assert.equal(p.phase, 'failed');
  assert.equal(RS.restorePendingDraftText(p), '优先补单测');
  assert.deepEqual(p.answerPayload, req1.payload);

  // 同题再次提交时，旧失败气泡自动清理，不会残留双失败气泡
  s2.upsert({
    opId: 'op-retry-2',
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'sending',
    message: '',
    createdAt: clock + 2000,
    updatedAt: clock + 2000,
    settled: false,
    intent: PO.buildIntentFromOutbox({ ...req1, op_id: 'op-retry-2' }, { question: q, includeAnswerBubble: true, baseSeq: 3 }),
  });
  assert.equal(s2.get('op-fail-1'), undefined);
  assert.deepEqual(s2.pendingSayOf('t-ans').map((x) => x.id), ['op-retry-2']);
});

test('接线守卫：答题气泡复用 AnswerTable、问题卡位于 PendingList 之上、卡内提交清输入框且 recentOps 不重复挂回答小字', () => {
  const convBits = readSrc('cv/ConvBits.tsx');
  assert.match(convBits, /<AnswerTable answers=\{qa\} label="你的回答" bare \/>/u);
  assert.match(convBits, /data-testid=\{failed \? 'pending-failed-bubble' : qa \? 'pending-answer-bubble' : undefined\}/u);

  const qSrc = readSrc('cv/Question.tsx');
  assert.match(qSrc, /onSubmitted\?\.\(\)/u);

  const convSrc = readSrc('cv/Conversation.tsx');
  assert.ok(
    convSrc.indexOf('<QuestionSlot ') < convSrc.indexOf('<PendingList '),
    'QuestionSlot 位于 PendingList 之前，答题气泡紧贴问题卡下方与输入框上方弹出',
  );
  assert.match(convSrc, /o\.kind === 'answer' && o\.payload\?\.aside !== true && o\.payload\?\.restore !== true/u);
  assert.match(convSrc, /'重新提交'/u);
});

test('答题待发气泡回显等待放宽至 60 秒（严格从回执完成 doneAt 起算）', () => {
  assert.equal(PO.ECHO_GRACE_MS, 60_000);
  let clock = 1_700_000_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const q = makeQuestion();
  const req = {
    op_id: 'op-ans-slow',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 A（推荐）' }, note: '' },
  };
  const intent = PO.buildIntentFromOutbox(req, { question: q, includeAnswerBubble: true, baseSeq: 5 });
  store.upsert({
    opId: req.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent,
  });

  // 慢链路：提交 30 秒后才收到 done 回执
  const doneAt = clock + 30_000;
  store.patch('op-ans-slow', { phase: 'done', message: '回答已提交', doneAt });
  const pending = store.pendingSayOf('t-ans')[0];
  assert.equal(pending.doneAt, doneAt, 'opToPending 必须透传 doneAt 供气泡层按回执完成时刻计宽限期');

  const snapClosed = {
    synced_at: 's1',
    butler_key: null,
    projects: [],
    topics: [baseTopic('t-ans', { state: '在做', tone: 'running', board: '' })],
    questions: [],
  };
  const turnsNoEcho = {
    topic: { ...baseTopic('t-ans', { state: '在做', tone: 'running' }), workspace: '', project_title: null },
    turns: [{ key: 't-ans:5', seq: 5, role: 'agent', status: 'waiting', body: '请确认' }],
    question: { ...q, state: 'answered' },
    outbox: [{ seq: 1, op_id: 'op-ans-slow', kind: 'answer', topic_key: 't-ans', project_key: null, payload: req.payload, state: 'done', message: '已提交', created_at: '' }],
  };

  // doneAt + 59s（距离 createdAt 已 89s）：三处收敛与气泡清理都必须继续保留，不提前消失
  const at59s = doneAt + 59_000;
  assert.equal(PO.shouldDropPendingBubble(pending, 'done', at59s), false, 'doneAt 后 59 秒内不得提前收掉答题气泡');
  assert.deepEqual(store.reconcileSnapshot(snapClosed, at59s), [], 'reconcileSnapshot 在 doneAt+59s 不得提前回收');
  assert.deepEqual(store.reconcileTurns('t-ans', turnsNoEcho, at59s).removed, [], 'reconcileTurns 在 doneAt+59s 不得提前回收');

  // doneAt + 60.5s：题已关且话题仍在做、回显轮次尚未推回时继续保留答题气泡，不提前消失
  const at60_5s = doneAt + 60_500;
  assert.equal(PO.shouldDropPendingBubble(pending, 'done', at60_5s, { keepWhileRunning: true }), false, '题已关话题在做时超过 60 秒仍保留答题气泡');
  assert.deepEqual(store.reconcileSnapshot(snapClosed, at60_5s), [], 'reconcileSnapshot 在题已关话题在做时保留答题气泡');
  assert.deepEqual(store.reconcileTurns('t-ans', turnsNoEcho, at60_5s).removed, [], 'reconcileTurns 在题已关话题在做时保留答题气泡');

  // 一旦话题不再运行（如做完或空闲），超过 60 秒后按宽限期正常兜底回收
  const turnsDoneNoEcho = {
    ...turnsNoEcho,
    topic: { ...baseTopic('t-ans', { state: '做完', tone: 'done' }), workspace: '', project_title: null },
  };
  assert.equal(PO.shouldDropPendingBubble(pending, 'done', at60_5s, { keepWhileRunning: false }), true);
  assert.deepEqual(store.reconcileTurns('t-ans', turnsDoneNoEcho, at60_5s).removed, ['op-ans-slow']);
});

test('答题待发气泡在题已关且话题在做超过 60 秒后，回显轮次一推回立刻接棒回收', () => {
  let clock = 1_700_000_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const q = makeQuestion();
  const req = {
    op_id: 'op-ans-long-run',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 A（推荐）' }, note: '' },
  };
  const intent = PO.buildIntentFromOutbox(req, { question: q, includeAnswerBubble: true, baseSeq: 5 });
  store.upsert({
    opId: req.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent,
  });
  const doneAt = clock + 10_000;
  store.patch(req.op_id, { phase: 'done', message: '回答已提交', doneAt });

  const at120s = doneAt + 120_000;
  const turnsRunningEchoed = {
    topic: { ...baseTopic('t-ans', { state: '在做', tone: 'running' }), workspace: '', project_title: null },
    turns: [
      { key: 't-ans:5', seq: 5, role: 'agent', status: 'waiting', body: '请确认' },
      {
        key: 't-ans:6',
        seq: 6,
        role: 'owner',
        status: 'done',
        body: '用户补充回答：方案 A（推荐）',
        source_op: req.op_id,
        answers: [{ question: '怎么推进这次改动？', choice: '方案 A（推荐）' }],
      },
    ],
    question: { ...q, state: 'answered' },
    outbox: [{ seq: 1, op_id: req.op_id, kind: 'answer', topic_key: 't-ans', project_key: null, payload: req.payload, state: 'done', message: '已提交', created_at: '' }],
  };
  assert.deepEqual(store.reconcileTurns('t-ans', turnsRunningEchoed, at120s).removed, [req.op_id]);
  assert.equal(store.pendingSayOf('t-ans').length, 0);
});

test('答题待发气泡运行中放宽严格受 ANSWER_RUNNING_HOLD_MS（10 分钟）有界约束，且双窗口重复提交随另一窗口回显立刻收敛', () => {
  assert.equal(PO.ANSWER_RUNNING_HOLD_MS, 10 * 60_000);
  const pendingOpsSrc = readSrc('data/pendingOps.ts');
  assert.doesNotMatch(pendingOpsSrc, /isAnswerBubbleKeptWhileRunning/u, '不得在 retainOp 之前提前 continue 绕开形式化规则');

  const clock = 1_700_000_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const q = makeQuestion();
  const reqWin2 = {
    op_id: 'op-win-2',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 A（推荐）' }, note: '' },
  };
  const intent = PO.buildIntentFromOutbox(reqWin2, { question: q, includeAnswerBubble: true, baseSeq: 5 });
  store.upsert({
    opId: reqWin2.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent,
  });
  const doneAt = clock + 5_000;
  store.patch(reqWin2.op_id, { phase: 'done', message: '已处理', doneAt });

  const snapRunning = {
    synced_at: 's1',
    butler_key: null,
    projects: [],
    topics: [baseTopic('t-ans', { state: '在做', tone: 'running', board: '' })],
    questions: [],
  };
  const turnsNoEcho = {
    topic: { ...baseTopic('t-ans', { state: '在做', tone: 'running' }), workspace: '', project_title: null },
    turns: [{ key: 't-ans:5', seq: 5, role: 'agent', status: 'waiting', body: '请确认' }],
    question: { ...q, state: 'answered' },
    outbox: [{ seq: 1, op_id: reqWin2.op_id, kind: 'answer', topic_key: 't-ans', project_key: null, payload: reqWin2.payload, state: 'done', message: '已处理', created_at: '' }],
  };

  // 9 分 59 秒仍在有界保留期内
  const at9m59s = doneAt + PO.ANSWER_RUNNING_HOLD_MS - 1_000;
  assert.deepEqual(store.reconcileSnapshot(snapRunning, at9m59s), []);
  assert.deepEqual(store.reconcileTurns('t-ans', turnsNoEcho, at9m59s).removed, []);
  assert.equal(PO.shouldDropPendingBubble(store.pendingSayOf('t-ans')[0], 'done', at9m59s, { keepWhileRunning: true }), false);

  // 场景 1：另一窗口 op-win-1 的正式回答轮次落盘后，本窗口重复提交的 op-win-2 立刻收敛（且不同题面不误伤）
  const turnsOtherQuestion = {
    ...turnsNoEcho,
    turns: [
      ...turnsNoEcho.turns,
      {
        key: 't-ans:6',
        seq: 6,
        role: 'owner',
        status: 'done',
        body: '用户补充回答：无关旧题',
        source_op: 'op-other',
        answers: [{ question: '另一道无关的题？', choice: '无所谓' }],
      },
    ],
  };
  assert.deepEqual(store.reconcileTurns('t-ans', turnsOtherQuestion, doneAt + 20_000).removed, [], '不同题面的回答轮次不得误回收当前气泡');
  const turnsSiblingEchoed = {
    ...turnsNoEcho,
    turns: [
      ...turnsNoEcho.turns,
      {
        key: 't-ans:6',
        seq: 6,
        role: 'owner',
        status: 'done',
        body: '用户补充回答：方案 A（推荐）',
        source_op: 'op-win-1',
        answers: [{ question: '接下来怎么推进？', choice: '方案 A（推荐）' }],
      },
    ],
  };
  assert.deepEqual(store.reconcileTurns('t-ans', turnsSiblingEchoed, doneAt + 30_000).removed, [reqWin2.op_id]);

  // 场景 2：即使始终未等到任何回显轮次，满 10 分钟（ANSWER_RUNNING_HOLD_MS）后由 retainOp 严格回收，绝不挂 24 小时
  const store2 = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  store2.upsert({
    opId: 'op-cap-test',
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent,
  });
  store2.patch('op-cap-test', { phase: 'done', message: '已处理', doneAt });
  const at10m = doneAt + PO.ANSWER_RUNNING_HOLD_MS;
  assert.equal(PO.shouldDropPendingBubble(store2.pendingSayOf('t-ans')[0], 'done', at10m + 1, { keepWhileRunning: true }), true);
  assert.deepEqual(store2.reconcileSnapshot(snapRunning, at10m), ['op-cap-test']);
});

test('等待/发送中的答题气泡遇别窗口同题回答绝不提前收掉（后续判失败仍留失败气泡可放回），且 baseSeq=0 不被历史同题面误收', () => {
  const clock = 1_700_000_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const q = makeQuestion();
  const reqWait = {
    op_id: 'op-win-b',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-1', answers: { q1: '方案 B' }, note: '我自己写的方案' },
  };
  const intentWait = PO.buildIntentFromOutbox(reqWait, { question: q, includeAnswerBubble: true, baseSeq: 5 });
  store.upsert({
    opId: reqWait.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: intentWait,
  });

  const siblingTurn = {
    key: 't-ans:6',
    seq: 6,
    role: 'owner',
    status: 'done',
    body: '用户补充回答：方案 A（推荐）',
    source_op: 'op-win-a',
    answers: [{ question: '接下来怎么推进？', choice: '方案 A（推荐）' }],
  };
  const turnsWhileWaiting = {
    topic: { ...baseTopic('t-ans', { state: '在做', tone: 'running' }), workspace: '', project_title: null },
    turns: [{ key: 't-ans:5', seq: 5, role: 'agent', status: 'waiting', body: '请确认' }, siblingTurn],
    question: { ...q, state: 'answered' },
    outbox: [{ seq: 2, op_id: reqWait.op_id, kind: 'answer', topic_key: 't-ans', project_key: null, payload: reqWait.payload, state: 'new', message: '', created_at: '' }],
  };

  // 等待阶段（outbox 仍为 new）遇到另一窗口同题回答：不得提前收掉，以免丢失用户草稿
  const rec1 = store.reconcileTurns('t-ans', turnsWhileWaiting, clock + 5_000);
  assert.deepEqual(rec1.removed, [], '等待阶段的答题气泡不得被别窗口同题回显提前收掉');
  assert.equal(store.get('op-win-b')?.phase, 'waiting');

  // 随后后端对该不同答案判失败：必须保留失败气泡并可提取原文放回重填
  const turnsRejected = {
    ...turnsWhileWaiting,
    outbox: [{ seq: 2, op_id: reqWait.op_id, kind: 'answer', topic_key: 't-ans', project_key: null, payload: reqWait.payload, state: 'failed', message: '该问题已在其他窗口回答', created_at: '' }],
  };
  const rec2 = store.reconcileTurns('t-ans', turnsRejected, clock + 8_000);
  assert.deepEqual(rec2.removed, []);
  assert.equal(rec2.failed.length, 1);
  assert.equal(store.get('op-win-b')?.phase, 'failed');
  assert.equal(store.failedSays().some((p) => p.id === 'op-win-b'), true, '被拒后必须保留失败气泡供放回重填');
  assert.equal(RS.restorePendingDraftText(store.pendingSayOf('t-ans')[0]), '我自己写的方案');

  // baseSeq=0（如看板快速答题未缓存轮次）即使已 done，也不得被历史同题面轮次误收
  const storeZero = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const reqZero = {
    op_id: 'op-q2-zero',
    kind: 'answer',
    topic_key: 't-ans',
    payload: { token: 'tok-2', answers: { q1: '方案 A（推荐）' }, note: '' },
  };
  const intentZero = PO.buildIntentFromOutbox(reqZero, { question: { ...q, token: 'tok-2' }, includeAnswerBubble: true, baseSeq: 0 });
  storeZero.upsert({
    opId: reqZero.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ans',
    viewKey: 't-ans',
    phase: 'done',
    message: '已提交',
    createdAt: clock,
    updatedAt: clock,
    doneAt: clock + 1_000,
    settled: false,
    intent: intentZero,
  });
  const turnsWithOlderSameQ = {
    topic: { ...baseTopic('t-ans', { state: '在做', tone: 'running' }), workspace: '', project_title: null },
    turns: [{ key: 't-ans:3', seq: 3, role: 'owner', status: 'done', body: '旧回答', source_op: 'op-old-q1', answers: [{ question: '接下来怎么推进？', choice: '方案 B' }] }],
    question: { ...q, token: 'tok-2', state: 'answered' },
    outbox: [{ seq: 3, op_id: reqZero.op_id, kind: 'answer', topic_key: 't-ans', project_key: null, payload: reqZero.payload, state: 'done', message: '已提交', created_at: '' }],
  };
  assert.deepEqual(storeZero.reconcileTurns('t-ans', turnsWithOlderSameQ, clock + 5_000).removed, [], 'baseSeq=0 时不得被历史同题面轮次误收');
});
