// W50 UI Wave 1 · UI-B1：问题卡分步作答、卡内输入、背景折叠、提交失败回弹保草稿、底栏让位条与零 SQL 跨节点附图单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/ui-b1-question.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as QW from '../client/src/cv/questionWait.ts';

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const readWeb = (rel) => readFileSync(join(WEB_ROOT, rel), 'utf8');

const Q1 = {
  id: 'q1',
  header: '方案',
  question: '选哪个方案？',
  context: '方案 A 零迁移；方案 B 需要改表。',
  options: [
    { label: '方案 A（推荐）', description: '零 SQL 迁移' },
    { label: '方案 B', description: '需建表' },
  ],
};
const Q2 = {
  id: 'q2',
  header: '范围',
  question: '影响哪些模块？',
  multiple: true,
  options: [
    { label: '前端', description: '' },
    { label: '后端', description: '' },
  ],
};
const Q3 = {
  id: 'q3',
  header: '备注',
  question: '还有什么要补充？',
  options: [],
};

const IMG_FILE = { id: '0123456789abcdef0123456789abcdef', name: 'shot.png', mime: 'image/png', size: 12345 };
const DOC_FILE = { id: 'fedcba9876543210fedcba9876543210', name: 'report.pdf', mime: 'application/pdf', size: 4096 };

test('UI-B1：多题步进与 180ms 自动跳下题（用户正在输入/多选/展开全部/取消选中时严禁自动跳）', () => {
  assert.equal(QW.AUTO_ADVANCE_DELAY_MS, 180);
  const items = [Q1, Q2, Q3];

  // 第 0 题刚答完 -> 跳到第 1 题；第 1 题已答 -> 跳到第 2 题；第 2 题回绕找第 0 题；全答完 -> -1
  assert.equal(QW.nextUnansweredStep(items, 0, (q) => q.id === 'q1'), 1);
  assert.equal(QW.nextUnansweredStep(items, 0, (q) => q.id === 'q1' || q.id === 'q2'), 2);
  assert.equal(QW.nextUnansweredStep(items, 2, (q) => q.id === 'q2' || q.id === 'q3'), 0);
  assert.equal(QW.nextUnansweredStep(items, 1, () => true), -1);

  // 允许自动跳：多题分步 + 单选 + 选中 + 未输入 + 有下一道未答题
  assert.equal(
    QW.shouldAutoAdvanceStep({ multiQ: true, showAll: false, multiple: false, selectedNow: true, isTyping: false, nextIndex: 1 }),
    true,
  );
  // 禁止自动跳的各种边界
  assert.equal(
    QW.shouldAutoAdvanceStep({ multiQ: true, showAll: false, multiple: false, selectedNow: true, isTyping: true, nextIndex: 1 }),
    false,
  );
  assert.equal(
    QW.shouldAutoAdvanceStep({ multiQ: true, showAll: false, multiple: true, selectedNow: true, isTyping: false, nextIndex: 1 }),
    false,
  );
  assert.equal(
    QW.shouldAutoAdvanceStep({ multiQ: true, showAll: true, multiple: false, selectedNow: true, isTyping: false, nextIndex: 1 }),
    false,
  );
  assert.equal(
    QW.shouldAutoAdvanceStep({ multiQ: true, showAll: false, multiple: false, selectedNow: false, isTyping: false, nextIndex: 1 }),
    false,
  );
  assert.equal(
    QW.shouldAutoAdvanceStep({ multiQ: true, showAll: false, multiple: false, selectedNow: true, isTyping: false, nextIndex: -1 }),
    false,
  );
});

