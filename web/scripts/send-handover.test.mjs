// 发送交接逐帧回归网 + 过程折叠栏归一与单源运行态校验。跑：npm run test:send-handover
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as Q from '../client/src/cv/queuedState.ts';
import * as L from '../client/src/cv/lib.ts';
import * as P from '../client/src/cv/processStream.ts';
import * as PO from '../client/src/data/pendingOps.ts';
import * as TS from '../client/src/cv/topicSelectors.ts';
import * as W from '../client/src/cv/opWords.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const CV = join(SRC, 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');
const readSrc = (rel) => readFileSync(join(SRC, rel), 'utf8');

function memoryStorage(opts = {}) {
  const map = new Map();
  const failSet = () => opts.failSet?.() ?? false;
  const failGet = () => opts.failGet?.() ?? false;
  return {
    map,
    storage: {
      async get(key) {
        if (failGet()) throw new Error('SecurityError');
        return map.get(key);
      },
      async set(key, val) {
        if (failSet()) throw new Error('QuotaExceededError');
        map.set(key, structuredClone(val));
      },
      async del(key) {
        map.delete(key);
      },
      async keys() {
        return [...map.keys()];
      },
      async clear() {
        map.clear();
      },
    },
  };
}

/** 模拟对话区同一渲染帧的三个气泡槽位：正式轮次（turns）、PendingList、QueuedBubbles。 */
function inspectFrame(frame, textMatch) {
  const { turns, pending, queuedJobs, queueBubbleOn, room = false } = frame;
  const matched = [];
  const matches = (s) => (typeof textMatch === 'function' ? textMatch(s) : s.trim() === textMatch.trim());

  for (const t of turns) {
    if (t.role === 'owner' && matches(t.body)) {
      matched.push({ slot: 'turns', key: t.key });
    }
  }
  const pendVisible = Q.visiblePendingItems(pending, { turns, queuedJobs, queueBubbleOn, room });
  for (const p of pendVisible) {
    if (matches(p.text)) {
      matched.push({ slot: 'pending', key: p.id });
    }
  }
  const queueEntries = Q.buildQueuedEntries(queuedJobs, pending, queueBubbleOn, turns, room);
  for (const e of queueEntries) {
    const txt = e.kind === 'job' ? e.job.text : e.pending.text;
    if (matches(txt)) {
      matched.push({ slot: e.kind === 'job' ? 'queued:job' : 'queued:pending', key: e.key, index: e.index });
    }
  }
  return { count: matched.length, matched, pendVisible, queueEntries };
}

test('发送 → 排队 → 确认 → 升格开跑（逐帧）：任一帧同句话仅出现 1 个气泡，key 稳定不重挂，直达 turns 也不双显', () => {
  const t0 = 1_765_000_000_000;
  const runTurns = [
    { key: 't1:1', seq: 1, role: 'owner', status: 'done', body: '先跑第一轮', started_at: Math.floor(t0 / 1000) - 60 },
    { key: 't1:2', seq: 2, role: 'agent', status: 'running', job_id: '41', body: '正在执行', started_at: Math.floor(t0 / 1000) - 55 },
  ];
  const m1Text = '跑完之后再补一组边界测试';
  const m2Text = '最后顺手检查下样式';
  const p1 = { id: 'op1', text: m1Text, baseSeq: 2, at: t0, delivery: 'queue' };
  const p2 = { id: 'op2', text: m2Text, baseSeq: 2, at: t0 + 1000, delivery: 'queue' };
  const j1 = { job_id: '101', message_id: 'web-op1', text: m1Text, created_at: Math.floor(t0 / 1000) };
  const j2 = { job_id: '102', message_id: 'web-op2', text: m2Text, created_at: Math.floor(t0 / 1000) + 1 };

  // 第 0 帧：用户按下排队发送 M1，pending 入本地仓，queuedJobs 尚未返回
  const f0 = inspectFrame({ turns: runTurns, pending: [p1], queuedJobs: [], queueBubbleOn: true }, m1Text);
  assert.equal(f0.count, 1, '第 0 帧仅在 QueuedBubbles 渲染 1 次');
  assert.equal(f0.matched[0].slot, 'queued:pending');
  assert.equal(f0.matched[0].key, 'web-op1');

  // 第 1 帧：服务端确认入队（queuedJobs 已含 web-op1），但 effect 尚未删除 pending
  const f1 = inspectFrame({ turns: runTurns, pending: [p1], queuedJobs: [j1], queueBubbleOn: true }, m1Text);
  assert.equal(f1.count, 1, '第 1 帧确认瞬间不可双显');
  assert.equal(f1.matched[0].slot, 'queued:job');
  assert.equal(f1.matched[0].key, 'web-op1', '乐观项与确认项必须复用同一 React key');

  // 第 2 帧：effect 清理 pending 后并继续排队发 M2
  const f2m1 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1], queueBubbleOn: true }, m1Text);
  const f2m2 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1], queueBubbleOn: true }, m2Text);
  assert.equal(f2m1.count, 1);
  assert.equal(f2m2.count, 1);
  assert.equal(f2m1.matched[0].index, 0);
  assert.equal(f2m2.matched[0].index, 1, '第 2 条排队必须严格跟在第 1 条后');

  // 第 3 帧：M2 也确认入队
  const f3m1 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1, j2], queueBubbleOn: true }, m1Text);
  const f3m2 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1, j2], queueBubbleOn: true }, m2Text);
  assert.equal(f3m1.count, 1);
  assert.equal(f3m2.count, 1);

  // 第 4 帧：第 1 轮结束，M1 升格进 turns（queuedJobs 移出 j1 仅留 j2）
  const promotedTurns = [
    runTurns[0],
    { ...runTurns[1], status: 'done' },
    { key: 't1:3', seq: 3, role: 'owner', status: 'done', body: m1Text, started_at: Math.floor(t0 / 1000) + 5 },
    { key: 't1:4', seq: 4, role: 'agent', status: 'running', job_id: '101', body: '', started_at: Math.floor(t0 / 1000) + 6 },
  ];
  const f4m1 = inspectFrame({ turns: promotedTurns, pending: [], queuedJobs: [j2], queueBubbleOn: true }, m1Text);
  const f4m2 = inspectFrame({ turns: promotedTurns, pending: [], queuedJobs: [j2], queueBubbleOn: true }, m2Text);
  assert.equal(f4m1.count, 1, '升格瞬间 M1 仅由 turns 渲染 1 次');
  assert.equal(f4m1.matched[0].slot, 'turns');
  assert.equal(f4m2.count, 1);
  assert.equal(f4m2.matched[0].slot, 'queued:job');

  // 第 5 帧（极端竞态）：发 M3 带 delivery=queue 恰逢上一轮结束，服务端跳过 queuedJobs 直达 turns，且 effect 尚未清 pending
  const m3Text = '直达新一轮的消息';
  const p3 = { id: 'op3', text: m3Text, baseSeq: 4, at: t0 + 8000, delivery: 'queue' };
  const directTurns = [
    ...promotedTurns.slice(0, 3),
    { ...promotedTurns[3], status: 'done' },
    { key: 't1:5', seq: 5, role: 'owner', status: 'done', body: m3Text, started_at: Math.floor(t0 / 1000) + 9 },
  ];
  for (const queueBubbleOn of [true, false]) {
    const f5 = inspectFrame({ turns: directTurns, pending: [p3], queuedJobs: [], queueBubbleOn }, m3Text);
    assert.equal(f5.count, 1, `直达 turns（queueBubbleOn=${queueBubbleOn}）在 effect 清理前也不得双显`);
    assert.equal(f5.matched[0].slot, 'turns');
  }
});

test('运行中补充（steer）→ 同 seq 容钟差回显、顺序追加、带附件与大厅 ob- 回显：任意帧严格 1 个气泡', () => {
  const t0 = 1_765_000_100_000;
  const baseTurns = [
    { key: 't2:1', seq: 1, role: 'owner', status: 'done', body: '原始任务', started_at: Math.floor(t0 / 1000) - 30 },
    { key: 't2:2', seq: 2, role: 'agent', status: 'running', job_id: '55', body: '处理中', started_at: Math.floor(t0 / 1000) - 25 },
  ];
  const steerText = '顺手把超时改到 30 秒';
  const pSteer = { id: 'op-steer', text: steerText, baseSeq: 2, at: t0 };

  // 第 0 帧：发出补充，尚未回显 -> PendingList 渲染 1 次
  const f0 = inspectFrame({ turns: baseTurns, pending: [pSteer], queuedJobs: [], queueBubbleOn: true }, steerText);
  assert.equal(f0.count, 1);
  assert.equal(f0.matched[0].slot, 'pending');

  // 第 1 帧：服务端将补充插到运行轮之前（占 seq=2，运行轮挪到 seq=3），存在 45 秒跨机钟差，且 effect 尚未清 pending
  const echoedSteerTurns = [
    baseTurns[0],
    { key: 't2:2-s', seq: 2, role: 'owner', status: 'done', body: steerText, started_at: Math.floor((t0 - 45_000) / 1000) },
    { ...baseTurns[1], seq: 3 },
  ];
  const f1 = inspectFrame({ turns: echoedSteerTurns, pending: [pSteer], queuedJobs: [], queueBubbleOn: true }, steerText);
  assert.equal(f1.count, 1, '同 seq 补充回显渲染同帧必须立刻去重，禁止 1 帧双气泡');
  assert.equal(f1.matched[0].slot, 'turns');

  // 第 2 帧：effect 清理 pending 后保持 1 个气泡
  const f2 = inspectFrame({ turns: echoedSteerTurns, pending: [], queuedJobs: [], queueBubbleOn: true }, steerText);
  assert.equal(f2.count, 1);
  assert.equal(f2.matched[0].slot, 'turns');

  // 带附件发送：服务端在正文后附加了附件说明块，同帧也不得双显
  const attText = '看下这张截图';
  const pAtt = { id: 'op-att', text: attText, baseSeq: 3, at: t0 + 5000, files: [{ name: 'shot.png', src: 'blob:1' }] };
  const attTurns = [
    ...echoedSteerTurns,
    { key: 't2:4', seq: 4, role: 'owner', status: 'done', body: `${attText}\n\n附件：shot.png`, started_at: Math.floor(t0 / 1000) + 6 },
  ];
  const fAtt0 = inspectFrame({ turns: echoedSteerTurns, pending: [pAtt], queuedJobs: [], queueBubbleOn: false }, (s) => s.startsWith(attText));
  const fAtt1 = inspectFrame({ turns: attTurns, pending: [pAtt], queuedJobs: [], queueBubbleOn: false }, (s) => s.startsWith(attText));
  assert.equal(fAtt0.count, 1);
  assert.equal(fAtt0.matched[0].slot, 'pending');
  assert.equal(fAtt1.count, 1);
  assert.equal(fAtt1.matched[0].slot, 'turns');

  // 大厅 ob-<op_id> 落盘回显：即使正文经过服务端整理，key 对上即同步去重
  const pRoom = { id: 'op-room', text: '给管家留个言', baseSeq: 4, at: t0 + 9000 };
  const roomTurns = [
    ...attTurns,
    { key: 'ob-op-room', seq: 5, role: 'owner', status: 'done', body: '给管家留个言', started_at: Math.floor(t0 / 1000) + 10 },
  ];
  const fRoom = inspectFrame({ turns: roomTurns, pending: [pRoom], queuedJobs: [], queueBubbleOn: false, room: true }, '给管家留个言');
  assert.equal(fRoom.count, 1);
  assert.equal(fRoom.matched[0].slot, 'turns');
});

