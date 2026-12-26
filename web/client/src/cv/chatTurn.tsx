import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, ChevronUp, Pencil, RotateCcw } from 'lucide-react';
import type { SnapshotTopic, StepView, TurnAnswer, TurnView } from '@shared/api.interface';
import { normalizeJobId } from '@shared/liveStage';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { AnswerFoot, handedBackText } from './AnswerFoot';
import { ArtifactFold } from './ArtifactFold';
import { Md } from './Md';
import { QuoteButton } from './RoomBits';
import { ProcessTimeline } from './ProcessTimeline';
import { LiveStageBar } from './LiveStageBar';
import { isAutoFoldEligibleStatus } from './processFold';
import { expandedReplyStore, replyExpandKey, resolveReplyToggle } from './feedWindow';
import { Waterfall } from './Waterfall';
import { Pill, useTick } from './ui';
import { isTouchOnly } from './composerText';
import { ctxLimitOk, fmtDur, fmtTok, fmtWindow, hhmm, turnStats } from './lib';
import { replyFoldButtonText, replyStats, shouldFoldMobileReply } from './replyFold';
import { isAnswerBody, resolveTurnLiveProgress, resolveTurnLiveRunning, saidLabel, shownText } from './topicText';
import { useSnapshotUpdatedAt, useSyncedAt } from '@client/src/lib/syncMeta';
import { Notes, StartedChips } from './turnBits';
import { STOPPING_WORD } from './opWords';
import { useTurnOptimisticStopping } from './useStopController';
import { SentImages, ShownImages, withoutImageLine, type DrawnImage } from './TurnImages';
import { useLocalImages, type LocalImage } from '@client/src/lib/conv-store';

/* 一轮对话在大厅（管家、负责人）和话题页里画法一样（T623）：你说的是靠右的气泡，回答前一行是谁、几点，
   下面一颗“工具 N · 用时”点开是过程（瀑布和 token、速度、上下文），再是正文、产物（折叠，T645）、输入/输出两行、图。
   话题页只多一行“第 N 轮 → 结论”当目录。 */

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

/** 你说的一句（或负责人、管家替你说的）：靠右的气泡。答题的那句画成“问题 → 选择”的表，选项外写的字跟在下面；改过的能看原文；话题空闲时支持编辑并回退重发 */
const EMPTY_STEPS: StepView[] = [];

