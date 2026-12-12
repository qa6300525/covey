import assert from 'node:assert/strict';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

const baseRow = {
  key: 'abcdef0123456789',
  topic_key: 't1',
  turn_key: '',
  state: 'answered',
  ver: 1,
  data: { questions: [{ id: 'fmt', question: '导出用哪种格式？', options: [{ label: 'CSV（推荐）' }, { label: 'JSON' }] }] },
};

test('checkOutbox 放行自动推进卡上的「停下来」「改选」，只要 token', async () => {
  const C = await import(resolve(root, 'server/modules/workbench/workbench.outbox-check.ts'));
  assert.doesNotThrow(() => C.checkOutbox('answer', { token: 'abcdef0123456789', stop_auto: true }, { topic_key: 't1' }));
  assert.doesNotThrow(() => C.checkOutbox('answer', { token: 'abcdef0123456789', override_auto: true }, { topic_key: 't1' }));
  assert.throws(() => C.checkOutbox('answer', { stop_auto: true }, { topic_key: 't1' }), /token/u);
  // 不是 true 的不算：照普通回答要答案或补充说明
  assert.throws(() => C.checkOutbox('answer', { token: 'abcdef0123456789', stop_auto: 'yes' }, { topic_key: 't1' }));
});

test('questionView 透传自动推进卡的 auto_control，形状不对的丢掉', async () => {
  const S = await import(resolve(root, 'server/modules/workbench/workbench.snapshot.ts'));
  const control = {
    state: 'running', state_label: '在做', can_stop: true, can_override: true, stopped_at: 'x', override_token: 'NOT-HEX',
  };
  const view = S.questionView({ ...baseRow, data: { ...baseRow.data, auto_control: control } });
  assert.deepEqual(view.auto_control, { state: 'running', state_label: '在做', can_stop: true, can_override: true });
  const overridden = S.questionView({
    ...baseRow,
    data: { ...baseRow.data, auto_control: { state: 'overridden', state_label: '已改选', can_stop: false, can_override: false, overridden_at: 1765500000, override_token: '0123456789abcdef' } },
  });
  assert.deepEqual(overridden.auto_control, {
    state: 'overridden', state_label: '已改选', can_stop: false, can_override: false, overridden_at: 1765500000, override_token: '0123456789abcdef',
  });
  assert.equal(S.questionView({ ...baseRow, data: { ...baseRow.data, auto_control: { state: 'bogus', can_stop: true } } }).auto_control, undefined);
  assert.equal('auto_control' in S.questionView(baseRow), false);
});

test('autoControlOf 只认 true 的按钮和认得的状态', async () => {
  const H = await import(resolve(root, 'server/modules/workbench/workbench.shapes.ts'));
  assert.equal(H.autoControlOf(null), undefined);
  assert.equal(H.autoControlOf([]), undefined);
  assert.deepEqual(H.autoControlOf({ state: 'advanced', state_label: '已自动推进', can_stop: 1, can_override: 'true' }),
    { state: 'advanced', state_label: '已自动推进', can_stop: false, can_override: false });
});

test('checkOutbox 放行 v101 托管改动 settings{what:autonomy}，op 不认得或形状不对的打回', async () => {
  const C = await import(resolve(root, 'server/modules/workbench/workbench.outbox-check.ts'));
  const ok = (payload) => assert.doesNotThrow(() => C.checkOutbox('settings', { what: 'autonomy', ...payload }, {}));
  const bad = (payload, why) => assert.throws(() => C.checkOutbox('settings', { what: 'autonomy', ...payload }, {}), why);
  ok({ op: 'pause', span: '1h' });
  ok({ op: 'temp_start', span: 120, level: 'trust', confirm: true });
  ok({ op: 'schedule_save', schedule: { id: 'lunch', label: '午休', enabled: true, days: [1, 2, 3, 4, 5], start: '12:00', end: '13:30' } });
  ok({ op: 'scope', default_mode: 'all_except', retroactive_stamp: false });
  bad({ op: 'nuke' }, /op 不合法/u);
  bad({ op: 'schedule_save', schedule: [] }, /schedule_save 要 schedule/u);
  bad({ op: 'schedule_remove' }, /schedule_remove 要 id/u);
  bad({ op: 'temp_level', level: 'trust', confirm: 'yes' }, /confirm 要是布尔/u);
  bad({ op: 'schedule_save', schedule: { label: 'x'.repeat(3000) } }, /太长/u);
});

test('questionView 透传 v101 的托管程度和时段名，不认得的程度丢掉', async () => {
  const S = await import(resolve(root, 'server/modules/workbench/workbench.snapshot.ts'));
  const open = { ...baseRow, state: 'open', data: { ...baseRow.data, auto_advance_mode: 'night', auto_advance_level: 'light', auto_advance_label: '午休' } };
  const view = S.questionView(open);
  assert.equal(view.auto_advance_level, 'light');
  assert.equal(view.auto_advance_label, '午休');
  const odd = S.questionView({ ...open, data: { ...open.data, auto_advance_level: 'yolo', auto_advance_label: 3 } });
  assert.equal('auto_advance_level' in odd, false);
  assert.equal('auto_advance_label' in odd, false);
});
