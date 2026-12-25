import React, { lazy, Suspense } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { GitFork, PanelRight, Play } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useReport, useSnapshot } from '@client/src/hooks/use-workbench';
import { shortTime } from '@client/src/lib/workbench-format';
import { Conversation } from './Conversation';
import { ProjectSplit } from './ProjectSplit';
import { isEndedProject } from './joinPlan';
import { ProgressHome, ProgressBoard } from './ProgressHome';
import { SessionChip } from './SessionChip';
import ProjectRail from './ProjectRail';
import { ToneBar } from './ProjectsPage';

const ProjectGraph = lazy(() => import('./ProjectGraph'));
const ProjectReport = lazy(() => import('./ProjectReport'));
import { Head } from './Head';
import { setProjectRail, useUi } from './store';
import { DurValue, Pill, Tile, useTick } from './ui';
import { haltWords, isHalted, isPinnedProject, leadOf, metrics, ownTopics, projectNote, projectPill, toneCounts, withProjectPinIntents, type ProjectMetrics } from './projectData';
import { stewardTakenKeys } from './stewardQuestions';
import { ProjectLaneButton, ProjectPinButton, useCanPinProject, useCanSwitchProjectLane, useProjectPinIntents } from './PinBits';
import { TopicBadge } from './RoleAvatar';
import { ProjectOps } from './V34Bits';
import { useOutboxOp } from './sendOp';
import './recover.css';
import { STATES } from './look.gen';
import { byUpdated, fmtTok, hhmm, isRunning, isWaiting, toneOf, type ToneKey } from './lib';
import { listTone } from './topicText';
import './projects.css';

/** rail：手机和窄屏没有右栏，此刻、记忆、文件放进“记忆与文件”标签 */
type View = 'chat' | 'graph' | 'report' | 'rail';

const ProjectTabs: React.FC<{ base: string; view: View; mobile?: boolean; rail?: boolean }> = ({ base, view, mobile, rail }) => {
  const items: [View, string, string][] = [['chat', '', '对话'], ['graph', '/graph', '全图'], ['report', '/report', '报告']];
  if (mobile) {
    return (
      <div className="mseg">
        {[...items, ...(rail ? [['rail', '/rail', '记忆与文件'] as [View, string, string]] : [])].map(([v, path, label]) => (
          <Link key={v} to={`${base}${path}`} className={view === v ? 'on' : ''}>{label}</Link>
        ))}
      </div>
    );
  }
  return (
    <div className="tabs">
      {items.map(([v, path, label]) => (
        <Link key={v} to={`${base}${path}`} className={view === v ? 'on' : ''}>{label}</Link>
      ))}
    </div>
  );
};

/** 手机：标签下面一行——一条按状态排的色条、按状态的话题数（要紧的上色）、token。电脑上的五块磁贴在手机上占一屏的一成、还会折行，开张至今和等你的平均在报告里 */
const MetricLine: React.FC<{ m: ProjectMetrics; topics: SnapshotTopic[]; taken: Set<string> }> = ({ m, topics, taken }) => {
  const tones: ToneKey[] = topics.map((t: SnapshotTopic): ToneKey => {
    const tone = listTone(t);
    return taken.has(t.key) && tone === 'waiting' ? 'running' : tone;
  });
  return (
    <div className="pm-line">
      <ToneBar tones={tones} />
      <span className="pl-counts">
        {topics.length ? `${topics.length} 个话题` : '还没有话题'}
        {toneCounts(tones).map(([k, n]) => <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>)}
      </span>
      {m.tokens ? <span className="pm-tok short">{fmtTok(m.tokens)} token</span> : null}
    </div>
  );
};

