import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpRight, Check, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, Paperclip, Plus, ShieldAlert } from 'lucide-react';
import { toast } from 'sonner';
import { UPLOAD_MAX_FILES, type OutboxView, type QuestionItem, type QuestionOption, type QuestionView, type SayFile } from '@shared/api.interface';
import { peerUrlForTopic } from '@client/src/api/peer';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useSendOutbox, useSnapshot } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { useAttachments } from './attachments';
import { NEWLINE_KEY, SEND_KEY } from './composerText';
import { openFilePreview } from './filePreview';
import { opWords } from './opWords';
import {
  buildRestRecommendedPayload,
  createCardPointerFocusTracker,
  isEditableTarget,
  isModalOrPopoverOpen,
  questionHotkeyAction,
  remainingRecommendState,
  type CardPointerFocusTracker,
} from './questionForm';
import { QuestionAttachmentStrip, QuestionEditor, QuestionMoreMenu } from './QuestionInput';
import { stewardRole, stewardSceneHref, stewardSourceLabel } from './stewardQuestions';
import {
  answerDraftSignature,
  attachmentSummaryText,
  AUTO_ADVANCE_DELAY_MS,
  buildAnswerSubmitPayload,
  buildSkipAllPayload,
  canSubmitSkipAll,
  FAILURE_REOPEN_TIMEOUT_MS,
  formatAnswerWaitLine,
  formatQuestionPending,
  isConflictError,
  isFreeQuestion,
  isQuestionFormComplete,
  isQuestionItemAnswered,
  nextUnansweredStep,
  NONE_CHOICE,
  questionAttKey,
  resolveQuestionUploadPeer,
  shouldAutoAdvanceStep,
  type AnswerValue,
  type QuestionChoice,
} from './questionWait';
import { useTick } from './ui';
import { TopicChip, TopicText } from './TopicChip';
import './question-input.css';

export type { AnswerValue };

const REC = /[（(]?推荐[）)]?/u;
export const isRec = (o: QuestionOption): boolean => REC.test(o.label);
export const cleanLabel = (o: QuestionOption): string => o.label.replace(/\s*[（(]推荐[）)]\s*/u, '').trim() || o.label;

/** 单选、有选项、只有一道：看板上点选项就能答 */
export const quickAnswerable = (q: QuestionView): boolean =>
  q.questions.length === 1 && !q.questions[0].multiple && q.questions[0].options.length > 0;

/** 一次动作是哪一种：提交回答、跳过只发补充、不处理、撤销不处理、停止 */
export type QuestionAct = 'answer' | 'skip' | 'aside' | 'restore' | 'stop';

/**
 * 发出一条问题卡动作：
 * - 同步防连点锁（inFlightRef）避免同帧双击发出两条 outbox；
 * - 未发出的失败重试（断网/超时/4xx）若草稿指纹未变，复用原 op_id（HTTP 409 视为服务端已收下）；
 * - 超过 3 秒 HTTP 仍未返回时自动回弹并报超时，保留全部草稿与附件。
 */
export function useAnswer(topicKey: string): {
  send: (q: QuestionView, answers: Record<string, AnswerValue>, note?: string, files?: SayFile[]) => void;
  sendPayload: (what: 'answer' | 'skip', payload: Record<string, unknown>) => void;
  aside: (q: QuestionView) => void;
  restore: (q: QuestionView) => void;
  stop: () => void;
  pending: boolean;
  posted: boolean;
  settledDone: boolean;
  error: string;
  opId: string;
  act: QuestionAct | '';
  sentAt: number;
} {
  const m = useSendOutbox();
  const [error, setError] = useState<string>('');
  const [opId, setOpId] = useState<string>('');
  const [act, setAct] = useState<QuestionAct | ''>('');
  const [sentAt, setSentAt] = useState<number>(0);
  const [posted, setPosted] = useState<boolean>(false);
  const [settledDone, setSettledDone] = useState<boolean>(false);
  const [sending, setSending] = useState<boolean>(false);
  const inFlightRef = useRef<boolean>(false);
  const lastUnsentRef = useRef<{ sig: string; opId: string } | null>(null);
  const timerRef = useRef<number | null>(null);
  const seqRef = useRef<number>(0);

  useEffect(() => () => {
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
  }, []);

  const clearTimer = (): void => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  };

  const fire = (what: QuestionAct, payload: Record<string, unknown>): void => {
    if (inFlightRef.current) return;
    const kind = what === 'stop' ? 'stop' : 'answer';
    const sig: string = answerDraftSignature(kind, payload);
    const reuse = lastUnsentRef.current && lastUnsentRef.current.sig === sig ? lastUnsentRef.current.opId : '';
    const id: string = reuse || newOpId();
    const callSeq: number = seqRef.current + 1;
    seqRef.current = callSeq;
    inFlightRef.current = true;
    setError('');
    setOpId(id);
    setAct(what);
    setSentAt(Date.now());
    setPosted(false);
    setSettledDone(false);
    setSending(true);
    clearTimer();
    timerRef.current = window.setTimeout(() => {
      if (seqRef.current !== callSeq || !inFlightRef.current) return;
      inFlightRef.current = false;
      setSending(false);
      lastUnsentRef.current = { sig, opId: id };
      setError('提交响应超时，草稿与附件已保留，请检查网络后重试');
    }, FAILURE_REOPEN_TIMEOUT_MS);

    m.mutate(
      { op_id: id, kind, topic_key: topicKey, payload },
      {
        onSuccess: (res) => {
          if (seqRef.current !== callSeq) return;
          clearTimer();
          inFlightRef.current = false;
          lastUnsentRef.current = null;
          setSending(false);
          setPosted(true);
          if (res?.state === 'done') setSettledDone(true);
          setError('');
        },
        onError: (e: Error) => {
          if (seqRef.current !== callSeq) return;
          clearTimer();
          inFlightRef.current = false;
          setSending(false);
          if (isConflictError(e)) {
            // 同幂等键上次已成功写入服务端，平滑转为等待回执，避免重复落附件
            lastUnsentRef.current = null;
            setPosted(true);
            setError('');
            return;
          }
          lastUnsentRef.current = { sig, opId: id };
          setPosted(false);
          setError(errorText(e));
        },
      },
    );
  };

  return {
    pending: sending,
    posted,
    settledDone,
    error,
    opId,
    act,
    sentAt,
    send: (q: QuestionView, answers: Record<string, AnswerValue>, note = '', files: SayFile[] = []): void =>
      fire('answer', { token: q.token, answers, note: note.trim(), ...(files.length ? { files } : {}) }),
    sendPayload: (what: 'answer' | 'skip', payload: Record<string, unknown>): void => fire(what, payload),
    aside: (q: QuestionView): void => fire('aside', { token: q.token, aside: true }),
    restore: (q: QuestionView): void => fire('restore', { token: q.token, restore: true }),
    stop: (): void => fire('stop', {}),
  };
}

/** 一道题现在的选择：点的选项、自己写的字、不回答此题、是不是点开了“都不合适，自己写” */
export type Choice = QuestionChoice;
const NONE: Choice = NONE_CHOICE;

/**
 * 一张问题的回答（UI-B1 卡内原生输入 + 零 SQL 跨节点附图）：
 * - 每道题与补充说明都在问题卡内部填写，不抢底栏 Composer 焦点；
 * - 提交失败或断网回弹时完整保留 choices、note 与已上传附件；
 * - 支持纯附图无字提交，同幂等键重试不重复落附件。
 */
