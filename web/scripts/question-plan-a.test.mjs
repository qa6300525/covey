// 问题卡卡内原生输入、统一附件槽（contract >= 100）、等待秒数提示与底栏退让单测
// 跑：npm run test:question-plan-a
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import * as QF from '../client/src/cv/questionForm.ts';
import * as PO from '../client/src/data/pendingOps.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', 'client', 'src');
const readSrc = (...parts) => readFileSync(join(SRC, ...parts), 'utf8');

const imgFile = { id: 'up-img-1', name: 'screen.png', mime: 'image/png', size: 2048 };
const logFile = { id: 'up-log-1', name: 'trace.log', mime: 'text/plain', size: 1024 };

const singleFreeQ = {
  token: 'tok-free',
  topic_key: 't-1',
  state: 'open',
  questions: [{ id: 'q1', header: '说明', question: '请提供复现步骤或截图', multiple: false, options: [] }],
};

const singleChoiceQ = {
  token: 'tok-choice',
  topic_key: 't-1',
  state: 'open',
  delegatable: true,
  questions: [{
    id: 'q1',
    header: '路线',
    question: '要怎么推进？',
    multiple: false,
    options: [
      { label: '方案 A（推荐）', description: '卡内作答' },
      { label: '方案 B', description: '旧底栏' },
    ],
  }],
};

const multiQ = {
  token: 'tok-multi',
  topic_key: 't-1',
  state: 'open',
  questions: [
    {
      id: 'q1',
      header: '范围',
      question: '改动范围？',
      multiple: false,
      options: [{ label: '只改前端' }, { label: '全量改' }],
    },
    {
      id: 'q2',
      header: '补充',
      question: '有其他要求吗？',
      multiple: false,
      options: [],
    },
  ],
};

test('版本门控与附件槽键：严格按 contract >= 100 放行，99 及以下关闭', () => {
  assert.equal(QF.ANSWER_FILES_CONTRACT, 100);
  assert.equal(QF.questionAttachmentsSupported(undefined), false);
  assert.equal(QF.questionAttachmentsSupported(null), false);
  assert.equal(QF.questionAttachmentsSupported(98), false);
  assert.equal(QF.questionAttachmentsSupported(99), false);
  assert.equal(QF.questionAttachmentsSupported(100), true);
  assert.equal(QF.questionAttachmentsSupported(105), true);
  assert.equal(QF.questionAttKey('t-1', 'tok-1'), 'q:t-1:tok-1');
  assert.equal(QF.questionAttKey('', 'tok-1'), '');
  assert.equal(QF.questionAttKey('t-1', ''), '');
});

test('单题自由输入与纯附件提交：纯附件 answers 传 {} 绝不写空串，上传/失败态拦截提交', () => {
  const emptyChoices = () => QF.NONE_CHOICE;
  assert.equal(QF.isQuestionFormComplete(singleFreeQ.questions, emptyChoices, '', { hasMedia: false, attsReady: true }), false);
  assert.equal(QF.isQuestionFormComplete(singleFreeQ.questions, emptyChoices, '', { hasMedia: true, attsReady: true }), true);
  assert.equal(QF.isQuestionFormComplete(singleFreeQ.questions, emptyChoices, '有字', { hasMedia: true, attsReady: false }), false);

  const pureAttPayload = QF.buildAnswerSubmitPayload(singleFreeQ, emptyChoices, '', { files: [imgFile] });
  assert.deepEqual(pureAttPayload, {
    token: 'tok-free',
    answers: {},
    note: '',
    files: [imgFile],
  });

  const typedWithAtt = QF.buildAnswerSubmitPayload(
    singleFreeQ,
    () => ({ ...QF.NONE_CHOICE, typed: '看这张截图' }),
    '',
    { files: [imgFile, logFile] },
  );
  assert.deepEqual(typedWithAtt, {
    token: 'tok-free',
    answers: { q1: '看这张截图' },
    note: '',
    files: [imgFile, logFile],
  });

  const choicePureAtt = QF.buildAnswerSubmitPayload(singleChoiceQ, emptyChoices, '', { reuseImages: ['abc123'] });
  assert.deepEqual(choicePureAtt, {
    token: 'tok-choice',
    answers: {},
    note: '',
    reuse_images: ['abc123'],
  });
});