/** 电脑：紧凑单行指标带（把原 100px 五块大磁贴浓缩为 30px 一行，完整大磁贴保留在「报告」标签页） */
const MetricBar: React.FC<{ m: ProjectMetrics; topics: SnapshotTopic[]; taken: Set<string> }> = ({ m, topics, taken }) => {
  const now: number = useTick(30000);
  const tones: ToneKey[] = topics.map((t: SnapshotTopic): ToneKey => {
    const tone = listTone(t);
    return taken.has(t.key) && tone === 'waiting' ? 'running' : tone;
  });
  const waiting: number = topics.filter((t: SnapshotTopic) => isWaiting(t) && !taken.has(t.key)).length;
  return (
    <div className="pm-bar">
      <ToneBar tones={tones} />
      <span className="pl-counts">
        <b>{topics.length}</b> 个话题
        {toneCounts(tones).map(([k, n]) => <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>)}
      </span>
      {m.startedAt ? <span className="pm-kv">开张 <DurValue sec={Math.max(60, now - m.startedAt)} /></span> : null}
      {m.work ? <span className="pm-kv">合计 <DurValue sec={m.work} /></span> : null}
      {!waiting && m.avgWait !== null ? <span className="pm-kv">均回 <DurValue sec={m.avgWait} /></span> : null}
      <span className="pm-right">
        {m.tokens ? <span className="pm-tok short">{fmtTok(m.tokens)} tok</span> : null}
        {m.cachePct !== null ? <span className="pm-kv">缓存 {m.cachePct}%</span> : null}
      </span>
    </div>
  );
};

/** 护栏停住的专项（T647 P0-3，docs/ui.md 2.2）：头部下面一条红色“停住了 · 原因”和「继续」。继续发 reopen，
 * 同飞书停住卡上的继续（Covey 把专项改回在做、唤醒次数重新数，token 用完的从现在重新算），回执原地写 */
const HaltBar: React.FC<{ p: SnapshotProject }> = ({ p }) => {
  const op = useOutboxOp();
  return (
    <div className="pj-halt" role="status">
      <span className="pj-hw">{haltWords(p)}</span>
      <span className="pj-hn">{op.line || `停住时负责人不会被叫醒；点「继续」让专项接着做${/token/iu.test(p.status_reason) ? '，token 从现在重新算' : ''}`}</span>
      {op.phase === 'done' ? null : (
        <button type="button" className="btn sm pri" disabled={op.busy} onClick={() => void op.run({ op_id: newOpId(), kind: 'reopen', project_key: p.key, payload: {} })}>
          <Play /> 继续
        </button>
      )}
      {/* v34：同停住卡上的收尾（Covey 认 project_finish 时才有） */}
      {op.phase === 'done' ? null : <ProjectOps p={p} finishOnly />}
    </div>
  );
};

/** 还没有负责人那一路时，退回 v1：话题列表 + 选中话题的对话 */
const Fallback: React.FC<{ topics: SnapshotTopic[]; sel: string | undefined; desktop: boolean }> = ({ topics, sel, desktop }) => {
  const list: SnapshotTopic[] = [...topics].sort(byUpdated);
  const cur: SnapshotTopic | undefined = list.find((t: SnapshotTopic) => t.key === sel) ?? list.find(isWaiting) ?? list.find(isRunning) ?? list[0];
  const listEl = (
    <div className={desktop ? 'rp' : 'scroll'} style={desktop ? { order: -1, borderLeft: 0, borderRight: '1px solid var(--line)', width: 280 } : { padding: 12 }}>
      <div className="rps">
        {list.map((t: SnapshotTopic) => (
          <Link key={t.key} to={`/topics/${encodeURIComponent(t.key)}`} className={`row${cur?.key === t.key && desktop ? ' on' : ''}`}>
            <i className={`dot tone-${toneOf(t)}`} /><TopicBadge number={t.number} /><span className="t">{t.title}</span>
          </Link>
        ))}
        {!list.length ? <p className="t3 a-pempty">这个专项还没有话题。</p> : null}
      </div>
    </div>
  );
  if (!desktop) return listEl;
  return (
    <div style={{ display: 'flex', flex: 1, minHeight: 0 }}>
      {listEl}
      {cur ? <Conversation key={cur.key} topicKey={cur.key} mode="topic" placeholder="对这个话题说一句" /> : <div style={{ flex: 1 }} />}
    </div>
  );
};

