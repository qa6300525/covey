// W51 W1-F (FEAT-024)：网页点停遇排队接棒错贴“正在停”与锁死停止按钮修复 + T387 turnStreamLogic 切 job 串号漏点回归测试
// 跑：node --import ./scripts/alias.mjs --test scripts/stop-handover.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as API from '../shared/api.interface.ts';
import * as LS from '../shared/liveStage.ts';
import * as V4 from '../server/modules/workbench/workbench.v4.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as TT from '../client/src/cv/topicText.ts';
import * as W from '../client/src/cv/opWords.ts';
import * as TSL from '../client/src/hooks/turnStreamLogic.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readClient = (rel) => readFileSync(join(ROOT, 'client', 'src', rel), 'utf8');

test('契约与 normalizeJobId：保持 CONTRACT_VERSION=63 向后兼容，progressOf 透传可选 job_id', () => {
  assert.equal(API.CONTRACT_VERSION, 63, 'FEAT-024 不得升级网页契约版本号');

  assert.equal(LS.normalizeJobId(19169), '19169');
  assert.equal(LS.normalizeJobId(' 19169 '), '19169');
  for (const bad of [null, undefined, '', 0, -5, 1.5, 1_000_000_000_000, '019', 'abc', true]) {
    assert.equal(LS.normalizeJobId(bad), '', `非法 job_id (${JSON.stringify(bad)}) 须返回空串`);
  }

  const legacy = V4.progressOf({ phase: '跑单测', stopping: true });
  assert.deepEqual(legacy, { phase: '跑单测', stopping: true });
  assert.equal('job_id' in legacy, false, '旧版 Bridge 缺 job_id 时不凭空补键');

  assert.deepEqual(V4.progressOf({ job_id: 19167, phase: '排查' }), { job_id: 19167, phase: '排查' });
  assert.deepEqual(V4.progressOf({ job_id: '19169', phase: '接棒' }), { job_id: 19169, phase: '接棒' });
  assert.deepEqual(V4.progressOf({ job_id: null, phase: '排队中' }), { job_id: null, phase: '排队中' });

  for (const bad of [0, -1, 1.5, 'abc', true, {}]) {
    assert.equal(V4.progressOf({ job_id: bad, phase: '坏值' })?.job_id, null, `非法 job_id (${JSON.stringify(bad)}) 归一为 null`);
  }
  assert.equal(V4.progressOf({ job_id: undefined }), undefined);
});

