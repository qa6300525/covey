// T387 回归单测：契约 v63、LiveStage 归一化与长等待阶梯、TurnLiveStore & PG covey_live、
// S1-S5 稳定性加固（syncMeta/per-channel pollCtrl/PendingBubble/304 乐观护栏/fetchMerged/CouncilCard）、
// SSE 3s 探针降级与思考块展开态防 32 窗重置、以及运行中普通话题原子切换。
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/t387-streaming-ux-5x.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { CONTRACT_VERSION, isOutboxKind } from '../shared/api.interface.ts';
import {
  evaluateLongWait,
  formatOverlayBadge,
  liveStageLabel,
  liveStageStepIndex,
  normalizeLiveStageCode,
  parseLiveStage,
} from '../shared/liveStage.ts';
import {
  formatSseFrame,
  formatSsePing,
  LIVE_CAPABILITIES,
  mergeLiveIntoTurn,
  TurnLiveStore,
} from '../server/modules/workbench/workbench.live.logic.ts';
import { PG_CHANNEL_LIVE, WakeHub } from '../server/modules/workbench/workbench.wake.logic.ts';
import { OptimisticGuardStore } from '../client/src/cv/optimisticGuard.ts';
import { applyOptimistic, optimisticTopic } from '../client/src/cv/opTrack.ts';
import { bubbleWords } from '../client/src/cv/opWords.ts';
import {
  ExpandedReasoningStore,
  reasoningSummaryLines,
  stableReasoningBlockKey,
} from '../client/src/cv/reasoningStore.ts';
import {
  applyLiveEventToTurns,
  createSseBreaker,
  SSE_COOLDOWN_MS,
} from '../client/src/hooks/turnStreamLogic.ts';
import { createPollBackoffController } from '../client/src/cv/pollPlan.ts';
import { mergeTopicTurns } from '../client/src/data/roomFloor.ts';
import { canTopicRunningSwitch, topicRunningBlock } from '../client/src/cv/switchConfig.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readSrc = (rel) => readFileSync(join(ROOT, rel), 'utf8');

test('output-only stream and late polls preserve usage until final settlement', () => {
  const turn = { key: 't:1', seq: 1, role: 'agent', job_id: '7641', status: 'running', body: '' };
  const full = { ...turn, live_seq: 1, usage: { input: 1643744, cache_read: 1596854, output: 4524, total: 1648268 } };
  const { record, sseEvent } = new TurnLiveStore().ingest({
    topic_key: 't', turn_seq: 1, job_id: '7641', live_seq: 2, metrics: { output_tokens: 6200 },
  });
  const expected = { ...full.usage, output: 6200, total: 1649944 };
  assert.deepEqual(mergeLiveIntoTurn(full, record).usage, expected);
  const page = applyLiveEventToTurns({ topic: { key: 't' }, turns: [turn] }, sseEvent).next;
  assert.deepEqual(page.turns[0].usage, { output: 6200 });
  const merged = mergeTopicTurns(page.turns, [full], 0);
  assert.deepEqual(merged[0].usage, expected);
  const partial = { ...turn, live_seq: 3, usage: { output: 4524 } };
  assert.deepEqual(mergeTopicTurns(merged, [partial], 0)[0].usage, expected);
  assert.deepEqual(mergeTopicTurns(merged, [{ ...full, status: 'done' }], 0)[0].usage, full.usage);
});

test('T162: polling, SSE reconnect and window rollover show each event once', () => {
  const store = new TurnLiveStore(() => 10000);
  const event = { seq: 1, ts: 10, kind: 'content', text: 'first' };
  const turn = { seq: 5, role: 'agent', status: 'running', body: '', live_events: [event] };
  let page = { topic: { key: 't' }, turns: [turn] };
  for (const [i, events] of [[event], [event, { ...event, seq: 2, text: 'next' }],
    [{ ...event, ts: 11, kind: 'reasoning', text: 'new window' }]].entries()) {
    const { record, sseEvent } = store.ingest({
      topic_key: 't', turn_seq: 5, live_seq: i + 1, delta_events: events,
    }, '', i + 1);
    page = applyLiveEventToTurns(page, sseEvent).next;
    page = applyLiveEventToTurns(page, store.snapshotEvent('t')).next;
    assert.deepEqual(page.turns[0].live_events, events);
    assert.deepEqual(mergeLiveIntoTurn(turn, record).live_events, events);
  }
});