const ProjectPage: React.FC = () => {
  const { key = '' } = useParams();
  const leadDraft = React.useRef<((draft: string) => string) | null>(null);
  const [split, setSplit] = React.useState('');
  const [progress, setProgress] = React.useState<{ project: string; id: string; view: View } | null>(null);
  const loc = useLocation();
  const desktop: boolean = useIsDesktop();
  const ui = useUi();
  const { data: snap } = useSnapshot();
  const restPath: string = loc.pathname.slice(`/projects/${encodeURIComponent(key)}`.length);
  const inReportView: boolean = restPath.startsWith('/report');
  const { data: rep } = useReport(key, { live: inReportView });
  const projectIntents = useProjectPinIntents();
  const canPinProject: boolean = useCanPinProject();
  const canSwitchLane: boolean = useCanSwitchProjectLane();
  const rawP: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === key);
  const p: SnapshotProject | undefined = rawP ? withProjectPinIntents([rawP], projectIntents, Date.now())[0] : undefined;
  if (!snap) return null;
  if (p?.is_steward) {
    const params = new URLSearchParams(loc.search);
    params.set('id', p.key);
    return <Navigate to={`/steward?${params}${loc.hash}`} replace />;
  }
  if (!p) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="专项" back="/projects" />
        <div style={{ padding: 24 }}>
          <p className="t2" style={{ margin: 0 }}>没找到这个专项。</p>
          <p className="t3" style={{ margin: '6px 0 14px', fontSize: 13 }}>它可能已经结束，或者合并到别的专项里了；刚建的要等下一次同步才出现。</p>
          <span style={{ display: 'inline-flex', gap: 8 }}>
            <Link to="/projects" className="btn sm pri">看全部专项</Link>
            <Link to="/board" className="btn sm">去看板</Link>
          </span>
        </div>
      </div>
    );
  }
  const rest: string = loc.pathname.slice(`/projects/${encodeURIComponent(key)}`.length);
  const asked: View = rest.startsWith('/graph') ? 'graph' : rest.startsWith('/report') ? 'report' : rest.startsWith('/rail') ? 'rail' : 'chat';
  const base: string = `/projects/${encodeURIComponent(key)}`;
  const topics: SnapshotTopic[] = ownTopics(snap, p);
  const lead: SnapshotTopic | undefined = leadOf(snap, p);
  // 电脑上右栏可一键收起，“记忆与文件”只是对话；没有负责人那一路时也没有右栏
  const view: View = asked === 'rail' && (desktop || !lead) ? 'chat' : asked;
  const hasProgress = !!p.progress_summary;
  const splitAction = lead && !p.expired && !isEndedProject(p) ? (
    <button type="button" className="split-open" disabled={!topics.length} onClick={() => setSplit(p.key)}>
      <GitFork size={14} />拆出新专项
    </button>
  ) : null;
  const expanded = hasProgress && progress?.project === key && progress.view === view;
  const open = (id = '') => setProgress({ project: key, id, view });
  const close = () => setProgress(null);
  const detail = expanded ? (
    <Suspense fallback={<p role="status">读取进展…</p>}>
      <ProgressBoard key={progress.id} initial={progress.id} p={p} topics={topics} close={close} standalone={view === 'graph'} />
    </Suspense>
  ) : null;
  const railOpen: boolean = ui.projectRail;
  const m: ProjectMetrics = metrics(rep, p, topics);
  const taken: Set<string> = stewardTakenKeys(snap.questions);
  const ownTones: ToneKey[] = topics.map((t: SnapshotTopic): ToneKey => {
    const tone = listTone(t);
    return taken.has(t.key) && tone === 'waiting' ? 'running' : tone;
  });
  const leadForPill: SnapshotTopic | undefined = lead && taken.has(lead.key) ? undefined : lead;
  // 专项的胶囊：话题里最急的那件（已由幕僚长接管的题不重复标在原专项上）；都不急时是专项自己的状态，灰色
  const { tone: pillTone, text: pillText } = projectPill(p, ownTones, leadForPill);
  const started: string = m.startedAt ? `${new Date(m.startedAt * 1000).toDateString() === new Date().toDateString() ? '今天' : shortTime(m.startedAt).split(' ')[0]} ${hhmm(m.startedAt)} 起` : '';
  const selTopic: string | undefined = rest.startsWith('/t/') ? decodeURIComponent(rest.slice(3)) : undefined;
  const pinBtn = canPinProject || isPinnedProject(p) ? <ProjectPinButton p={p} className="btn sm a-hpin" label /> : null;
  const laneBtn = canSwitchLane ? <ProjectLaneButton p={p} className="btn sm a-hpin" /> : null;
  return (
    <>
      <Head
        title={p.title}
        sub={<>{p.goal ? `目标：${projectNote(p)}` : projectNote(p)}</>}
        badge={<Pill tone={pillTone} text={pillText} big />}
        tags={undefined}
        back={desktop ? undefined : '/projects'}
        expand
        right={
          desktop ? (
            <>
              {laneBtn}
              {pinBtn}
              {!isHalted(p) ? <ProjectOps key={p.key} p={p} /> : null}
              {started ? <span className="tag t">{started}</span> : null}
              <ProjectTabs base={base} view={view} />
              {view === 'chat' && lead ? (
                <button
                  type="button"
                  className={`ib${railOpen ? ' on' : ''}`}
                  aria-pressed={railOpen}
                  aria-label={railOpen ? '收起右栏' : '展开右栏'}
                  title={railOpen ? '收起右栏（此刻、记忆与文件）' : `展开右栏${p.counts.running ? `（${p.counts.running} 在做）` : '（此刻、记忆与文件）'}`}
                  onClick={() => setProjectRail(!railOpen)}
                >
                  <PanelRight />
                  {!railOpen && p.counts.running ? <i className="ib-dot" /> : null}
                </button>
              ) : null}
            </>
          ) : laneBtn || pinBtn ? (
            <>
              {laneBtn}
              {pinBtn}
            </>
          ) : undefined
        }
      />
      {isHalted(p) ? <HaltBar key={p.key} p={p} /> : !desktop ? <ProjectOps key={p.key} p={p} wrap /> : null}
      {desktop ? null : <ProjectTabs base={base} view={view} mobile rail={!!lead} />}
      {view === 'chat' && ((hasProgress && lead) || (!lead && !desktop)) ? null : view === 'report' || view === 'rail' ? null : desktop ? <MetricBar m={m} topics={topics} taken={taken} /> : <MetricLine m={m} topics={topics} taken={taken} />}
      {view === 'graph' && hasProgress && !expanded ?
        <button type="button" className="btn sm pg-route" onClick={() => open()}>查看版本进展</button> : null}
      <div style={{ display: 'flex', flex: 1, minHeight: 0, marginTop: desktop || view === 'report' || view === 'rail' ? 0 : 4 }}>
        {view === 'graph' && expanded ? detail : view === 'graph' ? (
          <Suspense fallback={null}>
            <ProjectGraph p={p} topics={topics} lead={lead} m={m} />
          </Suspense>
        ) : view === 'report' ? (
          <Suspense fallback={null}>
            <ProjectReport p={p} topics={topics} lead={lead} m={m} rep={rep} />
          </Suspense>
        ) : view === 'rail' ? (
          <ProjectRail p={p} topics={topics} mobile />
        ) : lead ? (
          <>
            <Conversation
              key={lead.key}
              topicKey={lead.key}
              leadDraftRef={leadDraft}
              mode="chat"
              who="负责人"
              room={{ lead: { key: lead.key, project: p.key } }}
              feedOverlay={detail ? <>
                <div className="pg-return">完整进展
                  <button type="button" className="pg-toggle" aria-expanded onClick={close}>收起并返回对话 ↑</button>
                </div>
                {detail}
              </> : null}
              feedHeader={hasProgress ? <ProgressHome key={key} splitAction={splitAction} p={p} topics={topics} lead={lead} taken={taken} expanded={expanded} open={open} close={close} desktop={desktop} /> : null}
              head={hasProgress ? null : (
                // 会话体检（v47）的胶囊在这句的右边：负责人的会话离新开还有多远
                <div className="rm-lead-head">
                  {desktop ? (
                    <p className="t3 rm-lead-note">大厅里和这位负责人有关的部分；在这里说的话交给它，和在 <Link to="/butler">大厅</Link> 里 @ 它一样。</p>
                  ) : (
                    <p className="t3 rm-lead-note">这里说的话交给负责人，和在 <Link to="/butler">大厅</Link> 里 @ 它一样</p>
                  )}
                  {splitAction}
                  <SessionChip topic={lead} />
                </div>
              )}
              placeholder={desktop ? '对负责人说一句，它会协调这个专项（同在大厅里 @ 它）' : '对负责人说一句'}
            />
            {desktop && railOpen ? <ProjectRail p={p} topics={topics} /> : null}
          </>
        ) : (
          <Fallback topics={topics} sel={selTopic} desktop={desktop} />
        )}
      </div>
      {view === 'chat' && splitAction && split === p.key ? (
        <ProjectSplit key={p.key} p={p} topics={topics} onClose={() => setSplit('')}
          fill={(draft) => leadDraft.current?.(draft) ?? '负责人对话尚未就绪，请稍后重试。'} />
      ) : null}
    </>
  );
};
export default ProjectPage;
