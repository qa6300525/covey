// 数据约定 v79（covey docs/web.md）：代发草稿完整字段整形、发件校验，以及网页端 5 态交互、占位符拦截、原位二次确认与能力降级行为单测。
// 跑：npm run test:owner-send
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import * as OS from '../client/src/cv/ownerSend.ts';
import * as OW from '../client/src/cv/opWords.ts';
import * as OT from '../client/src/cv/opTrack.ts';
import {
  CONTRACT_VERSION,
  OUTBOX_KINDS,
  OWNER_SEND_ACTIONS,
  OWNER_SEND_PICKS_MAX,
  OWNER_SEND_STATES,
  OWNER_SEND_TEXT_MAX,
} from '../shared/api.interface.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (rel) => readFileSync(join(CV, rel), 'utf8');

const DRAFT_ID = 'a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4';
const DIGEST = '0123456789ab';

const mkDraft = (over = {}) => ({
  id: DRAFT_ID,
  to: '张三',
  state: 'drafted',
  preview: '第一行 第二行',
  created_at: 1700000001,
  updated_at: 1700000099,
  link: 'https://feishu.cn/msg/1',
  to_kind: 'p2p',
  recipient: { name: '张三', department: '基础平台', email: 'zs@example.com' },
  why: '同步联调结论',
  text: '第一行\n第二行',
  digest: DIGEST,
  ...over,
});

test('数据约定升到 v79，发件箱认得 owner_send_act 且常量完整', () => {
  assert.ok(CONTRACT_VERSION >= 79);
  assert.ok(OUTBOX_KINDS.includes('owner_send_act'));
  assert.deepEqual([...OWNER_SEND_STATES], ['drafted', 'choose', 'unsent', 'sending', 'uncertain']);
  assert.deepEqual([...OWNER_SEND_ACTIONS], ['send', 'drop', 'pick', 'ask']);
  assert.equal(OWNER_SEND_TEXT_MAX, 4000);
  assert.equal(OWNER_SEND_PICKS_MAX, 5);
});

test('服务端整形 ownerSendOf：完整保留 v79 字段与多行正文，同时向后兼容 v34 waiting/failed/link', () => {
  const rows = S.ownerSendOf([
    {
      id: DRAFT_ID,
      to: '张三',
      state: 'drafted',
      preview: '第一行 第二行',
      created_at: 1700000001,
      updated_at: 1700000099,
      link: 'https://feishu.cn/msg/1',
      to_kind: 'p2p',
      recipient: { name: '张三', department: '基础平台', email: 'zs@example.com', open_id: 'ou_ignored' },
      why: '交付联调结果',
      text: '第一行\n第二行\n请确认【时间】',
      digest: DIGEST,
      placeholders: ['【时间】', ''],
    },
    {
      id: 'b'.repeat(32),
      to: '张敏',
      state: 'choose',
      preview: '选人',
      created_at: 1700000002,
      to_kind: 'p2p',
      candidates: [
        { index: 0, name: '张敏', department: '算法', email: 'zm1@example.com', open_id: 'ou_1' },
        { index: 1, name: '张敏', department: '产品', email: 'zm2@example.com' },
      ],
    },
    {
      id: 'c'.repeat(32),
      to: '李四',
      state: 'waiting', // v34 旧快照状态兼容
      preview: '旧版只读摘要',
      created_at: 1700000003,
      link: 'javascript:alert(1)', // 非 https 链接丢弃
      digest: 'not-a-digest', // 非法摘要丢弃
      to_kind: 'other',
    },
    {
      id: 'd'.repeat(32),
      to: '王五',
      state: 'unknown_future_state',
      preview: '未知态降级 waiting',
      created_at: 1700000004,
      reason: '网络超时',
    },
  ]);

  assert.equal(rows?.length, 4);
  assert.deepEqual(rows?.[0], {
    id: DRAFT_ID,
    to: '张三',
    state: 'drafted',
    preview: '第一行 第二行',
    created_at: 1700000001,
    link: 'https://feishu.cn/msg/1',
    to_kind: 'p2p',
    recipient: { name: '张三', department: '基础平台', email: 'zs@example.com' },
    why: '交付联调结果',
    text: '第一行\n第二行\n请确认【时间】',
    digest: DIGEST,
    placeholders: ['【时间】'],
    updated_at: 1700000099,
  });
  assert.equal(rows?.[1].state, 'choose');
  assert.deepEqual(rows?.[1].candidates, [
    { index: 0, name: '张敏', department: '算法', email: 'zm1@example.com' },
    { index: 1, name: '张敏', department: '产品', email: 'zm2@example.com' },
  ]);
  assert.equal(rows?.[2].state, 'waiting');
  assert.equal(rows?.[2].link, undefined);
  assert.equal(rows?.[2].digest, undefined);
  assert.equal(rows?.[2].to_kind, undefined);
  assert.equal(rows?.[3].state, 'waiting');
  assert.equal(rows?.[3].reason, '网络超时');
  assert.equal(S.ownerSendOf([]), undefined);
});

