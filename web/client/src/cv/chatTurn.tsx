import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, CornerUpLeft, Paperclip, RotateCcw } from 'lucide-react';
import { AUTO_FOLD_MS, prefersReducedMotion } from '@/components/ui/logic';
import { Fold } from '@/components/ui/motion';
import type { OutboxView, SnapshotTopic, StepView, TurnAnswer, TurnImage, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshotLive, useWebOps } from '@client/src/hooks/use-workbench';
import { AnswerFoot, TurnAttachments } from './AnswerFoot';
import { useFold } from './foldMemory';
import { aboutChars, answerBrief, routeBreaks } from './answerBrief';
import type { ReplyRef } from './replyRef';
import { Md } from './Md';
import { ReplyVariantBar, useReplyVariant } from './ReplyVariant.tsx';
import { stripLegacyGreyNote } from './replyVariant';
import { TurnCanvasCtx } from './canvasCtx';
import { ProcessStream } from './Waterfall';
import { liveStepHeadline } from './processStream';
import { Pill, useTick } from './ui';
import { canDo } from './webOps';
import { ctxLimitOk, turnStats } from './lib';
import { fmtDur, fmtTok, fmtWindow, shortWhen } from './format';
import { isAnswerBody, liveEtaDisplay, liveProgressNote, quotePreview, saidLabel, shownText } from './topicText';
import { Notes } from './turnBits';
import { opLine, STOPPING_WORD } from './opWords';
import { isFailedTurn, isOutboxFailed } from './topicSelectors';
import { SentImages, ShownImages, withoutImageLine, type DrawnImage } from './TurnImages';
import { isStoppedTemplateTurn } from './recallState';
import { useLocalImages, type LocalImage } from '@client/src/lib/conv-store';
import { TurnAutoWakeRow } from './TopicAutoWakeBar';
import { resolveTurnAutoWake } from './autoWake';
import './autonomy.css';

/* 回答四块在话题页、管家页、专项负责人页完全一致：
   1. 头行（头像、谁、时间）+ 承接锚点（回你 / 自己醒来 / 同步进展）；
   2. 正文（或运行中过程卡）；
   3. 附带条（开的话题、产物、改动、完成标准收成一排小块）；
   4. 尾行（左：执行过程入口或用时；右：紧凑操作）+ 展开态过程流 + 停住/停止说明。 */

/** 回答问题卡的那一句：问题 → 选择。bare 时不画自己的标题（在气泡里，标题是气泡那一行） */
export const AnswerTable: React.FC<{ answers: TurnAnswer[]; label?: string; bare?: boolean }> = ({ answers, label = '你的回答', bare }) => (
  <div className="a-blk">
    {bare ? null : <div className="a-bl">{label}（问题 → {label === '你的回答' ? '你的选择' : '选择'}）</div>}
    <table className="a-qa">
      <thead>
        <tr><th>问题</th><th aria-hidden="true" /><th>{label === '你的回答' ? '你的选择' : '选择'}</th></tr>
      </thead>
      <tbody>
        {answers.map((a: TurnAnswer, i: number) => (
          <tr key={i}>
            <td className="q"><span className="a-qq" title={a.question}>{a.question}</span></td>
            <td className="ar" aria-hidden="true">→</td>
            <td className={`a${a.choice === '没答' || a.choice === '跳过' ? ' skip' : ''}`}>{a.choice}</td>
          </tr>
        ))}
      </tbody>
    </table>
  </div>
);

const isAnswer = (o: TurnView): boolean => !!o.answers?.length || isAnswerBody(o.body);

/** 跳到某一轮时闪的那一圈：品牌色（橙色只说等你和可能卡住，docs/ui.md 2.2） */
const JUMP_RING = '0 0 0 2px color-mix(in srgb, var(--a1) 70%, transparent)';

