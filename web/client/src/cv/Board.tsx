import React, { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useNavigate } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, Play, Sparkles } from 'lucide-react';
import type {
  ActivityItem, FeedItem, OutboxStatus, QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic, StatsResponse, UsageDay,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, prefetchProjectRoom, prefetchTurns, useSendOutbox, useSettings, useSnapshot, useStats, useTidy, useUsage } from '@client/src/hooks/use-workbench';
import { fetchOutboxStatus } from '@client/src/api/workbench';
import { isPeerTopic } from '@client/src/api/peer';
import { toast } from 'sonner';
import { errorText, oneLineText } from '@client/src/lib/workbench-format';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { cleanLabel, isRec, quickAnswerable } from './Question';
import { Head, SyncDot } from './Head';
import { ConclusionBand, ConfirmButton, Dot, Pill, RollNum, Spark, StateBar, StepCells, TodoBar, useTick } from './ui';
import { byNumberDesc, byRecent, fmtTok, hhmm, pref, setPref, staleWords, toneOf, waitText, type ToneKey } from './lib';
import { BRAND, STATES } from './look.gen';
import { TidyPanel } from './Tidy';
import { etaText, FALLBACK_FAILURE, listTone, progressNote, splitTitle } from './topicText';
import { formatFailureSummary } from './failureMeta';
import { UsageBars } from './UsageBars';
import { cachePct, costText, shownDays, spanOf, weekWord } from './usageData';
import { askNumbers, asks, askSum, byProjectStart, haltWords, isHalted, isPinnedProject, ordinaryProject, withProjectPinIntents, type Asks } from './projectData';
import { useProjectPinIntents } from './PinBits';
import { DismissButton, EndButton, RecoverActions, useBoardOn } from './RecoverBits';
import { partitionBoardAsks } from './statusGroups';
import { Sheet } from './Sheet';
import { canDo } from './v34';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { LONG_WAIT_MS, sendOp, useOutboxOp } from './sendOp';
import { isInteractiveClickTarget, TopicText } from './TopicChip';
import { LaterPanel, ProjectOps } from './V34Bits';
import { BoardStuckLook } from './StuckBanner';
import { OP_WAIT_MS, opWords } from './opWords';
import { liveSubagents, liveSubagentsText, onlySubagents } from './subagentWords';
import { leadName, stewardName } from './room';
import { stewardPath, stewardRole, stewardSceneHref, stewardSourceLabel, stewardTakenKeys } from './stewardQuestions';
import { useJoinDrop } from './ProjectJoin';
import './recover.css';

const topicPath = (t: SnapshotTopic): string => `/topics/${encodeURIComponent(t.key)}`;
const tno = (t: SnapshotTopic): string => (t.number ? `T${t.number}` : '');
/** 卡上写谁：话题是 T 号头像加标题，负责人是专项头像加“专项名 · 负责人”，管家是管家头像（和侧栏、大厅一套）；幕僚长接管的题统一标自定义称呼 */
const whoName = (t: SnapshotTopic, p: SnapshotProject | undefined, snap?: SnapshotResponse, q?: QuestionView): string => {
  if (q?.steward) return stewardRole(q, snap);
  if (t.kind === 'butler') return '管家';
  if (t.kind === 'lead') return p?.is_steward ? leadName(p.title, true, snap) : `${p?.title ?? '专项'} · 负责人`;
  return t.title;
};
const Who: React.FC<{ t: SnapshotTopic; p: SnapshotProject | undefined; snap?: SnapshotResponse; q?: QuestionView }> = ({ t, p, snap, q }) => {
  const swProj = q?.steward ? snap?.projects.find((x: SnapshotProject) => x.key === q.steward?.id) : undefined;
  return (
    <>
      {q?.steward ? (
        <RoleAvatar name={swProj?.avatar} size={20} />
      ) : t.kind === 'butler' ? (
        <RoleAvatar name="butler" size={20} />
      ) : t.kind === 'lead' ? (
        <RoleAvatar name={p?.avatar} size={20} />
      ) : (
        <TopicBadge number={t.number} />
      )}
      <span className="nb-who">{whoName(t, p, snap, q)}</span>
    </>
  );
};

/** 话题、管家、负责人的“要你处理”卡：等你、停住了、可能卡住。一张卡最多一个主按钮。
 * 等你：话题、管家、负责人都支持在卡片上点快捷选项或点「不处理」直接收掉；停住了：按钮照 v33 的 failure 画，点了发 recover；
 * 手机端停住卡自动折叠次要按钮到「更多」底弹窗，防单行挤爆。 */