test('服务端整形 ownerSendOf（v95）：收件会话和收件人的平台编号原样透传，带空白、过长或不是字符串的不收', () => {
  const [good, odd] = S.ownerSendOf([
    { id: 'd1', to: '张三', state: 'drafted', preview: '周三见', created_at: 17, target_chat_id: 'oc_demo_chat', target_open_id: 'ou_demo_person' },
    { id: 'd2', to: '群', state: 'drafted', preview: 'x', created_at: 17, target_chat_id: 'has space', target_open_id: 'x'.repeat(129) },
  ]);
  assert.equal(good.target_chat_id, 'oc_demo_chat');
  assert.equal(good.target_open_id, 'ou_demo_person');
  assert.equal('target_chat_id' in odd, false);
  assert.equal('target_open_id' in odd, false);
  assert.equal('target_chat_id' in S.ownerSendOf([{ id: 'd3', target_chat_id: 7 }])[0], false);
});

test('发件校验 ownerSendActShape：严格校验 4 个动作的字段、长度与话题归属', () => {
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'send', digest: DIGEST }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'send', digest: DIGEST },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '  改后正文\n第二行  ' }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '改后正文\n第二行' },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'drop' }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'drop' },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'pick', pick: 2 }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'pick', pick: 2 },
  );
  assert.deepEqual(
    C.ownerSendActShape({ draft_id: DRAFT_ID, action: 'ask', words: '  核对数字  ' }, 't1', ''),
    { draft_id: DRAFT_ID, action: 'ask', words: '核对数字' },
  );

  for (const [payload, topic, project] of [
    [{ draft_id: DRAFT_ID, action: 'drop' }, '', ''],
    [{ draft_id: DRAFT_ID, action: 'drop' }, 't1', 'p1'],
    [{ draft_id: 'bad-id', action: 'drop' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'resend' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'drop', extra: 1 }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send', digest: 'short' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '   ' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'send', digest: DIGEST, text: '字'.repeat(OWNER_SEND_TEXT_MAX + 1) }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'pick', pick: -1 }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'pick', pick: OWNER_SEND_PICKS_MAX }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'pick', pick: 1.5 }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'ask', words: '  ' }, 't1', ''],
    [{ draft_id: DRAFT_ID, action: 'ask', words: '问'.repeat(OWNER_SEND_TEXT_MAX + 1) }, 't1', ''],
  ]) {
    assert.ok('error' in C.ownerSendActShape(payload, topic, project), JSON.stringify([payload, topic, project]));
  }
});

