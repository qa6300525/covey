// W52 Wave 6 FEAT-044 单测：首包误报/同步滞后提示、waitText 向下取整、60s 游标重叠、T387 SSE 首包优先与 W51 零回归
// 跑：cd web && node --import ./scripts/alias.mjs --test scripts/feat044-first-output-sync-delay.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';
import { drizzle } from 'drizzle-orm/pglite';

import { CONTRACT_VERSION } from '../shared/api.interface.ts';
import { waitText } from '../client/src/cv/lib.ts';
import {
  hasLiveTurnOutput,
  latestLiveActivityAt,
  liveCardPresentation,
  POST_OUTPUT_GENERATING_LABEL,
  PRE_OUTPUT_WAIT_LABEL,
  resolveSnapshotSyncDelay,
  resolveTurnLiveProgress,
  resolveTurnLiveRunning,
} from '../client/src/cv/topicText.ts';
import {
  getSnapshotUpdatedAt,
  resetSyncMeta,
  setSnapshotUpdatedAt,
  reconcileSnapshotWithSyncMeta,
} from '../client/src/lib/syncMeta.ts';

const require = createRequire(import.meta.url);
const { SCHEMA } = require('../dist-selfhost/server/selfhost/schema.js');
const { progressOf } = require('../dist-selfhost/server/modules/workbench/workbench.v4.js');
const {
  CURSOR_OVERLAP_S,
  runningNow,
  WorkbenchQueryService,
} = require('../dist-selfhost/server/modules/workbench/workbench.query.service.js');

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readClient = (rel) => readFileSync(join(ROOT, 'client', 'src', rel), 'utf8');

test('FEAT-044: 契约版本保持 v63，waitText 向下取整与 fmtDur 同口径防穿帮', () => {
  assert.equal(CONTRACT_VERSION, 63);
  assert.equal(waitText(0), '1 分钟');
  assert.equal(waitText(59), '1 分钟');
  assert.equal(waitText(119), '1 分钟');
  assert.equal(waitText(120), '2 分钟');
  assert.equal(waitText(179), '2 分钟');
  assert.equal(waitText(180), '3 分钟');
  assert.equal(waitText(3600), '1 小时');
  assert.equal(waitText(3660), '1 小时 1 分钟');
  assert.equal(waitText(86400), '1 天');
  assert.equal(waitText(86400 + 7200), '1 天 2 小时');
});

test('FEAT-044: hasLiveTurnOutput 与 latestLiveActivityAt（T387 SSE 实时首包优先于轮询快照）', () => {
  // 纯首包前等待（无任何输出信号）
  assert.equal(
    hasLiveTurnOutput({
      turn: { status: 'running', job_id: '101', started_at: 1000, body: '' },
      progress: { job_id: 101, last_activity_at: 1005 },
      running: { step_label: '', step_kind: '', plan_done: 0, plan_total: 0, started_at: 1000, job_id: '101' },
    }),
    false,
  );

  // T387 SSE 实时首字/思考/stage 立即识别为已有输出（即使快照 progress/running 尚未追上）
  assert.equal(hasLiveTurnOutput({ turn: { status: 'running', job_id: '101', ttft_ms: 820, body: '' } }), true);
  assert.equal(
    hasLiveTurnOutput({ turn: { status: 'running', job_id: '101', live_events: [{ ts: 1005, kind: 'reasoning', text: '分析中' }], body: '' } }),
    true,
  );
  assert.equal(
    hasLiveTurnOutput({ turn: { status: 'running', job_id: '101', live_stage: { code: 'reasoning' }, body: '' } }),
    true,
  );

  // 后端 first_output / has_steps / total_steps / running.has_output 均识别为已有输出
  assert.equal(hasLiveTurnOutput({ turn: { status: 'running', job_id: '101', first_output: 1010, body: '' } }), true);
  assert.equal(hasLiveTurnOutput({ turn: { status: 'running', job_id: '101', has_steps: true, body: '' } }), true);
  assert.equal(hasLiveTurnOutput({ progress: { job_id: 101, first_output: 1012 } }), true);
  assert.equal(hasLiveTurnOutput({ running: { step_label: '', step_kind: '', plan_done: 0, plan_total: 0, started_at: 1000, has_output: true } }), true);

  assert.equal(
    latestLiveActivityAt({
      turn: { heartbeat_at: 1090, last_activity_at: 1050, first_output: 1010 },
      progress: { last_activity_at: 1060 },
      running: { step_label: '', step_kind: '', plan_done: 0, plan_total: 0, started_at: 1000, last_activity_at: 1070 },
    }),
    1090,
  );
});

