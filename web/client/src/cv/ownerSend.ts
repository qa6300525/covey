/** 代发草稿（数据约定 v79）的前端纯逻辑：状态归一化、占位符实时检测、收件人格式化、发件校验与交互状态机。 */
import {
  OWNER_SEND_PICKS_MAX,
  OWNER_SEND_TEXT_MAX,
  type OwnerSendActPayload,
  type OwnerSendCandidate,
  type OwnerSendDraft,
  type SnapshotTopic,
} from '@shared/api.interface';
import { topicAllows } from './groups';
import { canDo } from './webOps';

export type NormalizedOwnerSendState = 'drafted' | 'choose' | 'unsent' | 'sending' | 'uncertain';

export interface DraftStateMeta {
  state: NormalizedOwnerSendState;
  label: string;
  tone: 'waiting' | 'stopped' | 'running';
  summary: string;
  actionable: boolean;
}

export interface FormattedRecipient {
  name: string;
  meta: string;
  kindLabel: string;
}

export interface FormattedCandidate {
  index: number;
  name: string;
  meta: string;
}

export interface BoardDraftEntry {
  topic: SnapshotTopic;
  draft: OwnerSendDraft;
  state: NormalizedOwnerSendState;
}

export type DraftSendValidation =
  | { ok: true; payload: OwnerSendActPayload; edited: boolean }
  | {
      ok: false;
      code: 'state' | 'digest' | 'empty' | 'too_long' | 'placeholders';
      message: string;
      placeholders?: string[];
    };

export type DraftAskValidation =
  | { ok: true; payload: OwnerSendActPayload }
  | { ok: false; code: 'empty' | 'too_long'; message: string };

const DIGEST_RE = /^[0-9a-f]{12}$/iu;

// 与 covey/core/owner_send.py PLACEHOLDER 保持一致：在网页编辑正文时实时拦截未填占位符，避免提交后被拒
const PLACEHOLDER_RE =
  /【[^】\n]{1,30}】|\{\{[^{}\n]{0,40}\}\}|\$\{[^{}\n]{1,40}\}|<[^<>\n]{0,10}(?:待|填|此处|这里)[^<>\n]{0,10}>|[[［](?:待|填)[^\]］\n]{0,20}[\]］]|(?<![A-Za-z])(?:TODO|TBD|FIXME|XXX)(?![A-Za-z])|待填|[Xx]{2,}(?:月|日|号|点|时|分|元|个|人)/gu;

const MAX_PLACEHOLDERS = 10;

const STATE_META: Readonly<Record<NormalizedOwnerSendState, DraftStateMeta>> = {
  drafted: {
    state: 'drafted',
    label: '待确认',
    tone: 'waiting',
    summary: '确认后以你的身份发出',
    actionable: true,
  },
  choose: {
    state: 'choose',
    label: '选收件人',
    tone: 'waiting',
    summary: '找到多位同名联系人，请先点选收件人',
    actionable: true,
  },
  unsent: {
    state: 'unsent',
    label: '未发出',
    tone: 'stopped',
    summary: '上次没发出，核对后可重新发送',
    actionable: true,
  },
  sending: {
    state: 'sending',
    label: '发送中',
    tone: 'running',
    summary: '正在以你的身份发送，请稍候',
    actionable: false,
  },
  uncertain: {
    state: 'uncertain',
    label: '待核对',
    tone: 'stopped',
    summary: '可能已发出但没能确认，不会自动重发',
    actionable: false,
  },
};

/** 将 v79 五态与旧版 v34 快照状态（waiting / failed）统一映射到前端五态 */
export function normalizeDraftState(draft: Pick<OwnerSendDraft, 'state' | 'recipient' | 'candidates'>): NormalizedOwnerSendState {
  const raw: string = String(draft.state || '').trim();
  if (raw === 'choose') return 'choose';
  if (raw === 'unsent' || raw === 'failed') return 'unsent';
  if (raw === 'sending') return 'sending';
  if (raw === 'uncertain') return 'uncertain';
  if (raw === 'drafted' || raw === 'waiting') {
    if (!draft.recipient?.name && (draft.candidates?.length ?? 0) > 0) return 'choose';
    return 'drafted';
  }
  return 'drafted';
}

export function draftStateMeta(state: NormalizedOwnerSendState): DraftStateMeta {
  return STATE_META[state];
}