test('前端 5 态渲染模型（drafted/choose/unsent/sending/uncertain）与旧版 waiting/failed 兼容', () => {
  // 1. drafted：可编辑正文，主按钮「发送」，提供「不发送」与「先问一句」
  const dDrafted = mkDraft({ state: 'drafted' });
  const vmDrafted = OS.resolveDraftViewModel({
    draft: dDrafted,
    ui: OS.createDraftCardUiState(dDrafted, true),
    canAct: true,
    busy: false,
  });
  assert.equal(vmDrafted.state, 'drafted');
  assert.equal(vmDrafted.meta.label, '待确认');
  assert.equal(vmDrafted.editable, true);
  assert.equal(vmDrafted.showSendBtn, true);
  assert.equal(vmDrafted.sendLabel, '发送');
  assert.equal(vmDrafted.sendDisabled, false);
  assert.equal(vmDrafted.showDropBtn, true);
  assert.equal(vmDrafted.showAskBtn, true);
  assert.equal(vmDrafted.who.name, '张三');
  assert.equal(vmDrafted.who.kindLabel, '私聊');
  assert.equal(vmDrafted.who.meta, '基础平台 · zs@example.com');

  // 2. unsent（含旧快照 failed）：可编辑正文，主按钮变为「重新发送」
  const dUnsent = mkDraft({ state: 'unsent', reason: '网页登录已失效' });
  const vmUnsent = OS.resolveDraftViewModel({
    draft: dUnsent,
    ui: OS.createDraftCardUiState(dUnsent, true),
    canAct: true,
    busy: false,
  });
  assert.equal(vmUnsent.state, 'unsent');
  assert.equal(vmUnsent.meta.label, '未发出');
  assert.equal(vmUnsent.editable, true);
  assert.equal(vmUnsent.showSendBtn, true);
  assert.equal(vmUnsent.sendLabel, '重新发送');
  assert.equal(OS.normalizeDraftState({ state: 'failed' }), 'unsent');

  // 3. choose：显示候选收件人按钮，不显示发送按钮，保留「不发送」与「先问一句」
  const dChoose = mkDraft({
    state: 'choose',
    to: '张敏',
    recipient: undefined,
    candidates: [
      { index: 0, name: '张敏', department: '算法', email: 'zm1@example.com' },
      { index: 1, name: '张敏', department: '产品', email: 'zm2@example.com' },
    ],
  });
  const vmChoose = OS.resolveDraftViewModel({
    draft: dChoose,
    ui: OS.createDraftCardUiState(dChoose, true),
    canAct: true,
    busy: false,
  });
  assert.equal(vmChoose.state, 'choose');
  assert.equal(vmChoose.meta.label, '选收件人');
  assert.equal(vmChoose.showPickButtons, true);
  assert.equal(vmChoose.showSendBtn, false);
  assert.equal(vmChoose.showDropBtn, true);
  assert.equal(vmChoose.showAskBtn, true);
  assert.deepEqual(OS.buildPickPayload(DRAFT_ID, 1), { draft_id: DRAFT_ID, action: 'pick', pick: 1 });
  assert.equal(OS.buildPickPayload(DRAFT_ID, -1), null);
  assert.equal(OS.buildPickPayload(DRAFT_ID, OWNER_SEND_PICKS_MAX), null);

  // 4. sending（含发送后本地短时锁定态）：禁用所有操作，展示发送中锁定态
  const dSending = mkDraft({ state: 'sending' });
  const vmSending = OS.resolveDraftViewModel({
    draft: dSending,
    ui: OS.createDraftCardUiState(dSending, true),
    canAct: true,
    busy: false,
  });
  assert.equal(vmSending.state, 'sending');
  assert.equal(vmSending.showSendingLocked, true);
  assert.equal(vmSending.showSendBtn, false);
  assert.equal(vmSending.showDropBtn, false);
  assert.equal(vmSending.showAskBtn, false);
  const vmLocalSending = OS.resolveDraftViewModel({
    draft: dDrafted,
    ui: OS.createDraftCardUiState(dDrafted, true),
    canAct: true,
    busy: false,
    localSending: true,
  });
  assert.equal(vmLocalSending.state, 'sending');
  assert.equal(vmLocalSending.showSendingLocked, true);

  // 5. uncertain：展示待核对提醒与「去飞书会话核对」，严禁展示发送/重发按钮
  const dUncertain = mkDraft({ state: 'uncertain', reason: '页面超时，未读回消息编号' });
  const vmUncertain = OS.resolveDraftViewModel({
    draft: dUncertain,
    ui: OS.createDraftCardUiState(dUncertain, true),
    canAct: true,
    busy: false,
  });
  assert.equal(vmUncertain.state, 'uncertain');
  assert.equal(vmUncertain.meta.label, '待核对');
  assert.equal(vmUncertain.showUncertainNote, true);
  assert.equal(vmUncertain.showSendBtn, false);
  assert.equal(vmUncertain.showDropBtn, false);
  assert.equal(vmUncertain.feishuLinkLabel, '去飞书会话核对');

  // 旧版 waiting 兼容：无候选人进 drafted，有候选人进 choose
  assert.equal(OS.normalizeDraftState({ state: 'waiting' }), 'drafted');
  assert.equal(
    OS.normalizeDraftState({ state: 'waiting', candidates: [{ index: 0, name: '张敏' }] }),
    'choose',
  );
});