test('v63 契约版本与新增原子操作种类', () => {
  assert.equal(CONTRACT_VERSION, 63);
  assert.equal(isOutboxKind('stop_and_retry'), true);
  assert.equal(isOutboxKind('stop_and_switch'), true);
  assert.deepEqual([...LIVE_CAPABILITIES], ['turn_live', 'sse_v1']);
});

test('LiveStage 统一解析：兼容对象与字符串别名、retry/failover 叠加与长等待 15s/30s/90s 阶梯', () => {
  assert.equal(normalizeLiveStageCode('waiting_model'), 'waiting_ttft');
  assert.equal(normalizeLiveStageCode('thinking'), 'reasoning');
  assert.equal(normalizeLiveStageCode('tool_running'), 'tool_use');
  assert.equal(normalizeLiveStageCode('streaming_text'), 'streaming');
  assert.equal(normalizeLiveStageCode('reading_context'), 'reading_context');

  const fromStr = parseLiveStage('waiting_model', { ttftMs: 1200 });
  assert.equal(fromStr?.code, 'waiting_ttft');
  assert.equal(fromStr?.ttft_ms, 1200);
  assert.equal(liveStageStepIndex('waiting_ttft'), 2);
  assert.match(liveStageLabel(fromStr, 'gemini-4-neon'), /gemini-4-neon/u);

  const fromObj = parseLiveStage({
    code: 'thinking',
    reasoning_chars: 320,
    retry: { attempt: 2, reason: '429 rate limit' },
    failover: { to_model: 'claude-opus' },
  });
  assert.equal(fromObj?.code, 'reasoning');
  assert.equal(liveStageStepIndex('reasoning'), 3);
  assert.match(formatOverlayBadge(fromObj), /第 2 次重试/u);

  const n10 = evaluateLongWait({ stage: fromStr, elapsedSec: 10, quietSec: 10, hasSteps: false, hasStreamingText: false });
  assert.equal(n10.severity, 'none');
  assert.equal(n10.showActions, false);

  const n18 = evaluateLongWait({ stage: fromStr, elapsedSec: 18, quietSec: 18, hasSteps: false, hasStreamingText: false });
  assert.equal(n18.severity, 'info');
  assert.equal(n18.showActions, false);

  const n35 = evaluateLongWait({ stage: fromStr, elapsedSec: 35, quietSec: 35, hasSteps: false, hasStreamingText: false, modelName: 'neon' });
  assert.equal(n35.severity, 'warn');
  assert.equal(n35.showActions, true);
  assert.equal(n35.showDiagnose, false);

  const n95 = evaluateLongWait({ stage: fromStr, elapsedSec: 95, quietSec: 95, hasSteps: false, hasStreamingText: false });
  assert.equal(n95.severity, 'alert');
  assert.equal(n95.showActions, true);
  assert.equal(n95.showDiagnose, true);
});

