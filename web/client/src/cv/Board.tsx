import React, { Suspense, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { usePaneNavigate } from './PaneContext';
import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, Play, Plus, Search, Settings } from 'lucide-react';
import { StatusBadge, type Status } from '@/components/ui/badge';
import { Fold } from '@/components/ui/motion';
import type { QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic, StatsResponse } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { hoverPrefetch, newOpId, useLedger, useSettings, useSnapshot, useSnapshotLive, useStats, useTidy, useTurns } from '@client/src/hooks/use-workbench';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { intentButton } from '@client/src/lib/navIntent';
import { oneLineText, shortWhen, staleWords, waitText } from './format';
import { cleanLabel, isRec, quickAnswerable } from './Question';
import { Head, SyncDot } from './Shell';
import { ConclusionBand, Dot, RollNum, StateBar, StepCells, TodoBar, useTick } from './ui';
import { type ToneKey } from './lib';
import { STATES } from './look.gen';
import { FALLBACK_FAILURE, liveEtaDisplay, mobileRunMeta, progressNote, splitTitle } from './topicText';
import { askCounts, asks, askSum, BOARD_SWITCH_GATE_MS, boardLayoutSignature, groupShare, haltWords, projectResultTopic, type Asks } from './projectData';
import {
  isLeadTopic,
  isRunningTurn,
  openQuestionKeys,
  openQuestionMap,
  partitionResultTopics,
  selectRunningTopics,
  selectTopicDelivery,
  selectTopicView,
  selectUnreadResults,
  sliceBoardResults,
  type SelectedDeliveryView,
} from './topicSelectors';
import { byMember, groupTag, isLeftGroup, starterWords, topicAllows } from './groups';
import { EndButton, RecoverActions, useBoardOn } from './RecoverBits';
import { BoardStuckActions } from './StuckBanner';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { sendQuiet, useOutboxOp, useSendOutbox } from './sendOp';
import { OwnerSendBoardPanel } from './OwnerSendCard';
import { AutonomyCapsule } from './AutonomyCapsule';
import { questionAutoAdvance } from './autonomy';
import { TidyPanel } from './Tidy';
import { ProjectOps, reopenProject } from './ProjectOps';
import { BoardRail } from './BoardRail';
import { BoardLedgerDrawer, BoardLedgerMobileBlock, BoardLedgerTrigger } from './BoardLedger.tsx';
import { deriveBoardLedgerView } from './boardLedger';
import { holdStill, useFlip } from './flip';
import { computeMobileBoardCounts } from './mobileLobby';
import { pendingWords, usePending, useUpgradeMark } from './shellNav';
import { topicPath } from './topicsList';
import './m/board-settings.css';
import './autonomy.css';

const LazyProcessStream = React.lazy(() => import('./Waterfall').then((m) => ({ default: m.ProcessStream })));

/** 看板 300 ms 切换门闸：首帧即出；运行中若分组结构抖动，在门闸窗口内吸收瞬态翻转，满 300 ms 稳定后一次性落定 */
function useBoardSwitchGate<T>(value: T, sig: string, gateMs: number = BOARD_SWITCH_GATE_MS): T {
  const [shown, setShown] = useState<{ sig: string; value: T }>(() => ({ sig, value }));
  const timer = useRef<number | null>(null);
  const shownSigRef = useRef<string>(shown.sig);
  shownSigRef.current = shown.sig;
  useEffect(() => {
    if (sig === shownSigRef.current) {
      if (timer.current !== null) {
        window.clearTimeout(timer.current);
        timer.current = null;
      }
      setShown((prev) => (prev.value === value ? prev : { sig, value }));
      return undefined;
    }
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      timer.current = null;
      setShown({ sig, value });
    }, gateMs);
    return () => {
      if (timer.current !== null) {
        window.clearTimeout(timer.current);
        timer.current = null;
      }
    };
  }, [sig, value, gateMs]);
  return shown.sig === sig ? value : shown.value;
}

const tno = (t: SnapshotTopic): string => (t.number ? `T${t.number}` : '');
const toneToStatus = (tone: ToneKey): Status => (
  tone === 'waiting' ? 'waiting'
    : tone === 'stopped' || tone === 'stuck' ? 'failed'
      : tone === 'result' || tone === 'done' ? 'done'
        : tone === 'running' || tone === 'queued' ? 'running'
          : 'idle'
);
/** 卡上写谁：话题是 T 号头像加标题，负责人是专项头像加“专项名 · 负责人”，管家是管家头像（和侧栏、大厅一套） */
const whoName = (t: SnapshotTopic, p: SnapshotProject | undefined): string =>
  t.kind === 'butler' ? '管家' : isLeadTopic(t) ? `${p?.title ?? '专项'} · 负责人` : t.title;
const Who: React.FC<{ t: SnapshotTopic; p: SnapshotProject | undefined }> = ({ t, p }) => (
  <>
    {t.kind === 'butler' ? <RoleAvatar name="butler" size={22} /> : isLeadTopic(t) ? <RoleAvatar name={p?.avatar} size={22} /> : <TopicBadge number={t.number} />}
    <span className="nb-who">{whoName(t, p)}</span>
    <GroupTag t={t} />
  </>
);

/** v61：群里的话题标题后面的小标签“# 群名”（同事开的再写是谁，退群标明已退群） */
const GroupTag: React.FC<{ t: SnapshotTopic }> = ({ t }) =>
  t.chat ? <span className="g-tag">{[groupTag(t), byMember(t) ? starterWords(t) : '', isLeftGroup(t) ? '已退群' : ''].filter(Boolean).join(' · ')}</span> : null;

/** 交付阶段短标签：已生效用绿、排队在途用蓝、外仓待部署用灰、自动上线停住用红；非本机实测加虚线边并在提示说明 */
const DeliveryPhaseTag: React.FC<{ dv: SelectedDeliveryView }> = ({ dv }) => {
  if (!dv.phase) return null;
  return (
    <span
      className={`nb-dlv-tag short tone-${dv.phaseTone}${dv.held ? ' is-held' : ''}${dv.measured === false ? ' is-unmeasured' : ''}`}
      title={dv.tip || undefined}
      aria-label={dv.tip || dv.phase}
      data-testid="delivery-phase-tag"
      data-tone={dv.phaseTone}
      data-held={dv.held ? '1' : undefined}
      data-measured={dv.measured === false ? '0' : undefined}
    >
      {dv.phase}
    </span>
  );
};

/** 话题、管家、负责人的“要你处理”卡：等你、停住了、可能卡住。一张卡最多一个主按钮。
 * 等你：管家的题只能在飞书里答（Covey 不收网页替管家答），负责人的题在它的话题页答；停住了：按钮照 v33 的 failure 画，点了发 recover */