const ActCard: React.FC<{ t: SnapshotTopic; tone: ToneKey; snap: SnapshotResponse; q?: QuestionView; desktop: boolean }> = React.memo(({ t, tone, snap, q, desktop }) => {
  const nav = useNavigate();
  const qc = useQueryClient();
  const now: number = useTick(30000);
  const waitOp = useOutboxOp(`wait:${t.key}`);
  const board: boolean = useBoardOn();
  const settingsData = useSettings().data?.data;
  // 终结（Covey 认 end 时）：停掉、取消自动重试、不再算进要你处理；旧 Covey 退回「不管了」（要开着 Pin 看板）
  const endable: boolean = canDo(settingsData?.ops, 'end');
  const p: SnapshotProject | undefined = snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
  const item = q?.questions[0];
  const butler: boolean = t.kind === 'butler';
  const quick: boolean = tone === 'waiting' && !!q && quickAnswerable(q) && (item?.options.length ?? 0) <= 3;
  const f = t.latest_failure;
  const fSummary = f ? formatFailureSummary(f) : null;
  const since: string = waitText(Math.max(60, now - t.updated_at));
  let line: React.ReactNode;
  let meta: string;
  if (tone === 'waiting') {
    const qText = item ? item.question : oneLineText(t.latest, 120) || '在等你的回复';
    line = <>要你定：<TopicText text={qText} /></>;
    meta = `等了 ${since}`;
  } else if (tone === 'stopped') {
    line = fSummary
      ? fSummary.isAgyRelogin && fSummary.rest
        ? <><TopicText text={fSummary.head} />；<TopicText text={fSummary.rest} /></>
        : <>原因：<TopicText text={fSummary.head} /></>
      : <>原因：上一轮没做完</>;
    meta = `${hhmm(t.updated_at)} 停住`;
  } else {
    // 可能卡住：多久没动静从最后动静算（阈值是 Covey 的设置，不写死）
    const note = progressNote(t.progress, now);
    const quiet: string = note.text || `${waitText(Math.max(60, now - (t.progress?.last_activity_at ?? t.updated_at)))}没有新动静`;
    line = <>{t.progress?.last_activity ? <><TopicText text={t.progress.last_activity} />，</> : ''}{quiet}</>;
    meta = t.progress?.plan_total ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total} 步` : '';
  }
  const sw = tone === 'waiting' ? q?.steward : undefined;
  const swRole: string = sw ? stewardRole(q!, snap) : '';
  const where: string = sw
    ? stewardPath(sw.id)
    : butler
      ? '/butler'
      : t.kind === 'lead' && p?.is_steward
        ? stewardPath(p.key)
        : topicPath(t);
  const open = (): void => { void nav(where); };
  // 不管了：告诉 Covey 把话题从看板拿掉（同飞书看板卡），推回来 board 为空就不算要你处理了；不再在本机另记（P1-C3）
  const dismissBtn: React.ReactNode =
    t.kind !== 'topic' ? null : endable ? <EndButton topicKey={t.key} /> : board ? <DismissButton topicKey={t.key} /> : null;
  const dismissWaiting = (): void => {
    if (q) {
      void waitOp.run({ op_id: newOpId(), kind: 'answer', topic_key: t.key, payload: { token: q.token, aside: true } });
    } else {
      void waitOp.run({ op_id: newOpId(), kind: 'stop', topic_key: t.key, payload: {} });
    }
  };
  const waitDone: boolean = tone === 'waiting' && waitOp.phase === 'done';
  return (
    <article className={`nb-act tone-${tone}`} onMouseEnter={() => prefetchTurns(qc, t.key)} onTouchStart={() => prefetchTurns(qc, t.key)}>
      <div className="nb-acth">
        <Pill tone={tone} />
        <span className="nb-acth-right">
          <span className="nb-meta">{meta}</span>
          {(tone === 'stopped' || tone === 'stuck') && dismissBtn ? <span className="nb-end-slot">{dismissBtn}</span> : null}
        </span>
      </div>
      <Link to={where} className="nb-actt" title={!sw && t.kind === 'topic' && t.number ? `${tno(t)} ${t.title}` : undefined}><Who t={t} p={p} snap={snap} q={sw ? q : undefined} /></Link>
      {sw?.risk ? <div className="q-sw-risk nb-sw-risk" role="alert">高危确认 · {sw.risk} · 仅本人拍板</div> : null}
      <p className="nb-clamp2">{line}</p>
      {sw && (sw.recommend || sw.why) ? (
        <p className="nb-meta nb-sw-advice">
          {sw.recommend ? `${swRole}推荐：${sw.recommend}` : `${swRole}理由：${sw.why}`}
          {sw.if_not ? `（不选代价：${sw.if_not}）` : ''}
        </p>
      ) : null}
      {tone === 'stopped' && fSummary?.errorId ? (
        <div className="nb-errid" data-testid="board-failure-error-id">
          报错号 <code>{fSummary.errorId}</code>
        </div>
      ) : null}
      {quick && q && item && !waitDone ? (
        <div className="nb-opts">
          {item.options.map((o) => (
            <button
              type="button"
              key={o.label}
              className={`btn sm${isRec(o) ? ' pri' : ''}`}
              disabled={waitOp.busy}
              onClick={() => void waitOp.run({ op_id: newOpId(), kind: 'answer', topic_key: t.key, payload: { token: q.token, answers: { [item.id]: o.label }, note: '' } })}
              title={`${cleanLabel(o)}（点一下就写入回答）`}
            >
              <span className="nb-opt-tx">{cleanLabel(o)}</span>
            </button>
          ))}
        </div>
      ) : null}
      {tone === 'stopped' ? (
        <RecoverActions
          className="nb-btns"
          fold={!desktop}
          failure={f ?? FALLBACK_FAILURE}
          topicKey={t.key}
          jobId={t.latest_job_id}
          canSwitch={t.kind === 'topic'}
          noJob={open}
          // 换个模型：进话题页，输入框下沿的换配置面板直接展开（?switch=1）
          onSwitch={() => { void nav(`${topicPath(t)}?switch=1`); }}
          extra={<button type="button" className="btn sm" onClick={open}><span>打开话题</span></button>}
        />
      ) : tone === 'stuck' ? (
        <BoardStuckLook
          topicKey={t.key}
          ops={settingsData?.ops}
          onOpen={open}
          projLabel={p && t.kind === 'topic' ? p.title : isPeerTopic(t.key) ? (t.workspace ?? '') : ''}
        />
      ) : (
        <div className="nb-btns">
          {tone === 'waiting' ? (
            waitDone ? null : (
              <>
                {quick ? null : <button type="button" className="btn sm pri" onClick={open}><span>{butler ? '打开大厅回答' : '去回答'}</span></button>}
                {q ? (
                  <button type="button" className="btn sm" disabled={waitOp.busy} onClick={dismissWaiting} title="不需要处理这道题：从要你处理里撤下">
                    <span>不处理</span>
                  </button>
                ) : (
                  // 没带题目的“等你”：能做的只有停掉这个话题，照实叫停止，并且要再点一下
                  <ConfirmButton className="btn sm" confirm="确认停止" disabled={waitOp.busy} onConfirm={dismissWaiting} title="这个话题在等你，但没有带题目：停掉它，从要你处理里撤下">
                    停止
                  </ConfirmButton>
                )}
                {quick ? <button type="button" className="btn sm" onClick={open}><span>{sw ? `打开${swRole}` : butler ? '打开大厅' : '打开话题'}</span></button> : null}
                {sw && q ? <Link className="btn sm" to={stewardSceneHref(q.topic_key, sw)}><span>查看现场</span></Link> : null}
              </>
            )
          ) : (
            <button type="button" className="btn sm pri" onClick={open}><span>打开话题</span></button>
          )}
          <span className="nb-meta nb-proj">
            {sw && q
              ? `来源：${stewardSourceLabel(q.topic_key, sw, snap.topics)}`
              : p && t.kind === 'topic'
                ? p.title
                : isPeerTopic(t.key)
                  ? (t.workspace ?? '')
                  : ''}
          </span>
        </div>
      )}
      {waitOp.line ? <div role={waitOp.phase === 'failed' || waitOp.phase === 'unsent' ? 'alert' : 'status'} className={`nb-meta${waitOp.phase === 'failed' || waitOp.phase === 'unsent' ? ' a-errt' : ''}`}>{waitOp.line}</div> : null}
    </article>
  );
});

/** 护栏停住的专项或幕僚长（T647 P0-3 + T324 P2-2）：红色“停住了 · 原因”和「继续」（发 reopen），算进报错停住 */
const HaltCard: React.FC<{ p: SnapshotProject; snap: SnapshotResponse; desktop: boolean }> = ({ p, snap, desktop }) => {
  const nav = useNavigate();
  const op = useOutboxOp(`reopen:${p.key}`);
  const [more, setMore] = useState<boolean>(false);
  const isSteward: boolean = !!p.is_steward;
  const role: string = stewardName(snap);
  const base: string = isSteward ? stewardPath(p.key) : `/projects/${encodeURIComponent(p.key)}`;
  const cardTitle: string = isSteward ? leadName(p.title, true, snap) : p.title;
  const openLabel: string = isSteward ? `打开${role}` : '打开专项';
  const reopen = (): void => {
    void op.run({ op_id: newOpId(), kind: 'reopen', project_key: p.key, payload: {} });
  };
  return (
    <article className="nb-act tone-stopped">
      <div className="nb-acth">
        <Pill tone="stopped" />
        <span className="nb-meta">{hhmm(p.updated_at)} 停住</span>
      </div>
      <Link to={base} className="nb-actt"><RoleAvatar name={p.avatar} size={20} /><span className="nb-who">{cardTitle}</span></Link>
      <p className="nb-clamp2">原因：<TopicText text={p.status_reason || '护栏停住了'} />；点「继续」接着做</p>
      {!desktop ? (
        <div className="rc-acts rc-fold nb-btns">
          <span className="rc-btns">
            {op.phase === 'done' ? null : (
              <button type="button" className="btn sm pri rc-main" disabled={op.busy} onClick={reopen}>
                <Play /> 继续
              </button>
            )}
            <button type="button" className="btn sm rc-more" aria-haspopup="dialog" disabled={op.busy} onClick={() => setMore(true)}>
              更多<ChevronDown aria-hidden="true" />
            </button>
          </span>
          {more ? createPortal(
            <Sheet title="还能怎么处理" onClose={() => setMore(false)}>
              <div className="rc-sheet">
                {op.phase === 'done' ? null : <ProjectOps p={p} finishOnly toastDone />}
                <button type="button" className="btn rc-srow" onClick={() => { setMore(false); void nav(base); }}><span>{openLabel}</span></button>
              </div>
            </Sheet>,
            document.querySelector('.cv') ?? document.body,
          ) : null}
        </div>
      ) : (
        <div className="nb-btns">
          {op.phase === 'done' ? null : (
            <button type="button" className="btn sm pri" disabled={op.busy} onClick={reopen}>
              <Play /> 继续
            </button>
          )}
          {op.phase === 'done' ? null : <ProjectOps p={p} finishOnly toastDone />}
          <button type="button" className="btn sm" onClick={() => void nav(base)}><span>{openLabel}</span></button>
          <span className="nb-meta nb-proj">{isSteward ? role : '专项'}</span>
        </div>
      )}
      {op.line ? <div className={`nb-meta${op.phase === 'failed' || op.phase === 'unsent' ? ' a-errt' : ''}`}>{op.line}</div> : null}
    </article>
  );
};

/** 话题行 topic_row（在做，夜航 v2 的表格行）：状态点、T 号头像、标题和一行“现在”，右边预计、步骤格和步数；只有一条发丝线。
 * “现在”那行后面跟进度说明：在等一条命令跑完、这步比平均慢（slow_step、command，同飞书任务卡） */
const RunRow: React.FC<{ t: SnapshotTopic }> = React.memo(({ t }) => {
  const nav = useNavigate();
  const qc = useQueryClient();
  const now: number = useTick(30000);
  const r = t.running;
  const p = t.progress;
  const total: number = p?.plan_total ?? r?.plan_total ?? 0;
  const done: number = p?.plan_total ? (p.plan_done ?? 0) : (r?.plan_done ?? 0);
  // 只有子 Agent 在做（v37）：主模型这一轮已结束，写几个子 Agent 在做，不拿上一轮的阶段和结论
  const phase: string = onlySubagents(t)
    ? liveSubagentsText(liveSubagents(t))
    : p?.phase || r?.plan_doing || (t.latest_role !== 'owner' ? oneLineText(t.latest, 80) : '') || '在做';
  const note: string = progressNote(p, now).text;
  const eta: string = etaText(p?.eta_seconds);
  const wherePrefix: string = isPeerTopic(t.key) && t.workspace ? `${t.workspace} · ` : '';
  return (
    <div
      className="nb-trow tone-running"
      role="link"
      tabIndex={0}
      onClick={(e: React.MouseEvent<HTMLDivElement>) => {
        if (!isInteractiveClickTarget(e.target, e.currentTarget)) nav(topicPath(t));
      }}
      onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
        if (e.key === 'Enter' && !isInteractiveClickTarget(e.target, e.currentTarget)) nav(topicPath(t));
      }}
      onMouseEnter={() => prefetchTurns(qc, t.key)}
      onTouchStart={() => prefetchTurns(qc, t.key)}
    >
      <Dot tone="running" />
      <TopicBadge number={t.number} />
      <span className="nb-tt">
        <b>{t.title}</b>
        {/* 正在停（v58）时没有阶段就只写“正在停…”，不拼成“在做 · 正在停…” */}
        <small>{wherePrefix}<TopicText text={note ? (p?.stopping && !(p?.phase || r?.plan_doing) ? note : `${phase} · ${note}`) : phase} /></small>
      </span>
      <span className="nb-eta">{eta}</span>
      {total ? <StepCells done={done} total={total} /> : <span />}
      <span className="nb-frac">{total ? `${done}/${total}` : ''}</span>
    </div>
  );
});

/** 有结果没看：一行，右边「记为看过」 */
const ResultRow: React.FC<{ t: SnapshotTopic }> = React.memo(({ t }) => {
  const nav = useNavigate();
  const qc = useQueryClient();
  const [seen, setSeen] = useState<boolean>(false);
  const line: string = t.latest_role !== 'owner' ? oneLineText(t.latest, 90) : '';
  const wherePrefix: string = isPeerTopic(t.key) && t.workspace ? `${t.workspace} · ` : '';
  return (
    <div
      className="nb-row nb-res"
      role="link"
      tabIndex={0}
      onClick={(e: React.MouseEvent<HTMLDivElement>) => {
        if (!isInteractiveClickTarget(e.target, e.currentTarget)) nav(topicPath(t));
      }}
      onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
        if (e.key === 'Enter' && !isInteractiveClickTarget(e.target, e.currentTarget)) nav(topicPath(t));
      }}
      onMouseEnter={() => prefetchTurns(qc, t.key)}
      onTouchStart={() => prefetchTurns(qc, t.key)}
    >
      <div className="nb-rowh">
        <Pill tone="result" />
        <TopicBadge number={t.number} />
        <b className="nb-rowt">{t.title}</b>
        <span className="nb-rowl nb-inl">{wherePrefix}<TopicText text={line} /></span>
        {seen ? (
          <span className="nb-meta nb-right">已记为看过</span>
        ) : (
          <button
            type="button"
            className="btn sm nb-right"
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              setSeen(true);
              const seenAt: number = t.updated_at || 0;
              // 经 sendOp(qc) 立即 0ms 乐观更新快照并同步侧栏红点，失败时自动回滚并报错
              void sendOp({
                op_id: newOpId(),
                kind: 'seen',
                topic_key: t.key,
                payload: seenAt > 0 ? { seen_at: seenAt } : {},
              }, qc).then((r) => {
                if (r.phase === 'unsent' || r.phase === 'failed') {
                  setSeen(false);
                  toast.error(`没记上：${r.message || '请重试'}`);
                }
              });
            }}
          >
            记为看过
          </button>
        )}
      </div>
    </div>
  );
});

interface ProjectView {
  p: SnapshotProject;
  tones: ToneKey[];
  last: number;
}

/** 专项（右栏是索引）：名字和一行计数；护栏停住的写红色“停住了 · 原因”（「继续」在上面要你处理的卡上）。描述和进度条在专项页，不在这里重复 */
const ProjectCard: React.FC<{ x: ProjectView; all: readonly SnapshotProject[] }> = React.memo(({ x, all }) => {
  const { p } = x;
  const qc = useQueryClient();
  const parts: [ToneKey, number][] = (['waiting', 'stopped', 'stuck', 'result', 'running', 'done'] as ToneKey[]).map((k: ToneKey): [ToneKey, number] => [k, x.tones.filter((v: ToneKey) => v === k).length]);
  // 从侧栏拖来的话题放在这张卡上就收进这个专项（v38 project_join）
  const drop = useJoinDrop(p, all);
  return (
    <Link
      to={`/projects/${encodeURIComponent(p.key)}`}
      className={`nb-proj-card${drop.cls}`}
      onMouseEnter={() => prefetchProjectRoom(qc, p.key)}
      onTouchStart={() => prefetchProjectRoom(qc, p.key)}
      {...drop.props}
    >
      <b className="nb-clamp1" title={p.goal || p.title}>{p.title}</b>
      {isHalted(p) ? <span className="nb-pc tone-stopped nb-halt">{haltWords(p)}</span> : null}
      <span className="nb-meta">
        {p.counts.topics} 个话题
        {parts.filter(([, n]) => n > 0).map(([k, n]) => <span key={k} className={`nb-pc tone-${k}`}> · {n} {STATES[k].word}</span>)}
      </span>
      {drop.hint}
    </Link>
  );
});

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

/** 本周用量：近 7 天（含今天）的 token，下面一行任务、话题和缓存命中，底部每天一根柱子，停上去看那天的数；「明细」去用量页。
 *  Covey 推了按天的用量（v26）才这样画，旧 Covey 照原来的趋势线 */
const WeekUsage: React.FC<{ st: StatsResponse | undefined }> = ({ st }) => {
  const { data: u } = useUsage();
  if (u) {
    const span = spanOf(u, 7);
    const pct: number | null = cachePct(span);
    const today: string = u.days[u.days.length - 1]?.date ?? '';
    return (
      <section className="nb-panel nb-usage">
        <h3 className="nb-ph">本周用量<em>近 7 天</em><Link className="nb-more" to="/usage">明细 ›</Link></h3>
        <div className="nb-big">{fmtTok(span.tokens)} <small>token</small></div>
        <div className="nb-meta">{span.tasks} 个任务{span.exact ? ` · ${span.topics} 个话题` : ''}{pct === null ? '' : ` · 缓存命中 ${pct}%`}{span.cost_usd && span.cost_usd > 0 ? ` · ${costText(span.cost_usd, true, span.unpriced ?? 0)}` : ''}</div>
        <UsageBars
          days={shownDays(u, 7)}
          today={today}
          height={44}
          label={(d: UsageDay) => (d.date === today ? '今天' : weekWord(d.date))}
          asOf={hhmm(u.at)}
          name="近 7 天每天的 token，左右键看每一天"
        />
      </section>
    );
  }
  if (!st || st.week_tokens === undefined) return null;
  const days: string[] = Array.from({ length: 7 }, (_, i: number) => WEEKDAYS[new Date(Date.now() - (6 - i) * 86400000).getDay()]);
  return (
    <section className="nb-panel">
      <h3 className="nb-ph">本周用量<em>近 7 天</em></h3>
      <div className="nb-big">{fmtTok(st.week_tokens)} <small>token</small></div>
      <div className="nb-meta">{st.week_turns ?? 0} 个任务{typeof st.week_topics === 'number' ? ` · ${st.week_topics} 个话题` : ''}{typeof st.week_cache_pct === 'number' ? ` · 缓存命中 ${st.week_cache_pct}%` : ''}</div>
      {st.week_series ? <Spark series={st.week_series} color={BRAND} className="nb-spark" h={40} /> : null}
      <div className="nb-days">{days.map((d: string, i: number) => <span key={i}>{d}</span>)}</div>
    </section>
  );
};

const TIDY_KEY = 'tidy.op';
const TIDY_SHOW_MS = 30 * 60 * 1000;

/** 「整理」：发件箱写一条 tidy，按钮旁边原地显示 Covey 回的结果（说法同 opWords：等满一分钟没回音不算失败）。只在开了整理专项时出现 */
const TidyButton: React.FC = () => {
  const send = useSendOutbox();
  const [op, setOp] = useState<{ id: string; at: number } | null>(() => {
    try {
      const v = JSON.parse(pref(TIDY_KEY, 'null')) as { id: string; at: number } | null;
      return v && Date.now() - v.at < TIDY_SHOW_MS ? v : null;
    } catch {
      return null;
    }
  });
  const [err, setErr] = useState<string>('');
  const now: number = useTick(op ? 5000 : 0);
  const expired: boolean = !!op && now * 1000 - op.at > OP_WAIT_MS;
  const st = useQuery<OutboxStatus>({
    queryKey: ['outbox', op?.id],
    // 长轮询（T86 体检 S-4）：挂着等回执，到了立刻回来；超过 OP_WAIT_MS 停止空转
    queryFn: ({ signal }) => fetchOutboxStatus(op?.id ?? '', { waitMs: LONG_WAIT_MS, signal }),
    enabled: !!op && !send.isPending && !expired,
    refetchInterval: (q) => ((q.state.data && q.state.data.state !== 'new') || expired ? false : 500),
    retry: 2,
  });
  const go = (): void => {
    const id: string = newOpId();
    setErr('');
    send.mutate(
      { op_id: id, kind: 'tidy', payload: { scope: '' } },
      {
        onSuccess: () => {
          const v = { id, at: Date.now() };
          setPref(TIDY_KEY, JSON.stringify(v));
          setOp(v);
        },
        onError: (e: Error) => setErr(errorText(e)),
      },
    );
  };
  const s: OutboxStatus | undefined = st.data;
  const waiting: boolean = !!op && (!s || s.state === 'new');
  const late: boolean = waiting && !!op && now * 1000 - op.at > OP_WAIT_MS;
  const busy: boolean = send.isPending || (waiting && !late);
  let note: React.ReactNode = null;
  if (err) note = <span className="a-errt">{opWords('unsent', err)}</span>;
  else if (send.isPending) note = <span className="a-faint">{opWords('sending')}</span>;
  else if (waiting) note = <span className="a-faint">{opWords(late ? 'timeout' : 'waiting')}</span>;
  else if (s?.state === 'done') note = <span className="a-okt">{opWords('done', s.message || '已开始整理，结果发到私聊')}</span>;
  else if (s?.state === 'failed') note = <span className="a-errt">{opWords('failed', s.message)}</span>;
  return (
    <span className="a-tidy">
      {note}
      <button type="button" className="btn sm" onClick={go} disabled={busy} title="把现有专项和最近 7 天的话题重新看一遍，给出归进、新建、合并等建议">
        <Sparkles /> 整理
      </button>
    </span>
  );
};

/** 最近动态按话题合并：“T518 · 做完 5 轮 · 问过 2 次”。服务端没给 feed（旧版）时从 activity 凑 */
function mergedFeed(st: StatsResponse | undefined): FeedItem[] {
  if (!st) return [];
  if (st.feed) return st.feed;
  const m = new Map<string, FeedItem>();
  for (const a of st.activity as ActivityItem[]) {
    const f: FeedItem = m.get(a.topic_key) ?? { topic_key: a.topic_key, number: a.number, title: a.title, done: 0, failed: 0, asked: 0, at: 0 };
    if (a.kind === 'done') f.done += 1;
    if (a.kind === 'failed') f.failed += 1;
    if (a.kind === 'asked') f.asked += 1;
    f.at = Math.max(f.at, a.at);
    m.set(a.topic_key, f);
  }
  return [...m.values()].filter((f: FeedItem) => f.done || f.failed || f.asked).sort((a: FeedItem, b: FeedItem) => b.at - a.at);
}

const feedText = (f: FeedItem): string =>
  [f.done ? `做完 ${f.done} 轮` : '', f.failed ? `没做完 ${f.failed} 轮` : '', f.asked ? `问过 ${f.asked} 次` : ''].filter(Boolean).join(' · ');

/** 最后同步的时刻；超过 3 分钟后面跟一句灰字“N 分钟没同步”（docs/ui.md 第 7 节，不用橙色） */
const Updated: React.FC<{ at: string | null | undefined }> = ({ at }) => {
  const now: number = useTick(15000);
  const stale: string = staleWords(at, now * 1000);
  const t: string = at ? hhmm(Date.parse(at) / 1000) : '';
  return <p className={`nb-updated${stale && at ? ' stale' : ''}`}>{t ? `更新于 ${t}${stale ? ` · ${stale}` : ''}` : '还没同步'}</p>;
};

/** 结论带下面那条“要你做”：最急的那一件是谁、什么事 */
function firstAsk(a: Asks, qBy: Map<string, QuestionView>, snap: SnapshotResponse): string {
  const proj = (t: SnapshotTopic): SnapshotProject | undefined => snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
  const name = (t: SnapshotTopic, q?: QuestionView): string => (q?.steward ? stewardRole(q, snap) : t.kind === 'topic' ? tno(t) || t.title : whoName(t, proj(t), snap));
  if (a.waiting[0]) {
    const q = qBy.get(a.waiting[0].key);
    return `${name(a.waiting[0], q)}：${q?.questions[0]?.question ?? a.waiting[0].title}`;
  }
  if (a.stopped[0]) return `${name(a.stopped[0])}：${a.stopped[0].latest_failure ? splitTitle(a.stopped[0].latest_failure.title)[0] : '上一轮没做完'}`;
  if (a.projects[0]) return `${a.projects[0].is_steward ? leadName(a.projects[0].title, true, snap) : a.projects[0].title}：${haltWords(a.projects[0])}`;
  if (a.stuck[0]) return `${name(a.stuck[0])}：可能卡住了`;
  return '';
}

const Board: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const { data: st } = useStats();
  const tidyOn: boolean = !!useTidy().data;
  const now: number = useTick(30000);
  const projectIntents = useProjectPinIntents();

  const derived = useMemo(() => {
    if (!snap) return null;
    const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
    const qBy = new Map<string, QuestionView>(snap.questions.map((q: QuestionView) => [q.topic_key, q]));
    const running: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => toneOf(t) === 'running' && !qBy.has(t.key)).sort(byNumberDesc);
    const unseen: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => toneOf(t) === 'result').sort(byRecent);
    const taken: Set<string> = stewardTakenKeys(snap.questions);
    const topicsByProject = new Map<string, SnapshotTopic[]>();
    for (const t of topics) {
      if (!t.project_key) continue;
      let arr = topicsByProject.get(t.project_key);
      if (!arr) {
        arr = [];
        topicsByProject.set(t.project_key, arr);
      }
      arr.push(t);
    }
    const projectList: SnapshotProject[] = withProjectPinIntents(snap.projects.filter(ordinaryProject), projectIntents, Date.now());
    const views: ProjectView[] = projectList.filter((p) => !p.expired).map((p: SnapshotProject): ProjectView => {
      const own: SnapshotTopic[] = topicsByProject.get(p.key) ?? [];
      let last: number = p.updated_at;
      const tones: ToneKey[] = own.map((t: SnapshotTopic): ToneKey => {
        if (t.updated_at > last) last = t.updated_at;
        const tone = listTone(t);
        return taken.has(t.key) && tone === 'waiting' ? 'running' : tone;
      });
      return { p, tones, last };
    });
    const ended = (x: ProjectView): number => (!isPinnedProject(x.p) && ['做完', '收起', '已取消'].includes(x.p.status) ? 1 : 0);
    views.sort((x: ProjectView, y: ProjectView) => ended(x) - ended(y) || byProjectStart(x.p, y.p));
    const logoChars: number = topics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4);
    return { topics, qBy, running, unseen, views, logoChars };
  }, [snap, projectIntents]);

  const feed: FeedItem[] = useMemo(() => mergedFeed(st), [st]);
  const liveSyncedAt: string | null = useSyncedAt();

  if (!snap || !derived) return null;
  const { topics, qBy, running, unseen, views, logoChars } = derived;
  // 要你处理：和侧栏角标、手机标签栏同一个算法（projectData.ts asks，口径同 covey board_read）：管家、负责人的题也算，护栏停住的专项算停住了
  const a: Asks = asks(snap, now);
  // 数以 Covey 算好的为准（v34 snap.asks），没有时自己数；拆成「待拍板」与「报错停住」两栏
  const c = askNumbers(a, snap.asks);
  const act: number = askSum(c);
  const split = partitionBoardAsks(a, c);
  const effectiveSyncedAt: string | null = liveSyncedAt ?? snap.synced_at;
  // Covey 停推了（超过 3 分钟没同步）：右上和结论带都照实说，不再写“已同步”“都在掌握中”（T647 P1-C1）
  const stale: string = liveSyncedAt ? staleWords(liveSyncedAt, now * 1000) : staleWords(snap.synced_at, now * 1000);
  const syncedAt: number | null = effectiveSyncedAt ? Date.parse(effectiveSyncedAt) / 1000 : null;
  // 结论带：按 look 的 PRESSING 说最急的；等你、停住了时数字旁的点慢慢呼吸
  const breathe: ToneKey | null = c.waiting ? 'waiting' : c.stopped ? 'stopped' : null;
  const sub: string[] = [];
  let n: number | null = null;
  let words = '都在掌握中';
  if (act) {
    n = act;
    words = '件事要你处理';
  } else if (unseen.length) {
    n = unseen.length;
    words = '个结果没看';
  } else if (running.length) {
    n = running.length;
    words = '件在做';
  }
  if (running.length && words !== '件在做') sub.push(`${running.length} 件在做`);
  if (unseen.length && words !== '个结果没看') sub.push(`${unseen.length} 个结果没看`);
  if (!n) {
    if (stale) words = syncedAt ? `${hhmm(syncedAt)} 时没有事要你处理` : '还没同步';
    else sub.push('现在没有在等你的事');
  }
  if (!act && n) sub.unshift(stale ? '没有事等你' : '没有事等你，都在掌握中');
  // 停推的那句单独一行在最前（灰字），不和件数挤在一句里折行
  const staleLine: string = stale && syncedAt ? `Covey ${stale}，这里是 ${hhmm(syncedAt)} 的样子` : '';
  const firstLine: string = firstAsk(a, qBy, snap);
  const band = (
    <ConclusionBand
      label={<span className="nb-l1t">{stale && syncedAt ? `${hhmm(syncedAt)} 时` : '现在'}</span>}
      n={n}
      words={words}
      breathe={breathe}
      sub={staleLine ? <><span className="nb-stale">{staleLine}</span>{sub.length ? <><br />{sub.join('，')}</> : null}</> : sub.join('，')}
      counts={[['waiting', c.waiting], ['stopped', c.stopped], ...(c.stuck ? [['stuck', c.stuck] as [ToneKey, number]] : []), ['result', unseen.length], ['running', running.length]]}
    >
      {/* 只有 1 件时下面的卡就是它，结论带不再重复 */}
      {act > 1 && firstLine ? <TodoBar>{oneLineText(firstLine, 60)}</TodoBar> : null}
      <StateBar legend={false} parts={[['waiting', c.waiting], ['stopped', c.stopped], ['stuck', c.stuck], ['result', unseen.length], ['running', running.length]]} />
    </ConclusionBand>
  );
  const projects = views.length ? (
    <section className="nb-panel">
      <h3 className="nb-ph">专项<em>{views.length}</em>{tidyOn ? <TidyButton /> : null}</h3>
      <div className="nb-plist">{views.slice(0, 8).map((x: ProjectView) => <ProjectCard key={x.p.key} x={x} all={snap.projects} />)}</div>
    </section>
  ) : (
    <section className="nb-panel">
      <h3 className="nb-ph">专项{tidyOn ? <TidyButton /> : null}</h3>
      {/* 空状态照 docs/ui.md 第 7 节：说的是真的、下一步做什么；没开整理专项时不让你去点「整理」 */}
      <p className="nb-note">{tidyOn ? '还没有专项。点「整理」让 Covey 看看哪些话题该归成专项。' : '还没有专项。对管家说一件要做很久的事，它会开成专项。'}</p>
    </section>
  );
  const rail = (
    <>
      {projects}
      <WeekUsage st={st} />
      {feed.length ? (
        <section className="nb-panel">
          <h3 className="nb-ph">最近动态<em>同一话题合并</em></h3>
          <ul className="a-feed">
            {feed.slice(0, 8).map((f: FeedItem) => (
              <li key={f.topic_key}>
                <span className="a-tmc">{hhmm(f.at)}</span>
                <Link
                  to={`/topics/${encodeURIComponent(f.topic_key)}`}
                  title={f.title}
                  onMouseEnter={() => prefetchTurns(qc, f.topic_key)}
                  onTouchStart={() => prefetchTurns(qc, f.topic_key)}
                >
                  <span className="a-fl1">{f.number ? <TopicBadge number={f.number} /> : <b>话题</b>} {feedText(f)}</span>
                  <span className="a-ft2">{f.title}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
  return (
    <div className="a-board nb-board" style={{ '--tw': logoChars } as React.CSSProperties}>
      <div className="a-center">
        <Head title="看板" right={<span className={`nb-synced${stale ? ' stale' : ''}`}><SyncDot at={snap.synced_at} />{stale || (desktop ? '已同步' : '')}</span>} />
        <div className="a-scroll nb-scroll">
          {band}
          {split.hasDecide ? (
            <section className="nb-sec nb-sec-decide" aria-label="待拍板" data-testid="board-decide-section">
              <h2 className="nb-sh nb-sh-layer tone-decide">
                <span className="nb-sh-dot" aria-hidden="true" />
                <span>待拍板</span>
                <em data-testid="board-decide-cnt">{split.decideCount}</em>
                <span className="nb-sh-hint">等你确认或回答</span>
              </h2>
              <div className="nb-actgrid">
                {split.decide.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="waiting" q={qBy.get(t.key)} snap={snap} desktop={desktop} />)}
              </div>
            </section>
          ) : null}
          <TidyPanel />
          {split.hasError ? (
            <section className="nb-sec nb-sec-error" aria-label="报错停住" data-testid="board-stopped-section">
              <h2 className="nb-sh nb-sh-layer tone-error">
                <span className="nb-sh-dot" aria-hidden="true" />
                <span>报错停住</span>
                <em data-testid="board-error-cnt">{split.errorCount}</em>
                <span className="nb-sh-hint">停住了或可能卡住</span>
              </h2>
              <div className="nb-actgrid nb-actgrid-error">
                {split.errorStopped.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stopped" snap={snap} desktop={desktop} />)}
                {split.errorHalted.map((p: SnapshotProject) => <HaltCard key={p.key} p={p} snap={snap} desktop={desktop} />)}
                {split.errorStuck.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stuck" snap={snap} desktop={desktop} />)}
              </div>
            </section>
          ) : null}
          {running.length ? (
            <>
              <h2 className="nb-sh">{STATES.running.heading}<em><RollNum value={running.length} /></em></h2>
              <div className="nb-rows">{running.map((t: SnapshotTopic) => <RunRow key={t.key} t={t} />)}</div>
            </>
          ) : null}
          {unseen.length ? (
            <>
              <h2 className="nb-sh">{STATES.result.heading}<em>{unseen.length}</em></h2>
              <div className="nb-rows">{unseen.slice(0, 12).map((t: SnapshotTopic) => <ResultRow key={`${t.key}:${t.updated_at}`} t={t} />)}</div>
            </>
          ) : null}
          {/* v34：Covey 定时回看的话题、等你在飞书确认的代发草稿 */}
          <LaterPanel topics={topics} />
          {!desktop ? <div className="nb-mrail">{rail}</div> : null}
          {!topics.length ? (
            <div className="nb-empty">
              <b>还没有话题</b>
              <span>在飞书里给 Covey 发一句要做的事，开出话题后这里就会列出来。</span>
            </div>
          ) : null}
          <Updated at={snap.synced_at} />
        </div>
      </div>
      {desktop ? <aside className="nb-rail">{rail}</aside> : null}
    </div>
  );
};
export default Board;