/** 从草稿文本中提取去重后的未填占位符列表（保序，最多 10 个） */
export function findPlaceholders(text: string): string[] {
  const out: string[] = [];
  if (!text) return out;
  for (const m of text.matchAll(PLACEHOLDER_RE)) {
    const token: string = m[0];
    if (!out.includes(token)) {
      out.push(token);
      if (out.length >= MAX_PLACEHOLDERS) break;
    }
  }
  return out;
}

/** 草稿初始展示/编辑正文：优先用 v79 完整 text，旧版快照退回 preview */
export function draftInitialText(draft: Pick<OwnerSendDraft, 'text' | 'preview'>): string {
  if (typeof draft.text === 'string' && draft.text.length > 0) return draft.text;
  return typeof draft.preview === 'string' ? draft.preview : '';
}

/** 当前正文中的未填占位符：已编辑时实时按编辑器文本重算，未编辑时合并服务端透出项 */
export function activePlaceholders(
  draft: Pick<OwnerSendDraft, 'text' | 'preview' | 'placeholders'>,
  currentText: string,
  edited: boolean,
): string[] {
  const live: string[] = findPlaceholders(currentText);
  if (edited) return live;
  const server: string[] = Array.isArray(draft.placeholders) ? draft.placeholders.filter(Boolean) : [];
  if (!server.length) return live;
  if (typeof draft.text !== 'string' || !draft.text) {
    return [...new Set([...server, ...live])].slice(0, MAX_PLACEHOLDERS);
  }
  const out: string[] = [...live];
  for (const item of server) {
    if (currentText.includes(item) && !out.includes(item)) {
      out.push(item);
      if (out.length >= MAX_PLACEHOLDERS) break;
    }
  }
  return out;
}

/** 当前 Bridge 和该话题是否允许在网页直接操作代发草稿 */
export function canActOwnerSend(
  ops: readonly string[] | null | undefined,
  topic?: Pick<SnapshotTopic, 'ops'>,
): boolean {
  if (!canDo(ops, 'owner_send_act')) return false;
  return topic ? topicAllows(topic, 'owner_send_act') : true;
}

/** 草稿是否具备在网页编辑并发送的条件（需要 owner_send_act 能力、处于可发态且带合法 12 位 digest） */
export function canEditAndSendDraft(
  draft: Pick<OwnerSendDraft, 'state' | 'recipient' | 'candidates' | 'digest'>,
  canAct: boolean,
): boolean {
  if (!canAct) return false;
  const state: NormalizedOwnerSendState = normalizeDraftState(draft);
  if (state !== 'drafted' && state !== 'unsent') return false;
  return typeof draft.digest === 'string' && DIGEST_RE.test(draft.digest.trim());
}

/** 格式化已解析收件人信息（姓名、部门/邮箱、私聊或群聊标记） */
export function formatRecipient(draft: Pick<OwnerSendDraft, 'to' | 'to_kind' | 'recipient'>): FormattedRecipient {
  const name: string = (draft.recipient?.name || draft.to || '').trim() || '收件人待定';
  const metaParts: string[] = [draft.recipient?.department, draft.recipient?.email]
    .map((s: string | undefined) => (s ?? '').trim())
    .filter(Boolean);
  const kindLabel: string = draft.to_kind === 'group' ? '群聊' : draft.to_kind === 'p2p' ? '私聊' : '';
  return { name, meta: metaParts.join(' · '), kindLabel };
}

/** 格式化候选收件人条目（choose 态） */
export function formatCandidate(c: OwnerSendCandidate): FormattedCandidate {
  const metaParts: string[] = [c.department, c.email]
    .map((s: string | undefined) => (s ?? '').trim())
    .filter(Boolean);
  return { index: c.index, name: c.name.trim() || `候选人 ${c.index + 1}`, meta: metaParts.join(' · ') };
}