export interface QuestionForm {
  question: QuestionView | null;
  single: boolean;
  choices: Record<string, Choice>;
  choice: (q: QuestionItem) => Choice;
  note: string;
  setNote: (v: string) => void;
  pick: (q: QuestionItem, o: QuestionOption) => void;
  type: (q: QuestionItem, v: string) => void;
  /** 不回答此题（再点一次取消） */
  skipOne: (q: QuestionItem) => void;
  /** 都不合适，自己写（再点一次取消） */
  writeOwn: (q: QuestionItem) => void;
  answered: (q: QuestionItem, text?: string, hasFiles?: boolean) => boolean;
  complete: (text?: string, opts?: { hasFiles?: boolean; attsReady?: boolean }) => boolean;
  missing: number;
  submit: (text?: string, files?: SayFile[]) => void;
  /** 多题场景下，保留已答题目，其余非高危、非幕僚长且带明确推荐项的未答题按推荐填入并提交 */
  submitRestRecommended: (text?: string, files?: SayFile[]) => void;
  submitSkipAll: (text?: string, files?: SayFile[]) => void;
  aside: () => void;
  restore: () => void;
  stop: () => void;
  act: QuestionAct | '';
  phase: 'idle' | 'sent' | 'done' | 'failed';
  sentAt: number;
  failedMsg: string;
  unsent: boolean;
  locked: boolean;
  pending: boolean;
  nudged: boolean;
  nudge: () => void;
}

const free = isFreeQuestion;

export function useQuestionForm(topicKey: string, question: QuestionView | null, ops: OutboxView[] = [], standalone = false): QuestionForm {
  const token: string = question?.token ?? '';
  const [state, setState] = useState<{ token: string; choices: Record<string, Choice>; note: string; nudged: boolean }>({
    token,
    choices: {},
    note: '',
    nudged: false,
  });
  // 换了一张题：选过的、写过的都清掉；同一张题失败回弹则完整保留
  const cur = state.token === token ? state : { token, choices: {}, note: '', nudged: false };
  const ans = useAnswer(topicKey);
  const [askedFor, setAskedFor] = useState<string>('');
  const opId: string = askedFor === token ? ans.opId : '';
  const row: OutboxView | undefined = opId ? ops.find((o: OutboxView) => o.op_id === opId) : undefined;
  const rowCreatedMs: number = row?.created_at ? Date.parse(row.created_at) : 0;
  const sentAt: number = askedFor === token ? (ans.sentAt || (Number.isFinite(rowCreatedMs) ? rowCreatedMs : 0)) : 0;
  const unsent: boolean = !!opId && !!ans.error;
  const failedMsg: string = unsent ? ans.error : row?.state === 'failed' ? row.message || '' : '';
  const phase: QuestionForm['phase'] = !opId
    ? 'idle'
    : unsent || row?.state === 'failed'
      ? 'failed'
      : ans.settledDone || row?.state === 'done'
        ? 'done'
        : 'sent';
  // 动作发出后锁住并乐观收起；一旦 unsent 或 row.state === 'failed'，locked 自动解开并回弹展开保草稿
  const closing: boolean = askedFor === token;
  const locked: boolean = (closing && (phase === 'sent' || phase === 'done')) || (ans.pending && askedFor === token);
  const items: QuestionItem[] = question?.questions ?? [];
  const single: boolean = items.length === 1 && !standalone;
  const choice = (q: QuestionItem): Choice => cur.choices[q.id] ?? NONE;
  const updateState = (
    fn: (prev: { token: string; choices: Record<string, Choice>; note: string; nudged: boolean }) => {
      token: string;
      choices: Record<string, Choice>;
      note: string;
      nudged: boolean;
    },
  ): void => {
    setState((raw) => fn(raw.token === token ? raw : { token, choices: {}, note: '', nudged: false }));
  };
  const set = (q: QuestionItem, c: Choice): void =>
    updateState((prev) => ({ ...prev, choices: { ...prev.choices, [q.id]: c } }));
  const setNote = (v: string): void => updateState((prev) => ({ ...prev, note: v }));
  const answered = (q: QuestionItem, text?: string, hasFiles = false): boolean =>
    isQuestionItemAnswered(q, choice(q), { single: items.length === 1, text: text ?? cur.note, hasFiles });
  const missing: number = items.length <= 1 ? 0 : items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choice(q))).length;
  const complete = (text?: string, opts?: { hasFiles?: boolean; attsReady?: boolean }): boolean => {
    if (!question || !items.length) return false;
    return isQuestionFormComplete(items, choice, text ?? cur.note, opts);
  };
  const fire = (f: () => void): void => {
    setAskedFor(token);
    f();
    // 保留 choices 与 note：未发出或被拒时自动回弹原样续改，不丢草稿
    updateState((prev) => ({ ...prev, nudged: false }));
  };

  return {
    question,
    single,
    choices: cur.choices,
    choice,
    note: cur.note,
    setNote,
    pick: (q: QuestionItem, o: QuestionOption): void => {
      updateState((prev) => {
        const now: string[] = (prev.choices[q.id] ?? NONE).picked;
        const on: boolean = now.includes(o.label);
        const next: string[] = q.multiple ? (on ? now.filter((x: string) => x !== o.label) : [...now, o.label]) : on ? [] : [o.label];
        return { ...prev, choices: { ...prev.choices, [q.id]: { ...NONE, picked: next } } };
      });
    },
    type: (q: QuestionItem, v: string): void => set(q, { ...NONE, other: !free(q), typed: v }),
    skipOne: (q: QuestionItem): void => {
      updateState((prev) => {
        const skipped: boolean = (prev.choices[q.id] ?? NONE).skip;
        return { ...prev, choices: { ...prev.choices, [q.id]: skipped ? NONE : { ...NONE, skip: true } } };
      });
    },
    writeOwn: (q: QuestionItem): void => {
      updateState((prev) => {
        const c: Choice = prev.choices[q.id] ?? NONE;
        if (c.other) {
          return { ...prev, choices: { ...prev.choices, [q.id]: NONE } };
        }
        // 单题切到“都不合适，自己写”时，把已有补充说明无缝迁入回答框，避免草稿隐藏或重复
        if (items.length === 1 && prev.note.trim()) {
          return {
            ...prev,
            choices: { ...prev.choices, [q.id]: { ...NONE, other: true, typed: c.typed || prev.note } },
            note: '',
          };
        }
        return { ...prev, choices: { ...prev.choices, [q.id]: { ...NONE, other: true, typed: c.typed } } };
      });
    },
    answered,
    complete,
    missing,
    submit: (text?: string, files: SayFile[] = []): void => {
      const noteText: string = text ?? cur.note;
      if (!question || !complete(noteText, { hasFiles: files.length > 0, attsReady: true })) return;
      const payload = buildAnswerSubmitPayload(question, choice, noteText, files);
      fire(() => ans.sendPayload('answer', payload as unknown as Record<string, unknown>));
    },
    submitRestRecommended: (text?: string, files: SayFile[] = []): void => {
      const noteText: string = text ?? cur.note;
      if (!question || !items.length) return;
      const payload = buildRestRecommendedPayload(question, choice, noteText, files);
      if (!payload) return;
      fire(() => ans.sendPayload('answer', payload as unknown as Record<string, unknown>));
    },
    submitSkipAll: (text?: string, files: SayFile[] = []): void => {
      const noteText: string = text ?? cur.note;
      if (!question || !items.length || !canSubmitSkipAll(noteText, { hasFiles: files.length > 0, attsReady: true })) return;
      const payload = buildSkipAllPayload(question, noteText, files);
      fire(() => ans.sendPayload('skip', payload as unknown as Record<string, unknown>));
    },
    aside: (): void => {
      if (!question) return;
      setAskedFor(token);
      ans.aside(question);
    },
    restore: (): void => {
      if (!question) return;
      setAskedFor(token);
      ans.restore(question);
    },
    stop: (): void => {
      setAskedFor(token);
      ans.stop();
    },
    act: askedFor === token ? ans.act : '',
    phase,
    sentAt,
    failedMsg,
    unsent,
    locked,
    pending: ans.pending,
    nudged: cur.nudged,
    nudge: (): void => updateState((prev) => ({ ...prev, nudged: true })),
  };
}