test('未填占位符实时检测与拦截：有占位符时阻止误发，在框内改掉后立即放行并携 digest 提交', () => {
  const draft = mkDraft({
    text: '周报已发，请于【日期】前确认 {{owner}}，另核对 TODO 与 xx月 指标。',
    placeholders: ['【日期】', '{{owner}}', 'TODO', 'xx月'],
  });
  let ui = OS.createDraftCardUiState(draft, true);

  // 初始带占位符：视图禁用发送，validateDraftSend 明确拦截
  const blockedVm = OS.resolveDraftViewModel({ draft, ui, canAct: true, busy: false });
  assert.deepEqual(blockedVm.placeholders, ['【日期】', '{{owner}}', 'TODO', 'xx月']);
  assert.equal(blockedVm.sendDisabled, true);
  assert.match(blockedVm.sendDisabledHint, /【日期】/u);
  const blockedCheck = OS.validateDraftSend(draft, ui.text, ui.dirty);
  assert.equal(blockedCheck.ok, false);
  assert.equal(blockedCheck.code, 'placeholders');

  // 用户原地编辑正文并全部替换为真实内容
  ui = OS.draftCardUiReducer(ui, {
    type: 'edit_text',
    value: '  周报已发，请于 12 月 8 日前确认张三，另核对 12月 指标。\n辛苦查看  ',
  });
  assert.equal(ui.dirty, true);

  const readyVm = OS.resolveDraftViewModel({ draft, ui, canAct: true, busy: false });
  assert.deepEqual(readyVm.placeholders, []);
  assert.equal(readyVm.sendDisabled, false);

  const okCheck = OS.validateDraftSend(draft, ui.text, ui.dirty);
  assert.equal(okCheck.ok, true);
  assert.equal(okCheck.edited, true);
  assert.deepEqual(okCheck.payload, {
    draft_id: DRAFT_ID,
    action: 'send',
    digest: DIGEST,
    text: '周报已发，请于 12 月 8 日前确认张三，另核对 12月 指标。\n辛苦查看',
  });

  // 未改动正文时提交：携带 digest 且省略 text（按原文发出）
  const cleanDraft = mkDraft({ text: '已确认上线时间。' });
  const cleanUi = OS.createDraftCardUiState(cleanDraft, true);
  const cleanCheck = OS.validateDraftSend(cleanDraft, cleanUi.text, cleanUi.dirty);
  assert.equal(cleanCheck.ok, true);
  assert.equal(cleanCheck.edited, false);
  assert.deepEqual(cleanCheck.payload, {
    draft_id: DRAFT_ID,
    action: 'send',
    digest: DIGEST,
  });

  // 空正文与超 4000 字拦截
  assert.equal(OS.validateDraftSend(cleanDraft, '   ', true).code, 'empty');
  assert.equal(OS.validateDraftSend(cleanDraft, '字'.repeat(OWNER_SEND_TEXT_MAX + 1), true).code, 'too_long');
});

