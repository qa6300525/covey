// 网页乐观操作的纯核心（client/src/data/opCore.ts、topicSeen.ts）对着 Lean 模型导出的用例逐条核对。
// 用例由 formal/CoveyFormal/WebOps.lean 导出到 tests/golden/formal/web_ops.json（python3 -B scripts/formal_check.py --write），
// 不手改；模型和代码对不上时，没打算改规则就照模型改代码（formal/README.md「日常同步」）。
// 只读这两个文件、不装 npm 包也能跑（Formal models 工作流就这样跑）。跑：npm run test:formal-ops
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ANSWER_RUNNING_HOLD_MS, DONE_HOLD_MS, OP_EVENTS, OP_PHASES, PENDING_OP_TTL_MS, nextPhase, overlayFresh, retainOp } from '../client/src/data/opCore.ts';
import { seenCovers } from '../client/src/data/topicSeen.ts';

const GOLDEN = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'tests', 'golden', 'formal', 'web_ops.json');
const cases = JSON.parse(readFileSync(GOLDEN, 'utf8'));
const NOW = 1_800_000_000_000;

/** 用例里的时间是“过了多久”：换成这条操作的时刻 */
const aged = (phase, age, doneAge) => ({ phase, createdAt: NOW - age, updatedAt: NOW - doneAge, doneAt: NOW - doneAge });

test('阶段转移表：每个阶段收到每种消息后的阶段和模型一样，阶段和消息一个不多一个不少', () => {
  assert.equal(cases.step.length, OP_PHASES.length * OP_EVENTS.length);
  assert.deepEqual([...new Set(cases.step.map(([p]) => p))].sort(), [...OP_PHASES].sort());
  assert.deepEqual([...new Set(cases.step.map(([, e]) => e))].sort(), [...OP_EVENTS].sort());
  for (const [phase, ev, want] of cases.step) assert.equal(nextPhase(phase, ev), want, `${phase} + ${ev}`);
});

test('最多三条消息的每种先后（含重复、乱序）走完以后的阶段和模型一样', () => {
  assert.ok(cases.runs.length > 700);
  for (const [phase, events, want] of cases.runs) {
    assert.equal(events.reduce(nextPhase, phase), want, `${phase} → ${events.join(' → ')}`);
  }
});

test('对账去留、叠不叠到视图上：正常 1 分钟、答题运行中 10 分钟与 24 小时三档时限前后一毫秒都和模型一样', () => {
  const extHold = Math.max(...cases.retain.map(([, , d]) => d));
  const ttl = Math.max(...cases.retain.map(([, a]) => a));
  assert.ok(cases.retain.some(([, , d, , ext]) => !ext && d === DONE_HOLD_MS), '模型覆盖正常办好保留时长 DONE_HOLD_MS');
  assert.equal(extHold, ANSWER_RUNNING_HOLD_MS, '模型的答题运行中办好保留时长就是 ANSWER_RUNNING_HOLD_MS');
  assert.equal(ttl, PENDING_OP_TTL_MS, '模型的 24 小时就是 PENDING_OP_TTL_MS');
  for (const [phase, age, doneAge, converged, extended, want] of cases.retain) {
    assert.equal(retainOp(aged(phase, age, doneAge), NOW, converged, extended), want, `retain ${phase} ${age} ${doneAge} ${converged} ${extended}`);
  }
  for (const [phase, age, doneAge, extended, want] of cases.fresh) {
    assert.equal(overlayFresh(aged(phase, age, doneAge), NOW, extended), want, `fresh ${phase} ${age} ${doneAge} ${extended}`);
  }
});

test('已读意图盖不盖得住现在这一版结果：和模型一样（新一轮、另一个任务都盖不住）', () => {
  for (const [[round, latest, updated], [iRound, iLatest, iUpdated], want] of cases.covers) {
    const t = { round, latest_job_id: latest, updated_at: updated };
    const intent = { round: iRound, latestId: iLatest, updatedAt: iUpdated, token: '', t: 0 };
    assert.equal(seenCovers(t, intent), want, JSON.stringify({ t, intent }));
  }
});
