import React, { useEffect, useState } from 'react';
import { Paperclip } from 'lucide-react';
import type { OutboxView, QueuedJobView, SnapshotTopic, TurnAnswer, TurnView } from '@shared/api.interface';
import { useSnapshotLive } from '@client/src/hooks/use-workbench';
import { useTrackedOp } from './sendOp';
import { bindLocalImagesToTurn, keepLocalImages, localImagesOf, removePending, usePending, type LocalImage, type Pending, type PendingFile } from '@client/src/lib/conv-store';
import { fmtWindow, shortWhen } from './format';
import { shouldDropPendingBubble } from '@client/src/data/pendingOps';
import { Md } from './Md';
import { AnswerTable } from './chatTurn';
import { QuestionPanel, type QuestionForm, type QuestionSourceTopic } from './Question';
import { bubbleWords } from './opWords';
import { liveEtaDisplay, progressNote, saidLabel, shownText } from './topicText';
import { Dot, useTick } from './ui';
import { oneLine, type Mark } from './jumpMarks';
import { SentImages, withoutImageLine, type DrawnImage } from './TurnImages';
import { findEchoedTurn, pendingMessageId, visiblePendingItems } from './queuedState';
import type { Group } from './collab';
import { failReason, type FailFix } from './failedSay';
import { SayFail } from './SayFail';