test('opTrack 排队接棒点停：target_job_id 隔离、单调收敛 progJob > targetJob 与房间对账', () => {
  const leadKey = 't-lead-1';
  const baseTopic = {
    key: leadKey,
    number: 10,
    title: '负责人',
    kind: 'lead',
    project_key: 'p-1',
    state: '在做',
    tone: 'running',
    unseen: false,
    updated_at: 1000,
    harness: 'agy',
    model: 'neon',
    latest: '',
    latest_role: '',
    round: 2,
    started_at: 900,
    context: null,
    running: null,
  };

  // 1) optimisticTopic 按 target_job_id 与 progress.job_id 隔离
  const sameJobOpt = K.optimisticTopic(
    { kind: 'stop', payload: { room: true, target_job_id: '19167' } },
    { ...baseTopic, progress: { job_id: 19167, phase: '还在收尾' } },
  );
  assert.equal(sameJobOpt?.progress?.stopping, true);
  assert.equal(sameJobOpt?.progress?.job_id, 19167);

  const nextJobOpt = K.optimisticTopic(
    { kind: 'stop', payload: { room: true, target_job_id: '19167' } },
    { ...baseTopic, progress: { job_id: 19169, phase: '新轮已接棒' } },
  );
  assert.equal(nextJobOpt, null, '快照 progress.job_id 已切新轮 #19169 时绝不再叠旧 stop 的 stopping');

  const legacyOpt = K.optimisticTopic(
    { kind: 'stop', payload: { target_job_id: '19167' } },
    { ...baseTopic, progress: { phase: '旧版 Bridge 缺 job_id' } },
  );
  assert.equal(legacyOpt?.progress?.stopping, true);
  assert.equal(legacyOpt?.progress?.job_id, 19167, '旧版 Bridge 缺 progress.job_id 时在乐观补丁记录 target_job_id 防 304 串号');

  // 2) expectation 与 isStopConvergedBySnapshot 单调守卫（Number(progJob) > Number(targetJob)）
  const expectStop19169 = K.expectation(
    { op_id: 'op-stop-19169', kind: 'stop', topic_key: leadKey, payload: { target_job_id: '19169' } },
    new Set(),
  );
  assert.equal(
    expectStop19169({ snap: { topics: [{ ...baseTopic, progress: { job_id: 19167, phase: '滞后旧快照' } }], questions: [] } }),
    false,
    '低频快照滞后停在旧任务 #19167 (< 19169) 时绝不误判刚对 #19169 点的停已收敛',
  );
  assert.equal(
    expectStop19169({ snap: { topics: [{ ...baseTopic, progress: { job_id: 19169, phase: '当前轮' } }], questions: [] } }),
    false,
    '快照停在目标轮 #19169 (=== 19169) 时不提前收敛',
  );
  assert.equal(
    expectStop19169({ snap: { topics: [{ ...baseTopic, progress: { job_id: 19170, phase: '下一轮接棒' } }], questions: [] } }),
    true,
    '快照单调推进到 #19170 (> 19169) 时立即判收敛',
  );

  // 3) turns 分支：新轮 #19169 已接棒时即使带新开放问题也跳过 open question 检查立即收敛
  const expectStop19167 = K.expectation(
    { op_id: 'op-stop-19167', kind: 'stop', topic_key: leadKey, payload: { target_job_id: '19167' } },
    new Set(),
  );
  assert.equal(
    expectStop19167({
      turns: {
        topic: { state: '在做' },
        turns: [{ key: 't:2', seq: 2, role: 'agent', status: 'running', job_id: '19169', body: '' }],
        question: { token: 'q-new', state: 'open' },
      },
    }),
    true,
    '新轮 #19169 已接棒时即使带新开放问题也立即收敛旧 #19167 stop',
  );

  // 4) room 分支：房间页对账（负责人/管家房不拉 /api/topics/<key>）
  const stillRunningRoom = {
    turns: [
      { key: 'r:1', topic_key: leadKey, seq: 1, role: 'owner', status: 'done', job_id: '19167', body: '用户发言' },
      { key: 'r:2', topic_key: leadKey, seq: 2, role: 'agent', status: 'running', job_id: '19167', body: '' },
      { key: 'r:3', topic_key: leadKey, seq: 3, role: 'agent', status: 'running', job_id: '19168', body: '' },
    ],
  };
  assert.equal(expectStop19167({ room: stillRunningRoom }), false, '目标 #19167 仍在跑时绝不误收敛');

  const handedOffRoom = {
    turns: [
      { key: 'r:4', topic_key: leadKey, seq: 4, role: 'agent', status: 'running', job_id: '19169', stopping: false, body: '' },
    ],
  };
  assert.equal(expectStop19167({ room: handedOffRoom }), true, '房间轮次看到新轮 #19169 接棒时立即收敛旧 #19167 stop');
  assert.equal(K.isStopConvergedInRoom(handedOffRoom, 'other-topic', '19167'), false, '其他话题不得越权收敛');

  const endedRoom = {
    turns: [
      { key: 'r:4', topic_key: leadKey, seq: 4, role: 'agent', status: 'stopped', job_id: '19167', body: '已停止' },
    ],
  };
  assert.equal(expectStop19167({ room: endedRoom }), true, '房间轮次看到目标 #19167 已终态时立即收敛');
});

