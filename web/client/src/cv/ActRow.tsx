/**
 * 统一动作行与动态组（docs/ui.md 5.5 节）：
 * 一个组件承接全部二级、三级条目（话题交回、他方负责人自醒汇报、负责人调度、转交回执、别处等你、
 * 系统自动触发、专项进出、协作往返与回执、其他事件），以及相邻 >=2 条非对话条目自动合并的动态组。
 * 转交回执完整保留原始换行正文与下方可点专项/话题去向小卡。
 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, CornerUpLeft } from 'lucide-react';
import type { CollabView, QuestionView, RoomReadMark, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useWebOps } from '@client/src/hooks/use-workbench';
import { AnswerFoot, TurnAttachments } from './AnswerFoot';
import { CollabBlock, CollabReceipt } from './CollabBits';
import { receiptOf, type QuoteRef } from './collab';
import { clusterTimeText, rowMatchesTarget, type ActRowItem, type ClusterRow } from './feedRows';
import { useFold, useFoldAny, useFoldScope } from './foldMemory';
import { fmtDur, shortWhen } from './format';
import { turnStats } from './lib';
import { Md } from './Md';
import { ReplyVariantBar, useReplyVariant } from './ReplyVariant.tsx';
import { RoleAvatar } from './RoomBits';
import { TopicBadge } from './RoleAvatar';
import { handoverGoes, parseHandoverLine, speaker, type HandoverGo, type ParsedHandover, type RoomTurn, type Speaker } from './room';
import { isFailedTurn, isRunningTurn } from './topicSelectors';
import { firstParagraph, stripMarkdownInline } from './topicText';
import { StartedChips } from './turnBits';
import type { HlTarget } from './useFeedWindow';
import { ProcessStream } from './Waterfall';
import { canDo } from './webOps';
import { autoWakeLabel, inferLegacyAutoWake } from './autoWake';
import * as U from './unread';
import './act.css';

function systemTagAndText(t: RoomTurn): { label: string; summary: string; detail: string; hasMore: boolean } {
  const raw: string = (t.body ?? '').trim();
  const first: string = (raw.split('\n').find((line: string) => line.trim()) ?? raw).trim();
  const wake = t.auto_wake && t.auto_wake.kind !== 'lead_wake'
    ? t.auto_wake
    : t.source === 'bridge_wake'
      ? inferLegacyAutoWake(t)
      : null;
  if (wake && wake.kind !== 'lead_wake') {
    const label: string = autoWakeLabel(wake.kind);
    const summary: string = (wake.summary || first).trim();
    const detail: string = (wake.detail || raw).trim();
    const hasMore: boolean = Boolean(detail && (detail.includes('\n') || detail !== summary));
    return { label, summary: stripMarkdownInline(summary, 160) || summary, detail, hasMore };
  }
  let label = '自动触发';
  let summary: string = first;
  if (t.source === 'schedule' || /^周期任务/u.test(first)) {
    label = '周期任务';
    summary = first.replace(/^周期任务[：:\s]*/u, '').trim() || first;
  } else if (t.source === 'handover' || /转给管家/u.test(first)) {
    label = '转给管家';
    summary = first.replace(/^转给管家[：:\s]*/u, '').trim() || first;
  } else if (t.source === 'bridge_wake' || /^到点回来看/u.test(first)) {
    label = '到点回来看';
    summary = first.replace(/^到点回来看[：:\s]*/u, '').trim() || first;
  } else if (t.source === 'wake' || /^叫醒负责人/u.test(first)) {
    label = '同步进展';
    summary = first.replace(/^叫醒负责人[：:\s]*/u, '').trim() || first;
  }
  const hasMore: boolean = raw.includes('\n') && raw.length > first.length + 4;
  return { label, summary: stripMarkdownInline(summary, 160) || summary, detail: raw, hasMore };
}

