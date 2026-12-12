import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

test('questionView 透传 delegatable 标记，缺失时严格默认 false', async () => {
  const S = await import(resolve(root, 'server/modules/workbench/workbench.snapshot.ts'));
  const baseRow = {
    key: 'abcdef0123456789',
    topic_key: 't1',
    turn_key: 't1:1',
    state: 'open',
    ver: 1,
    data: {
      questions: [{ id: 'q1', question: '选哪个布局？', options: [{ label: '方案 A' }, { label: '方案 B' }] }],
    },
  };
  assert.equal(S.questionView(baseRow).delegatable, false);
  assert.equal(S.questionView({ ...baseRow, data: { ...baseRow.data, delegatable: true } }).delegatable, true);
  assert.equal(S.questionView({ ...baseRow, data: { ...baseRow.data, delegatable: false } }).delegatable, false);
});

test('checkOutbox 放行 answer 的 delegate: true，无须 answers 或 note', async () => {
  const C = await import(resolve(root, 'server/modules/workbench/workbench.outbox-check.ts'));
  assert.doesNotThrow(() => {
    C.checkOutbox('answer', { token: 'abcdef0123456789', delegate: true }, { topic_key: 't1' });
  });
  assert.doesNotThrow(() => {
    C.checkOutbox('answer', { token: 'abcdef0123456789', delegate: true, note: '优先稳妥' }, { topic_key: 't1' });
  });
});

test('opLine 正确展示交给你定回执文案', async () => {
  const O = await import(resolve(root, 'client/src/cv/opWords.ts'));
  assert.equal(O.opLine({ kind: 'answer', payload: { token: 'tk', delegate: true }, state: 'new', message: '' }), '交给你定：已发出，等 Covey 处理…');
  assert.equal(O.opLine({ kind: 'answer', payload: { token: 'tk', delegate: true }, state: 'done', message: '' }), '交给你定：已执行');
});

test('Question.tsx 提供 canDelegateQuestion 且仅对常规可委派单题显示「交给你定」按钮', async () => {
  const src = readFileSync(resolve(root, 'client/src/cv/Question.tsx'), 'utf8');
  assert.match(src, /canDelegateQuestion/u);
  assert.match(src, /交给你定/u);
  assert.match(src, /delegate:\s*true/u);

  const Q = await import(resolve(root, 'client/src/cv/questionDelegate.ts'));
  const makeQ = (overrides = {}) => ({
    token: 'abcdef0123456789',
    topic_key: 't1',
    turn_key: 't1:1',
    state: 'open',
    answer: null,
    delegatable: true,
    questions: [{ id: 'q1', question: '用哪种排版？', options: [{ label: '方案 A' }, { label: '方案 B' }] }],
    ...overrides,
  });

  // 常规单题 2+ 选项且后端允许 -> 可委派
  assert.equal(Q.canDelegateQuestion(makeQ()), true);
  // 后端判定为高危（delegatable: false）或老后端未下发 -> 强制隐藏
  assert.equal(Q.canDelegateQuestion(makeQ({ delegatable: false })), false);
  assert.equal(Q.canDelegateQuestion(makeQ({ delegatable: undefined })), false);
  // 非单题、不足 2 选项、非 open 状态 -> 强制隐藏
  assert.equal(Q.canDelegateQuestion(makeQ({ state: 'answered' })), false);
  assert.equal(
    Q.canDelegateQuestion(makeQ({ questions: [{ id: 'q1', question: '确认吗？', options: [{ label: '好' }] }] })),
    false,
  );
  assert.equal(
    Q.canDelegateQuestion(makeQ({ questions: [{ id: 'q1', question: '说说想法', options: [] }] })),
    false,
  );
  assert.equal(
    Q.canDelegateQuestion(
      makeQ({
        questions: [
          { id: 'q1', question: '第一题', options: [{ label: 'A' }, { label: 'B' }] },
          { id: 'q2', question: '第二题', options: [{ label: 'C' }, { label: 'D' }] },
        ],
      }),
    ),
    false,
  );
});
