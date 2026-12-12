// 数据约定 v94（covey docs/web.md 网页签）：Covey 推的 settings 条目 browser 怎么理，发件 browser_op 的校验。跑：npm run test:browser
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as B from '../server/modules/workbench/workbench.browser.ts';
import { CONTRACT_VERSION, OUTBOX_KINDS, SETTINGS_KEYS, isOutboxKind, isSettingsKey } from '../shared/api.interface.ts';

const TOPIC = 'a'.repeat(32);

test('网页认得新的发件 browser_op 和设置条目 browser，契约到 v94', () => {
  assert.ok(OUTBOX_KINDS.includes('browser_op') && isOutboxKind('browser_op'));
  assert.ok(SETTINGS_KEYS.includes('browser') && isSettingsKey('browser'));
  assert.ok(CONTRACT_VERSION >= 94);
});

test('browser 条目：会话照理、四态之外当你在看、坏的会话和坏的帧丢掉', () => {
  const data = B.browserOf({
    on: true,
    live: { port: 18766, on: true, host: 'dev', ssh: 'ssh -N -L 18766:127.0.0.1:18766 dev', origins: ['https://x.example'] },
    sessions: [
      {
        topic_key: TOPIC, url: 'https://a.example/', title: '登录', control: 'need_human', drive: 'harness',
        requests: [{ id: 'ab12cd34', kind: 'handoff', reason: '扫码登录' }, { id: 'bad id', kind: 'handoff', reason: 'x' }],
        warned: false, returns_in: 30, ticket: 't'.repeat(32), ticket_expires_at: 1800000000, viewers: 1, watched: true,
        frame: { image_id: 'f'.repeat(32), w: 1280, h: 800, at: 1.5 },
      },
      { topic_key: TOPIC.replace('a', 'b'), control: 'flying', drive: 'pilot', frame: { image_id: 'not-hex' } },
      { topic_key: '../etc', control: 'human' },
    ],
  });
  assert.equal(data.on, true);
  assert.equal(data.live.port, 18766);
  assert.equal(data.sessions.length, 2);
  const [one, two] = data.sessions;
  assert.equal(one.control, 'need_human');
  assert.deepEqual(one.requests, [{ id: 'ab12cd34', kind: 'handoff', reason: '扫码登录' }]);
  assert.deepEqual(one.request, one.requests[0]);
  assert.equal(one.returns_in, null, '没提醒过时没有倒数');
  assert.equal(one.frame.image_id, 'f'.repeat(32));
  assert.equal(two.control, 'watching');
  assert.equal(two.drive, 'free');
  assert.equal(two.frame, null);
  assert.equal(B.browserOf('nope'), undefined);
  assert.equal(B.browserOf({ sessions: [] }).live, null);
});

test('browser_op：要 topic_key、不带 project_key，动作、事件、附言长度和回答都核', () => {
  const ok = (payload) => B.browserOpShape(payload, TOPIC, '');
  assert.deepEqual(ok({ action: 'watch' }), { action: 'watch' });
  assert.deepEqual(ok({ action: 'takeover' }), { action: 'takeover' });
  assert.deepEqual(ok({ action: 'release', note: '登好了' }), { action: 'release', note: '登好了' });
  assert.deepEqual(ok({ action: 'answer', request: 'ab12cd34', decision: 'approve' }),
    { action: 'answer', request: 'ab12cd34', decision: 'approve', note: '' });
  const input = ok({ action: 'input', takeover: true, events: [{ type: 'click', x: 1, y: 2 }, { type: 'text', text: '中文' }] });
  assert.equal(input.action, 'input');
  assert.equal(input.takeover, true);
  assert.equal(input.events.length, 2);
  assert.ok('error' in B.browserOpShape({ action: 'watch' }, '', ''));
  assert.ok('error' in B.browserOpShape({ action: 'watch' }, TOPIC, 'p1'));
  assert.ok('error' in ok({ action: 'drive' }));
  assert.ok('error' in ok({ action: 'watch', extra: 1 }));
  assert.ok('error' in ok({ action: 'release', note: '字'.repeat(501) }));
  assert.ok('error' in ok({ action: 'answer', request: 'ab12cd34', decision: 'maybe' }));
  assert.ok('error' in ok({ action: 'answer', request: '', decision: 'deny' }));
  assert.ok('error' in ok({ action: 'input', events: [] }));
  assert.ok('error' in ok({ action: 'input', events: [{ type: 'eval', js: '1' }] }));
  assert.ok('error' in ok({ action: 'input', events: [{ type: 'text', text: 'x'.repeat(5001) }] }));
  assert.ok('error' in ok({ action: 'input', events: Array.from({ length: 51 }, () => ({ type: 'move' })) }));
});
