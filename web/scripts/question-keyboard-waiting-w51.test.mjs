/**
 * W51 Wave 4（FEAT-028 + FEAT-030）前端与 BFF 回归单测：
 * - 问题卡无修饰快捷键 1–9 / Enter / Esc 分发，严格拦截中文 IME（isComposing / keyCode 229 / composing）、输入框焦点与弹层/弹窗；
 * - 鼠标 vs 键盘焦点来源追踪（切走窗口 focusout relatedTarget=null 保留鼠标焦点标记，Tab 移走交原生点击）；
 * - 「其余按推荐提交」严格排除一档高危 must_owner: true、幕僚长 question.steward 及旧后端未标安全题；
 * - Ctrl/⌘+Shift+J 按 asks.waiting_keys 顺延跳转（含锚点顺延、repeat/IME 防御与 asksOf 500 上限截断）；
 * - FEAT-030 电脑侧栏置顶上方「等你」专属区（同源 waiting_keys 顺序、零占位、折叠阈值）与窄轨 miniHotOnes 等你置顶；
 * - 源码护栏：v63 契约不变、T379 懒加载与主副线分区完好、mobile-native.css 100vh 与 Composer 手机单行栏完好、⌘K 与 UI-B1 完好。
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');
const readWeb = (rel) => readFileSync(resolve(root, rel), 'utf8');

function makeItem(id, opts = {}) {
  return {
    id,
    question: opts.question ?? `问题 ${id}？`,
    options: opts.options ?? [
      { label: '方案 A（推荐）', description: '不选会变慢' },
      { label: '方案 B' },
    ],
    multiple: opts.multiple ?? false,
    ...(opts.must_owner !== undefined ? { must_owner: opts.must_owner } : {}),
  };
}

function makeQuestion(items, extra = {}) {
  return {
    token: extra.token ?? 'tok1234567890abc',
    topic_key: 't1',
    turn_key: 't1:2',
    questions: items,
    state: 'open',
    answer: null,
    ...extra,
  };
}

function makeTopic(key, number, extra = {}) {
  return {
    key,
    number,
    kind: 'topic',
    title: `话题 ${key}`,
    project_key: null,
    state: '做完',
    tone: 'done',
    board: '',
    unseen: false,
    updated_at: 1000,
    running: null,
    ...extra,
  };
}

test('FEAT-028：questionHotkeyAction 支持 1-9 / Enter / Esc 并严格拦截 IME、输入框、弹窗与键盘交互焦点', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const baseKey = { shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 0 };
  const baseState = {
    active: true,
    editable: false,
    modalOpen: false,
    interactiveFocused: false,
    composing: false,
    totalQ: 3,
    stepIdx: 0,
    showAll: false,
    currentOptionCount: 3,
    currentSkipped: false,
  };

  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: '1' }, baseState), { kind: 'pick', optionIndex: 0 });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: '3' }, baseState), { kind: 'pick', optionIndex: 2 });
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '4' }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '0' }, baseState), null);

  // Enter：逐题非末题切下一题，末题/单题/展开全部提交
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, baseState), { kind: 'next' });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, stepIdx: 2 }), { kind: 'submit' });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, showAll: true }), { kind: 'submit' });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, totalQ: 1 }), { kind: 'submit' });

  // Esc：多题未跳过非末题跳过并步进；已跳过或末题/单题不越界
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, baseState), { kind: 'skip', advance: true });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, currentSkipped: true }), { kind: 'skip', advance: false });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, stepIdx: 2 }), { kind: 'skip', advance: false });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, totalQ: 1 }), { kind: 'skip', advance: false });

  // 中文 IME（isComposing / keyCode 229 / composing）与输入框/弹窗/修饰键/交互键盘焦点严格拦截
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', isComposing: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', keyCode: 229 }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: 'Enter', isComposing: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: 'Enter', keyCode: 229 }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1' }, { ...baseState, composing: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1' }, { ...baseState, editable: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, modalOpen: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1' }, { ...baseState, modalOpen: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, interactiveFocused: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', metaKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', ctrlKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', altKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', shiftKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '1', defaultPrevented: true }, baseState), null);

  // isEditableTarget 覆 input / textarea / select / contentEditable / role=textbox
  assert.equal(F.isEditableTarget({ tagName: 'INPUT' }), true);
  assert.equal(F.isEditableTarget({ tagName: 'textarea' }), true);
  assert.equal(F.isEditableTarget({ tagName: 'DIV', isContentEditable: true }), true);
  assert.equal(F.isEditableTarget({ tagName: 'DIV', getAttribute: (k) => (k === 'contenteditable' ? 'true' : null) }), true);
  assert.equal(F.isEditableTarget({ tagName: 'SPAN', closest: (s) => (s.includes('textbox') ? {} : null) }), true);
  assert.equal(F.isEditableTarget({ tagName: 'BUTTON', isContentEditable: false }), false);
});

test('FEAT-028：createCardPointerFocusTracker 区分鼠标与键盘焦点且切窗不丢鼠标标记', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const makeNode = (interactive = false, children = []) => {
    const node = {
      closest(sel) {
        return interactive && sel.includes('button') ? node : null;
      },
      contains(target) {
        return target === node || children.some((c) => c === target || c.contains?.(target));
      },
    };
    return node;
  };
  const opt1 = makeNode(true);
  const opt1Text = { closest: () => opt1, contains: (x) => x === opt1Text };
  const opt2 = makeNode(true);
  const outside = makeNode(true);
  const card = makeNode(false, [opt1, opt2]);

  const tracker = F.createCardPointerFocusTracker();
  tracker.markPointerTarget(opt1Text);
  tracker.onFocusIn(opt1);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt1, card), false, '鼠标点选卡内选项：按 Enter 走快捷键');

  // 切走窗口/标签页（focusout relatedTarget === null）：保留鼠标焦点标记
  tracker.onFocusOut(opt1, null);
  tracker.onFocusIn(opt1);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt1, card), false, '切窗回来后仍保持鼠标焦点标记');

  // Tab 移到 opt2：清掉标记，键盘焦点交还原生点击
  tracker.clear();
  tracker.onFocusOut(opt1, opt2);
  tracker.onFocusIn(opt2);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt2, card), true, '键盘 Tab 焦点按 Enter 交原生点击');

  // 卡外按钮绝不视作卡内鼠标焦点
  tracker.markPointerTarget(outside);
  assert.equal(tracker.isInteractiveKeyboardFocus(outside, card), true);
});

test('FEAT-028：其余按推荐提交严格禁用一档高危、幕僚长 steward 题与旧后端未标安全题', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const W = await import(resolve(root, 'client/src/cv/questionWait.ts'));
  const q1 = makeItem('q1', { must_owner: false });
  const q2 = makeItem('q2', {
    must_owner: false,
    multiple: true,
    options: [{ label: '指标（推荐）' }, { label: '日志（推荐）' }, { label: '明细' }],
  });
  const qHigh = makeItem('q3', { must_owner: true, question: '是否立即部署上线？' });
  const qLegacy = makeItem('q4'); // 旧后端未推 must_owner
  const empty = () => W.NONE_CHOICE;

  // 普通安全多题：支持一键按推荐并保留补充说明
  const safeQ = makeQuestion([q1, q2]);
  assert.deepEqual(F.remainingRecommendState([q1, q2], empty), { eligible: true, count: 2, blockedByMustOwner: false });
  assert.deepEqual(F.buildRestRecommendedPayload(safeQ, empty, '请加快'), {
    token: safeQ.token,
    answers: { q1: '方案 A（推荐）', q2: ['指标（推荐）', '日志（推荐）'] },
    note: '请加快',
  });

  // 保留已手选题，其余按推荐
  const pickedFirst = (q) => (q.id === 'q1' ? { ...W.NONE_CHOICE, picked: ['方案 B'] } : W.NONE_CHOICE);
  assert.deepEqual(F.buildRestRecommendedPayload(safeQ, pickedFirst, ''), {
    token: safeQ.token,
    answers: { q1: '方案 B', q2: ['指标（推荐）', '日志（推荐）'] },
    note: '',
  });

  // 一档高危题（must_owner: true）：严格禁用
  const highQ = makeQuestion([q1, qHigh]);
  assert.deepEqual(F.remainingRecommendState([q1, qHigh], empty), { eligible: false, count: 2, blockedByMustOwner: true });
  assert.equal(F.buildRestRecommendedPayload(highQ, empty, ''), null);

  // 幕僚长 question.steward 题：即使条目 must_owner 传了 false 也严格禁用一键按推荐
  const stewardQ = makeQuestion([q1, q2], {
    steward: { id: 'sw1', name: '幕僚长', project_key: 'p1', project_name: '巡检', lead: false, risk: '' },
  });
  assert.deepEqual(
    F.remainingRecommendState([q1, q2], empty, { steward: true }),
    { eligible: false, count: 2, blockedByMustOwner: true },
  );
  assert.equal(F.buildRestRecommendedPayload(stewardQ, empty, ''), null);

  // 旧后端未下发 must_owner：保守禁用
  const legacyQ = makeQuestion([q1, qLegacy]);
  assert.equal(F.remainingRecommendState([q1, qLegacy], empty).eligible, false);
  assert.equal(F.buildRestRecommendedPayload(legacyQ, empty, ''), null);

  // 单题或已答完：不展示
  assert.equal(F.remainingRecommendState([q1], empty).eligible, false);
  const allPicked = (q) => ({ ...W.NONE_CHOICE, picked: [q.options[0].label] });
  assert.equal(F.remainingRecommendState([q1, q2], allPicked).eligible, false);
});

test('FEAT-028 + FEAT-030：asksOf waiting_keys 透传截断、Ctrl/Cmd+Shift+J 顺延跳转与侧栏等你区同源排序及窄轨置顶', async () => {
  const P = await import(resolve(root, 'client/src/cv/projectData.ts'));
  const V4 = await import(resolve(root, 'server/modules/workbench/workbench.v4.ts'));
  const API = await import(resolve(root, 'shared/api.interface.ts'));

  // 1) 契约保持 v63，asksOf 去重保序并支持 500 条上限截断标记
  assert.equal(API.CONTRACT_VERSION, 63);
  assert.deepEqual(
    V4.asksOf({ waiting: 2, stopped: 0, stuck: 0, waiting_keys: ['t2', ' ', 't1', 't2'] }),
    { waiting: 2, stopped: 0, stuck: 0, waiting_keys: ['t2', 't1'] },
  );
  assert.deepEqual(V4.asksOf({ waiting: 1, stopped: 0, stuck: 0 }), { waiting: 1, stopped: 0, stuck: 0 });
  const overCap = V4.asksOf({
    waiting: 505,
    stopped: 0,
    stuck: 0,
    waiting_keys: Array.from({ length: 505 }, (_, i) => `t-${i}`),
  });
  assert.equal(overCap?.waiting_keys?.length, 500);
  assert.equal(overCap?.waiting_keys_truncated, true);

  // 2) orderedWaitingTopics 与 selectSideWaitingTopics 100% 同源，且与 Ctrl/⌘+Shift+J 顺延一致
  const butler = makeTopic('butler_k', null, { kind: 'butler', title: '管家', state: '等你', tone: 'waiting', board: 'waiting', updated_at: 500 });
  const lead = makeTopic('lead_k', null, { kind: 'lead', project_key: 'p1', title: '负责人', state: '等你', tone: 'waiting', board: 'waiting', updated_at: 600 });
  const t1 = makeTopic('t1', 101, { state: '等你', tone: 'waiting', board: 'waiting', updated_at: 100 });
  const t2 = makeTopic('t2', 102, { state: '等你', tone: 'waiting', board: 'waiting', updated_at: 200 });
  const t3 = makeTopic('t3', 103, { state: '等你', tone: 'waiting', board: 'waiting', updated_at: 300 });
  const snap = {
    topics: [t1, t2, t3, butler, lead],
    projects: [{ key: 'p1', title: '巡检', status: '等你', lead_topic_key: 'lead_k', updated_at: 600 }],
    questions: [
      { token: 'q1', topic_key: 't1', turn_key: 't1:1', questions: [], state: 'open', answer: null },
      { token: 'q2', topic_key: 't2', turn_key: 't2:1', questions: [], state: 'open', answer: null },
      { token: 'q3', topic_key: 't3', turn_key: 't3:1', questions: [], state: 'open', answer: null },
      { token: 'qb', topic_key: 'butler_k', turn_key: 'butler_k:1', questions: [], state: 'open', answer: null },
      { token: 'ql', topic_key: 'lead_k', turn_key: 'lead_k:1', questions: [], state: 'open', answer: null },
    ],
    asks: { waiting: 5, stopped: 0, stuck: 0, waiting_keys: ['t3', 'ghost-deleted', 'butler_k', 't1', 'lead_k'] },
  };

  const expectedOrder = ['t3', 'butler_k', 't1', 'lead_k', 't2'];
  assert.deepEqual(P.orderedWaitingTopics(snap, 1000).map((t) => t.key), expectedOrder);
  assert.deepEqual(P.selectSideWaitingTopics(snap, 1000).map((t) => t.key), expectedOrder, '侧栏等你区与 waiting_keys 顺序严格一致');

  // Ctrl/⌘+Shift+J 循环顺延：t3 -> butler_k -> t1 -> lead_k -> t2 -> t3
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: '' }).topic?.key, 't3');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't3' }).topic?.key, 'butler_k');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 'butler_k' }).topic?.key, 't1');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't1' }).topic?.key, 'lead_k');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 'lead_k' }).topic?.key, 't2');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't2' }).topic?.key, 't3');

  // 答完当前 t1 已被移出 waiting 状态但锚点仍在 waiting_keys 时，顺延到 lead_k 而非重置回 t3
  const afterAnsweredT1 = {
    ...snap,
    topics: snap.topics.map((t) => (t.key === 't1' ? { ...t, state: '在做', tone: 'running', board: 'running' } : t)),
    questions: snap.questions.filter((q) => q.topic_key !== 't1'),
  };
  assert.equal(P.nextWaitingTopic(afterAnsweredT1, 1000, { currentTopicKey: 't1' }).topic?.key, 'lead_k');

  // 路由解析：管家 /butler、负责人 /projects/p1、普通话题 /topics/t3
  const pMap = new Map(snap.projects.map((p) => [p.key, p]));
  assert.equal(P.waitingTopicHref(butler, pMap), '/butler');
  assert.equal(P.waitingTopicHref(lead, pMap), '/projects/p1');
  assert.equal(P.waitingTopicHref(t3, pMap), '/topics/t3');

  // 快捷键判定：repeat / IME 均拦截
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false }), true);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'j', code: 'KeyJ', metaKey: false, ctrlKey: true, shiftKey: true, altKey: false }), true);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false, repeat: true }), false);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false, isComposing: true }), false);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false, keyCode: 229 }), false);

  // 3) FEAT-030 侧栏折叠阈值与无等待项零占位
  assert.equal(P.WAITING_SHOWN, 5);
  assert.equal(P.waitingShown(0, false), 0);
  assert.equal(P.waitingShown(5, false), 5);
  assert.equal(P.waitingShown(6, false), 6);
  assert.equal(P.waitingShown(7, false), 5);
  assert.equal(P.waitingShown(7, true), 7);
  assert.deepEqual(
    P.selectSideWaitingTopics({ topics: [], projects: [], questions: [] }, 1000),
    [],
    '无等答项时返回空数组（零占位）',
  );

  // 4) FEAT-030 窄轨 miniHotOnes：低号 waiting 按 waitingOrder 置顶，不被 12 条高号 running 挤出前 12
  const runTopics = Array.from({ length: 12 }, (_, i) => makeTopic(`run_${i}`, 500 + i, { state: '在做', tone: 'running' }));
  const lowWaitA = makeTopic('low_wait_a', 12, { state: '等你', tone: 'waiting', board: 'waiting' });
  const lowWaitB = makeTopic('low_wait_b', 15, { state: '等你', tone: 'waiting', board: 'waiting' });
  const lowStop = makeTopic('low_stop', 20, { state: '停住了', tone: 'stopped', board: 'stopped' });
  const miniPicked = P.selectMiniHotTopics(
    [...runTopics, lowWaitA, lowWaitB, lowStop],
    (t) => t.tone === 'running' || t.tone === 'waiting' || t.tone === 'stopped',
    {
      waitingKeys: new Set(['low_wait_a', 'low_wait_b']),
      waitingOrder: new Map([['low_wait_a', 0], ['low_wait_b', 1]]),
      stoppedKeys: new Set(['low_stop']),
      limit: 12,
    },
  );
  assert.equal(miniPicked.length, 12);
  assert.deepEqual(
    miniPicked.slice(0, 4).map((t) => t.key),
    ['low_wait_a', 'low_wait_b', 'low_stop', 'run_11'],
    '窄轨优先排等你（按 waitingOrder 顺序）→ 停住 → 高号在做',
  );
});

test('W51 Wave 4 源码护栏：侧栏顺序/零占位、弹窗 Esc 门控、T379/mobile-native/Composer/UI-B1 与 v63 契约完好', () => {
  const shell = readWeb('client/src/cv/Shell.tsx');
  const question = readWeb('client/src/cv/Question.tsx');
  const cfg = readWeb('client/src/cv/ConfigBar.tsx');
  const qInput = readWeb('client/src/cv/QuestionInput.tsx');
  const coveyCss = readWeb('client/src/cv/covey.css');
  const qInputCss = readWeb('client/src/cv/question-input.css');

  // 1) Shell.tsx：WaitingGroup 在 PinnedGroup 上方且在 #side-projects 之上，无等待项零占位
  const waitIdx = shell.indexOf('{waitingItems.length ? (');
  const pinIdx = shell.indexOf('{pins.length ? <PinnedGroup');
  const projIdx = shell.indexOf('id="side-projects"');
  assert.ok(waitIdx > 0 && pinIdx > waitIdx && projIdx > pinIdx, '侧栏渲染顺序：等你区 → 置顶区 → 专项树');
  assert.match(shell, /data-testid="side-waiting-group"/u);
  assert.match(shell, /data-testid="side-waiting-toggle"/u);
  assert.match(shell, /selectMiniHotTopics\(/u);
  assert.match(shell, /isJumpNextWaitingShortcut/u);
  assert.match(shell, /nextWaitingTopic/u);
  // T379 主副线分区与懒加载完好、⌘K 完好
  assert.match(shell, /data-testid="side-lane-main"/u);
  assert.match(shell, /data-testid="side-lane-side"/u);
  assert.match(shell, /const SearchDialog = lazy\(\(\) => import\('\.\/SearchDialog'\)\);/u);
  assert.match(shell, /e\.key\.toLowerCase\(\) === 'k'/u);

  // 2) Question.tsx：其余按推荐按钮文案包 span、桌面才渲染快捷键提示、无 kbd 与 :focus-visible、焦点来源追踪与快打防竞态到位
  assert.match(question, /data-testid="question-rest-recommended"[\s\S]*?<span>其余按推荐提交<\/span>/u);
  assert.match(question, /\{desktop \? \(\s*<div className="q-hotkey-hint"/u);
  assert.doesNotMatch(question, /<kbd>/u);
  assert.doesNotMatch(question, /:focus-visible/u);
  assert.match(question, /onPointerDownCapture=\{/u);
  assert.match(question, /createCardPointerFocusTracker\(/u);
  assert.match(question, /pendingAdvanceRef\.current/u);
  assert.match(question, /if \(!question \|\| question\.state !== 'open'\)\s*\{\s*hotkeyRef\.current\.active = false;/u);

  // 3) ConfigBar / QuestionInput / Shell 弹层接入捕获阶段 watchPopDismiss，防止 Esc 外泄到问题卡
  assert.match(cfg, /watchPopDismiss\(/u);
  assert.match(qInput, /watchPopDismiss\(/u);
  assert.match(shell, /watchPopDismiss\(/u);

  // 4) CSS 合规：.a-waiting、.qc:focus、.q-hotkey-hint 到位且无硬编码颜色
  assert.match(coveyCss, /\.cv \.a-side \.a-waiting\{/u);
  assert.match(coveyCss, /\.cv \.qc:focus\{outline:none\}/u);
  const hotkeyRule = qInputCss.match(/\.cv \.q-hotkey-hint\s*\{[^}]*\}/u);
  assert.ok(hotkeyRule, 'question-input.css 应定义 .cv .q-hotkey-hint');
  assert.doesNotMatch(hotkeyRule[0], /#[0-9a-fA-F]{3,8}/u);
});
