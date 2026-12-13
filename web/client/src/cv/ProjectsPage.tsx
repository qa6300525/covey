import React, { useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ChevronRight, Plus, Sparkles } from 'lucide-react';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useSettings, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Head } from './Shell';
import { TidyButton } from './Tidy';
import { Dot, Pill, useTick } from './ui';
import { STATES, TONE_KEYS } from './look.gen';
import { pref, setPref, TONE_RANK, type ToneKey } from './lib';
import { fmtDur, shortWhen } from './format';
import { asks, isHalted, leadOf, projectNote, projectPill, stoppedSet, toneCounts } from './projectData';
import { ACT_CLS, ACT_WORD, briefOf, type ActionView, type ActState, type Brief } from './briefData';
import { cut } from './progressData';
import { phoneActs } from './briefOne';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { countScopeLive, GROUP_EXPAND_STEP, selectGroupTopics } from './sideGroupTopics';
import {
  compareTopicsByRecent,
  compareTopicsByViewStatus,
  openQuestionKeys,
  selectProjectStatus,
  selectProjectSteadyAt,
  selectRoleActivity,
  selectTopicView,
  type SelectedTopicView,
} from './topicSelectors';
import './projects.css';
import './brief.css';
import './m/project-brief.css';
import { StateIcon } from './StateIcon';
import { ProjectLaneButton, ProjectPinButton, useCanLaneProject, useCanPinProject } from './PinBits';
import './stuck-banner.css';

/** 动作的状态胶囊（简报卡每个动作一行用）：图标加字，颜色同简报 */
const ActPill: React.FC<{ state: ActState }> = ({ state }) => (
  <span className={`pb-pl short pb-s-${ACT_CLS[state]}`}><b aria-hidden="true"><StateIcon k={state} size={11} /></b>{ACT_WORD[state]}</span>
);

/** 专项一览（/projects）：桌面与手机共用的专项总览页，支持「全部 / 只看活跃 / 历史专项」三档切换。
 *  管家卡与各活跃专项卡完全对称，共用 selectGroupTopics；历史专项支持顶部一键直达与全量浏览。 */

type ProjectsTab = 'all' | 'active' | 'history';

const QUIET_DAYS = 3;

const HistoryProjectRow: React.FC<{ x: View; now: number }> = ({ x, now }) => {
  const st = selectProjectStatus(x.p);
  const statusTone: ToneKey = st.finished ? 'done' : st.cancelled || st.ownerStopped ? 'cancelled' : 'idle';
  const statusText: string = st.closed || st.ownerStopped ? (st.haltText || STATES.idle.word) : STATES.idle.word;
  const note: string = projectNote(x.p);
  return (
    <Link to={`/projects/${encodeURIComponent(x.p.key)}`} className="pl-orow" data-testid={`projects-history-row-${x.p.key}`}>
      <div className="pl-orow-top">
        <span className="pl-bav"><RoleAvatar name={x.p.avatar} size={20} /></span>
        <span className="pl-tt">{x.p.title}</span>
        <Pill tone={statusTone} text={statusText} />
      </div>
      {note ? <div className="pl-goal">{note}</div> : null}
      <div className="pl-om">
        <span>{x.topics.length ? `${x.topics.length} 个话题` : '还没有话题'}</span>
        <span className="pl-when short">{shortWhen(x.last, now)}</span>
      </div>
    </Link>
  );
};

/** 一条细色条：按状态分段，段长是这个状态的话题数，要紧的在左（话题多时也不会挤出去） */
const ToneBar: React.FC<{ tones: ToneKey[] }> = ({ tones }) => {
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
  p: SnapshotProject;
  topics: SnapshotTopic[];
  views: Map<string, SelectedTopicView>;
  hot: SnapshotTopic[];
  ordered: SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  lead: SnapshotTopic | undefined;
  leadWait: boolean;
  leadLive: boolean;
  last: number;
  steady: number;
  rank: number;
}

/** 简报卡（v41）：背景一句、每个动作一行（状态和负责人那句话）、话题数和检查表数；点了进专项的「简报」。
 * 负责人还没写简报的专项只写检查表数（有检查表时），目标在上面的 .pl-goal 里 */