test('停止 → 正在停 → 轮次结束（逐帧）：turns 单源停下后绝不被滞后快照闪回“在做”，且新开一轮不误锁停止按钮', () => {
  const t0 = 1_765_000_200_000;
  const staleSnapRunning = { state: '在做', tone: 'running', unseen: false, board: 'done', progress: { stopping: true } };
  const runningTurns = [
    { key: 't3:1', seq: 1, role: 'owner', status: 'done', body: '跑个长任务' },
    { key: 't3:2', seq: 2, role: 'agent', status: 'running', job_id: '88', body: '执行中' },
  ];

  // 第 0 帧：运行中，未点停止
  const r0 = L.resolveTopicRunning({ turnsReady: true, turns: runningTurns, snapTopic: staleSnapRunning });
  const s0 = Q.computeStoppingState({
    running: r0, liveJob: '88', outbox: [], turnStopping: false, topicStopping: false, stopOp: null, nowMs: t0,
  });
  assert.equal(r0, true);
  assert.equal(s0, false);

  // 第 1 帧：点击停止（payload 携带 target_job_id='88'），请求发出中
  assert.deepEqual(Q.buildStopPayload(false, '88'), { target_job_id: '88' });
  const stopOpPosted = { id: 'op-stop', posted: true, job: '88' };
  const s1 = Q.computeStoppingState({
    running: true,
    liveJob: '88',
    outbox: [{ kind: 'stop', state: 'new', payload: { target_job_id: '88' } }],
    turnStopping: false,
    topicStopping: false,
    stopOp: { id: 'op-stop', posted: false, job: '88' },
    nowMs: t0 + 100,
  });
  assert.equal(s1, true, '点击停止后立刻进入正在停');

  // 第 2 帧：回执 done，服务端标记 turn.stopping=true
  const s2 = Q.computeStoppingState({
    running: true,
    liveJob: '88',
    outbox: [{ kind: 'stop', state: 'done', payload: { target_job_id: '88' } }],
    turnStopping: true,
    topicStopping: true,
    stopOp: stopOpPosted,
    stopPhase: 'done',
    stopAt: t0 + 400,
    nowMs: t0 + 800,
  });
  assert.equal(s2, true);

  // 第 3 帧：turns 率先落地 status='failed'，但低频快照仍滞后显示 tone='running' 且 progress.stopping=true
  const endedTurns = [
    runningTurns[0],
    { ...runningTurns[1], status: 'failed', stopping: false },
  ];
  const r3 = L.resolveTopicRunning({ turnsReady: true, turns: endedTurns, snapTopic: staleSnapRunning });
  const s3 = Q.computeStoppingState({
    running: r3,
    liveJob: Q.runningTargetJobId(endedTurns, 't3'),
    outbox: [{ kind: 'stop', state: 'done', payload: { target_job_id: '88' } }],
    turnStopping: false,
    topicStopping: true,
    stopOp: stopOpPosted,
    stopPhase: 'done',
    stopAt: t0 + 400,
    nowMs: t0 + 1500,
  });
  const tone3 = L.resolveTopicHeadTone({
    topic: staleSnapRunning,
    baseTone: 'running',
    turnsReady: true,
    running: r3,
    failed: true,
    pressing: false,
    lastStatus: 'failed',
    snapLive: true,
  });
  assert.equal(r3, false, 'turns 已结束时 running 必须立刻为 false，不被低频快照 OR 拉回');
  assert.equal(s3, false, 'turns 已结束时 stopping 必须立刻释放');
  assert.equal(tone3, 'cancelled', '页头状态胶囊必须立刻收口为已停止，不闪回在做');

  // 第 4 帧：仅过 2 秒用户又开了新一轮（job_id='89'），旧 stopOp（job='88'）不得误锁新一轮的停止按钮
  const nextTurns = [
    ...endedTurns,
    { key: 't3:3', seq: 3, role: 'owner', status: 'done', body: '换个思路再跑' },
    { key: 't3:4', seq: 4, role: 'agent', status: 'running', job_id: '89', body: '' },
  ];
  const r4 = L.resolveTopicRunning({ turnsReady: true, turns: nextTurns, snapTopic: { state: '已停止', tone: 'cancelled', unseen: false } });
  const s4 = Q.computeStoppingState({
    running: r4,
    liveJob: Q.runningTargetJobId(nextTurns, 't3'),
    outbox: [{ kind: 'stop', state: 'done', payload: { target_job_id: '88' } }],
    turnStopping: false,
    topicStopping: false,
    stopOp: stopOpPosted,
    stopPhase: 'done',
    stopAt: t0 + 400,
    nowMs: t0 + 3000,
  });
  const tone4 = L.resolveTopicHeadTone({
    topic: { state: '已停止', tone: 'cancelled', unseen: false },
    baseTone: 'cancelled',
    turnsReady: true,
    running: r4,
    failed: false,
    pressing: false,
    lastStatus: 'running',
    snapLive: true,
  });
  assert.equal(r4, true);
  assert.equal(s4, false, '新一轮 job #89 不得被旧停止操作 job #88 锁死');
  assert.equal(tone4, 'running');
});