test('不发送原位二次确认与先问一句交互状态机：互斥切换、取消不作废、编辑防被服务端静默覆盖', () => {
  const draft = mkDraft({ text: '原始正文' });
  let ui = OS.createDraftCardUiState(draft, true);

  // 点击「不发送」进入原位确认栏
  ui = OS.draftCardUiReducer(ui, { type: 'open_drop_confirm' });
  assert.equal(ui.confirmDrop, true);
  assert.equal(ui.askOpen, false);
  const confirmVm = OS.resolveDraftViewModel({ draft, ui, canAct: true, busy: false });
  assert.equal(confirmVm.showDropConfirm, true);
  assert.equal(confirmVm.showDropBtn, false);
  assert.deepEqual(OS.buildDropPayload(DRAFT_ID), { draft_id: DRAFT_ID, action: 'drop' });

  // 点击「取消」退出确认栏且不作废草稿
  ui = OS.draftCardUiReducer(ui, { type: 'cancel_drop_confirm' });
  assert.equal(ui.confirmDrop, false);

  // 点击「先问一句」展开输入框，并自动收起确认栏
  ui = OS.draftCardUiReducer(ui, { type: 'open_drop_confirm' });
  ui = OS.draftCardUiReducer(ui, { type: 'open_ask' });
  assert.equal(ui.askOpen, true);
  assert.equal(ui.confirmDrop, false);
  assert.equal(OS.validateDraftAsk(DRAFT_ID, '   ').ok, false);
  ui = OS.draftCardUiReducer(ui, { type: 'edit_ask', value: '数字核对过吗？' });
  const askRes = OS.validateDraftAsk(DRAFT_ID, ui.askWords);
  assert.equal(askRes.ok, true);
  assert.deepEqual(askRes.payload, { draft_id: DRAFT_ID, action: 'ask', words: '数字核对过吗？' });
  ui = OS.draftCardUiReducer(ui, { type: 'ask_sent' });
  assert.equal(ui.askOpen, false);
  assert.equal(ui.askWords, '');
  assert.equal(ui.text, '原始正文', '先问一句发出后草稿正文保持不动');

  // 服务端推送新摘要：未编辑时自动同步，已编辑时保留用户输入并亮起同步提示
  ui = OS.draftCardUiReducer(ui, { type: 'sync_server', digest: 'fedcba987654', text: '服务端新版正文' });
  assert.equal(ui.text, '服务端新版正文');
  assert.equal(ui.serverUpdated, false);

  ui = OS.draftCardUiReducer(ui, { type: 'edit_text', value: '我手改的正文' });
  ui = OS.draftCardUiReducer(ui, { type: 'sync_server', digest: '112233445566', text: '服务端第三版' });
  assert.equal(ui.text, '我手改的正文', '用户正在改稿时不得静默覆盖输入');
  assert.equal(ui.serverUpdated, true);
  ui = OS.draftCardUiReducer(ui, { type: 'apply_server' });
  assert.equal(ui.text, '服务端第三版');
  assert.equal(ui.dirty, false);
  assert.equal(ui.serverUpdated, false);
});

test('网页改稿后发送失败转未发出：服务端带回已改正文时清掉 dirty 且不误报草稿原文刚有更新', () => {
  const initialDraft = mkDraft({ state: 'drafted', digest: 'aaa111222333', text: '原版：周五上线' });
  let ui = OS.createDraftCardUiState(initialDraft, true);

  // 用户在网页改稿（带首尾空白）并提交发送
  ui = OS.draftCardUiReducer(ui, { type: 'edit_text', value: '  改后：周六上线  ' });
  assert.equal(ui.dirty, true);
  assert.equal(ui.serverUpdated, false);
  const firstSend = OS.validateDraftSend(initialDraft, ui.text, ui.dirty);
  assert.equal(firstSend.ok, true);
  assert.equal(firstSend.payload.text, '改后：周六上线');

  // 发送器失败转为 unsent，服务端快照带回已落盘的改后正文与新 digest
  const unsentDraft = mkDraft({
    state: 'unsent',
    digest: 'bbb444555666',
    text: '改后：周六上线',
    reason: '飞书网页登录已失效',
  });
  ui = OS.draftCardUiReducer(ui, { type: 'sync_server', digest: unsentDraft.digest, text: unsentDraft.text });
  assert.equal(ui.dirty, false, '服务端原文与当前框内一致时必须清掉 dirty，不再显示已修改/还原原文');
  assert.equal(ui.serverUpdated, false, '不得误报“草稿原文刚有更新”');
  assert.equal(ui.text, '改后：周六上线');
  assert.equal(ui.syncedText, '改后：周六上线');
  assert.equal(ui.syncedDigest, 'bbb444555666');

  // 此时点「重新发送」直接按新 digest 发出，无需重复带 text
  const retryVm = OS.resolveDraftViewModel({ draft: unsentDraft, ui, canAct: true, busy: false });
  assert.equal(retryVm.sendLabel, '重新发送');
  assert.equal(retryVm.sendDisabled, false);
  const retryCheck = OS.validateDraftSend(unsentDraft, ui.text, ui.dirty);
  assert.equal(retryCheck.ok, true);
  assert.deepEqual(retryCheck.payload, { draft_id: DRAFT_ID, action: 'send', digest: 'bbb444555666' });

  // 反例：若用户在改稿，而服务端发来了另一份不同正文，仍保留用户输入并提示原文刚有更新
  ui = OS.draftCardUiReducer(ui, { type: 'edit_text', value: '改后：周日上线' });
  ui = OS.draftCardUiReducer(ui, { type: 'sync_server', digest: 'ccc777888999', text: '飞书端改版：下周一上线' });
  assert.equal(ui.dirty, true);
  assert.equal(ui.serverUpdated, true);
  assert.equal(ui.text, '改后：周日上线');
});