const OwnerBubbleInner: React.FC<{
  o: TurnView; answers?: TurnAnswer[] | null; hl?: boolean;
  /** 大厅（T624）：这句交给了谁（“→ 管家 → T12”），写在时间后面 */
  route?: React.ReactNode;
  /** 话题页空闲时：允许修改该条历史输入并回退重跑 */
  onEditResend?: (seq: number, newText: string) => void;
  /** 该条之后还有多少条历史记录（用于提示回退范围） */
  afterCount?: number;
  /** 动态读取当前最大 seq（避免新轮次到达时破坏所有历史 ChatRound 的 memo） */
  getMaxSeq?: () => number;
}> = ({ o, answers, hl, route, onEditResend, afterCount = 0, getMaxSeq }) => {
  const [raw, setRaw] = useState<boolean>(false);
  const [editing, setEditing] = useState<boolean>(false);
  const [draft, setDraft] = useState<string>('');
  /** 后面还有轮次时要点两下：第一下只是亮出“会舍去后面 N 条”，再点才真的重跑 */
  const [armed, setArmed] = useState<boolean>(false);
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const answer: boolean = isAnswer(o);
  const qa: TurnAnswer[] | null = answer ? (o.answers?.length ? o.answers : answers ?? null) : null;
  const label: string | null = answer || (o.by && o.by !== 'owner') || o.via || o.edited ? saidLabel(o, answer) : null;
  const queued: boolean = o.status === 'queued';
  // Covey 的图还没到时，先画刚发出时本页留下的图（T933）；到了就用 Covey 的
  const local: LocalImage[] = useLocalImages(o.key);
  const imgs: DrawnImage[] | undefined = o.images?.length ? o.images : local.length ? local : undefined;
  const editableText: string = withoutImageLine(shownText(o), imgs);
  const canEdit: boolean = !!onEditResend && !answer && !queued && o.seq > 0;

  useEffect(() => {
    if (!editing) return;
    const el = taRef.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
    el.style.height = 'auto';
    el.style.height = `${Math.min(Math.max(el.scrollHeight + 2, 54), 320)}px`;
  }, [editing]);

  const beginEdit = (): void => {
    setDraft(editableText);
    setArmed(false);
    setEditing(true);
  };
  const effectiveAfterCount: number = getMaxSeq ? Math.max(0, getMaxSeq() - o.seq) : afterCount;
  const submitEdit = (): void => {
    const clean: string = draft.trim();
    if (!clean) return;
    if (effectiveAfterCount > 0 && !armed) {
      setArmed(true);
      return;
    }
    setArmed(false);
    setEditing(false);
    onEditResend?.(o.seq, clean);
  };
  const syncTa = (el: HTMLTextAreaElement): void => {
    el.style.height = 'auto';
    el.style.height = `${Math.min(Math.max(el.scrollHeight + 2, 54), 320)}px`;
  };

  if (editing) {
    return (
      <div className="um um-editing" data-seq={o.seq}>
        <textarea
          ref={taRef}
          className="um-edit-ta"
          value={draft}
          aria-label="编辑历史消息并重发"
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => {
            setDraft(e.target.value);
            setArmed(false);
            syncTa(e.currentTarget);
          }}
          onKeyDown={(e: React.KeyboardEvent<HTMLTextAreaElement>) => {
            if (e.nativeEvent.isComposing) return;
            if (e.key === 'Escape') {
              e.preventDefault();
              setEditing(false);
              return;
            }
            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              const el = e.currentTarget;
              const start = el.selectionStart ?? draft.length;
              const end = el.selectionEnd ?? draft.length;
              const next = `${draft.slice(0, start)}\n${draft.slice(end)}`;
              setDraft(next);
              window.requestAnimationFrame(() => {
                el.setSelectionRange(start + 1, start + 1);
                syncTa(el);
              });
              return;
            }
            // 手机（纯触屏）上回车只换行，要点按钮才提交：回车直接重跑太容易误触
            if (e.key === 'Enter' && !e.shiftKey && !e.altKey && !isTouchOnly()) {
              e.preventDefault();
              submitEdit();
            }
          }}
        />
        <div className="um-edit-foot">
          <span className={`um-edit-note${armed ? ' warn' : ''}`} role={armed ? 'alert' : undefined}>
            {effectiveAfterCount > 0 ? `将舍去此条之后的 ${effectiveAfterCount} 条轨迹并按新内容重跑（不回滚已改文件）` : '将按新内容重新执行本轮'}
          </span>
          <div className="um-edit-acts">
            <button type="button" className="btn sm" onClick={() => setEditing(false)}>取消</button>
            <button type="button" className={`btn sm pri${armed ? ' um-confirm' : ''}`} disabled={!draft.trim()} onClick={submitEdit}>
              <RotateCcw /> {armed ? `确认舍去后面 ${effectiveAfterCount} 条并重跑` : '修改并重跑'}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className={`um${imgs?.length ? ' has-img' : ''}${qa ? ' has-qa' : ''}${queued ? ' um-queued' : ''}`} data-seq={o.seq} style={hl ? { boxShadow: JUMP_RING } : undefined}>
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
          <Md body={editableText} said />
        )}
      </div>
      <span className="tm">
        {canEdit ? (
          <button type="button" className="um-edit-btn" onClick={beginEdit} title="编辑此条并回退重发" aria-label="编辑并重发">
            <Pencil />
            <span>编辑</span>
          </button>
        ) : null}
        {queued ? <span className="um-qtag">排队中 · 本轮结束后执行</span> : null}
        {hhmm(o.started_at)}
        {route ? <span className="rm-route"> {route}</span> : null}
      </span>
      {imgs?.length ? <SentImages images={imgs} /> : null}
    </div>
  );
};