test('单题选选项带补充说明与附件、多题统一附件槽与跳过仅带附件（answers 传 {}）', () => {
  const pickedA = () => ({ ...QF.NONE_CHOICE, picked: ['方案 A（推荐）'] });
  const choiceWithNoteAndFiles = QF.buildAnswerSubmitPayload(singleChoiceQ, pickedA, '细节看附件', { files: [logFile] });
  assert.deepEqual(choiceWithNoteAndFiles, {
    token: 'tok-choice',
    answers: { q1: '方案 A（推荐）' },
    note: '细节看附件',
    files: [logFile],
  });

  // 多题仅带附件且未答完、未写补充说明时不能直接点“提交回答”
  const partialMap = { q1: { ...QF.NONE_CHOICE, picked: ['只改前端'] } };
  const choiceOf = (q) => partialMap[q.id] ?? QF.NONE_CHOICE;
  assert.equal(QF.isQuestionFormComplete(multiQ.questions, choiceOf, '', { hasMedia: true, attsReady: true }), false);
  // 写了补充说明就可以提交（未答题记为 skip）
  assert.equal(QF.isQuestionFormComplete(multiQ.questions, choiceOf, '先按附件跑', { hasMedia: true, attsReady: true }), true);
  assert.deepEqual(QF.buildAnswerSubmitPayload(multiQ, choiceOf, '先按附件跑', { files: [logFile] }), {
    token: 'tok-multi',
    answers: { q1: '只改前端', q2: { skip: true } },
    note: '先按附件跑',
    files: [logFile],
  });

  // 多题“跳过题目，只发补充说明”支持纯附件提交，answers 传 {}
  assert.equal(QF.canSubmitSkipAll('', { hasMedia: false, attsReady: true }), false);
  assert.equal(QF.canSubmitSkipAll('', { hasMedia: true, attsReady: true }), true);
  assert.equal(QF.canSubmitSkipAll('', { hasMedia: true, attsReady: false }), false);
  assert.deepEqual(QF.buildSkipAllPayload(multiQ, '', { files: [imgFile] }), {
    token: 'tok-multi',
    skip: true,
    answers: {},
    note: '',
    files: [imgFile],
  });

  // 交给你定可附带说明与附件
  assert.deepEqual(QF.buildDelegatePayload(singleChoiceQ, '按日志排查', { files: [logFile] }), {
    token: 'tok-choice',
    delegate: true,
    note: '按日志排查',
    files: [logFile],
  });
});

test('附件摘要口径、Enter 键策略（含 IME 保护）与等待超 3 秒提示', () => {
  assert.equal(QF.attachmentSummaryLine([imgFile], []), '附件：图片 1 张');
  assert.equal(QF.attachmentSummaryLine([logFile], []), '附件：文件 1 个');
  assert.equal(QF.attachmentSummaryLine([imgFile, logFile], ['reuse1']), '附件：图片 2 张、文件 1 个');
  assert.equal(QF.attachmentSummaryLine([], []), '');

  const baseKey = { key: 'Enter', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false };
  // IME 组字态绝不误提交
  assert.equal(QF.questionEditorEnterAction({ ...baseKey, isComposing: true }, { desktop: true, expanded: false, multiLine: false }), null);
  assert.equal(QF.questionEditorEnterAction({ ...baseKey, keyCode: 229 }, { desktop: true, expanded: false, multiLine: false }), null);
  // 手机端一律换行
  assert.equal(QF.questionEditorEnterAction(baseKey, { desktop: false, expanded: false, multiLine: false }), 'break');
  // 桌面单行 Enter 提交、Shift+Enter 换行
  assert.equal(QF.questionEditorEnterAction(baseKey, { desktop: true, expanded: false, multiLine: false }), 'submit');
  assert.equal(QF.questionEditorEnterAction({ ...baseKey, shiftKey: true }, { desktop: true, expanded: false, multiLine: false }), 'break');
  // 桌面多行或放大态：Enter 换行、⌘/Ctrl+Enter 提交
  assert.equal(QF.questionEditorEnterAction(baseKey, { desktop: true, expanded: false, multiLine: true }), 'break');
  assert.equal(QF.questionEditorEnterAction({ ...baseKey, metaKey: true }, { desktop: true, expanded: false, multiLine: true }), 'submit');
  assert.equal(QF.questionEditorEnterAction(baseKey, { desktop: true, expanded: true, multiLine: false }), 'break');
  assert.equal(QF.questionEditorEnterAction({ ...baseKey, ctrlKey: true }, { desktop: true, expanded: true, multiLine: false }), 'submit');

  // 等待秒数提示：<= 3 秒只写原话，> 3 秒附已等时长，超 1 小时切换小时展示
  assert.equal(QF.formatAnswerWaitLine(0), '已发出，等 Covey 处理…');
  assert.equal(QF.formatAnswerWaitLine(3.9), '已发出，等 Covey 处理…');
  assert.equal(QF.formatAnswerWaitLine(4), '已发出，等 Covey 处理…（已等 4 秒）');
  assert.equal(QF.formatAnswerWaitLine(60), '已发出，等 Covey 处理…（已等 1 分钟）');
  assert.equal(QF.formatAnswerWaitLine(75), '已发出，等 Covey 处理…（已等 1 分 15 秒）');
  assert.equal(QF.formatAnswerWaitLine(3600), '已发出，等 Covey 处理…（已等 1 小时）');
  assert.equal(QF.formatAnswerWaitLine(3725), '已发出，等 Covey 处理…（已等 1 小时 2 分钟）');
});