/** 标签页现在看得见吗（大厅的已读位置只在看着的时候往前推，T992） */
export function usePageVisible(): boolean {
  const [v, setV] = useState<boolean>(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');
  useEffect(() => {
    const on = (): void => setV(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  return v;
}

/** 大厅的未读分界线：画在第一条未读前面，留到你离开这一页（cv/unread.ts） */
export const UnreadLine: React.FC = () => (
  <div className="unread-line" data-unread-line="1" role="separator" aria-label="以下是没读过的">
    <span>以下未读</span>
  </div>
);

/** 输入框上沿的运行胶囊（T753，学 Granola、Persona）：话题在跑时写它此刻在干什么（progressNote：在等一条命令跑完 · 已 59 分钟），
 *  没有细节时写阶段或“在做”；可能卡住时换成可能卡住的点。自己每秒刷新，不带着整段对话重画 */
export const LivePill: React.FC<{ topic: SnapshotTopic }> = ({ topic }) => {
  // 写的是“已 1 分钟、已 30 秒”这种粗粒度，5 秒一刷就够
  const now: number = useTick(5000);
  const live: boolean = useSnapshotLive();
  const note = progressNote(topic.progress, now);
  const stuck: boolean = live && note.stuck;
  const text: string = live || topic.progress?.stopping ? note.text : '';
  const eta = liveEtaDisplay(topic.progress, { live, running: true });
  return (
    <div className={`livepill${stuck ? ' stuck' : ''}`} role="status" data-testid="live-pill">
      <Dot tone={stuck ? 'stuck' : 'running'} />
      <span className="livepill-txt">{text || topic.progress?.phase || '在做'}</span>
      {eta.label ? (
        <span className="livepill-eta" title={eta.tip} data-testid="live-pill-eta">
          · {eta.label}
        </span>
      ) : null}
    </div>
  );
};

/** 输入框下沿的上下文用量（T753）：知道窗口多大时前面一条细进度条，过八成变橙（快满了，下一轮可能先压缩）；不知道时只写用了多少 */
export const ContextMeter: React.FC<{ used: number; limit: number }> = ({ used, limit }) => {
  const pct: number = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return (
    <span className="cp-ctx" title={limit > 0 ? `上下文已用 ${pct}%` : undefined}>
      {limit > 0 ? (
        <span className={`cp-ctxbar${pct >= 80 ? ' full' : ''}`} aria-hidden="true">
          <i style={{ width: `${pct}%` }} />
        </span>
      ) : null}
      {limit > 0 ? `上下文 ${Math.round(used / 1000)}K / ${fmtWindow(limit)}` : `上下文 ${Math.round(used / 1000)}K`}
    </span>
  );
};

/** 刚发出的一句话或提交的回答：发送中时半透明；写进网页库就画成正式样子；
 *  没发出去或 Covey 拒收时留在原位，红字写“未发送”和完整原因，下面一排修法（换配置或去设置、重试、放回输入框、删掉） */
const PendingBubble: React.FC<{
  p: Pending;
  row: OutboxView | undefined;
  onDelete: () => void;
  onResend?: () => void;
  resendTitle?: string;
  onRestore?: () => void;
  fixFor?: (p: Pending, reason: string) => FailFix | null;
  onFix?: (fix: FailFix) => void;
}> = ({ p, row, onDelete, onResend, resendTitle, onRestore, fixFor, onFix }) => {
  const tr = useTrackedOp(p.id);
  const w = bubbleWords(p, row, tr);
  const failed: boolean = w.tone === 'bad';
  // 失败原因：本页记着的优先，其次发件箱那一行、跟踪器问到的回执（拒收），都写全
  const reason: string = !failed
    ? ''
    : p.phase === 'failed'
      ? failReason(p)
      : failReason({ rejected: true }, row?.state === 'failed' ? row.message : tr?.message ?? '');
  const fix: FailFix | null = failed && fixFor ? fixFor(p, reason) : null;
  const qa: TurnAnswer[] | null = p.answers?.length ? p.answers : null;
  const localImgs: LocalImage[] = localImagesOf(p.files);
  const imgs: DrawnImage[] = localImgs.length
    ? localImgs
    : (p.reuseImages ?? []).map((id: string): DrawnImage => ({ id, kind: 'sent' }));
  return (
    <div
      className={`um${imgs.length ? ' has-img' : ''}${qa ? ' has-qa' : ''}${failed ? ' is-failed' : ''}`}
      data-testid={failed ? 'pending-failed-bubble' : qa ? 'pending-answer-bubble' : undefined}
      style={{ opacity: w.faded ? 0.8 : 1 }}
    >
      <div className="um-tx">
        {qa ? (
          <>
            <span className="a-who">你的回答</span>
            <AnswerTable answers={qa} label="你的回答" bare />
            {p.note ? <Md body={p.note} said /> : null}
          </>
        ) : p.text ? (
          <Md body={p.text} said />
        ) : null}
        {p.files?.some((f: PendingFile) => !f.src) ? (
          <div className="um-files">
            {p.files.filter((f: PendingFile) => !f.src).map((f: PendingFile, i: number) => (
              <span className="um-file" key={`${i}-${f.name}`}>
                <Paperclip /> {f.name}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      {failed ? null : (
        <span className="tm" title={w.title || undefined}>
          <span>{w.text}</span>
        </span>
      )}
      {imgs.length ? <SentImages images={imgs} /> : null}
      {failed ? (
        <SayFail
          reason={reason}
          fix={fix}
          onFix={fix && onFix ? () => onFix(fix) : undefined}
          onResend={onResend}
          resendTitle={resendTitle}
          onRestore={onRestore}
          onDelete={onDelete}
        />
      ) : null}
    </div>
  );
};

/**
 * 刚发出的那几句（单独订阅 pending，不带着整段对话重画）：发话时只有这一块跟着变。认回显（你那一行回来了、大厅里落成 ob-<op_id>、
 * 排进 topic.queued_jobs）就收掉；回执办好以后一直等不到回显的，从回执办好起留 60 秒兜底（ECHO_GRACE_MS）。对话还空着、也没有刚发的，写“还没有对话。”
 */
export const PendingList: React.FC<{
  topicKey: string;
  turns: TurnView[];
  outbox: OutboxView[];
  loaded: boolean;
  room: boolean;
  hasCustomEmpty?: boolean;
  queueBubbleOn?: boolean;
  queuedJobs?: readonly QueuedJobView[];
  topicRunning?: boolean;
  openQuestionToken?: string;
  onResend?: (p: Pending) => void;
  canResendFor?: (p: Pending) => boolean;
  resendLabelFor?: (p: Pending) => string;
  onRestore?: (p: Pending) => void;
  canRestoreFor?: (p: Pending) => boolean;
  /** 失败的这句能往哪儿修（模型或推理档位不对时：换配置、去设置），没有就不画 */
  fixFor?: (p: Pending, reason: string) => FailFix | null;
  onFix?: (fix: FailFix) => void;
  /** 删掉失败气泡；不给时照旧从本页收掉 */
  onDelete?: (p: Pending) => void;
}> = React.memo(function PendingList({ topicKey, turns, outbox, loaded, room, hasCustomEmpty = false, queueBubbleOn = false, queuedJobs, topicRunning = false, openQuestionToken = '', onResend, canResendFor, resendLabelFor, onRestore, canRestoreFor, fixFor, onFix, onDelete }) {
  const pending: Pending[] = usePending(topicKey);
  useEffect(() => {
    if (!pending.length || !loaded) return;
    const gone: string[] = [];
    for (const p of pending) {
      // Covey 拒收的不自动收：等你重试、放回输入框或删掉（回来的那一行是旧 Covey 写进历史的残留，不算发出去了）
      if ((p.phase === 'failed' && p.rejected) || outbox.some((o: OutboxView) => o.op_id === p.id && o.state === 'failed')) continue;
      // 带附件的那一轮，Covey 在正文后面拼了附件块：比开头；只有附件没有字的，比“这之后来了你的一轮”
      // 补充进在跑的任务时，你那一行排在在跑那一轮前面、占了它原来的 seq（它挪到下一个）：同 seq 的，写下的时刻在发出之后（容两分钟钟差）也算回来了
      const back: TurnView | undefined = findEchoedTurn(p, turns, room);
      const echoed: boolean = !!back;
      // 你那一行回来了：接着画这里的本地图。Covey 的图没到时不退回“附件：图片 N 张”，到了也不用再取一遍、不闪
      if (back) keepLocalImages(back.key, bindLocalImagesToTurn(localImagesOf(p.files), back.images));
      const inQueue: boolean = !!queuedJobs?.some((j: QueuedJobView) => j.message_id === pendingMessageId(p.id));
      const row: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
      const keepWhileRunning: boolean = Boolean(
        topicRunning
        && p.kind === 'answer'
        && (!openQuestionToken || openQuestionToken !== p.answerToken),
      );
      if (echoed || inQueue || shouldDropPendingBubble(p, row?.state, Date.now(), { keepWhileRunning })) gone.push(p.id);
    }
    if (gone.length) removePending(topicKey, gone);
  }, [pending, turns, outbox, loaded, topicKey, room, queuedJobs, topicRunning, openQuestionToken]);
  const visiblePending: Pending[] = visiblePendingItems(pending, { turns, queuedJobs, queueBubbleOn, room });
  return (
    <>
      {loaded && !hasCustomEmpty && !turns.length && !visiblePending.length && !(queuedJobs?.length) ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>还没有对话。</p> : null}
      {visiblePending.map((p: Pending) => (
        <PendingBubble
          key={p.id}
          p={p}
          row={outbox.find((o: OutboxView) => o.op_id === p.id)}
          onDelete={() => (onDelete ? onDelete(p) : removePending(topicKey, [p.id]))}
          onResend={onResend && (!canResendFor || canResendFor(p)) ? () => onResend(p) : undefined}
          resendTitle={resendLabelFor ? resendLabelFor(p) : undefined}
          onRestore={onRestore && (!canRestoreFor || canRestoreFor(p)) ? () => onRestore(p) : undefined}
          fixFor={fixFor}
          onFix={onFix}
        />
      ))}
    </>
  );
});

/** 问题面板容器：透传卡内输入、统一附件槽与折展回调 */
export const QuestionSlot: React.FC<{
  topicKey: string;
  form: QuestionForm;
  canAttach?: boolean;
  onSubmitted?: () => void;
  onFoldChange?: (folded: boolean) => void;
  readonly?: boolean;
  sourceTopic?: QuestionSourceTopic | null;
  onJumpToSource?: (() => void) | null;
  expandSignal?: number;
  onExpanded?: () => void;
}> = ({ topicKey, form, canAttach = false, onSubmitted, onFoldChange, readonly = false, sourceTopic = null, onJumpToSource = null, expandSignal = 0, onExpanded }) => (
  <QuestionPanel
    key={form.question?.token ?? ''}
    topicKey={topicKey}
    form={form}
    canAttach={canAttach}
    onSubmitted={onSubmitted}
    onFoldChange={onFoldChange}
    readonly={readonly}
    sourceTopic={sourceTopic}
    onJumpToSource={onJumpToSource}
    expandSignal={expandSignal}
    onExpanded={onExpanded}
  />
);

/** 聊天样式（管家、负责人）的刻度：你说的每一句；卡片正文是紧跟着的那条回答 */
export function chatMarks(groups: Group[]): Mark[] {
  const out: Mark[] = [];
  for (const g of groups) {
    const reply: string = g.agent && g.agent.role !== 'event' ? oneLine(g.agent.body, 160) : '';
    for (const o of g.owner) {
      const said: string = oneLine(withoutImageLine(shownText(o), o.images), 90);
      const by: boolean = !!(o.by && o.by !== 'owner') || !!o.via;
      out.push({
        seq: o.seq,
        topicKey: o.topic_key,
        title: said || (o.images?.length ? '（图片）' : o.attachments?.length ? '（附件）' : '（空）'),
        body: reply,
        meta: `${by ? `${saidLabel(o, !!o.answers?.length)} · ` : ''}${shortWhen(o.started_at)}`,
        quiet: by,
      });
    }
  }
  return out;
}