test('过程区折叠栏归一与源码接线：远程截断和本地折叠同时存在时合为单条，发送交接渲染期过滤已接线', () => {
  const merged = P.buildFoldBarPlan({
    mode: 'narrative',
    truncated: true,
    earlierOpen: false,
    earlierCount: 18,
    earlierSteps: 76,
    totalLocalPlain: 0,
    allToolsOpen: false,
    chapterStepBudget: 120,
  });
  assert.equal(merged.mergedIntoTrunc, true);
  assert.equal(merged.mergedNote, '当前页折叠了 18 段较早进展');
  assert.equal(merged.expandLabel, '展开较早 16 段');

  const localOnly = P.buildFoldBarPlan({
    mode: 'plain',
    truncated: false,
    earlierOpen: false,
    earlierCount: P.STEPS_PAGE_SIZE + 15,
    earlierSteps: 0,
    totalLocalPlain: P.STEPS_PAGE_SIZE + 27,
    allToolsOpen: false,
    chapterStepBudget: null,
  });
  assert.equal(localOnly.mergedIntoTrunc, false);
  assert.match(localOnly.expandLabel, new RegExp(`展开较早 ${P.STEPS_PAGE_SIZE} 步`, 'u'));

  const wf = readCv('Waterfall.tsx');
  assert.match(wf, /buildFoldBarPlan\(/u);
  assert.match(wf, /chapterSlice\.earlierCount > 0 && !foldPlan\.mergedIntoTrunc/u);
  assert.match(wf, /plainSlice\.earlierCount > 0 && !foldPlan\.mergedIntoTrunc/u);
  assert.match(readCv('ConvBits.tsx'), /visiblePendingItems\(pending/u);
  assert.match(readCv('QueuedBubbles.tsx'), /buildQueuedEntries\(jobs, pending, queueBubbleOn, turns \?\? \[\], roomLead\)/u);
  assert.match(readCv('Conversation.tsx'), /resolveRoomRuntimeState\(/u);
  assert.match(readCv('convState.ts'), /resolveTopicRunning\(/u);
  assert.match(readCv('TopicPage.tsx'), /resolveTopicHeadTone\(/u);
});

test('补充发件（say / steer）按 op_id 精确对账：跨机大钟差、正文被改写、连发同文案不误吞，旧后端回退兼容', () => {
  const t0 = 1_765_001_000_000;
  const baseTurns = [
    { key: 't4:1', seq: 1, role: 'owner', status: 'done', body: '主任务', started_at: Math.floor(t0 / 1000) - 60 },
    { key: 't4:2', seq: 2, role: 'agent', status: 'running', job_id: '70', body: '运行中', started_at: Math.floor(t0 / 1000) - 55 },
  ];
  const p1 = { id: 'op-steer-1', text: '继续查一下日志', baseSeq: 2, at: t0 };
  const p2 = { id: 'op-steer-2', text: '继续查一下日志', baseSeq: 2, at: t0 + 1000 };

  // 第 0 帧：用户连续发了两条相同文案的补充
  const f0 = inspectFrame({ turns: baseTurns, pending: [p1, p2], queuedJobs: [], queueBubbleOn: true }, '继续查一下日志');
  assert.equal(f0.count, 2, '未回显前两条乐观气泡各自独立呈现');

  // 第 1 帧：第 1 条带 source_op='op-steer-1' 回显（且有 15 分钟极端钟差 + 正文被后端附带说明），必须只认领 p1，绝不误吞 p2
  const turns1 = [
    baseTurns[0],
    {
      key: 't4:2-s1',
      seq: 2,
      role: 'owner',
      status: 'done',
      body: '继续查一下日志\n\n（附：已附带上下文）',
      started_at: Math.floor((t0 - 15 * 60_000) / 1000),
      source_op: 'op-steer-1',
      message_id: 'web-op-steer-1',
    },
    { ...baseTurns[1], seq: 3 },
  ];
  const f1 = inspectFrame({ turns: turns1, pending: [p1, p2], queuedJobs: [], queueBubbleOn: true }, (s) => s.startsWith('继续查一下日志'));
  assert.equal(f1.count, 2, 'p1 由 turns 接管，p2 留在 pending，总数仍严格为 2，不双显也不闪消失');
  assert.deepEqual(f1.matched.map((x) => `${x.slot}:${x.key}`), ['turns:t4:2-s1', 'pending:op-steer-2']);

  // 第 2 帧：第 2 条只通过 message_id='web-op-steer-2'（走 snapshot 白名单透传）回显，同样精确对账
  const turns2 = [
    ...turns1.slice(0, 2),
    {
      key: 't4:3-s2',
      seq: 3,
      role: 'owner',
      status: 'done',
      body: '继续查一下日志',
      started_at: Math.floor((t0 - 15 * 60_000) / 1000),
      message_id: 'web-op-steer-2',
    },
    { ...baseTurns[1], seq: 4 },
  ];
  const f2 = inspectFrame({ turns: turns2, pending: [p1, p2], queuedJobs: [], queueBubbleOn: true }, (s) => s.startsWith('继续查一下日志'));
  assert.equal(f2.count, 2, '两条均由 turns 接管，同帧零双气泡');
  assert.deepEqual(f2.matched.map((x) => x.slot), ['turns', 'turns']);

  // 兼容旧后端（无 source_op / message_id）仍可按正文 + seq + 钟差回退认领，但带有其他 source_op 的轮次绝不误领
  const pOld = { id: 'op-old', text: '旧后端消息', baseSeq: 2, at: t0 };
  const otherOpTurn = { key: 't4:9', seq: 9, role: 'owner', status: 'done', body: '旧后端消息', started_at: Math.floor(t0 / 1000) + 1, source_op: 'op-someone-else' };
  assert.equal(PO.findEchoedTurn(pOld, [otherOpTurn], false), undefined, '带有不同 source_op 的轮次不得误认领');
  const legacyTurn = { key: 't4:10', seq: 10, role: 'owner', status: 'done', body: '旧后端消息', started_at: Math.floor(t0 / 1000) + 2 };
  assert.equal(PO.findEchoedTurn(pOld, [legacyTurn], false), legacyTurn, '无 source_op 的旧轮次平滑退回正文匹配');
});

test('统一 pendingOps 薄层：停止 / 答题 / 不管了 / 改排队 / 撤排队超时展示“等 Covey 确认”不回滚，收敛后干净回收且兼容 topicSelectors', () => {
  let clock = 1_765_002_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const baseTopic = (key, extra = {}) => ({
    key,
    title: `话题 ${key}`,
    updated_at: Math.floor(clock / 1000),
    state: '在做',
    tone: 'running',
    kind: 'topic',
    unseen: false,
    board: 'stopped',
    round: 3,
    latest_job_id: '88',
    view: {
      tone: 'running',
      group: 'running',
      unseen: false,
      board: 'stopped',
    },
    ...extra,
  });

  // 1) 停止 → 超时（awaiting_confirm，不回滚）→ 服务端轮次结束干净回收
  const stopReq = { op_id: 'op-stop-1', kind: 'stop', topic_key: 't-stop', payload: { target_job_id: '88' } };
  store.upsert({
    opId: stopReq.op_id,
    kind: 'stop',
    outboxKind: 'stop',
    topicKey: 't-stop',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: PO.buildIntentFromOutbox(stopReq, { nowMs: clock }),
  });
  store.patch('op-stop-1', { phase: 'awaiting_confirm' });
  const stopSnap = {
    synced_at: 's',
    butler_key: null,
    projects: [],
    topics: [baseTopic('t-stop')],
    questions: [],
  };
  const stopOverlaid = PO.overlaySnapshot(stopSnap, store.snapshotOps(), clock + 65_000);
  assert.equal(stopOverlaid.topics[0].progress?.stopping, true, '停止超时后仍维持 stopping 叠加不回滚');
  assert.equal(
    Q.computeStoppingState({
      running: true,
      liveJob: '88',
      outbox: [],
      turnStopping: false,
      topicStopping: false,
      stopOp: { id: 'op-stop-1', posted: true, job: '88' },
      stopPhase: 'awaiting_confirm',
      stopAt: clock,
      nowMs: clock + 65_000,
    }),
    true,
    'awaiting_confirm 期间停止按钮保持锁定显示等 Covey 确认',
  );
  const stopTurnsEnded = {
    topic: { ...baseTopic('t-stop', { state: '已停止', tone: 'cancelled' }), workspace: '', project_title: null },
    turns: [{ key: 't-stop:1', seq: 1, role: 'agent', status: 'failed', job_id: '88', body: '已停' }],
    question: null,
    outbox: [],
  };
  const recStop = store.reconcileTurns('t-stop', stopTurnsEnded, clock + 70_000);
  assert.deepEqual(recStop.removed, ['op-stop-1'], '服务端停止落地后干净回收');
  assert.equal(store.activeStopOf('t-stop'), undefined);

  // 2) 答题（answer）→ 视图与 topicSelectors 同步离开“等你”→ 超时不回滚 → 收敛后回收 / 失败立即恢复
  const qView = { token: 'tk-1', topic_key: 't-ask', state: 'open', questions: [] };
  const askSnap = {
    synced_at: 's',
    butler_key: null,
    projects: [],
    topics: [baseTopic('t-ask', {
      state: '等你',
      tone: 'waiting',
      view: { tone: 'waiting', group: 'waiting', unseen: false, board: 'waiting' },
    })],
    questions: [qView],
  };
  const ansReq = { op_id: 'op-ans-1', kind: 'answer', topic_key: 't-ask', payload: { token: 'tk-1', answers: { q1: 'A' } } };
  store.upsert({
    opId: ansReq.op_id,
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-ask',
    phase: 'awaiting_confirm',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: PO.buildIntentFromOutbox(ansReq, { nowMs: clock }),
  });
  const askOverlaid = PO.overlaySnapshot(askSnap, store.snapshotOps(), clock + 65_000);
  assert.equal(askOverlaid.questions.length, 0, '答题后待答问题从快照立即收起');
  const openQs = TS.openQuestionKeys(askOverlaid);
  const askView = TS.selectTopicView(askOverlaid.topics[0], { qKeys: openQs, live: true });
  assert.equal(askView.tone, 'running', 'topicSelectors 读取叠加后快照立刻切为 running');
  assert.equal(askView.waiting, false);
  store.reconcileSnapshot({
    ...askSnap,
    topics: [baseTopic('t-ask', { state: '在做', tone: 'running', view: { tone: 'running', group: 'running', unseen: false, board: '' } })],
    questions: [],
  }, clock + 70_000);
  assert.equal(store.get('op-ans-1'), undefined, '服务端确认答题后干净回收');

  // 3) 不管了（dismiss）→ 超时保持 board='' 不闪回看板 → 收敛回收；失败才恢复
  const disSnap = {
    synced_at: 's',
    butler_key: null,
    projects: [],
    topics: [baseTopic('t-dis', {
      state: '停住了',
      tone: 'stopped',
      board: 'stopped',
      view: { tone: 'stopped', group: 'stopped', unseen: false, board: 'stopped' },
    })],
    questions: [],
  };
  store.upsert({
    opId: 'op-dis-1',
    kind: 'dismiss',
    outboxKind: 'dismiss',
    topicKey: 't-dis',
    phase: 'awaiting_confirm',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: { type: 'dismiss' },
  });
  const disOverlaid = PO.overlaySnapshot(disSnap, store.snapshotOps(), clock + 65_000);
  assert.equal(disOverlaid.topics[0].board, '', '不管了超时仍保持移除看板状态');
  const disView = TS.selectTopicView(disOverlaid.topics[0], { live: true });
  assert.equal(disView.pressing, false);
  assert.equal(disView.stopped, false);
  // 滞后快照仍带旧 board='stopped'，不会回收也不会闪回
  assert.deepEqual(store.reconcileSnapshot(disSnap, clock + 66_000), []);
  // 服务端明确拒绝（failed）才撤销叠加
  store.patch('op-dis-1', { phase: 'failed', message: '看板已关闭', settled: true });
  assert.equal(PO.overlaySnapshot(disSnap, store.snapshotOps(), clock + 67_000).topics[0].board, 'stopped');

  // 4) 改排队（queue_edit）与撤排队（queue_drop）→ 同时叠加 snapshot 与 turns → 超时不闪回 → 收敛回收
  const qJobs = [
    { job_id: '201', message_id: 'web-q1', text: '旧排队文案', created_at: 100 },
    { job_id: '202', message_id: 'web-q2', text: '要撤回的消息', created_at: 101 },
  ];
  const qTurns = {
    topic: { ...baseTopic('t-q', { queued_jobs: qJobs, queued_total: 2 }), workspace: '', project_title: null },
    turns: [{ key: 't-q:1', seq: 1, role: 'agent', status: 'running', job_id: '200', body: '跑着' }],
    question: null,
    outbox: [],
  };
  const editReq = { op_id: 'op-qe-1', kind: 'queue_edit', topic_key: 't-q', payload: { job_id: '201', text: '新排队文案' } };
  const dropReq = { op_id: 'op-qd-1', kind: 'stop', topic_key: 't-q', payload: { job_id: '202' } };
  store.upsert({
    opId: 'op-qe-1',
    kind: 'queue_edit',
    outboxKind: 'queue_edit',
    topicKey: 't-q',
    phase: 'awaiting_confirm',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: PO.buildIntentFromOutbox(editReq, { nowMs: clock }),
  });
  store.upsert({
    opId: 'op-qd-1',
    kind: 'queue_drop',
    outboxKind: 'stop',
    topicKey: 't-q',
    phase: 'awaiting_confirm',
    message: '',
    createdAt: clock + 1,
    updatedAt: clock + 1,
    settled: false,
    intent: PO.buildIntentFromOutbox(dropReq, { nowMs: clock + 1 }),
  });
  const qOverlaid = PO.overlayTurns(qTurns, store.topicOverlayOps('t-q'), clock + 65_000);
  assert.deepEqual(qOverlaid.topic.queued_jobs.map((j) => `${j.job_id}:${j.text}`), ['201:新排队文案']);
  assert.equal(qOverlaid.topic.queued_total, 1);
  // 服务端收敛后干净回收
  const qConverged = {
    ...qTurns,
    topic: { ...qTurns.topic, queued_jobs: [{ job_id: '201', message_id: 'web-q1', text: '新排队文案', created_at: 100 }], queued_total: 1 },
  };
  assert.deepEqual(store.reconcileTurns('t-q', qConverged, clock + 70_000).removed.sort(), ['op-qd-1', 'op-qe-1']);
});

test('收拢 6 类元数据意图（seen / pin / rename / move / project_rename / project_avatar）与连续反悔防复活', () => {
  let clock = 1_765_003_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const snap = {
    synced_at: 's',
    butler_key: null,
    projects: [{ key: 'p1', title: '原专项', status: '在做', avatar: 'sea-octopus' }],
    topics: [{
      key: 't1',
      title: '原话题',
      updated_at: Math.floor(clock / 1000),
      state: '做完',
      tone: 'result',
      kind: 'topic',
      unseen: true,
      round: 4,
      latest_job_id: '90',
      project_key: null,
      view: { tone: 'result', group: 'done', unseen: true, board: '' },
    }],
    questions: [],
  };
  const ops = [
    { op_id: 'op-seen', kind: 'seen', topic_key: 't1', payload: {} },
    { op_id: 'op-pin1', kind: 'topic_pin', topic_key: 't1', payload: { pinned: true, at: 12345 } },
    { op_id: 'op-ren', kind: 'topic_rename', topic_key: 't1', payload: { title: '新话题名' } },
    { op_id: 'op-mov', kind: 'topic_move', topic_key: 't1', payload: { project_key: 'p1' } },
    { op_id: 'op-pren', kind: 'project_rename', project_key: 'p1', payload: { title: '新专项名' } },
    { op_id: 'op-pav', kind: 'project_avatar', project_key: 'p1', payload: { avatar: 'meme-chill-guy' } },
  ];
  for (const req of ops) {
    clock += 10;
    const intent = PO.buildIntentFromOutbox(req, { topic: snap.topics[0], nowMs: clock });
    store.upsert({
      opId: req.op_id,
      kind: intent.type,
      outboxKind: req.kind,
      ...(req.topic_key ? { topicKey: req.topic_key } : {}),
      ...(req.project_key ? { projectKey: req.project_key } : {}),
      phase: 'waiting',
      message: '',
      createdAt: clock,
      updatedAt: clock,
      settled: false,
      intent,
    });
  }
  const out = PO.overlaySnapshot(snap, store.snapshotOps(), clock + 100);
  assert.equal(out.topics[0].unseen, false);
  assert.equal(TS.selectTopicView(out.topics[0], { live: true }).unreadResult, false);
  assert.equal(out.topics[0].pinned_at, 12345);
  assert.equal(out.topics[0].title, '新话题名');
  assert.equal(out.topics[0].project_key, 'p1');
  assert.equal(out.projects[0].title, '新专项名');
  assert.equal(out.projects[0].avatar, 'meme-chill-guy');

  // 连续反悔取消置顶：后发 unpin 覆盖先发 pin，旧快照（未置顶）到达也不提前清除 waiting 中的 unpin，避免 op-pin1 复活
  clock += 10;
  store.upsert({
    opId: 'op-pin2',
    kind: 'topic_pin',
    outboxKind: 'topic_pin',
    topicKey: 't1',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: { type: 'topic_pin', pinned: false, at: clock / 1000 },
  });
  assert.equal(store.get('op-pin1'), undefined, '同槽位旧置顶意图已被新意图替代');
  assert.equal(PO.overlaySnapshot(snap, store.snapshotOps(), clock + 50).topics[0].pinned_at, undefined);
  store.reconcileSnapshot(snap, clock + 60);
  assert.ok(store.get('op-pin2'), '被覆写的 waiting 意图不被旧快照提前清掉');
  store.patch('op-pin2', { phase: 'done', doneAt: clock + 100 });
  store.reconcileSnapshot(snap, clock + 110);
  assert.equal(store.get('op-pin2'), undefined, '收到 done 后与服务端一致立即回收');
});

test('IndexedDB 持久化（S2 刷新不丢）：落盘剔除 blob:、刷新恢复逐帧单气泡、回执收敛清盘、多账号隔离、过期清理与配额降级', async () => {
  let clock = 1_765_004_000_000;
  let quotaBroken = false;
  const mem = memoryStorage({ failSet: () => quotaBroken, failGet: () => quotaBroken });

  // 会话 1：发普通消息（带本地图 blob:）+ 排队消息 + 停止操作，落盘后模拟浏览器刷新
  const s1 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock });
  await s1.setScope('https://covey.local', 'alice');
  s1.upsert({
    opId: 'op-refresh-say',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-ref',
    viewKey: 't-ref',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: {
      type: 'say',
      text: '刷新前发出去的补充说明',
      baseSeq: 2,
      files: [{ name: 'shot.png', mime: 'image/png', src: 'blob:ephemeral-url', w: 640, h: 480 }],
    },
  });
  s1.upsert({
    opId: 'op-refresh-q',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-ref',
    viewKey: 't-ref',
    phase: 'awaiting_confirm',
    message: '',
    createdAt: clock + 50,
    updatedAt: clock + 50,
    settled: false,
    intent: { type: 'say', text: '刷新前排队的下一轮', baseSeq: 2, delivery: 'queue' },
  });
  s1.upsert({
    opId: 'op-refresh-dis',
    kind: 'dismiss',
    outboxKind: 'dismiss',
    topicKey: 't-other',
    phase: 'awaiting_confirm',
    message: '',
    createdAt: clock + 80,
    updatedAt: clock + 80,
    settled: false,
    intent: { type: 'dismiss' },
  });
  assert.equal(await s1.flush(), true);
  assert.equal(mem.map.size, 1);
  // 校验落盘数据已剔除仅本次会话有效的 blob: src
  const storedRaw = [...mem.map.values()][0];
  const storedSay = storedRaw.ops.find((o) => o.opId === 'op-refresh-say');
  assert.equal(storedSay.intent.files[0].name, 'shot.png');
  assert.equal(storedSay.intent.files[0].src, undefined, 'blob: 地址不得落盘');

  // 会话 2（模拟刷新）：新建全新 store 实例，按同一 site + who 恢复
  const s2 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 3000 });
  const restored = await s2.prime('https://covey.local', 'alice', 50);
  assert.equal(restored, 3, '刷新后 3 条未确认操作全部恢复');
  const pendingAfterReload = s2.pendingSayOf('t-ref');
  assert.equal(pendingAfterReload.length, 2);
  assert.equal(pendingAfterReload[1].awaitingConfirm, true);
  assert.equal(W.bubbleWords(pendingAfterReload[1]).text, W.AWAITING_CONFIRM_WORD);

  // 刷新后第 0 帧：服务端尚未推回 -> 各自只渲染 1 个气泡
  const runTurns = [
    { key: 't-ref:1', seq: 1, role: 'owner', status: 'done', body: '旧问题', started_at: Math.floor(clock / 1000) - 20 },
    { key: 't-ref:2', seq: 2, role: 'agent', status: 'running', job_id: '99', body: '在做', started_at: Math.floor(clock / 1000) - 10 },
  ];
  const fReload0 = inspectFrame({ turns: runTurns, pending: pendingAfterReload, queuedJobs: [], queueBubbleOn: true }, '刷新前发出去的补充说明');
  const fReloadQ0 = inspectFrame({ turns: runTurns, pending: pendingAfterReload, queuedJobs: [], queueBubbleOn: true }, '刷新前排队的下一轮');
  assert.equal(fReload0.count, 1);
  assert.equal(fReload0.matched[0].slot, 'pending');
  assert.equal(fReloadQ0.count, 1);
  assert.equal(fReloadQ0.matched[0].slot, 'queued:pending');

  // 刷新后第 1 帧：服务端带 source_op 回显 + queued_jobs 带 web-op-refresh-q -> 同帧零双显且自动回收清空
  const serverTurns = {
    topic: {
      key: 't-ref',
      title: '刷新测试',
      updated_at: Math.floor(clock / 1000) + 5,
      state: '在做',
      tone: 'running',
      kind: 'topic',
      unseen: false,
      workspace: '',
      project_title: null,
      queued_jobs: [{ job_id: '301', message_id: 'web-op-refresh-q', text: '刷新前排队的下一轮', created_at: Math.floor(clock / 1000) }],
    },
    turns: [
      runTurns[0],
      { key: 't-ref:2-s', seq: 2, role: 'owner', status: 'done', body: '刷新前发出去的补充说明\n\n附件：shot.png', started_at: Math.floor(clock / 1000) + 1, source_op: 'op-refresh-say' },
      { ...runTurns[1], seq: 3 },
    ],
    question: null,
    outbox: [],
  };
  const fReload1 = inspectFrame({
    turns: serverTurns.turns,
    pending: pendingAfterReload,
    queuedJobs: serverTurns.topic.queued_jobs,
    queueBubbleOn: true,
  }, (s) => s.startsWith('刷新前发出去的补充说明'));
  const fReloadQ1 = inspectFrame({
    turns: serverTurns.turns,
    pending: pendingAfterReload,
    queuedJobs: serverTurns.topic.queued_jobs,
    queueBubbleOn: true,
  }, '刷新前排队的下一轮');
  assert.equal(fReload1.count, 1, '刷新恢复后的补充回显瞬间仅 1 个气泡');
  assert.equal(fReload1.matched[0].slot, 'turns');
  assert.equal(fReloadQ1.count, 1, '刷新恢复后的排队确认瞬间仅 1 个气泡');
  assert.equal(fReloadQ1.matched[0].slot, 'queued:job');

  const rec = s2.reconcileTurns('t-ref', serverTurns, clock + 5000);
  assert.deepEqual(rec.removed.sort(), ['op-refresh-q', 'op-refresh-say']);
  s2.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [{ key: 't-other', title: 'o', updated_at: 1, state: '已停止', kind: 'topic', unseen: false, board: '' }], questions: [] }, clock + 5000);
  await s2.flush();
  assert.equal(mem.map.size, 0, '全部操作收敛后自动清理 IndexedDB 记录');

  // 多账号隔离：bob 登录后不读取 alice 的条目，并自动清理他账号残留键
  s1.upsert({
    opId: 'op-alice-only',
    kind: 'dismiss',
    outboxKind: 'dismiss',
    topicKey: 't-a',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: { type: 'dismiss' },
  });
  await s1.flush();
  const sBob = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 1000 });
  assert.equal(await sBob.prime('https://covey.local', 'bob', 50), 0, '不同账号隔离，不读取他人待确认操作');
  await sBob.setScope('https://covey.local', 'bob');
  assert.equal(mem.map.size, 0, '切换账号作用域后自动清理他账号旧记录');

  // 超过 TTL（24h）自动丢弃
  await s1.flush();
  const sExpired = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + PO.PENDING_OP_TTL_MS + 1000 });
  assert.equal(await sExpired.prime('https://covey.local', 'alice', 50), 0, '超时过期条目自动丢弃');

  // 无痕模式 / 配额受限平滑退回内存，不抛异常且核心叠加照常工作
  quotaBroken = true;
  const sFallback = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock });
  await sFallback.setScope('https://covey.local', 'alice');
  sFallback.upsert({
    opId: 'op-mem-only',
    kind: 'dismiss',
    outboxKind: 'dismiss',
    topicKey: 't-mem',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: { type: 'dismiss' },
  });
  assert.equal(await sFallback.flush(), false);
  assert.equal(sFallback.isMemoryFallback(), true, '存储配额/隐私受限时平滑标记退回内存');
  assert.equal(sFallback.get('op-mem-only')?.kind, 'dismiss', '退回内存后意图仍照常生效');
});

