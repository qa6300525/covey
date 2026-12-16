import React, { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ChevronRight, Sparkles } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { prefetchProjectRoom, prefetchTurns, useSettings, useSnapshot, useTidy } from '@client/src/hooks/use-workbench';
import { Head } from './Head';
import { Dot, Pill, useTick } from './ui';
import { STATES, TONE_KEYS } from './look.gen';
import { byRecent, fmtDur, isRunningTone, isWaiting, pref, setPref, shortWhen, toneOf, TONE_RANK, type ToneKey } from './lib';
import { isStopped, listTone } from './topicText';
import { projectGroups, isHalted, isMainLaneProject, isPinnedProject, leadOf, ordinaryProject, projectNote, projectPill, toneCounts, withProjectLaneIntents, withProjectPinIntents } from './projectData';
import { stewardTakenKeys } from './stewardQuestions';
import { ProjectExpiry, ProjectLaneButton, ProjectPinButton, useCanPinProject, useCanSwitchProjectLane, useProjectLaneIntents, useProjectPinIntents } from './PinBits';
import { movable } from './joinPlan';
import { topicDragProps, useJoinDrop } from './ProjectJoin';
import { TopicBadge } from './RoleAvatar';
import { canDo } from './v34';
import { useOps } from './V34Bits';
import { ProjectMemoryHealthCard } from './ProjectMemoryHealthCard';
import './projects.css';

/** 专项一览（/projects）：手机底部「专项」标签打开的就是这一页（以前是侧栏抽屉，只有屏幕六成宽、和最近话题混在一起）。
 * 一张卡一个专项：状态胶囊、名字、目标一行、按状态的话题数和最后动静；卡下列出要紧的话题（等你、停住、在做，最多 HOT_SHOWN 个）和
 * 等你回答的负责人，点哪行进哪。专项按开的时间固定排、新开的在前（和侧栏、看板一个排法，projectData.ts byProjectStart），话题有进展不挪位置；安静的（没有要紧的话题，做完、收起或三天没动）收进“更早的专项”。 */

const HOT_SHOWN = 3;
const QUIET_DAYS = 3;
const HOT: readonly ToneKey[] = ['waiting', 'stopped', 'stuck', 'running'];

/** 一条细色条：按状态分段，段长是这个状态的话题数，要紧的在左（话题多时也不会挤出去） */
export const ToneBar: React.FC<{ tones: ToneKey[] }> = ({ tones }) => {
  const parts: [ToneKey, number][] = [...TONE_KEYS]
    .sort((a: ToneKey, b: ToneKey) => TONE_RANK[a] - TONE_RANK[b])
    .map((k: ToneKey): [ToneKey, number] => [k, tones.filter((v: ToneKey) => v === k).length])
    .filter(([, n]) => n > 0);
  if (!parts.length) return null;
  return (
    <span className="pl-bar" aria-hidden="true">
      {parts.map(([k, n]) => <i key={k} className={`tone-${k}`} style={{ flexGrow: n }} />)}
    </span>
  );
};

interface View {
  action: React.ReactNode;
  p: SnapshotProject;
  topics: SnapshotTopic[];
  tones: Map<string, ToneKey>;
  hot: SnapshotTopic[];
  lead: SnapshotTopic | undefined;
  leadWaits: boolean;
  last: number;
  rank: number;
}