/** 你说的一句（或负责人、管家替你说的）：靠右的气泡。答题的那句画成“问题 → 选择”的表，选项外写的字跟在下面；改过的能看原文 */
export const OwnerBubble = React.memo(function OwnerBubble({ o, answers, hl, route, opNotes, fail }: {
  o: TurnView;
  answers?: TurnAnswer[] | null;
  hl?: boolean;
  /** 这句交给了谁（“→ 管家 → T12”），写在时间后面 */
  route?: React.ReactNode;
  /** 附着在这条气泡下方的网页操作回执小字 */
  opNotes?: OutboxView[];
  /** 这一行其实没发出去（Covey 拒收，旧版先写进了历史）：气泡描红，底下写未发送和原因、修法（cv/SayFail.tsx） */
  fail?: React.ReactNode;
}) {
  const [raw, setRaw] = useState<boolean>(false);
  const [quoteOpen, setQuoteOpen] = useState<boolean>(false);
  const answer: boolean = isAnswer(o);
  const qa: TurnAnswer[] | null = answer ? (o.answers?.length ? o.answers : answers ?? null) : null;
  const label: string | null = answer || (o.by && o.by !== 'owner') || o.via || o.edited ? saidLabel(o, answer) : null;
  const isAutoTurn: boolean = o.by === 'auto';
  const isBusyAuto: boolean = isAutoTurn && (o.body || '').includes('忙碌托管自动推进');
  const quote = o.quote?.text ? quotePreview(o.quote.text) : null;
  const quoteRest: number = quote ? Math.max(1, quote.total - Array.from(quote.collapsed).length) : 0;
  // 刚从本页发出的这一行：Covey 的图没到时画本页留下的图；到了沿用本页已有的那张，不再取一遍、不闪
  const local: LocalImage[] = useLocalImages(o.key);
  const imgs: DrawnImage[] | undefined = o.images?.length
    ? local.length === o.images.length ? o.images.map((img: TurnImage, i: number): DrawnImage => (img.gone ? img : { ...img, src: local[i].src })) : o.images
    : local.length ? local : undefined;
  return (
    <div className={`um${imgs?.length ? ' has-img' : ''}${qa ? ' has-qa' : ''}${quote ? ' has-quote' : ''}${route ? ' has-route' : ''}${fail ? ' is-failed' : ''}`} data-seq={o.seq} data-orig-seq={(o as TurnView & { orig_seq?: number }).orig_seq || undefined} data-topic-key={o.topic_key || undefined} data-testid={fail ? 'owner-failed-bubble' : undefined} style={hl ? { boxShadow: JUMP_RING } : undefined}>
      <div className="um-tx">
        {label ? (
          <span className="a-who">
            {label}
            {o.edited ? ' · 改过' : ''}
            {o.edited ? (
              <button type="button" className="a-x um-raw" onClick={() => setRaw(!raw)}>{raw ? '看改后的' : '看原文'}</button>
            ) : null}
          </span>
        ) : null}
        {raw ? (
          <div className="a-saytx">{o.body}</div>
        ) : qa ? (
          <>
            <AnswerTable answers={qa} label={saidLabel(o, true)} bare />
            {o.note ? <Md body={o.note} said /> : null}
          </>
        ) : (
          <Md body={withoutImageLine(shownText(o), imgs)} said />
        )}
        {!raw && o.attachments?.length ? (
          <div className="um-files" data-testid="owner-attachments">
            {o.attachments.map((att: string, i: number) => (
              <span className="um-file" key={`${i}-${att}`}>
                <Paperclip aria-hidden="true" /> {att}
              </span>
            ))}
          </div>
        ) : null}
        {!raw && o.quote?.text && quote ? (
          <div className="um-quote" data-testid="owner-quote">
            <div className="um-quote-head">{o.quote.label || '引用内容'}</div>
            <div className="um-quote-body">
              <Md body={quoteOpen || !quote.truncated ? o.quote.text : quote.collapsed} said />
            </div>
            {quote.truncated ? (
              <button
                type="button"
                className="um-quote-toggle"
                aria-expanded={quoteOpen}
                onClick={() => setQuoteOpen(!quoteOpen)}
              >
                {quoteOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                {quoteOpen ? '收起' : `展开剩余全文 · 约 ${aboutChars(quoteRest)} 字`}
              </button>
            ) : null}
          </div>
        ) : null}
        {isAutoTurn && !raw ? (
          <div className="um-auto-note" data-testid="turn-auto-settled-note" data-mode={isBusyAuto ? 'busy' : 'night'}>
            {isBusyAuto ? '忙碌托管已自动推进' : '夜间已自动推进'} · 不算你本人同意或授权，也不写进长期决定
          </div>
        ) : null}
      </div>
      <span className={`tm${route ? ' tm-has-route' : ''}`}>
        <span className="tm-time short">{shortWhen(o.started_at)}</span>
        {route ? <span className="rm-route">{route}</span> : null}
      </span>
      {imgs?.length ? <SentImages images={imgs} /> : null}
      {fail ?? null}
      {opNotes?.length ? (
        <div className="um-ops" data-testid="owner-op-notes">
          {opNotes.map((op: OutboxView) => (
            <span key={op.op_id} className={`um-op${isOutboxFailed(op) ? ' bad' : ''}`} role={isOutboxFailed(op) ? 'alert' : undefined}>
              {opLine(op)}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
});

/** 过程面板下面的数：token、速度、上下文 */
const Figures: React.FC<{ turn: TurnView }> = ({ turn }) => {
  if (!turn.usage && !turn.speed && !turn.context) return null;
  return (
    <div className="a-figs">
      {turn.usage ? (
        <span>
          token {fmtTok(turn.usage.total)}
          {turn.usage.input !== undefined ? ` · 输入 ${fmtTok(turn.usage.input)}` : ''}
          {turn.usage.input !== undefined && turn.usage.cache_read ? `（其中缓存 ${fmtTok(turn.usage.cache_read)}）` : ''}
          {turn.usage.output !== undefined ? ` · 输出 ${fmtTok(turn.usage.output)}` : ''}
        </span>
      ) : null}
      {turn.speed ? <span>速度 {Math.round(turn.speed)} token/s</span> : null}
      {turn.context ? (
        <span>
          上下文 {fmtTok(turn.context.used)}
          {ctxLimitOk(turn.context) ? ` / ${fmtWindow(turn.context.limit)}（${Math.round((turn.context.used / turn.context.limit) * 100)}%）` : ''}
        </span>
      ) : null}
    </div>
  );
};

/** 回答的那一轮：统一四块（头行 + 正文/运行中过程卡 + 附带条 + 尾行与展开态过程流） */
export const AgentTurn = React.memo(function AgentTurn({ turn, hl, who, avatar, fail, hideBody, onQuote, onEditResend, roomKey, topicKey, brief, autoReport, wakeTrigger, liveTopic, replyRef, homeRead = false, replyAction, handoverCard, readOnly, topicHref, topicLinkLabel, questionContextAttr }: {
  turn: TurnView;
  hl: boolean;
  who: string;
  /** 头像：不给就是名字的第一个字 */
  avatar?: React.ReactNode;
  /** 没做完时画在最后的（原因和恢复按钮）；不给就是一行字 */
  fail?: React.ReactNode;
  /** 这一轮的正文不画（停止时只有一句停下原话，已在技术详情里） */
  hideBody?: boolean;
  /** 移入尾行的「引用」回调 */
  onQuote?: () => void;
  /** 已停止轮次的「编辑重发」回调：将本轮用户输入放回输入框 */
  onEditResend?: () => void;
  roomKey?: string;
  /** 这一轮所在的话题（记忆的「不对」发给它）；大厅里的轮次自己带 topic_key */
  topicKey?: string;
  /** 大厅和专项页的负责人对话（U30）：长回答先给首结论与首节要点，「展开剩余全文 · 约 N 字」看全文 */
  brief?: boolean;
  /** 主角自己醒来主动汇报（无紧邻用户原话）：在承接行标明“自己醒来”，与正常回答统一 1200 字以内全量直接展示 */
  autoReport?: boolean;
  /** 话题页并入回答头的前置系统自动拉起触发行（供展开查看原触发详情） */
  wakeTrigger?: TurnView | null;
  /** 运行中所属话题快照：把底部等待提示收进同一张轻量过程卡里 */
  liveTopic?: SnapshotTopic;
  /** 回答上方的承接锚点：回你哪句或同步进展 */
  replyRef?: ReplyRef;
  /** 全部动态中该条已在原所属房间读过：视觉轻度退让且不计入未读 */
  homeRead?: boolean;
  /** 全部动态中单条「回这句」轻按钮：自动切底栏发话对象并附带引用 */
  replyAction?: { label: string; onClick: () => void };
  /** 纯管家页转交专项后在回答下方展示的紧凑转交回执小卡 */
  handoverCard?: React.ReactNode;
  /** 只读话题（如别人设备或历史只读视图）：隐藏画布内嵌追问按钮 */
  readOnly?: boolean;
  /** 房间里直接展示的子话题回答：头行提供打开该子话题全文的直达入口 */
  topicHref?: string;
  topicLinkLabel?: string;
  /** 作为待答问题前文说明卡的定位标识（逗号分隔的问题 token） */
  questionContextAttr?: string;
}) {
  const ops = useWebOps();
  const desktop: boolean = useIsDesktop();
  const snapLive: boolean = useSnapshotLive();
  const live: boolean = turn.status === 'running';
  const now: number = useTick(live ? 1000 : 0);
  // 执行过程、长回答全文开没开记在本页（cv/foldMemory.ts）：这一轮重挂、进二级页再回来都照旧
  const [open, setOpen] = useFold(`proc|${turn.key}`, false);
  const [whole, setWhole] = useFold(`whole|${turn.key}`, false);
  const variant = useReplyVariant(turn, desktop);
  const { setShowPlain } = variant;
  const handleVariantSwitch = useCallback((nextPlain: boolean): void => {
    setShowPlain(nextPlain);
    if (!nextPlain && brief) setWhole(true);
  }, [setShowPlain, brief, setWhole]);
  // 只有运行中本身已展开的过程卡，跑完约 2.6 秒才平滑收成一行；原本收着的不在完成时打开，手机与减弱动效直接落收起态。
  // live 变 false 的当帧同步派生 autoFoldOpen，避免完成首帧先以 0fr 贴底、下一帧再撑开导致「回到最新」闪现。
  const [prevLive, setPrevLive] = useState<boolean>(live);
  const [liveCardOpen, setLiveCardOpen] = useState<boolean>(false);
  const [userToggledProc, setUserToggledProc] = useState<boolean>(false);
  const [autoFoldOpen, setAutoFoldOpen] = useState<boolean>(false);
  const [everShownProc, setEverShownProc] = useState<boolean>(open);
  const hasLocalAutoFoldContent: boolean =
    !!turn.steps?.length
    || !!(turn.usage || turn.speed || turn.context)
    || (turn.progress_notes?.length ?? 0) > 0;
  if (prevLive !== live) {
    setPrevLive(live);
    if (live) {
      setAutoFoldOpen(false);
      setUserToggledProc(false);
    } else {
      const canAutoFold: boolean =
        liveCardOpen
        && !userToggledProc
        && desktop
        && !prefersReducedMotion()
        && hasLocalAutoFoldContent;
      setLiveCardOpen(false);
      setAutoFoldOpen(canAutoFold);
      if (canAutoFold) setEverShownProc(true);
    }
  }
  if (!desktop && autoFoldOpen) {
    setAutoFoldOpen(false);
  }
  useEffect(() => {
    if (!autoFoldOpen) return undefined;
    const id: number = window.setTimeout(() => {
      setAutoFoldOpen(false);
    }, AUTO_FOLD_MS);
    return () => window.clearTimeout(id);
  }, [autoFoldOpen]);
  const [loadedMeta, setLoadedMeta] = useState<{ totalSteps: number; toolSec: number } | null>(null);
  useEffect(() => {
    setLoadedMeta(null);
  }, [turn.key, turn.job_id]);
  const onStepsLoaded = useCallback((summary: { totalSteps: number; toolSec: number }): void => {
    setLoadedMeta((prev) => (
      prev && prev.totalSteps === summary.totalSteps && Math.round(prev.toolSec) === Math.round(summary.toolSec)
        ? prev
        : summary
    ));
  }, []);
  const activeFold = useMemo(() => {
    if (!brief) return null;
    return answerBrief(variant.activeBody);
  }, [brief, variant.activeBody]);
  const st = turnStats(turn);
  const elapsed: number | null = live && turn.started_at ? now - turn.started_at : (st?.seconds ?? turn.seconds ?? null);
  const chipElapsed: number | null = elapsed ?? (loadedMeta && loadedMeta.toolSec > 0 ? loadedMeta.toolSec : null);
  const hasFigs: boolean = !!(turn.usage || turn.speed || turn.context);
  const progressNotesCount: number = turn.progress_notes?.length ?? turn.progress_notes_count ?? 0;
  const hasProgressNotes: boolean = progressNotesCount > 0;
  const hasLiveNotes: boolean = live && !hideBody && (hasProgressNotes || !!turn.body?.trim());
  const effectiveTopicKey: string | undefined = turn.topic_key ?? topicKey;
  const origSeqNum: number | undefined = (turn as TurnView & { orig_seq?: number }).orig_seq;
  const canvasCtxVal = useMemo(
    () =>
      turn.canvases?.length
        ? {
            topicKey: effectiveTopicKey,
            turnKey: turn.key,
            seq: turn.seq,
            origSeq: origSeqNum ?? turn.seq,
            canvases: turn.canvases,
            readOnly,
          }
        : null,
    [effectiveTopicKey, turn.key, turn.seq, origSeqNum, turn.canvases, readOnly],
  );
  const stepsOmitted: boolean = !live && !turn.steps?.length && ((turn.steps_count ?? 0) > 0 || (turn.progress_notes_count ?? 0) > 0);
  const hasSteps: boolean = !!(turn.steps?.length || (turn.total_steps ?? 0) > 0 || (turn.steps_count ?? 0) > 0);
  const canLoadOlderSteps: boolean = !live && !hasSteps && !!effectiveTopicKey && !!turn.job_id && (ops === undefined || canDo(ops, 'steps_fetch'));
  const chip: boolean = !live && !!(st || hasFigs || hasProgressNotes || canLoadOlderSteps);
  const hasProcessContent: boolean = !!turn.steps?.length || stepsOmitted || hasFigs || hasProgressNotes || canLoadOlderSteps;
  const effectiveProcOpen: boolean = open || autoFoldOpen;
  const showProcess: boolean = effectiveProcOpen && hasProcessContent;
  useEffect(() => {
    if (showProcess && !everShownProc) setEverShownProc(true);
  }, [showProcess, everShownProc]);
  const cur: StepView | undefined = live && turn.steps?.length ? ([...turn.steps].reverse().find((s: StepView) => s.status === 'running') ?? turn.steps[turn.steps.length - 1]) : undefined;
  const liveNote = live && liveTopic ? liveProgressNote(liveTopic.progress, now, snapLive) : null;
  const liveEta = live && liveTopic ? liveEtaDisplay(liveTopic.progress, { live: snapLive, running: true, stopping: Boolean(turn.stopping) }) : null;
  const liveHeadline: string = turn.stopping
    ? STOPPING_WORD
    : cur
      ? liveStepHeadline(cur)
      : liveNote?.text || liveTopic?.progress?.phase || '正在做';
  const liveWaitSub: string = !turn.stopping && cur && liveNote?.text && liveNote.text !== liveHeadline ? liveNote.text : '';
  const hasLiveCard: boolean = live && (!!cur || hasLiveNotes || !!liveWaitSub || !!liveNote?.text || !!liveEta?.label || hasFigs);
  const ring: React.CSSProperties = hl ? { boxShadow: JUMP_RING, borderRadius: 10 } : {};

  const processLabel: string = st
    ? `工具 ${st.tools}${st.thinks ? ` · 思考 ${st.thinks}` : ''}${chipElapsed ? ` · ${fmtDur(chipElapsed)}` : ''}`
    : loadedMeta && loadedMeta.totalSteps > 0
      ? `工具 ${loadedMeta.totalSteps}${chipElapsed ? ` · ${fmtDur(chipElapsed)}` : ''}`
      : hasProgressNotes
        ? `进展 ${progressNotesCount}${chipElapsed ? ` · ${fmtDur(chipElapsed)}` : ''}`
        : canLoadOlderSteps
          ? `查看执行过程${chipElapsed ? ` · ${fmtDur(chipElapsed)}` : ''}`
          : `过程${chipElapsed ? ` · ${fmtDur(chipElapsed)}` : ''}`;
  const handleLiveCardOpenChange = useCallback((isOpen: boolean): void => {
    setLiveCardOpen(isOpen);
  }, []);
  const handleLiveCardToggle = useCallback((next: boolean): void => {
    setUserToggledProc(true);
    setLiveCardOpen(next);
    setAutoFoldOpen(false);
    setOpen(next);
  }, [setOpen]);
  const toggleProcess = useCallback((): void => {
    setUserToggledProc(true);
    if (autoFoldOpen && !open) {
      setAutoFoldOpen(false);
      return;
    }
    setAutoFoldOpen(false);
    setOpen(!open);
  }, [autoFoldOpen, open, setOpen]);
  const processEntry = useMemo(
    () => (chip ? { label: processLabel, open: effectiveProcOpen, onToggle: toggleProcess } : undefined),
    [chip, processLabel, effectiveProcOpen, toggleProcess],
  );
  const failedCopy = useMemo(
    () => ({
      text: [turn.failure?.title ?? '', turn.failure?.detail ?? stripLegacyGreyNote(turn.body)].filter(Boolean).join('\n'),
      label: '复制停住的原因',
    }),
    [turn.failure?.title, turn.failure?.detail, turn.body],
  );

  const showNormalFoot: boolean = !live && ((Boolean(variant.activeBody) && !hideBody) || Boolean(processEntry));
  const showFailedFoot: boolean = !live && Boolean(hideBody) && isFailedTurn(turn.status);
  const isFolded: boolean = Boolean(activeFold && !whole && !live && !hideBody);
  const bodySource: string = isFolded && activeFold ? activeFold.head : variant.activeBody;
  const headTime: string = shortWhen(turn.ended_at || turn.started_at);
  const syncRefTime: string = replyRef?.kind === 'sync' && replyRef.at ? shortWhen(replyRef.at) : '';
  const slimStopped: boolean = !live && isStoppedTemplateTurn(turn);

  if (slimStopped) {
    const toolCount: number = st?.tools ?? loadedMeta?.totalSteps ?? 0;
    const slimParts: string[] = ['已停止'];
    if (toolCount > 0) slimParts.push(`工具 ${toolCount}`);
    else if (hasProgressNotes) slimParts.push(`进展 ${progressNotesCount}`);
    if (chipElapsed) slimParts.push(fmtDur(chipElapsed));
    const slimSummary: string = slimParts.join(' · ');
    return (
      <div
        className="msg msg-stopped-slim"
        data-seq={turn.seq}
        data-orig-seq={(turn as TurnView & { orig_seq?: number }).orig_seq || undefined}
        data-topic-key={turn.topic_key || topicKey || undefined}
        data-room-key={roomKey}
        data-testid="stopped-slim-turn"
        style={ring}
      >
        <div className="stopped-slim-row">
          {chip ? (
            <button
              type="button"
              className="stopped-slim-toggle"
              onClick={() => setOpen(!open)}
              aria-expanded={open}
              data-testid="stopped-slim-toggle"
            >
              {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              <span>{slimSummary}</span>
            </button>
          ) : (
            <span className="stopped-slim-text">{slimSummary}</span>
          )}
          {headTime ? <span className="stopped-slim-time">{headTime}</span> : null}
          {onEditResend ? (
            <button
              type="button"
              className="stopped-resend"
              onClick={onEditResend}
              data-testid="stopped-edit-resend"
            >
              <RotateCcw aria-hidden="true" />
              <span>编辑重发</span>
            </button>
          ) : null}
        </div>
        {showProcess ? (
          <ProcessStream
            turnKey={turn.key}
            stepsOmitted={stepsOmitted}
            topicKey={effectiveTopicKey}
            jobId={turn.job_id}
            steps={turn.steps}
            totalSteps={turn.total_steps ?? turn.steps_count}
            progressNotes={turn.progress_notes}
            live={false}
            brief={brief}
            startedAt={turn.started_at}
            elapsed={elapsed}
            collapsible={false}
            onStepsLoaded={onStepsLoaded}
            footer={<Figures turn={turn} />}
          />
        ) : null}
      </div>
    );
  }

  return (
    <div className={`msg${live ? ' is-live' : ''}${homeRead ? ' is-home-read' : ''}`} data-seq={turn.seq} data-orig-seq={(turn as TurnView & { orig_seq?: number }).orig_seq || undefined} data-topic-key={turn.topic_key || topicKey || undefined} data-room-key={roomKey} data-question-context={questionContextAttr || undefined} data-home-read={homeRead ? '1' : undefined} style={ring}>
      {/* 第 1 块：头行 + 承接锚点 */}
      <div className="who">
        {avatar ?? <span className="avc">{who.slice(0, 1)}</span>}
        <b title={who}>{who}</b>
        <span className="short">{headTime}</span>
        {live && (roomKey || brief) ? <Pill tone="running" /> : null}
        {homeRead ? <span className="act-home-read-mark short">原房已读</span> : null}
        {topicHref ? (
          <Link className="msg-topic-link short" to={topicHref} data-testid="msg-topic-link">
            {topicLinkLabel || '打开话题 ›'}
          </Link>
        ) : null}
        {replyAction ? (
          <button
            type="button"
            className="act-reply-btn short"
            data-testid="activity-reply-btn"
            onClick={replyAction.onClick}
          >
            <CornerUpLeft aria-hidden="true" />
            <span>{replyAction.label}</span>
          </button>
        ) : null}
      </div>
      {replyRef?.kind === 'reply' ? (
        <div className="msg-ref" data-testid="reply-ref">
          <CornerUpLeft aria-hidden="true" />
          <span>
            {`回你${replyRef.at ? ` ${shortWhen(replyRef.at)}` : ''}${replyRef.text ? `「${replyRef.text}」` : ''}`}
          </span>
        </div>
      ) : resolveTurnAutoWake(turn, wakeTrigger) ? (
        <TurnAutoWakeRow turn={turn} trigger={wakeTrigger} />
      ) : replyRef ? (
        <div className="msg-ref msg-ref-sync" data-testid="reply-ref">
          <span>
            {`${autoReport ? '自己醒来 · 同步进展' : '同步进展'}${syncRefTime && syncRefTime !== headTime ? ` · ${syncRefTime}` : ''}`}
          </span>
        </div>
      ) : autoReport ? (
        <div className="msg-ref msg-ref-sync" data-testid="reply-ref">
          <span>自己醒来</span>
        </div>
      ) : null}

      {/* 第 2 块：正文或运行中过程卡 */}
      {hasLiveCard ? (
        <ProcessStream
          topicKey={turn.topic_key ?? topicKey}
          jobId={turn.job_id}
          steps={turn.steps}
          totalSteps={turn.total_steps}
          progressNotes={turn.progress_notes}
          liveBody={!hideBody ? turn.body : ''}
          live={true}
          brief={brief}
          startedAt={turn.started_at}
          elapsed={elapsed}
          liveHeadline={liveHeadline}
          liveWaitSub={liveWaitSub}
          liveEta={liveEta?.label || undefined}
          liveEtaTip={liveEta?.tip || undefined}
          stuck={!!liveNote?.stuck}
          collapsible={true}
          onCardOpenChange={handleLiveCardOpenChange}
          onCardToggle={handleLiveCardToggle}
        />
      ) : null}
      {variant.activeBody && !live && !hideBody ? (
        <>
          {variant.hasDual ? (
            <ReplyVariantBar
              mode={variant.mode}
              modeLabel={variant.modeLabel}
              switchLabel={variant.switchLabel}
              onSwitch={handleVariantSwitch}
            />
          ) : null}
          <TurnCanvasCtx.Provider value={canvasCtxVal}>
            {isFolded ? (
              <div className="brief-clip" data-testid="brief-clip">
                <Md body={brief ? routeBreaks(bodySource) : bodySource} dim={false} />
                <div className="brief-fade" aria-hidden="true" />
              </div>
            ) : (
              <Md body={brief ? routeBreaks(bodySource) : bodySource} dim={false} />
            )}
          </TurnCanvasCtx.Provider>
        </>
      ) : null}
      {isFolded && activeFold ? (
        <button type="button" className="brief-more" onClick={() => setWhole(true)} aria-expanded={false} data-testid="brief-more">
          <span>展开剩余全文 · 约 {aboutChars(activeFold.rest)} 字</span>
          <ChevronDown aria-hidden="true" />
        </button>
      ) : null}
      {turn.images?.length ? <ShownImages images={turn.images} /> : null}
      {live && !hasLiveCard ? (
        <div className="typing">
          <span className="dots" role="img" aria-label="在做"><i /><i /><i /></span>
          {turn.stopping ? STOPPING_WORD : roomKey || brief ? (turn.steps?.length ? '正在做' : '在做…') : null}
        </div>
      ) : null}
      {turn.notes?.length ? <Notes notes={turn.notes} topicKey={turn.topic_key ?? topicKey} jobId={turn.job_id} /> : null}

      {/* 第 3 块：附带条（开的话题 / 产物 / 改动 / 完成标准）与纯管家转交回执小卡 */}
      {live ? null : <TurnAttachments turn={turn} topicKey={effectiveTopicKey} />}
      {!live && handoverCard ? handoverCard : null}

      {/* 第 4 块：尾行（左：执行过程入口或用时；右：紧凑操作）+ 展开态过程流 + 停住块 */}
      {showFailedFoot ? (
        <AnswerFoot
          turn={turn}
          process={processEntry}
          onQuote={onQuote}
          copy={failedCopy}
        />
      ) : showNormalFoot ? (
        <AnswerFoot turn={turn} process={processEntry} onQuote={onQuote} copy={variant.copySpec} />
      ) : null}
      {!live && hasProcessContent && (showProcess || everShownProc) ? (
        <Fold open={showProcess} rail className="ps-done-fold">
          <ProcessStream
            turnKey={turn.key}
            stepsOmitted={stepsOmitted && open}
            topicKey={effectiveTopicKey}
            jobId={turn.job_id}
            steps={turn.steps}
            totalSteps={turn.total_steps ?? turn.steps_count}
            progressNotes={turn.progress_notes}
            live={false}
            brief={brief}
            startedAt={turn.started_at}
            elapsed={elapsed}
            collapsible={false}
            onStepsLoaded={onStepsLoaded}
            footer={<Figures turn={turn} />}
          />
        </Fold>
      ) : null}
      {isFailedTurn(turn.status) ? fail ?? <p className="msg-fail-line">这一轮停住了</p> : null}
      {turn.status === 'stopped' ? (
        <div className="stopped-foot">
          <span className="t3">这一轮已停止</span>
          {onEditResend ? (
            <button type="button" className="stopped-resend" onClick={onEditResend} data-testid="stopped-edit-resend">
              <RotateCcw aria-hidden="true" />
              <span>编辑重发</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
});

/** 一轮：你说的几句（气泡）和回答 */
export const ChatRound = React.memo(function ChatRound({ owner, agent, hl, who, avatar, fail, hideBody, onEditResend, topicKey, liveTopic, replyRef, autoReport, wakeTrigger, opNotes, lastOwnerKey, ownerFails, readOnly }: {
  owner: TurnView[];
  agent: TurnView | null;
  hl: number | null;
  who: string;
  avatar?: React.ReactNode;
  fail?: React.ReactNode;
  hideBody?: boolean;
  onEditResend?: () => void;
  topicKey?: string;
  liveTopic?: SnapshotTopic;
  replyRef?: ReplyRef;
  autoReport?: boolean;
  wakeTrigger?: TurnView | null;
  opNotes?: OutboxView[];
  lastOwnerKey?: string | null;
  /** 其实没发出去的那几行（轮次 key → 底下那块未发送） */
  ownerFails?: ReadonlyMap<string, React.ReactNode>;
  readOnly?: boolean;
}) {
  return (
    <>
      {owner.map((o: TurnView) => (
        <OwnerBubble
          key={o.key}
          o={o}
          answers={agent?.answers}
          hl={hl === o.seq}
          opNotes={opNotes?.length && o.key === lastOwnerKey ? opNotes : undefined}
          fail={ownerFails?.get(o.key)}
        />
      ))}
      {agent ? <AgentTurn turn={agent} hl={hl === agent.seq} who={who} avatar={avatar} fail={fail} hideBody={hideBody} onEditResend={onEditResend} topicKey={topicKey} liveTopic={liveTopic} replyRef={replyRef} autoReport={autoReport} wakeTrigger={wakeTrigger} readOnly={readOnly} /> : null}
    </>
  );
});
