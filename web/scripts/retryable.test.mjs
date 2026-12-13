// 请求出错了值不值得再试（T86 体检 #27b）：4xx 不再试，408、429、5xx、断网再试。跑：npm run test:retry
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { retryable, statusOf } from '../client/src/cv/retryable.ts';

const http = (status) => Object.assign(new Error(`HTTP ${status}`), { response: { status } });

test('4xx 不再试，408 和 429 除外', () => {
  for (const s of [400, 401, 403, 404, 409, 413, 415, 422]) assert.equal(retryable(http(s)), false, String(s));
  assert.equal(retryable(http(408)), true);
  assert.equal(retryable(http(429)), true);
});

test('5xx 和没有响应的（断网、超时）再试', () => {
  for (const s of [500, 502, 503, 504]) assert.equal(retryable(http(s)), true, String(s));
  assert.equal(retryable(new Error('Network Error')), true);
  assert.equal(retryable(undefined), true);
  assert.equal(retryable(null), true);
});

test('状态码：取 response.status，取不到是 0', () => {
  assert.equal(statusOf(http(413)), 413);
  assert.equal(statusOf({ response: { status: '500' } }), 0);
  assert.equal(statusOf({}), 0);
});
