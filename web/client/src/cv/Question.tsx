import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, FileText, Paperclip, Plus } from 'lucide-react';
import { toast } from 'sonner';
import { GlideMenu, Odometer, SlideSwap } from '@/components/ui/motion';
import { UPLOAD_MAX_FILES, type OutboxView, type QuestionItem, type QuestionOption, type QuestionView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { isOverlayPhase, type PendingOp } from '@client/src/data/pendingOps';
import { useSendOutbox, useTopicOverlayOps, useTrackedOp } from './sendOp';
import { errorText, shortWhen } from './format';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { answerAct, priorAnswer } from './opTrack';
import { afterSend } from '@client/src/lib/idle';
import { isRecommended, withoutRecommended } from './recommended';
import { canDelegateQuestion, splitQuestionContext } from './questionDelegate';
import { useTick } from './ui';
import { autoSettledSummary, isAutoSettledQuestion, questionAutoAdvance } from './autonomy';
import { AutoControlActions } from './AutoControlActions';
import { clearDraftAttachments, useAttachments } from './attachments';
import { useComposerFiles } from './ComposerFiles';
import { QuestionEditor, QuestionMoreMenu } from './QuestionInput';
import {
  NONE_CHOICE,
  buildAnswerSubmitPayload,
  buildDelegatePayload,
  buildSkipAllPayload,
  canSubmitSkipAll,
  formatAnswerWaitLine,
  hasAnswerMedia,
  isFreeQuestion,
  isQuestionFormComplete,
  isQuestionItemAnswered,
  nextWriteOwnState,
  questionAttKey,
  type AnswerMedia,
  type QuestionChoice,
} from './questionForm';
import './autonomy.css';
import './question-editor.css';

export { canDelegateQuestion, splitQuestionContext };

// 推荐标的认法只有一份（recommended.ts，来自 core/look.py）：以前这里自写的正则把“不推荐……”也标成推荐，又认不出 (Recommended)
export const isRec = (o: QuestionOption): boolean => isRecommended(o.label);
export const cleanLabel = (o: QuestionOption): string => withoutRecommended(o.label);

/** 单选、有选项、只有一道：看板上点选项就能答 */
export const quickAnswerable = (q: QuestionView): boolean =>
  q.questions.length === 1 && !q.questions[0].multiple && q.questions[0].options.length > 0;

/** 一次动作是哪一种：提交回答、不处理、撤销不处理、停止、先等我、停下来、改选 */
type QuestionAct = 'answer' | 'aside' | 'restore' | 'stop' | 'hold_auto' | 'stop_auto' | 'override_auto';

/** 发出一条动作；结果（已发出 → 已执行 / 失败）由对话里的 OpStatus 从 outbox 行读出，这里只管发。发请求本身失败时写进 error。 */
function useAnswer(topicKey: string): {
  sendPayload: (payload: Record<string, unknown>) => void;
  delegate: (q: QuestionView, note?: string, media?: AnswerMedia) => void;
  aside: (q: QuestionView) => void;
  restore: (q: QuestionView) => void;
  stop: () => void;
  pending: boolean;
  error: string;
  opId: string;
  /** 这条动作的请求已经写进网页库（POST 回来了） */
  posted: boolean;
  /** 请求写进网页库（或发出）的毫秒时刻，用于超过 3 秒后逐秒展示已等时长 */
  sentAt: number;
  act: QuestionAct | '';
} {
  const m = useSendOutbox();
  const [error, setError] = useState<string>('');
  const [opId, setOpId] = useState<string>('');
  const [postedId, setPostedId] = useState<string>('');
  const [sentAt, setSentAt] = useState<number>(0);
  const [act, setAct] = useState<QuestionAct | ''>('');
  const fire = (what: QuestionAct, payload: Record<string, unknown>): void => {
    const id: string = newOpId();
    const now: number = Date.now();
    // 先发请求、下一个任务再改界面：点击里直接改状态，整段对话重画排在请求前面
    m.mutate(
      { op_id: id, kind: what === 'stop' ? 'stop' : 'answer', topic_key: topicKey, payload },
      {
        onSuccess: () => {
          setPostedId(id);
          setSentAt(Date.now());
        },
        onError: (e: Error) => setError(errorText(e)),
      },
    );
    afterSend(() => {
      setError('');
      setOpId(id);
      setSentAt(now);
      setAct(what);
    });
  };
  return {
    pending: m.isPending,
    error,
    opId,
    posted: !!opId && postedId === opId,
    sentAt,
    act,
    sendPayload: (payload: Record<string, unknown>): void => fire('answer', payload),
    delegate: (q: QuestionView, note = '', media?: AnswerMedia): void =>
      fire('answer', { ...buildDelegatePayload(q, note, media), delegate: true }),
    aside: (q: QuestionView): void => fire('aside', { token: q.token, aside: true }),
    restore: (q: QuestionView): void => fire('restore', { token: q.token, restore: true }),
    stop: (): void => fire('stop', {}),
  };
}

type Choice = QuestionChoice;
const NONE: Choice = NONE_CHOICE;

/**
 * 一张问题的回答，和飞书问题卡对齐：
 * - 每道题：点选项；选项都不合适时“都不合适，自己写”；多题时不想答可选“不回答此题”。三样互斥。
 * - 单题：自由作答或“都不合适，自己写”在卡内原生输入容器里写，可附带图片和文件（纯附件亦可提交）。
 * - 多题：各题独立作答，共享卡内统一附件槽与折叠补充说明；写了补充说明时未处理的题记为不回答，或直接跳过全部题目只发补充说明/附件。
 */
export interface QuestionForm {
  question: QuestionView | null;
  /** 只有一道题 */
  single: boolean;
  choices: Record<string, Choice>;
  choice: (q: QuestionItem) => Choice;
  /** 卡内统一补充说明（单题自由作答时与单题输入联动） */
  note: string;
  setNote: (v: string) => void;
  /** 失败答题气泡放回卡片时恢复文字草稿 */
  restoreDraft: (text: string) => void;
  pick: (q: QuestionItem, o: QuestionOption) => void;
  type: (q: QuestionItem, v: string) => void;
  /** 不回答此题（再点一次取消） */
  skipOne: (q: QuestionItem) => void;
  /** 都不合适，自己写（再点一次取消） */
  writeOwn: (q: QuestionItem) => void;
  /** 这道题处理了没有 */
  answered: (q: QuestionItem, text?: string, hasMedia?: boolean) => boolean;
  /** 当前能否提交回答 */
  complete: (text?: string, opts?: { hasMedia?: boolean; attsReady?: boolean }) => boolean;
  /** 还没处理的题数（多题时） */
  missing: number;
  submit: (text?: string, media?: AnswerMedia) => void;
  /** 跳过全部题目，只发补充说明或附件 */
  submitSkipAll: (text?: string, media?: AnswerMedia) => void;
  /** 常规低风险单题一键「交给你定」 */
  delegate: (text?: string, media?: AnswerMedia) => void;
  aside: () => void;
  restore: () => void;
  stop: () => void;
  /** 最近这次动作是哪一种 */
  act: QuestionAct | '';
  /** sending：请求还在路上；sent：写进网页库了，等 Covey；done、failed 是 Covey 的回执 */
  phase: 'idle' | 'sending' | 'sent' | 'done' | 'failed';
  /** 请求送达发件箱后的毫秒时刻（用于等待超 3 秒提示） */
  sentAt: number;
  failedMsg: string;
  /** 没办成是因为请求本身没发出去（网络、校验），不是 Covey 说不行 */
  unsent: boolean;
  /** 等待回执超时后进入“等 Covey 确认”，保持锁定不静默回滚 */
  awaitingConfirm: boolean;
  locked: boolean;
  pending: boolean;
  /** 几道题没答完就尝试提交：面板上标出没答的题 */
  nudged: boolean;
  nudge: () => void;
}

const free = isFreeQuestion;

export function useQuestionForm(topicKey: string, question: QuestionView | null, ops: OutboxView[] = []): QuestionForm {
  const token: string = question?.token ?? '';
  const [state, setState] = useState<{ token: string; choices: Record<string, Choice>; note: string; nudged: boolean }>({
    token,
    choices: {},
    note: '',
    nudged: false,
  });
  // 换了一张题：选过的、写过的都清掉
  const cur = state.token === token ? state : { token, choices: {}, note: '', nudged: false };
  const ans = useAnswer(topicKey);
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topicKey);
  const [askedFor, setAskedFor] = useState<string>('');
  const own: boolean = askedFor === token;
  // 刷新或切换回来时，从统一 pendingOps 薄层读取这张题尚未收敛的答题/不处理/撤销操作
  const pendingOp: PendingOp | undefined = (() => {
    if (!token) return undefined;
    let latest: PendingOp | undefined;
    for (const op of topicOps) {
      if (op.intent.type === 'answer' && op.intent.token === token && isOverlayPhase(op.phase)) {
        if (question?.state === 'open' && op.intent.act === 'restore') continue;
        if (!latest || op.createdAt >= latest.createdAt) latest = op;
      }
    }
    return latest;
  })();
  // 不是这里刚发的：刷新、换页面回来或另一个窗口之前交过、新状态还没推来的，照发件行或 pendingOps 锁住、写同一行字
  const prior: OutboxView | null = !own && token ? priorAnswer(ops, token) : null;
  const opId: string = own ? ans.opId : pendingOp?.opId ?? prior?.op_id ?? '';
  const row: OutboxView | undefined = opId ? ops.find((o: OutboxView) => o.op_id === opId) : undefined;
  // 跟踪器问到的回执比话题的发件行早到（发件行要等下一次取话题）：两边谁先到听谁的
  const tr = useTrackedOp(opId || undefined);
  const got: string = row && row.state !== 'new' ? row.state : tr?.phase === 'done' || tr?.phase === 'failed' ? tr.phase : '';
  const unsent: boolean = (own && !!opId && !!ans.error) || (!own && pendingOp?.phase === 'unsent');
  const failedMsg: string = unsent
    ? (own ? ans.error : pendingOp?.error || '')
    : got === 'failed'
      ? (row && row.state === 'failed' ? row.message : tr?.message) || ''
      : '';
  const awaitingConfirm: boolean = !unsent && !got && (tr?.awaitingConfirm === true || tr?.phase === 'timeout' || pendingOp?.phase === 'awaiting_confirm');
  const phase: QuestionForm['phase'] = !opId
    ? 'idle'
    : unsent || got === 'failed'
      ? 'failed'
      : got === 'done'
        ? 'done'
        : own
          ? (ans.posted ? 'sent' : 'sending')
          : pendingOp?.phase === 'sending'
            ? 'sending'
            : 'sent';
  // 同一话题下旧题关闭或换新题时，中止并清掉上一张题卡遗留的附件草稿；切保活标签页时 topicKey/token 不变，不误清
  const prevOpenRef = useRef<{ topicKey: string; token: string }>({ topicKey: '', token: '' });
  useEffect(() => {
    const curOpen: string = question?.state === 'open' ? question.token : '';
    const prev = prevOpenRef.current;
    if (prev.topicKey === topicKey && prev.token && prev.token !== curOpen) {
      clearDraftAttachments(questionAttKey(topicKey, prev.token));
    }
    prevOpenRef.current = { topicKey, token: curOpen };
  }, [topicKey, question?.state, question?.token]);
  const priorCreatedMs: number = prior?.created_at ? Date.parse(prior.created_at) : 0;
  const sentAt: number = own
    ? ans.sentAt
    : (pendingOp?.createdAt ?? pendingOp?.updatedAt ?? (Number.isFinite(priorCreatedMs) ? priorCreatedMs : 0));
  // 动作发出后锁住直到服务端状态收敛或明确拒绝；等满没回音（timeout）保持锁定并温和展示“等 Covey 确认”，不静默回滚闪跳
  const closing: boolean = own || !!prior || (!!pendingOp && pendingOp.intent.type === 'answer' && pendingOp.intent.act !== 'restore');
  const locked: boolean = (closing && (phase === 'sending' || phase === 'sent' || phase === 'done')) || (ans.pending && askedFor === token);
  const items: QuestionItem[] = question?.questions ?? [];
  const single: boolean = items.length === 1;
  const choice = (q: QuestionItem): Choice => cur.choices[q.id] ?? NONE;
  const set = (q: QuestionItem, c: Choice): void => setState({ ...cur, choices: { ...cur.choices, [q.id]: c } });
  const setNote = (v: string): void => setState({ ...cur, note: v });
  const answered = (q: QuestionItem, text?: string, hasMedia = false): boolean =>
    isQuestionItemAnswered(q, choice(q), { single, text: text ?? cur.note, hasMedia });
  const missing: number = single ? 0 : items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choice(q))).length;
  const complete = (text?: string, opts?: { hasMedia?: boolean; attsReady?: boolean }): boolean => {
    if (!question || !items.length) return false;
    return isQuestionFormComplete(items, choice, text ?? cur.note, opts);
  };
  const fire = (f: () => void): void => {
    f();
    // 请求已经发出去（useAnswer.fire），下一个任务再锁面板、清掉选过的
    afterSend(() => {
      setAskedFor(token);
      setState({ token, choices: {}, note: '', nudged: false });
    });
  };
  return {
    question,
    single,
    choices: cur.choices,
    choice,
    note: cur.note,
    setNote,
    restoreDraft: (text: string): void => {
      const nextText: string = text.trim();
      if (!nextText || !question || !items.length) return;
      if (single) {
        const only: QuestionItem = items[0];
        const c: Choice = choice(only);
        if (free(only)) {
          set(only, { ...NONE, typed: nextText });
          return;
        }
        if (!c.picked.length && !c.skip) {
          set(only, { ...NONE, other: true, typed: nextText });
          return;
        }
      }
      setState({ ...cur, note: cur.note ? `${nextText}\n\n${cur.note}` : nextText });
    },
    pick: (q: QuestionItem, o: QuestionOption): void => {
      const now: string[] = choice(q).picked;
      const on: boolean = now.includes(o.label);
      const next: string[] = q.multiple ? (on ? now.filter((x: string) => x !== o.label) : [...now, o.label]) : on ? [] : [o.label];
      set(q, { ...NONE, picked: next });
    },
    type: (q: QuestionItem, v: string): void => set(q, { ...NONE, other: !free(q), typed: v }),
    skipOne: (q: QuestionItem): void => set(q, choice(q).skip ? NONE : { ...NONE, skip: true }),
    writeOwn: (q: QuestionItem): void => {
      const next = nextWriteOwnState(items, cur.choices, cur.note, q);
      setState({ ...cur, choices: next.choices, note: next.note });
    },
    answered,
    complete,
    missing,
    submit: (text?: string, media?: AnswerMedia): void => {
      const noteText: string = text ?? cur.note;
      if (!question || !complete(noteText, { hasMedia: hasAnswerMedia(media), attsReady: true })) return;
      const payload = buildAnswerSubmitPayload(question, choice, noteText, media);
      fire(() => ans.sendPayload(payload));
    },
    submitSkipAll: (text?: string, media?: AnswerMedia): void => {
      const noteText: string = text ?? cur.note;
      if (!question || !items.length) return;
      if (!canSubmitSkipAll(noteText, { hasMedia: hasAnswerMedia(media), attsReady: true })) return;
      const payload = buildSkipAllPayload(question, noteText, media);
      fire(() => ans.sendPayload(payload));
    },
    delegate: (text?: string, media?: AnswerMedia): void => {
      if (!question || !canDelegateQuestion(question)) return;
      fire(() => ans.delegate(question, text ?? cur.note, media));
    },
    aside: (): void => {
      if (!question) return;
      ans.aside(question);
      afterSend(() => setAskedFor(token));
    },
    restore: (): void => {
      if (!question) return;
      ans.restore(question);
      afterSend(() => setAskedFor(token));
    },
    stop: (): void => {
      ans.stop();
      afterSend(() => setAskedFor(token));
    },
    act: own ? ans.act : pendingOp?.intent.type === 'answer' ? pendingOp.intent.act : prior ? answerAct(prior) : '',
    phase,
    sentAt,
    failedMsg,
    unsent,
    awaitingConfirm,
    locked,
    pending: ans.pending,
    nudged: cur.nudged,
    nudge: (): void => setState({ ...cur, nudged: true }),
  };
}

