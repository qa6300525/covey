import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, ChevronDown, ChevronLeft, ChevronRight, CircleHelp, FileText } from 'lucide-react';
import { toast } from 'sonner';
import { GlideMenu, Odometer, SlideSwap } from '@/components/ui/motion';
import type { OutboxView, QuestionItem, QuestionOption, QuestionView } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { isOverlayPhase, type PendingOp } from '@client/src/data/pendingOps';
import { useSendOutbox, useTopicOverlayOps, useTrackedOp } from './sendOp';
import { errorText, shortWhen } from './format';
import { BREAK_KEY, SEND_KEY } from './composerText';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { answerAct, priorAnswer } from './opTrack';
import { afterSend } from '@client/src/lib/idle';
import { isRecommended, withoutRecommended } from './recommended';
import { canDelegateQuestion, splitQuestionContext } from './questionDelegate';
import { useTick } from './ui';
import { autoSettledSummary, isAutoSettledQuestion, questionAutoAdvance } from './autonomy';
import './autonomy.css';

export { canDelegateQuestion, splitQuestionContext };

// 推荐标的认法只有一份（recommended.ts，来自 core/look.py）：以前这里自写的正则把“不推荐……”也标成推荐，又认不出 (Recommended)
export const isRec = (o: QuestionOption): boolean => isRecommended(o.label);
export const cleanLabel = (o: QuestionOption): string => withoutRecommended(o.label);

/** 单选、有选项、只有一道：看板上点选项就能答 */
export const quickAnswerable = (q: QuestionView): boolean =>
  q.questions.length === 1 && !q.questions[0].multiple && q.questions[0].options.length > 0;

/** 一道题的回答：选项原文（多选是列表）、自己写的字，或 {skip: true}（不回答此题，Covey v20） */
type AnswerValue = string | string[] | { skip: true };
/** 一次动作是哪一种：提交回答、不处理、撤销不处理、停止、先等我 */
type QuestionAct = 'answer' | 'aside' | 'restore' | 'stop' | 'hold_auto';

/** 发出一条动作；结果（已发出 → 已执行 / 失败）由对话里的 OpStatus 从 outbox 行读出，这里只管发。发请求本身失败时写进 error。 */
function useAnswer(topicKey: string): {
  send: (q: QuestionView, answers: Record<string, AnswerValue>, note?: string, skipAll?: boolean) => void;
  delegate: (q: QuestionView, note?: string) => void;
  aside: (q: QuestionView) => void;
  restore: (q: QuestionView) => void;
  stop: () => void;
  pending: boolean;
  error: string;
  opId: string;
  /** 这条动作的请求已经写进网页库（POST 回来了） */
  posted: boolean;
  act: QuestionAct | '';
} {
  const m = useSendOutbox();
  const [error, setError] = useState<string>('');
  const [opId, setOpId] = useState<string>('');
  const [postedId, setPostedId] = useState<string>('');
  const [act, setAct] = useState<QuestionAct | ''>('');
  const fire = (what: QuestionAct, payload: Record<string, unknown>): void => {
    const id: string = newOpId();
    // 先发请求、下一个任务再改界面（T1081，同停止按钮）：点击里直接改状态，整段对话重画排在请求前面
    m.mutate(
      { op_id: id, kind: what === 'stop' ? 'stop' : 'answer', topic_key: topicKey, payload },
      { onSuccess: () => setPostedId(id), onError: (e: Error) => setError(errorText(e)) },
    );
    afterSend(() => {
      setError('');
      setOpId(id);
      setAct(what);
    });
  };
  return {
    pending: m.isPending,
    error,
    opId,
    posted: !!opId && postedId === opId,
    act,
    send: (q: QuestionView, answers: Record<string, AnswerValue>, note = '', skipAll = false): void =>
      fire('answer', { token: q.token, ...(skipAll ? { skip: true } : {}), answers, note: note.trim() }),
    delegate: (q: QuestionView, note = ''): void =>
      fire('answer', { token: q.token, delegate: true, note: note.trim() }),
    aside: (q: QuestionView): void => fire('aside', { token: q.token, aside: true }),
    restore: (q: QuestionView): void => fire('restore', { token: q.token, restore: true }),
    stop: (): void => fire('stop', {}),
  };
}

