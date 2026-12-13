// W50 v3 · UP-04：失败卡展示“前面做的 N 步保留着”与报错号，并严保 IMP-006 agy 中文重登指引不被盖掉。跑：npm run test:up04-failure-web
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as FM from '../client/src/cv/failureMeta.ts';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(ROOT, rel), 'utf8');

test('UP-04：准确解析“前面做的 N 步保留着”与“报错号”，保留完整原因和下一步指引', () => {
  const f = {
    title: '这一轮没做完（主任务中途出错），前面做的 6 步保留着；可以在新会话里接着做，或先看原因',
    detail: '主任务中途出错了；Antigravity 原话：INVALID_ARGUMENT (code 400)；报错号 6105fd4f-a282-440a-954d-0e9139635948-3017',
  };
  const s = FM.formatFailureSummary(f);
  assert.equal(s.head, '这一轮没做完（主任务中途出错），前面做的 6 步保留着');
  assert.equal(s.rest, '可以在新会话里接着做，或先看原因');
  assert.equal(s.keptSteps, 6);
  assert.equal(s.errorId, '6105fd4f-a282-440a-954d-0e9139635948-3017');
  assert.equal(s.isAgyRelogin, false);
});

test('UP-04：无步数、无报错号及 detail 仅含报错号的边界处理', () => {
  const noStep = FM.formatFailureSummary({
    title: '这一轮没做完（主任务中途出错），已做的部分保留着；可以在新会话里接着做，或先看原因',
    detail: '报错号 req_20261213_abc',
  });
  assert.equal(noStep.keptSteps, null);
  assert.equal(noStep.errorId, 'req_20261213_abc');

  const plain = FM.formatFailureSummary({
    title: '这一轮没有成功；可以接着做，或先看原因',
    detail: '超时退出',
  });
  assert.equal(plain.keptSteps, null);
  assert.equal(plain.errorId, '');
});

test('IMP-006 护栏：Antigravity 中文重登指引完整保留不被覆盖', () => {
  const relogin = {
    title: 'Antigravity 登录已失效，本轮无法执行；请在本机终端运行 agy 重新登录，再重试或先换个模型接着做',
    detail: 'authentication_error；报错号 auth_9981',
  };
  const s = FM.formatFailureSummary(relogin);
  assert.equal(s.isAgyRelogin, true);
  assert.equal(s.head, 'Antigravity 登录已失效，本轮无法执行');
  assert.equal(s.rest, '请在本机终端运行 agy 重新登录，再重试或先换个模型接着做');
  assert.equal(s.keptSteps, null);
  assert.equal(s.errorId, 'auth_9981');
});

test('UP-04：Timeline/TopicOverview/Board 全部接入，且看板保留 agy 重登完整指引', () => {
  const tl = readWeb('client/src/cv/Timeline.tsx');
  assert.match(tl, /formatFailureSummary\(failure\)/u);
  assert.match(tl, /data-testid="failure-kept-steps"/u);
  assert.match(tl, /data-testid="failure-error-id"/u);
  assert.match(tl, /data-agy-relogin=/u);

  const ov = readWeb('client/src/cv/TopicOverview.tsx');
  assert.match(ov, /formatFailureSummary\(/u);
  assert.match(ov, /data-testid="overview-failure-error-id"/u);

  const bd = readWeb('client/src/cv/Board.tsx');
  assert.match(bd, /formatFailureSummary\(f\)/u);
  assert.match(bd, /fSummary\.isAgyRelogin && fSummary\.rest/u);
  assert.match(bd, /data-testid="board-failure-error-id"/u);
});