/** 校验并构造 send 发件载荷：阻止空正文、超长正文、未填占位符和缺摘要误发 */
export function validateDraftSend(
  draft: Pick<OwnerSendDraft, 'id' | 'state' | 'recipient' | 'candidates' | 'text' | 'preview' | 'digest' | 'placeholders'>,
  currentText: string,
  edited: boolean,
): DraftSendValidation {
  const state: NormalizedOwnerSendState = normalizeDraftState(draft);
  if (state !== 'drafted' && state !== 'unsent') {
    return { ok: false, code: 'state', message: '当前草稿状态不能发送' };
  }
  const digest: string = typeof draft.digest === 'string' ? draft.digest.trim().toLowerCase() : '';
  if (!DIGEST_RE.test(digest)) {
    return { ok: false, code: 'digest', message: '缺少草稿校验摘要，请刷新或去飞书原卡确认' };
  }
  const trimmed: string = currentText.trim();
  if (!trimmed) {
    return { ok: false, code: 'empty', message: '正文不能为空，请写上要发送的内容' };
  }
  if (trimmed.length > OWNER_SEND_TEXT_MAX) {
    return { ok: false, code: 'too_long', message: `正文超过 ${OWNER_SEND_TEXT_MAX} 字上限，请精简后再发送` };
  }
  const blanks: string[] = activePlaceholders(draft, currentText, edited);
  if (blanks.length > 0) {
    return {
      ok: false,
      code: 'placeholders',
      message: `正文里还有未填的占位符（${blanks.slice(0, 3).join('、')}），请先替换后再发送`,
      placeholders: blanks,
    };
  }
  const baseTrimmed: string = (draft.text ?? '').trim();
  const changed: boolean = edited && trimmed !== baseTrimmed;
  const payload: OwnerSendActPayload = changed
    ? { draft_id: draft.id, action: 'send', digest, text: trimmed }
    : { draft_id: draft.id, action: 'send', digest };
  return { ok: true, payload, edited: changed };
}

export function buildDropPayload(draftId: string): OwnerSendActPayload {
  return { draft_id: draftId, action: 'drop' };
}

export function buildPickPayload(draftId: string, pickIndex: number): OwnerSendActPayload | null {
  if (!Number.isInteger(pickIndex) || pickIndex < 0 || pickIndex >= OWNER_SEND_PICKS_MAX) return null;
  return { draft_id: draftId, action: 'pick', pick: pickIndex };
}

export function validateDraftAsk(draftId: string, words: string): DraftAskValidation {
  const trimmed: string = words.trim();
  if (!trimmed) {
    return { ok: false, code: 'empty', message: '先写上要问话题的话，再点发给话题' };
  }
  if (trimmed.length > OWNER_SEND_TEXT_MAX) {
    return { ok: false, code: 'too_long', message: `追问内容超过 ${OWNER_SEND_TEXT_MAX} 字上限` };
  }
  return { ok: true, payload: { draft_id: draftId, action: 'ask', words: trimmed } };
}

/** 构造单条草稿快照版本键，用于局部乐观态在服务端推回新态后自动让位 */
export function draftSnapshotKey(topicKey: string, draft: Pick<OwnerSendDraft, 'id' | 'state' | 'digest' | 'updated_at'>): string {
  return `${topicKey}:${draft.id}:${draft.digest ?? ''}:${draft.state}:${draft.updated_at ?? ''}`;
}

/** 从看板话题列表汇总代发草稿条目（待处理态排在前，发送中/待核对排在后） */
export function collectBoardDrafts(
  topics: readonly SnapshotTopic[],
  hiddenKeys?: ReadonlySet<string>,
): { items: BoardDraftEntry[]; total: number; actionable: number } {
  const items: BoardDraftEntry[] = [];
  for (const topic of topics) {
    for (const draft of topic.owner_send ?? []) {
      if (hiddenKeys?.has(draftSnapshotKey(topic.key, draft))) continue;
      items.push({ topic, draft, state: normalizeDraftState(draft) });
    }
  }
  const rank = (s: NormalizedOwnerSendState): number =>
    s === 'choose' || s === 'drafted' ? 0 : s === 'unsent' ? 1 : s === 'uncertain' ? 2 : 3;
  items.sort((a: BoardDraftEntry, b: BoardDraftEntry) => {
    const r: number = rank(a.state) - rank(b.state);
    if (r !== 0) return r;
    return (b.draft.updated_at ?? b.draft.created_at ?? 0) - (a.draft.updated_at ?? a.draft.created_at ?? 0);
  });
  const actionable: number = items.filter((e: BoardDraftEntry) => draftStateMeta(e.state).actionable).length;
  return { items, total: items.length, actionable };
}