test('TurnLiveStore：乱序拦截、delta_text_offset 增量拼接、跳段 resync、热态合入与 PG covey_live <160B 信号', () => {
  let now = 10000;
  const store = new TurnLiveStore(() => now);

  const r1 = store.ingest(
    {
      topic_key: 't-1',
      turn_seq: 5,
      live_seq: 1,
      stage: 'waiting_model',
      delta_text_offset: 0,
      delta_text: '你好',
      delta_events: [{ id: 'ev1', ts: 10, kind: 'reasoning', text: '先查日志' }],
      metrics: { output_tokens: 12, tps: 38.5 },
    },
    '',
    100,
  );
  assert.equal(r1.accepted, true);
  assert.equal(r1.stageChanged, true);
  assert.equal(r1.record?.live_stage?.code, 'waiting_ttft');

  // 旧 live_seq 乱序丢弃
  const stale = store.ingest({ topic_key: 't-1', turn_seq: 5, live_seq: 0, delta_text: '旧' }, '', 101);
  assert.equal(stale.accepted, false);

  // 正常续拼
  const r2 = store.ingest(
    {
      topic_key: 't-1',
      turn_seq: 5,
      live_seq: 2,
      stage: 'streaming_text',
      delta_text_offset: 2,
      delta_text: '世界',
      delta_events: [{ id: 'ev1', ts: 10, kind: 'reasoning', text: '先查日志（更新）' }],
    },
    '',
    102,
  );
  assert.equal(r2.accepted, true);
  assert.equal(r2.record?.body, '你好世界');
  assert.equal(r2.record?.events.length, 1);
  assert.equal(r2.record?.events[0].text, '先查日志（更新）');

  // offset 跳段触发 resync 标记
  const gap = store.ingest({ topic_key: 't-1', turn_seq: 5, live_seq: 3, delta_text_offset: 99, delta_text: '!' }, '', 103);
  assert.equal(gap.accepted, true);
  assert.equal(gap.sseEvent?.resync, true);

  // mergeLiveIntoTurn 叠加内存热态
  const merged = mergeLiveIntoTurn(
    { key: 't-1:5', seq: 5, role: 'agent', status: 'running', body: '', job_id: null, started_at: 10, ended_at: null, artifacts: [] },
    store.get('t-1'),
  );
  assert.equal(merged.body, '你好世界!');
  assert.equal(merged.live_seq, 3);
  assert.equal(merged.speed, 38.5);
  assert.equal(merged.usage?.output, 12);

  // SSE 格式化与 PG covey_live 信号 <160B
  assert.match(formatSseFrame('live', { ok: 1 }, '5:3'), /^id: 5:3\nevent: live\ndata: \{"ok":1\}\n\n$/u);
  assert.equal(formatSsePing(12345), ': ping 12345\n\n');

  const wake = new WakeHub();
  const published = [];
  const received = [];
  wake.setExternalPublisher((ch, payload) => published.push({ ch, payload }));
  wake.onLiveWake((sig) => received.push(sig));
  wake.notifyLive({ t: 't-1', seq: 5, lseq: 3, st: 'streaming' });
  assert.equal(published.length, 1);
  assert.equal(published[0].ch, PG_CHANNEL_LIVE);
  assert.ok(Buffer.byteLength(published[0].payload, 'utf8') < 160);
  assert.equal(received.length, 1);
  wake.handleRemoteLive(published[0].payload);
  assert.equal(received.length, 2);
});

test('S4：304 乐观态版本护栏防止 /api/snapshot 304 踩踏回跳，新 ETag 到达后自动释放', () => {
  let now = 5000;
  const guard = new OptimisticGuardStore(() => now);
  const baseSnap = {
    synced_at: '2026-12-17T00:00:00.000Z',
    butler_key: null,
    projects: [],
    questions: [{ token: 'q1', topic_key: 't1', turn_key: null, questions: [], state: 'open', answer: null }],
    topics: [
      {
        key: 't1', number: 1, title: 'T1', kind: 'topic', project_key: null,
        state: '空闲', tone: 'done', unseen: false, updated_at: 100, harness: 'agy', model: 'neon',
        latest: '', latest_role: '', round: 1, started_at: 90, context: null, running: null,
      },
    ],
  };

  // 发 say 触发 0ms 乐观态
  const applied = applyOptimistic(baseSnap, { kind: 'say', topic_key: 't1', payload: { text: 'hello' } });
  assert.ok(applied);
  assert.equal(applied.snap.topics[0].state, '在做');
  assert.equal(applied.snap.topics[0].tone, 'running');
  guard.register(applied.mark, 'W/"snap-v1"');

  // 收到 304 返回旧快照 -> 护栏重叠加，状态不回跳
  const after304 = guard.apply(baseSnap, 'W/"snap-v1"', true);
  assert.equal(after304.topics[0].state, '在做');
  assert.equal(after304.topics[0].tone, 'running');
  assert.equal(guard.size(), 1);

  // 收到新 ETag -> 护栏释放，采纳新服务端快照
  const serverNext = { ...baseSnap, topics: [{ ...baseSnap.topics[0], state: '做完', tone: 'result' }] };
  const afterNewEtag = guard.apply(serverNext, 'W/"snap-v2"', false);
  assert.equal(afterNewEtag.topics[0].state, '做完');
  assert.equal(guard.size(), 0);

  // stop_and_retry 乐观态覆盖
  const retryOpt = optimisticTopic({ kind: 'stop_and_retry', payload: {} }, baseSnap.topics[0], 200);
  assert.equal(retryOpt?.state, '在做');
  assert.equal(retryOpt?.progress?.stopping, false);
});