const BriefBlock: React.FC<{ b: Brief; base: string }> = ({ b, base }) => {
  const foot: string = `${b.members.length} 个话题（${b.liveN} 在做）${b.total ? ` · 检查表 ${b.met}/${b.total} 项` : ''}`;
  if (!b.has) {
    return b.total ? <Link to={base} className="pb-oc"><div className="pb-ocf">检查表 {b.met}/{b.total} 项 · 还没有简报</div></Link> : null;
  }
  return (
    <Link to={`${base}/brief`} className="pb-oc">
      {b.background ? <div className="pb-ocl" title={b.background}><b>背景：</b>{cut(b.background, 80)}</div> : null}
      {b.actions.map((v: ActionView) => (
        <div key={v.action.id} className="pb-orow">
          <span className="pb-on">{v.n}</span>
          <span className="pb-otx" title={v.action.title}>{v.action.title}</span>
          <ActPill state={v.state} />
          {v.state !== 'done' && v.action.note ? <span className="pb-onote" title={v.action.note}>{cut(v.action.note, 24)}</span> : null}
        </div>
      ))}
      <div className="pb-ocf">{b.actions.length} 个动作 · {foot}<span className="pb-ogo short">查看简报 ›</span></div>
    </Link>
  );
};

/** 手机的简报卡：动作按要紧排（等你、待核对、在做、将要做、做完），只露最前面 PHONE_ACTS 条，其余收成一行「其余 N 条」原地展开；
 *  不写动作编号（以前一张卡倒出十来条跳号的动作，超过一屏）。每一行点了进简报（briefOne.ts phoneActs 排序和截取） */
const PhoneBriefBlock: React.FC<{ b: Brief; base: string }> = ({ b, base }) => {
  const [all, setAll] = useState<boolean>(false);
  if (!b.has) {
    return b.total ? <Link to={base} className="pb-oc pb-ocm"><div className="pb-ocf">检查表 {b.met}/{b.total} 项 · 还没有简报</div></Link> : null;
  }
  const { shown, rest } = phoneActs(b, all);
  return (
    <div className="pb-oc pb-ocm">
      {shown.map((v: ActionView) => (
        <Link key={v.action.id} to={`${base}/brief`} className="pb-orow">
          <span className="pb-otx">{v.action.title}</span>
          <ActPill state={v.state} />
        </Link>
      ))}
      {rest ? (
        <button type="button" className="pb-omore" aria-expanded={all} onClick={() => setAll(!all)} data-testid="projects-card-acts-more">
          {all ? '收起' : `其余 ${rest} 条`}
        </button>
      ) : null}
      <Link to={`${base}/brief`} className="pb-ocf">{b.members.length} 个话题（{b.liveN} 在做）{b.total ? ` · 检查表 ${b.met}/${b.total} 项` : ''}<span className="pb-ogo short">查看简报 ›</span></Link>
    </div>
  );
};