/** 话题页顶部轻提示带的一句话摘要 */
export function topicBannerSummary(drafts: readonly OwnerSendDraft[]): string {
  if (!drafts.length) return '';
  if (drafts.length === 1) {
    const d: OwnerSendDraft = drafts[0];
    const who: FormattedRecipient = formatRecipient(d);
    const meta: DraftStateMeta = draftStateMeta(normalizeDraftState(d));
    const kindSuffix: string = who.kindLabel ? `（${who.kindLabel}）` : '';
    return `发给 ${who.name}${kindSuffix} · ${meta.label}`;
  }
  const first: FormattedRecipient = formatRecipient(drafts[0]);
  const actionable: number = drafts.filter((d: OwnerSendDraft) => draftStateMeta(normalizeDraftState(d)).actionable).length;
  return actionable > 0
    ? `${drafts.length} 条代发草稿（${actionable} 条待处理 · ${first.name} 等）`
    : `${drafts.length} 条代发草稿（${first.name} 等）`;
}

/* ---------- 单张草稿卡的交互状态机（OwnerSendCard 与行为单测共用） ---------- */

export interface DraftCardUiState {
  expanded: boolean;
  text: string;
  dirty: boolean;
  syncedDigest: string;
  syncedText: string;
  serverUpdated: boolean;
  confirmDrop: boolean;
  askOpen: boolean;
  askWords: string;
  localError: string;
}

export type DraftCardUiAction =
  | { type: 'toggle_expand'; open?: boolean }
  | { type: 'edit_text'; value: string }
  | { type: 'reset_text' }
  | { type: 'sync_server'; digest: string; text: string }
  | { type: 'apply_server' }
  | { type: 'open_drop_confirm' }
  | { type: 'cancel_drop_confirm' }
  | { type: 'open_ask' }
  | { type: 'close_ask' }
  | { type: 'edit_ask'; value: string }
  | { type: 'ask_sent' }
  | { type: 'set_error'; message: string };

export function createDraftCardUiState(
  draft: Pick<OwnerSendDraft, 'text' | 'preview' | 'digest'>,
  defaultExpanded = false,
): DraftCardUiState {
  const initial: string = draftInitialText(draft);
  return {
    expanded: defaultExpanded,
    text: initial,
    dirty: false,
    syncedDigest: draft.digest ?? '',
    syncedText: initial,
    serverUpdated: false,
    confirmDrop: false,
    askOpen: false,
    askWords: '',
    localError: '',
  };
}

export function draftCardUiReducer(state: DraftCardUiState, action: DraftCardUiAction): DraftCardUiState {
  switch (action.type) {
    case 'toggle_expand': {
      const next: boolean = action.open ?? !state.expanded;
      return {
        ...state,
        expanded: next,
        ...(next ? {} : { confirmDrop: false, localError: '' }),
      };
    }
    case 'edit_text':
      return {
        ...state,
        text: action.value,
        dirty: action.value.trim() !== state.syncedText.trim(),
        localError: '',
      };
    case 'reset_text':
      return {
        ...state,
        text: state.syncedText,
        dirty: false,
        serverUpdated: false,
        localError: '',
      };
    case 'sync_server': {
      if (action.digest === state.syncedDigest && action.text === state.syncedText) return state;
      if (!state.dirty) {
        return {
          ...state,
          text: action.text,
          syncedDigest: action.digest,
          syncedText: action.text,
          serverUpdated: false,
          localError: '',
        };
      }
      const stillDirty: boolean = state.text.trim() !== action.text.trim();
      return {
        ...state,
        ...(stillDirty ? {} : { text: action.text, localError: '' }),
        syncedDigest: action.digest,
        syncedText: action.text,
        dirty: stillDirty,
        serverUpdated: stillDirty,
      };
    }
    case 'apply_server':
      return {
        ...state,
        text: state.syncedText,
        dirty: false,
        serverUpdated: false,
        localError: '',
      };
    case 'open_drop_confirm':
      return { ...state, confirmDrop: true, askOpen: false, localError: '' };
    case 'cancel_drop_confirm':
      return { ...state, confirmDrop: false, localError: '' };
    case 'open_ask':
      return { ...state, askOpen: true, confirmDrop: false, localError: '' };
    case 'close_ask':
      return { ...state, askOpen: false, localError: '' };
    case 'edit_ask':
      return { ...state, askWords: action.value, localError: '' };
    case 'ask_sent':
      return { ...state, askOpen: false, askWords: '', localError: '' };
    case 'set_error':
      return { ...state, localError: action.message };
    default:
      return state;
  }
}