export interface ActRowProps {
  item: ActRowItem;
  now: number;
  hl?: boolean;
  snap: SnapshotResponse | undefined;
  topicMap: ReadonlyMap<string, SnapshotTopic>;
  butlerKey: string | null;
  topicKey: string;
  collabMap: ReadonlyMap<string, CollabView>;
  focusCollab: string | null;
  onQuote?: (t: RoomTurn) => void;
  onPutQuote?: (q: QuoteRef) => void;
  onReplyCollab?: (t: RoomTurn, c: CollabView | undefined) => void;
  onAnswerHere?: () => void;
  askingLeadKey?: string | null;
  inCluster?: boolean;
  /** 全部动态中该条已在原房读过时轻度退让 */
  homeRead?: boolean;
  /** 全部动态中展示显式「回这句」轻钮 */
  showReplyAction?: boolean;
}

export const ActRow = React.memo(function ActRow({
  item,
  now,
  hl = false,
  snap,
  topicMap,
  butlerKey,
  topicKey,
  collabMap,
  focusCollab,
  onQuote,
  onPutQuote,
  onReplyCollab,
  onAnswerHere,
  askingLeadKey,
  inCluster = false,
  homeRead = false,
  showReplyAction = false,
}: ActRowProps) {
  const desktop: boolean = useIsDesktop();
  const ops = useWebOps();
  const t: RoomTurn = item.turn;
  // 展开态记在本页（cv/foldMemory.ts）：这一行因为轮询、窗口挪动、并组拆组重挂以后照旧开着
  const fold = useFoldScope();
  const [open, setOpenStored] = useFold(`act|${t.key}`, hl);
  const [everOpen, setEverOpen] = useState<boolean>(open);
  if (open && !everOpen) setEverOpen(true);
  const [procOpen, setProcOpen] = useFold(`proc|${t.key}`, false);
  const variant = useReplyVariant(t, desktop);
  const [loadedMeta, setLoadedMeta] = useState<{ totalSteps: number; toolSec: number } | null>(null);
  // 定位高亮点开的也记下来：3 秒后高亮撤掉不收回去
  useLayoutEffect(() => {
    if (hl) setOpenStored(true);
  }, [hl, setOpenStored]);
  const setOpen = (v: boolean): void => {
    setOpenStored(v);
    // 单独一行时点开的，以后和旁边的动态并成一组，那一组也开着，不把你开着的这条收进折起的组里
    if (!inCluster) fold?.set(`cl|${t.key}`, v);
  };
  const onStepsLoaded = useCallback((summary: { totalSteps: number; toolSec: number }): void => {
    setLoadedMeta((prev) => (
      prev && prev.totalSteps === summary.totalSteps && Math.round(prev.toolSec) === Math.round(summary.toolSec)
        ? prev
        : summary
    ));
  }, []);

  const atText: string = shortWhen(t.room_at || t.started_at || t.ended_at, now);

  if (item.actKind === 'collab') {
    return (
      <div className={`act-wrap${inCluster ? ' in-cl' : ''}`}>
        <CollabBlock
          c={collabMap.get(t.ref ?? '')}
          seq={t.seq}
          topicKey={t.topic_key}
          snap={snap}
          butler={butlerKey}
          focus={focusCollab === t.ref}
          onQuote={onPutQuote}
        />
      </div>
    );
  }

  if (item.actKind === 'collab_receipt') {
    const c: CollabView | undefined = collabMap.get(t.ref ?? '');
    return (
      <div className={`act-wrap${inCluster ? ' in-cl' : ''}`}>
        <CollabReceipt
          r={receiptOf(t, c, topicKey, snap, butlerKey)}
          rows={t.rows ?? []}
          topicKey={t.topic_key}
          c={c}
          snap={snap}
          butler={butlerKey}
          onReply={() => onReplyCollab?.(t, c)}
        />
      </div>
    );
  }

  // 转交回执：完整保留换行正文（上限 300 字）与下方可点专项/话题去向小卡
  if (item.actKind === 'handover') {
    const info: ParsedHandover = parseHandoverLine(t);
    const goes: HandoverGo[] = handoverGoes(t, snap);
    return (
      <div
        className={`act act-ho act-ho-${info.tone}${hl ? ' hl' : ''}${inCluster ? ' in-cl' : ''}`}
        data-seq={t.seq}
        data-orig-seq={t.orig_seq || undefined}
        data-topic-key={t.topic_key || undefined}
        data-testid="handover-receipt"
        data-phase={info.phase}
        data-target={info.target}
      >
        <div className="act-ho-head">
          <span className="act-ho-label short">{info.badge}</span>
          <span className="act-at short">{shortWhen(t.started_at ?? t.ended_at ?? t.room_at, now)}</span>
        </div>
        <div className="act-ho-body">
          <Md body={info.body} dim={false} />
        </div>
        {goes.length ? (
          <div className="chips act-ho-go">
            {goes.map((g: HandoverGo) => (
              <Link key={g.key} to={g.to} className={`chip${g.tone ? ` ${g.tone}` : ''}`} data-testid="handover-go">
                <span className="act-ho-go-t">
                  → {g.tag ? <b>{g.tag}</b> : null}
                  {g.tag && g.text ? ' ' : ''}
                  {g.text}
                </span>
                {g.state ? <span className="act-ho-go-s short">· {g.state}</span> : null}
              </Link>
            ))}
          </div>
        ) : null}
      </div>
    );
  }

  // 别处在等你的题：永不并组、永不折叠；显示真实发问身份（管家 / 负责人 / T 号），来源话题存在时直达前文说明
  if (item.actKind === 'question') {
    const topic: SnapshotTopic | undefined = topicMap.get(t.topic_key);
    const qView: QuestionView | undefined = t.key.startsWith('q-')
      ? snap?.questions.find((x: QuestionView) => `q-${x.token}` === t.key)
      : snap?.questions.find((x: QuestionView) => x.state === 'open' && x.topic_key === t.topic_key);
    const sp: Speaker = speaker(t, snap, butlerKey);
    const isButler: boolean = sp.kind === 'butler';
    const isLead: boolean = sp.kind === 'lead';
    const here: boolean = Boolean(askingLeadKey && t.topic_key === askingLeadKey && onAnswerHere);
    const proj: SnapshotProject | undefined = isLead
      ? snap?.projects.find(
          (p: SnapshotProject) => p.lead_topic_key === t.topic_key || p.key === topic?.project_key || p.key === qView?.project_key,
        )
      : undefined;
    const topicNum: number | null = !isButler && !isLead
      ? ((sp.number && sp.number > 0 ? sp.number : null)
        ?? (qView?.topic_number && qView.topic_number > 0 ? qView.topic_number : null))
      : null;
    const whoLabel: string = isButler
      ? '管家'
      : isLead
        ? (here ? '负责人' : sp.name)
        : (topicNum ? '' : (sp.title || topic?.title || '话题'));
    const sourceKey: string = qView?.source_topic_key && qView.source_topic_key !== t.topic_key ? qView.source_topic_key : '';
    const sourceTopic: SnapshotTopic | undefined = sourceKey ? topicMap.get(sourceKey) : undefined;
    const sourceLabel: string = sourceTopic?.number ? `看 T${sourceTopic.number} 说明` : '看来源说明';
    const goTo: string = isLead && proj
      ? `/projects/${encodeURIComponent(proj.key)}/chat`
      : `/topics/${encodeURIComponent(t.topic_key)}`;
    return (
      <div
        className={`act act-ask${hl ? ' hl' : ''}`}
        data-seq={t.seq}
        data-orig-seq={t.orig_seq || undefined}
        data-topic-key={t.topic_key || undefined}
        data-room-key={t.key}
        data-testid="act-question"
      >
        <span className="act-av">
          {isButler ? (
            <RoleAvatar who={{ kind: 'butler' }} zoom />
          ) : isLead ? (
            <RoleAvatar who={{ kind: 'lead', avatar: sp.avatar ?? proj?.avatar }} zoom />
          ) : (
            <TopicBadge number={topicNum} />
          )}
        </span>
        {whoLabel ? <b className="act-who">{whoLabel}</b> : null}
        <span className="act-wait short">等你</span>
        <span className="act-first">问你：{stripMarkdownInline(t.body, 160)}</span>
        <span className="act-at short">{atText}</span>
        {sourceKey && sourceTopic ? (
          <Link
            className="act-src short"
            to={`/topics/${encodeURIComponent(sourceKey)}`}
            title={sourceTopic.title ? `查看 ${sourceTopic.title}` : '查看来源话题说明'}
            data-testid="act-question-source"
          >
            {sourceLabel}
          </Link>
        ) : null}
        {isButler ? (
          <span className="act-muted short">去飞书答</span>
        ) : here ? (
          <button type="button" className="act-go short" onClick={onAnswerHere}>去回答 ›</button>
        ) : (
          <Link className="act-go short" to={goTo}>去回答 ›</Link>
        )}
      </div>
    );
  }

  // 负责人自动唤醒调度行：默认折叠，点开看调度记录与派出的话题
  if (item.actKind === 'wake') {
    const line: string = stripMarkdownInline(t.body.replace(/^负责人调度：/u, ''), 160);
    const why: string = (t.wake?.why ?? '').trim();
    return (
      <div
        className={`act act-wake${open ? ' open' : ''}${hl ? ' hl' : ''}${inCluster ? ' in-cl' : ''}`}
        data-seq={t.seq}
        data-orig-seq={t.orig_seq || undefined}
        data-topic-key={t.topic_key || undefined}
        data-testid="lead-wake"
      >
        <button type="button" className="act-head" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? <ChevronDown className="act-chev" aria-hidden="true" /> : <ChevronRight className="act-chev" aria-hidden="true" />}
          <span className="act-lbl short">调度</span>
          <span className="act-first">{line}</span>
          <span className="act-at short">{atText}</span>
        </button>
        {open ? (
          <div className="act-body">
            <p className="act-why">{why ? `自动唤醒：${why}；` : '自动唤醒；'}这一轮没发给你，下面是负责人记的调度记录。</p>
            {t.wake?.text ? <Md body={t.wake.text} dim={false} /> : <p className="act-why">没写调度记录。</p>}
            {t.started_topics?.length ? <StartedChips items={t.started_topics} /> : null}
          </div>
        ) : null}
      </div>
    );
  }

  // 话题交回结论 & 管家页中其他负责人的自醒汇报：一行原地展开正文与实时/历史过程卡（展开收起不重建 DOM）
  if (item.actKind === 'relay' || item.actKind === 'lead_auto') {
    const isRelay: boolean = item.actKind === 'relay';
    const topic: SnapshotTopic | undefined = isRelay ? topicMap.get(t.topic_key) : undefined;
    const liveTopic: SnapshotTopic | undefined = topicMap.get(t.topic_key);
    const sp: Speaker = speaker(t, snap, butlerKey);
    const proj: SnapshotProject | undefined = !isRelay
      ? snap?.projects.find((p: SnapshotProject) => p.lead_topic_key === t.topic_key)
      : undefined;
    const title: string = isRelay ? (topic?.title || '话题') : sp.name;
    const running: boolean = isRunningTurn(t);
    const failed: boolean = isFailedTurn(t.status);
    const stopped: boolean = t.status === 'stopped';
    const statusWord: string = running ? '在做' : stopped ? '已停止' : failed ? '停住了' : isRelay ? '交回' : '同步进展';
    const goHref: string = isRelay
      ? `/topics/${encodeURIComponent(t.topic_key)}`
      : proj ? `/projects/${encodeURIComponent(proj.key)}` : '';
    const goLabel: string = isRelay
      ? (topic?.number ? `打开 T${topic.number} 全文 ›` : '打开全文 ›')
      : '进专项 ›';
    const quoteTurn = onQuote ? () => onQuote(t) : undefined;
    const st = turnStats(t);
    const elapsed: number | null = st?.seconds ?? t.seconds ?? (loadedMeta && loadedMeta.toolSec > 0 ? loadedMeta.toolSec : null);
    const progressNotesCount: number = t.progress_notes?.length ?? t.progress_notes_count ?? 0;
    const hasProgressNotes: boolean = progressNotesCount > 0;
    const stepsOmitted: boolean = !running && !t.steps?.length && ((t.steps_count ?? 0) > 0 || (t.progress_notes_count ?? 0) > 0);
    const hasSteps: boolean = Boolean(t.steps?.length || (t.total_steps ?? 0) > 0 || (t.steps_count ?? 0) > 0);
    const effectiveTopicKey: string = t.topic_key || topicKey;
    const canLoadOlderSteps: boolean = !running && !hasSteps && Boolean(effectiveTopicKey && t.job_id) && (ops === undefined || canDo(ops, 'steps_fetch'));
    const hasProcess: boolean = !running && Boolean(st || hasProgressNotes || canLoadOlderSteps);
    const processLabel: string = st
      ? `工具 ${st.tools}${st.thinks ? ` · 思考 ${st.thinks}` : ''}${elapsed ? ` · ${fmtDur(elapsed)}` : ''}`
      : loadedMeta && loadedMeta.totalSteps > 0
        ? `工具 ${loadedMeta.totalSteps}${elapsed ? ` · ${fmtDur(elapsed)}` : ''}`
        : hasProgressNotes
          ? `进展 ${progressNotesCount}${elapsed ? ` · ${fmtDur(elapsed)}` : ''}`
          : `查看执行过程${elapsed ? ` · ${fmtDur(elapsed)}` : ''}`;
    const processEntry = hasProcess
      ? { label: processLabel, open: procOpen, onToggle: () => setProcOpen(!procOpen) }
      : undefined;
    const livePreview: string = stripMarkdownInline(liveTopic?.running?.step_label || liveTopic?.progress?.phase || '', 120)
      || firstParagraph(t.body, 120)
      || '正在推进中，点开查看实时过程';
    return (
      <div
        className={`act act-turn${open ? ' open' : ''}${running ? ' is-running' : ''}${hl ? ' hl' : ''}${inCluster ? ' in-cl' : ''}${homeRead ? ' is-home-read' : ''}`}
        data-seq={t.seq}
        data-orig-seq={t.orig_seq || undefined}
        data-topic-key={t.topic_key || undefined}
        data-room-key={t.key}
        data-home-read={homeRead ? '1' : undefined}
        data-testid={isRelay ? 'act-relay' : 'act-lead-auto'}
      >
        <div className="act-line">
          <div className="act-head-wrap">
            <button
              type="button"
              className="act-head"
              aria-expanded={open}
              aria-label={isRelay && topic?.number ? `T${topic.number} ${title}` : title}
              data-testid={running && !isRelay ? 'act-lead-live-toggle' : undefined}
              onClick={() => setOpen(!open)}
            >
              {open ? <ChevronDown className="act-chev" aria-hidden="true" /> : <ChevronRight className="act-chev" aria-hidden="true" />}
              <span className="act-av">
                {isRelay ? <TopicBadge number={topic?.number} /> : <RoleAvatar who={{ kind: 'lead', avatar: sp.avatar }} />}
              </span>
              <b className="act-who">{title}</b>
              <span className={`act-st${failed ? ' is-bad' : running ? ' is-run' : ''} short`}>{statusWord}</span>
              <span className="act-first">{open ? '' : running ? livePreview : firstParagraph(variant.activeBody, 120)}</span>
              {homeRead ? <span className="act-home-read-mark short">原房已读</span> : null}
              <span className="act-at short">{atText}</span>
            </button>
            {desktop ? (
              <span className="act-acts">
                {quoteTurn && !showReplyAction ? (
                  <button type="button" className="act-btn short" onClick={quoteTurn} title="引用追问">
                    <CornerUpLeft aria-hidden="true" />引用追问
                  </button>
                ) : null}
                {goHref ? <Link className="act-btn short" to={goHref} title={goLabel}>{isRelay ? (topic?.number ? `打开 T${topic.number} ›` : '打开全文 ›') : '进专项 ›'}</Link> : null}
              </span>
            ) : null}
          </div>
          {showReplyAction && quoteTurn ? (
            <button
              type="button"
              className="act-reply-btn short"
              data-testid="activity-reply-btn"
              onClick={quoteTurn}
            >
              <CornerUpLeft aria-hidden="true" />
              <span>{isRelay && topic?.number ? `回 T${topic.number}` : '回这句'}</span>
            </button>
          ) : null}
        </div>
        {open || everOpen ? (
          <div className="act-body" hidden={!open} data-testid={running && !isRelay ? 'act-lead-live-panel' : undefined}>
            {running ? (
              <ProcessStream
                turnKey={t.key}
                stepsOmitted={stepsOmitted}
                topicKey={effectiveTopicKey}
                jobId={t.job_id}
                steps={t.steps}
                totalSteps={t.total_steps ?? t.steps_count}
                progressNotes={t.progress_notes}
                liveBody={t.body}
                live
                brief
                startedAt={t.started_at}
                elapsed={elapsed}
                collapsible={false}
                onStepsLoaded={onStepsLoaded}
              />
            ) : (
              <>
                {variant.hasDual ? (
                  <ReplyVariantBar
                    mode={variant.mode}
                    modeLabel={variant.modeLabel}
                    switchLabel={variant.switchLabel}
                    onSwitch={variant.setShowPlain}
                  />
                ) : null}
                <Md body={variant.activeBody} dim={false} />
              </>
            )}
            <TurnAttachments turn={t} topicKey={effectiveTopicKey} />
            {(!desktop || isRelay) && (quoteTurn || goHref) ? (
              <div className="act-body-acts">
                {goHref ? <Link className="act-btn short" to={goHref}>{goLabel}</Link> : null}
                {quoteTurn ? (
                  <button type="button" className="act-btn short" onClick={quoteTurn}>
                    <CornerUpLeft aria-hidden="true" />引用追问
                  </button>
                ) : null}
              </div>
            ) : null}
            {!running ? <AnswerFoot turn={t} process={processEntry} onQuote={quoteTurn} copy={variant.copySpec} /> : null}
            {!running && procOpen && hasProcess ? (
              <ProcessStream
                turnKey={t.key}
                stepsOmitted={stepsOmitted}
                topicKey={effectiveTopicKey}
                jobId={t.job_id}
                steps={t.steps}
                totalSteps={t.total_steps ?? t.steps_count}
                progressNotes={t.progress_notes}
                live={false}
                brief
                startedAt={t.started_at}
                elapsed={elapsed}
                collapsible={false}
                onStepsLoaded={onStepsLoaded}
              />
            ) : null}
          </div>
        ) : null}
      </div>
    );
  }

  // 系统起的轮次（到点回来看、周期任务、转给管家）
  if (item.actKind === 'system') {
    const sys = systemTagAndText(t);
    return (
      <div
        className={`act act-sys${open ? ' open' : ''}${hl ? ' hl' : ''}${inCluster ? ' in-cl' : ''}`}
        data-seq={t.seq}
        data-orig-seq={t.orig_seq || undefined}
        data-topic-key={t.topic_key || undefined}
        data-testid="act-system"
      >
        {sys.hasMore ? (
          <button type="button" className="act-head" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? <ChevronDown className="act-chev" aria-hidden="true" /> : <ChevronRight className="act-chev" aria-hidden="true" />}
            <span className="act-lbl short">{sys.label}</span>
            <span className="act-first">{sys.summary}</span>
            <span className="act-at short">{atText}</span>
          </button>
        ) : (
          <div className="act-head is-static">
            <span className="act-dot" aria-hidden="true" />
            <span className="act-lbl short">{sys.label}</span>
            <span className="act-first">{sys.summary}</span>
            <span className="act-at short">{atText}</span>
          </div>
        )}
        {sys.hasMore && open ? (
          <div className="act-body">
            <Md body={sys.detail} dim={false} />
          </div>
        ) : null}
      </div>
    );
  }

  // 专项进出与其余系统事件行
  return (
    <div
      className={`act act-ev${hl ? ' hl' : ''}${inCluster ? ' in-cl' : ''}`}
      data-seq={t.seq}
      data-topic-key={t.topic_key || undefined}
      data-testid="act-event"
    >
      <div className="act-head is-static">
        <span className="act-dot" aria-hidden="true" />
        <span className="act-first">{stripMarkdownInline(t.body, 160)}</span>
        <span className="act-at short">{atText}</span>
      </div>
    </div>
  );
});