/** 兼容导出：供外部或旧引用读取问题卡快捷键提示文案 */
export function composerWords(form: QuestionForm, text: string): { placeholder: string; hint: string } {
  const q: QuestionView | null = form.question;
  const enter = `${SEND_KEY} 提交回答 · ${NEWLINE_KEY} 换行`;
  if (!q || !q.questions.length) return { placeholder: '写你的回答', hint: enter };
  if (form.single) {
    const item: QuestionItem = q.questions[0];
    const c: Choice = form.choice(item);
    if (c.skip) return { placeholder: '这道题不回答；可以补一句原因（可不写），随提交一起发出', hint: enter };
    if (c.picked.length) return { placeholder: '补一句（可不写），随回答一起发出', hint: enter };
    if (free(item) || c.other) return { placeholder: '写你的回答', hint: enter };
    return { placeholder: '点上面的选项，或在这里直接写你的回答', hint: enter };
  }
  const written: boolean = text.trim().length > 0;
  return {
    placeholder: '答上面的题，或在这里写补充说明（不答的原因、新要求、想先问的话）',
    hint: !form.missing
      ? written ? `${SEND_KEY} 提交回答，这句作为补充说明一起发出` : enter
      : written
        ? `${SEND_KEY} 提交回答：没处理的 ${form.missing} 题算不回答，这句作为补充说明`
        : `还差 ${form.missing} 题没处理 · 答完或写上补充说明后 ${SEND_KEY} 提交回答`,
  };
}

const SKIP_LABEL = '不回答此题';
const OWN_LABEL = '都不合适，自己写';
const ASIDE_TIP = '先不管这组题：每题记为不回答，从“等你”里撤下，话题下一轮开始时告诉模型；在那之前可以撤销';

const hm = (at: number | null | undefined): string => {
  if (!at) return '';
  const d = new Date(at * 1000);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')} `;
};

const isInputElementFocused = (): boolean => {
  if (typeof document === 'undefined') return false;
  const el = document.activeElement as HTMLElement | null;
  if (!el) return false;
  return el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.isContentEditable;
};

/** 选项下面那一行小按钮：都不合适自己写、不回答此题 */
const Lesser: React.FC<{ on: boolean; label: string; disabled: boolean; onClick: () => void }> = ({ on, label, disabled, onClick }) => (
  <button
    type="button"
    disabled={disabled}
    aria-pressed={on}
    className={`btn sm q-lesser-btn${on ? ' is-on' : ''}`}
    onClick={onClick}
  >
    {on ? <Check size={12} aria-hidden="true" /> : null}
    <span>{label}</span>
  </button>
);

/** 题面标题栏里的已等时长（每 30 秒随全站计时器更新，缺 asked_at 时不渲染） */
const QuestionWaitBadge: React.FC<{ askedAt?: number | null }> = ({ askedAt }) => {
  const nowSec: number = useTick(30000);
  const label: string = formatQuestionPending(askedAt, nowSec);
  if (!label) return null;
  return <span className="t3 qc-wait" data-testid="question-wait-duration">· {label}</span>;
};

/** 幕僚长来问元信息：高危提醒、来源专项/话题、一键「查看现场」与审阅建议 */
const StewardQuestionMeta: React.FC<{ question: QuestionView }> = ({ question }) => {
  const { data: snap } = useSnapshot();
  const sw = question.steward;
  if (!sw) return null;
  const role: string = stewardRole(question, snap);
  const source: string = stewardSourceLabel(question.topic_key, sw, snap?.topics);
  const sceneHref: string = stewardSceneHref(question.topic_key, sw);
  const hasAdvice: boolean = !!(sw.why || sw.context || sw.recommend || sw.if_not);
  return (
    <div className="q-sw-meta" data-testid="steward-question-meta">
      {sw.risk ? (
        <div className="q-sw-risk" role="alert" data-testid="steward-risk-banner">
          <ShieldAlert size={14} aria-hidden="true" />
          <span>高危确认 · {sw.risk} · 仅本人拍板</span>
        </div>
      ) : null}
      <div className="q-sw-src">
        <span>来源：{source}</span>
        <Link className="q-sw-scene" to={sceneHref} data-testid="steward-scene-link">
          查看现场 <ArrowUpRight size={13} aria-hidden="true" />
        </Link>
      </div>
      {hasAdvice ? (
        <div className="q-sw-advice" data-testid="steward-advice">
          {sw.why ? <p><b>{role}转给你的理由：</b>{sw.why}</p> : null}
          {sw.context ? <p className="t3">背景：{sw.context}</p> : null}
          {sw.recommend ? <p><b>{role}推荐：{sw.recommend}</b></p> : null}
          {sw.if_not ? <p className="t2">不选它的代价：{sw.if_not}</p> : null}
        </div>
      ) : null}
    </div>
  );
};