test('源码收拢守卫：6 张零散旧意图表已彻底拆除，前后端接线完整', () => {
  assert.doesNotMatch(readCv('PinBits.tsx'), /let intents\b|usePinIntents\b/u);
  assert.doesNotMatch(readCv('TitleEdit.tsx'), /let (renames|projRenames|topicMoves|projAvatars)\b|useRenameIntents|useProjectRenameIntents|useTopicMoveIntents|useProjectAvatarIntents/u);
  assert.doesNotMatch(readSrc('lib/conv-store.ts'), /const seenIntents|const pending = new Map|useSeenIntents/u);
  assert.doesNotMatch(readCv('Sidebar.tsx'), /withSideIntents|usePinIntents|useRenameIntents|useSeenIntents/u);
  assert.match(readSrc('hooks/use-snapshot.ts'), /overlaySnapshot\(res\.data, snapOps\)/u);
  assert.match(readSrc('hooks/use-turns.ts'), /overlayTurns\(q\.data, topicOps\)/u);
  assert.match(readSrc('hooks/use-turns.ts'), /pendingOps\.reconcileTurns\(key, merged\)/u);
  assert.match(readSrc('hooks/use-turns.ts'), /pendingOps\.reconcileRoom\(mergedFull, roomViewKeys\(/u);
  assert.match(readSrc('hooks/use-turns.ts'), /pendingOps\.reconcileRoom\(merged, roomViewKeys\(/u);
  assert.match(readSrc('hooks/use-snapshot-cache.ts'), /pendingOps\.setScope\(/u);
  assert.match(readSrc('hooks/use-snapshot-cache.ts'), /resumePendingOps\(qc\)/u);
  assert.match(readSrc('hooks/use-snapshot-cache.ts'), /recheckAwaitingOps\(qc\)/u);
});

test('发送失败的 unsent 发件纳入持久化、多标签页读改写合并互不抹除、大厅对账按 viewKeys 防同名文字误收', async () => {
  let clock = 1_760_000_000_000;
  const mem = memoryStorage();

  // 1. POST 失败（unsent）的 say 气泡必须持久化到 IndexedDB，刷新后仍可看到失败气泡并手动重发/删掉
  const s1 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock });
  await s1.setScope('https://covey.local', 'alice');
  s1.upsert({
    opId: 'op-unsent-say',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-net',
    viewKey: 't-net',
    phase: 'unsent',
    message: '',
    error: '网络不通',
    createdAt: clock,
    updatedAt: clock,
    settled: true,
    intent: { type: 'say', text: '断网前辛辛苦苦打的长消息', baseSeq: 5, targetTopicKey: 't-net' },
  });
  await s1.flush();
  assert.equal(mem.map.size, 1, 'unsent say 必须落盘');

  const sReload = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 2000 });
  assert.equal(await sReload.prime('https://covey.local', 'alice', 50), 1, '刷新后应恢复 unsent 发件');
  const restoredSay = sReload.pendingSayOf('t-net');
  assert.equal(restoredSay.length, 1);
  assert.equal(restoredSay[0].phase, 'failed');
  assert.equal(restoredSay[0].text, '断网前辛辛苦苦打的长消息');
  assert.equal(restoredSay[0].error, '网络不通');
  assert.equal(sReload.unconfirmedDurable().length, 0, 'unsent 不应进入重查 /outbox 的未确认清单');

  // 2. 多标签页并发写入与清盘：Tab B 写入或收敛清空自身时，不得覆盖或删除 Tab A 尚未确认的发件
  const tabA = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 3000 });
  const tabB = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 3100 });
  await tabA.setScope('https://covey.local', 'alice');
  await tabB.setScope('https://covey.local', 'alice');
  tabA.upsert({
    opId: 'op-tab-a',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-a',
    viewKey: 't-a',
    phase: 'waiting',
    message: '',
    createdAt: clock + 3000,
    updatedAt: clock + 3000,
    settled: false,
    intent: { type: 'say', text: '来自标签页 A', baseSeq: 1, targetTopicKey: 't-a' },
  });
  await tabA.flush();

  tabB.upsert({
    opId: 'op-tab-b',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-b',
    viewKey: 't-b',
    phase: 'waiting',
    message: '',
    createdAt: clock + 3100,
    updatedAt: clock + 3100,
    settled: false,
    intent: { type: 'say', text: '来自标签页 B', baseSeq: 1, targetTopicKey: 't-b' },
  });
  await tabB.flush();

  const mergedAfterTwoTabs = [...mem.map.values()][0];
  assert.deepEqual(
    mergedAfterTwoTabs.ops.map((o) => o.opId).sort(),
    ['op-tab-a', 'op-tab-b', 'op-unsent-say'],
    '两个标签页先后 flush 后应保留全部未确认条目',
  );

  // Tab B 自身操作收敛删除并 flush，只移除 op-tab-b，绝不删掉 Tab A 的 op-tab-a，且后续不再复活 op-tab-b
  tabB.remove('op-tab-b');
  tabB.remove('op-unsent-say');
  await tabB.flush();
  const afterTabBClear = [...mem.map.values()][0];
  assert.deepEqual(
    afterTabBClear.ops.map((o) => o.opId),
    ['op-tab-a'],
    'Tab B 清空自身后仍保留 Tab A 的未确认发件',
  );

  // Tab A 最后一条收敛后，双方全清则删除 IndexedDB key
  tabA.remove('op-tab-a');
  tabA.remove('op-unsent-say');
  await tabA.flush();
  assert.equal(mem.map.size, 0, '所有标签页条目全部收敛后应删掉 IndexedDB 键');

  // 3. 大厅对账传入 viewKeys（含空数组）：同名文字绝不误收独立话题页的气泡
  const sRoom = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 4000 });
  sRoom.upsert({
    opId: 'op-topic-same-text',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-normal',
    viewKey: 't-normal',
    phase: 'waiting',
    message: '',
    createdAt: clock + 4000,
    updatedAt: clock + 4000,
    settled: false,
    intent: { type: 'say', text: '收到', baseSeq: 1, targetTopicKey: 't-normal' },
  });
  sRoom.upsert({
    opId: 'op-hall-same-text',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-butler',
    viewKey: 't-butler',
    phase: 'waiting',
    message: '',
    createdAt: clock + 4000,
    updatedAt: clock + 4000,
    settled: false,
    intent: { type: 'say', text: '收到', baseSeq: 1, targetTopicKey: 't-butler', room: true },
  });
  const roomPayload = {
    butler_key: 't-butler',
    turns: [{ key: 't-butler:2', topic_key: 't-butler', seq: 2, role: 'owner', status: 'done', body: '收到', started_at: Math.floor((clock + 4000) / 1000) }],
    outbox: [],
  };
  assert.deepEqual(sRoom.reconcileRoom(roomPayload, [], clock + 4500).removed, [], '空 viewKeys 不得退化为扫描全部话题');
  assert.deepEqual(
    sRoom.reconcileRoom(roomPayload, ['t-butler'], clock + 4500).removed,
    ['op-hall-same-text'],
    '大厅对账只收敛归属大厅的发件，绝不误收独立话题页的同名气泡',
  );
  assert.equal(sRoom.pendingSayOf('t-normal').length, 1, '独立话题页的同名发件气泡必须完好保留');
});