test('FEAT-044: 快照同步滞后时改报延迟而非误累加“仍未收到首包”，终态永不误报', () => {
  const now = 1_765_400_500;
  const staleSyncedIso = new Date((now - 240) * 1000).toISOString();
  const freshMs = (now - 10) * 1000;

  const delay = resolveSnapshotSyncDelay({
    snapLive: true,
    syncedAt: staleSyncedIso,
    snapshotUpdatedAt: freshMs,
    now,
  });
  assert.equal(delay.delayed, true);
  assert.match(delay.text, /状态同步延迟，最后更新于/u);

  // 同步滞后时不误累加“仍未收到首包”，且不亮橙色 stuck
  const delayedCard = liveCardPresentation({
    stopping: false,
    note: null,
    hasOutput: false,
    startedAt: now - 300,
    now,
    snapLive: true,
    syncedAt: staleSyncedIso,
    snapshotUpdatedAt: freshMs,
    turnStatus: 'running',
  });
  assert.equal(delayedCard.headline, PRE_OUTPUT_WAIT_LABEL);
  assert.match(delayedCard.waitSub, /状态同步延迟/u);
  assert.doesNotMatch(delayedCard.waitSub, /仍未收到首包/u);
  assert.equal(delayedCard.stuck, false);

  // 同步新鲜且真实无首包超 3 分钟 -> 正常提示“已静默 3 分钟，仍未收到首包”
  const realQuietCard = liveCardPresentation({
    stopping: false,
    note: null,
    hasOutput: false,
    startedAt: now - 195,
    now,
    snapLive: true,
    syncedAt: new Date((now - 5) * 1000).toISOString(),
    snapshotUpdatedAt: freshMs,
    turnStatus: 'running',
  });
  assert.equal(realQuietCard.waitSub, '已静默 3 分钟，仍未收到首包');
  assert.equal(realQuietCard.stuck, true);

  // 已有输出后不再误报首包等待
  const postOutCard = liveCardPresentation({
    stopping: false,
    note: null,
    hasOutput: true,
    startedAt: now - 300,
    now,
    snapLive: true,
    syncedAt: new Date((now - 5) * 1000).toISOString(),
    snapshotUpdatedAt: freshMs,
    turnStatus: 'running',
  });
  assert.equal(postOutCard.headline, POST_OUTPUT_GENERATING_LABEL);
  assert.equal(postOutCard.waitSub, '');
  assert.equal(postOutCard.stuck, false);

  // 终态轮次永不误报
  const endedCard = liveCardPresentation({
    stopping: false,
    note: null,
    hasOutput: false,
    startedAt: now - 600,
    now,
    snapLive: true,
    turnStatus: 'done',
  });
  assert.equal(endedCard.headline, '');
  assert.equal(endedCard.waitSub, '');
});

test('FEAT-044: 收紧空 job_id 与过期时间戳的跨轮 progress / running 匹配', () => {
  // 空 job_id 轮次拒接快照进度与 running 摘要
  assert.equal(resolveTurnLiveProgress({ job_id: null, stopping: false }, { job_id: 201, phase: '旧' }), undefined);
  assert.equal(resolveTurnLiveRunning({ job_id: '' }, { step_label: '旧步', step_kind: 'read', plan_done: 0, plan_total: 0, started_at: 1000, job_id: '201' }), undefined);

  // 缺 job_id 的旧快照若活动早于本轮启动超 10s 则丢弃
  assert.equal(
    resolveTurnLiveProgress({ job_id: '202', stopping: false, started_at: 2000 }, { last_activity_at: 1980, phase: '旧' }),
    undefined,
  );
  assert.ok(
    resolveTurnLiveProgress({ job_id: '202', stopping: false, started_at: 2000 }, { last_activity_at: 1998, phase: '当前' }),
  );

  // running 摘要按 job_id 与启动时间对齐
  assert.equal(
    resolveTurnLiveRunning({ job_id: '202', started_at: 2000 }, { step_label: '旧步', step_kind: 'read', plan_done: 0, plan_total: 0, started_at: 1900 }),
    undefined,
  );
  assert.equal(
    resolveTurnLiveRunning({ job_id: '202', started_at: 2000 }, { step_label: '新步', step_kind: 'read', plan_done: 0, plan_total: 0, started_at: 2001, job_id: '202' })?.step_label,
    '新步',
  );
});

test('FEAT-044: syncMeta.ts 维护 snapshotUpdatedAt（5s 节流）并严保结构共享零重绘', () => {
  resetSyncMeta();
  assert.equal(getSnapshotUpdatedAt(), 0);
  setSnapshotUpdatedAt(10_000);
  assert.equal(getSnapshotUpdatedAt(), 10_000);
  setSnapshotUpdatedAt(12_000);
  assert.equal(getSnapshotUpdatedAt(), 10_000, '5 秒内节流不惊动订阅');
  setSnapshotUpdatedAt(15_000);
  assert.equal(getSnapshotUpdatedAt(), 15_000);

  const s1 = reconcileSnapshotWithSyncMeta(undefined, {
    synced_at: '2026-12-27T00:00:00Z',
    topics: [{ key: 't1', title: '测试', state: '在做', updated_at: 100 }],
    projects: [],
    questions: [],
    butler_key: 'b1',
  });
  const s2 = reconcileSnapshotWithSyncMeta(s1, {
    synced_at: '2026-12-27T00:00:05Z',
    topics: [{ key: 't1', title: '测试', state: '在做', updated_at: 100 }],
    projects: [],
    questions: [],
    butler_key: 'b1',
  });
  assert.equal(s2, s1, '仅 synced_at 变更时保持对象引用不变（零全站重绘）');
});