test('能力探测与旧版 Bridge 只读降级、看板聚合排序、发件追踪与 opLine 说法', () => {
  // settings.ops 不含 owner_send_act 或群话题仅允许 seen/topic_pin 时自动降级只读
  assert.equal(OS.canActOwnerSend(undefined), false);
  assert.equal(OS.canActOwnerSend(['say', 'bg_stop']), false);
  assert.equal(OS.canActOwnerSend(['say', 'owner_send_act']), true);
  assert.equal(OS.canActOwnerSend(['owner_send_act'], { ops: ['seen', 'topic_pin'] }), false);
  assert.equal(OS.canActOwnerSend(['owner_send_act'], {}), true);

  const dDrafted = mkDraft({ state: 'drafted' });
  const roVm = OS.resolveDraftViewModel({
    draft: dDrafted,
    ui: OS.createDraftCardUiState(dDrafted, true),
    canAct: false,
    busy: false,
  });
  assert.equal(roVm.editable, false);
  assert.equal(roVm.showSendBtn, false);
  assert.equal(roVm.showDropBtn, false);
  assert.equal(roVm.showAskBtn, false);
  assert.equal(roVm.showReadonlyNote, true);
  assert.equal(roVm.feishuLinkLabel, '去飞书看原卡');

  // 即使具备 owner_send_act，缺少合法 digest 的旧快照也安全降级只读
  const legacyDraft = mkDraft({ state: 'waiting', digest: undefined, text: undefined, preview: '旧版摘要' });
  const legacyVm = OS.resolveDraftViewModel({
    draft: legacyDraft,
    ui: OS.createDraftCardUiState(legacyDraft, true),
    canAct: true,
    busy: false,
  });
  assert.equal(legacyVm.editable, false);
  assert.equal(legacyVm.showSendBtn, false);
  assert.equal(legacyVm.showReadonlyNote, true);

  // 看板汇总排序：drafted/choose 在前，unsent 次之，uncertain/sending 在后，且尊重已作废隐去集合
  const topics = [
    { key: 't1', number: 101, title: '话题一', owner_send: [mkDraft({ id: '1'.repeat(32), state: 'sending' })] },
    { key: 't2', number: 102, title: '话题二', owner_send: [mkDraft({ id: '2'.repeat(32), state: 'drafted', updated_at: 200 })] },
    { key: 't3', number: 103, title: '话题三', owner_send: [mkDraft({ id: '3'.repeat(32), state: 'unsent', updated_at: 300 })] },
  ];
  const board = OS.collectBoardDrafts(topics);
  assert.deepEqual(board.items.map((x) => x.state), ['drafted', 'unsent', 'sending']);
  assert.equal(board.total, 3);
  assert.equal(board.actionable, 2);

  const hidden = new Set([OS.draftSnapshotKey('t2', topics[1].owner_send[0])]);
  assert.equal(OS.collectBoardDrafts(topics, hidden).total, 2);
  assert.match(OS.topicBannerSummary([mkDraft({ to_kind: 'group', recipient: { name: '发布群' } })]), /发给 发布群（群聊） · 待确认/u);

  // opWords 与 opTrack 接入
  assert.equal(
    OW.opLine({ kind: 'owner_send_act', payload: { draft_id: DRAFT_ID, action: 'send' }, state: 'done', message: '已开始以你的身份发给张三' }),
    '已开始以你的身份发给张三',
  );
  assert.equal(
    OW.opLine({ kind: 'owner_send_act', payload: { draft_id: DRAFT_ID, action: 'drop' }, state: 'new', message: '' }),
    '代发草稿：已发出，等 Covey 处理…',
  );
  const plan = OT.pullPlan({ kind: 'owner_send_act', topic_key: 't1', payload: { draft_id: DRAFT_ID, action: 'send' } }, true);
  assert.ok(plan.follow.some((p) => p.t === 'snapshot'), 'owner_send_act 回执跟进必须同步拉取 snapshot');
  const expDrop = OT.expectation({ op_id: 'op1', kind: 'owner_send_act', topic_key: 't1', payload: { draft_id: DRAFT_ID, action: 'drop' } }, new Set());
  assert.equal(expDrop({ snap: { topics: [{ key: 't1', owner_send: [mkDraft()] }] } }), false);
  assert.equal(expDrop({ snap: { topics: [{ key: 't1', owner_send: [] }] } }), true);
  const expPick = OT.expectation({ op_id: 'op2', kind: 'owner_send_act', topic_key: 't1', payload: { draft_id: DRAFT_ID, action: 'pick', pick: 0 } }, new Set());
  assert.equal(expPick({ snap: { topics: [{ key: 't1', owner_send: [mkDraft({ state: 'choose' })] }] } }), false);
  assert.equal(expPick({ snap: { topics: [{ key: 't1', owner_send: [mkDraft({ state: 'drafted' })] }] } }), true);
  assert.equal(OT.expectation({ op_id: 'op3', kind: 'owner_send_act', topic_key: 't1', payload: { draft_id: DRAFT_ID, action: 'ask', words: 'hi' } }, new Set()), null);
});