/* ---------- 发件被拒（回执 failed）：失败气泡留在原位、写全原因、刷新切页不丢、不被历史残留行盖成已发送 ---------- */

const failedSayOp = (clock, over = {}) => ({
  opId: 'op-rejected',
  kind: 'say',
  outboxKind: 'say',
  topicKey: 't-lead',
  viewKey: 'room-lead',
  phase: 'waiting',
  message: '',
  createdAt: clock,
  updatedAt: clock,
  settled: false,
  intent: { type: 'say', text: '我看插件市场有一些旧插件显示过渡，后面你这里会迁移吧', baseSeq: 3, targetTopicKey: 't-lead', room: true },
  ...over,
});
const REJECT_MSG = '任务未提交：模型配置无法确认。此模型不支持所选推理档位（可选：low、medium、high）';

test('被拒的发言随 IndexedDB 保留：回执 failed 后刷新页面，红态气泡和完整原因都还在', async () => {
  const clock = 1_765_100_000_000;
  const mem = memoryStorage();
  const s1 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock });
  await s1.setScope('https://covey.local', 'alice');
  s1.upsert(failedSayOp(clock));
  await s1.flush();
  s1.reconcileRoom({ turns: [], outbox: [{ seq: 9, op_id: 'op-rejected', kind: 'say', topic_key: 't-lead', project_key: null, payload: { text: 'x' }, state: 'failed', message: REJECT_MSG, created_at: new Date(clock).toISOString() }] }, ['room-lead'], clock + 1500);
  assert.equal(s1.get('op-rejected')?.phase, 'failed');
  assert.equal(PO.isDurableOp(s1.get('op-rejected')), true, '被拒的发言气泡要跨刷新保留');
  await s1.flush();

  const s2 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 60_000 });
  assert.equal(await s2.prime('https://covey.local', 'alice', 0), 1, '刷新后从 IndexedDB 读回那条失败发言');
  const back = s2.pendingSayOf('room-lead');
  assert.equal(back.length, 1);
  assert.equal(back[0].phase, 'failed');
  assert.equal(back[0].rejected, true, '能分清是 Covey 拒收，不是网络没发出去');
  assert.equal(back[0].error, REJECT_MSG, '原因原样保留，不截断模型和档位提示');
});

test('被拒的发言不被快照、轮次对账或历史残留行收掉，也不被淘汰', () => {
  const clock = 1_765_100_100_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  store.upsert(failedSayOp(clock, { phase: 'failed', message: REJECT_MSG, error: REJECT_MSG, settled: true }));
  // 旧 Covey 先把这句写进了历史（带 source_op），回执才说拒收
  const residual = { key: 't-lead:4', topic_key: 't-lead', seq: 4, role: 'owner', status: 'done', body: '我看插件市场有一些旧插件显示过渡，后面你这里会迁移吧', source_op: 'op-rejected', started_at: Math.floor(clock / 1000) };
  const failedRow = { seq: 9, op_id: 'op-rejected', kind: 'say', topic_key: 't-lead', project_key: null, payload: {}, state: 'failed', message: REJECT_MSG, created_at: new Date(clock).toISOString() };
  assert.deepEqual(store.reconcileRoom({ turns: [residual], outbox: [failedRow] }, ['room-lead'], clock + 30_000).removed, []);
  assert.deepEqual(store.reconcileTurns('t-lead', { topic: { key: 't-lead', state: '空闲' }, turns: [residual], outbox: [failedRow] }, clock + 30_000).removed, []);
  assert.deepEqual(store.reconcileSnapshot({ topics: [], projects: [], questions: [] }, clock + 30_000), []);
  for (let i = 0; i < 140; i += 1) {
    store.upsert({ opId: `op-done-${i}`, kind: 'other', outboxKind: 'tidy', phase: 'done', message: '', createdAt: clock + i, updatedAt: clock + i, settled: true, intent: { type: 'other', kind: 'tidy' } });
  }
  assert.ok(store.get('op-rejected'), '内存条目再多也不淘汰还没处理的失败气泡');

  const p = store.pendingSayOf('room-lead')[0];
  assert.equal(Q.isPendingHandedOff(p, [residual], [], true), false, '残留行不算承接');
  assert.equal(Q.isPendingInQueueBubbles({ ...p, delivery: 'queue' }, true), false, '失败的排队发言回到失败气泡，不留在排队区');
  assert.deepEqual(Q.visiblePendingItems([p], { turns: [], queueBubbleOn: false, room: true }).map((x) => x.id), ['op-rejected'], '没有残留行时留在刚发出的位置');
  assert.deepEqual(Q.visiblePendingItems([p], { turns: [residual], queueBubbleOn: false, room: true }), [], '有残留行时改在那一行原位画，不重复画');
});

test('删掉被拒的发言：不再画气泡，留一个记号把残留行一起藏住，刷新后也不冒出来', async () => {
  const clock = 1_765_100_200_000;
  const mem = memoryStorage();
  const s1 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock });
  await s1.setScope('https://covey.local', 'bob');
  s1.upsert(failedSayOp(clock, { phase: 'failed', message: REJECT_MSG, error: REJECT_MSG, settled: true }));
  assert.equal(s1.failedSays().length, 1);
  const before = s1.failedSays();
  s1.upsert({ opId: 'op-other', kind: 'other', outboxKind: 'tidy', phase: 'waiting', message: '', createdAt: clock, updatedAt: clock, settled: false, intent: { type: 'other', kind: 'tidy' } });
  assert.equal(s1.failedSays(), before, '失败列表没变时引用不变，发别的操作不让整段对话重画');
  s1.patch('op-rejected', { dismissed: true });
  assert.deepEqual(s1.pendingSayOf('room-lead'), [], '删掉后不再画气泡');
  assert.equal(s1.failedSays()[0].dismissed, true, '记号还在，残留行照样藏着');
  await s1.flush();
  const s2 = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 5_000 });
  await s2.prime('https://covey.local', 'bob', 0);
  assert.equal(s2.failedSays()[0]?.dismissed, true, '刷新后记号还在');
  assert.deepEqual(s2.pendingSayOf('room-lead'), []);
});

test('conv-store 的 removePending：被拒的发言留删掉记号，没发到网页服务的直接收掉；只在发件箱认出的补记号', async () => {
  const CS = await import('../client/src/lib/conv-store.ts');
  const clock = Date.now();
  PO.pendingOps.upsert(failedSayOp(clock, { opId: 'op-cs-rejected', phase: 'failed', message: REJECT_MSG, error: REJECT_MSG, settled: true }));
  PO.pendingOps.upsert(failedSayOp(clock, { opId: 'op-cs-unsent', phase: 'unsent', error: 'Network Error', settled: true }));
  PO.pendingOps.upsert({ opId: 'op-cs-answer', kind: 'answer', outboxKind: 'answer', topicKey: 't-lead', viewKey: 't-lead', phase: 'failed', message: '题已经答过了', error: '题已经答过了', createdAt: clock, updatedAt: clock, settled: true, intent: { type: 'answer', token: 'q1', act: 'answer', text: '选 A', answers: [{ question: 'Q', choice: 'A' }] } });
  CS.removePending('room-lead', ['op-cs-rejected', 'op-cs-unsent', 'op-cs-answer']);
  assert.equal(PO.pendingOps.get('op-cs-rejected')?.dismissed, true);
  assert.equal(PO.pendingOps.get('op-cs-unsent'), undefined);
  assert.equal(PO.pendingOps.get('op-cs-answer'), undefined, '答题气泡照旧直接删，题卡不再说没办成');
  CS.dismissFailedSay('room-lead', { id: 'op-cs-remote', kind: 'say', text: '别的设备发的', at: clock, baseSeq: 0, phase: 'failed', rejected: true, error: REJECT_MSG, targetTopicKey: 't-lead' });
  const tomb = PO.pendingOps.get('op-cs-remote');
  assert.equal(tomb?.dismissed, true);
  assert.equal(tomb?.phase, 'failed');
  assert.ok(PO.pendingOps.failedSays().some((p) => p.id === 'op-cs-remote' && p.dismissed));
  PO.pendingOps.clearMemory();
});

