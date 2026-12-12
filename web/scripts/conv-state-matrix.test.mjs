// 三类房间（管家大厅、专项负责人对话、普通话题）运行态、停止钮、排队、引用路由、JumpRail 与步骤短路径回归测试。
// 跑：npm run test:conv-state
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import * as Q from '../client/src/cv/queuedState.ts';
import * as J from '../client/src/cv/jumpMarks.ts';
import * as PS from '../client/src/cv/processStream.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(WEB, 'client', 'src');
const readCv = (name) => readFileSync(join(SRC, 'cv', name), 'utf8');

test('useConvStop 与 computeStoppingState 按 topicKey 严格隔离停止态与任务号', () => {
  // 混排 outbox 里有其他负责人的未处理 stop：不能误锁当前管家/负责人的 stopping
  const sOtherOutbox = Q.computeStoppingState({
    running: true,
    topicKey: 'butler-1',
    liveJob: '501',
    outbox: [
      { kind: 'stop', state: 'new', topic_key: 'lead-other', payload: { target_job_id: '900' } },
    ],
    turnStopping: false,
    topicStopping: false,
    stopOp: null,
    nowMs: 1_700_000_000_000,
  });
  assert.equal(sOtherOutbox, false, '其他负责人的未处理 stop outbox 绝不能锁死当前管家/负责人的停止按钮');

  // 自己的未处理 stop 正常进入 stopping
  const sOwnOutbox = Q.computeStoppingState({
    running: true,
    topicKey: 'butler-1',
    liveJob: '501',
    outbox: [
      { kind: 'stop', state: 'new', topic_key: 'butler-1', payload: { target_job_id: '501' } },
    ],
    turnStopping: false,
    topicStopping: false,
    stopOp: null,
    nowMs: 1_700_000_000_000,
  });
  assert.equal(sOwnOutbox, true, '本会话自己的未处理 stop 应立即进入 stopping');

  // useConvStop 源码守卫：turnStopping 按 topicKey 过滤、显式 targetJobId 不回退扫混排 turns、大厅停自身带 room: true
  const stopSrc = readCv('useConvStop.ts');
  assert.match(stopSrc, /t\.topic_key === topicKey/u, 'useConvStop 的 turnStopping 必须按 topicKey 过滤');
  assert.match(stopSrc, /targetJobId !== undefined/u, '显式传入空 targetJobId 时不得回退扫描滞后混排 turns');
  assert.match(stopSrc, /buildStopPayload\(!!room, job\)/u, '管家大厅与专项负责人停自身都必须带 room: true 触发刷新大厅');
  assert.match(stopSrc, /topicKey,/u, 'computeStoppingState 必须传入 topicKey 隔离 outbox');
});