const ProjectCard: React.FC<{
  x: View;
  all: readonly SnapshotProject[];
  butlerKey?: string | null;
  now: number;
  canPin: boolean;
  canSwitchLane: boolean;
  canMove: boolean;
}> = React.memo(({ x, all, butlerKey, now, canPin, canSwitchLane, canMove }) => {
  const qc = useQueryClient();
  const { p, lead } = x;
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const tones: ToneKey[] = x.topics.map((t: SnapshotTopic) => x.tones.get(t.key) ?? listTone(t));
  const pill = projectPill(p, tones, x.leadWaits ? lead : (lead && isWaiting(lead) ? undefined : lead));
  const counts: [ToneKey, number][] = toneCounts(tones);
  const goal: string = projectNote(p);
  const leadWaits: boolean = !!lead && x.leadWaits;
  const shown: SnapshotTopic[] = p.expired ? x.topics : x.hot.slice(0, HOT_SHOWN);
  const more: number = p.expired ? 0 : x.hot.length - shown.length;
  const pinned: boolean = isPinnedProject(p);
  // 侧栏或专项一览页里拖来的话题放在这张卡上：普通话题收进，专项话题确认后跨专项移动
  const drop = useJoinDrop(p, all);
  return (
    <section className={`pl-card${pinned ? ' pinned' : ''}${drop.cls}`} {...drop.props}>
      <Link
        to={base}
        className="pl-head"
        onMouseEnter={() => prefetchProjectRoom(qc, p.key)}
        onTouchStart={() => prefetchProjectRoom(qc, p.key)}
      >
        <div className="pl-l1">
          <b className="pl-name">{p.title}</b>
          {x.action}
          {canSwitchLane ? <ProjectLaneButton p={p} className="pl-laneb" /> : null}
          {canPin || pinned ? <ProjectPinButton p={p} className="pl-pinb" /> : null}
          <Pill tone={pill.tone} text={pill.text} />
        </div>
        {goal ? <div className="pl-goal">{goal}</div> : null}
        <div className="pl-meta">
          <ToneBar tones={tones} />
          <span className="pl-counts">
            {x.topics.length ? `${x.topics.length} 个话题` : '还没有话题'}
            {counts.map(([k, n]) => <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>)}
          </span>
          <span className="pl-when short">{shortWhen(x.last, now)}</span>
        </div>
      </Link>
      {drop.hint}
      {leadWaits || shown.length ? (
        <div className="pl-hot">
          {leadWaits && lead ? (
            <Link to={base} className="pl-row">
              <Sparkles className="pl-lead" />
              <span className="pl-tt">负责人问你</span>
              <span className="pl-st short tone-waiting">{STATES.waiting.word}</span>
            </Link>
          ) : null}
          {shown.map((t: SnapshotTopic) => {
            const k: ToneKey = x.tones.get(t.key) ?? listTone(t);
            const sec: number | null = isRunningTone(k) && t.running?.started_at ? now - t.running.started_at : null;
            return (
              <Link
                key={t.key}
                to={`/topics/${encodeURIComponent(t.key)}`}
                className="pl-row"
                onMouseEnter={() => prefetchTurns(qc, t.key)}
                onTouchStart={() => prefetchTurns(qc, t.key)}
                {...(canMove && movable(t, butlerKey, all) ? topicDragProps(t) : {})}
              >
                <Dot tone={k} />
                <TopicBadge number={t.number} />
                <span className="pl-tt">{t.title}</span>
                <span className={`pl-st short tone-${k}`}>{sec ? fmtDur(sec, false) : STATES[k].word}</span>
              </Link>
            );
          })}
          {more > 0 ? (
            <Link to={`${base}/graph`} className="pl-row pl-more">
              还有 {more} 个要紧的 <ChevronRight />
            </Link>
          ) : null}
        </div>
      ) : null}
    </section>
  );
});

const OldProjectRow: React.FC<{
  x: View;
  all: readonly SnapshotProject[];
  now: number;
  canPin: boolean;
  canSwitchLane: boolean;
}> = React.memo(({ x, all, now, canPin, canSwitchLane }) => {
  const qc = useQueryClient();
  const drop = useJoinDrop(x.p, all);
  return (
    <Link
      to={`/projects/${encodeURIComponent(x.p.key)}`}
      className={`pl-orow${drop.cls}`}
      onMouseEnter={() => prefetchProjectRoom(qc, x.p.key)}
      onTouchStart={() => prefetchProjectRoom(qc, x.p.key)}
      {...drop.props}
    >
      <span className="pl-orow-main">
        <span className="pl-tt">{x.p.title}</span>
        <span className="pl-om">{x.topics.length} 个话题 · {x.p.status || '安静'} · {shortWhen(x.last, now)}</span>
        {drop.hint}
      </span>
      {canSwitchLane ? <ProjectLaneButton p={x.p} className="pl-laneb" /> : null}
      {x.action}
      {canPin ? <ProjectPinButton p={x.p} className="pl-pinb" /> : null}
    </Link>
  );
});