const SKIP_LABEL = '不回答此题';
const OWN_LABEL = '都不合适，自己写';
const ASIDE_TIP = '暂不处理这组问题，将从待办移除；下一轮开始前可随时撤销';

export interface QuestionSourceTopic {
  key: string;
  number: number | null;
  title: string;
  /** 来源话题仍在当前快照里、点击可跳入话题页；已删除或未加载时不出死链 */
  canOpen: boolean;
}

/** 暂不处理的时刻，后面带一个空格接正文；不是今天的带月-日 */
const hm = (at: number | null | undefined): string => (at ? `${shortWhen(at)} ` : '');

/** 选项下面那一行小按钮：都不合适自己写、不回答此题（比选项次要，选中时和选项一样描边） */
const Lesser: React.FC<{ on: boolean; label: string; disabled: boolean; onClick: () => void }> = ({ on, label, disabled, onClick }) => (
  <button
    type="button"
    disabled={disabled}
    aria-pressed={on}
    className={`btn sm q-lesser-btn${on ? ' is-on' : ''}`}
    onClick={onClick}
  >
    {on ? <><Check size={12} aria-hidden="true" />{' '}</> : null}
    {label}
  </button>
);

/** 话题页里的问题面板：卡内原生输入、统一附件槽、多题快捷标签与竖滑翻题；底下是提交回答、跳过只发补充说明、不处理和 ⋯ 更多菜单。 */
export const QuestionPanel: React.FC<{
  form: QuestionForm;
  topicKey?: string;
  canAttach?: boolean;
  onSubmitted?: () => void;
  onFoldChange?: (folded: boolean) => void;
  readonly?: boolean;
  sourceTopic?: QuestionSourceTopic | null;
  onJumpToSource?: (() => void) | null;
  expandSignal?: number;
  onExpanded?: () => void;
}> = ({
  form,
  topicKey = '',
  canAttach = false,
  onSubmitted,
  onFoldChange,
  readonly = false,
  sourceTopic = null,
  onJumpToSource = null,
  expandSignal = 0,
  onExpanded,
}) => {
  const desktop: boolean = useIsDesktop();
  const holdMut = useSendOutbox();
  const [folded, setFolded] = useState<boolean>(false);
  const [peekToken, setPeekToken] = useState<string>('');
  const [heldToken, setHeldToken] = useState<string>('');
  const [noteOpenToken, setNoteOpenToken] = useState<string>('');
  const [stepState, setStepState] = useState<{ token: string; index: number; showAll: boolean }>({ token: '', index: 0, showAll: false });
  const [ctxOpen, setCtxOpen] = useState<Record<string, boolean>>({});
  const lastExpandRef = useRef<number>(expandSignal);
  const pendingScrollRef = useRef<number>(0);
  const onExpandedRef = useRef<(() => void) | undefined>(onExpanded);
  onExpandedRef.current = onExpanded;
  const onFoldChangeRef = useRef<((v: boolean) => void) | undefined>(onFoldChange);
  onFoldChangeRef.current = onFoldChange;
  const itemEditorRef = useRef<HTMLTextAreaElement | null>(null);
  const noteEditorRef = useRef<HTMLTextAreaElement | null>(null);
  const advanceTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (advanceTimerRef.current !== null) window.clearTimeout(advanceTimerRef.current);
  }, []);
  const question: QuestionView | null = form.question;
  const hasAutoTimer: boolean = question?.state === 'open' && typeof question.auto_advance_at === 'number';
  const now: number = useTick(hasAutoTimer ? 15000 : 0);
  const activeToken: string = question?.token ?? '';
  const effectiveTopicKey: string = topicKey || question?.topic_key || '';
  const attachEnabled: boolean = Boolean(canAttach && !readonly && effectiveTopicKey && activeToken && question?.state === 'open');
  const att = useAttachments(attachEnabled ? questionAttKey(effectiveTopicKey, activeToken) : '');
  const { drag, pick, onPaste: onFilePaste, dropProps, chips, fileInput } = useComposerFiles({ att, noFiles: '' });
  const peekOpen: boolean = Boolean(activeToken && peekToken === activeToken);
  const optimisticFold: boolean = Boolean(question?.state === 'open' && !readonly && form.locked && !peekOpen);
  useEffect(() => {
    onFoldChangeRef.current?.(folded || optimisticFold);
  }, [folded, optimisticFold]);
  useLayoutEffect(() => {
    if (expandSignal <= lastExpandRef.current) return;
    lastExpandRef.current = expandSignal;
    if (folded || optimisticFold) {
      // 收起态先同步触发展开，等展开后的完整卡片提交进 DOM 再滚位，避免按 44px 收起按钮误算落点
      pendingScrollRef.current = expandSignal;
      if (folded) setFolded(false);
      if (optimisticFold && activeToken) setPeekToken(activeToken);
      return;
    }
    pendingScrollRef.current = 0;
    onExpandedRef.current?.();
  }, [expandSignal, folded, optimisticFold, activeToken]);
  useLayoutEffect(() => {
    if (pendingScrollRef.current === 0 || folded || optimisticFold) return;
    pendingScrollRef.current = 0;
    onExpandedRef.current?.();
  }, [folded, optimisticFold, expandSignal]);
  const totalQ: number = question?.questions.length ?? 0;
  const multiQ: boolean = totalQ > 1;
  const rawStep: number = stepState.token === activeToken ? stepState.index : 0;
  const showAll: boolean = stepState.token === activeToken ? stepState.showAll : false;
  const stepIdx: number = totalQ > 0 ? Math.max(0, Math.min(rawStep, totalQ - 1)) : 0;
  useEffect(() => {
    if (!form.nudged || !question || question.questions.length <= 1 || showAll) return;
    const firstMissing: number = question.questions.findIndex((q: QuestionItem) => !form.answered(q));
    if (firstMissing >= 0 && firstMissing !== stepIdx) {
      setStepState({ token: activeToken, index: firstMissing, showAll: false });
    }
  }, [form.nudged, form, question, showAll, stepIdx, activeToken]);
  if (!question) return null;
  if (question.state !== 'open') {
    if (isAutoSettledQuestion(question)) return <AutoSettledPanel question={question} />;
    return <AsidePanel form={form} />;
  }
  const heldHere: boolean = heldToken === question.token;
  const auto = questionAutoAdvance(question, now, heldHere);
  const locked: boolean = form.locked || readonly;
  const media: AnswerMedia | undefined = attachEnabled && (att.files.length > 0 || att.reuseImages.length > 0)
    ? { files: att.files, reuseImages: att.reuseImages }
    : undefined;
  const hasMedia: boolean = hasAnswerMedia(media);
  const uploadingCount: number = attachEnabled ? att.items.filter((a) => a.phase === 'uploading').length : 0;
  const failedAttCount: number = attachEnabled ? att.items.filter((a) => a.phase === 'failed').length : 0;
  const attsReady: boolean = !attachEnabled || att.ready;
  const can: boolean = form.complete(form.note, { hasMedia, attsReady }) && !locked;
  const noteOpen: boolean = Boolean((activeToken && noteOpenToken === activeToken) || form.note.length > 0);
  const singleQ: QuestionItem | null = form.single ? (question.questions[0] ?? null) : null;
  const singleChoice: Choice | null = singleQ ? form.choice(singleQ) : null;
  const singleEditorOpen: boolean = Boolean(singleQ && singleChoice && !singleChoice.skip && (free(singleQ) || singleChoice.other));

  const openPickFiles = (): void => {
    if (!attachEnabled || locked) return;
    pick.current?.click();
  };
  const doSubmit = (): void => {
    if (!can) {
      if (!attsReady) {
        toast.message(failedAttCount > 0 ? '有附件没传上，重传或删掉后再提交' : '附件还在上传，传完就能提交');
      } else if (!form.single && form.missing > 0) {
        form.nudge();
        toast.message(`还有 ${form.missing} 题未处理，答完或写补充说明后可提交`);
      }
      return;
    }
    form.submit(form.note, media);
    if (attachEnabled) att.clear();
    onSubmitted?.();
  };
  const doSkipAll = (): void => {
    if (locked) return;
    if (!attsReady) {
      toast.message(failedAttCount > 0 ? '有附件没传上，重传或删掉后再提交' : '附件还在上传，传完就能提交');
      return;
    }
    if (canSubmitSkipAll(form.note, { hasMedia, attsReady })) {
      form.submitSkipAll(form.note, media);
      if (attachEnabled) att.clear();
      onSubmitted?.();
      return;
    }
    if (activeToken) setNoteOpenToken(activeToken);
    window.requestAnimationFrame(() => noteEditorRef.current?.focus());
    toast.message('写上补充说明（或附带图片/文件）后再提交，上方题目将记为跳过');
  };
  const doDelegate = (): void => {
    if (locked) return;
    if (!attsReady) {
      toast.message(failedAttCount > 0 ? '有附件没传上，重传或删掉后再提交' : '附件还在上传，传完就能提交');
      return;
    }
    form.delegate(form.note, media);
    if (attachEnabled) att.clear();
    onSubmitted?.();
  };

  // 提交回答 / 不处理 / 停止后先乐观收起题面，避免大卡片一直锁在眼前；回执拒绝时 form.locked 自动解开并重展开原题
  if (optimisticFold) {
    const foldHead: string = form.act === 'aside'
      ? '已暂不处理'
      : form.act === 'stop'
        ? '已请求停止话题'
        : '已提交回答';
    return (
      <div className="qc qc-muted" data-testid="question-submitted-fold" aria-label={foldHead}>
        <div className="qh qh-muted">
          <Check className="qh-ic-ok" aria-hidden="true" />
          <span>{foldHead}</span>
          <span className="t3 qh-preview">
            {question.questions[0]?.question ?? ''}
          </span>
          <button
            type="button"
            className="qh-toggle"
            aria-expanded="false"
            onClick={() => setPeekToken(question.token)}
          >
            查看原题 <ChevronRight className="qh-chev" aria-hidden="true" />
          </button>
        </div>
        <PhaseLine form={form} />
      </div>
    );
  }
  if (folded) {
    return (
      <button type="button" className="qc qc-folded-btn" aria-expanded="false" onClick={() => setFolded(false)}>
        <CircleHelp className="qh-ic-wait" aria-hidden="true" />
        <span>等你 · 要你定 · 展开</span>
        <span className="t3 qh-preview">{question.questions[0]?.question ?? ''}</span>
        <ChevronRight className="qh-chev" aria-hidden="true" />
      </button>
    );
  }
  const setStep = (next: number): void =>
    setStepState({ token: activeToken, index: Math.max(0, Math.min(next, totalQ - 1)), showAll: false });
  const toggleShowAll = (): void =>
    setStepState({ token: activeToken, index: stepIdx, showAll: !showAll });
  const renderQuestionItem = (q: QuestionItem, qi: number): React.ReactElement => {
    const c: Choice = form.choice(q);
    const flag: boolean = form.nudged && !form.single && !form.answered(q);
    const box: boolean = !c.skip && (free(q) || c.other);
    const showAttsInside: boolean = form.single && box && attachEnabled;
    const answerBox: React.ReactNode = box ? (
      <QuestionEditor
        value={c.typed}
        onChange={(v: string) => form.type(q, v)}
        placeholder={
          free(q)
            ? attachEnabled
              ? '输入你的回答，或直接粘贴截图、附带文件'
              : '输入你的回答'
            : '选项都不合适时，在这里写你的回答'
        }
        ariaLabel={form.single ? '输入回答' : `第 ${qi + 1} 题的回答`}
        disabled={locked}
        missing={flag}
        compact={!form.single}
        desktop={desktop}
        canAttach={attachEnabled}
        attCount={att.items.length}
        attChips={showAttsInside ? chips : null}
        drag={showAttsInside && drag}
        onPickFiles={attachEnabled ? openPickFiles : undefined}
        onFilePaste={attachEnabled ? onFilePaste : undefined}
        onSubmit={doSubmit}
        canSubmit={can}
        inputRef={form.single || qi === stepIdx ? itemEditorRef : undefined}
        testId={form.single ? 'question-single-editor' : `question-item-editor-${qi}`}
      />
    ) : null;
    const showLesserRow: boolean = !free(q) || !form.single;
    return (
      <div key={q.id} className="q-item" data-missing={flag ? '1' : undefined}>
        {q.header && (!multiQ || showAll) ? <div className="mini-note">{q.header}</div> : null}
        <div className="qt">
          {multiQ ? `${qi + 1}. ` : ''}
          {q.question}
          {q.multiple ? <span className="t3 q-multi">（可多选）</span> : null}
          {flag ? <span className="q-flag"> · 还没处理</span> : null}
        </div>
        {q.context ? (() => {
          const ctxInfo = splitQuestionContext(q.context);
          const ctxKey = `${activeToken}:${q.id}`;
          const expanded: boolean = Boolean(ctxOpen[ctxKey]);
          return (
            <div className="q-ctx">
              <div className="q-ctx-body">
                <span className="q-ctx-lbl">背景：</span>
                {expanded || !ctxInfo.long ? ctxInfo.text : ctxInfo.preview}
              </div>
              {ctxInfo.long ? (
                <button
                  type="button"
                  className="q-ctx-toggle short"
                  aria-expanded={expanded}
                  data-testid="question-ctx-toggle"
                  onClick={() => setCtxOpen((prev) => ({ ...prev, [ctxKey]: !expanded }))}
                >
                  {expanded ? '收起背景' : '展开完整背景'}
                </button>
              ) : null}
            </div>
          );
        })() : null}
        {free(q) ? null : (
          <GlideMenu className="opts">
            {q.options.map((o: QuestionOption, i: number) => {
              const on: boolean = c.picked.includes(o.label);
              return (
                <button
                  type="button"
                  key={o.label}
                  data-glide-row=""
                  disabled={locked}
                  aria-pressed={on}
                  className={`opt${on ? ' sel' : ''}`}
                  onClick={() => {
                    form.pick(q, o);
                    if (form.single) return;
                    if (!q.multiple && !on && multiQ && !showAll && qi < totalQ - 1) {
                      if (advanceTimerRef.current !== null) window.clearTimeout(advanceTimerRef.current);
                      advanceTimerRef.current = window.setTimeout(() => {
                        advanceTimerRef.current = null;
                        setStepState((cur) => (
                          cur.token === activeToken && !cur.showAll && cur.index === qi
                            ? { ...cur, index: qi + 1 }
                            : cur
                        ));
                      }, 180);
                    }
                  }}
                >
                  <span className="n">{i + 1}</span>
                  <span className="q-opt-body">
                    {cleanLabel(o)}
                    {o.description ? <span className="t3 q-opt-desc">{o.description}</span> : null}
                  </span>
                  {isRec(o) ? <span className="tag rec">推荐</span> : null}
                </button>
              );
            })}
          </GlideMenu>
        )}
        {free(q) ? answerBox : null}
        {showLesserRow ? (
          <div className="q-lesser">
            {free(q) ? null : (
              <Lesser
                on={c.other}
                label={OWN_LABEL}
                disabled={locked}
                onClick={() => {
                  const willOpen: boolean = !c.other;
                  form.writeOwn(q);
                  if (willOpen) {
                    if (form.single) setNoteOpenToken('');
                    window.requestAnimationFrame(() => itemEditorRef.current?.focus());
                  }
                }}
              />
            )}
            {form.single ? null : (
              <Lesser
                on={c.skip}
                label={SKIP_LABEL}
                disabled={locked}
                onClick={() => form.skipOne(q)}
              />
            )}
          </div>
        ) : null}
        {free(q) ? null : answerBox}
      </div>
    );
  };
  const showUnifiedSlot: boolean = !singleEditorOpen;
  return (
    <div
      className={`qc${drag && attachEnabled && !singleEditorOpen ? ' is-drag' : ''}`}
      aria-label="等你 · 要你定"
      {...(attachEnabled && !locked ? dropProps : {})}
    >
      {attachEnabled ? fileInput : null}
      <div className="qh">
        <CircleHelp aria-hidden="true" />
        <span>等你 · 要你定</span>
        {multiQ ? (
          <span className="t3 qh-count">
            · 共 {totalQ} 题
          </span>
        ) : null}
        <span className="qh-grow" />
        {multiQ ? (
          <button
            type="button"
            className="qh-toggle"
            data-testid="question-toggle-all"
            onClick={toggleShowAll}
          >
            {showAll ? '逐题作答' : '展开全部'}
          </button>
        ) : null}
        <button
          type="button"
          className="qh-toggle"
          aria-expanded="true"
          aria-label="收起问题"
          onClick={() => {
            if (peekOpen) setPeekToken('');
            else setFolded(true);
          }}
        >
          收起 <ChevronDown className="qh-chev" aria-hidden="true" />
        </button>
      </div>
      {sourceTopic ? (
        <div className="q-src" data-testid="question-source-bar">
          <FileText className="q-src-ic" aria-hidden="true" />
          <span className="q-src-txt" title={sourceTopic.title || undefined}>
            说明来自 <b>{sourceTopic.number ? `T${sourceTopic.number}` : '来源话题'}</b>
            {sourceTopic.title ? ` · ${sourceTopic.title}` : ''}
          </span>
          {onJumpToSource || sourceTopic.canOpen ? (
            <div className="q-src-acts">
              {onJumpToSource ? (
                <button
                  type="button"
                  className="q-src-btn short"
                  data-testid="question-source-jump"
                  onClick={onJumpToSource}
                >
                  看上方说明
                </button>
              ) : null}
              {sourceTopic.canOpen ? (
                <Link
                  className="q-src-link short"
                  to={`/topics/${encodeURIComponent(sourceTopic.key)}`}
                  data-testid="question-source-link"
                >
                  打开话题 ›
                </Link>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
      {multiQ && !showAll ? (
        <>
          <div className="q-step-tabs" role="tablist" aria-label="题目切换" data-testid="question-step-tabs">
            {question.questions.map((q: QuestionItem, qi: number) => {
              const active: boolean = qi === stepIdx;
              const done: boolean = form.answered(q);
              const missingHere: boolean = form.nudged && !done;
              const tabTitle: string = q.header || `第 ${qi + 1} 题`;
              return (
                <button
                  key={q.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`question-step-tab-${qi}`}
                  className={`q-step-tab${active ? ' is-active' : ''}${done ? ' is-done' : ''}${missingHere ? ' is-missing' : ''}`}
                  title={q.question}
                  onClick={() => setStep(qi)}
                >
                  <span className="q-step-num short">
                    {done ? <Check size={11} aria-hidden="true" /> : qi + 1}
                  </span>
                  <span className="q-step-lbl">{tabTitle}</span>
                </button>
              );
            })}
          </div>
          <SlideSwap index={stepIdx} className="q-slide">
            {renderQuestionItem(question.questions[stepIdx], stepIdx)}
          </SlideSwap>
          <div className="q-stepper" data-testid="question-stepper">
            <span className="q-step-counter">
              <Odometer value={`${stepIdx + 1}/${totalQ}`} />
              <span className="t3">
                {form.missing === 0 ? ' · 已全部作答' : ` · 还剩 ${form.missing} 题`}
              </span>
            </span>
            <div className="q-step-nav">
              <button
                type="button"
                className="btn sm"
                disabled={stepIdx <= 0}
                data-testid="question-prev-btn"
                onClick={() => setStep(stepIdx - 1)}
              >
                <ChevronLeft aria-hidden="true" /> 上一题
              </button>
              <button
                type="button"
                className="btn sm"
                disabled={stepIdx >= totalQ - 1}
                data-testid="question-next-btn"
                onClick={() => setStep(stepIdx + 1)}
              >
                下一题 <ChevronRight aria-hidden="true" />
              </button>
            </div>
          </div>
        </>
      ) : (
        question.questions.map((q: QuestionItem, qi: number) => renderQuestionItem(q, qi))
      )}
      {form.nudged && form.missing > 0 ? (
        <div className="t3 q-missing-tip">还有 {form.missing} 题未处理，可直接填写补充说明跳过。</div>
      ) : null}
      {showUnifiedSlot && !readonly ? (
        <div className="q-att-slot" data-testid="question-unified-slot">
          {attachEnabled && !noteOpen ? chips : null}
          {noteOpen ? (
            <div className="q-note-wrap">
              <div className="q-note-head">
                <span>补充说明（可选）</span>
                {!form.note ? (
                  <button
                    type="button"
                    className="q-note-close"
                    onClick={() => setNoteOpenToken('')}
                  >
                    收起
                  </button>
                ) : null}
              </div>
              <QuestionEditor
                value={form.note}
                onChange={form.setNote}
                placeholder={
                  multiQ
                    ? '写补充说明（可直接跳过未选题提交）'
                    : '补充说明（可选）'
                }
                ariaLabel="补充说明"
                disabled={locked}
                compact
                desktop={desktop}
                canAttach={attachEnabled}
                attCount={att.items.length}
                attChips={attachEnabled ? chips : null}
                drag={attachEnabled && drag}
                onPickFiles={attachEnabled ? openPickFiles : undefined}
                onFilePaste={attachEnabled ? onFilePaste : undefined}
                onSubmit={doSubmit}
                canSubmit={can}
                inputRef={noteEditorRef}
                testId="question-note-editor"
              />
            </div>
          ) : (
            <div className="q-att-bar">
              <button
                type="button"
                className="q-note-trigger short"
                disabled={locked}
                data-testid="question-note-toggle"
                onClick={() => {
                  if (activeToken) setNoteOpenToken(activeToken);
                  window.requestAnimationFrame(() => noteEditorRef.current?.focus());
                }}
              >
                <Plus aria-hidden="true" />
                <span>补充说明</span>
              </button>
              {attachEnabled ? (
                <button
                  type="button"
                  className="q-up-btn short"
                  disabled={locked}
                  data-testid="card-upload-btn"
                  title="添加图片或文件（支持拖入卡片）"
                  onClick={openPickFiles}
                >
                  <Paperclip aria-hidden="true" />
                  <span>图片 / 文件</span>
                  {att.items.length > 0 ? (
                    <span className="q-up-count" data-testid="card-upload-count">
                      {att.items.length}/{UPLOAD_MAX_FILES}
                    </span>
                  ) : null}
                </button>
              ) : null}
              {attachEnabled && multiQ && att.items.length > 0 ? (
                <span className="q-att-hint">整组题目共用这批附件</span>
              ) : null}
            </div>
          )}
        </div>
      ) : null}
      {uploadingCount > 0 ? (
        <div className="q-att-hint" role="status" data-testid="question-att-uploading">
          还有 {uploadingCount} 个附件正在上传，传完就能提交
        </div>
      ) : failedAttCount > 0 ? (
        <div className="q-att-warn" role="alert" data-testid="question-att-failed">
          有 {failedAttCount} 个附件没传上，重传或删掉后再提交
        </div>
      ) : null}
      {auto ? (
        <div
          className={`q-auto-bar is-structured ${auto.kind === 'paused' ? 'is-paused' : `is-${auto.mode}`}`}
          data-testid="question-auto-advance-bar"
          data-mode={auto.mode}
        >
          <div className="q-auto-top">
            <span className={`q-auto-tag short${auto.kind === 'paused' ? '' : ` is-${auto.mode}`}`}>
              {auto.kind === 'paused' ? '已暂停' : auto.modeLabel}
            </span>
            <span className="q-auto-text">{auto.text}</span>
            {auto.kind === 'countdown' && auto.remainingText ? (
              <span className="q-auto-rem" data-testid="question-auto-remaining">
                {auto.due ? auto.remainingText : `剩 ${auto.remainingText}`}
              </span>
            ) : null}
            {auto.kind === 'countdown' && question.auto_advance_holdable && !heldHere && !readonly ? (
              <button
                type="button"
                className="btn sm"
                data-testid="question-hold-auto"
                disabled={locked || holdMut.isPending}
                onClick={() => {
                  setHeldToken(question.token);
                  holdMut.mutate(
                    { op_id: newOpId(), kind: 'answer', topic_key: question.topic_key, payload: { token: question.token, hold_auto: true } },
                    { onError: () => setHeldToken('') },
                  );
                }}
              >
                先等我
              </button>
            ) : null}
          </div>
          {auto.boundary ? (
            <div className="q-auto-boundary" data-testid="question-auto-boundary">{auto.boundary}</div>
          ) : null}
        </div>
      ) : null}
      <div className="qf">
        <button
          type="button"
          className={`btn pri${!can ? ' is-incomplete' : ''}`}
          disabled={locked || !attsReady || (form.single && !can)}
          aria-disabled={!can || undefined}
          data-testid="question-submit-btn"
          onClick={doSubmit}
        >
          提交回答
        </button>
        {canDelegateQuestion(question) && !readonly ? (
          <button
            type="button"
            className="btn"
            disabled={locked || !attsReady}
            data-testid="question-delegate"
            title="交由模型按推荐或稳妥做法自行决定并继续推进"
            onClick={doDelegate}
          >
            交给你定
          </button>
        ) : null}
        {!form.single && !readonly ? (
          <button
            type="button"
            className="btn"
            disabled={locked || !attsReady}
            data-testid="question-skip-all"
            onClick={doSkipAll}
          >
            跳过题目，只发补充说明
          </button>
        ) : null}
        {question.extras ? (
          <button type="button" className="btn" disabled={locked} onClick={() => form.aside()} title={ASIDE_TIP}>
            不处理
          </button>
        ) : null}
        <span className="qh-grow" />
        {!readonly ? (
          <QuestionMoreMenu
            disabled={locked}
            stopPending={form.pending}
            onStop={() => form.stop()}
          />
        ) : null}
      </div>
      <PhaseLine form={form} />
      {drag && attachEnabled && !singleEditorOpen && !noteOpen ? (
        <div className="cp-drop">松开就加进附件</div>
      ) : null}
    </div>
  );
};

/** 动作发出后的一行：没办成的原因、已发出等 Covey（超 3 秒附已等秒数）、超时等 Covey 确认、已执行 */
const PhaseLine: React.FC<{ form: QuestionForm }> = ({ form }) => {
  const waiting: boolean = form.phase === 'sent' && !form.awaitingConfirm;
  const nowSec: number = useTick(waiting ? 1000 : 0);
  if (form.phase === 'failed') {
    const retryTip: string = form.act === 'answer' ? '，可点下方气泡重试或放回重填' : '，可以再试一次';
    return <div role="alert" className="q-phase q-phase-err">{opWords(form.unsent ? 'unsent' : 'failed', form.failedMsg)}{retryTip}</div>;
  }
  if (form.phase === 'sending') return <div role="status" className="t3 q-phase">{opWords('sending')}</div>;
  if (form.phase === 'sent' && form.awaitingConfirm) return <div role="status" className="t3 q-phase" title={opWords('timeout')}>{AWAITING_CONFIRM_WORD}</div>;
  if (form.phase === 'sent') {
    const elapsedSec: number = form.sentAt > 0 ? Math.max(0, nowSec - form.sentAt / 1000) : 0;
    return <div role="status" className="t3 q-phase" data-testid="question-phase-waiting">{formatAnswerWaitLine(elapsedSec)}</div>;
  }
  if (form.phase !== 'done') return null;
  const words: string = form.act === 'aside' ? '已暂不处理，等待刷新' : form.act === 'restore' ? '已撤销，等待刷新'
    : form.act === 'stop' ? '已请求停止，题一并收掉' : '已提交，等待刷新';
  return <div role="status" className="t3 q-phase">{words}</div>;
};

/** 已由夜间托管或忙碌托管自动推进结算的问题卡：标明推进档位、状态、已选推荐项、停下来/改选控制与边界说明 */
const AutoSettledPanel: React.FC<{ question: QuestionView }> = ({ question }) => {
  const s = autoSettledSummary(question);
  const ctl = question.auto_control;
  return (
    <div className="qc qc-muted q-auto-settled" data-testid="question-auto-settled" data-mode={s.mode} aria-label={s.title}>
      <div className="qh qh-muted">
        <Check className="qh-ic-ok" aria-hidden="true" />
        <span>{hm(question.closed_at)}{s.title}</span>
        <span className={`q-auto-tag short is-${s.mode}`}>{s.modeLabel}</span>
        {ctl?.state_label ? (
          <span className={`q-auto-st-tag short is-${ctl.state}`} data-testid="question-auto-state">
            {ctl.state_label}
          </span>
        ) : null}
      </div>
      {s.answerText ? (
        <div className="q-auto-settled-ans">
          <b>按推荐项继续</b>
          <span>{s.answerText}</span>
        </div>
      ) : null}
      <div className="q-auto-settled-foot">
        <div className="q-auto-boundary">{s.boundary}</div>
        <AutoControlActions token={question.token} topicKey={question.topic_key} control={ctl} />
      </div>
    </div>
  );
};

/** 点了“不处理”、话题下一轮还没带走的题：一行说明和“撤销”（同飞书卡上的撤销） */
const AsidePanel: React.FC<{ form: QuestionForm }> = ({ form }) => {
  const question: QuestionView | null = form.question;
  if (!question || !question.restorable) return null;
  const busy: boolean = form.pending || (form.act === 'restore' && (form.phase === 'sending' || form.phase === 'sent' || form.phase === 'done'));
  return (
    <div className="qc qc-muted" aria-label="暂不处理的问题">
      <div className="qh qh-muted">
        <CircleHelp aria-hidden="true" />
        <span>{hm(question.closed_at)}已暂不处理 · {question.questions.length} 道题</span>
        <span className="qh-grow" />
        <button type="button" className="btn" disabled={busy} onClick={() => form.restore()}>
          撤销
        </button>
      </div>
      <div className="t3 q-aside-note">
        这些题已标记为跳过，会在下一轮开始时告知模型；此前可随时撤销。
        {question.questions[0] ? ` 第一题：${question.questions[0].question.length > 40 ? `${question.questions[0].question.slice(0, 40)}…` : question.questions[0].question}` : ''}
      </div>
      <PhaseLine form={form} />
    </div>
  );
};