test('组件接线与样式合规守卫：无原生 confirm、全量进 @layer ui/phone、零裸 hex、双端接入看板与话题页', () => {
  const card = readCv('OwnerSendCard.tsx');
  assert.doesNotMatch(card, /\bconfirm\s*\(/u, '不发送必须用原位二次确认，禁止浏览器原生 confirm');
  assert.match(card, /useWebOps\(/u);
  assert.match(card, /canActOwnerSend\(/u);
  assert.match(card, /useOutboxOp\(/u);
  assert.match(card, /kind:\s*'owner_send_act'/u);
  assert.match(card, /isComposing/u, '先问一句回车提交必须避开中文输入法组字态');

  const board = readCv('Board.tsx');
  assert.match(board, /<OwnerSendBoardPanel topics=\{topics\} \/>/u);
  const topicPage = readCv('TopicPage.tsx');
  assert.match(topicPage, /<OwnerSendTopicBanner topic=\{t\} \/>/u);

  const css = readCv('owner-send.css');
  const root = postcss.parse(css);
  const topAt = root.nodes.filter((n) => n.type !== 'comment');
  assert.ok(topAt.some((n) => n.type === 'atrule' && n.name === 'layer' && n.params === 'ui'));
  assert.ok(topAt.some((n) => n.type === 'atrule' && n.name === 'layer' && n.params === 'phone'));
  const stripped = css.replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.doesNotMatch(stripped, /#[0-9a-fA-F]{3,8}\b/u, 'owner-send.css 不得含裸十六进制色值');
  assert.doesNotMatch(stripped, /(?<![\w-])\d+(?:\.\d+)?vh\b/u, 'owner-send.css 不得使用裸 vh');
});