test('failedSay：发件箱被拒的行和本页失败气泡合成一张表，残留行按 op_id 认出、原因写全、模型档位报错给出修法', async () => {
  const FS = await import('../client/src/cv/failedSay.ts');
  const row = { seq: 12, op_id: 'op-remote', kind: 'say', topic_key: 't-lead', project_key: null, payload: { text: '同时插件市场也帮忙新建几个logo吧', room: true, target_room: 'lead:p1', to: ['t-lead'], reuse_images: ['ABC'] }, state: 'failed', message: REJECT_MSG, created_at: '2026-12-08T15:07:00.000Z' };
  const okRow = { ...row, op_id: 'op-ok', state: 'done' };
  const local = { id: 'op-local', kind: 'say', text: '继续', at: 1, baseSeq: 0, phase: 'failed', rejected: true, error: REJECT_MSG, targetTopicKey: 't-lead' };
  const unsent = { id: 'op-net', kind: 'say', text: '继续', at: 1, baseSeq: 0, phase: 'failed', error: 'timeout of 15000ms exceeded' };
  const idx = FS.failedSayIndex([row, okRow], [local, unsent]);
  assert.deepEqual([...idx.keys()].sort(), ['op-local', 'op-remote'], '请求报错的不进表：它可能其实到了，历史里那一行是真发出去的');
  assert.equal(idx.get('op-remote').reason, REJECT_MSG, '原因原样写全');
  assert.equal(FS.failReason(unsent), '网页服务没收到：timeout of 15000ms exceeded');
  const p = idx.get('op-remote').pending;
  assert.equal(p.text, '同时插件市场也帮忙新建几个logo吧');
  assert.equal(p.targetRoom, 'lead:p1');
  assert.deepEqual(p.reuseImages, ['abc']);
  const withFile = FS.pendingFromOutbox({ ...row, payload: { text: '', files: [{ id: 'f1', name: 'a.png', mime: 'image/png', size: 12 }, { name: '没 id 的丢掉' }] } });
  assert.deepEqual(withFile.files, [{ id: 'f1', name: 'a.png', mime: 'image/png', size: 12 }], '附件一起还原，重试时照原样带上');
  assert.equal(FS.failHead('话题现在排不上这一轮，话已记进历史但没有开始'), '没开始', '话已记进历史的不写未发送');
  assert.equal(FS.failHead(REJECT_MSG), '未发送');
  assert.equal(FS.failedSayIndex([okRow], []), FS.failedSayIndex([], []), '没有失败时复用同一个空表');

  const turns = [
    { key: 'a:1', role: 'owner', seq: 1, body: '旧的一句', source_op: 'op-ok' },
    { key: 'a:2', role: 'owner', seq: 2, body: '同时插件市场也帮忙新建几个logo吧', source_op: 'op-remote' },
    { key: 'a:3', role: 'agent', seq: 3, body: '在做' },
  ];
  assert.deepEqual([...FS.failedTurnsOf(turns, idx).keys()], ['a:2'], '历史残留行按 source_op 认出来，成功的那句不动');
  // 飞书或别的设备发的同一句话（没有 source_op）不算残留：不画成未发送，本页的失败气泡照样留在原处
  const sameText = [{ key: 'b:7', role: 'owner', seq: 7, body: '继续', started_at: 2 }];
  assert.equal(FS.failedTurnsOf(sameText, idx).size, 0);
  assert.deepEqual(Q.visiblePendingItems([local], { turns: sameText, queueBubbleOn: false }).map((x) => x.id), ['op-local']);

  assert.equal(FS.isConfigFailure(REJECT_MSG), true);
  assert.equal(FS.isConfigFailure('该 Claude 模型不支持此推理档位'), true);
  assert.equal(FS.isConfigFailure('Antigravity 的模型 gemini-4-neon 261118 (Flux) 不支持推理档位 xhigh（它可选：low、medium、high），请换模型或档位后再发'), true, '后端提交前校验的新说法');
  assert.equal(FS.isConfigFailure('任务未提交，模型配置有问题：DeepSeek Harness 启动检查超时'), true);
  assert.equal(FS.isConfigFailure('网页服务没收到：timeout of 15000ms exceeded'), false);
  const butler = FS.failFix(REJECT_MSG, 't-butler', { butlerKey: 't-butler', topic: { key: 't-butler', kind: 'butler' } });
  assert.deepEqual(butler, { kind: 'settings', label: '去设置 → 模型', to: '/settings/config' }, '管家页去设置 → 模型');
  const lead = FS.failFix(REJECT_MSG, 't-lead', { butlerKey: 't-butler', topic: { key: 't-lead', kind: 'lead', project_key: 'p1' } });
  assert.deepEqual(lead, { kind: 'switch', label: '换配置', topicKey: 't-lead', to: '/projects/p1/chat?switch=1' }, '负责人就地换配置');
  const topicFix = FS.failFix(REJECT_MSG, 't-9', { butlerKey: 't-butler', topic: { key: 't-9', kind: 'topic' } });
  assert.equal(topicFix?.to, '/topics/t-9?switch=1');
  assert.equal(FS.failFix('网页服务没收到：连不上网页服务', 't-9', { butlerKey: null, topic: { key: 't-9', kind: 'topic' } }), null, '和配置无关的报错不给换配置');
});

test('失败气泡的界面接线：四类对话共用一个未发送块，原因不进省略号时间行，样式都在 @layer 里', () => {
  const conv = readSrc('cv/Conversation.tsx');
  const bits = readSrc('cv/ConvBits.tsx');
  const turn = readSrc('cv/chatTurn.tsx');
  const fail = readSrc('cv/SayFail.tsx');
  assert.match(bits, /<SayFail[\s\S]*onDelete=\{onDelete\}/u, '待发气泡失败时画 SayFail');
  assert.doesNotMatch(bits, /opWords\('unsent'|um-fail-x/u, '不再把原因塞进时间行，也不再只给一个 ×');
  assert.match(turn, /fail\?: React\.ReactNode/u, '历史残留行原位画未发送');
  assert.match(conv, /failedTurnsOf\(turns, failIdx\)/u);
  assert.match(conv, /ownerFails=\{/u);
  assert.match(conv, /fail=\{ownerFailEls\.get\(o\.key\)\}/u);
  assert.match(conv, /fixFor=\{failFixOf\} onFix=\{runFailFix\}/u);
  for (const word of ['重试', '放回输入框', '删掉']) assert.ok(fail.includes(`>${word}<`), `失败块有「${word}」`);
  const css = readSrc('cv/conversation-c.css');
  const at = css.indexOf('.cv .feed .um > .um-fail');
  assert.ok(at > 0);
  const opened = css.lastIndexOf('@layer', at);
  assert.ok(opened >= 0 && css.slice(opened, at).split('{').length > css.slice(opened, at).split('}').length, '失败块样式在 @layer 里');
  assert.match(css, /\.um-fail-why \{[\s\S]*?white-space: normal;[\s\S]*?overflow-wrap: anywhere;/u, '长原因换行写全，不截断');
});

test('审查补漏：请求报错但其实到了的照旧认回显；删掉记号按删掉时刻保留 7 天、不被淘汰、多标签页不被覆盖', async () => {
  const clock = 1_765_100_300_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  store.upsert(failedSayOp(clock, { opId: 'op-net', phase: 'unsent', error: 'Network Error', settled: true }));
  const pNet = store.pendingSayOf('room-lead')[0];
  assert.equal(pNet.rejected, undefined);
  const echo = { key: 't-lead:9', role: 'owner', seq: 9, body: pNet.text, source_op: 'op-net', started_at: Math.floor(clock / 1000) };
  assert.equal(Q.isPendingHandedOff(pNet, [echo], [], true), true, '请求报错但回显回来了：算发出去了');
  assert.deepEqual(Q.visiblePendingItems([pNet], { turns: [echo], queueBubbleOn: false, room: true }), []);
  store.reconcileRoom({ turns: [], outbox: [{ seq: 1, op_id: 'op-net', kind: 'say', topic_key: 't-lead', project_key: null, payload: {}, state: 'done', message: '已开下一轮', created_at: new Date(clock).toISOString() }] }, ['room-lead'], clock + 1000);
  assert.equal(store.get('op-net')?.phase, 'done', '发件箱说办好了：不再画成没发出去');

  // 删掉记号：原句 3 天前发的、1 小时前删掉，刷新读回还在；普通未确认操作照旧 24 小时过期
  const old = clock - 3 * 24 * 3600_000;
  const env = { v: PO.PENDING_OPS_VERSION, site: 's', who: 'w', savedAt: clock, ops: [
    { ...failedSayOp(old, { opId: 'op-tomb', phase: 'failed', error: REJECT_MSG, settled: true, dismissed: true }), updatedAt: clock - 3600_000 },
    { ...failedSayOp(old, { opId: 'op-wait', phase: 'waiting' }), updatedAt: old },
  ] };
  assert.deepEqual(PO.parsePersistedOps(env, 's', 'w', clock).map((o) => o.opId), ['op-tomb']);
  assert.equal(PO.parsePersistedOps(env, 's', 'w', clock + 8 * 24 * 3600_000).length, 0, '7 天后记号也过期');

  // 内存条目再多也不淘汰删掉记号（一丢，残留行在这一页又冒出来）
  store.upsert(failedSayOp(clock, { opId: 'op-tomb2', phase: 'failed', error: REJECT_MSG, settled: true, dismissed: true }));
  for (let i = 0; i < 140; i += 1) {
    store.upsert({ opId: `op-x-${i}`, kind: 'other', outboxKind: 'tidy', phase: 'done', message: '', createdAt: clock + i, updatedAt: clock + i, settled: true, intent: { type: 'other', kind: 'tidy' } });
  }
  assert.equal(store.get('op-tomb2')?.dismissed, true);

  // 多标签页：B 晚一步把同一条重查成 failed（没删掉、更新时刻更晚），写回时不覆盖 A 的删掉
  const mem = memoryStorage();
  const tabA = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock });
  await tabA.setScope('https://covey.local', 'carol');
  tabA.upsert(failedSayOp(clock, { opId: 'op-mt', phase: 'failed', error: REJECT_MSG, settled: true }));
  tabA.patch('op-mt', { dismissed: true });
  await tabA.flush();
  const tabB = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 5000 });
  await tabB.setScope('https://covey.local', 'carol');
  tabB.upsert(failedSayOp(clock, { opId: 'op-mt', phase: 'failed', error: REJECT_MSG, settled: true, dismissed: false, updatedAt: clock + 5000 }));
  await tabB.flush();
  const tabC = PO.createPendingOpsStore({ storage: () => mem.storage, now: () => clock + 6000 });
  await tabC.prime('https://covey.local', 'carol', 0);
  assert.equal(tabC.get('op-mt')?.dismissed, true, '删掉记号粘住');

  // 回显比回执先到、本页那条已收掉：回执拒收时按发件请求补一条拒收的发言
  const sendOpSrc = readSrc('cv/sendOp.ts');
  assert.match(sendOpSrc, /if \(!latest && body\.kind === 'say'\) \{[\s\S]*?pendingOps\.upsert\(rejectedSayOf\(body, r\.message/u);
});

test('普通发话遇到慢同步：回执办好后按 doneAt 起算留 60 秒等你那一轮推回来，推回来立刻接棒，不在发出 20 秒时凭空消失', () => {
  const clock = 1_765_200_000_000;
  const text = '帮我把改动清单按模块再分一下';
  const sayOp = (opId, over = {}) => ({
    opId,
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-say',
    viewKey: 't-say',
    phase: 'waiting',
    message: '',
    createdAt: clock,
    updatedAt: clock,
    settled: false,
    intent: { type: 'say', text, baseSeq: 5, targetTopicKey: 't-say' },
    ...over,
  });
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  store.upsert(sayOp('op-say-slow'));
  store.upsert(sayOp('op-say-never'));
  const doneRow = (opId) => ({ seq: 1, op_id: opId, kind: 'say', topic_key: 't-say', project_key: null, payload: { text }, state: 'done', message: '已转给话题', created_at: new Date(clock).toISOString() });
  const turnsNoEcho = {
    topic: { key: 't-say', state: '在做', tone: 'running', queued_jobs: [] },
    turns: [{ key: 't-say:5', topic_key: 't-say', seq: 5, role: 'agent', status: 'done', body: '上一轮的回答' }],
    outbox: [doneRow('op-say-slow'), doneRow('op-say-never')],
  };
  const snap = { synced_at: 's', butler_key: null, projects: [], topics: [{ key: 't-say', kind: 'topic', title: 'x', state: '在做', tone: 'running', updated_at: 1, unseen: false, board: '' }], questions: [] };

  // 发出 2 秒后 Covey 回执办好：轮次对账里看到发件行 done，记下 doneAt
  assert.deepEqual(store.reconcileTurns('t-say', turnsNoEcho, clock + 2_000).removed, []);
  assert.equal(store.get('op-say-slow')?.phase, 'done');
  assert.equal(store.get('op-say-slow')?.doneAt, clock + 2_000);

  // 发出 21 秒、45 秒（回执后 19、43 秒）：挂载盘推送还没到，气泡层、轮次、快照对账都不许收掉
  for (const at of [clock + 21_000, clock + 45_000]) {
    const p = store.pendingSayOf('t-say').find((x) => x.id === 'op-say-slow');
    assert.ok(p, `发出 ${(at - clock) / 1000} 秒时气泡还在`);
    assert.equal(PO.shouldDropPendingBubble(p, 'done', at), false, `发出 ${(at - clock) / 1000} 秒时气泡层不收`);
    assert.deepEqual(store.reconcileTurns('t-say', turnsNoEcho, at).removed, []);
    assert.deepEqual(store.reconcileSnapshot(snap, at), []);
  }

  // 发出 53 秒时真实的那一轮推回来（带 source_op）：立刻接棒收掉本地气泡，不等宽限期
  const echo = { key: 't-say:6', topic_key: 't-say', seq: 6, role: 'owner', status: 'done', body: text, source_op: 'op-say-slow', started_at: Math.floor((clock + 1_000) / 1000) };
  const withEcho = { ...turnsNoEcho, turns: [...turnsNoEcho.turns, echo] };
  assert.deepEqual(store.reconcileTurns('t-say', withEcho, clock + 53_000).removed, ['op-say-slow']);

  // 一直等不到回显的：回执后 59 秒还留着，过了 60 秒兜底收掉
  const never = store.pendingSayOf('t-say').find((x) => x.id === 'op-say-never');
  assert.equal(PO.shouldDropPendingBubble(never, 'done', clock + 2_000 + 59_000), false);
  assert.deepEqual(store.reconcileTurns('t-say', withEcho, clock + 2_000 + 59_000).removed, []);
  assert.equal(PO.shouldDropPendingBubble(never, 'done', clock + 2_000 + 60_500), true);
  assert.deepEqual(store.reconcileTurns('t-say', withEcho, clock + 2_000 + 60_500).removed, ['op-say-never']);
});

test('大厅发话（管家、负责人、纯管家、全部动态）同样从回执办好起留 60 秒；宽限期内内存再挤也不淘汰；被拒的照旧一直留着', () => {
  const clock = 1_765_200_100_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const roomSay = { opId: 'op-room-slow', kind: 'say', outboxKind: 'say', topicKey: 't-butler', viewKey: 'room-butler', phase: 'waiting', message: '', createdAt: clock, updatedAt: clock, settled: false, intent: { type: 'say', text: '今天先看哪个', baseSeq: 0, targetTopicKey: 't-butler', room: true, targetRoom: 'butler' } };
  store.upsert(roomSay);
  store.upsert(failedSayOp(clock, { phase: 'failed', message: REJECT_MSG, error: REJECT_MSG, settled: true }));
  const row = { seq: 3, op_id: 'op-room-slow', kind: 'say', topic_key: 't-butler', project_key: null, payload: { text: '今天先看哪个', room: true }, state: 'done', message: '已交给管家', created_at: new Date(clock).toISOString() };
  assert.deepEqual(store.reconcileRoom({ turns: [], outbox: [row] }, ['room-butler'], clock + 3_000).removed, []);
  assert.equal(store.get('op-room-slow')?.doneAt, clock + 3_000);
  // 回执后 3 秒的取数窗口早过了（settled），别的操作把内存挤满也不淘汰还在等回显的气泡
  store.patch('op-room-slow', { settled: true });
  for (let i = 0; i < 140; i += 1) {
    store.upsert({ opId: `op-fill-${i}`, kind: 'other', outboxKind: 'tidy', phase: 'done', message: '', createdAt: clock + i, updatedAt: clock + i, settled: true, intent: { type: 'other', kind: 'tidy' } });
  }
  assert.ok(store.get('op-room-slow'), '宽限期内的已办好气泡不被内存淘汰');
  assert.deepEqual(store.reconcileRoom({ turns: [], outbox: [row] }, ['room-butler'], clock + 30_000).removed, [], '发出 30 秒仍在等回显');
  assert.deepEqual(store.reconcileSnapshot({ synced_at: 's', butler_key: 't-butler', projects: [], topics: [], questions: [] }, clock + 30_000), []);
  assert.equal(store.pendingSayOf('room-butler').length, 1);
  // 大厅里那一行回来（ob-<op_id>）：立刻接棒
  const back = { key: 'ob-op-room-slow', topic_key: 't-butler', seq: 0, role: 'owner', status: 'done', body: '今天先看哪个' };
  assert.deepEqual(store.reconcileRoom({ turns: [back], outbox: [row] }, ['room-butler'], clock + 40_000).removed, ['op-room-slow']);
  // 被拒的发言不受宽限期影响：过了 70 秒也不被收掉
  const failedRow = { seq: 9, op_id: 'op-rejected', kind: 'say', topic_key: 't-lead', project_key: null, payload: {}, state: 'failed', message: REJECT_MSG, created_at: new Date(clock).toISOString() };
  assert.deepEqual(store.reconcileRoom({ turns: [], outbox: [failedRow] }, ['room-lead'], clock + 70_000).removed, []);
  assert.deepEqual(store.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [], questions: [] }, clock + 70_000), []);
  assert.equal(store.get('op-rejected')?.phase, 'failed');
});