test('SSE 3s 穿透探测熔断降级 & 增量帧合入 TurnsResponse', () => {
  let now = 1000;
  const breaker = createSseBreaker(() => now);
  assert.equal(breaker.isDegraded(), false);

  // 3s 探针超时 -> 立即熔断 5 分钟
  assert.equal(breaker.noteProbeTimeout(), true);
  assert.equal(breaker.isDegraded(), true);
  now += SSE_COOLDOWN_MS + 1;
  assert.equal(breaker.isDegraded(), false);

  // 60s 内连续 3 次异常 -> 熔断
  assert.equal(breaker.noteError(), false);
  assert.equal(breaker.noteError(), false);
  assert.equal(breaker.noteError(), true);
  assert.equal(breaker.isDegraded(), true);

  breaker.noteConnected();
  assert.equal(breaker.isDegraded(), false);

  // 增量帧合入 TurnsResponse
  const prev = {
    topic: {
      key: 't1', number: 1, title: 'T1', kind: 'topic', project_key: null,
      state: '空闲', unseen: false, updated_at: 1, harness: 'agy', model: 'neon',
      latest: '', latest_role: '', round: 1, started_at: 1, context: null, running: null, workspace: '', project_title: null,
    },
    turns: [
      { key: 't1:2', seq: 2, role: 'agent', status: 'running', body: 'A', job_id: 'j1', started_at: 10, ended_at: null, artifacts: [] },
    ],
    cursor: '2026-12-17T00:00:00Z',
    question: null,
    outbox: [],
  };
  const { next, needResync } = applyLiveEventToTurns(prev, {
    topic_key: 't1',
    turn_seq: 2,
    live_seq: 4,
    live_stage: { code: 'streaming' },
    delta_text_offset: 1,
    delta_text: 'BC',
    metrics: { tps: 52, output_tokens: 80 },
  });
  assert.equal(needResync, false);
  assert.equal(next?.turns[0].body, 'ABC');
  assert.equal(next?.turns[0].live_seq, 4);
  assert.equal(next?.turns[0].speed, 52);
  assert.equal(next?.topic.progress?.live_stage?.code, 'streaming');
  const late = { topic_key: 't1', turn_seq: 2, job_id: 'j1', live_seq: 5, full_text: 'late' };
  const finished = { ...prev, turns: [{ ...prev.turns[0], status: 'done' }] };
  assert.equal(applyLiveEventToTurns(finished, late).next, finished);
  assert.equal(applyLiveEventToTurns(prev, { ...late, job_id: 'other' }).next, prev);
  assert.equal(applyLiveEventToTurns(prev, { ...late, turn_seq: 7596 }).next, prev);
});

test('思考块展开态持久化防 32 窗重置 & 2 行实时滚动摘要', () => {
  const store = new ExpandedReasoningStore();
  const block1 = ['第一步分析数据库索引缺失导致全表扫', '第二步检查 PG NOTIFY 信号负载'];
  const k1 = stableReasoningBlockKey(block1);
  // 追加新思考片段（模拟流式增长或 32 窗滚动后仍同首段），key 保持不变
  const k1Appended = stableReasoningBlockKey([...block1, '第三步验证 SSE 心跳']);
  assert.equal(k1, k1Appended);

  assert.equal(store.isExpanded('turn-42', k1), false);
  store.toggle('turn-42', k1);
  assert.equal(store.isExpanded('turn-42', k1Appended), true);

  const summary = reasoningSummaryLines(['> 第一行思考\n- 第二行思考\n第三行最新思考'], 2, 120);
  assert.deepEqual(summary.lines, ['第二行思考', '第三行最新思考']);
  assert.ok(summary.chars > 10);
});