export const OwnerBubble = React.memo(OwnerBubbleInner);

/** 过程面板下面的数：token、速度、上下文 */
const Figures: React.FC<{ turn: TurnView }> = ({ turn }) => {
  if (!turn.usage && !turn.speed && !turn.context) return null;
  return (
    <div className="a-figs">
      {turn.usage ? (
        <span>
          {[
            turn.usage.total !== undefined && `token ${fmtTok(turn.usage.total)}`,
            turn.usage.input !== undefined && `输入 ${fmtTok(turn.usage.input)}${turn.usage.cache_read ? `（其中缓存 ${fmtTok(turn.usage.cache_read)}）` : ''}`,
            turn.usage.output !== undefined && `输出 ${fmtTok(turn.usage.output)}`,
          ].filter(Boolean).join(' · ')}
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

/** 回答的那一轮：谁、几点 → 工具（点开是过程）→ 正文 → 图、说明、开的话题、产物 → 没做完时的那一块 */
const AgentTurnInner: React.FC<{
  turn: TurnView;
  hl: boolean;
  who: string;
  /** 头像：不给就是名字的第一个字 */
  avatar?: React.ReactNode;
  /** 没做完时画在最后的（话题页是原因和按钮）；不给就是一行字 */
  fail?: React.ReactNode;
  /** 这一轮的正文不画（话题页：停止时只有一句“已停止”） */
  hideBody?: boolean;
  /** 大厅（T624）：名字旁的“引用”，和选中一段时认出是哪一条 */
  onQuote?: () => void;
  roomKey?: string;
  /** 这一轮所在的话题（记忆的「不对」发给它，v34）；大厅里的轮次自己带 topic_key */
  topicKey?: string;
  /** 运行中所属话题的实时快照（用于负责人/管家与普通话题刚开始执行、尚无步骤时补足阶段提示） */
  liveTopic?: SnapshotTopic;
  /** v63 S2/S3：断网、Bridge 停推或 /turns 持续报错时暂停假秒表与跳动动画 */
  connectionLost?: boolean;
  sseMode?: 'idle' | 'connecting' | 'sse' | 'degraded';
  onReconnect?: () => void;
  onStopAndRetry?: () => void;
  onStopAndSwitch?: () => void;
  onDiagnose?: () => void;
  busyAction?: boolean;
  onDomGrow?: () => void;
  onBeforeAutoFold?: (anchorEl?: Element | null) => void;
  onAfterAutoFold?: () => void;
}> = ({ turn, hl, who, avatar, fail, hideBody, onQuote, roomKey, topicKey, liveTopic, connectionLost, sseMode, onReconnect, onStopAndRetry, onStopAndSwitch, onDiagnose, busyAction, onDomGrow, onBeforeAutoFold, onAfterAutoFold }) => {
  const live: boolean = turn.status === 'running';
  const stopped: boolean = turn.status === 'stopped';
  const now: number = useTick(live && !connectionLost ? 1000 : 0);
  const replyAnchorRef = useRef<HTMLDivElement | null>(null);
  const pendingAutoFoldRestoreRef = useRef<boolean>(false);
  const handleProcessOpenChange = useCallback((hasOpen: boolean) => {
    hasOpenProcessRef.current = hasOpen;
  }, []);
  const handleProcessAutoFold = useCallback(() => {
    onBeforeAutoFold?.(replyAnchorRef.current);
    pendingAutoFoldRestoreRef.current = true;
    setAutoFolding(false);
    setOpen(false);
  }, [onBeforeAutoFold]);
  const st = turnStats(turn);
  const elapsed: number | null = live && turn.started_at ? now - turn.started_at : (st?.seconds ?? turn.seconds ?? null);
  const hasFigs: boolean = !!(turn.usage || turn.speed || turn.context);
  const hasSteps: boolean = !!turn.steps?.length || !!turn.live_events?.length;
  const hasRealTools: boolean = !!turn.steps?.some((s) => s.kind !== 'content' && s.kind !== 'reasoning');
  const hasFailedStep: boolean = !!turn.steps?.some((s) => s.status === 'failed');
  const reducedMotion: boolean = typeof window !== 'undefined' && Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
  // 仿 Codex：执行中被取消/停止的轮次默认保留已执行的过程展开展示，不瞬间消失（仍可手动折叠）
  // 正常完成轮若运行中曾展开工具批次，则在 2.6s 自动折叠期间保持挂载不闪烁，到点由 onAutoFold 收起
  const [open, setOpen] = useState<boolean>(() => stopped && hasSteps);
  const [autoFolding, setAutoFolding] = useState<boolean>(false);
  const prevLiveRef = useRef<boolean>(live);
  const autoExpandedRef = useRef<boolean>(false);
  const hasOpenProcessRef = useRef<boolean>(false);
  const canAutoFold: boolean = isAutoFoldEligibleStatus(turn.status) && hasOpenProcessRef.current && !hasFailedStep && !reducedMotion;
  const settlingStopped: boolean = prevLiveRef.current && !live && stopped && hasSteps;
  const settlingDone: boolean = prevLiveRef.current && !live && hasSteps && canAutoFold;
  const desktop: boolean = useIsDesktop();
  const storeTopic: string = topicKey || turn.topic_key || '';
  const effectiveTopicKey: string = turn.topic_key ?? topicKey ?? liveTopic?.key ?? '';
  const syncedAt: string | null = useSyncedAt(live);
  const snapshotUpdatedAt: number = useSnapshotUpdatedAt(live);
  const optimisticStopping: boolean = useTurnOptimisticStopping(effectiveTopicKey, turn.job_id, live);
  const turnStopping: boolean = Boolean(turn.stopping) || (live && optimisticStopping);
  const turnProgress = live && liveTopic ? resolveTurnLiveProgress(turn, liveTopic.progress, turnStopping) : undefined;
  const turnRunning = live && liveTopic ? resolveTurnLiveRunning(turn, liveTopic.running) : undefined;
  const alignedLiveTopic: SnapshotTopic | undefined = live && liveTopic
    ? (turnProgress === liveTopic.progress && (turnRunning ?? null) === (liveTopic.running ?? null)
      ? liveTopic
      : { ...liveTopic, progress: turnProgress, running: turnRunning ?? null })
    : liveTopic;
  const livePhaseHint: string = turnProgress?.phase
    || (turnRunning?.plan_doing ?? '');
  const replyKey: string = replyExpandKey(turn);
  const [bodyExpanded, setBodyExpanded] = useState<boolean>(() => Boolean(storeTopic && replyKey && expandedReplyStore.isExpanded(storeTopic, replyKey)));
  // 手机端正在流式观看的回复在结束瞬间保持展开，避免 live: true -> false 突然裁切为 320px 触发整屏回弹
  if (live) {
    autoExpandedRef.current = false;
  }
  if (prevLiveRef.current && !live && !autoExpandedRef.current) {
    autoExpandedRef.current = true;
    if (!desktop && !bodyExpanded) {
      setBodyExpanded(true);
    }
  }
  useEffect(() => {
    setBodyExpanded(Boolean(storeTopic && replyKey && expandedReplyStore.isExpanded(storeTopic, replyKey)));
  }, [storeTopic, replyKey]);
  const [procView, setProcView] = useState<'flow' | 'gantt'>('flow');
  const chip: boolean = !live && !!(st || hasFigs || hasSteps);
  const panelOpen: boolean = open || autoFolding || settlingDone || settlingStopped;
  const showFall: boolean = (live && (hasSteps || (!!turn.body && !hideBody))) || (panelOpen && (hasSteps || hasFigs));
  const foldableBody: boolean = shouldFoldMobileReply(turn.body, { desktop, live, hideBody });
  const foldedBody: boolean = foldableBody && !bodyExpanded && !hl;
  useEffect(() => {
    if (prevLiveRef.current && !live) {
      if (!desktop && foldableBody && storeTopic && replyKey) {
        expandedReplyStore.setExpanded(storeTopic, replyKey, true);
      }
      if (hasSteps) {
        if (stopped) {
          setOpen(true);
        } else if (canAutoFold) {
          setAutoFolding(true);
        }
      }
    } else if (live) {
      setAutoFolding(false);
    }
    prevLiveRef.current = live;
  }, [live, stopped, hasSteps, turn.status, canAutoFold, desktop, foldableBody, storeTopic, replyKey]);
  useLayoutEffect(() => {
    if (!panelOpen && pendingAutoFoldRestoreRef.current) {
      pendingAutoFoldRestoreRef.current = false;
      onAfterAutoFold?.();
    }
  }, [panelOpen, onAfterAutoFold]);
  const ring: React.CSSProperties = hl ? { boxShadow: JUMP_RING, borderRadius: 10 } : {};
  return (
    <div className="msg" data-seq={turn.seq} data-room-key={roomKey} data-live={live ? '1' : undefined} style={ring}>
      <div className="who">
        {avatar ?? <span className="avc">{who.slice(0, 1)}</span>}
        <b>{who}</b>
        <span>{hhmm(turn.ended_at || turn.started_at)}</span>
        {live && turn.ran_with?.actual_model ? <span className="t3">{turn.ran_with.actual_model}</span> : null}
        {live ? <Pill tone="running" text={turnStopping ? STOPPING_WORD : undefined} /> : turn.failure?.auto_retry?.state === 'pending' ? <Pill tone="running" text="自动重试" /> : null}
        {chip ? (
          <button
            type="button"
            className="fold fold-in"
            onClick={() => {
              setAutoFolding(false);
              setOpen(!panelOpen);
            }}
            aria-expanded={panelOpen}
            style={{ border: 0, cursor: 'pointer' }}
          >
            {panelOpen ? <ChevronDown /> : <ChevronRight />}
            {st ? <>工具 {st.tools}{st.thinks ? ` · 思考 ${st.thinks}` : ''}</> : '过程'}
            {elapsed ? ` · ${fmtDur(elapsed)}` : ''}
          </button>
        ) : null}
        {onQuote && !live ? <QuoteButton onClick={onQuote} /> : null}
      </div>
      {live ? (
        <LiveStageBar
          turn={turn}
          liveTopic={alignedLiveTopic}
          stopping={turnStopping}
          elapsedSec={elapsed ?? 0}
          nowSec={now}
          modelName={turn.ran_with?.actual_model || liveTopic?.model_name || liveTopic?.model}
          connectionLost={connectionLost}
          sseMode={sseMode}
          syncedAt={syncedAt}
          snapshotUpdatedAt={snapshotUpdatedAt}
          onReconnect={onReconnect}
          onStopAndRetry={onStopAndRetry}
          onStopAndSwitch={onStopAndSwitch}
          onDiagnose={onDiagnose}
          busyAction={busyAction}
        />
      ) : null}
      {showFall ? (
        <div className="wfc">
          <div className="wh">
            <b>过程</b>
            <span className="t3">{live ? (connectionLost ? '已暂停' : `本轮 ${fmtDur(elapsed)}`) : stopped ? `已停止${elapsed ? ` · ${fmtDur(elapsed)}` : ''}` : ''}</span>
            <span className="sp" />
            {st ? <span className="t3">工具 {st.tools}{st.thinks ? ` · 思考 ${st.thinks}` : ''}</span> : null}
            {hasRealTools ? (
              <span className="pt-sw" role="group" aria-label="过程视图切换">
                <button type="button" className={procView === 'flow' ? 'on' : undefined} onClick={() => setProcView('flow')}>
                  过程流
                </button>
                <button type="button" className={procView === 'gantt' ? 'on' : undefined} onClick={() => setProcView('gantt')}>
                  时间轴
                </button>
              </span>
            ) : null}
          </div>
          {procView === 'flow' ? (
            <ProcessTimeline
              steps={turn.steps ?? EMPTY_STEPS}
              liveEvents={turn.live_events}
              live={live}
              turnStatus={turn.status}
              turnKey={turn.key}
              hasStreamingBody={Boolean(turn.body && !hideBody)}
              onOpenChange={handleProcessOpenChange}
              onAutoFold={handleProcessAutoFold}
              fallbackBody={live && !hideBody ? turn.body : undefined}
              onDomGrow={onDomGrow}
            />
          ) : turn.steps?.length ? (
            <Waterfall steps={turn.steps} live={live} />
          ) : null}
          <Figures turn={turn} />
        </div>
      ) : live && hasFigs ? (
        <Figures turn={turn} />
      ) : null}
      {turn.body && !live && !hideBody ? (
        foldableBody ? (
          <div ref={replyAnchorRef} className={`rf-wrap${foldedBody ? ' is-folded' : ' is-expanded'}`} data-testid="mobile-reply-fold">
            <div className="rf-body" data-folded={foldedBody ? '1' : '0'}>
              <Md body={turn.body} dim={false} />
              {foldedBody ? <div className="rf-fade" aria-hidden="true" /> : null}
            </div>
            <button
              type="button"
              className="rf-toggle"
              data-testid="mobile-reply-fold-toggle"
              aria-expanded={!foldedBody}
              onClick={() => {
                const nextExpanded: boolean = resolveReplyToggle({ foldedBody });
                setBodyExpanded(nextExpanded);
                if (storeTopic && replyKey) {
                  expandedReplyStore.setExpanded(storeTopic, replyKey, nextExpanded);
                }
              }}
            >
              {foldedBody ? <ChevronDown /> : <ChevronUp />}
              <span>{replyFoldButtonText(!foldedBody, replyStats(turn.body))}</span>
            </button>
          </div>
        ) : (
          <div ref={replyAnchorRef}>
            <Md body={turn.body} dim={false} />
          </div>
        )
      ) : null}
      {live ? null : <ArtifactFold items={turn.artifacts} />}
      {/* 停住的那一轮也有底栏（输入、输出两行，T647 P2）：正文是停下时的原话不画时，复制的是原因和技术详情 */}
      {!live && ((Boolean(turn.body) && !hideBody) || Boolean(handedBackText(turn))) ? <AnswerFoot turn={turn} /> : null}
      {!live && hideBody && turn.status === 'failed' ? (
        <AnswerFoot turn={turn} copy={{ text: [turn.failure?.title ?? '', turn.failure?.detail ?? turn.body].filter(Boolean).join('\n'), label: '复制停住的原因' }} />
      ) : null}
      {turn.images?.length ? <ShownImages images={turn.images} /> : null}
      {live && !connectionLost ? (
        <div className="typing">
          <span className="dots"><i /><i /><i /></span>
          {turnStopping
            ? STOPPING_WORD
            : livePhaseHint
              ? `${turn.steps?.length ? '正在做' : '在做'} · ${livePhaseHint}`
              : turn.steps?.length ? '正在做' : '在做…'}
        </div>
      ) : null}
      {turn.notes?.length ? <Notes notes={turn.notes} topicKey={turn.topic_key ?? topicKey} jobId={turn.job_id} /> : null}
      {turn.started_topics?.length ? <StartedChips items={turn.started_topics} /> : null}
      {turn.status === 'failed' ? fail ?? <p style={{ color: 'var(--fail)', fontSize: 12 }}>这一轮停住了</p> : null}
      {turn.status === 'stopped' ? <p className="t3" style={{ fontSize: 12 }}>这一轮已停止</p> : null}
    </div>
  );
};

export const AgentTurn = React.memo(AgentTurnInner);

interface ChatRoundProps {
  owner: TurnView[];
  agent: TurnView | null;
  between?: React.ReactNode;
  /** 这一轮回答之后的附加区（这一轮派出的子 Agent） */
  after?: React.ReactNode;
  hl: number | null;
  who: string;
  avatar?: React.ReactNode;
  fail?: React.ReactNode;
  hideBody?: boolean;
  topicKey?: string;
  onEditResend?: (seq: number, newText: string) => void;
  maxSeq?: number;
  getMaxSeq?: () => number;
  liveTopic?: SnapshotTopic;
  connectionLost?: boolean;
  sseMode?: 'idle' | 'connecting' | 'sse' | 'degraded';
  onReconnect?: () => void;
  onStopAndRetry?: () => void;
  onStopAndSwitch?: () => void;
  onDiagnose?: () => void;
  busyAction?: boolean;
  onDomGrow?: () => void;
  onBeforeAutoFold?: (anchorEl?: Element | null) => void;
  onAfterAutoFold?: () => void;
}

/** 一轮：你说的几句（气泡）和回答（历史已完成轮次按引用跳过重渲染） */
const ChatRoundInner: React.FC<ChatRoundProps> = ({ owner, agent, between, after, hl, who, avatar, fail, hideBody, topicKey, onEditResend, maxSeq = 0, getMaxSeq, liveTopic, connectionLost, sseMode, onReconnect, onStopAndRetry, onStopAndSwitch, onDiagnose, busyAction, onDomGrow, onBeforeAutoFold, onAfterAutoFold }) => (
  <>
    {owner.map((o: TurnView) => (
      <OwnerBubble
        key={o.key}
        o={o}
        answers={agent?.answers}
        hl={hl === o.seq}
        onEditResend={onEditResend}
        afterCount={maxSeq > o.seq ? maxSeq - o.seq : 0}
        getMaxSeq={getMaxSeq}
      />
    ))}
    {between}
    {agent ? (
      <AgentTurn
        turn={agent}
        hl={hl === agent.seq}
        who={who}
        avatar={avatar}
        fail={fail}
        hideBody={hideBody}
        topicKey={topicKey}
        liveTopic={liveTopic}
        connectionLost={connectionLost}
        sseMode={sseMode}
        onReconnect={onReconnect}
        onStopAndRetry={onStopAndRetry}
        onStopAndSwitch={onStopAndSwitch}
        onDiagnose={onDiagnose}
        busyAction={busyAction}
        onDomGrow={onDomGrow}
        onBeforeAutoFold={onBeforeAutoFold}
        onAfterAutoFold={onAfterAutoFold}
      />
    ) : null}
    {after}
  </>
);

const hlInRound = (hl: number | null, owner: TurnView[], agent: TurnView | null): number | null => {
  if (hl === null) return null;
  if (agent?.seq === hl) return hl;
  return owner.some((o: TurnView) => o.seq === hl) ? hl : null;
};

export const ChatRound = React.memo(ChatRoundInner, (prev: ChatRoundProps, next: ChatRoundProps): boolean => {
  if (prev.agent !== next.agent) return false;
  if (prev.between !== next.between) return false;
  if (prev.after !== next.after) return false;
  if (prev.owner.length !== next.owner.length || prev.owner.some((o: TurnView, i: number) => o !== next.owner[i])) return false;
  if (hlInRound(prev.hl, prev.owner, prev.agent) !== hlInRound(next.hl, next.owner, next.agent)) return false;
  if (prev.who !== next.who || prev.avatar !== next.avatar || prev.fail !== next.fail) return false;
  if (prev.hideBody !== next.hideBody || prev.topicKey !== next.topicKey || prev.onEditResend !== next.onEditResend) return false;
  if (prev.getMaxSeq !== next.getMaxSeq) return false;
  if (prev.liveTopic !== next.liveTopic || prev.connectionLost !== next.connectionLost || prev.sseMode !== next.sseMode || prev.busyAction !== next.busyAction) return false;
  if (prev.onDomGrow !== next.onDomGrow || prev.onBeforeAutoFold !== next.onBeforeAutoFold || prev.onAfterAutoFold !== next.onAfterAutoFold) return false;
  if (!next.getMaxSeq && next.onEditResend && prev.maxSeq !== next.maxSeq) return false;
  return true;
});