const ActCard: React.FC<{ t: SnapshotTopic; tone: ToneKey; snap: SnapshotResponse; q?: QuestionView }> = ({ t, tone, snap, q }) => {
  const nav = usePaneNavigate();
  const qc = useQueryClient();
  const desktop: boolean = useIsDesktop();
  // 手机上快速答题先选后交：点选项只是选中，选中后卡底出来「提交所选」，点它才发出去（单手上下滑看板时误碰一下不会直接替你答了）
  const [picked, setPicked] = useState<string | null>(null);
  const [heldToken, setHeldToken] = useState<string>('');
  const now: number = useTick(30000);
  // 看板上的快速答题（T765 F2）：点了就锁，写“已发出，等 Covey 处理…”，到回执才放开；办好了按钮一直锁着，等快照里这张卡消失
  const quickOp = useOutboxOp();
  const holdMut = useSendOutbox();
  const board: boolean = useBoardOn();
  const feishu: string = useSettings().data?.data?.feishu ?? '';
  const p: SnapshotProject | undefined = snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
  const item = q?.questions[0];
  const butler: boolean = t.kind === 'butler';
  const canAnswer: boolean = topicAllows(t, 'answer');
  const canRecover: boolean = topicAllows(t, 'recover');
  const canSwitch: boolean = t.kind === 'topic' && topicAllows(t, 'switch');
  const quick: boolean = tone === 'waiting' && !butler && canAnswer && !!q && quickAnswerable(q) && (item?.options.length ?? 0) <= 3;
  const f = t.latest_failure;
  const actDelivery: SelectedDeliveryView = selectTopicDelivery(t, { tone });
  const since: string = waitText(Math.max(60, now - t.updated_at));
  let line: React.ReactNode;
  let meta: string;
  if (tone === 'waiting') {
    line = <>要你定：{item ? item.question : oneLineText(t.latest, 120) || '在等你的回复'}</>;
    meta = `等了 ${since}`;
  } else if (tone === 'stopped') {
    const [head, rest] = f ? splitTitle(f.title) : ['上一轮没做完', ''];
    const showRelogin: boolean = Boolean(rest && rest.includes('重新登录'));
    line = <>原因：{head}{showRelogin ? `；${rest}` : ''}</>;
    meta = `${shortWhen(t.updated_at, now)} 停住`;
  } else {
    // 可能卡住：多久没动静从最后动静算（阈值是 Covey 的设置，不写死）
    const note = progressNote(t.progress, now);
    const quiet: string = note.text || `${waitText(Math.max(60, now - (t.progress?.last_activity_at ?? t.updated_at)))}没有新动静`;
    line = <>{t.progress?.last_activity ? `${t.progress.last_activity}，` : ''}{quiet}</>;
    meta = t.progress?.plan_total ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total} 步` : '';
  }
  // 负责人的题在它的话题页答（专项页的负责人对话里没有问题面板）；管家的在大厅看、去飞书答
  const where: string = butler ? '/butler' : topicPath(t);
  const open = (): void => { void nav(where); };
  // 终结 / 不管了：Covey 认 end 时用「终结」（停止任务+清重试+撤板），否则退回「不管了」（dismiss）
  const dismissBtn: React.ReactNode = board && t.kind === 'topic' ? <EndButton topicKey={t.key} /> : null;
  const quickLocked: boolean = quickOp.busy || quickOp.phase === 'done' || quickOp.phase === 'timeout';
  const answer = (label: string): void => {
    if (!q || !item) return;
    holdStill(450);
    void quickOp.run({ op_id: newOpId(), kind: 'answer', topic_key: t.key, payload: { token: q.token, answers: { [item.id]: label }, note: '' } });
  };
  const said: React.ReactNode = quickOp.line ? <span className={`rc-said${quickOp.phase === 'failed' || quickOp.phase === 'unsent' ? ' bad' : ''}`} role={quickOp.phase === 'failed' || quickOp.phase === 'unsent' ? 'alert' : 'status'} title={quickOp.title || undefined}>{quickOp.line}</span> : null;
  const heldHere: boolean = !!q && heldToken === q.token;
  const auto = tone === 'waiting' && q ? questionAutoAdvance(q, now, heldHere) : null;
  const autoStrip: React.ReactNode = auto && q ? (
    <div
      className={`nb-auto-row${auto.kind === 'paused' ? '' : ` is-${auto.mode}`}`}
      data-testid="board-question-auto-bar"
      data-mode={auto.mode}
    >
      <span className={`q-auto-tag short${auto.kind === 'paused' ? '' : ` is-${auto.mode}`}`}>
        {auto.kind === 'paused' ? '已暂停' : auto.modeLabel}
      </span>
      <span className="nb-auto-txt">{auto.boardText}</span>
      {auto.kind === 'countdown' && q.auto_advance_holdable && !heldHere && !butler && canAnswer ? (
        <button
          type="button"
          className="btn sm nb-auto-hold"
          data-testid="board-hold-auto"
          disabled={quickLocked || holdMut.isPending}
          onClick={() => {
            setHeldToken(q.token);
            holdMut.mutate(
              { op_id: newOpId(), kind: 'answer', topic_key: t.key, payload: { token: q.token, hold_auto: true } },
              { onError: () => setHeldToken('') },
            );
          }}
        >
          先等我
        </button>
      ) : null}
    </div>
  ) : null;
  if (!desktop) {
    // 手机暖石无框扁平条目：清晰展示专项与 12 色无框 T 号、推荐项/操作与「看上下文 ›」直达
    const pickedOpt = item?.options.find((o) => o.label === picked);
    const recOpt = quick && q && item ? item.options.find(isRec) : undefined;
    const headProj: string = p && t.kind === 'topic' ? p.title : t.kind === 'butler' ? '管家' : '';
    return (
      <article className={`nb-act nb-mact tone-${tone}`} data-testid={`board-mobile-act-${tone}`}>
        <div className="nb-acth">
          <span className={`m-st-word short tone-${tone}`}>{STATES[tone].word}</span>
          {t.kind === 'topic' && t.number ? <TopicBadge number={t.number} /> : null}
          {headProj ? <span className="nb-mproj">{headProj}</span> : null}
          <DeliveryPhaseTag dv={actDelivery} />
          <span className="nb-meta short">{meta}</span>
        </div>
        <div className="nb-actt">
          <span className="nb-mtitle">{whoName(t, p)}</span>
          <GroupTag t={t} />
        </div>
        <p className="nb-clamp2">{line}</p>
        {autoStrip}
        {quick && q && item ? (
          <>
            <div className="nb-mopts" role="radiogroup" aria-label="选一个">
              {item.options.map((o) => (
                <button type="button" key={o.label} role="radio" aria-checked={picked === o.label} className={`nb-mopt${picked === o.label ? ' on' : ''}`} disabled={quickLocked} onClick={() => setPicked(o.label)}>
                  <span className="nb-mol">{cleanLabel(o)}</span>
                  {isRec(o) ? <em className="nb-rec short">推荐</em> : null}
                </button>
              ))}
            </div>
            <div className="nb-btns nb-macts">
              {pickedOpt ? (
                <button type="button" className="btn pri nb-msub" disabled={quickLocked} onClick={() => answer(pickedOpt.label)}>
                  提交所选：{cleanLabel(pickedOpt)}
                </button>
              ) : recOpt ? (
                <button
                  type="button"
                  className="btn pri nb-mmain"
                  data-testid="board-rec-confirm"
                  disabled={quickLocked}
                  onClick={() => answer(recOpt.label)}
                >
                  按推荐确认
                </button>
              ) : null}
              <Link to={where} className="nb-ctx-link" data-testid="board-ask-context">
                看上下文 ›
              </Link>
            </div>
            {said}
          </>
        ) : tone === 'stopped' && canRecover ? (
          <RecoverActions
            className="nb-btns"
            fold
            failure={f ?? FALLBACK_FAILURE}
            topicKey={t.key}
            jobId={t.latest_job_id}
            canSwitch={canSwitch}
            isButler={butler}
            noJob={open}
            onSwitch={() => { void nav(`${topicPath(t)}?switch=1`); }}
            extra={<>{dismissBtn}<Link to={where} className="nb-ctx-link" data-testid="board-ask-context">看上下文 ›</Link></>}
          />
        ) : tone === 'stopped' ? (
          <div className="nb-btns">
            {dismissBtn}
            <Link to={where} className="nb-ctx-link" data-testid="board-ask-context">看上下文 ›</Link>
          </div>
        ) : tone === 'waiting' ? (
          <div className="nb-btns nb-macts">
            {butler ? (
              feishu ? <a className="btn pri nb-mmain" href={feishu} target="_blank" rel="noopener noreferrer">去飞书回答</a> : null
            ) : canAnswer ? (
              <button type="button" className="btn pri nb-mmain" {...intentButton(where, open)}>去回答</button>
            ) : null}
            <Link to={where} className="nb-ctx-link" data-testid="board-ask-context">
              看上下文 ›
            </Link>
          </div>
        ) : tone === 'stuck' ? (
          <BoardStuckActions topic={t} mobile openHref={where} onOpen={open} />
        ) : (
          <div className="nb-btns nb-macts">
            <button type="button" className="btn pri nb-mmain" {...intentButton(where, open)}>打开查看</button>
            <Link to={where} className="nb-ctx-link" data-testid="board-ask-context">
              看上下文 ›
            </Link>
          </div>
        )}
      </article>
    );
  }
  const recOpt = quick && q && item ? item.options.find(isRec) : undefined;
  return (
    <article className={`nb-act tone-${tone}`} {...hoverPrefetch(qc, t.key)}>
      <div className="nb-acth">
        <StatusBadge status={toneToStatus(tone)} label={STATES[tone].word} />
        <span className={`nb-act-state tone-${tone}`}>{STATES[tone].word}</span>
        <DeliveryPhaseTag dv={actDelivery} />
        <span className="nb-meta">{meta}</span>
        {tone === 'waiting' ? (
          <Link to={where} className="nb-ctx-link" data-testid="board-ask-context">
            看上下文 ›
          </Link>
        ) : null}
      </div>
      <Link to={where} className="nb-actt" title={t.kind === 'topic' && t.number ? `${tno(t)} ${t.title}` : undefined}><Who t={t} p={p} /></Link>
      <p className="nb-clamp2">{line}</p>
      {autoStrip}
      {quick && q && item ? (
        <div className="nb-opts">
          {recOpt ? (
            <button
              type="button"
              className="btn sm pri"
              data-testid="board-rec-confirm"
              disabled={quickLocked}
              onClick={() => answer(recOpt.label)}
            >
              按推荐确认：{cleanLabel(recOpt)}
            </button>
          ) : null}
          {item.options
            .filter((o) => !recOpt || o.label !== recOpt.label)
            .map((o) => (
              <button type="button" key={o.label} className="btn sm" disabled={quickLocked} onClick={() => answer(o.label)}>
                {cleanLabel(o)}
              </button>
            ))}
          {said}
        </div>
      ) : null}
      {tone === 'stopped' && canRecover ? (
        <RecoverActions
          className="nb-btns"
          failure={f ?? FALLBACK_FAILURE}
          topicKey={t.key}
          jobId={t.latest_job_id}
          canSwitch={canSwitch}
          isButler={butler}
          noJob={open}
          // 换个模型：进话题页，输入框下沿的换配置面板直接展开（?switch=1）
          onSwitch={() => { void nav(`${topicPath(t)}?switch=1`); }}
          extra={<>{dismissBtn}<button type="button" className="btn sm" {...intentButton(where, open)}>打开话题</button></>}
        />
      ) : (
        <div className="nb-btns">
          {tone === 'stopped' ? (
            <>
              {dismissBtn}
              <button type="button" className="btn sm" {...intentButton(where, open)}>打开查看</button>
            </>
          ) : tone === 'waiting' ? (
            butler ? (
              <>
                {feishu ? <a className="btn sm pri" href={feishu} target="_blank" rel="noopener noreferrer">去飞书回答</a> : null}
                <button type="button" className={`btn sm${feishu ? '' : ' pri'}`} {...intentButton(where, open)}>打开大厅</button>
              </>
            ) : canAnswer ? (
              <>
                {quick ? null : <button type="button" className="btn sm pri" {...intentButton(where, open)}>去回答</button>}
              </>
            ) : (
              <button type="button" className="btn sm" {...intentButton(where, open)}>打开查看</button>
            )
          ) : tone === 'stuck' ? (
            <BoardStuckActions topic={t} openHref={where} onOpen={open} intentProps={intentButton(where, open) as unknown as Record<string, unknown>} />
          ) : (
            <button type="button" className="btn sm pri" {...intentButton(where, open)}>打开话题</button>
          )}
          {p && t.kind === 'topic' ? (
            <Link to={`/projects/${encodeURIComponent(p.key)}`} className="nb-meta nb-proj nb-proj-link" title={`和「${p.title}」负责人对话`}>{p.title}</Link>
          ) : (
            <span className="nb-meta nb-proj" />
          )}
        </div>
      )}
    </article>
  );
};

/** 护栏停住的专项（T647 P0-3，docs/ui.md 2.2）：红色“停住了 · 原因”和「继续」（发 reopen，同飞书停住卡的继续），算进要你处理 */
const HaltCard: React.FC<{ p: SnapshotProject }> = ({ p }) => {
  const nav = usePaneNavigate();
  const op = useOutboxOp();
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  return (
    <article className="nb-act tone-stopped">
      <div className="nb-acth">
        <StatusBadge status="failed" label="停住了" />
        <span className="nb-act-state tone-stopped">停住了</span>
        <span className="nb-meta">{shortWhen(p.updated_at)} 停住</span>
      </div>
      <Link to={base} className="nb-actt"><RoleAvatar name={p.avatar} size={22} /><span className="nb-who">{p.title}</span></Link>
      <p className="nb-clamp2">原因：{p.status_reason || '已自动暂停'}</p>
      <div className="nb-btns">
        {op.phase === 'done' ? null : (
          <button type="button" className="btn sm pri" disabled={op.busy} onClick={() => void reopenProject(op, p.key)}>
            <Play /> 继续
          </button>
        )}
        {op.phase === 'done' ? null : <ProjectOps p={p} finishOnly toastDone />}
        <button type="button" className="btn sm" onClick={() => void nav(base)}>和负责人说</button>
        <span className="nb-meta nb-proj">专项</span>
      </div>
      {op.line ? <div className={`nb-meta${op.phase === 'failed' || op.phase === 'unsent' ? ' a-errt' : ''}`}>{op.line}</div> : null}
    </article>
  );
};

/** 看板原地展开的负责人实时过程面板：首次点开后常驻挂载，收起仅切换 hidden，不重建 DOM */
const BoardLeadLivePanel: React.FC<{ topic: SnapshotTopic; open: boolean }> = ({ topic, open }) => {
  const { data } = useTurns(topic.key);
  const live: boolean = useSnapshotLive();
  const runningTurn = useMemo(
    () => [...(data?.turns ?? [])].reverse().find(isRunningTurn),
    [data?.turns],
  );
  const leadEta = liveEtaDisplay(topic.progress, { live, running: true, stopping: Boolean(runningTurn?.stopping) });
  return (
    <Fold open={open} className="nb-lead-live-fold">
      <div
        className="nb-lead-live"
        data-open={open ? '1' : '0'}
        data-testid="board-lead-live-panel"
        data-topic-key={topic.key}
        onClick={(e: React.MouseEvent) => e.stopPropagation()}
      >
        <Suspense fallback={<div className="wf-wait" aria-busy="true">正在载入实时过程…</div>}>
          <LazyProcessStream
            topicKey={topic.key}
            jobId={runningTurn?.job_id ?? topic.latest_job_id}
            steps={runningTurn?.steps}
            totalSteps={runningTurn?.total_steps}
            progressNotes={runningTurn?.progress_notes}
            liveBody={runningTurn?.body}
            live
            brief
            startedAt={runningTurn?.started_at ?? topic.running?.started_at}
            elapsed={runningTurn?.seconds ?? null}
            liveEta={leadEta.label || undefined}
            liveEtaTip={leadEta.tip || undefined}
            collapsible={false}
          />
        </Suspense>
      </div>
    </Fold>
  );
};

/** 话题行 topic_row（在做，含排队与在跑、排队或等你的专项负责人）：状态点、头像、标题和一行“现在”，右边预计、步骤格和步数 */
const RunRow: React.FC<{ t: SnapshotTopic; p?: SnapshotProject; qKeys: ReadonlySet<string> }> = ({ t, p, qKeys }) => {
  const nav = usePaneNavigate();
  const qc = useQueryClient();
  const desktop: boolean = useIsDesktop();
  const now: number = useTick(30000);
  const live: boolean = useSnapshotLive();
  const [procOpen, setProcOpen] = useState<boolean>(false);
  const [everOpen, setEverOpen] = useState<boolean>(false);
  const v = selectTopicView(t, { qKeys, live });
  const r = t.running;
  const prog = t.progress;
  const total: number = prog?.plan_total ?? r?.plan_total ?? 0;
  const done: number = prog?.plan_total ? (prog.plan_done ?? 0) : (r?.plan_done ?? 0);
  // 等你的负责人也排在在做里（专项照样在推进），这一行照实写“等你”
  const phase: string = v.waiting ? STATES.waiting.word : prog?.phase || r?.plan_doing || (v.queued ? STATES.queued.word : STATES.running.word);
  // 本地缓存里的“多久没有动静，可能卡住了”是按上次关页时的数据对比当前时钟算出来的，线上快照到达前不提示卡住
  const pn = progressNote(prog, now);
  const note: string = live || !pn.stuck ? pn.text : '';
  const runEta = liveEtaDisplay(prog, { live, running: !v.waiting && !v.queued });
  const eta: string = runEta.short;
  const isLead: boolean = isLeadTopic(t);
  const where: string = topicPath(t);
  // 正在停（v58）时没有阶段就只写“正在停…”，不拼成“在做 · 正在停…”
  const step: string = v.waiting || !note ? phase : prog?.stopping && !(prog?.phase || r?.plan_doing) ? note : `${phase} · ${note}`;
  const toggleLeadProc = (e: React.MouseEvent): void => {
    e.stopPropagation();
    setEverOpen(true);
    setProcOpen((cur: boolean) => !cur);
  };
  if (!desktop) {
    // 手机两行：第一行状态点、T 号和完整标题（最多两行）；第二行这一步在做什么，右边几步里第几步和剩余预估或已跑时长。
    // 步骤格和预计时长不挤在标题那一行，430 宽的屏上标题也不被截。
    // 不带电脑上那行的 nb-trow：它是横排网格，align-items:center 会把这里竖排的两行整块居中、长的第二行顶出屏幕
    const took: string = r?.started_at ? waitText(Math.max(60, now - r.started_at)) : '';
    const rightText: string = mobileRunMeta({ done, total, etaShort: runEta.short, took });
    return (
      <div
        className="nb-mrun tone-running"
        role="link"
        tabIndex={0}
        onClick={() => nav(where)}
        onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') nav(where); }}
      >
        <span className="nb-mr1">
          <Dot tone={v.queued ? 'queued' : 'running'} />
          {isLead ? <RoleAvatar name={p?.avatar} size={22} /> : t.number ? <TopicBadge number={t.number} /> : null}
          <b className="nb-mrt">{isLead ? whoName(t, p) : t.title}<GroupTag t={t} /></b>
        </span>
        <span className="nb-mr2">
          <span className="nb-mrs">{step}</span>
          {rightText ? (
            <span
              className="nb-mrp"
              title={runEta.short ? runEta.tip : undefined}
              data-testid={runEta.short ? 'board-mobile-eta' : undefined}
            >
              {rightText}
            </span>
          ) : null}
        </span>
        {isLead ? (
          <>
            <button
              type="button"
              className="nb-lead-toggle"
              aria-expanded={procOpen}
              data-testid="board-lead-process-toggle"
              onClick={toggleLeadProc}
            >
              {procOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              <span>{procOpen ? '收起实时过程' : '展开实时过程'}</span>
            </button>
            {everOpen ? <BoardLeadLivePanel topic={t} open={procOpen} /> : null}
          </>
        ) : null}
      </div>
    );
  }
  return (
    <div className={`nb-run-wrap${isLead ? ' is-lead' : ''}`}>
      <div
        className="nb-trow tone-running"
        role="link"
        tabIndex={0}
        onClick={() => nav(where)}
        onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') nav(where); }}
        {...(isLead ? {} : hoverPrefetch(qc, t.key))}
      >
        <StatusBadge status={v.queued ? 'idle' : 'running'} label={v.queued ? '排队' : '在做'} />
        {isLead ? <RoleAvatar name={p?.avatar} size={22} /> : <TopicBadge number={t.number} />}
        <span className="nb-tt">
          <b>{isLead ? whoName(t, p) : t.title}<GroupTag t={t} /></b>
          <small>{step}</small>
        </span>
        <span className="nb-eta" title={runEta.tip || undefined}>{eta}</span>
        {total ? <StepCells done={done} total={total} /> : <span />}
        <span className="nb-frac">{total ? `${done}/${total}` : ''}</span>
        {isLead ? (
          <button
            type="button"
            className="nb-lead-toggle"
            aria-expanded={procOpen}
            data-testid="board-lead-process-toggle"
            onClick={toggleLeadProc}
          >
            {procOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            <span>{procOpen ? '收起过程' : '实时过程'}</span>
          </button>
        ) : null}
      </div>
      {isLead && everOpen ? <BoardLeadLivePanel topic={t} open={procOpen} /> : null}
    </div>
  );
};

/** 有结果没看：一行，右边「记为看过」。点了先乐观记为看过（sendOp.sendQuiet），这一行跟着从“有结果没看”里拿掉，Covey 没办成再回来。
 *  专项合并成负责人这一条：写专项名和做完的是哪个话题，点开进专项页（进去就记为看过），「记为看过」记的是整个专项 */
const ResultRow: React.FC<{ t: SnapshotTopic; snap: SnapshotResponse; delivery: SelectedDeliveryView }> = ({ t, snap, delivery }) => {
  const nav = usePaneNavigate();
  const qc = useQueryClient();
  const desktop: boolean = useIsDesktop();
  const [seen, setSeen] = useState<boolean>(false);
  const project: SnapshotProject | undefined = isLeadTopic(t) && t.project_key
    ? snap.projects.find((p: SnapshotProject) => p.key === t.project_key)
    : undefined;
  const done: SnapshotTopic | undefined = project ? projectResultTopic(snap, project) : undefined;
  const title: string = project ? project.title : t.title;
  const line: string = project
    ? (done ? `${done.number ? `T${done.number} ` : ''}${done.title}` : '专项里有话题做完了')
    : t.latest_role !== 'owner' ? oneLineText(t.latest, 90) : '';
  // 专项这一条用专项头像，不用 T 号徽标：T 号属于做完的那个话题，写在后面
  const badge: React.ReactNode = project ? <RoleAvatar name={project.avatar} size={22} /> : <TopicBadge number={t.number} />;
  if (!desktop) {
    return (
      <div
        className={`nb-row nb-res nb-mres${delivery.held ? ' is-held' : ''}`}
        role="link"
        tabIndex={0}
        onClick={() => nav(topicPath(t))}
        onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') nav(topicPath(t)); }}
      >
        <div className="nb-mres-head">
          <div className="nb-mres-top">
            {project || t.number ? badge : null}
            <b className="nb-rowt">{title}</b>
            <GroupTag t={t} />
          </div>
          {seen ? (
            <span className="nb-meta nb-right short">已看过</span>
          ) : (
            <button
              type="button"
              className="btn sm nb-right nb-mseen-btn"
              data-testid="board-mark-seen"
              onClick={(e: React.MouseEvent) => { e.stopPropagation(); holdStill(450); setSeen(true); sendQuiet(qc, { op_id: newOpId(), kind: 'seen', topic_key: t.key, payload: {} }); }}
            >
              记为看过
            </button>
          )}
        </div>
        {delivery.phase || line ? (
          <div className="nb-mres-meta">
            <DeliveryPhaseTag dv={delivery} />
            {line ? <div className="nb-mres-sub">{line}</div> : null}
          </div>
        ) : null}
      </div>
    );
  }
  return (
    <div
      className={`nb-row nb-res${delivery.held ? ' is-held' : ''}`}
      role="link"
      tabIndex={0}
      onClick={() => nav(topicPath(t))}
      onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') nav(topicPath(t)); }}
    >
      <div className="nb-rowh">
        <StatusBadge status="done" label={delivery.phase || '有结果'} />
        {badge}
        <b className="nb-rowt">{title}</b>
        <GroupTag t={t} />
        <DeliveryPhaseTag dv={delivery} />
        <span className="nb-rowl nb-inl">{line}</span>
        {seen ? (
          <span className="nb-meta nb-right">已记为看过</span>
        ) : (
          <button
            type="button"
            className="btn sm nb-right"
            data-testid="board-mark-seen"
            onClick={(e: React.MouseEvent) => { e.stopPropagation(); holdStill(450); setSeen(true); sendQuiet(qc, { op_id: newOpId(), kind: 'seen', topic_key: t.key, payload: {} }); }}
          >
            记为看过
          </button>
        )}
      </div>
    </div>
  );
};

/** 线上快照到达前替代同步时刻显示：避免拿上次关页时的旧缓存算“几小时没同步” */
const SYNCING = '正在同步最新状态…';
/** 有结果没看最多列几条，多出来的写明还有几条、去话题页的「有结果」看全 */
const UNREAD_SHOWN = 12;

/** 最后同步的时刻；仅保活页可见时订阅同步时刻与时钟，藏在保活池里完全停订 */
const UpdatedLive: React.FC<{ live: boolean; quiet: boolean }> = ({ live, quiet }) => {
  const at: string | null = useSyncedAt();
  const now: number = useTick(15000);
  if (!live) return quiet ? null : <p className="nb-updated" role="status">{SYNCING}</p>;
  const stale: string = staleWords(at, now * 1000);
  const t: string = at ? shortWhen(Date.parse(at) / 1000, now) : '';
  return <p className={`nb-updated${stale && at ? ' stale' : ''}`}>{t ? `更新于 ${t}${stale ? ` · ${stale}` : ''}` : '还没同步'}</p>;
};

const BoardUpdated: React.FC<{ live: boolean; quiet: boolean }> = ({ live, quiet }) => {
  const paneActive: boolean = usePaneActive();
  return paneActive ? <UpdatedLive live={live} quiet={quiet} /> : null;
};

/** 桌面页头同步徽章：独立订阅同步时刻，看板主体不随每秒推送整页重绘；保活隐藏时卸载停订 */
const BoardDesktopSyncLive: React.FC<{ live: boolean; desktop: boolean }> = ({ live, desktop }) => {
  const syncedAtIso: string | null = useSyncedAt();
  const now: number = useTick(30000);
  const stale: string = live ? staleWords(syncedAtIso, now * 1000) : '';
  return live
    ? <span className={`nb-synced${stale ? ' stale' : ''}`}><SyncDot at={syncedAtIso} />{stale || (desktop ? '已同步' : '')}</span>
    : <span className="nb-synced" role="status">{SYNCING}</span>;
};

const BoardDesktopSync: React.FC<{ live: boolean; desktop: boolean }> = ({ live, desktop }) => {
  const paneActive: boolean = usePaneActive();
  return paneActive ? <BoardDesktopSyncLive live={live} desktop={desktop} /> : <span className="nb-synced" aria-hidden="true" />;
};

/** 手机页头同步副文案：独立订阅同步时刻，保活隐藏时卸载停订 */
const BoardMobileSyncLive: React.FC<{ live: boolean }> = ({ live }) => {
  const syncedAtIso: string | null = useSyncedAt();
  const now: number = useTick(30000);
  const stale: string = live ? staleWords(syncedAtIso, now * 1000) : '';
  const syncedAt: number | null = syncedAtIso ? Date.parse(syncedAtIso) / 1000 : null;
  const text: string = live
    ? stale || (syncedAt ? `已同步 ${shortWhen(syncedAt, now)}` : '已同步')
    : SYNCING;
  return <span className={`m-hdr-sub${stale ? ' is-stale' : ''}`}>{text}</span>;
};

const BoardMobileSync: React.FC<{ live: boolean }> = ({ live }) => {
  const paneActive: boolean = usePaneActive();
  return paneActive ? <BoardMobileSyncLive live={live} /> : <span className="m-hdr-sub" aria-hidden="true" />;
};

interface BoardConclusionProps {
  live: boolean;
  desktop: boolean;
  labelRight?: React.ReactNode;
  ledgerDrawer?: React.ReactNode;
  n: number | null;
  baseWords: string;
  wordsNode: React.ReactNode;
  breathe: ToneKey | null;
  baseSub: readonly string[];
  counts: [ToneKey, number][];
  act: number;
  firstLine: string;
  stateParts: [ToneKey, number][];
}

const BoardConclusionRender: React.FC<BoardConclusionProps & { syncedAtIso: string | null; now: number }> = ({
  live,
  desktop,
  labelRight,
  ledgerDrawer,
  n,
  baseWords,
  wordsNode,
  breathe,
  baseSub,
  counts,
  act,
  firstLine,
  stateParts,
  syncedAtIso,
  now,
}) => {
  // Covey 停推超过 3 分钟时在结论带如实提示；缓存态不按旧时间戳报停推
  const stale: string = live ? staleWords(syncedAtIso, now * 1000) : '';
  const syncedAt: number | null = syncedAtIso ? Date.parse(syncedAtIso) / 1000 : null;
  let words: string = baseWords;
  const sub: string[] = [...baseSub];
  if (!n) {
    if (stale) words = syncedAt ? `${shortWhen(syncedAt)} 时没有事要你处理` : '还没同步';
    else if (live) sub.push('现在没有在等你的事');
    else if (desktop) sub.push(SYNCING);
  }
  const staleLine: string = stale && syncedAt ? `Covey ${stale}，数据停留在 ${shortWhen(syncedAt)}` : '';
  return (
    <ConclusionBand
      label={<span className="nb-l1t">{stale && syncedAt ? `${shortWhen(syncedAt)} 时` : '现在'}</span>}
      labelRight={labelRight}
      n={n}
      words={wordsNode ?? words}
      breathe={breathe}
      sub={staleLine ? <><span className="nb-stale">{staleLine}</span>{sub.length ? <><br />{sub.join('，')}</> : null}</> : sub.join('，')}
      counts={counts}
    >
      {ledgerDrawer}
      {/* 只有 1 件时下面的卡就是它，结论带不再重复 */}
      {act > 1 && firstLine ? <TodoBar>{oneLineText(firstLine, 60)}</TodoBar> : null}
      <StateBar legend={false} parts={stateParts} />
    </ConclusionBand>
  );
};

const BoardConclusionLive: React.FC<BoardConclusionProps> = (props) => {
  const syncedAtIso: string | null = useSyncedAt();
  const now: number = useTick(30000);
  return <BoardConclusionRender {...props} syncedAtIso={syncedAtIso} now={now} />;
};

const BoardConclusionBand: React.FC<BoardConclusionProps> = (props) => {
  const paneActive: boolean = usePaneActive();
  return paneActive
    ? <BoardConclusionLive {...props} />
    : <BoardConclusionRender {...props} syncedAtIso={null} now={0} />;
};

/** 结论带下面那条“要你做”：最急的那一件是谁、什么事 */
function firstAsk(a: Asks, qBy: Map<string, QuestionView>, snap: SnapshotResponse): string {
  const proj = (t: SnapshotTopic): SnapshotProject | undefined => snap.projects.find((x: SnapshotProject) => x.key === t.project_key);
  const name = (t: SnapshotTopic): string => (t.kind === 'topic' ? tno(t) || t.title : whoName(t, proj(t)));
  if (a.waiting[0]) return `${name(a.waiting[0])}：${qBy.get(a.waiting[0].key)?.questions[0]?.question ?? a.waiting[0].title}`;
  if (a.proposals[0]) return `整理专项：${a.proposals[0].headline}`;
  if (a.stopped[0]) return `${name(a.stopped[0])}：${a.stopped[0].latest_failure ? splitTitle(a.stopped[0].latest_failure.title)[0] : '上一轮没做完'}`;
  if (a.projects[0]) return `${a.projects[0].title}：${haltWords(a.projects[0])}`;
  if (a.stuck[0]) return `${name(a.stuck[0])}：可能卡住了`;
  return '';
}

const Board: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const paneActive: boolean = usePaneActive();
  const { data: snap } = useSnapshot();
  // 线上快照到达前画的是本地缓存：正常渲染卡片和列表，但不按时间触发“多久没同步”“可能卡住”类告警
  const live: boolean = useSnapshotLive();
  const { data: st } = useStats();
  const { data: tidy } = useTidy();
  // 首屏快照就绪后再按需拉取编号总账，不抢占首屏快照渲染
  const ledgerQuery = useLedger(Boolean(snap));
  const [ledgerOpen, setLedgerOpen] = useState<boolean>(false);
  const ledgerDrawerId: string = useId();
  const pend = usePending();
  const upMark: string = useUpgradeMark();
  const now: number = useTick(30000);
  // 新来一件事、一个话题做完时，卡和行滑到新位置，不是一下跳过去（flip.ts）
  // 手机与保活隐藏态不做 FLIP，避免后台切走后仍全量测量布局；
  // 右栏（.nb-col-side）桌面端是 position: sticky，由 flipRail 单独管，不能塞进滚动容器 flipMain，否则滚下后点击会按 scrollTop 误算位移把右栏甩飞
  const flipMain = useFlip<HTMLDivElement>('.nb-act, .nb-rows > *, .nb-sh', desktop && paneActive);
  const flipRail = useFlip<HTMLElement>('.br-card, .br-drow', desktop && paneActive);
  const computed = useMemo(() => {
    if (!snap) return null;
    const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
    const qKeys: Set<string> = openQuestionKeys(snap);
    const qBy: Map<string, QuestionView> = openQuestionMap(snap);
    const projectMap = new Map<string, SnapshotProject>(snap.projects.map((p: SnapshotProject) => [p.key, p]));
    // 与消息大厅和底部两标签共用同一套去重与计数口径（mobileLobby.ts），整理专项待定提议计入等你
    const mc = computeMobileBoardCounts(snap, now, live, tidy);
    const a: Asks = mc.asks;
    const unread: SnapshotTopic[] = mc.unread;
    const running: SnapshotTopic[] = mc.running;
    const queuedCount: number = running.filter((t: SnapshotTopic) => selectTopicView(t, { qKeys, live }).queued).length;
    const doneCount: number = topics.filter((t: SnapshotTopic) => {
      const sv = selectTopicView(t, { qKeys, live });
      return sv.finished && !sv.unreadResult;
    }).length;
    const cancelledCount: number = topics.filter((t: SnapshotTopic) => selectTopicView(t, { qKeys, live }).cancelled).length;
    const idleCount: number = topics.filter((t: SnapshotTopic) => {
      const sv = selectTopicView(t, { qKeys, live });
      return !sv.live && !sv.finished && !sv.cancelled && !sv.unreadResult;
    }).length;
    return {
      snap,
      topics,
      qKeys,
      qBy,
      projectMap,
      a,
      running,
      unread,
      queuedCount,
      doneCount,
      cancelledCount,
      idleCount,
      sig: boardLayoutSignature(a, unread, running),
    };
  }, [snap, now, live, tidy]);
  const gated = useBoardSwitchGate(computed, computed?.sig ?? '');
  if (!gated) return null;
  const { snap: viewSnap, topics, qKeys, qBy, projectMap, a, running, unread, queuedCount, doneCount, cancelledCount, idleCount } = gated;
  const { waiting, stopped, stuck, projects: halted } = a;
  const c = askCounts(a);
  const act: number = askSum(c);
  // 结论带：按 PRESSING 说最急的；等你、停住了时数字旁的点慢慢呼吸
  const breathe: ToneKey | null = c.waiting ? 'waiting' : c.stopped ? 'stopped' : null;
  const sub: string[] = [];
  let n: number | null = null;
  let words = '暂无待处理';
  // 其中几件是群里的话题，结论带写“N 件事要你处理（群里 M）”
  const share: number = groupShare(a);
  let wordsNode: React.ReactNode = null;
  if (act) {
    n = act;
    words = '件事要你处理';
    if (share) wordsNode = <>件事要你处理<span className="nb-wg">（群里 {share}）</span></>;
  } else if (unread.length) {
    n = unread.length;
    words = '个结果没看';
  } else if (running.length) {
    n = running.length;
    words = '件在做';
  }
  if (running.length && words !== '件在做') sub.push(`${running.length} 件在做`);
  if (unread.length && words !== '个结果没看') sub.push(`${unread.length} 个结果没看`);
  if (!act && n) sub.unshift('暂无待处理');
  const firstLine: string = firstAsk(a, qBy, viewSnap);
  const runningOnlyCount: number = Math.max(0, running.length - queuedCount);
  const ledgerView = deriveBoardLedgerView({
    ledger: ledgerQuery.data,
    loading: ledgerQuery.isLoading,
    error: ledgerQuery.isError,
    snapshotBoardTotal: topics.length,
  });
  const toggleLedger = (): void => {
    holdStill(400);
    setLedgerOpen((was: boolean) => !was);
  };
  const closeLedger = (): void => {
    holdStill(400);
    setLedgerOpen(false);
  };
  const retryLedger = (): void => {
    void ledgerQuery.refetch();
  };
  const band = (
    <BoardConclusionBand
      live={live}
      desktop={desktop}
      labelRight={(
        <BoardLedgerTrigger
          view={ledgerView}
          open={ledgerOpen}
          controlsId={ledgerDrawerId}
          onToggle={toggleLedger}
        />
      )}
      ledgerDrawer={(
        <BoardLedgerDrawer
          view={ledgerView}
          open={ledgerOpen}
          drawerId={ledgerDrawerId}
          retrying={ledgerQuery.isFetching}
          onClose={closeLedger}
          onRetry={retryLedger}
        />
      )}
      n={n}
      baseWords={words}
      wordsNode={wordsNode}
      breathe={breathe}
      baseSub={sub}
      counts={[
        ['waiting', c.waiting],
        ['stopped', c.stopped],
        ...(c.stuck ? [['stuck', c.stuck] as [ToneKey, number]] : []),
        ['result', unread.length],
        ['running', runningOnlyCount],
        ...(queuedCount ? [['queued', queuedCount] as [ToneKey, number]] : []),
        ...(doneCount ? [['done', doneCount] as [ToneKey, number]] : []),
        ...(cancelledCount ? [['cancelled', cancelledCount] as [ToneKey, number]] : []),
        ...(idleCount ? [['idle', idleCount] as [ToneKey, number]] : []),
      ]}
      act={act}
      firstLine={firstLine}
      stateParts={[['waiting', c.waiting], ['stopped', c.stopped], ['stuck', c.stuck], ['result', unread.length], ['running', runningOnlyCount], ['queued', queuedCount]]}
    />
  );
  // 右栏顺序：最近交付 → 本机长命令 → 定时回看 → 机器 → 用量一行 → 额度；块的内容和样式在 BoardRail.tsx
  const rail = <BoardRail st={st} topics={topics} />;
  // 卡和行里的 T 号头像一样宽（按最长的号码，至少 T 加三位），标题对成一条线（同侧栏 --tw）
  const logoChars: number = topics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4);
  const stoppedAndStuckCount: number = c.stopped + c.stuck;
  const proposalCount: number = a.proposals.length;
  const decideHint: string = proposalCount > 0
    ? `等你确认或回答（含整理建议 ${proposalCount}）`
    : '等你确认或回答';
  const resultEntries = unread.map((t: SnapshotTopic) => {
    const project: SnapshotProject | undefined = isLeadTopic(t) && t.project_key
      ? projectMap.get(t.project_key)
      : undefined;
    const done: SnapshotTopic | undefined = project ? projectResultTopic(viewSnap, project) : undefined;
    return { topic: t, delivery: selectTopicDelivery(t, { fallbackTopic: done, tone: 'result' }) };
  });
  const resultBuckets = partitionResultTopics(resultEntries, (entry) => entry.delivery);
  const shownResults = sliceBoardResults(resultBuckets.live, resultBuckets.shipping, UNREAD_SHOWN, resultBuckets.other);
  const renderResultGroups = (): React.ReactNode => (
    <>
      {!resultBuckets.hasAnyDeliveryState ? (
        <div className="nb-rows">
          {shownResults.other.map(({ topic, delivery }) => (
            <ResultRow key={topic.key} t={topic} snap={viewSnap} delivery={delivery} />
          ))}
        </div>
      ) : (
        <>
          {shownResults.live.length > 0 ? (
            <div className="nb-res-group" data-testid="board-result-live">
              <h3 className="nb-subh tone-live">
                <span className="nb-subh-dot" aria-hidden="true" />
                <span>已生效可用</span>
                <em>{resultBuckets.live.length}</em>
                <span className="nb-subh-hint">可直接查看或验收</span>
              </h3>
              <div className="nb-rows">
                {shownResults.live.map(({ topic, delivery }) => (
                  <ResultRow key={`${topic.key}:${topic.updated_at}`} t={topic} snap={viewSnap} delivery={delivery} />
                ))}
              </div>
            </div>
          ) : null}
          {shownResults.shipping.length > 0 ? (
            <div className={`nb-res-group${resultBuckets.heldCount > 0 ? ' has-held' : ''}`} data-testid="board-result-shipping">
              <h3 className="nb-subh tone-shipping">
                <span className="nb-subh-dot" aria-hidden="true" />
                <span>排队上线中</span>
                <em>{resultBuckets.shipping.length}</em>
                {resultBuckets.heldCount > 0 ? (
                  <span className="nb-subh-alert short" data-testid="board-result-held-cnt">
                    {resultBuckets.heldCount} 项停住
                  </span>
                ) : (
                  <span className="nb-subh-hint">在合入、测试或发布路上</span>
                )}
              </h3>
              <div className="nb-rows">
                {shownResults.shipping.map(({ topic, delivery }) => (
                  <ResultRow key={`${topic.key}:${topic.updated_at}`} t={topic} snap={viewSnap} delivery={delivery} />
                ))}
              </div>
            </div>
          ) : null}
          {shownResults.other.length > 0 ? (
            <div className="nb-res-group" data-testid="board-result-other">
              <h3 className="nb-subh tone-other">
                <span className="nb-subh-dot" aria-hidden="true" />
                <span>其余结果</span>
                <em>{resultBuckets.other.length}</em>
                <span className="nb-subh-hint">未附交付阶段</span>
              </h3>
              <div className="nb-rows">
                {shownResults.other.map(({ topic, delivery }) => (
                  <ResultRow key={`${topic.key}:${topic.updated_at}`} t={topic} snap={viewSnap} delivery={delivery} />
                ))}
              </div>
            </div>
          ) : null}
        </>
      )}
      {shownResults.hidden > 0 ? <Link className="nb-more" to="/topics?f=result">还有 {shownResults.hidden} 条，去话题页看全部 ›</Link> : null}
    </>
  );
  const hasSettingsDot: boolean = pend.total > 0 || Boolean(upMark);
  const settingsAria: string = hasSettingsDot
    ? `设置（${[pendingWords(pend), upMark].filter(Boolean).join('，')}）`
    : '设置';
  const mobileBody = (
    <div className="m-board-body" data-testid="mobile-board-body">
      <div className="m-kpi-strip" aria-label="状态总览" data-testid="mobile-board-kpi">
        <div className={`m-kpi${c.waiting === 0 ? ' is-zero' : ''}`}>
          <span className={`m-kpi-num tone-waiting${c.waiting === 0 ? ' is-zero' : ''}`} data-testid="kpi-wait">{c.waiting}</span>
          <span className="m-kpi-lbl">等你</span>
        </div>
        <div className={`m-kpi${stoppedAndStuckCount === 0 ? ' is-zero' : ''}`}>
          <span className={`m-kpi-num tone-stopped${stoppedAndStuckCount === 0 ? ' is-zero' : ''}`} data-testid="kpi-stop">{stoppedAndStuckCount}</span>
          <span className="m-kpi-lbl">停住了</span>
        </div>
        <div className={`m-kpi${unread.length === 0 ? ' is-zero' : ''}`}>
          <span className={`m-kpi-num tone-result${unread.length === 0 ? ' is-zero' : ''}`} data-testid="kpi-res">{unread.length}</span>
          <span className="m-kpi-lbl">有结果</span>
        </div>
        <div className={`m-kpi${running.length === 0 ? ' is-zero' : ''}`}>
          <span className={`m-kpi-num tone-running${running.length === 0 ? ' is-zero' : ''}`} data-testid="kpi-run">{running.length}</span>
          <span className="m-kpi-lbl">在做</span>
        </div>
      </div>
      <BoardLedgerMobileBlock
        view={ledgerView}
        open={ledgerOpen}
        retrying={ledgerQuery.isFetching}
        onToggle={toggleLedger}
        onClose={closeLedger}
        onRetry={retryLedger}
      />
      {waiting.length > 0 ? (
        <section className="m-bsec nb-sec nb-sec-decide" aria-label="待拍板" data-testid="board-decide-section">
          <h2 className="nb-sh nb-sh-layer tone-decide">
            <span className="nb-sh-dot" aria-hidden="true" />
            <span>待拍板</span>
            <em data-testid="board-decide-cnt">{c.waiting}</em>
            <span className="nb-sh-hint">{decideHint}</span>
          </h2>
          <div className="nb-actgrid">
            {waiting.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="waiting" q={qBy.get(t.key)} snap={viewSnap} />)}
          </div>
        </section>
      ) : null}
      <TidyPanel />
      <OwnerSendBoardPanel topics={topics} />
      {stoppedAndStuckCount > 0 ? (
        <section className="m-bsec nb-sec nb-sec-error" aria-label="报错停住" data-testid="board-stopped-section">
          <h2 className="nb-sh nb-sh-layer tone-error">
            <span className="nb-sh-dot" aria-hidden="true" />
            <span>报错停住</span>
            <em data-testid="board-error-cnt">{stoppedAndStuckCount}</em>
            <span className="nb-sh-hint">停住了或可能卡住</span>
          </h2>
          <div className="nb-actgrid">
            {stopped.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stopped" snap={viewSnap} />)}
            {halted.map((p: SnapshotProject) => <HaltCard key={p.key} p={p} />)}
            {stuck.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stuck" snap={viewSnap} />)}
          </div>
        </section>
      ) : null}
      {unread.length > 0 ? (
        <section className="m-bsec nb-sec nb-sec-result" aria-label="有结果没看" data-testid="board-result-section">
          <h2 className="nb-sh">{STATES.result.heading}<em data-testid="board-res-cnt">{unread.length}</em></h2>
          {renderResultGroups()}
        </section>
      ) : null}
      {running.length > 0 ? (
        <section className="m-bsec" aria-label="在做" data-testid="board-running-section">
          <h2 className="nb-sh">{STATES.running.heading}<em><RollNum value={running.length} /></em></h2>
          <div className="nb-rows">{running.map((t: SnapshotTopic) => <RunRow key={t.key} t={t} p={t.project_key ? projectMap.get(t.project_key) : undefined} qKeys={qKeys} />)}</div>
        </section>
      ) : null}
      <div className="nb-mrail">{rail}</div>
      {!topics.length ? (
        <div className="nb-empty">
          <b>还没有话题</b>
          <span>在飞书发一条任务，或点消息大厅右上角「+」新建话题。</span>
        </div>
      ) : null}
      <BoardUpdated live={live} quiet />
    </div>
  );
  const mainBody = (
    <>
      {band}
      {waiting.length > 0 ? (
        <section className="nb-sec nb-sec-decide" aria-label="待拍板" data-testid="board-decide-section">
          <h2 className="nb-sh nb-sh-layer tone-decide">
            <span className="nb-sh-dot" aria-hidden="true" />
            <span>待拍板</span>
            <em data-testid="board-decide-cnt">{c.waiting}</em>
            <span className="nb-sh-hint">{decideHint}</span>
          </h2>
          <div className="nb-actgrid">
            {waiting.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="waiting" q={qBy.get(t.key)} snap={viewSnap} />)}
          </div>
        </section>
      ) : null}
      <TidyPanel />
      <OwnerSendBoardPanel topics={topics} />
      {stoppedAndStuckCount > 0 ? (
        <section className="nb-sec nb-sec-error" aria-label="报错停住" data-testid="board-stopped-section">
          <h2 className="nb-sh nb-sh-layer tone-error">
            <span className="nb-sh-dot" aria-hidden="true" />
            <span>报错停住</span>
            <em data-testid="board-error-cnt">{stoppedAndStuckCount}</em>
            <span className="nb-sh-hint">停住了或可能卡住</span>
          </h2>
          <div className="nb-actgrid">
            {stopped.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stopped" snap={viewSnap} />)}
            {halted.map((p: SnapshotProject) => <HaltCard key={p.key} p={p} />)}
            {stuck.map((t: SnapshotTopic) => <ActCard key={t.key} t={t} tone="stuck" snap={viewSnap} />)}
          </div>
        </section>
      ) : null}
      {unread.length ? (
        <section className="nb-sec nb-sec-result" aria-label="有结果没看" data-testid="board-result-section">
          <h2 className="nb-sh">{STATES.result.heading}<em data-testid="board-res-cnt">{unread.length}</em></h2>
          {renderResultGroups()}
        </section>
      ) : null}
      {running.length ? (
        <>
          <h2 className="nb-sh">{STATES.running.heading}<em><RollNum value={running.length} /></em></h2>
          <div className="nb-rows">{running.map((t: SnapshotTopic) => <RunRow key={t.key} t={t} p={t.project_key ? projectMap.get(t.project_key) : undefined} qKeys={qKeys} />)}</div>
        </>
      ) : null}
      {!topics.length ? (
        <div className="nb-empty">
          <b>还没有话题</b>
          <span>在飞书发一条任务，或点左侧新建话题。</span>
        </div>
      ) : null}
      <BoardUpdated live={live} quiet={false} />
    </>
  );
  return (
    <div className="a-board nb-board" style={{ '--tw': logoChars } as React.CSSProperties}>
      <div className="a-center">
        {desktop ? (
          <Head
            title="看板"
            right={(
              <>
                <BoardDesktopSync live={live} desktop={desktop} />
                <AutonomyCapsule />
                <Link to="/new" className="btn sm pri nb-new-btn" data-testid="board-new-topic-btn">
                  <Plus aria-hidden="true" />
                  <span>新话题</span>
                </Link>
              </>
            )}
          />
        ) : (
          <header className="m-hdr" data-testid="mobile-board-header">
            <div className="m-hdr-left">
              <h1 className="m-hdr-title">看板</h1>
              <BoardMobileSync live={live} />
            </div>
            <div className="m-hdr-right">
              <AutonomyCapsule compact />
              <Link to="/search" className="m-ico-btn" aria-label="搜索" data-testid="mobile-board-search">
                <Search aria-hidden="true" />
              </Link>
              <Link to="/settings" className="m-ico-btn m-settings-btn" aria-label={settingsAria} data-testid="mobile-settings-btn">
                <Settings aria-hidden="true" />
                {hasSettingsDot ? (
                  <span className="m-settings-dot" data-testid="mobile-settings-dot" aria-hidden="true">
                    {pend.total > 0 ? (pend.total > 99 ? '99+' : pend.total) : ''}
                  </span>
                ) : null}
              </Link>
            </div>
          </header>
        )}
        <div className={`a-scroll nb-scroll${desktop ? '' : ' m-scroll-with-tabs'}`} ref={flipMain}>
          {desktop ? (
            <div className="nb-grid" data-testid="board-grid">
              <div className="nb-col-main">{mainBody}</div>
              <aside className="nb-col-side" ref={flipRail}>{rail}</aside>
            </div>
          ) : mobileBody}
        </div>
      </div>
    </div>
  );
};
export default Board;