/** 管家卡与专项卡共用的话题行列表与原地展开页脚 */
const CardTopicList: React.FC<{
  ordered: readonly SnapshotTopic[];
  views: ReadonlyMap<string, SelectedTopicView>;
  hotKeys: ReadonlySet<string>;
  now: number;
  activeOnly: boolean;
  leadWaitRow?: React.ReactNode;
}> = ({ ordered, views, hotKeys, now, activeOnly, leadWaitRow }) => {
  const [extraShown, setExtraShown] = useState<number>(0);
  const [revealCalm, setRevealCalm] = useState<boolean>(false);
  const [wasActiveOnly, setWasActiveOnly] = useState<boolean>(activeOnly);
  if (wasActiveOnly !== activeOnly) {
    setWasActiveOnly(activeOnly);
    if (revealCalm) setRevealCalm(false);
  }
  const sel = useMemo(
    () => selectGroupTopics({ ordered, hotKeys, extraShown, activeOnly: activeOnly && !revealCalm }),
    [ordered, hotKeys, extraShown, activeOnly, revealCalm],
  );
  const hasCalm: boolean = ordered.some((t: SnapshotTopic) => !hotKeys.has(t.key));
  const hasFooter: boolean = (activeOnly && !revealCalm && sel.hiddenCalmCount > 0)
    || sel.hiddenCount > 0
    || sel.isExpanded
    || (activeOnly && revealCalm && hasCalm);
  if (!leadWaitRow && !sel.shown.length && !hasFooter) return null;
  return (
    <div className="pl-hot">
      {leadWaitRow}
      {sel.shown.map((t: SnapshotTopic) => {
        const v: SelectedTopicView = views.get(t.key) ?? selectTopicView(t);
        const k: ToneKey = v.tone;
        const sec: number | null = (v.doing || v.stuck) && t.running?.started_at ? now - t.running.started_at : null;
        const calm: boolean = !hotKeys.has(t.key);
        return (
          <Link key={t.key} to={`/topics/${encodeURIComponent(t.key)}`} className={`pl-row${calm ? ' is-calm' : ''}`}>
            {v.live ? <Dot tone={k} /> : null}
            <TopicBadge number={t.number} />
            <span className="pl-tt">{t.title}</span>
            <span className={`pl-st short tone-${k}`}>{sec ? fmtDur(sec, false) : calm ? shortWhen(t.updated_at, now) : v.word}</span>
          </Link>
        );
      })}
      {activeOnly && !revealCalm && sel.hiddenCalmCount > 0 ? (
        <div className="pl-foot" data-testid="projects-card-hidden-calm">
          <span className="pl-foot-note">已隐藏 {sel.hiddenCalmCount} 个静默话题</span>
          <button type="button" className="pl-foot-btn" onClick={() => setRevealCalm(true)}>展开更早</button>
        </div>
      ) : sel.hiddenCount > 0 && !sel.isExpanded ? (
        <div className="pl-foot">
          <button
            type="button"
            className="pl-more-btn"
            data-testid="projects-card-more"
            onClick={() => setExtraShown(sel.nextExtra)}
          >
            更早的 {sel.hiddenCount} 个
          </button>
          {activeOnly && revealCalm && hasCalm ? (
            <button type="button" className="pl-foot-btn" onClick={() => { setExtraShown(0); setRevealCalm(false); }}>
              重新隐藏
            </button>
          ) : null}
        </div>
      ) : sel.isExpanded ? (
        <div className="pl-foot" data-testid="projects-card-foot">
          {sel.hiddenCount > 0 ? (
            <button
              type="button"
              className="pl-foot-btn"
              data-testid="projects-card-more"
              onClick={() => setExtraShown(sel.nextExtra)}
            >
              {sel.hiddenCount <= GROUP_EXPAND_STEP + 1
                ? `展开其余 ${sel.hiddenCount} 个`
                : `再展开 ${sel.nextStepCount} 个 · 还有 ${sel.hiddenCount}`}
            </button>
          ) : (
            <span className="pl-foot-note">已全部展开</span>
          )}
          <button
            type="button"
            className="pl-foot-btn"
            data-testid="projects-card-collapse"
            onClick={() => {
              setExtraShown(0);
              if (activeOnly && revealCalm) setRevealCalm(false);
            }}
          >
            {activeOnly && revealCalm ? '重新隐藏' : '收起'}
          </button>
        </div>
      ) : activeOnly && revealCalm && hasCalm ? (
        <div className="pl-foot">
          <span className="pl-foot-note">已显示本组静默话题</span>
          <button type="button" className="pl-foot-btn" onClick={() => { setExtraShown(0); setRevealCalm(false); }}>
            重新隐藏
          </button>
        </div>
      ) : null}
    </div>
  );
};