/** 话题页与大厅里的问题面板（UI-B1）：多题分步标签、180ms 自动跳下题、折叠背景说明、卡内输入与零 SQL 跨节点附图、乐观折叠失败回弹。 */
export const QuestionPanel: React.FC<{
  form: QuestionForm;
  topicKey?: string;
  topicNode?: string | null;
  text?: string;
  onWrite?: () => void;
  butler?: boolean;
  onFoldChange?: (folded: boolean) => void;
  expandSignal?: number;
  onExpanded?: () => void;
}> = ({
  form,
  topicKey = '',
  topicNode,
  butler = false,
  onFoldChange,
  expandSignal = 0,
  onExpanded,
}) => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const [folded, setFolded] = useState<boolean>(false);
  const [peekToken, setPeekToken] = useState<string>('');
  const [noteOpenToken, setNoteOpenToken] = useState<string>('');
  const [stepState, setStepState] = useState<{ token: string; index: number; showAll: boolean }>({ token: '', index: 0, showAll: false });
  const [ctxOpen, setCtxOpen] = useState<Record<string, boolean>>({});
  const [dragOver, setDragOver] = useState<boolean>(false);

  const typingRef = useRef<boolean>(false);
  const composingRef = useRef<boolean>(false);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const pointerFocusRef = useRef<CardPointerFocusTracker>(createCardPointerFocusTracker());
  const advanceTimerRef = useRef<number | null>(null);
  const pendingAdvanceRef = useRef<{ token: string; from: number; to: number } | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const noteInputRef = useRef<HTMLTextAreaElement | null>(null);
  const itemInputRef = useRef<HTMLTextAreaElement | null>(null);
  const lastExpandRef = useRef<number>(expandSignal);
  const onFoldChangeRef = useRef(onFoldChange);
  onFoldChangeRef.current = onFoldChange;
  const onExpandedRef = useRef(onExpanded);
  onExpandedRef.current = onExpanded;

  const clearAdvanceTimer = (): void => {
    if (advanceTimerRef.current !== null) {
      window.clearTimeout(advanceTimerRef.current);
      advanceTimerRef.current = null;
    }
    pendingAdvanceRef.current = null;
  };
  useEffect(() => () => clearAdvanceTimer(), []);

  const question: QuestionView | null = form.question;
  const activeToken: string = question?.token ?? '';
  const questionState: string = question?.state ?? '';
  useEffect(() => {
    clearAdvanceTimer();
    pointerFocusRef.current.clear();
  }, [activeToken, questionState, desktop]);
  const hotkeyRef = useRef<{
    active: boolean;
    token: string;
    totalQ: number;
    stepIdx: number;
    showAll: boolean;
    curQ: QuestionItem | null;
    curSkipped: boolean;
    pickOption: (q: QuestionItem, qi: number, o: QuestionOption, immediate?: boolean) => void;
    setStep: (next: number, focusCard?: boolean) => void;
    doSubmit: () => void;
    skipCurrent: (q: QuestionItem, qi: number, advance: boolean) => void;
  }>({
    active: false,
    token: '',
    totalQ: 0,
    stepIdx: 0,
    showAll: false,
    curQ: null,
    curSkipped: false,
    pickOption: () => undefined,
    setStep: () => undefined,
    doSubmit: () => undefined,
    skipCurrent: () => undefined,
  });
  useEffect(() => {
    const onCompStart = (): void => { composingRef.current = true; };
    const onCompEnd = (): void => { composingRef.current = false; };
    const onFocusIn = (e: FocusEvent): void => {
      pointerFocusRef.current.onFocusIn(e.target);
    };
    const onFocusOut = (e: FocusEvent): void => {
      pointerFocusRef.current.onFocusOut(e.target, e.relatedTarget);
    };
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key === 'Tab') {
        pointerFocusRef.current.clear();
        return;
      }
      const cur = hotkeyRef.current;
      if (!cur.active || !cur.curQ) return;
      const activeEl: Element | null = typeof document !== 'undefined' ? document.activeElement : null;
      const editable: boolean = isEditableTarget(e.target) || isEditableTarget(activeEl);
      const modalOpen: boolean =
        isModalOrPopoverOpen(typeof document !== 'undefined' ? document : null, e.target)
        || isModalOrPopoverOpen(typeof document !== 'undefined' ? document : null, activeEl);
      // 鼠标手点触发的 180ms 自动翻题还在路上时，紧接着按数字直接先完成翻题，防止改掉刚答完的那题
      const pendingAdv = pendingAdvanceRef.current;
      if (
        pendingAdv
        && !e.defaultPrevented
        && !composingRef.current
        && !e.isComposing
        && e.keyCode !== 229
        && !e.ctrlKey
        && !e.metaKey
        && !e.altKey
        && !e.shiftKey
        && e.key >= '1'
        && e.key <= '9'
        && !editable
        && !modalOpen
        && !cur.showAll
        && pendingAdv.token === cur.token
        && pendingAdv.from === cur.stepIdx
      ) {
        cur.setStep(pendingAdv.to, true);
        if (!cur.curQ) return;
      }
      const interactiveFocused: boolean = pointerFocusRef.current.isInteractiveKeyboardFocus(activeEl, cardRef.current);
      const action = questionHotkeyAction(e, {
        active: cur.active,
        editable,
        modalOpen,
        interactiveFocused,
        composing: composingRef.current,
        totalQ: cur.totalQ,
        stepIdx: cur.stepIdx,
        showAll: cur.showAll,
        currentOptionCount: cur.curQ.options.length,
        currentSkipped: cur.curSkipped,
      });
      if (!action) return;
      e.preventDefault();
      if (action.kind === 'pick') {
        const option: QuestionOption | undefined = cur.curQ.options[action.optionIndex];
        if (option) cur.pickOption(cur.curQ, cur.stepIdx, option, true);
      } else if (action.kind === 'next') {
        cur.setStep(cur.stepIdx + 1, true);
      } else if (action.kind === 'submit') {
        cur.doSubmit();
      } else if (action.kind === 'skip') {
        cur.skipCurrent(cur.curQ, cur.stepIdx, action.advance);
      }
    };
    window.addEventListener('compositionstart', onCompStart, true);
    window.addEventListener('compositionend', onCompEnd, true);
    document.addEventListener('focusin', onFocusIn, true);
    document.addEventListener('focusout', onFocusOut, true);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('compositionstart', onCompStart, true);
      window.removeEventListener('compositionend', onCompEnd, true);
      document.removeEventListener('focusin', onFocusIn, true);
      document.removeEventListener('focusout', onFocusOut, true);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, []);
  const effectiveTopicKey: string = topicKey || question?.topic_key || '';
  const attachEnabled: boolean = Boolean(effectiveTopicKey && activeToken && question?.state === 'open');
  // T246：严格按话题所在节点解析 uploadPeerUrl（Mac 主节点 undefined，远程 Linux 副节点走 node:<id>）
  const uploadPeerUrl: string | undefined = resolveQuestionUploadPeer(effectiveTopicKey, topicNode, peerUrlForTopic);
  const attConv: string = attachEnabled ? questionAttKey(effectiveTopicKey, activeToken, uploadPeerUrl) : '';
  const att = useAttachments(attConv, uploadPeerUrl);

  // 仅在服务端/Bridge 确认 done 或已提交题卡关闭后清掉草稿附件；提交失败或断网回弹时完整保留附件
  const clearedTokenRef = useRef<string>('');
  const activeAttRef = useRef<{ token: string; clear: () => void } | null>(null);
  if (attachEnabled && activeToken) {
    activeAttRef.current = { token: activeToken, clear: att.clear };
  }
  useEffect(() => {
    if (attachEnabled && form.phase === 'done' && activeToken && clearedTokenRef.current !== activeToken) {
      clearedTokenRef.current = activeToken;
      if (att.items.length > 0) att.clear();
      return;
    }
    const prev = activeAttRef.current;
    if (prev && form.phase !== 'failed' && (!question || question.state !== 'open' || question.token !== prev.token)) {
      if (clearedTokenRef.current !== prev.token) {
        clearedTokenRef.current = prev.token;
        prev.clear();
      }
      activeAttRef.current = null;
    }
  }, [attachEnabled, form.phase, activeToken, question, att]);

  const peekOpen: boolean = Boolean(activeToken && peekToken === activeToken);
  const optimisticFold: boolean = Boolean(question?.state === 'open' && form.locked && !peekOpen);

  useEffect(() => {
    onFoldChangeRef.current?.(folded || optimisticFold);
  }, [folded, optimisticFold]);

  useLayoutEffect(() => {
    if (expandSignal <= lastExpandRef.current) return;
    lastExpandRef.current = expandSignal;
    if (folded) setFolded(false);
    if (optimisticFold && activeToken) setPeekToken(activeToken);
    onExpandedRef.current?.();
  }, [expandSignal, folded, optimisticFold, activeToken]);

  const items: QuestionItem[] = question?.questions ?? [];
  const totalQ: number = items.length;
  const multiQ: boolean = totalQ > 1;
  const rawStep: number = stepState.token === activeToken ? stepState.index : 0;
  const showAll: boolean = stepState.token === activeToken ? stepState.showAll : false;
  const stepIdx: number = totalQ > 0 ? Math.max(0, Math.min(rawStep, totalQ - 1)) : 0;

  useEffect(() => {
    if (!form.nudged || !question || items.length <= 1 || showAll) return;
    const firstMissing: number = items.findIndex((q: QuestionItem) => !form.answered(q));
    if (firstMissing >= 0 && firstMissing !== stepIdx) {
      setStepState({ token: activeToken, index: firstMissing, showAll: false });
    }
  }, [form.nudged, form, question, items, showAll, stepIdx, activeToken]);

  if (!question || question.state !== 'open') {
    hotkeyRef.current.active = false;
    hotkeyRef.current.curQ = null;
  }
  if (!question) return null;
  if (question.state !== 'open') return <AsidePanel form={form} />;

  const locked: boolean = form.locked;
  const hasFiles: boolean = attachEnabled && att.files.length > 0;
  const uploadingCount: number = attachEnabled ? att.items.filter((a) => a.phase === 'uploading').length : 0;
  const failedAttCount: number = attachEnabled ? att.items.filter((a) => a.phase === 'failed').length : 0;
  const attsReady: boolean = !attachEnabled || att.ready;
  const can: boolean = form.complete(form.note, { hasFiles, attsReady }) && !locked;
  const canSkipAll: boolean = canSubmitSkipAll(form.note, { hasFiles, attsReady }) && !locked;
  const restRec = remainingRecommendState(question.questions, form.choice, { steward: Boolean(question.steward) });
  const singleQ: QuestionItem | null = items.length === 1 ? items[0] : null;
  const singleChoice: Choice | null = singleQ ? form.choice(singleQ) : null;
  const singleEditorOpen: boolean = Boolean(singleQ && singleChoice && !singleChoice.skip && (free(singleQ) || singleChoice.other));
  const noteOpen: boolean = Boolean(!singleEditorOpen && ((activeToken && noteOpenToken === activeToken) || form.note.length > 0));

  const addFiles = (list: FileList | File[]): void => {
    if (!attachEnabled || locked) return;
    const msg: string = att.add(list);
    if (msg) toast.message(msg);
  };
  const openPickFiles = (): void => {
    if (!attachEnabled || locked) return;
    fileInputRef.current?.click();
  };
  const onFilePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const fl = e.clipboardData?.files;
    if (!fl || fl.length === 0) return;
    e.preventDefault();
    addFiles(fl);
  };
  const dropProps = attachEnabled && !locked ? {
    onDragOver: (e: React.DragEvent<HTMLDivElement>): void => {
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault();
        setDragOver(true);
      }
    },
    onDragLeave: (e: React.DragEvent<HTMLDivElement>): void => {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragOver(false);
    },
    onDrop: (e: React.DragEvent<HTMLDivElement>): void => {
      setDragOver(false);
      if (e.dataTransfer?.files?.length) {
        e.preventDefault();
        addFiles(e.dataTransfer.files);
      }
    },
  } : {};

  const setStep = (next: number, focusCard = false): void => {
    clearAdvanceTimer();
    const clamped: number = Math.max(0, Math.min(next, totalQ - 1));
    setStepState({ token: activeToken, index: clamped, showAll: false });
    const nextItem: QuestionItem | null = items[clamped] ?? null;
    hotkeyRef.current.stepIdx = clamped;
    hotkeyRef.current.curQ = nextItem;
    hotkeyRef.current.curSkipped = nextItem ? form.choice(nextItem).skip : false;
    if (focusCard) {
      pointerFocusRef.current.clear();
      cardRef.current?.focus({ preventScroll: true });
    }
  };

  const scheduleAutoAdvance = (qi: number, q: QuestionItem, selectedNow: boolean): void => {
    clearAdvanceTimer();
    const nextIdx: number = nextUnansweredStep(items, qi, (item: QuestionItem) =>
      item.id === q.id ? selectedNow : form.answered(item),
    );
    if (!shouldAutoAdvanceStep({
      multiQ,
      showAll,
      multiple: q.multiple,
      selectedNow,
      isTyping: typingRef.current || isInputElementFocused(),
      nextIndex: nextIdx,
    })) {
      return;
    }
    pendingAdvanceRef.current = { token: activeToken, from: qi, to: nextIdx };
    advanceTimerRef.current = window.setTimeout(() => {
      advanceTimerRef.current = null;
      pendingAdvanceRef.current = null;
      if (typingRef.current || isInputElementFocused()) return;
      setStepState({ token: activeToken, index: nextIdx, showAll: false });
    }, AUTO_ADVANCE_DELAY_MS);
  };

  const pickOption = (q: QuestionItem, qi: number, o: QuestionOption, immediate = false): void => {
    const on: boolean = form.choice(q).picked.includes(o.label);
    const willSelect: boolean = !on;
    form.pick(q, o);
    if (!multiQ || showAll) return;
    if (immediate) {
      if (!q.multiple && willSelect) {
        const nextIdx: number = nextUnansweredStep(items, qi, (item: QuestionItem) =>
          item.id === q.id ? true : form.answered(item),
        );
        if (nextIdx >= 0) setStep(nextIdx, true);
      }
      return;
    }
    scheduleAutoAdvance(qi, q, willSelect);
  };

  const doSubmit = (): void => {
    clearAdvanceTimer();
    if (locked) return;
    if (!attsReady) {
      toast.message(failedAttCount > 0 ? '有附件没传上，重传或删掉后再提交' : '附件还在上传，传完就能提交');
      return;
    }
    if (!form.complete(form.note, { hasFiles, attsReady })) {
      if (multiQ && form.missing > 0) {
        form.nudge();
        toast.message(`还差 ${form.missing} 题没处理：答完、写补充说明或附文件后可提交`);
      }
      return;
    }
    form.submit(form.note, attachEnabled ? att.files : []);
  };

  const doSubmitRestRecommended = (): void => {
    clearAdvanceTimer();
    if (locked || !restRec.eligible) return;
    if (!attsReady) {
      toast.message(failedAttCount > 0 ? '有附件没传上，重传或删掉后再提交' : '附件还在上传，传完就能提交');
      return;
    }
    form.submitRestRecommended(form.note, attachEnabled ? att.files : []);
  };

  const doSkipAll = (): void => {
    clearAdvanceTimer();
    if (locked) return;
    if (!attsReady) {
      toast.message(failedAttCount > 0 ? '有附件没传上，重传或删掉后再提交' : '附件还在上传，传完就能提交');
      return;
    }
    if (!canSkipAll) {
      if (activeToken) setNoteOpenToken(activeToken);
      window.requestAnimationFrame(() => noteInputRef.current?.focus());
      toast.message('写上补充说明或附上图片/文件后再提交');
      return;
    }
    form.submitSkipAll(form.note, attachEnabled ? att.files : []);
  };

  const activeQuestionItem: QuestionItem | null = items[stepIdx] ?? items[0] ?? null;
  hotkeyRef.current = {
    active: Boolean(desktop && !locked && !folded && !optimisticFold),
    token: activeToken,
    totalQ,
    stepIdx,
    showAll,
    curQ: activeQuestionItem,
    curSkipped: activeQuestionItem ? form.choice(activeQuestionItem).skip : false,
    pickOption,
    setStep,
    doSubmit,
    skipCurrent: (q: QuestionItem, qi: number, advance: boolean): void => {
      clearAdvanceTimer();
      form.skipOne(q);
      if (advance) setStep(qi + 1, true);
    },
  };

  // 提交后乐观收折为单行状态条；若 4xx / 断网 / Bridge 拒绝，form.locked 自动解除并弹回原题卡保留全部草稿与附件
  if (optimisticFold) {
    const foldHead: string = form.act === 'aside'
      ? '已暂不处理'
      : form.act === 'stop'
        ? '已请求停止话题'
        : '已提交回答';
    const attSummary: string = attachEnabled ? attachmentSummaryText(att.files) : '';
    return (
      <div className="qc qc-submitted-fold" data-testid="question-submitted-fold" aria-label={foldHead}>
        <div className="qh">
          <Check className="qc-submitted-ok" aria-hidden="true" />
          <span>{foldHead}</span>
          {attSummary ? <span className="t3">· {attSummary}</span> : null}
          {question.asked_at ? <QuestionWaitBadge askedAt={question.asked_at} /> : null}
          <span className="t3" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {question.questions[0]?.question ?? ''}
          </span>
          <button
            type="button"
            className="qc-fold"
            aria-expanded="false"
            data-testid="question-peek-original"
            onClick={() => setPeekToken(question.token)}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 2, background: 'none', border: 0, cursor: 'pointer', color: 'var(--t2)', fontSize: 12 }}
          >
            查看原题 <ChevronRight style={{ width: 13, height: 13 }} />
          </button>
        </div>
        <PhaseLine form={form} />
      </div>
    );
  }

  const sw = question.steward;
  const headLabel: string = sw ? `${stewardRole(question, snap)}来问 · 要你定` : '等你 · 要你定';

  if (folded) {
    return (
      <button
        type="button"
        className="qc"
        data-expand-question
        aria-expanded="false"
        onClick={() => setFolded(false)}
        style={{ display: 'flex', alignItems: 'center', gap: 8, width: '100%', cursor: 'pointer', color: 'var(--wait)', fontSize: 12, textAlign: 'left' }}
      >
        <CircleHelp style={{ width: 14, height: 14 }} />
        <span>{headLabel} · 展开</span>
        {sw?.risk ? <span className="q-sw-tag">高危</span> : null}
        {question.asked_at ? <QuestionWaitBadge askedAt={question.asked_at} /> : null}
        <span className="t3" style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {question.questions[0]?.question ?? ''}
        </span>
        <ChevronRight style={{ width: 14, height: 14 }} />
      </button>
    );
  }

  const visibleQuestions: Array<{ q: QuestionItem; qi: number }> = multiQ && !showAll
    ? [{ q: items[stepIdx], qi: stepIdx }]
    : items.map((q: QuestionItem, qi: number) => ({ q, qi }));

  const sharedAttChips: React.ReactNode = attachEnabled && att.items.length > 0 ? (
    <QuestionAttachmentStrip
      items={att.items}
      disabled={locked}
      onRemove={att.remove}
      onRetry={att.retry}
    />
  ) : null;

  return (
    <div
      ref={cardRef}
      tabIndex={-1}
      className="qc"
      aria-label="等你 · 要你定"
      data-testid="question-card"
      data-question-anchor="1"
      data-question-token={question.token}
      style={desktop ? undefined : { maxHeight: '62dvh', overflowY: 'auto' }}
      onPointerDownCapture={(e: React.PointerEvent<HTMLDivElement>) => {
        pointerFocusRef.current.markPointerTarget(e.target);
      }}
      {...dropProps}
    >
      {attachEnabled ? (
        <input
          ref={fileInputRef}
          type="file"
          multiple
          hidden
          data-testid="question-file-input"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
            if (e.target.files?.length) addFiles(e.target.files);
            e.target.value = '';
          }}
        />
      ) : null}

      <div className="qh">
        <CircleHelp />
        {headLabel}
        {sw?.risk ? <span className="q-sw-tag">高危</span> : null}
        {multiQ ? <span className="t3">· {stepIdx + 1} / {totalQ} 题</span> : null}
        {question.asked_at ? <QuestionWaitBadge askedAt={question.asked_at} /> : null}
        <span style={{ flex: 1 }} />
        {peekOpen ? (
          <button
            type="button"
            className="qc-fold"
            onClick={() => setPeekToken('')}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 2, background: 'none', border: 0, cursor: 'pointer', color: 'inherit', fontSize: 12 }}
          >
            收起原题 <ChevronDown style={{ width: 13, height: 13 }} />
          </button>
        ) : (
          <button
            type="button"
            className="qc-fold"
            aria-expanded="true"
            aria-label="收起问题"
            onClick={() => setFolded(true)}
            style={{ display: 'inline-flex', alignItems: 'center', gap: 2, background: 'none', border: 0, cursor: 'pointer', color: 'inherit', fontSize: 12 }}
          >
            收起 <ChevronDown style={{ width: 13, height: 13 }} />
          </button>
        )}
      </div>

      <StewardQuestionMeta question={question} />

      <QuestionProvenance question={question} />

      {multiQ ? (
        <div className="q-steps" role="tablist" aria-label="题目步骤" data-testid="question-stepper">
          <div className="q-steps-rail">
            {items.map((q: QuestionItem, idx: number) => {
              const done: boolean = form.answered(q);
              const active: boolean = !showAll && idx === stepIdx;
              const miss: boolean = form.nudged && !done;
              const label: string = q.header || `第 ${idx + 1} 题`;
              return (
                <button
                  key={q.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  data-testid={`question-step-${idx}`}
                  className={`q-step-tab${active ? ' is-active' : ''}${done ? ' is-done' : ''}${miss ? ' is-missing' : ''}`}
                  onClick={() => {
                    clearAdvanceTimer();
                    setStepState({ token: activeToken, index: idx, showAll: false });
                  }}
                >
                  <span className="q-step-idx" aria-hidden="true">
                    {done ? <Check /> : idx + 1}
                  </span>
                  <span className="q-step-label">{label}</span>
                </button>
              );
            })}
          </div>
          <button
            type="button"
            className="q-step-all"
            data-testid="question-toggle-all"
            onClick={() => {
              clearAdvanceTimer();
              setStepState({ token: activeToken, index: stepIdx, showAll: !showAll });
            }}
          >
            {showAll ? '分步作答' : '展开全部'}
          </button>
        </div>
      ) : null}

      {visibleQuestions.map(({ q, qi }) => {
        const c: Choice = form.choice(q);
        const flag: boolean = form.nudged && multiQ && !form.answered(q);
        const showEditor: boolean = !c.skip && (free(q) || c.other);
        const ctxKey = `${activeToken}:${q.id}`;
        const ctxExpanded: boolean = Boolean(ctxOpen[ctxKey]);
        const editorAttChips: React.ReactNode = items.length === 1 && showEditor ? sharedAttChips : undefined;

        const answerBox: React.ReactNode = showEditor ? (
          <QuestionEditor
            value={c.typed}
            onChange={(v: string) => form.type(q, v)}
            placeholder={free(q) ? '直接写你的回答（也可粘贴或拖入图片/文件）' : '选项都不合适时，在这里写你的回答'}
            ariaLabel={`第 ${qi + 1} 题的回答`}
            disabled={locked}
            missing={flag}
            desktop={desktop}
            canAttach={attachEnabled && items.length === 1}
            attCount={att.items.length}
            attChips={editorAttChips}
            drag={dragOver}
            onPickFiles={openPickFiles}
            onFilePaste={onFilePaste}
            onSubmit={doSubmit}
            canSubmit={can}
            onTypingChange={(t: boolean) => {
              typingRef.current = t;
              if (t) clearAdvanceTimer();
            }}
            inputRef={qi === 0 ? itemInputRef : undefined}
            testId={items.length === 1 ? 'question-single-editor' : `question-item-editor-${qi}`}
          />
        ) : null;

        return (
          <div key={q.id} data-missing={flag ? '1' : undefined} style={{ marginBottom: 8 }}>
            {q.header ? <div className="mini-note"><TopicText text={q.header} /></div> : null}
            <div className="qt" style={{ whiteSpace: 'pre-wrap' }}>
              {multiQ ? `${qi + 1}. ` : ''}
              <TopicText text={q.question} />
              {q.multiple ? <span className="t3" style={{ fontWeight: 400, fontSize: 12 }}>（可多选）</span> : null}
              {flag ? <span style={{ color: 'var(--wait)', fontWeight: 400, fontSize: 12 }}> · 还没处理</span> : null}
            </div>

            {q.background || q.evidence || q.cost ? (
              <div className="q-pack-rows" data-testid="question-pack-rows">
                {q.background ? (
                  <div className="q-pack-row">
                    <span className="q-pack-k">背景</span>
                    <span><TopicText text={q.background} /></span>
                  </div>
                ) : null}
                {q.evidence ? (
                  <div className="q-pack-row">
                    <span className="q-pack-k">依据</span>
                    <span><TopicText text={q.evidence} /></span>
                  </div>
                ) : null}
                {q.cost ? (
                  <div className="q-pack-row">
                    <span className="q-pack-k">代价</span>
                    <span><TopicText text={q.cost} /></span>
                  </div>
                ) : null}
              </div>
            ) : null}

            {q.context ? (
              <div className="q-ctx-wrap">
                <button
                  type="button"
                  className="q-ctx-toggle"
                  aria-expanded={ctxExpanded}
                  data-testid="question-context-toggle"
                  onClick={() => setCtxOpen((prev) => ({ ...prev, [ctxKey]: !prev[ctxKey] }))}
                >
                  {ctxExpanded ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                  <span>背景说明</span>
                  {!ctxExpanded ? <span className="q-ctx-preview">{q.context}</span> : null}
                </button>
                {ctxExpanded ? (
                  <div className="q-ctx-body" data-testid="question-context-body">
                    <TopicText text={q.context} />
                  </div>
                ) : null}
              </div>
            ) : null}

            {free(q) ? null : (
              <div className="opts">
                {q.options.map((o: QuestionOption, i: number) => {
                  const on: boolean = c.picked.includes(o.label);
                  return (
                    <button
                      type="button"
                      key={o.label}
                      disabled={locked}
                      aria-pressed={on}
                      className={`opt${on ? ' sel' : ''}`}
                      style={desktop ? { height: 'auto', minHeight: 32, padding: '6px 10px' } : undefined}
                      onClick={() => pickOption(q, qi, o)}
                    >
                      <span className="n">{i + 1}</span>
                      <span className="opt-tx">
                        {cleanLabel(o)}
                        {o.description ? <span className="t3 opt-desc" style={{ display: 'block', fontSize: 12 }}>{o.description}</span> : null}
                      </span>
                      {isRec(o) ? <span className="tag rec">推荐</span> : null}
                    </button>
                  );
                })}
              </div>
            )}

            {free(q) ? answerBox : null}

            <div className="q-lesser-row">
              {free(q) ? null : (
                <Lesser
                  on={c.other}
                  label={OWN_LABEL}
                  disabled={locked}
                  onClick={() => {
                    clearAdvanceTimer();
                    form.writeOwn(q);
                    if (!c.other) window.requestAnimationFrame(() => itemInputRef.current?.focus());
                  }}
                />
              )}
              {multiQ || !free(q) ? (
                <Lesser
                  on={c.skip}
                  label={SKIP_LABEL}
                  disabled={locked}
                  onClick={() => {
                    const willSkip: boolean = !c.skip;
                    form.skipOne(q);
                    scheduleAutoAdvance(qi, q, willSkip);
                  }}
                />
              ) : null}
            </div>

            {free(q) ? null : answerBox}
          </div>
        );
      })}

      {multiQ && !showAll ? (
        <div className="q-step-nav">
          <button
            type="button"
            className="btn sm"
            disabled={stepIdx <= 0}
            data-testid="question-step-prev"
            onClick={() => {
              clearAdvanceTimer();
              setStepState({ token: activeToken, index: Math.max(0, stepIdx - 1), showAll: false });
            }}
          >
            <ChevronLeft style={{ width: 13, height: 13 }} /><span>上一题</span>
          </button>
          <span>
            {form.missing > 0 ? `还差 ${form.missing} 题未处理` : '全部题目已处理'}
          </span>
          <button
            type="button"
            className="btn sm"
            disabled={stepIdx >= totalQ - 1}
            data-testid="question-step-next"
            onClick={() => {
              clearAdvanceTimer();
              setStepState({ token: activeToken, index: Math.min(totalQ - 1, stepIdx + 1), showAll: false });
            }}
          >
            <span>下一题</span><ChevronRight style={{ width: 13, height: 13 }} />
          </button>
        </div>
      ) : null}

      {/* 卡内补充说明 + 统一附件入口 */}
      {!singleEditorOpen ? (
        noteOpen ? (
          <QuestionEditor
            value={form.note}
            onChange={form.setNote}
            placeholder={multiQ ? '写补充说明（可只发说明或附图，未处理题算不回答）' : '补一句说明（可不写），随回答或附件一起发出'}
            ariaLabel="补充说明"
            disabled={locked}
            desktop={desktop}
            canAttach={attachEnabled}
            attCount={att.items.length}
            attChips={sharedAttChips}
            drag={dragOver}
            onPickFiles={openPickFiles}
            onFilePaste={onFilePaste}
            onSubmit={doSubmit}
            canSubmit={can}
            onTypingChange={(t: boolean) => {
              typingRef.current = t;
              if (t) clearAdvanceTimer();
            }}
            inputRef={noteInputRef}
            testId="question-note-editor"
          />
        ) : (
          <>
            {attachEnabled && att.items.length > 0 ? (
              <QuestionAttachmentStrip
                items={att.items}
                disabled={locked}
                onRemove={att.remove}
                onRetry={att.retry}
                standalone
              />
            ) : null}
            <div className="q-extra-bar">
              <button
                type="button"
                className="q-note-trigger"
                disabled={locked}
                data-testid="question-open-note"
                onClick={() => {
                  if (activeToken) setNoteOpenToken(activeToken);
                  window.requestAnimationFrame(() => noteInputRef.current?.focus());
                }}
              >
                <Plus aria-hidden="true" />
                <span>补充说明</span>
              </button>
              {attachEnabled ? (
                <button
                  type="button"
                  className="q-note-trigger"
                  disabled={locked || att.items.length >= UPLOAD_MAX_FILES}
                  data-testid="question-attach-btn"
                  title={att.items.length >= UPLOAD_MAX_FILES ? `最多 ${UPLOAD_MAX_FILES} 个附件` : '附上图片或文件（也支持直接拖入卡片）'}
                  onClick={openPickFiles}
                >
                  <Paperclip aria-hidden="true" />
                  <span>{att.items.length > 0 ? `附件 (${att.items.length})` : '图片 / 文件'}</span>
                </button>
              ) : null}
            </div>
          </>
        )
      ) : null}

      {dragOver ? <div className="q-att-drop-tip">松开以上传图片或文件到本问题卡</div> : null}

      <div className="qf" style={{ flexWrap: 'wrap' }}>
        <button
          type="button"
          className="btn pri"
          disabled={!can}
          data-testid="question-submit-btn"
          onClick={doSubmit}
        >
          <span>{uploadingCount > 0 ? `上传中 (${uploadingCount})…` : '提交回答'}</span>
        </button>
        {multiQ && restRec.eligible ? (
          <button
            type="button"
            className="btn"
            disabled={locked || !attsReady}
            data-testid="question-rest-recommended"
            title={`将剩余 ${restRec.count} 题按推荐项填入并提交`}
            onClick={doSubmitRestRecommended}
          >
            <span>其余按推荐提交</span>
          </button>
        ) : null}
        {multiQ && (form.note.trim().length > 0 || hasFiles) ? (
          <button
            type="button"
            className="btn"
            disabled={!canSkipAll}
            data-testid="question-skip-all-btn"
            title="上方题目全部记为不回答，只发补充说明与附件"
            onClick={doSkipAll}
          >
            <span>只发补充</span>
          </button>
        ) : null}
        {question.extras || butler ? (
          <button
            type="button"
            className="btn"
            disabled={locked}
            data-testid="question-aside-btn"
            onClick={() => form.aside()}
            title={butler ? '不需要处理这道题：从要你处理里撤下' : ASIDE_TIP}
          >
            <span>不处理</span>
          </button>
        ) : null}
        <span style={{ flex: 1 }} />
        {butler ? null : (
          <QuestionMoreMenu
            disabled={locked}
            stopPending={form.pending}
            onStop={() => form.stop()}
          />
        )}
      </div>
      {desktop ? (
        <div className="q-hotkey-hint" data-testid="question-hotkey-hint">
          {activeQuestionItem && activeQuestionItem.options.length > 0 ? '1–9 选选项 · ' : ''}
          {multiQ ? 'Enter 下一题或提交' : 'Enter 提交'}
          {' · Esc 跳过此题'}
        </div>
      ) : null}
      <PhaseLine form={form} />
    </div>
  );
};