/* ---------- 单张草稿卡视图模型推导（OwnerSendCardView 与行为单测共用单一真源） ---------- */

export interface DraftCardViewModel {
  state: NormalizedOwnerSendState;
  meta: DraftStateMeta;
  who: FormattedRecipient;
  editable: boolean;
  placeholders: string[];
  trimmedLen: number;
  emptyBody: boolean;
  tooLong: boolean;
  showSendBtn: boolean;
  sendLabel: '发送' | '重新发送';
  sendDisabled: boolean;
  sendDisabledHint: string;
  showDropBtn: boolean;
  showDropConfirm: boolean;
  showAskBtn: boolean;
  showAskBox: boolean;
  showPickButtons: boolean;
  showSendingLocked: boolean;
  showUncertainNote: boolean;
  showReadonlyNote: boolean;
  readonlyReason: string;
  feishuLinkLabel: string;
}

export function resolveDraftViewModel(params: {
  draft: OwnerSendDraft;
  ui: Pick<DraftCardUiState, 'text' | 'dirty' | 'confirmDrop' | 'askOpen'>;
  canAct: boolean;
  busy: boolean;
  localSending?: boolean;
}): DraftCardViewModel {
  const { draft, ui, canAct, busy, localSending = false } = params;
  const state: NormalizedOwnerSendState = localSending ? 'sending' : normalizeDraftState(draft);
  const meta: DraftStateMeta = draftStateMeta(state);
  const who: FormattedRecipient = formatRecipient(draft);
  const editable: boolean = canEditAndSendDraft({ ...draft, state }, canAct);
  const placeholders: string[] = activePlaceholders(draft, ui.text, ui.dirty);
  const trimmedLen: number = ui.text.trim().length;
  const emptyBody: boolean = trimmedLen === 0;
  const tooLong: boolean = trimmedLen > OWNER_SEND_TEXT_MAX;
  const isSendableState: boolean = state === 'drafted' || state === 'unsent';
  const isInteractiveState: boolean = isSendableState || state === 'choose';

  const sendDisabledHint: string =
    placeholders.length > 0
      ? `正文还有未填占位符（${placeholders.slice(0, 3).join('、')}），请先替换后再发送`
      : emptyBody
        ? '正文不能为空'
        : tooLong
          ? `正文超过 ${OWNER_SEND_TEXT_MAX} 字上限`
          : '';

  const showSendBtn: boolean = canAct && isSendableState && editable;
  const sendDisabled: boolean = !showSendBtn || busy || placeholders.length > 0 || emptyBody || tooLong;
  const showDropConfirm: boolean = canAct && isInteractiveState && ui.confirmDrop;
  const showAskBox: boolean = canAct && isInteractiveState && ui.askOpen;
  const showDropBtn: boolean = canAct && isInteractiveState && !ui.confirmDrop;
  const showAskBtn: boolean = canAct && isInteractiveState && !ui.askOpen;
  const showPickButtons: boolean = canAct && state === 'choose';
  const showSendingLocked: boolean = state === 'sending';
  const showUncertainNote: boolean = state === 'uncertain';
  const missingDigest: boolean = canAct && isSendableState && !editable;
  const showReadonlyNote: boolean = (!canAct && isInteractiveState) || missingDigest;
  const readonlyReason: string = missingDigest
    ? '当前草稿缺少校验摘要，请刷新或去飞书原卡确认。'
    : '当前服务版本不支持网页直接确认，请去飞书原卡处理。';

  return {
    state,
    meta,
    who,
    editable,
    placeholders,
    trimmedLen,
    emptyBody,
    tooLong,
    showSendBtn,
    sendLabel: state === 'unsent' ? '重新发送' : '发送',
    sendDisabled,
    sendDisabledHint,
    showDropBtn,
    showDropConfirm,
    showAskBtn,
    showAskBox,
    showPickButtons,
    showSendingLocked,
    showUncertainNote,
    showReadonlyNote,
    readonlyReason,
    feishuLinkLabel: state === 'uncertain' ? '去飞书会话核对' : '去飞书看原卡',
  };
}