test('S1/S2/S3/S5 稳定性与普通话题运行中切模型护栏', () => {
  // S1：SyncDot、StaleBarHost、Board 均订阅 useSyncedAt
  assert.match(readSrc('client/src/cv/Head.tsx'), /useSyncedAt\(\)/u);
  assert.match(readSrc('client/src/cv/Shell.tsx'), /useSyncedAt\(\)/u);
  assert.match(readSrc('client/src/cv/Board.tsx'), /useSyncedAt\(\)/u);

  // S2：独立 per-channel 控制器互不清零失败计数
  let t = 10_000;
  const snapCtrl = createPollBackoffController(() => t);
  const turnsCtrl = createPollBackoffController(() => t);
  turnsCtrl.recordFailure();
  turnsCtrl.recordFailure();
  snapCtrl.recordFetchAt(t);
  assert.equal(snapCtrl.getFails(), 0);
  assert.equal(turnsCtrl.getFails(), 2);
  assert.equal(turnsCtrl.interval({ active: true, fastMs: 600 }), 4000);

  // S3：PendingBubble 订阅 useTrackedOp 并处理 timeout/15s 操作入口，bubbleWords 保持 ✓ 已发出 兼容，conv-store 支持 sessionStorage 镜像
  const convSrc = readSrc('client/src/cv/Conversation.tsx');
  assert.match(convSrc, /useTrackedOp\(p\.id\)/u);
  assert.match(convSrc, /timedOut && !doneOrFailed/u);
  assert.match(convSrc, /data-testid="pending-bubble-actions"/u);
  assert.match(readSrc('client/src/lib/conv-store.ts'), /sessionStorage/u);
  const timeoutWord = bubbleWords({ phase: 'sent' }, undefined, { phase: 'timeout', message: '' });
  assert.equal(timeoutWord.text, '✓ 已发出');
  const failedWord = bubbleWords({ phase: 'sent' }, undefined, { phase: 'failed', message: '余额不足' });
  assert.equal(failedWord.tone, 'bad');
  assert.match(failedWord.text, /余额不足/u);

  // S5：fetchMerged 返回后重读缓存；CouncilCard 严格判断 === 'done'
  assert.match(readSrc('client/src/hooks/use-workbench.ts'), /qc\.getQueryData<TurnsResponse>\(turnsKey\(key\)\)\s*\?\?\s*prevBefore/u);
  assert.match(readSrc('client/src/cv/CouncilCard.tsx'), /if \(status === 'done'\)/u);

  // 普通话题运行中原子切换校验
  const D = {
    models: [
      { key: 'agy:neon', harness: 'agy', harness_title: 'Agy', provider: '', provider_title: '自带', label: 'Neon', budgets: [{ value: 'high', text: '高' }], default_budget: 'high', start_budget: 'high', redaction: false, work_modes: [] },
      { key: 'claude:opus', harness: 'claude', harness_title: 'Claude', provider: '', provider_title: '自带', label: 'Opus', budgets: [{ value: 'high', text: '高' }], default_budget: 'high', start_budget: 'high', redaction: true, work_modes: [] },
    ],
    workspaces: [{ name: 'covey', device: '', harnesses: ['agy', 'claude', 'codex'] }],
    run_modes: [{ value: 'direct', text: '原目录' }],
    preselect: { model: 'agy:neon', effort: 'high', work_mode: '', redaction: 'off', workspace: 'covey', run_mode: 'direct' },
  };
  const base = D.preselect;
  assert.equal(topicRunningBlock(D, base, { ...base, model: 'claude:opus' }), '');
  assert.equal(canTopicRunningSwitch(D, base, { ...base, model: 'claude:opus' }, true, false), true);
  assert.equal(canTopicRunningSwitch(D, base, base, true, false), false);
});