/** W52 FEAT-054：整张问题卡的总背景、1 分钟决策背景页入口与多来源话题胶囊条（纯 Web 端，旧卡无字段时零渲染） */
const QuestionProvenance: React.FC<{ question: QuestionView }> = ({ question }) => {
  const summary: string = question.summary?.trim() ?? '';
  const sources = question.source_topics ?? [];
  const omitted: number = question.source_topics_omitted ?? 0;
  const decisionPage = question.decision_page;
  if (!summary && !sources.length && !decisionPage) return null;
  return (
    <>
      {summary ? (
        <div className="q-summary" data-testid="question-summary">
          <div className="q-summary-hd">背景说明</div>
          <div><TopicText text={summary} /></div>
        </div>
      ) : null}
      {decisionPage ? (
        <div className="q-summary" data-testid="question-decision-page">
          <div className="q-summary-hd">1 分钟决策背景页</div>
          <div>
            {decisionPage.path ? (
              <button
                type="button"
                className="afoot-crit"
                onClick={() => openFilePreview({ path: decisionPage.path!, label: decisionPage.name })}
              >
                查看完整现状、证据与各选项代价
              </button>
            ) : decisionPage.link ? (
              <a href={decisionPage.link} target="_blank" rel="noreferrer">
                查看完整现状、证据与各选项代价
              </a>
            ) : (
              <span>正在生成或上传背景页…</span>
            )}
            {decisionPage.path && decisionPage.link ? (
              <>
                {' · '}
                <a href={decisionPage.link} target="_blank" rel="noreferrer">
                  云空间打开
                </a>
              </>
            ) : null}
          </div>
        </div>
      ) : null}
      {sources.length ? (
        <div className="q-src" data-testid="question-source-bar">
          <span className="q-src-label">来源话题</span>
          <div className="q-src-list">
            {sources.map((src) => (
              <TopicChip
                key={src.topic_key}
                number={src.number}
                topicKey={src.topic_key}
                title={src.title}
                inferred={src.inferred}
                autoLinked={src.auto_linked}
              />
            ))}
            {omitted > 0 ? (
              <span className="q-src-more" data-testid="question-source-omitted">+{omitted} 个来源</span>
            ) : null}
          </div>
        </div>
      ) : null}
    </>
  );
};