test('单题选选项并写补充说明后切「都不合适，自己写」：把补充说明迁入自由输入框并清隐藏说明，绝不串发或静默丢字', () => {
  const q1 = singleChoiceQ.questions[0];
  const pickedChoices = { q1: { ...QF.NONE_CHOICE, picked: ['方案 A（推荐）'] } };

  // 切到「都不合适，自己写」：已有补充说明迁入 typed，原 note 清空
  const switched = QF.nextWriteOwnState(singleChoiceQ.questions, pickedChoices, '原有补充说明', q1);
  assert.equal(switched.note, '');
  assert.equal(switched.choices.q1.other, true);
  assert.equal(switched.choices.q1.typed, '原有补充说明');
  assert.deepEqual(switched.choices.q1.picked, []);

  // 若用户在自由输入框清空文字：即使外部仍误传隐藏 note，也不得误判可提交或偷发隐藏说明
  const clearedOther = () => ({ ...QF.NONE_CHOICE, other: true, typed: '' });
  assert.equal(
    QF.isQuestionFormComplete(singleChoiceQ.questions, clearedOther, '残留隐藏说明', { hasMedia: false, attsReady: true }),
    false,
    '单题自由输入框打开且为空时，不得拿隐藏补充说明点亮提交按钮',
  );
  assert.deepEqual(
    QF.buildAnswerSubmitPayload(singleChoiceQ, clearedOther, '残留隐藏说明', { files: [imgFile] }),
    { token: 'tok-choice', answers: {}, note: '', files: [imgFile] },
    '单题自由输入框为空且纯附件提交时，绝不把隐藏 note 写进 answers',
  );

  // 编辑迁移后的文字并提交：按所见内容提交，note 置空
  const editedOther = () => ({ ...QF.NONE_CHOICE, other: true, typed: '原有补充说明，再加一条' });
  assert.equal(
    QF.isQuestionFormComplete(singleChoiceQ.questions, editedOther, '', { hasMedia: false, attsReady: true }),
    true,
  );
  assert.deepEqual(
    QF.buildAnswerSubmitPayload(singleChoiceQ, editedOther, '', undefined),
    { token: 'tok-choice', answers: { q1: '原有补充说明，再加一条' }, note: '' },
  );

  // 多题切换「自己写」不吞公共补充说明
  const multiSwitched = QF.nextWriteOwnState(multiQ.questions, {}, '全局说明', multiQ.questions[0]);
  assert.equal(multiSwitched.note, '全局说明');
  assert.equal(multiSwitched.choices.q1.other, true);
  assert.equal(multiSwitched.choices.q1.typed, '');
});

test('待发答题气泡支持纯附件预览并透传 files / reuseImages，IDB 持久化剥离 blob src', async () => {
  const payload = QF.buildAnswerSubmitPayload(singleFreeQ, () => QF.NONE_CHOICE, '', { files: [imgFile, logFile] });
  const intent = PO.buildIntentFromOutbox(
    { op_id: 'op-att-1', kind: 'answer', topic_key: 't-1', payload },
    {
      question: singleFreeQ,
      includeAnswerBubble: true,
      baseSeq: 2,
      files: [{ ...imgFile, src: 'blob:http://localhost/1' }, logFile],
    },
  );
  assert.equal(intent.type, 'answer');
  assert.equal(intent.answers?.[0]?.choice, '附件：图片 1 张、文件 1 个');
  assert.equal(intent.files?.length, 2);

  let saved = null;
  const storage = {
    get: async () => saved,
    set: async (_k, v) => { saved = v; },
    del: async () => { saved = null; },
    keys: async () => [],
    clear: async () => { saved = null; },
  };
  const store = PO.createPendingOpsStore({ storage: () => storage, now: () => 1_700_000_000_000 });
  store.setScope('http://127.0.0.1', 'u1');
  store.upsert({
    opId: 'op-att-1',
    kind: 'answer',
    outboxKind: 'answer',
    topicKey: 't-1',
    viewKey: 't-1',
    phase: 'waiting',
    message: '',
    createdAt: 1_700_000_000_000,
    updatedAt: 1_700_000_000_000,
    settled: false,
    intent,
  });
  const pending = store.pendingSayOf('t-1')[0];
  assert.equal(pending.files?.length, 2);
  assert.equal(pending.files?.[0]?.src, 'blob:http://localhost/1');
  await store.flush();
  assert.equal(saved.ops[0].intent.files[0].src, undefined, '写入 IndexedDB 时必须剥离仅本次会话有效的 blob src');
});