/** 一道题现在的选择：点的选项、自己写的字、不回答此题、是不是点开了“都不合适，自己写” */
interface Choice {
  picked: string[];
  typed: string;
  skip: boolean;
  other: boolean;
}
const NONE: Choice = { picked: [], typed: '', skip: false, other: false };

/**
 * 一张问题的回答，和飞书问题卡对齐：
 * - 每道题：点选项；选项都不合适时“都不合适，自己写”；不想答选“不回答此题”。三样互斥。
 * - 只有一道题：底部输入框就是这道题的回答框。没点选项时写的字是“自己写的回答”，点了选项或“不回答此题”时写的字是随回答带上的补充说明。
 * - 几道题：自己写的回答在面板里各有一个框；底部输入框写的是补充说明。写了补充说明，没处理的题算“不回答此题”（不是同意），
 *   只写补充说明就是题都不答（说问题不合适、给新要求、想先问一句都写这里）；没写时每题都处理了才能提交。
 * - 按钮只有“提交回答”和“不处理”（先放下，话题下一轮前可撤销），同飞书问题卡（T631，Covey v29）。
 */
export interface QuestionForm {
  question: QuestionView | null;
  /** 只有一道题：底部输入框就是它的回答框 */
  single: boolean;
  choices: Record<string, Choice>;
  choice: (q: QuestionItem) => Choice;
  pick: (q: QuestionItem, o: QuestionOption) => void;
  type: (q: QuestionItem, v: string) => void;
  /** 不回答此题（再点一次取消） */
  skipOne: (q: QuestionItem) => void;
  /** 都不合适，自己写（再点一次取消） */
  writeOwn: (q: QuestionItem) => void;
  /** 这道题处理了没有（几道题时；只有一道题时底部输入框的字也算） */
  answered: (q: QuestionItem, text?: string) => boolean;
  /** 底部输入框有 text 时，能不能提交回答（几道题时写了补充说明就能交，没处理的题算不回答） */
  complete: (text: string) => boolean;
  /** 还没处理的题数（几道题时；底部输入框的字不算） */
  missing: number;
  submit: (text: string) => void;
  /** 跳过全部题目，只发底部补充说明 */
  submitSkipAll: (text: string) => void;
  /** 常规低风险单题一键「交给你定」 */
  delegate: (text?: string) => void;
  aside: () => void;
  restore: () => void;
  stop: () => void;
  /** 最近这次动作是哪一种 */
  act: QuestionAct | '';
  /** sending：请求还在路上；sent：写进网页库了，等 Covey（T765 F2：以前 op_id 一设就算 sent）；done、failed 是 Covey 的回执 */
  phase: 'idle' | 'sending' | 'sent' | 'done' | 'failed';
  failedMsg: string;
  /** 没办成是因为请求本身没发出去（网络、校验），不是 Covey 说不行 */
  unsent: boolean;
  /** 等待回执超时后进入“等 Covey 确认”，保持锁定不静默回滚 */
  awaitingConfirm: boolean;
  locked: boolean;
  pending: boolean;
  /** 几道题没答完就按了 Enter：面板上标出没答的题 */
  nudged: boolean;
  nudge: () => void;
}

const free = (q: QuestionItem): boolean => q.options.length === 0;