test('重新打开、停止专项的乐观叠加：发出去专项就先换状态（只读底条、停住条马上换掉），Covey 推回新状态收敛，拒收退回，后点的盖过先点的', () => {
  let clock = 1_765_010_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const project = (key, status, status_reason = '') => ({ key, title: key, status, status_reason, avatar: 'sea-octopus' });
  const snap = (...projects) => ({ synced_at: 's', butler_key: null, projects, topics: [], questions: [] });
  const put = (req, phase = 'waiting') => {
    clock += 10;
    const intent = PO.buildIntentFromOutbox(req, { nowMs: clock });
    store.upsert({ opId: req.op_id, kind: intent.type, outboxKind: req.kind, projectKey: req.project_key, phase, message: '',
      createdAt: clock, updatedAt: clock, settled: false, intent });
    return intent;
  };
  assert.deepEqual(PO.buildIntentFromOutbox({ op_id: 'x', kind: 'reopen', project_key: 'p1', payload: {} }), { type: 'project_reopen' });
  assert.deepEqual(PO.buildIntentFromOutbox({ op_id: 'x', kind: 'project_stop', project_key: 'p1', payload: {} }), { type: 'project_stop' });
  assert.deepEqual(PO.toOutboxRequest({ opId: 'x', outboxKind: 'reopen', projectKey: 'p1', intent: { type: 'project_reopen' } }),
    { op_id: 'x', kind: 'reopen', project_key: 'p1', payload: {} });

  const before = snap(project('done1', '做完', '再说话会重开'), project('halt1', '停住', 'token 用完了'), project('live1', '在做'), project('gone1', '已取消'));
  put({ op_id: 'op-r1', kind: 'reopen', project_key: 'done1', payload: {} }, 'sending');
  put({ op_id: 'op-r2', kind: 'reopen', project_key: 'halt1', payload: {} });
  put({ op_id: 'op-s1', kind: 'project_stop', project_key: 'live1', payload: {} });
  put({ op_id: 'op-r3', kind: 'reopen', project_key: 'gone1', payload: {} });
  const out = PO.overlaySnapshot(before, store.snapshotOps(), clock);
  const st = (key) => TS.selectProjectStatus(out.projects.find((p) => p.key === key));
  assert.deepEqual([out.projects[0].status, out.projects[0].status_reason], ['在做', '']);
  assert.equal(st('done1').finished, false, '只读底条（isEnded）马上换回输入框');
  assert.equal(st('halt1').halted, false, '停住条马上收起');
  assert.equal(st('live1').ownerStopped, true);
  assert.equal(out.projects[3].status, '已取消', '已取消的 Covey 不让重开，不叠');

  // 旧快照（还是做完、停住、在做）不收；Covey 推回新状态才收。已取消的没有要叠的，直接收掉
  assert.deepEqual(store.reconcileSnapshot(before, clock), ['op-r3']);
  const after = snap(project('done1', '在做'), project('halt1', '等你', '有题等你'), project('live1', '停住', '主人停止'), project('gone1', '已取消'));
  assert.deepEqual(store.reconcileSnapshot(after, clock).sort(), ['op-r2', 'op-s1']);
  store.patch('op-r1', { phase: 'waiting' });
  assert.deepEqual(store.reconcileSnapshot(after, clock), ['op-r1']);

  // 拒收：叠加去掉，专项退回原样
  put({ op_id: 'op-r4', kind: 'reopen', project_key: 'done1', payload: {} });
  assert.equal(PO.overlaySnapshot(before, store.snapshotOps(), clock).projects[0].status, '在做');
  store.patch('op-r4', { phase: 'failed', message: '这个专项已经取消，不能重开', settled: true });
  assert.equal(PO.overlaySnapshot(before, store.snapshotOps(), clock).projects[0].status, '做完');

  // 停了又马上继续：后点的继续盖过先点的停止，旧快照到了也不让停止复活
  put({ op_id: 'op-s2', kind: 'project_stop', project_key: 'live1', payload: {} });
  put({ op_id: 'op-r5', kind: 'reopen', project_key: 'live1', payload: {} });
  const flip = PO.overlaySnapshot(snap(project('live1', '在做')), store.snapshotOps(), clock);
  assert.equal(flip.projects[0].status, '在做');
  assert.equal(store.get('op-s2'), undefined);
});