test('UI-B1：单题纯附图空文本提交、上传中阻断与载荷构造', () => {
  const emptyChoice = () => QW.NONE_CHOICE;

  // 纯附图且上传完成 -> 允许提交；上传未完成 -> 阻断提交
  assert.equal(QW.isQuestionFormComplete([Q1], emptyChoice, '', { hasFiles: false, attsReady: true }), false);
  assert.equal(QW.isQuestionFormComplete([Q1], emptyChoice, '', { hasFiles: true, attsReady: false }), false);
  assert.equal(QW.isQuestionFormComplete([Q1], emptyChoice, '', { hasFiles: true, attsReady: true }), true);

  // 单题纯附图载荷：answers 传空对象 {}（绝不写空串），携带 files
  const purePayload = QW.buildAnswerSubmitPayload({ token: 'tok_img_1', questions: [Q1] }, emptyChoice, '', [IMG_FILE]);
  assert.deepEqual(purePayload, {
    token: 'tok_img_1',
    answers: {},
    note: '',
    files: [IMG_FILE],
  });

  // 单题选了选项 + 附图 + 补充
  const optPayload = QW.buildAnswerSubmitPayload(
    { token: 'tok_img_2', questions: [Q1] },
    () => ({ ...QW.NONE_CHOICE, picked: ['方案 A（推荐）'] }),
    '看截图细节',
    [IMG_FILE, DOC_FILE],
  );
  assert.deepEqual(optPayload, {
    token: 'tok_img_2',
    answers: { q1: '方案 A（推荐）' },
    note: '看截图细节',
    files: [IMG_FILE, DOC_FILE],
  });

  // 多题跳过只发附件（空文本）
  assert.equal(QW.canSubmitSkipAll('', { hasFiles: true, attsReady: true }), true);
  assert.equal(QW.canSubmitSkipAll('', { hasFiles: true, attsReady: false }), false);
  assert.deepEqual(
    QW.buildSkipAllPayload({ token: 'tok_skip' }, '', [DOC_FILE]),
    { token: 'tok_skip', skip: true, note: '', files: [DOC_FILE] },
  );
  assert.equal(QW.attachmentSummaryText([IMG_FILE, DOC_FILE]), '附件：图片 1 张、文件 1 个（report.pdf）');
});

test('UI-B1 + T246：跨节点附件路由 resolveQuestionUploadPeer 与草稿槽隔离（Mac 主节点 vs 远程 Linux 节点）', () => {
  const peerMap = new Map([
    ['topic_linux_1', 'node:linux-gpu-01'],
    ['topic_linux_url', 'https://linux-peer.example'],
  ]);
  const lookup = (k) => peerMap.get(k);

  // Mac 主节点：返回 undefined，草稿槽无 peer 后缀
  assert.equal(QW.resolveQuestionUploadPeer('topic_mac_1', undefined, lookup), undefined);
  assert.equal(QW.questionAttKey('topic_mac_1', 'tok1', undefined), 'q:topic_mac_1:tok1');

  // 远程 Linux 节点（命中映射与兜底 topic.node）
  assert.equal(QW.resolveQuestionUploadPeer('topic_linux_1', undefined, lookup), 'node:linux-gpu-01');
  assert.equal(QW.resolveQuestionUploadPeer('topic_linux_url', undefined, lookup), 'https://linux-peer.example');
  assert.equal(QW.resolveQuestionUploadPeer('topic_linux_fallback', 'linux-box-2', lookup), 'node:linux-box-2');
  assert.equal(
    QW.questionAttKey('topic_linux_1', 'tok1', 'node:linux-gpu-01'),
    'q:topic_linux_1:tok1::node:linux-gpu-01',
  );
});

test('UI-B1：同幂等键草稿指纹稳定（键顺序无关、改草稿即变）与 409 Conflict 识别', () => {
  const s1 = QW.answerDraftSignature('answer', { token: 't1', note: 'hi', answers: { q1: 'A' }, files: [IMG_FILE] });
  const s2 = QW.answerDraftSignature('answer', { files: [IMG_FILE], answers: { q1: 'A' }, note: 'hi', token: 't1' });
  const s3 = QW.answerDraftSignature('answer', { token: 't1', note: 'hi2', answers: { q1: 'A' }, files: [IMG_FILE] });
  assert.equal(s1, s2);
  assert.notEqual(s1, s3);

  assert.equal(QW.isConflictError({ response: { status: 409 } }), true);
  assert.equal(QW.isConflictError({ response: { status: 400 } }), false);
  assert.equal(QW.isConflictError(new Error('Network Error')), false);
});