export function useQuestionForm(topicKey: string, question: QuestionView | null, ops: OutboxView[] = []): QuestionForm {
  const token: string = question?.token ?? '';
  const [state, setState] = useState<{ token: string; choices: Record<string, Choice>; nudged: boolean }>({ token, choices: {}, nudged: false });
  // 换了一张题：选过的、写过的都清掉
  const cur = state.token === token ? state : { token, choices: {}, nudged: false };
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
  // 动作发出后锁住直到服务端状态收敛或明确拒绝；等满没回音（timeout）保持锁定并温和展示“等 Covey 确认”，不静默回滚闪跳
  const closing: boolean = own || !!prior || (!!pendingOp && pendingOp.intent.type === 'answer' && pendingOp.intent.act !== 'restore');
  const locked: boolean = (closing && (phase === 'sending' || phase === 'sent' || phase === 'done')) || (ans.pending && askedFor === token);
  const items: QuestionItem[] = question?.questions ?? [];
  const single: boolean = items.length === 1;
  const choice = (q: QuestionItem): Choice => cur.choices[q.id] ?? NONE;
  const set = (q: QuestionItem, c: Choice): void => setState({ ...cur, choices: { ...cur.choices, [q.id]: c } });
  const answered = (q: QuestionItem, text = ''): boolean => {
    const c: Choice = choice(q);
    if (c.skip || c.picked.length) return true;
    return single ? text.trim().length > 0 : c.typed.trim().length > 0;
  };
  const missing: number = single ? 0 : items.filter((q: QuestionItem) => !answered(q)).length;
  const complete = (text: string): boolean => {
    if (!question || !items.length) return false;
    if (single) return answered(items[0], text);
    return missing === 0 || text.trim().length > 0;
  };
  const fire = (f: () => void): void => {
    f();
    // 请求已经发出去（useAnswer.fire），下一个任务再锁面板、清掉选过的
    afterSend(() => {
      setAskedFor(token);
      setState({ token, choices: {}, nudged: false });
    });
  };
  const value = (q: QuestionItem): AnswerValue => {
    const c: Choice = choice(q);
    if (c.skip) return { skip: true };
    if (!c.picked.length) return c.typed.trim();
    return q.multiple ? c.picked : c.picked[0];
  };
  return {
    question,
    single,
    choices: cur.choices,
    choice,
    pick: (q: QuestionItem, o: QuestionOption): void => {
      const now: string[] = choice(q).picked;
      const on: boolean = now.includes(o.label);
      const next: string[] = q.multiple ? (on ? now.filter((x: string) => x !== o.label) : [...now, o.label]) : on ? [] : [o.label];
      set(q, { ...NONE, picked: next });
    },
    type: (q: QuestionItem, v: string): void => set(q, { ...NONE, other: !free(q), typed: v }),
    skipOne: (q: QuestionItem): void => set(q, choice(q).skip ? NONE : { ...NONE, skip: true }),
    writeOwn: (q: QuestionItem): void => set(q, choice(q).other ? NONE : { ...NONE, other: true }),
    answered,
    complete,
    missing,
    submit: (text: string): void => {
      if (!question || !complete(text)) return;
      const note: string = text.trim();
      const answers: Record<string, AnswerValue> = {};
      if (single) {
        const q: QuestionItem = items[0];
        const c: Choice = choice(q);
        if (!c.skip && !c.picked.length) {
          // 没点选项：底部写的字就是回答（不是选项原文的字，Covey 当作写的回答，同飞书卡上的回答框）
          answers[q.id] = note;
          fire(() => ans.send(question, answers, ''));
          return;
        }
        answers[q.id] = value(q);
        fire(() => ans.send(question, answers, note));
        return;
      }
      // 写了补充说明：没处理的题明说“不回答此题”；若全部题目都是跳过且有补充说明，同时带顶层 skip: true 对齐后端幂等判断
      for (const q of items) answers[q.id] = answered(q) ? value(q) : { skip: true };
      const allSkipped: boolean = items.every((q: QuestionItem) => {
        const v: AnswerValue = answers[q.id];
        return typeof v === 'object' && !Array.isArray(v) && v.skip === true;
      });
      fire(() => ans.send(question, answers, note, allSkipped && note.length > 0));
    },
    submitSkipAll: (text: string): void => {
      if (!question || !items.length) return;
      const note: string = text.trim();
      if (!note) return;
      const answers: Record<string, AnswerValue> = {};
      for (const q of items) answers[q.id] = { skip: true };
      fire(() => ans.send(question, answers, note, true));
    },
    delegate: (text = ''): void => {
      if (!question || !canDelegateQuestion(question)) return;
      fire(() => ans.delegate(question, text.trim()));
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
    failedMsg,
    unsent,
    awaitingConfirm,
    locked,
    pending: ans.pending,
    nudged: cur.nudged,
    nudge: (): void => setState({ ...cur, nudged: true }),
  };
}

/** 有题在等时，底部输入框的占位文字和下面那行小字 */
export function composerWords(form: QuestionForm, text: string): { placeholder: string; hint: string } {
  const q: QuestionView | null = form.question;
  const enter = `${SEND_KEY} 提交回答 · ${BREAK_KEY} 换行`;
  if (!q || !q.questions.length) return { placeholder: '输入回答', hint: enter };
  if (form.single) {
    const item: QuestionItem = q.questions[0];
    const c: Choice = form.choice(item);
    if (c.skip) return { placeholder: '补充不回答的原因（可选）', hint: enter };
    if (c.picked.length) return { placeholder: '补充说明（可选）', hint: enter };
    if (free(item) || c.other) return { placeholder: '输入回答', hint: enter };
    return { placeholder: '点上方选项，或直接输入回答', hint: enter };
  }
  const written: boolean = text.trim().length > 0;
  return {
    placeholder: `上方有 ${q.questions.length} 道题待答 · 写补充说明可直接跳过提交`,
    hint: !form.missing
      ? written ? `${SEND_KEY} 提交回答及补充说明` : enter
      : written
        ? `${SEND_KEY} 提交（其余 ${form.missing} 题记为跳过）`
        : `还有 ${form.missing} 题未选 · 填写补充说明也可跳过提交`,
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

/** 话题页里的问题面板：满宽柔浮卡、滑移选项、多题快捷标签与竖滑翻题；底下是提交回答、跳过只发补充说明、不处理和停止这个话题。 */
export const QuestionPanel: React.FC<{
  form: QuestionForm;
  text: string;
  onWrite: () => void;
  onSubmitted?: () => void;
  readonly?: boolean;
  sourceTopic?: QuestionSourceTopic | null;
  onJumpToSource?: (() => void) | null;
  expandSignal?: number;
  onExpanded?: () => void;
}> = ({ form, text, onWrite, onSubmitted, readonly = false, sourceTopic = null, onJumpToSource = null, expandSignal = 0, onExpanded }) => {
  const holdMut = useSendOutbox();
  const [folded, setFolded] = useState<boolean>(false);
  const [peekToken, setPeekToken] = useState<string>('');
  const [heldToken, setHeldToken] = useState<string>('');
  const [confirmStop, setConfirmStop] = useState<boolean>(false);
  const [stepState, setStepState] = useState<{ token: string; index: number; showAll: boolean }>({ token: '', index: 0, showAll: false });
  const [ctxOpen, setCtxOpen] = useState<Record<string, boolean>>({});
  const lastExpandRef = useRef<number>(expandSignal);
  const pendingScrollRef = useRef<number>(0);
  const onExpandedRef = useRef<(() => void) | undefined>(onExpanded);
  onExpandedRef.current = onExpanded;
  const advanceTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (advanceTimerRef.current !== null) window.clearTimeout(advanceTimerRef.current);
  }, []);
  const question: QuestionView | null = form.question;
  const hasAutoTimer: boolean = question?.state === 'open' && typeof question.auto_advance_at === 'number';
  const now: number = useTick(hasAutoTimer ? 15000 : 0);
  const activeToken: string = question?.token ?? '';
  const peekOpen: boolean = Boolean(activeToken && peekToken === activeToken);
  const optimisticFold: boolean = Boolean(question?.state === 'open' && !readonly && form.locked && !peekOpen);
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
  const can: boolean = form.complete(text) && !locked;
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
    const box: boolean = !form.single && !c.skip && (free(q) || c.other);
    const answerBox: React.ReactNode = box ? (
      <textarea
        className={`qa${free(q) ? ' is-free' : ''}${flag ? ' is-missing' : ''}`}
        rows={2}
        disabled={locked}
        value={c.typed}
        onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => form.type(q, e.target.value)}
        placeholder={free(q) ? '这道题的回答' : '选项都不合适时，在这里写你的回答'}
        aria-label={`第 ${qi + 1} 题的回答`}
      />
    ) : null;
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
                    if (form.single) {
                      onWrite();
                      return;
                    }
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
        <div className="q-lesser">
          {free(q) ? null : (
            <Lesser
              on={c.other}
              label={OWN_LABEL}
              disabled={locked}
              onClick={() => {
                form.writeOwn(q);
                if (form.single) onWrite();
              }}
            />
          )}
          <Lesser
            on={c.skip}
            label={SKIP_LABEL}
            disabled={locked}
            onClick={() => {
              form.skipOne(q);
              if (form.single) onWrite();
            }}
          />
        </div>
        {free(q) ? null : answerBox}
      </div>
    );
  };
  return (
    <div className="qc" aria-label="等你 · 要你定">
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
          className="btn pri"
          disabled={!can}
          onClick={() => {
            form.submit(text);
            onSubmitted?.();
          }}
        >
          提交回答
        </button>
        {canDelegateQuestion(question) && !readonly ? (
          <button
            type="button"
            className="btn"
            disabled={locked}
            data-testid="question-delegate"
            title="交由模型按推荐或稳妥做法自行决定并继续推进"
            onClick={() => {
              form.delegate(text);
              onSubmitted?.();
            }}
          >
            交给你定
          </button>
        ) : null}
        {!form.single && !readonly ? (
          <button
            type="button"
            className="btn"
            disabled={locked}
            data-testid="question-skip-all"
            onClick={() => {
              if (text.trim()) {
                form.submitSkipAll(text);
                onSubmitted?.();
              } else {
                onWrite();
                toast.message('请在下方输入框写补充说明后按回车提交，上方题目将记为跳过');
              }
            }}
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
        {confirmStop ? (
          <span role="alertdialog" aria-label="确认停止" className="qf-stop-confirm">
            确认停止当前话题？
            <button type="button" className="btn qf-danger" disabled={form.pending} onClick={() => { setConfirmStop(false); form.stop(); }}>
              停止
            </button>
            <button type="button" className="btn" onClick={() => setConfirmStop(false)}>取消</button>
          </span>
        ) : (
          <button type="button" className="btn qf-danger" disabled={locked} onClick={() => setConfirmStop(true)}>
            停止话题
          </button>
        )}
      </div>
      <PhaseLine form={form} />
    </div>
  );
};

/** 动作发出后的一行：没办成的原因、已发出等 Covey、超时等 Covey 确认、已执行 */
const PhaseLine: React.FC<{ form: QuestionForm }> = ({ form }) => {
  if (form.phase === 'failed') return <div role="alert" className="q-phase q-phase-err">{opWords(form.unsent ? 'unsent' : 'failed', form.failedMsg)}，可以再试一次</div>;
  if (form.phase === 'sending') return <div role="status" className="t3 q-phase">{opWords('sending')}</div>;
  if (form.phase === 'sent' && form.awaitingConfirm) return <div role="status" className="t3 q-phase" title={opWords('timeout')}>{AWAITING_CONFIRM_WORD}</div>;
  if (form.phase === 'sent') return <div role="status" className="t3 q-phase">{opWords('waiting')}</div>;
  if (form.phase !== 'done') return null;
  const words: string = form.act === 'aside' ? '已暂不处理，等待刷新' : form.act === 'restore' ? '已撤销，等待刷新'
    : form.act === 'stop' ? '已请求停止，题一并收掉' : '已提交，等待刷新';
  return <div role="status" className="t3 q-phase">{words}</div>;
};

/** 已由夜间托管或忙碌托管自动推进结算的问题卡：标明推进档位、已选推荐项与边界说明 */
const AutoSettledPanel: React.FC<{ question: QuestionView }> = ({ question }) => {
  const s = autoSettledSummary(question);
  return (
    <div className="qc qc-muted q-auto-settled" data-testid="question-auto-settled" data-mode={s.mode} aria-label={s.title}>
      <div className="qh qh-muted">
        <Check className="qh-ic-ok" aria-hidden="true" />
        <span>{hm(question.closed_at)}{s.title}</span>
        <span className={`q-auto-tag short is-${s.mode}`}>{s.modeLabel}</span>
      </div>
      {s.answerText ? (
        <div className="q-auto-settled-ans">
          <b>按推荐项继续</b>
          <span>{s.answerText}</span>
        </div>
      ) : null}
      <div className="q-auto-boundary">{s.boundary}</div>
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