test('三类房间统一状态机（convState）覆盖管家大厅、专项负责人与普通话题全状态矩阵', async () => {
  const CS = await import('../client/src/cv/convState.ts');

  const idleButler = { key: 'butler-1', kind: 'butler', title: '管家', state: '空闲', tone: 'idle', round: 5, updated_at: 100 };
  const runningButler = { ...idleButler, state: '在做', tone: 'running' };
  const queuedButler = { ...idleButler, state: '排队', tone: 'queued' };
  const idleLead = { key: 'lead-a', kind: 'lead', project_key: 'p-a', title: '专项 A', state: '空闲', tone: 'idle', round: 3, updated_at: 100 };
  const runningLead = { ...idleLead, state: '在做', tone: 'running' };
  const runningTopic = { key: 't-1', kind: 'topic', number: 101, title: '普通话题', state: '在做', tone: 'running', round: 2, updated_at: 100 };

  // 大厅混排轮次：管家空闲，但两位专项负责人正在跑（其中一位正在停止）
  const hallTurnsOthersRunning = [
    { key: 'butler-1:1', seq: 1, role: 'owner', status: 'done', topic_key: 'butler-1', body: '之前问管家' },
    { key: 'butler-1:2', seq: 2, role: 'agent', status: 'done', job_id: '100', topic_key: 'butler-1', body: '管家已答完' },
    { key: 'lead-a:10', seq: 3, role: 'agent', status: 'running', job_id: '201', topic_key: 'lead-a', body: '负责人 A 在做', stopping: true },
    { key: 'lead-b:20', seq: 4, role: 'agent', status: 'running', job_id: '202', topic_key: 'lead-b', body: '负责人 B 在做' },
  ];

  // 1) 核心痛点：管家大厅，管家空闲、两位专项负责人在跑 -> 必须完全空闲、无停止钮、无 liveJobId
  const hallOwnIdle = CS.filterOwnTurns(hallTurnsOthersRunning, 'butler-1', true);
  assert.deepEqual(hallOwnIdle.map((t) => t.key), ['butler-1:1', 'butler-1:2']);
  const hallIdleState = CS.resolveRoomRuntimeState({
    kind: 'butler',
    topicKey: 'butler-1',
    ownTurnsReady: true,
    ownTurns: hallOwnIdle,
    roomTurns: hallTurnsOthersRunning,
    topic: idleButler,
  });
  assert.equal(hallIdleState.running, false, '其他负责人在跑时，空闲管家不得判为 running');
  assert.equal(hallIdleState.ownHasRunningTurn, false);
  assert.equal(hallIdleState.queuedNow, false);
  assert.equal(hallIdleState.stoppable, false, '空闲管家绝不能露出停止钮');
  assert.equal(hallIdleState.liveJobId, '');

  // 2) 管家大厅首屏冷启（ownTurnsReady=false）：回退管家自身快照，依然不受混排负责人影响
  const hallColdIdle = CS.resolveRoomRuntimeState({
    kind: 'butler',
    topicKey: 'butler-1',
    ownTurnsReady: false,
    ownTurns: [],
    roomTurns: hallTurnsOthersRunning,
    topic: idleButler,
  });
  assert.equal(hallColdIdle.running, false);
  assert.equal(hallColdIdle.stoppable, false);
  assert.equal(hallColdIdle.liveJobId, '');

  // 3) 管家大厅，管家本人真正在跑（同时还有其他负责人在跑）-> 精准绑定管家自身 job_id
  const hallTurnsButlerRunning = [
    ...hallTurnsOthersRunning,
    { key: 'butler-1:3', seq: 5, role: 'owner', status: 'done', topic_key: 'butler-1', body: '管家帮我看下' },
    { key: 'butler-1:4', seq: 6, role: 'agent', status: 'running', job_id: '305', topic_key: 'butler-1', body: '管家执行中' },
  ];
  const hallButlerRunning = CS.resolveRoomRuntimeState({
    kind: 'butler',
    topicKey: 'butler-1',
    ownTurnsReady: true,
    ownTurns: CS.filterOwnTurns(hallTurnsButlerRunning, 'butler-1', true),
    roomTurns: hallTurnsButlerRunning,
    topic: runningButler,
  });
  assert.equal(hallButlerRunning.running, true);
  assert.equal(hallButlerRunning.ownHasRunningTurn, true);
  assert.equal(hallButlerRunning.stoppable, true);
  assert.equal(hallButlerRunning.liveJobId, '305', '只拿管家自己的 job_id，不拿负责人 B 的 202');
  assert.equal(hallButlerRunning.stopIdleTitle, '停止管家当前任务');

  // 4) 管家大厅，管家仅排队（queued）-> running=false、queuedNow=true、stoppable=true、liveJobId=''
  const hallButlerQueued = CS.resolveRoomRuntimeState({
    kind: 'butler',
    topicKey: 'butler-1',
    ownTurnsReady: false,
    ownTurns: [],
    roomTurns: hallTurnsOthersRunning,
    topic: queuedButler,
  });
  assert.equal(hallButlerQueued.running, false);
  assert.equal(hallButlerQueued.queuedNow, true);
  assert.equal(hallButlerQueued.stoppable, true);
  assert.equal(hallButlerQueued.liveJobId, '');

  // 5) 专项负责人对话：负责人刚跑完（tq.data 已落地 done），但 roomTurns 滞后还留着 running -> 不得误判在跑或捞回旧 job_id
  const leadDoneOwn = [
    { key: 'lead-a:9', seq: 9, role: 'owner', status: 'done', topic_key: 'lead-a', body: '看下进展' },
    { key: 'lead-a:10', seq: 10, role: 'agent', status: 'done', job_id: '201', topic_key: 'lead-a', body: '已完成' },
  ];
  const staleRoomTurns = [
    { key: 'lead-a:10', seq: 1, role: 'agent', status: 'running', job_id: '201', topic_key: 'lead-a', body: '滞后在跑' },
  ];
  const leadJustEnded = CS.resolveRoomRuntimeState({
    kind: 'lead',
    topicKey: 'lead-a',
    ownTurnsReady: true,
    ownTurns: leadDoneOwn,
    roomTurns: staleRoomTurns,
    topic: runningLead,
  });
  assert.equal(leadJustEnded.running, false, 'tq.data 确认负责人已结束时，不得被滞后快照拉回 running');
  assert.equal(leadJustEnded.ownHasRunningTurn, false);
  assert.equal(leadJustEnded.stoppable, false);
  assert.equal(leadJustEnded.liveJobId, '', 'ownTurnsReady 为真且无运行轮次时，绝不得从滞后 roomTurns 捞回旧 job_id');

  // 6) 专项负责人对话：已结束专项只读态 -> 禁止停止
  const leadReadonly = CS.resolveRoomRuntimeState({
    kind: 'lead',
    topicKey: 'lead-a',
    ownTurnsReady: true,
    ownTurns: staleRoomTurns,
    roomTurns: staleRoomTurns,
    topic: idleLead,
    readonly: true,
  });
  assert.equal(leadReadonly.stoppable, false, '只读会话不显示停止钮');
  assert.equal(leadReadonly.readonlyStoppable, false, '普通只读会话不放行只读停止');
  assert.equal(leadReadonly.stopIdleTitle, '停止负责人当前任务');

  // 6b) 外部直答话题只读态：ops 显式允许 stop 时，仅放行 readonlyStoppable，原 stoppable 仍为 false
  const outsideRunning = CS.resolveRoomRuntimeState({
    kind: 'topic',
    topicKey: 't-ext',
    ownTurnsReady: true,
    ownTurns: [{ key: 't-ext:1', seq: 1, role: 'agent', status: 'running', job_id: '888', body: '处理中' }],
    topic: { ...runningTopic, key: 't-ext', outside: { title: '外部群' }, ops: ['seen', 'stop'] },
    readonly: true,
    allowReadonlyStop: true,
    canStop: true,
  });
  assert.equal(outsideRunning.stoppable, false, '只读会话绝不向输入框暴露 stoppable');
  assert.equal(outsideRunning.readonlyStoppable, true, '外部直答话题运行中且 ops 允许 stop 时放行只读停止');
  assert.equal(outsideRunning.liveJobId, '888');

  const outsideNoStop = CS.resolveRoomRuntimeState({
    kind: 'topic',
    topicKey: 't-ext',
    ownTurnsReady: true,
    ownTurns: [{ key: 't-ext:1', seq: 1, role: 'agent', status: 'running', job_id: '888', body: '处理中' }],
    topic: { ...runningTopic, key: 't-ext', outside: { title: '外部群' }, ops: ['seen'] },
    readonly: true,
    allowReadonlyStop: false,
    canStop: false,
  });
  assert.equal(outsideNoStop.readonlyStoppable, false, 'ops 不含 stop 时外部直答话题不放行只读停止');

  // 7) 普通话题：无 stop 权限时 stoppable 必须为 false
  const topicNoStop = CS.resolveRoomRuntimeState({
    kind: 'topic',
    topicKey: 't-1',
    ownTurnsReady: true,
    ownTurns: [{ key: 't-1:1', seq: 1, role: 'agent', status: 'running', job_id: '777', body: '在跑' }],
    topic: runningTopic,
    canStop: false,
  });
  assert.equal(topicNoStop.running, true);
  assert.equal(topicNoStop.stoppable, false, '无 stop 权限的话题不得展示停止按钮');

  // 7b) 专项负责人对话：负责人空闲、同房间子话题在跑 -> 负责人自身完全空闲且不露停止钮
  const leadIdleSubRunningTurns = [
    { key: 'lead-a:1', seq: 1, role: 'agent', status: 'done', job_id: '401', topic_key: 'lead-a', body: '负责人已完成' },
    { key: 'sub-9:2', seq: 2, role: 'agent', status: 'running', job_id: '409', topic_key: 'sub-9', body: '子话题执行中' },
  ];
  const leadIdleWithSubRunning = CS.resolveRoomRuntimeState({
    kind: 'lead',
    topicKey: 'lead-a',
    ownTurnsReady: true,
    ownTurns: CS.filterOwnTurns(leadIdleSubRunningTurns, 'lead-a', true),
    roomTurns: leadIdleSubRunningTurns,
    topic: idleLead,
  });
  assert.equal(leadIdleWithSubRunning.running, false, '子话题在跑不影响空闲负责人');
  assert.equal(leadIdleWithSubRunning.stoppable, false);
  assert.equal(leadIdleWithSubRunning.liveJobId, '');

  // 7c) 普通话题：运行中且具备 stop 权限 -> stoppable 为真且绑定自身 job_id
  const topicRunning = CS.resolveRoomRuntimeState({
    kind: 'topic',
    topicKey: 't-1',
    ownTurnsReady: true,
    ownTurns: [{ key: 't-1:1', seq: 1, role: 'agent', status: 'running', job_id: '777', body: '在跑' }],
    topic: runningTopic,
    canStop: true,
  });
  assert.equal(topicRunning.running, true);
  assert.equal(topicRunning.stoppable, true);
  assert.equal(topicRunning.liveJobId, '777');
  assert.equal(topicRunning.stopIdleTitle, '停止当前任务');

  // 8) 合并 outbox：专项负责人对话不能丢失 tq.data.outbox 中的 stop/switch 记录
  const mergedOutbox = CS.mergeRoomOutbox(
    [
      { seq: 10, op_id: 'op-stop', kind: 'stop', topic_key: 'lead-a', project_key: null, payload: {}, state: 'new', message: '', created_at: '2026-01-01T00:00:00Z' },
      { seq: 9, op_id: 'op-say-1', kind: 'say', topic_key: 'lead-a', project_key: null, payload: { text: 'a' }, state: 'done', message: '', created_at: '2026-01-01T00:00:00Z' },
    ],
    [
      { seq: 9, op_id: 'op-say-1', kind: 'say', topic_key: 'lead-a', project_key: null, payload: { text: 'a' }, state: 'done', message: '', created_at: '2026-01-01T00:00:00Z' },
      { seq: 8, op_id: 'op-say-sub', kind: 'say', topic_key: 'sub-1', project_key: null, payload: { text: 'b' }, state: 'done', message: '', created_at: '2026-01-01T00:00:00Z' },
    ],
  );
  assert.deepEqual(mergedOutbox.map((o) => o.op_id), ['op-stop', 'op-say-1', 'op-say-sub']);
  const ownOutbox = CS.filterOwnOutbox(mergedOutbox, 'lead-a');
  assert.deepEqual(ownOutbox.map((o) => o.op_id), ['op-stop', 'op-say-1']);

  // 9) Composer 按钮与投递状态矩阵（统一桌面与手机口径）
  // 管家大厅：管家空闲、空框 -> 只显发送钮，无停止钮
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: false, stopping: false, hasDraft: false, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: false, queueAction: false, autoQueue: false, steerOnSend: false,
      canStopAndRecall: false, hasStopAndRecall: false,
    }),
    { showSend: true, showQueueBtn: false, showStopRecall: false, sendAsQueue: false, sendActionKind: 'normal' },
  );
  // 管家大厅：管家在跑、用户 @ 提及别的负责人（有草稿）-> 浅色停止钮 + 普通发送（绝不写补充到当前轮）
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: true, stopping: false, hasDraft: true, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: false, queueAction: false, autoQueue: false, steerOnSend: false,
      canStopAndRecall: false, hasStopAndRecall: false,
    }),
    { showSend: true, showQueueBtn: false, showStopRecall: false, sendAsQueue: false, sendActionKind: 'normal' },
  );
  // 管家大厅：管家正在停止（stopping=true, queueSend=false）有草稿 -> 绝不切队列模式
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: true, stopping: true, hasDraft: true, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: false, queueAction: false, autoQueue: false, steerOnSend: false,
      canStopAndRecall: false, hasStopAndRecall: false,
    }),
    { showSend: true, showQueueBtn: false, showStopRecall: false, sendAsQueue: false, sendActionKind: 'normal' },
  );
  // 普通话题：运行中支持插话、有草稿、直发本话题 -> 显示排队钮 + 发送为补充
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: true, stopping: false, hasDraft: true, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: true, queueAction: true, autoQueue: false, steerOnSend: true,
      canStopAndRecall: true, hasStopAndRecall: true,
    }),
    { showSend: true, showQueueBtn: true, showStopRecall: false, sendAsQueue: false, sendActionKind: 'steer' },
  );
  // 普通话题：正在停止（stopping=true, queueSend=true）有草稿 -> 桌面与手机统一为排到下一轮
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: true, stopping: true, hasDraft: true, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: true, queueAction: false, autoQueue: false, steerOnSend: false,
      canStopAndRecall: false, hasStopAndRecall: false,
    }),
    { showSend: true, showQueueBtn: false, showStopRecall: false, sendAsQueue: true, sendActionKind: 'queue' },
  );
  // 普通话题：仅排队中（queuedNow && !running）有草稿 -> 普通发送而非补充到当前轮
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: true, stopping: false, hasDraft: true, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: true, queueAction: false, autoQueue: false, steerOnSend: false,
      canStopAndRecall: false, hasStopAndRecall: false,
    }),
    { showSend: true, showQueueBtn: false, showStopRecall: false, sendAsQueue: false, sendActionKind: 'normal' },
  );
  // 普通话题：运行中空框且支持停并重改 -> 露出停并重改钮、隐藏发送钮
  assert.deepEqual(
    CS.resolveComposerSendMode({
      hasStop: true, stopping: false, hasDraft: false, hasCustomSubmit: false, canSubmit: false,
      fresh: false, queueSend: true, queueAction: false, autoQueue: false, steerOnSend: true,
      canStopAndRecall: true, hasStopAndRecall: true,
    }),
    { showSend: false, showQueueBtn: false, showStopRecall: true, sendAsQueue: false, sendActionKind: 'steer' },
  );
});