test('FEAT-044: 服务端 progressOf / runningNow / turnView 透传字段与 room() 60s 游标重叠防边界漏行', async (t) => {
  assert.equal(CURSOR_OVERLAP_S, 60);
  const p = progressOf({ job_id: 99, first_output: 1700000100, has_steps: true, last_activity_at: 1700000120 });
  assert.equal(p?.first_output, 1700000100);
  assert.equal(p?.has_steps, true);

  const rn = runningNow({ job_id: '99', started_at: 1700000050, first_output: 1700000100, has_steps: true, last_activity_at: 1700000120, steps: [] }, false);
  assert.equal(rn.job_id, '99');
  assert.equal(rn.first_output, 1700000100);
  assert.equal(rn.has_steps, true);
  assert.equal(rn.has_output, true);

  const pg = new PGlite();
  t.after(() => pg.close());
  await pg.exec(SCHEMA.join(';\n'));
  const db = drizzle(pg);
  const svc = new WorkbenchQueryService(db);

  const butler = 'butler_overlap_test';
  await pg.query(
    `insert into topics(key, title, state, updated_at, data) values ($1, '管家', '在做', 1700000120, $2::jsonb)`,
    [butler, JSON.stringify({ kind: 'butler', tone: 'running', progress: { job_id: 99, first_output: 1700000100, has_steps: true } })],
  );
  await pg.query(
    `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values
      ($1, $3, 1, 'agent', 'running', '已有正文', $4::jsonb, now() - interval '30 seconds'),
      ($2, $3, 2, 'agent', 'done', '刚落盘行', $5::jsonb, now() - interval '10 seconds')`,
    [
      `${butler}:1`,
      `${butler}:2`,
      butler,
      JSON.stringify({ job_id: '99', started_at: 1700000050, first_output: 1700000100, last_activity_at: 1700000120, has_steps: true, total_steps: 4 }),
      JSON.stringify({ job_id: '98', started_at: 1700000010, ended_at: 1700000040 }),
    ],
  );

  const first = await svc.room(null, { limit: 40 }, null);
  assert.ok(first.cursor, '首屏分页返回游标');
  const cursorAgeMs = Date.now() - Date.parse(first.cursor);
  assert.ok(cursorAgeMs >= 50_000 && cursorAgeMs <= 90_000, `首屏游标应回退约 60s 重叠，实际 ${cursorAgeMs}ms`);

  // 验证 turnView 透传 first_output / last_activity_at / has_steps / total_steps
  const liveTurn = first.turns.find((t) => t.key === `${butler}:1`);
  assert.equal(liveTurn?.first_output, 1700000100);
  assert.equal(liveTurn?.last_activity_at, 1700000120);
  assert.equal(liveTurn?.has_steps, true);
  assert.equal(liveTurn?.total_steps, 4);

  // 并发事务在 cursor_at 后、但比上一轮最晚行更早（now - 45s）提交的行，增量游标 60s 重叠可完整捞回不漏行
  await pg.query(
    `insert into turns(key, topic_key, seq, role, status, body, data, _updated_at) values
      ($1, $2, 3, 'agent', 'done', '边界并发提交行', $3::jsonb, now() - interval '45 seconds')`,
    [`${butler}:3`, butler, JSON.stringify({ job_id: '97', started_at: 1700000005, ended_at: 1700000009 })],
  );
  const inc = await svc.room(first.cursor, {}, null);
  assert.ok(inc.turns.some((t) => t.key === `${butler}:3`), '60s 游标重叠应捞回并发边界提交行');

  // 快照 runningNow 与 progressOf 透传验证
  const snap = await svc.snapshot();
  const bTopic = snap.topics.find((t) => t.key === butler);
  assert.equal(bTopic?.progress?.first_output, 1700000100);
  assert.equal(bTopic?.progress?.has_steps, true);
  assert.equal(bTopic?.running?.job_id, '99');
  assert.equal(bTopic?.running?.has_steps, true);
  assert.equal(bTopic?.running?.has_output, true);
});

test('FEAT-044: LiveStageBar 与 chatTurn 接线守卫（保 T387 6 段进度条与 SSE 优先、W51 停止隔离）', () => {
  const bar = readClient('cv/LiveStageBar.tsx');
  assert.match(bar, /STAGE_TRACK/u);
  assert.match(bar, /resolveLiveStageStopping/u);
  assert.match(bar, /hasLiveTurnOutput/u);
  assert.match(bar, /resolveSnapshotSyncDelay/u);
  assert.match(bar, /sseMode === 'sse'/u);

  const ct = readClient('cv/chatTurn.tsx');
  assert.match(ct, /useSyncedAt\(live\)/u);
  assert.match(ct, /useSnapshotUpdatedAt\(live\)/u);
  assert.match(ct, /resolveTurnLiveRunning\(turn,\s*liveTopic\.running\)/u);
});