/** 动作发出后等待 Covey 处理的状态行：超过 3 秒后逐秒附已等时长（仅在 phase='sent' 时订阅 1 秒计时器） */
const WaitingPhaseLine: React.FC<{ sentAt: number }> = ({ sentAt }) => {
  const nowSec: number = useTick(1000);
  const elapsedSec: number = sentAt > 0 ? Math.max(0, nowSec - sentAt / 1000) : 0;
  return (
    <div role="status" className="t3" data-testid="question-phase-waiting" style={{ fontSize: 12, marginTop: 6 }}>
      {formatAnswerWaitLine(elapsedSec)}
    </div>
  );
};

/** 动作发出后的一行（说法同 opWords，P1-C2）：没办成的原因、已发出等 Covey（超 3 秒附已等时长）、已执行 */
const PhaseLine: React.FC<{ form: QuestionForm }> = ({ form }) => {
  if (form.phase === 'failed') {
    return (
      <div role="alert" data-testid="question-phase-failed" style={{ color: 'var(--fail)', fontSize: 12, marginTop: 6 }}>
        {opWords(form.unsent ? 'unsent' : 'failed', form.failedMsg)}，草稿与附件已保留，可以再试一次
      </div>
    );
  }
  if (form.phase === 'sent') return <WaitingPhaseLine sentAt={form.sentAt} />;
  if (form.phase !== 'done') return null;
  const words: string = form.act === 'aside' ? '已先不管，等页面更新' : form.act === 'restore' ? '已撤销，等页面更新'
    : form.act === 'stop' ? '已请求停止，题一并收掉' : '已执行，等页面更新';
  return <div role="status" className="t3" style={{ fontSize: 12, marginTop: 6 }}>{words}</div>;
};