test('高频操作乐观态补齐：switch / recover / project_finish / answer(restore) / 话题页答题与 say 切在做重开专项', () => {
  let clock = 1_765_020_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  const baseTopic = (key, extra = {}) => ({
    key,
    kind: 'topic',
    number: 88,
    title: '高频优化',
    state: '做完',
    tone: 'done',
    updated_at: 1000,
    unseen: false,
    board: '',
    round: 3,
    harness: 'claude',
    model: 'sonnet',
    model_name: 'Sonnet',
    provider_name: '旧供应商',
    config: { model: 'claude:sonnet', effort: 'medium', work_mode: '', workspace: 'covey', run_mode: 'direct', device: '' },
    ...extra,
  });
  const baseProject = (key, status, status_reason = '') => ({ key, title: key, status, status_reason, avatar: 'sea-octopus' });
  const put = (req, ctx = {}, phase = 'waiting') => {
    clock += 10;
    const intent = PO.buildIntentFromOutbox(req, { ...ctx, nowMs: clock });
    store.upsert({
      opId: req.op_id,
      kind: intent.type,
      outboxKind: req.kind,
      ...(req.topic_key ? { topicKey: req.topic_key } : {}),
      ...(req.project_key ? { projectKey: req.project_key } : {}),
      phase,
      message: '',
      createdAt: clock,
      updatedAt: clock,
      settled: false,
      intent,
    });
    return intent;
  };

  // 1) switch 乐观切换 config 与模型字段，并在目标 config 推回后收敛
  const tSwitch = baseTopic('t-sw');
  put({ op_id: 'op-sw-1', kind: 'switch', topic_key: 't-sw', payload: { model: 'agy:gemini-4-neon', effort: 'high', work_mode: '' } }, { topic: tSwitch });
  const snapSw = PO.overlaySnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [tSwitch], questions: [] }, store.snapshotOps(), clock);
  assert.equal(snapSw.topics[0].config.model, 'agy:gemini-4-neon');
  assert.equal(snapSw.topics[0].config.effort, 'high');
  assert.equal(snapSw.topics[0].harness, 'agy');
  assert.equal(snapSw.topics[0].provider_name, undefined, '换模型时清掉旧供应商，防串味');
  assert.deepEqual(store.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [tSwitch], questions: [] }, clock), []);
  const tSwitched = { ...tSwitch, harness: 'agy', model: 'gemini-4-neon', config: { ...tSwitch.config, model: 'agy:gemini-4-neon', effort: 'high' } };
  assert.deepEqual(store.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [tSwitched], questions: [] }, clock), ['op-sw-1']);

  // 2) recover 乐观切在做，stop_auto_retry 不切在做
  const tStop = baseTopic('t-rec', { state: '停住了', tone: 'stopped', board: 'stopped', view: { tone: 'stopped', raw_tone: 'stopped', group: 'act', pressing: true, live: true, unread_result: false, sort_key: 1 } });
  const stopAutoIntent = PO.buildIntentFromOutbox({ op_id: 'op-stop-auto', kind: 'recover', topic_key: 't-rec', payload: { job_id: '5', action: 'stop_auto_retry' } });
  assert.equal(stopAutoIntent.type, 'other');
  put({ op_id: 'op-rec-1', kind: 'recover', topic_key: 't-rec', payload: { job_id: '5', action: 'continue' } }, { topic: tStop });
  const snapRec = PO.overlaySnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [tStop], questions: [] }, store.snapshotOps(), clock);
  assert.equal(snapRec.topics[0].tone, 'running');
  assert.equal(snapRec.topics[0].state, '在做');
  assert.equal(snapRec.topics[0].board, '');
  const tRunning = { ...tStop, state: '在做', tone: 'running', board: '' };
  assert.deepEqual(store.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [], topics: [tRunning], questions: [] }, clock), ['op-rec-1']);

  // 3) project_finish 对停住专项乐观切在做（摘掉停住条）
  const pHalt = baseProject('p-fin', '停住', 'token 用完了');
  put({ op_id: 'op-pf-1', kind: 'project_finish', project_key: 'p-fin', payload: {} });
  const snapPf = PO.overlaySnapshot({ synced_at: 's', butler_key: null, projects: [pHalt], topics: [], questions: [] }, store.snapshotOps(), clock);
  assert.equal(snapPf.projects[0].status, '在做');
  assert.deepEqual(store.reconcileSnapshot({ synced_at: 's', butler_key: null, projects: [baseProject('p-fin', '在做')], topics: [], questions: [] }, clock), ['op-pf-1']);

  // 4) answer(restore) 乐观恢复 waiting + 题面 open；话题页 overlayTurns 不再跳过 answer 切态
  const tAside = baseTopic('t-ans', { state: '空闲', tone: 'idle' });
  const qAside = { token: 'tk-1', topic_key: 't-ans', state: 'aside', restorable: true, questions: [{ id: 'q1', question: '确认？', options: [], multiple: false }] };
  put({ op_id: 'op-rst-1', kind: 'answer', topic_key: 't-ans', payload: { token: 'tk-1', restore: true } }, { topic: tAside });
  const turnsRestored = PO.overlayTurns({ topic: tAside, turns: [], question: qAside, outbox: [] }, store.topicOverlayOps('t-ans'), clock);
  assert.equal(turnsRestored.topic.tone, 'waiting');
  assert.equal(turnsRestored.topic.state, '等你');
  assert.equal(turnsRestored.question.state, 'open', '撤销不处理瞬间把题面恢复为 open');

  const tWait = baseTopic('t-ans2', { state: '等你', tone: 'waiting', board: 'waiting' });
  put({ op_id: 'op-ans-2', kind: 'answer', topic_key: 't-ans2', payload: { token: 'tk-2', answers: { q1: '好' }, note: '' } }, { topic: tWait });
  const turnsAnswered = PO.overlayTurns({ topic: tWait, turns: [], question: { ...qAside, token: 'tk-2', state: 'open' }, outbox: [] }, store.topicOverlayOps('t-ans2'), clock);
  assert.equal(turnsAnswered.topic.tone, 'running', '话题页答题后 topic 状态立刻乐观切蓝');
  assert.equal(turnsAnswered.topic.state, '在做');

  // 5) say 切在做 + 对 DONE 负责人发话乐观重开专项，且轮次增长后不把已结束话题重新盖回在做
  const pDone = baseProject('p-done', '做完', '再说话会重开');
  const tLead = baseTopic('t-lead', { kind: 'lead', project_key: 'p-done', state: '做完', tone: 'done', round: 5 });
  put({ op_id: 'op-say-lead', kind: 'say', topic_key: 't-lead', payload: { text: '继续查一下' } }, { topic: tLead });
  const snapSay = PO.overlaySnapshot({ synced_at: 's', butler_key: null, projects: [pDone], topics: [tLead], questions: [] }, store.snapshotOps(), clock);
  assert.equal(snapSay.topics[0].tone, 'running');
  assert.equal(snapSay.topics[0].state, '在做');
  assert.equal(snapSay.projects[0].status, '在做', '对 DONE 专项负责人发话立刻乐观重开专项');
  const tLeadEnded = { ...tLead, round: 6, state: '做完', tone: 'done' };
  const snapAfterTurn = PO.overlaySnapshot({ synced_at: 's', butler_key: null, projects: [baseProject('p-done', '在做')], topics: [tLeadEnded], questions: [] }, store.snapshotOps(), clock);
  assert.equal(snapAfterTurn.topics[0].tone, 'done', '服务端 round 推进说明该轮已跑完，不得再把话题盖回在做');
});

test('高频组件接线守卫：QueuedBubbles 解开假乐观、ConfigBar 立即关弹层乐观切换、QuestionPanel 提交乐观折叠', () => {
  const qb = readSrc('cv/QueuedBubbles.tsx');
  const submitEditIdx = qb.indexOf('const submitEdit');
  const submitSlice = qb.slice(submitEditIdx, submitEditIdx + 900);
  assert.doesNotMatch(submitSlice, /setSaving\(true\)/u, 'QueuedBubbles 提交编辑不得锁死 saving=true 挡住乐观态');
  assert.match(submitSlice, /setEditing\(null\)/u, 'QueuedBubbles 提交编辑后立即关闭编辑框');

  const cfg = readSrc('cv/ConfigBar.tsx');
  const confirmIdx = cfg.indexOf('const submitSwitch =');
  const footIdx = cfg.indexOf('const foot =', confirmIdx);
  const confirmSlice = cfg.slice(confirmIdx, footIdx > confirmIdx ? footIdx : confirmIdx + 2200);
  assert.match(confirmSlice, /pendingOps\.upsert/u, 'ConfigBar 提交换配置先写乐观意图');
  assert.match(confirmSlice, /setOpen\(false\)/u, 'ConfigBar 确认更换后立即关弹层不干等 2.6 秒');
  assert.ok(confirmSlice.indexOf('setOpen(false)') < confirmSlice.indexOf('sendOp('), 'ConfigBar 必须在等待 sendOp 前先关弹层');
  assert.doesNotMatch(confirmSlice, /setPhase\('sending'\)/u, 'ConfigBar 不再在弹层内锁死 sending 态干等回执');

  const qSrc = readSrc('cv/Question.tsx');
  assert.match(qSrc, /optimisticFold|data-testid="question-submitted-fold"/u, '话题页 QuestionPanel 提交后乐观折叠收起');

  const launchSrc = readSrc('cv/launch.ts');
  assert.match(launchSrc, /getQueryCache\(\)\.subscribe/u, 'launch 监听快照缓存更新立跳，免 500ms 步进盲等');
});

test('发件箱 new 行纳入对账、气泡优先认服务端行、网络报错重试沿用原 op_id 与 409 转查回执', async () => {
  const O = await import('../client/src/cv/opWords.ts');
  // 1) bubbleWords：POST 报错标成 failed，但发件箱已有同 op_id 的 new 行时，应显示已发出而非没发出去
  const queuedBubble = O.bubbleWords({ phase: 'failed', error: 'Network Error' }, { state: 'new' });
  assert.equal(queuedBubble.text, O.SENT_WORD, '发件箱有 new 行时不得继续显示“没发出去”');
  assert.equal(queuedBubble.tone, 'wait');
  const doneBubble = O.bubbleWords({ phase: 'failed', error: 'Network Error' }, { state: 'done', message: '已开下一轮' });
  assert.equal(doneBubble.text, '已开下一轮');
  assert.equal(doneBubble.tone, 'ok');
  const stillUnsent = O.bubbleWords({ phase: 'failed', error: 'Network Error' }, undefined, { phase: 'failed', message: 'Network Error' });
  assert.equal(stillUnsent.text, '没发出去：Network Error');

  // 2) pendingOps.reconcileTurns & reconcileRoom：unsent 操作在收到发件箱 state='new' 时转回 waiting 并清除报错
  const clock = 1_760_000_000_000;
  const store = PO.createPendingOpsStore({ storage: () => null, now: () => clock });
  store.upsert({
    opId: 'op-lost-but-queued',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-retry',
    viewKey: 't-retry',
    phase: 'unsent',
    message: '',
    error: 'Network Error',
    createdAt: clock,
    updatedAt: clock,
    settled: true,
    intent: { type: 'say', text: '网络抖动但服务端已收下', baseSeq: 1, targetTopicKey: 't-retry' },
  });
  store.reconcileTurns('t-retry', {
    topic: {
      key: 't-retry',
      title: '测试重试',
      updated_at: Math.floor(clock / 1000),
      state: '空闲',
      tone: 'idle',
      kind: 'topic',
      unseen: false,
      workspace: '',
      project_title: null,
    },
    turns: [],
    outbox: [{ seq: 1, op_id: 'op-lost-but-queued', kind: 'say', topic_key: 't-retry', state: 'new', message: '', payload: {} }],
  }, clock + 1000);
  const healed = store.get('op-lost-but-queued');
  assert.equal(healed?.phase, 'waiting', 'reconcileTurns 收到 new 行后应把 unsent 恢复为 waiting');
  assert.equal(healed?.error, undefined, '恢复为 waiting 后清空旧网络报错');
  assert.equal(healed?.settled, false);

  // 大厅/负责人房间对账同样接管 new 行
  store.upsert({
    opId: 'op-room-lost-queued',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't-butler',
    viewKey: 'room:butler',
    phase: 'unsent',
    message: '',
    error: '502 Bad Gateway',
    createdAt: clock,
    updatedAt: clock,
    settled: true,
    intent: { type: 'say', text: '管家收件箱测试', baseSeq: 1, targetTopicKey: 't-butler', room: true },
  });
  store.reconcileRoom({
    turns: [],
    outbox: [{ seq: 2, op_id: 'op-room-lost-queued', kind: 'say', topic_key: 't-butler', state: 'new', message: '', payload: {} }],
  }, ['room:butler'], clock + 2000);
  assert.equal(store.get('op-room-lost-queued')?.phase, 'waiting', 'reconcileRoom 收到 new 行后应恢复 waiting');

  // 3) Conversation.tsx 重试未送达消息沿用原 op_id，且 sendOp.ts 收到 409 冲突转去查回执而不是再标 unsent
  const conv = readSrc('cv/Conversation.tsx');
  const resendIdx = conv.indexOf('const resendPendingAsNew =');
  const resendSlice = conv.slice(resendIdx, resendIdx + 2400);
  assert.match(resendSlice, /isServerRejected[\s\S]*\?\s*newOpId\(\)\s*:\s*p\.id/u, '非服务端拒收的重试必须沿用原 p.id，不生成新 op_id');
  const sendOpSrc = readSrc('cv/sendOp.ts');
  assert.match(sendOpSrc, /httpStatusOf\(e\)\s*===\s*409/u, 'useSendOutbox 遇到 409 冲突须识别为服务端已收下并转去查回执');
});