test('前端接线与样式守卫：卡内附件、气泡回显、底栏解禁、不动 AutoSettledPanel、样式全进层零裸色', () => {
  const composer = readSrc('cv', 'Composer.tsx');
  assert.doesNotMatch(composer, /答题时不带附件/u, 'Composer.tsx 必须去掉答题禁传附件的旧拦截');

  const chatTurn = readSrc('cv', 'chatTurn.tsx');
  assert.match(chatTurn, /data-testid="owner-attachments"/u, 'OwnerBubble 必须回显 turn.attachments 附件胶囊');
  assert.match(chatTurn, /<SentImages images=\{imgs\} \/>/u, 'OwnerBubble 图片仍走 SentImages');

  const question = readSrc('cv', 'Question.tsx');
  assert.match(question, /const AutoSettledPanel: React\.FC<\{ question: QuestionView \}> = \(\{ question \}\) => \{/u, '保留 AutoSettledPanel 区域不动');
  assert.match(question, /QuestionEditor/u);
  assert.match(question, /QuestionMoreMenu/u);
  assert.match(question, /formatAnswerWaitLine/u);
  assert.match(question, /nextWriteOwnState/u, '单题切自己写走统一迁移逻辑');
  assert.match(question, /pendingOp\?\.createdAt \?\? pendingOp\?\.updatedAt/u, '刷新后优先以 createdAt 计等待秒数，防轮询归零');
  assert.doesNotMatch(question, /export function composerWords/u, '移除已废弃的 composerWords 死代码');
  assert.match(question, /form\.single \? null :/u, '单题隐藏多余的“不回答此题”');

  const conv = readSrc('cv', 'Conversation.tsx');
  const convRoute = readSrc('cv', 'useConvRoute.tsx');
  assert.match(conv, /questionAttachmentsSupported\(webContract\)/u, '按 contract >= 100 门控问题卡附件');
  assert.match(conv, /<QuestionYieldBar/u, '有未答问题卡时底部收起为退让轻条');
  assert.match(conv, /<QuestionAsideBanner/u, '先聊别的模式保留回到问题卡提示条');
  assert.match(conv, /openComposerAndRun\(/u, '划词追问、引用、@ 邀请、摘录与排队复制触发时先自动展开底栏');
  assert.match(conv, /onRequestComposer:\s*openComposerAndRun/u, '顶栏成员选人同样自动展开底栏');
  assert.match(convRoute, /if \(answering && onRequestComposerRef\.current\)/u, 'useConvRoute 收到成员点名请求时在退让态先展开底栏');
  assert.match(conv, /topicRunning=/u, 'PendingList 透传话题运行态以保留待发气泡');

  const css = readSrc('cv', 'question-editor.css');
  const root = postcss.parse(css);
  root.each((node) => {
    if (node.type === 'comment') return;
    assert.equal(node.type, 'atrule', 'question-editor.css 所有顶层规则必须写在 @layer 内');
    assert.equal(node.name, 'layer');
  });
  root.walkDecls((d) => {
    assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `question-editor.css 禁止裸十六进制色值：${d.prop}: ${d.value}`);
  });
  assert.match(css, /\.cv\.m \.qc \.cp-atts\s*\{[^}]*flex-wrap:\s*nowrap;[^}]*overflow-x:\s*auto;/u, '手机端卡内附件条必须单行横滑');
  assert.match(css, /@layer state\s*\{[\s\S]*\.cv\.m\.kb-open \.q-yield-dock\s*\{\s*display:\s*none;/u, '手机软键盘弹起时在 @layer state 隐藏底栏退让轻条');
});