test('UI-B1：卡内编辑器快捷键判定（保护中文 IME、手机触屏不误提交、多行用 Cmd+Enter）', () => {
  assert.equal(
    QW.questionEditorEnterAction({ desktop: true, touchOnly: false, expanded: false, value: '同意', key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false }),
    'submit',
  );
  assert.equal(
    QW.questionEditorEnterAction({ desktop: true, touchOnly: false, expanded: false, value: '第一行\n第二行', key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false }),
    'newline',
  );
  assert.equal(
    QW.questionEditorEnterAction({ desktop: true, touchOnly: false, expanded: false, value: '第一行\n第二行', key: 'Enter', shiftKey: false, metaKey: true, ctrlKey: false, altKey: false }),
    'submit',
  );
  // 手机纯触屏：Enter 永远换行
  assert.equal(
    QW.questionEditorEnterAction({ desktop: false, touchOnly: true, expanded: false, value: '同意', key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false }),
    'newline',
  );
  // 中文输入法组字中：不提交
  assert.equal(
    QW.questionEditorEnterAction({ desktop: true, touchOnly: false, expanded: false, value: 'tongyi', key: 'Enter', shiftKey: false, metaKey: false, ctrlKey: false, altKey: false, isComposing: true }),
    'none',
  );
});

test('UI-B1：服务端零 SQL 附图接线与前端独立样式/护栏约束核查', () => {
  const querySvc = readWeb('server/modules/workbench/workbench.query.service.ts');
  assert.match(querySvc, /req\.kind === 'say' \|\| req\.kind === 'launch' \|\| req\.kind === 'answer'/u);
  assert.match(querySvc, /const files: SayFile\[\] = payload\.files !== undefined \? sayFiles\(payload\.files\) : \[\]/u);
  assert.match(querySvc, /!note && !files\.length/u);
  assert.doesNotMatch(querySvc, /\bfrom blobs\b/iu);

  const apiIface = readWeb('shared/api.interface.ts');
  assert.match(apiIface, /export interface AnswerPayload/u);
  assert.match(apiIface, /files\?: SayFile\[\]/u);

  const questionSrc = readWeb('client/src/cv/Question.tsx');
  assert.match(questionSrc, /resolveQuestionUploadPeer\(/u);
  assert.match(questionSrc, /useAttachments\(attConv,\s*uploadPeerUrl\)/u);
  assert.match(questionSrc, /inFlightRef\.current/u);
  assert.match(questionSrc, /FAILURE_REOPEN_TIMEOUT_MS/u);
  assert.match(questionSrc, /data-testid="question-stepper"/u);
  assert.match(questionSrc, /data-testid="question-context-toggle"/u);
  assert.match(questionSrc, /data-testid="question-submitted-fold"/u);
  assert.match(questionSrc, /form\.phase === 'done' && activeToken/u);
  // 不可在点击提交时立即清空附件（否则断网回弹会丢附件）
  assert.doesNotMatch(questionSrc, /form\.submit\([\s\S]{0,120}att\.clear\(\)/u);

  const convSrc = readWeb('client/src/cv/Conversation.tsx');
  assert.match(convSrc, /<QuestionYieldBar/u);
  assert.match(convSrc, /<QuestionAsideBanner/u);
  assert.match(convSrc, /topicNode=\{topic\?\.node\}/u);

  // 新样式必须在独立 CSS 文件中，且层级低于 QuotaOrb (z: 65)
  assert.equal(existsSync(join(WEB_ROOT, 'client/src/cv/question-input.css')), true);
  assert.equal(existsSync(join(WEB_ROOT, 'client/src/cv/QuestionInput.tsx')), true);
  assert.equal(existsSync(join(WEB_ROOT, 'client/src/cv/QuestionYieldBar.tsx')), true);
  const css = readWeb('client/src/cv/question-input.css');
  assert.match(css, /\.cv \.q-yield-dock\b[\s\S]*z-index:\s*10/u);
});
