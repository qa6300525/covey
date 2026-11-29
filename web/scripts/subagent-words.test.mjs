// 子 Agent 的说法：只有子 Agent 在做时话题怎么说（第 17 条）、停住的原因和时限（第 18 条）。跑：npm run test:subagent
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as W from '../client/src/cv/subagentWords.ts';

test('旧 Bridge 不推 v37 字段：没有子 Agent 在做，也不算只有子 Agent', () => {
  assert.equal(W.liveSubagents({}), 0);
  assert.equal(W.liveSubagents(undefined), 0);
  assert.equal(W.onlySubagents({}), false);
  assert.equal(W.onlySubagents(null), false);
});

test('只有子 Agent 在做：要 Bridge 说 subagents_only，且真有在做的', () => {
  assert.equal(W.onlySubagents({ subagents_only: true, subagents_live: 2 }), true);
  assert.equal(W.onlySubagents({ subagents_only: true, subagents_live: 0 }), false);
  assert.equal(W.onlySubagents({ subagents_only: false, subagents_live: 2 }), false);
  assert.equal(W.onlySubagents({ subagents_live: 2 }), false);
});

test('页面已经看到主模型在跑（快照晚到）：不算只有子 Agent', () => {
  assert.equal(W.onlySubagents({ subagents_only: true, subagents_live: 1 }, true), false);
});

test('子 Agent 个数：坏值当 0，小数取整', () => {
  assert.equal(W.liveSubagents({ subagents_live: -1 }), 0);
  assert.equal(W.liveSubagents({ subagents_live: Number.NaN }), 0);
  assert.equal(W.liveSubagents({ subagents_live: 2.7 }), 2);
  assert.equal(W.liveSubagentsText(3), '3 个子 Agent 在做');
});

test('停住了跟原因；认不出的错误码、被停掉的、做完的都不写原因', () => {
  assert.equal(W.subagentPillText('停住了', { status: 'failed', end_reason: 'timeout' }), '停住了 · 超时');
  assert.equal(W.subagentPillText('停住了', { status: 'failed', end_reason: 'rate_limited' }), '停住了 · 限流');
  assert.equal(W.subagentPillText('停住了', { status: 'failed', end_reason: 'server_fault' }), '停住了 · 模型服务出错');
  assert.equal(W.subagentPillText('停住了', { status: 'failed', end_reason: 'error' }), '停住了 · 运行出错');
  assert.equal(W.subagentPillText('停住了', { status: 'failed', end_reason: 'something_new' }), '停住了');
  assert.equal(W.subagentPillText('停住了', { status: 'failed' }), '停住了');
  assert.equal(W.subagentPillText('已停止', { status: 'interrupted', end_reason: 'timeout' }), '已停止');
  assert.equal(W.subagentPillText('做完', { status: 'completed', end_reason: 'timeout' }), '做完');
});

test('时限：分钟、整小时、不足一分钟；没有或坏值不写', () => {
  assert.equal(W.timeLimitText({ time_limit: 900 }), '限时 15 分钟');
  assert.equal(W.timeLimitText({ time_limit: 5400 }), '限时 90 分钟');
  assert.equal(W.timeLimitText({ time_limit: 7200 }), '限时 2 小时');
  assert.equal(W.timeLimitText({ time_limit: 20 }), '限时 20 秒');
  assert.equal(W.timeLimitText({}), '');
  assert.equal(W.timeLimitText({ time_limit: 0 }), '');
  assert.equal(W.timeLimitText({ time_limit: Number.NaN }), '');
});