test('useStopController 纯逻辑：切轮不锁死新任务停止按钮、单调收敛与在途乐观停止精准绑定', () => {
  const t0 = 1_765_300_000_000;
  const leadKey = 't-lead-1';

  assert.deepEqual(K.buildStopPayload(false, ' 19167 '), { target_job_id: '19167' });
  assert.deepEqual(K.buildStopPayload(true, '19167'), { room: true, target_job_id: '19167' });
  assert.deepEqual(K.buildStopPayload(true, ''), { room: true });
  assert.equal(
    K.runningTargetJobId(
      [
        { role: 'owner', status: 'running', job_id: '19166', topic_key: leadKey },
        { role: 'agent', status: 'running', job_id: '19167', topic_key: leadKey },
        { role: 'agent', status: 'running', job_id: '19199', topic_key: 'other' },
      ],
      leadKey,
    ),
    '19167',
  );

  // 滞后快照 progress.job_id=19167 + 旧 outbox target_job_id=19167 绝不锁死新轮 #19169
  assert.equal(
    K.computeStoppingState({
      running: true,
      topicKey: leadKey,
      liveJob: '19169',
      outbox: [{ kind: 'stop', state: 'new', topic_key: leadKey, payload: { target_job_id: '19167' } }],
      turnStopping: false,
      topicStopping: true,
      topicProgressJob: 19167,
      hasLiveTurn: true,
      stopOp: { id: 'op-1', posted: true, job: '19167' },
      stopPhase: 'done',
      stopAt: t0,
      nowMs: t0 + 4_000,
    }),
    false,
    '切轮到 #19169 后旧快照/旧 outbox/旧 stopOp 均不得锁死新按钮',
  );

  // 旧版 Bridge 缺 progress.job_id 且已有实时轮 turnStopping=false 时，滞后快照 topicStopping 不反锁新按钮
  assert.equal(
    K.computeStoppingState({
      running: true,
      topicKey: leadKey,
      liveJob: '19169',
      outbox: [],
      turnStopping: false,
      topicStopping: true,
      topicProgressJob: undefined,
      hasLiveTurn: true,
      stopOp: null,
      nowMs: t0 + 4_000,
    }),
    false,
    '有实时轮且 turnStopping=false 时不被无 job_id 的滞后快照反锁',
  );

  // 跨端停止先到快照且 progress.job_id === liveJob 时正常锁定
  assert.equal(
    K.computeStoppingState({
      running: true,
      topicKey: leadKey,
      liveJob: '19169',
      outbox: [],
      turnStopping: false,
      topicStopping: true,
      topicProgressJob: 19169,
      hasLiveTurn: true,
      stopOp: null,
      nowMs: t0 + 4_000,
    }),
    true,
    '快照明确指向当前新轮 #19169 且 stopping=true 时正常锁定停止按钮',
  );

  // 单调守卫：刚对 #19169 点停时，滞后旧快照 progress.job_id=19167 绝不误清 #19169 的锁定；快照推进到 19170 才收敛
  assert.equal(
    K.computeStoppingState({
      running: true,
      topicKey: leadKey,
      liveJob: '19169',
      outbox: [],
      turnStopping: false,
      topicStopping: false,
      topicProgressJob: 19167,
      hasLiveTurn: true,
      stopOp: { id: 'op-19169', posted: true, job: '19169' },
      stopPhase: 'waiting',
      stopAt: t0,
      nowMs: t0 + 1_000,
    }),
    true,
    '滞后快照 job_id=19167 < 19169 不得误清刚对 #19169 点的停',
  );
  assert.equal(
    K.computeStoppingState({
      running: true,
      topicKey: leadKey,
      liveJob: '',
      outbox: [],
      turnStopping: false,
      topicStopping: false,
      topicProgressJob: 19170,
      hasLiveTurn: false,
      stopOp: { id: 'op-19169', posted: true, job: '19169' },
      stopPhase: 'done',
      stopAt: t0,
      nowMs: t0 + 2_000,
    }),
    false,
    '快照单调推进到 19170 > 19169 时立即解锁旧 stopOp',
  );

  // 过程卡在途乐观停止精准匹配本轮 job_id
  assert.equal(K.matchActiveStopForTurn({ opId: 'o1', targetJobId: '19169', posted: true, phase: 'waiting', at: t0 }, '19169', t0 + 500), true);
  assert.equal(K.matchActiveStopForTurn({ opId: 'o1', targetJobId: '19167', posted: true, phase: 'waiting', at: t0 }, '19169', t0 + 500), false);
  assert.equal(K.matchActiveStopForTurn({ opId: 'o1', targetJobId: '', posted: true, phase: 'waiting', at: t0 }, '19169', t0 + 500), false);
  assert.equal(K.matchActiveStopForTurn({ opId: 'o1', targetJobId: '19169', posted: true, phase: 'failed', at: t0 }, '19169', t0 + 500), false);
  assert.equal(K.matchActiveStopForTurn({ opId: 'o1', targetJobId: '19169', posted: true, phase: 'done', at: t0 }, '19169', t0 + K.STOP_HOLD_MS + 1), false);
});