const ProjectsPage: React.FC = () => {
  const { data: snap } = useSnapshot();
  const memoryHealth = useSettings().data?.data.project_memory_health;
  const tidyOn: boolean = !!useTidy().data;
  const desktop: boolean = useIsDesktop();
  const ops = useOps();
  const canMove: boolean = desktop && canDo(ops, 'project_move');
  const projectIntents = useProjectPinIntents();
  const projectLaneIntents = useProjectLaneIntents();
  const canPinProject: boolean = useCanPinProject();
  const canSwitchLane: boolean = useCanSwitchProjectLane();
  const now: number = useTick(30000);
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('grp.old', '0') === '1');
  const [expiredOpen, setExpiredOpen] = useState(false);
  const [selection, select] = useState<string[] | null>(null);
  const derived = useMemo(() => {
    if (!snap) return null;
    const nowMs: number = Date.now();
    const projects: SnapshotProject[] = withProjectLaneIntents(
      withProjectPinIntents(snap.projects.filter(ordinaryProject), projectIntents, nowMs),
      projectLaneIntents,
      nowMs,
    );
    const topics: SnapshotTopic[] = [];
    const topicsByProject = new Map<string, SnapshotTopic[]>();
    let logoChars = 4;
    for (const t of snap.topics) {
      if (t.kind !== 'topic') continue;
      topics.push(t);
      if (t.number) {
        const len = String(t.number).length + 1;
        if (len > logoChars) logoChars = len;
      }
      if (t.project_key) {
        let arr = topicsByProject.get(t.project_key);
        if (!arr) {
          arr = [];
          topicsByProject.set(t.project_key, arr);
        }
        arr.push(t);
      }
    }
    const qKeys = new Set<string>(snap.questions.map((q) => q.topic_key));
    const taken: Set<string> = stewardTakenKeys(snap.questions);
    const toneFor = (t: SnapshotTopic): ToneKey => {
      if ((qKeys.has(t.key) || isWaiting(t)) && !taken.has(t.key)) return 'waiting';
      if (taken.has(t.key)) return isStopped(t, now) ? 'stopped' : 'running';
      return isStopped(t, now) ? 'stopped' : listTone(t);
    };
    const views: View[] = projects.map((p: SnapshotProject): View => {
      const action = selection && !p.expired ? (
        <button type="button" className="pl-laneb" aria-pressed={selection.includes(p.key)}
          onClick={(e) => {
            e.preventDefault();
            select(selection.includes(p.key) ? selection.filter((id) => id !== p.key) : [...selection, p.key]);
          }}>
          {selection.includes(p.key) ? '已选' : '选择'}
        </button>
      ) : <ProjectExpiry items={[p]} />;
      const own: SnapshotTopic[] = [...(topicsByProject.get(p.key) ?? [])].sort(byRecent);
      const tones = new Map<string, ToneKey>(own.map((t: SnapshotTopic) => [t.key, toneFor(t)]));
      const k = (t: SnapshotTopic): ToneKey => tones.get(t.key) as ToneKey;
      const hot: SnapshotTopic[] = own.filter((t: SnapshotTopic) => HOT.includes(k(t))).sort((a: SnapshotTopic, b: SnapshotTopic) => TONE_RANK[k(a)] - TONE_RANK[k(b)] || byRecent(a, b));
      const lead: SnapshotTopic | undefined = leadOf(snap, p);
      const leadWaits: boolean = !!lead && isWaiting(lead) && !taken.has(lead.key);
      const leadHot: boolean = !!lead && (leadWaits || isRunningTone(toneOf(lead)));
      const waitN: number = hot.filter((t: SnapshotTopic) => ['waiting', 'stopped', 'stuck'].includes(k(t))).length + (leadWaits ? 1 : 0);
      let last: number = p.updated_at;
      for (const t of own) if (t.updated_at > last) last = t.updated_at;
      return {
        action,
        p,
        topics: own,
        tones,
        hot,
        lead,
        leadWaits,
        last,
        rank: waitN || isHalted(p) ? 0 : hot.length || leadHot ? 1 : 2,
      };
    });
    const quiet = (x: View): boolean => !isPinnedProject(x.p) && x.rank === 2 && (['做完', '收起', '已取消'].includes(x.p.status) || now - x.last > QUIET_DAYS * 86400);
    const { live, old, expired } = projectGroups(views, quiet);
    const liveMain: View[] = [];
    const liveSide: View[] = [];
    for (const x of live) {
      if (isMainLaneProject(x.p)) liveMain.push(x);
      else liveSide.push(x);
    }
    const act: number = live.filter((x: View) => x.rank === 0).length;
    return { projects, views, live, liveMain, liveSide, old, expired, act, logoChars };
  }, [snap, projectIntents, projectLaneIntents, now, selection]);
  if (!snap || !derived) return null;
  const { projects, views, live, liveMain, liveSide, old, expired, act, logoChars } = derived;
  const selected = (oldOpen ? [...live, ...old] : live).filter((x) => selection?.includes(x.p.key)).map((x) => x.p);
  const sub: string = views.length ? `${views.length} 个${act ? ` · ${act} 个要你处理` : ''}` : '';
  const toggleOld = (): void => {
    setPref('grp.old', oldOpen ? '0' : '1');
    setOldOpen(!oldOpen);
  };
  return (
    <>
      <Head title="专项" sub={sub || undefined} />
      <div className="scroll pl-page" style={{ '--tw': logoChars } as React.CSSProperties}>
        <div className="pl-col">
          <ProjectMemoryHealthCard health={memoryHealth} showWhenOk={false} className="pmh-in-projects" />
          {(live.length || old.length) && canDo(ops, 'project_expire') ? (
            <div className="pl-l1">
              <button type="button" className="pl-laneb" onClick={() => select(selection ? null : [])}>
                {selection ? '取消多选' : '批量过期'}
              </button>
              {selection ? <ProjectExpiry items={selected} batch /> : null}
            </div>
          ) : null}
          {!views.length ? (
            <p className="pl-empty">{tidyOn ? '还没有专项。对管家说一件要做很久的事，它会开成专项；或在看板上点「整理」，Covey 会看看哪些话题该归到一起。' : '还没有专项。对管家说一件要做很久的事，它会开成专项。'}</p>
          ) : null}
          {live.length && canSwitchLane ? (
            <>
              <section className="pl-lane-sec" data-testid="projects-lane-main">
                <div className="pl-lane-head is-main">
                  <span>主线专项</span>
                  <em>{liveMain.length}</em>
                  <span className="pl-lane-sub">静默时段照常提醒</span>
                </div>
                {liveMain.length ? (
                  liveMain.map((x: View) => (
                    <ProjectCard key={x.p.key} x={x} all={projects} butlerKey={snap.butler_key} now={now} canPin={canPinProject} canSwitchLane={canSwitchLane} canMove={canMove} />
                  ))
                ) : (
                  <p className="pl-lane-empty">暂无主线专项，可点下方任意副线专项上的「副线」按钮切为主线。</p>
                )}
              </section>
              <section className="pl-lane-sec" data-testid="projects-lane-side">
                <div className="pl-lane-head is-side">
                  <span>副线专项</span>
                  <em>{liveSide.length}</em>
                  <span className="pl-lane-sub">静默时段仅话题内落盘，不外推私聊</span>
                </div>
                {liveSide.length ? (
                  liveSide.map((x: View) => (
                    <ProjectCard key={x.p.key} x={x} all={projects} butlerKey={snap.butler_key} now={now} canPin={canPinProject} canSwitchLane={canSwitchLane} canMove={canMove} />
                  ))
                ) : (
                  <p className="pl-lane-empty">暂无副线专项。</p>
                )}
              </section>
            </>
          ) : (
            live.map((x: View) => <ProjectCard key={x.p.key} x={x} all={projects} butlerKey={snap.butler_key} now={now} canPin={canPinProject} canSwitchLane={canSwitchLane} canMove={canMove} />)
          )}
          {old.length ? (
            <section className={`pl-old${oldOpen ? ' open' : ''}`}>
              <button type="button" className="pl-oldh" onClick={toggleOld} aria-expanded={oldOpen}>
                <ChevronRight />
                <span>更早的专项</span>
                <em>{old.length}</em>
              </button>
              {oldOpen
                ? old.map((x: View) => (
                    <OldProjectRow key={x.p.key} x={x} all={projects} now={now} canPin={canPinProject} canSwitchLane={canSwitchLane} />
                  ))
                : null}
            </section>
          ) : null}
          {expired.length ? (
            <section className={`pl-old${expiredOpen ? ' open' : ''}`}>
              <button type="button" className="pl-oldh" onClick={() => setExpiredOpen(!expiredOpen)} aria-expanded={expiredOpen}>
                <ChevronRight /><span>已过期</span><em>{expired.length}</em>
              </button>
              {expiredOpen && expired.map((x) => (
                <ProjectCard key={x.p.key} x={x} all={projects} butlerKey={snap.butler_key} now={now} canPin={canPinProject} canSwitchLane={canSwitchLane} canMove={canMove} />
              ))}
            </section>
          ) : null}
        </div>
      </div>
    </>
  );
};

export default ProjectsPage;