test('Conversation / ButlerPage / Composer 源码接线与单一真相源守卫', () => {
  const convSrc = readCv('Conversation.tsx');
  assert.doesNotMatch(
    convSrc,
    /hasRunningTurn \|\| Boolean\(topicView/u,
    'Conversation 不得让管家大厅落入混排 hasRunningTurn 污染分支',
  );
  assert.match(convSrc, /resolveRoomRuntimeState\(/u, 'Conversation 必须经 resolveRoomRuntimeState 统一计算三类会话运行与停止态');
  assert.match(convSrc, /shouldShowLivePill\(\{\s*hasRunningTurn:\s*ownHasRunningTurn/u, 'LivePill 必须使用本房间主角的 ownHasRunningTurn');

  const butlerSrc = readCv('ButlerPage.tsx');
  assert.match(butlerSrc, /selectTopicView/u, 'ButlerPage 页头必须走统一 selectTopicView 选择器，与分屏窗格头口径一致');
  assert.match(butlerSrc, /useSnapshotLive/u, 'ButlerPage 必须感知冷启离线态，避免冷启误显可能卡住');
  assert.match(butlerSrc, /resolveRoomRuntimeState/u, 'ButlerPage 页头必须走 resolveRoomRuntimeState 收敛大厅轮次与快照');
  assert.match(butlerSrc, /resolveTopicHeadTone/u, 'ButlerPage 页头色调必须走统一 resolveTopicHeadTone');
  assert.doesNotMatch(butlerSrc, /\bisRunning\(/u, 'ButlerPage 不得回退旧 isRunning 判断');

  const compSrc = readCv('Composer.tsx');
  assert.match(compSrc, /resolveComposerSendMode\(/u, 'Composer 必须用 resolveComposerSendMode 统一桌面与手机的按钮与投递状态');
  assert.doesNotMatch(compSrc, /autoQueue \|\| stopping \?/u, '手机端发送按钮不得在 queueSend=false（如管家大厅）时仅凭 stopping 切成排队');
});

test('JumpRail 宽窗门槛、悬停意图延迟、全通道收起防粘住与窄分屏同时隐藏预览卡', () => {
  assert.ok(J.JUMP_RAIL_MIN_WIDTH >= 860, '左侧刻度条宽度门槛至少 860px，避免 780-840px 窄分屏紧贴正文');
  assert.equal(typeof J.JUMP_RAIL_HOVER_DELAY_MS, 'number');
  assert.ok(J.JUMP_RAIL_HOVER_DELAY_MS >= 100 && J.JUMP_RAIL_HOVER_DELAY_MS <= 260);
  assert.equal(typeof J.isPointInsideRect, 'function');
  assert.equal(J.isPointInsideRect(20, 100, { left: 6, right: 40, top: 80, bottom: 200 }), true);
  assert.equal(J.isPointInsideRect(60, 100, { left: 6, right: 40, top: 80, bottom: 200 }), false);

  const jrSrc = readCv('JumpRail.tsx');
  assert.match(jrSrc, /JUMP_RAIL_HOVER_DELAY_MS/u, 'JumpRail 首次滑入必须带悬停意图延迟，横穿分屏边界不误弹');
  assert.match(jrSrc, /visibilitychange/u, '页面切后台时必须收起预览气泡防粘住');
  assert.match(jrSrc, /window\.addEventListener\('blur'/u, '窗口失焦/截屏时必须收起预览气泡防粘住');
  assert.match(jrSrc, /isPointInsideRect/u, '悬浮态必须做指针越界兜底清理');

  const spCss = readCv('split-pane.css');
  assert.match(spCss, /\.jr,\s*\n?\s*\.cv:not\(\.m\)\s+\.sp-stage\s*>\s*\.kp\[data-sp="1"\]\s+\.jr-card/u, '窄分屏容器查询必须同时隐藏 .jr 与 .jr-card');
});

test('运行中步骤行与 stepParts 压短本机绝对路径，保留 URL 与短路径', () => {
  assert.equal(typeof PS.shortenAbsPaths, 'function');
  assert.equal(typeof PS.liveStepHeadline, 'function');

  assert.equal(
    PS.shortenAbsPaths('读取文件：/workspace/team/project/covey/web/client/src/cv/workTabs.ts'),
    '读取文件：…/cv/workTabs.ts',
  );
  assert.equal(
    PS.shortenAbsPaths('读取文件：/workspace/team/project/covey/web/client/src/cv/workTabs.ts（1-120 行）'),
    '读取文件：…/cv/workTabs.ts（1-120 行）',
  );
  assert.equal(
    PS.shortenAbsPaths('执行命令：git -C /workspace/team/covey/web status'),
    '执行命令：git -C …/covey/web status',
  );
  // URL 和 2 段以内的短路径不被误伤
  assert.equal(
    PS.shortenAbsPaths('读取网页：https://example.com/a/b/c/docs/guide'),
    '读取网页：https://example.com/a/b/c/docs/guide',
  );
  assert.equal(
    PS.shortenAbsPaths('请求 /api/room 完成'),
    '请求 /api/room 完成',
  );

  // liveStepHeadline：折叠单行摘要同时还原转义并压短绝对路径
  assert.equal(
    PS.liveStepHeadline({
      id: 's1',
      kind: 'read',
      label: '读取文件：/workspace/team/project/covey/web/client/src/cv/workTabs.ts',
      started_at: 100,
      ended_at: null,
      status: 'running',
    }),
    '读取文件：…/cv/workTabs.ts',
  );
  assert.equal(
    PS.liveStepHeadline({
      id: 's2',
      kind: 'read',
      label: '读取文件：/workspace/team/covey/web/client/src/cv/my\\_file.ts · 行 1-50',
      started_at: 100,
      ended_at: null,
      status: 'running',
    }),
    '读取文件：…/cv/my_file.ts',
  );

  // stepParts：带后缀的路径同样收短，完整原文保留在 more
  const partsWithSuffix = PS.stepParts({
    id: 's3',
    kind: 'read',
    label: '读取文件：/workspace/team/project/covey/web/client/src/cv/workTabs.ts (1-80)',
    started_at: 100,
    ended_at: 101,
    status: 'done',
  });
  assert.equal(partsWithSuffix.name, '…/cv/workTabs.ts (1-80)');
  assert.equal(partsWithSuffix.more, '/workspace/team/project/covey/web/client/src/cv/workTabs.ts (1-80)');

  // chatTurn 接线守卫：不得把裸 cur.label 直接赋给 liveHeadline
  const chatTurnSrc = readCv('chatTurn.tsx');
  assert.match(chatTurnSrc, /liveStepHeadline\(cur\)/u, '运行中折叠步骤行必须走 liveStepHeadline 收短路径');
  assert.doesNotMatch(chatTurnSrc, /\?\s*cur\.label\s*:/u, 'chatTurn 不得把未处理的 cur.label 直接展示在运行步骤行');
});