test('零跳动根治护栏：_live_seq 隔离、事务提交后 markDone、空 full_text 不闪空、滑窗稳定键与多 box ResizeObserver', async () => {
  // 1) persistNow 不再写 _sync_seq，改用 _live_seq 护栏；NOTIFY 在 persistNow 之后发送
  const liveSvc = readSrc('server/modules/workbench/workbench.live.service.ts');
  assert.doesNotMatch(liveSvc, /'_sync_seq'/u, 'persistNow 不得覆盖 _sync_seq 导致 web-push 被 PG seqGuardExpr 拒收');
  assert.match(liveSvc, /_live_seq/u, 'persistNow 须使用独立 _live_seq 护栏');
  assert.match(liveSvc, /persistNow\(rec\.topic_key\)[\s\S]*?notifyLive/u, '跨 Pod NOTIFY 须在 persistNow 落库后再发送');

  // 2) workbench.sync.service.ts：仅 agent 终态在事务提交后调用 live.markDone，且 INSERT 防跨批僵尸轮
  const syncSvc = readSrc('server/modules/workbench/workbench.sync.service.ts');
  assert.match(syncSvc, /terminalMarks/u, 'sync.service 须收集已提交的 agent 终态再调 markDone');
  assert.match(syncSvc, /row\.role === 'agent' && row\.seq > 0 && \(row\.status === 'done' \|\| row\.status === 'failed' \|\| row\.status === 'stopped'\)/u);
  assert.match(syncSvc, /where not exists \(/u, 'turns 批量写入须阻止已按 last_seq 裁剪的旧批僵尸轮重新 INSERT');

  // 3) TurnLiveStore：运行中 full_text="" 不清空已有非空正文，且不把空 full_text 广播到前端
  const store = new TurnLiveStore(() => 10_000);
  const s1 = store.ingest({ topic_key: 't-empty', turn_seq: 14, job_id: 'j1', live_seq: 1, full_text: '已有流式长文' }, '', 100);
  assert.equal(s1.record?.body, '已有流式长文');
  const s2 = store.ingest({ topic_key: 't-empty', turn_seq: 14, job_id: 'j1', live_seq: 2, full_text: '' }, '', 101);
  assert.equal(s2.record?.body, '已有流式长文', '运行中空 full_text 不得擦除已有非空正文');
  assert.equal(s2.sseEvent?.full_text, undefined, '运行中空 full_text 不得向下游广播清空');

  // 4) applyLiveEventToTurns：空 full_text 不清正文；同 job_id 小幅 turn_seq 迁移（<=8）原位迁移并标 needResync，巨幅 job_id 幽灵仍拒绝；stopped 终态不复活
  const basePage = {
    topic: {
      key: 't1', number: 1, title: 'T1', kind: 'topic', project_key: null,
      state: '在做', unseen: false, updated_at: 1, harness: 'agy', model: 'neon',
      latest: '', latest_role: '', round: 1, started_at: 1, context: null, running: null, workspace: '', project_title: null,
    },
    turns: [
      { key: 't1:14', seq: 14, role: 'agent', status: 'running', body: '已有流式长文', job_id: 'j1', started_at: 10, ended_at: null, artifacts: [] },
    ],
    cursor: '2026-12-17T00:00:00Z',
    question: null,
    outbox: [],
  };
  const emptyRes = applyLiveEventToTurns(basePage, { topic_key: 't1', turn_seq: 14, job_id: 'j1', live_seq: 2, full_text: '' });
  assert.equal(emptyRes.next?.turns[0].body, '已有流式长文', '前端收到空 full_text 不得清空已有正文');

  const shifted = applyLiveEventToTurns(basePage, { topic_key: 't1', turn_seq: 15, job_id: 'j1', live_seq: 3, delta_text_offset: 6, delta_text: '补充' });
  assert.equal(shifted.needResync, true, '同 job_id 小幅 turn_seq 偏移应触发 resync');
  assert.equal(shifted.next?.turns.length, 1, '原位迁移不得造出双运行轮');
  assert.equal(shifted.next?.turns[0].seq, 15);
  assert.equal(shifted.next?.turns[0].key, 't1:15');

  // 4b) 同 job_id 向下小幅 turn_seq 偏移（-1，且目标 seq 尚被 owner 占用）：原位保 seq 更新内容并触发 resync，绝不撞车或静默丢帧
  const downwardPage = {
    ...basePage,
    turns: [
      { key: 't1:277', seq: 277, role: 'owner', status: 'done', body: '汇报下现状', job_id: null, started_at: 9, ended_at: 9, artifacts: [] },
      { key: 't1:278', seq: 278, role: 'agent', status: 'running', body: '进度A', job_id: '8201', started_at: 10, ended_at: null, artifacts: [] },
    ],
  };
  const downShifted = applyLiveEventToTurns(downwardPage, { topic_key: 't1', turn_seq: 277, job_id: '8201', live_seq: 5, full_text: '进度A+更新B' });
  assert.equal(downShifted.needResync, true, '向下小幅 turn_seq 偏移（-1）必须触发 resync');
  assert.equal(downShifted.next?.turns.length, 2, '不得造出双运行轮或吞掉 owner');
  assert.equal(downShifted.next?.turns.find((t) => t.role === 'agent')?.body, '进度A+更新B', '向下偏移时不得丢弃实时正文');
  assert.equal(downShifted.next?.turns.filter((t) => t.seq === 277).length, 1, '目标 seq 被 owner 占用时暂不制造同 seq 碰撞');

  const stoppedPage = { ...basePage, turns: [{ ...basePage.turns[0], status: 'stopped' }] };
  assert.equal(applyLiveEventToTurns(stoppedPage, { topic_key: 't1', turn_seq: 14, job_id: 'j1', live_seq: 4, full_text: '晚到' }).next, stoppedPage, 'stopped 终态不得被晚到 SSE 复活');

  // 5) mergeEvents 拒绝旧时间窗回卷（seq=1 且 incMax < prevMax）
  const winStore = new TurnLiveStore(() => 20_000);
  winStore.ingest({
    topic_key: 't-ev', turn_seq: 5, live_seq: 1,
    delta_events: [
      { seq: 1, ts: 100, kind: 'content', text: 'new-1' },
      { seq: 2, ts: 105, kind: 'content', text: 'new-2' },
    ],
  }, '', 1);
  const rollback = winStore.ingest({
    topic_key: 't-ev', turn_seq: 5, live_seq: 2,
    delta_events: [{ seq: 1, ts: 90, kind: 'content', text: 'old-stale' }],
  }, '', 2);
  assert.equal(rollback.record?.events.length, 2, '旧时间窗回卷不得覆盖更新事件窗');
  assert.equal(rollback.record?.events[1].text, 'new-2');

  // 6) ProcessTimeline：不再使用数组下标 ev-${idx} 作为 key
  const ptSrc = readSrc('client/src/cv/ProcessTimeline.tsx');
  assert.doesNotMatch(ptSrc, /id:\s*`ev-\$\{idx\}-/u, 'ProcessTimeline 禁止使用数组下标构造 live_events key');
  assert.doesNotMatch(ptSrc, /id:\s*`r-tail-\$\{groups\.length\}`/u, 'ProcessTimeline 尾思考组禁止依赖 groups.length');

  // 7) observeResize：同一元素分别按 content-box 和 border-box 订阅时各自独立生效
  const fw = await import('../client/src/cv/feedWindow.ts');
  const prevRo = globalThis.ResizeObserver;
  const prevRaf = globalThis.requestAnimationFrame;
  const prevCaf = globalThis.cancelAnimationFrame;
  const observedBoxes = [];
  globalThis.ResizeObserver = class MultiBoxRO {
    constructor(cb) { this.cb = cb; }
    observe(el, opts) { observedBoxes.push({ el, box: opts?.box ?? 'content-box' }); }
    unobserve() {}
    disconnect() {}
  };
  globalThis.requestAnimationFrame = (fn) => { fn(); return 1; };
  globalThis.cancelAnimationFrame = () => {};
  try {
    const colEl = { id: 'col' };
    const off1 = fw.observeResize(colEl, () => {});
    const off2 = fw.observeResize(colEl, () => {}, { box: 'border-box' });
    assert.deepEqual(observedBoxes.map((x) => x.box), ['content-box', 'border-box'], '同元素 border-box 订阅不得被先到的 content-box 吞掉');
    assert.equal(fw.sharedResizeObserverCount(), 2);
    off1();
    off2();
    assert.equal(fw.sharedResizeObserverCount(), 0);
  } finally {
    if (prevRo === undefined) delete globalThis.ResizeObserver; else globalThis.ResizeObserver = prevRo;
    if (prevRaf === undefined) delete globalThis.requestAnimationFrame; else globalThis.requestAnimationFrame = prevRaf;
    if (prevCaf === undefined) delete globalThis.cancelAnimationFrame; else globalThis.cancelAnimationFrame = prevCaf;
  }
});