test('chatTurn / LiveStageBar / topicText：有实时 turn 时以 turn.stopping 为准，绝不被过期快照反灌“正在停…”', () => {
  const now = 1_765_300_000;
  const freshTurn = { job_id: '19169', stopping: false };

  // 快照 job_id 与实时 turn.job_id 不一致 -> 整份过期进度丢弃
  const staleJobProg = TT.resolveTurnLiveProgress(freshTurn, { job_id: 19167, stopping: true, phase: '旧阶段' });
  assert.equal(staleJobProg, undefined);
  assert.equal(TT.progressNote(staleJobProg, now).text, '');

  // 旧版 Bridge 缺 progress.job_id -> 以实时 turn.stopping=false 为准，不反灌“正在停…”
  const legacyStaleProg = TT.resolveTurnLiveProgress(freshTurn, { stopping: true, phase: '新阶段' });
  assert.equal(legacyStaleProg?.stopping, false);
  assert.equal(TT.progressNote(legacyStaleProg, now).text, '');

  // 实时 turn.stopping=true 或命中本轮乐观 stop -> 立刻展示“正在停…”
  const realStoppingProg = TT.resolveTurnLiveProgress({ job_id: '19169', stopping: true }, { job_id: 19169, stopping: false, phase: '收尾' });
  assert.equal(realStoppingProg?.stopping, true);
  assert.equal(TT.progressNote(realStoppingProg, now).text, W.STOPPING_WORD);

  const optStoppingProg = TT.resolveTurnLiveProgress(freshTurn, { job_id: 19169, stopping: false, phase: '跑单测' }, true);
  assert.equal(optStoppingProg?.stopping, true);
  assert.equal(TT.progressNote(optStoppingProg, now).text, W.STOPPING_WORD);

  // LiveStageBar 停止态判定：有实时 turn 时以 turn.stopping 为准，无 turn 时回退快照 progress.stopping
  assert.equal(
    LS.resolveLiveStageStopping({ turn: { job_id: '19169', stopping: false }, liveTopic: { progress: { stopping: true } } }),
    false,
    'LiveStageBar 有实时 turn 且 turn.stopping=false 时不被过期快照 progress.stopping 覆盖',
  );
  assert.equal(
    LS.resolveLiveStageStopping({ turn: { job_id: '19169', stopping: true }, liveTopic: { progress: { stopping: false } } }),
    true,
  );
  assert.equal(
    LS.resolveLiveStageStopping({ stopping: true, turn: { job_id: '19169', stopping: false }, liveTopic: { progress: { stopping: false } } }),
    true,
    '显式乐观 stopping=true 优先',
  );
  assert.equal(
    LS.resolveLiveStageStopping({ turn: null, liveTopic: { progress: { stopping: true } } }),
    true,
    '无实时 turn 时回退快照 progress.stopping',
  );

  // 源码接线守卫
  const useStopSrc = readClient('cv/useStopController.ts');
  assert.match(useStopSrc, /stopOp\?\.posted && \(switchedJob \|\| snapHandedOver\)/u);
  assert.match(useStopSrc, /topicStopping:\s*switchedJob \? false : topic\?\.progress\?\.stopping/u);
  assert.match(useStopSrc, /topicProgressJob:\s*topic\?\.progress\?\.job_id/u);
  const chatTurnSrc = readClient('cv/chatTurn.tsx');
  assert.match(chatTurnSrc, /useTurnOptimisticStopping\(effectiveTopicKey,\s*turn\.job_id,\s*live\)/u);
  assert.match(chatTurnSrc, /resolveTurnLiveProgress\(turn,\s*liveTopic\.progress,\s*turnStopping\)/u);
  assert.match(chatTurnSrc, /<LiveStageBar[\s\S]*?stopping=\{turnStopping\}/u);
  const stageBarSrc = readClient('cv/LiveStageBar.tsx');
  assert.match(stageBarSrc, /resolveLiveStageStopping\(\{\s*stopping,\s*turn,\s*liveTopic\s*\}\)/u);
  assert.match(stageBarSrc, /resolveTurnLiveProgress\(turn,\s*liveTopic\?\.progress,\s*effectiveStopping\)/u);
});