/** 点了“不处理”、话题下一轮还没带走的题：一行说明和“撤销”（同飞书卡上的撤销） */
const AsidePanel: React.FC<{ form: QuestionForm }> = ({ form }) => {
  const question: QuestionView | null = form.question;
  if (!question || !question.restorable) return null;
  const busy: boolean = form.pending || (form.act === 'restore' && (form.phase === 'sent' || form.phase === 'done'));
  return (
    <div className="qc" aria-label="不处理的题" style={{ borderColor: 'var(--line)', boxShadow: 'none' }}>
      <div className="qh" style={{ color: 'var(--t2)' }}>
        <CircleHelp />
        {hm(question.closed_at)}不处理 · {question.questions.length} 道题
        <span style={{ flex: 1 }} />
        <button type="button" className="btn" disabled={busy} onClick={() => form.restore()}>
          <span>撤销</span>
        </button>
      </div>
      <div className="t3" style={{ fontSize: 12, marginTop: 4 }}>
        每题记为不回答（不表示同意），话题下一轮开始时告诉模型；在那之前可以撤销，重新回答。
        {question.questions[0] ? ` 第一题：${question.questions[0].question.length > 40 ? `${question.questions[0].question.slice(0, 40)}…` : question.questions[0].question}` : ''}
      </div>
      <PhaseLine form={form} />
    </div>
  );
};