const ButlerCard: React.FC<{
  butlerTopic: SnapshotTopic | undefined;
  ordered: SnapshotTopic[];
  views: ReadonlyMap<string, SelectedTopicView>;
  hot: SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  qKeys: ReadonlySet<string>;
  liveOnline: boolean;
  now: number;
  launchOn: boolean;
  activeOnly: boolean;
}> = ({ butlerTopic, ordered, views, hot, hotKeys, qKeys, liveOnline, now, launchOn, activeOnly }) => {
  const allTones: ToneKey[] = ordered.map((t: SnapshotTopic) => (views.get(t.key) ?? selectTopicView(t, { qKeys, live: liveOnline })).tone);
  const counts: [ToneKey, number][] = toneCounts(allTones).filter(([k]) => k !== 'done');
  const last: number = Math.max(butlerTopic?.updated_at ?? 0, ...ordered.map((t: SnapshotTopic) => t.updated_at));
  const btRole = selectRoleActivity(butlerTopic, { qKeys, live: liveOnline });
  const hasPressing: boolean = hot.some((t: SnapshotTopic) => (views.get(t.key) ?? selectTopicView(t, { qKeys, live: liveOnline })).pressing);
  const pillTone: ToneKey = hasPressing
    ? 'waiting'
    : btRole.waiting
      ? 'waiting'
      : btRole.running
        ? 'running'
        : hot.length
          ? 'running'
          : 'idle';
  return (
    <section className="pl-card pl-butler" data-testid="projects-butler-card">
      <div className="pl-top">
        <Link to="/butler" className="pl-head">
          <div className="pl-l1">
            <span className="pl-bav"><RoleAvatar name="butler" size={22} /></span>
            <b className="pl-name">管家</b>
            <Pill tone={pillTone} />
          </div>
          <div className="pl-goal">独立话题与日常统筹</div>
          <div className="pl-meta">
            <ToneBar tones={allTones} />
            <span className="pl-counts">
              {ordered.length ? `${ordered.length} 个独立话题` : '还没有独立话题'}
              {counts.map(([k, n]) => <span key={k} className={`pl-n tone-${k}`}> · {n} {STATES[k].word}</span>)}
            </span>
            {last ? <span className="pl-when short">{shortWhen(last, now)}</span> : null}
          </div>
        </Link>
        {launchOn ? (
          <Link to="/new" className="pl-add" aria-label="在管家下开新话题" title="在管家下开新话题" data-testid="projects-butler-new-btn">
            <Plus aria-hidden="true" />
          </Link>
        ) : null}
      </div>
      <CardTopicList
        ordered={ordered}
        views={views}
        hotKeys={hotKeys}
        now={now}
        activeOnly={activeOnly}
      />
    </section>
  );
};

const ProjectCard: React.FC<{ x: View; now: number; snap: SnapshotResponse; canNew: boolean; activeOnly: boolean; desktop: boolean }> = ({ x, now, snap, canNew, activeOnly, desktop }) => {
  const { p, lead } = x;
  const brief: Brief = briefOf(p, snap, now);
  const base: string = `/projects/${encodeURIComponent(p.key)}`;
  const tones: ToneKey[] = x.topics.map((t: SnapshotTopic) => (x.views.get(t.key) ?? selectTopicView(t)).tone);
  const pill = projectPill(p, tones, lead);
  const counts: [ToneKey, number][] = toneCounts(tones).filter(([k]) => k !== 'done');
  const goal: string = projectNote(p);
  const canNewHere: boolean = canNew && selectProjectStatus(p).canCreateTopic;
  return (
    <section className="pl-card">
      <div className="pl-top">
        <Link to={base} className="pl-head">
          <div className="pl-l1">
            <span className="pl-bav"><RoleAvatar name={p.avatar} size={22} /></span>
            <b className="pl-name">{p.title}</b>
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
        <div className="pl-card-acts">
          <ProjectPinButton p={p} className="btn sm" />
          <ProjectLaneButton p={p} className="btn sm" />
          {canNewHere ? (
            <Link
              to={`/new?project=${encodeURIComponent(p.key)}`}
              className="pl-add"
              aria-label={`在专项 ${p.title} 下开新话题`}
              title={`在「${p.title}」下开新话题`}
              data-testid="projects-card-new-btn"
            >
              <Plus aria-hidden="true" />
            </Link>
          ) : null}
        </div>
      </div>
      {activeOnly ? null : desktop ? <BriefBlock b={brief} base={base} /> : <PhoneBriefBlock b={brief} base={base} />}
      <CardTopicList
        ordered={x.ordered}
        views={x.views}
        hotKeys={x.hotKeys}
        now={now}
        activeOnly={activeOnly}
        leadWaitRow={x.leadWait && lead ? (
          <Link to={base} className="pl-row">
            <Sparkles className="pl-lead" />
            <span className="pl-tt">负责人问你</span>
            <span className="pl-st short tone-waiting">{STATES.waiting.word}</span>
          </Link>
        ) : undefined}
      />
    </section>
  );
};