test('T387 turnStreamLogic：切 job 时绝不继承旧 progress.stopping=true，同 job 保留且拒绝更老 job 倒灌', () => {
  const makePage = (progress, turns) => ({
    topic: {
      key: 't1',
      number: 1,
      title: 'T1',
      kind: 'topic',
      project_key: null,
      state: '在做',
      tone: 'running',
      unseen: false,
      updated_at: 100,
      harness: 'agy',
      model: 'neon',
      latest: '',
      latest_role: '',
      round: 2,
      started_at: 90,
      context: null,
      running: null,
      workspace: '',
      project_title: null,
      progress,
    },
    turns,
    cursor: '2026-12-19T00:00:00Z',
    question: null,
    outbox: [],
  });

  // 1) 明确带 progress.job_id=19167 且 stopping=true，SSE 推来排队接棒新轮 #19169
  const pageWithJob = makePage(
    { job_id: 19167, stopping: true, phase: '旧轮收尾', maybe_stuck: true },
    [{ key: 't1:4', seq: 4, role: 'agent', status: 'stopped', body: '已停', job_id: '19167', stopping: true, started_at: 10, ended_at: 20, artifacts: [] }],
  );
  const handed = TSL.applyLiveEventToTurns(pageWithJob, {
    topic_key: 't1',
    turn_seq: 6,
    job_id: '19169',
    live_seq: 1,
    status: 'running',
    live_stage: { code: 'spawning', since: 21 },
    heartbeat_at: 21,
  });
  assert.equal(handed.next?.topic.progress?.job_id, 19169, 'SSE 新轮须更新 topic.progress.job_id');
  assert.equal(handed.next?.topic.progress?.stopping, undefined, '切 job 时绝不得继承旧轮 stopping: true');
  assert.equal(handed.next?.topic.progress?.phase, undefined, '切 job 时清空旧轮过期 phase');
  assert.equal(handed.next?.topic.progress?.maybe_stuck, undefined, '切 job 时清空旧轮 maybe_stuck');
  assert.equal(handed.next?.topic.progress?.live_stage?.code, 'spawning');

  // 2) 兼容旧版 Bridge：prev.topic.progress 缺 job_id 但带 stopping=true，SSE 建新轮 #19169 同样不得继承 stopping=true
  const legacyPage = makePage(
    { stopping: true, phase: '旧版停轮' },
    [{ key: 't1:4', seq: 4, role: 'agent', status: 'stopped', body: '已停', job_id: '19167', started_at: 10, ended_at: 20, artifacts: [] }],
  );
  const legacyHanded = TSL.applyLiveEventToTurns(legacyPage, {
    topic_key: 't1',
    turn_seq: 6,
    job_id: '19169',
    live_seq: 1,
    status: 'running',
    live_stage: { code: 'waiting_ttft', since: 22 },
  });
  assert.equal(legacyHanded.next?.topic.progress?.job_id, 19169);
  assert.equal(legacyHanded.next?.topic.progress?.stopping, undefined, '旧版 Bridge 缺 progress.job_id 时切新轮也不得继承旧 stopping: true');

  // 3) 同一 job #19167 仍在停止收尾中收到增量帧：保留同轮 stopping: true 与 phase
  const sameJobStopping = makePage(
    { job_id: 19167, stopping: true, phase: '收尾中' },
    [{ key: 't1:4', seq: 4, role: 'agent', status: 'running', body: '半截', job_id: '19167', stopping: true, started_at: 10, ended_at: null, artifacts: [] }],
  );
  const sameRes = TSL.applyLiveEventToTurns(sameJobStopping, {
    topic_key: 't1',
    turn_seq: 4,
    job_id: '19167',
    live_seq: 2,
    live_stage: { code: 'settling', since: 25 },
  });
  assert.equal(sameRes.next?.topic.progress?.stopping, true, '同一任务停止期间增量帧须保留 stopping: true');
  assert.equal(sameRes.next?.topic.progress?.phase, '收尾中');
  assert.equal(sameRes.next?.topic.progress?.job_id, 19167);

  // 4) 滞后旧任务 #19167 的晚到 SSE 帧不得倒灌覆盖已推进到 #19169 的 topic.progress
  const newerPage = makePage(
    { job_id: 19169, live_stage: { code: 'streaming', since: 30 } },
    [
      { key: 't1:4', seq: 4, role: 'agent', status: 'running', body: '', job_id: '19167', started_at: 10, ended_at: null, artifacts: [] },
      { key: 't1:6', seq: 6, role: 'agent', status: 'running', body: '新轮', job_id: '19169', started_at: 30, ended_at: null, artifacts: [] },
    ],
  );
  const staleRes = TSL.applyLiveEventToTurns(newerPage, {
    topic_key: 't1',
    turn_seq: 4,
    job_id: '19167',
    live_seq: 9,
    live_stage: { code: 'tool_use', since: 15 },
  });
  assert.equal(staleRes.next?.topic.progress?.job_id, 19169, '滞后旧任务 SSE 帧不得覆盖已推进的新 progress.job_id');
  assert.equal(staleRes.next?.topic.progress?.live_stage?.code, 'streaming');
});