export interface ActClusterProps {
  cluster: ClusterRow;
  now: number;
  hl: HlTarget | null;
  pendingTarget?: HlTarget | null;
  focusCollab: string | null;
  snap: SnapshotResponse | undefined;
  topicMap: ReadonlyMap<string, SnapshotTopic>;
  butlerKey: string | null;
  topicKey: string;
  collabMap: ReadonlyMap<string, CollabView>;
  onQuote?: (t: RoomTurn) => void;
  onPutQuote?: (q: QuoteRef) => void;
  onReplyCollab?: (t: RoomTurn, c: CollabView | undefined) => void;
  onAnswerHere?: () => void;
  askingLeadKey?: string | null;
  isActivityRoom?: boolean;
  homeReads?: Readonly<Record<string, RoomReadMark>> | null;
  homeReadCtx?: U.HomeReadContext | null;
}

/** 动态组：相邻 >=2 条非对话条目自动合并为一行，点击原地展开；深链定位命中时同步展开以便布局后立即滚至子行 */
export const ActCluster = React.memo(function ActCluster({
  cluster,
  now,
  hl,
  pendingTarget = null,
  focusCollab,
  snap,
  topicMap,
  butlerKey,
  topicKey,
  collabMap,
  onQuote,
  onPutQuote,
  onReplyCollab,
  onAnswerHere,
  askingLeadKey,
  isActivityRoom = false,
  homeReads = null,
  homeReadCtx = null,
}: ActClusterProps) {
  const matchPending: boolean = Boolean(pendingTarget && rowMatchesTarget(cluster, pendingTarget, null));
  const matchHl: boolean = rowMatchesTarget(cluster, hl, focusCollab);
  const targetSig: string = matchPending && pendingTarget
    ? `p:${pendingTarget.topicKey ?? ''}:${pendingTarget.seq}`
    : hl && rowMatchesTarget(cluster, hl, null)
      ? `h:${hl.topicKey ?? ''}:${hl.seq}`
      : focusCollab && rowMatchesTarget(cluster, null, focusCollab)
        ? `c:${focusCollab}`
        : '';
  const hasTarget: boolean = matchPending || matchHl;
  // 开没开按组里每一条记在本页（cv/foldMemory.ts）：组的第一条被挤出窗口、单条并成组、组被拆开以后都认得出这是你开过的
  const ids: string[] = useMemo(() => cluster.items.map((item: ActRowItem) => `cl|${item.key}`), [cluster.items]);
  const [stored, setStored] = useFoldAny(ids);
  const [targetOpen, setTargetOpen] = useState<boolean>(hasTarget);
  const [openedFor, setOpenedFor] = useState<string>(targetSig);
  if (targetSig && targetSig !== openedFor) {
    setOpenedFor(targetSig);
    if (!targetOpen) setTargetOpen(true);
  }
  // 定位命中当帧就展开（布局后马上滚到子行），画之前记成开，之后和你自己点开的一样
  useLayoutEffect(() => {
    if (!targetOpen) return;
    setStored(true);
    setTargetOpen(false);
  }, [targetOpen, setStored]);
  const open: boolean = targetOpen || stored === true;
  // 开着时新并进来的条目也记成开：最早那几条以后被挤出窗口，剩下的还认得出这一组开着
  useEffect(() => {
    if (open) setStored(true);
  }, [open, ids, setStored]);

  const timeRange: string = clusterTimeText(cluster.fromAt, cluster.toAt, now);
  return (
    <div
      className={`act-cl${open ? ' open' : ''}${matchHl ? ' hl' : ''}`}
      data-testid="act-cluster"
      data-count={cluster.items.length}
    >
      <button
        type="button"
        className="act-cl-head"
        aria-expanded={open}
        onClick={() => setStored(!open)}
      >
        {open ? <ChevronDown className="act-chev" aria-hidden="true" /> : <ChevronRight className="act-chev" aria-hidden="true" />}
        <span className="act-cl-sum">{cluster.summary}</span>
        {timeRange ? <span className="act-at short">{timeRange}</span> : null}
      </button>
      {open ? (
        <div className="act-cl-list" data-testid="act-cluster-list">
          {cluster.items.map((item: ActRowItem) => (
            <ActRow
              key={item.key}
              item={item}
              now={now}
              hl={rowMatchesTarget(item, hl, focusCollab)}
              snap={snap}
              topicMap={topicMap}
              butlerKey={butlerKey}
              topicKey={topicKey}
              collabMap={collabMap}
              focusCollab={focusCollab}
              onQuote={onQuote}
              onPutQuote={onPutQuote}
              onReplyCollab={onReplyCollab}
              onAnswerHere={onAnswerHere}
              askingLeadKey={askingLeadKey}
              inCluster
              homeRead={isActivityRoom && U.isHomeRead(item.turn, homeReads, 'activity', homeReadCtx)}
              showReplyAction={isActivityRoom}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
});