const ProjectsPage: React.FC = () => {
  const { data: snap } = useSnapshot();
  const liveOnline: boolean = useSnapshotLive();
  const launchCfg = useSettings().data?.data?.launch;
  const launchOn: boolean = !!launchCfg;
  const canProjectNew: boolean = launchOn && Boolean(launchCfg?.supports_project);
  const tidyData = useTidy().data;
  const tidyOn: boolean = !!tidyData;
  const now: number = useTick(30000);
  const [params, setParams] = useSearchParams();
  const [oldOpen, setOldOpen] = useState<boolean>(() => pref('projects.old', '1') === '1');
  const rawTab: string = params.get('tab') ?? 'all';
  const tab: ProjectsTab = rawTab === 'active' || rawTab === 'history' ? rawTab : 'all';
  const setTab = (next: ProjectsTab): void => {
    const sp = new URLSearchParams(params);
    if (next === 'all') sp.delete('tab');
    else sp.set('tab', next);
    setParams(sp, { replace: true });
  };
  const activeOnly: boolean = tab === 'active';
  const historyOnly: boolean = tab === 'history';
  const desktop: boolean = useIsDesktop();
  if (!snap) return null;
  const topics: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic');
  const qKeys: Set<string> = openQuestionKeys(snap);
  const foundAsks = asks(snap, now, tidyData);
  const stoppedKeys: Set<string> = stoppedSet(foundAsks);
  const projectIds = new Set<string>(snap.projects.map((p: SnapshotProject) => p.key));
  const viewOpts = { qKeys, stoppedKeys, now, live: liveOnline };
  const viewFor = (t: SnapshotTopic): SelectedTopicView => selectTopicView(t, viewOpts);
  const butlerTopic: SnapshotTopic | undefined = snap.butler_key ? snap.topics.find((t: SnapshotTopic) => t.key === snap.butler_key) : undefined;
  const butlerRole = selectRoleActivity(butlerTopic, { qKeys, live: liveOnline });
  const looseTopics: SnapshotTopic[] = topics
    .filter((t: SnapshotTopic) => (!t.project_key || !projectIds.has(t.project_key)) && !t.chat)
    .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByRecent(a, b, viewOpts));
  const looseViews = new Map<string, SelectedTopicView>(looseTopics.map((t: SnapshotTopic) => [t.key, viewFor(t)]));
  const looseHot: SnapshotTopic[] = looseTopics
    .filter((t: SnapshotTopic) => looseViews.get(t.key)?.live)
    .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByViewStatus(a, b, viewOpts));
  const looseHotKeys = new Set<string>(looseHot.map((t: SnapshotTopic) => t.key));
  const looseOrdered: SnapshotTopic[] = [...looseHot, ...looseTopics.filter((t: SnapshotTopic) => !looseHotKeys.has(t.key))];

  const views: View[] = snap.projects.map((p: SnapshotProject): View => {
    const own: SnapshotTopic[] = topics
      .filter((t: SnapshotTopic) => t.project_key === p.key)
      .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByRecent(a, b, viewOpts));
    const ownViews = new Map<string, SelectedTopicView>(own.map((t: SnapshotTopic) => [t.key, viewFor(t)]));
    const vOf = (t: SnapshotTopic): SelectedTopicView => ownViews.get(t.key) as SelectedTopicView;
    const hot: SnapshotTopic[] = own
      .filter((t: SnapshotTopic) => vOf(t).live)
      .sort((a: SnapshotTopic, b: SnapshotTopic) => compareTopicsByViewStatus(a, b, viewOpts));
    const hotKeys = new Set<string>(hot.map((t: SnapshotTopic) => t.key));
    const ordered: SnapshotTopic[] = [...hot, ...own.filter((t: SnapshotTopic) => !hotKeys.has(t.key))];
    const lead: SnapshotTopic | undefined = leadOf(snap, p);
    const leadRole = selectRoleActivity(lead, { qKeys, live: liveOnline });
    const waitN: number = hot.filter((t: SnapshotTopic) => vOf(t).pressing).length + (leadRole.waiting ? 1 : 0);
    return {
      p,
      topics: own,
      views: ownViews,
      hot,
      ordered,
      hotKeys,
      lead,
      leadWait: leadRole.waiting,
      leadLive: leadRole.live,
      last: Math.max(p.updated_at, lead ? lead.updated_at : 0, ...own.map((t: SnapshotTopic) => t.updated_at)),
      steady: selectProjectSteadyAt(p, lead, own, viewOpts),
      // 护栏停住的专项自己就是一件停住了（要你处理），排最前
      rank: waitN || isHalted(p) ? 0 : hot.length || leadRole.live ? 1 : 2,
    };
  });
  const quiet = (x: View): boolean => {
    const st = selectProjectStatus(x.p);
    return x.rank === 2 && (st.closed || st.ownerStopped || now - x.last > QUIET_DAYS * 86400);
  };
  const byPinDesc = (a: View, b: View): number => {
    const pa = a.p.pinned_at ?? 0;
    const pb = b.p.pinned_at ?? 0;
    if (pa !== pb) return pb - pa;
    return 0;
  };
  const live: View[] = views.filter((x: View) => !quiet(x)).sort((a: View, b: View) => byPinDesc(a, b) || a.rank - b.rank || b.steady - a.steady || a.p.key.localeCompare(b.p.key));
  const old: View[] = views.filter(quiet).sort((a: View, b: View) => byPinDesc(a, b) || b.last - a.last || a.p.key.localeCompare(b.p.key));
  const act: number = live.filter((x: View) => x.rank === 0).length;
  // 与侧栏「只看活跃」同一套计数（含所有活跃普通话题 + 在跑/排队/等你的专项负责人）
  const totalLiveTopics: number = countScopeLive({
    scope: 'all',
    looseLive: looseHot.length,
    allTopicLive: topics.filter((t: SnapshotTopic) => viewFor(t).live).length,
    projects: views.map((x: View) => ({ key: x.p.key, topicLive: x.hot.length, leadLive: x.leadLive })),
  });
  const sub: string = views.length
    ? `${views.length} 个${old.length ? `（含历史 ${old.length}）` : ''}${act ? ` · ${act} 个要你处理` : ''}`
    : '';
  const showButlerCard: boolean = !historyOnly && Boolean(snap.butler_key) && (!activeOnly || looseHot.length > 0 || butlerRole.live);
  const canPinProject: boolean = useCanPinProject();
  const canSwitchLane: boolean = useCanLaneProject();
  void canPinProject;
  const visibleLive: View[] = historyOnly ? [] : (activeOnly ? live.filter((x: View) => x.hot.length > 0 || x.rank < 2) : live);
  const mainLaneProjects: View[] = canSwitchLane ? visibleLive.filter((x: View) => x.p.lane !== 'side') : visibleLive;
  const sideLaneProjects: View[] = canSwitchLane ? visibleLive.filter((x: View) => x.p.lane === 'side') : [];
  const activeEmpty: boolean = activeOnly && !showButlerCard && visibleLive.length === 0;
  const toggleOld = (): void => {
    setPref('projects.old', oldOpen ? '0' : '1');
    setOldOpen(!oldOpen);
  };
  const segControl: React.ReactNode = (
    <div className="pl-seg" role="group" aria-label="视图切换" data-testid="projects-active-toggle">
      <button
        type="button"
        className={tab === 'all' ? 'on' : ''}
        aria-pressed={tab === 'all'}
        data-testid="projects-filter-all"
        onClick={() => setTab('all')}
      >
        全部
      </button>
      <button
        type="button"
        className={activeOnly ? 'on' : ''}
        aria-pressed={activeOnly}
        data-testid="projects-filter-active"
        onClick={() => setTab(activeOnly ? 'all' : 'active')}
      >
        只看活跃 {totalLiveTopics}
      </button>
      {old.length > 0 || historyOnly ? (
        <button
          type="button"
          className={historyOnly ? 'on' : ''}
          aria-pressed={historyOnly}
          data-testid="projects-filter-history"
          onClick={() => setTab(historyOnly ? 'all' : 'history')}
        >
          历史专项 {old.length}
        </button>
      ) : null}
    </div>
  );
  const headRight: React.ReactNode = desktop ? (
    <div className="pl-head-acts">
      {segControl}
      {tidyOn ? <TidyButton compact /> : null}
    </div>
  ) : tidyOn ? (
    <div className="pl-head-acts">
      <TidyButton compact />
    </div>
  ) : undefined;
  return (
    <>
      <Head title="专项" sub={sub || undefined} back={desktop ? undefined : '/lobby'} right={headRight} />
      <div className="scroll pl-page" style={{ '--tw': topics.reduce((most: number, t: SnapshotTopic) => Math.max(most, t.number ? String(t.number).length + 1 : 0), 4) } as React.CSSProperties}>
        <div className="pl-col">
          {!desktop ? <div className="pl-mob-seg">{segControl}</div> : null}
          {historyOnly ? (
            old.length > 0 ? (
              <section className="pl-old open pl-old-solo" aria-label="历史专项" data-testid="projects-history-list">
                {old.map((x: View) => <HistoryProjectRow key={x.p.key} x={x} now={now} />)}
              </section>
            ) : (
              <div className="pl-empty" data-testid="projects-history-empty">
                <p>当前没有历史专项</p>
                <button type="button" className="btn sm" onClick={() => setTab('all')}>查看全部</button>
              </div>
            )
          ) : (
            <>
              {showButlerCard ? (
                <ButlerCard
                  butlerTopic={butlerTopic}
                  ordered={looseOrdered}
                  views={looseViews}
                  hot={looseHot}
                  hotKeys={looseHotKeys}
                  qKeys={qKeys}
                  liveOnline={liveOnline}
                  now={now}
                  launchOn={launchOn}
                  activeOnly={activeOnly}
                />
              ) : null}
              {!views.length && !activeOnly ? (
                <p className="pl-empty">{tidyOn ? '还没有专项。向管家交代长期任务会自动建立专项，也可点击右上角「整理」归类现有话题。' : '还没有专项。向管家交代长期任务会自动建立专项。'}</p>
              ) : null}
              {canSwitchLane && (mainLaneProjects.length > 0 || sideLaneProjects.length > 0) ? (
                <>
                  {mainLaneProjects.length > 0 ? (
                    <section className="pl-lane-sec" aria-label="主线专项" data-testid="projects-lane-main">
                      <h3 className="pl-lane-hd is-main">
                        <span>主线专项</span>
                        <em>{mainLaneProjects.length}</em>
                      </h3>
                      {mainLaneProjects.map((x: View) => <ProjectCard key={x.p.key} x={x} now={now} snap={snap} canNew={canProjectNew} activeOnly={activeOnly} desktop={desktop} />)}
                    </section>
                  ) : null}
                  {sideLaneProjects.length > 0 ? (
                    <section className="pl-lane-sec" aria-label="副线专项" data-testid="projects-lane-side">
                      <h3 className="pl-lane-hd is-side">
                        <span>副线专项</span>
                        <em>{sideLaneProjects.length}</em>
                      </h3>
                      {sideLaneProjects.map((x: View) => <ProjectCard key={x.p.key} x={x} now={now} snap={snap} canNew={canProjectNew} activeOnly={activeOnly} desktop={desktop} />)}
                    </section>
                  ) : null}
                </>
              ) : (
                visibleLive.map((x: View) => <ProjectCard key={x.p.key} x={x} now={now} snap={snap} canNew={canProjectNew} activeOnly={activeOnly} desktop={desktop} />)
              )}
              {activeEmpty ? (
                <div className="pl-empty" data-testid="projects-active-empty">
                  <p>当前没有活跃话题</p>
                  <button type="button" className="btn sm" onClick={() => setTab('all')}>查看全部</button>
                </div>
              ) : null}
              {!activeOnly && old.length ? (
                <section className={`pl-old${oldOpen || live.length === 0 ? ' open' : ''}`} data-testid="projects-history-section">
                  <div className="pl-old-bar">
                    <button
                      type="button"
                      className="pl-oldh"
                      onClick={toggleOld}
                      aria-expanded={oldOpen || live.length === 0}
                      data-testid="projects-history-toggle"
                    >
                      <ChevronRight aria-hidden="true" />
                      <span>历史专项</span>
                      <em>{old.length}</em>
                    </button>
                    <button
                      type="button"
                      className="pl-old-solo-btn short"
                      data-testid="projects-history-solo-btn"
                      onClick={() => setTab('history')}
                    >
                      只看历史 ›
                    </button>
                  </div>
                  {oldOpen || live.length === 0
                    ? old.map((x: View) => <HistoryProjectRow key={x.p.key} x={x} now={now} />)
                    : null}
                </section>
              ) : null}
            </>
          )}
        </div>
      </div>
    </>
  );
};

export default ProjectsPage;
