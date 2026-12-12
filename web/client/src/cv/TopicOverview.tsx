import React, { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { AlertTriangle, Check, Columns2, ExternalLink, Loader2 } from 'lucide-react';
import type { PlanItem, SnapshotProject, SnapshotTopic, TopicProgress, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot, useSnapshotLive, useTurns, useWebOps } from '@client/src/hooks/use-workbench';
import { canPreviewArtifact } from './artifactModel';
import { ArtifactFileIcon } from './ArtifactIcon';
import { openArtifactInSplit, openArtifactPreview } from './artifactStore';
import { registerArtifactMeta } from './docCache';
import { artifactDocPath, artifactRefKey } from './docRoute';
import { useSplitViewport } from './splitLayout';
import './artifacts.css';
import { DraftLines, LaterLine, useHasRevisit } from './LaterBits';
import { BgCommandList, useHasBgCommands } from './BgCommandBits';
import { useTick } from './ui';
import {
  isFailedTurn,
  isRunningTurn,
  isWaitingTurn,
  openQuestionKeys,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { fmtDur, shortWhen } from './format';
import { TopicMemory } from './MemoryPanel';
import { RAIL_TABS, RAIL_TAB_KEY, changes, deliverables, readTab, tabCount, type ChangeRow, type Deliverable, type FileVersion, type RailTab } from './railTabs';
import { MemoryList, useV43TopicEntries } from './MemoryList';
import { briefOf } from './memoryCenter';
import { etaText, isHelperTurn, lastAgent, liveProgressNote, topicGoal } from './topicText';

/** 一个话题此刻的进度：v4 的 progress 优先，没有就从 v3 的 plan / steps 和轮次里凑 */
interface ProgressView {
  topic: SnapshotTopic | undefined;
  progress: TopicProgress | undefined;
  plan: PlanItem[];
  done: number;
  total: number;
  live: TurnView | undefined;
  last: TurnView | undefined;
  failed: boolean;
  /** 这一轮在等你答题：没在跑，也没结束 */
  waiting: boolean;
  /** 停住的还在看板上（要你处理）；看板不列了就是“已停止”，灰着 */
  pressing: boolean;
  turns: TurnView[];
}

function useProgressView(topicKey: string): ProgressView {
  const { data } = useTurns(topicKey);
  const { data: snap } = useSnapshot();
  const qKeys: Set<string> = openQuestionKeys(snap);
  const topic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === topicKey) ?? (data?.topic as SnapshotTopic | undefined);
  const topicView = topic ? selectTopicView(topic, { qKeys }) : null;
  // v31：协助方答咨询的那几行不算这个话题自己的进度和结论（它自己的“有结果”和最近交付不变）
  const turns: TurnView[] = (data?.turns ?? []).filter((t: TurnView) => !isHelperTurn(t));
  const agents: TurnView[] = turns.filter((t: TurnView) => t.role !== 'owner' && t.role !== 'event');
  const live: TurnView | undefined = agents.find(isRunningTurn);
  const last: TurnView | undefined = lastAgent(turns);
  const withPlan: TurnView | undefined = live?.plan?.length ? live : [...agents].reverse().find((t: TurnView) => t.plan?.length);
  const plan: PlanItem[] = withPlan?.plan ?? [];
  const progress: TopicProgress | undefined = topic?.progress ?? (data?.topic as SnapshotTopic | undefined)?.progress;
  const total: number = progress?.plan_total ?? plan.length;
  const done: number = progress?.plan_total ? (progress.plan_done ?? 0) : plan.filter((p: PlanItem) => p.state === 'done').length;
  const failed: boolean = !live && isFailedTurn(last?.status);
  const waiting: boolean = !live && (isWaitingTurn(last?.status) || Boolean(topicView?.waiting));
  const pressing: boolean = !topic || selectStopPressing(topic);
  return { topic, progress, plan, done, total, live, last, failed, waiting, pressing, turns };
}

/** 进度条的样子：在跑的画当前一段，停住的画红，结束了的没做的一律灰 */
type SegState = 'live' | 'failed' | 'ended';
function segState(v: Pick<ProgressView, 'live' | 'failed' | 'pressing'>): SegState {
  return v.live ? 'live' : v.failed && v.pressing ? 'failed' : 'ended';
}

/** 右栏的大字：在跑、做满了写“步骤 5 / 8”；没做满就结束了要说清，免得以为还在跑 */
function stepsHeadline(v: Pick<ProgressView, 'live' | 'failed' | 'waiting' | 'pressing' | 'done' | 'total'>): string {
  if (v.live || v.waiting || v.done >= v.total) return `步骤 ${v.done} / ${v.total}`;
  if (v.failed) return `做到 ${v.done}/${v.total} 步${v.pressing ? '停住了' : '已停止'}`;
  return `做到 ${v.done}/${v.total} 步就结束了`;
}

/** 分段线：做完的绿；在跑的下一段蓝，停住的下一段红；已经结束的，没做的一律灰（T550 P1-3） */
export const SegBar: React.FC<{ done: number; total: number; state: SegState; className?: string }> = ({ done, total, state, className }) => {
  if (total <= 0) return null;
  const n: number = Math.min(total, 12);
  const on: number = Math.round((Math.min(done, total) / total) * n);
  const next: string = state === 'live' ? 'cur' : state === 'failed' ? 'cur fail' : '';
  return (
    <div className={`a-seg${className ? ` ${className}` : ''}`} role="img" aria-label={`步骤 ${done} / ${total}`}>
      {Array.from({ length: n }).map((_, i: number) => (
        <i key={i} className={i < on ? 'on' : i === on && done < total ? next : ''} />
      ))}
    </div>
  );
};

/** 话题页顶部轻提示带：不再常驻重复截断的「目标 + 最新结论 + 现在」大框卡；
 *  仅当话题有活跃本机长命令、到点回来看或显式开启只读代发草稿时露一条轻巧无框提示带，无则零占位。 */
export const TopicOverview: React.FC<{ topicKey: string; mobile?: boolean; showDrafts?: boolean }> = ({ topicKey, mobile, showDrafts = false }) => {
  const { data } = useTurns(topicKey);
  const { data: snap } = useSnapshot();
  const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === topicKey) ?? (data?.topic as SnapshotTopic | undefined);
  const hasBg: boolean = useHasBgCommands(t);
  const hasRevisit: boolean = useHasRevisit(t);
  const hasDrafts: boolean = Boolean(showDrafts && t?.owner_send?.length);
  if (!t || (!hasBg && !hasRevisit && !hasDrafts)) return null;
  return (
    <section
      className={`topic-wait-strip${mobile ? ' m' : ''}`}
      aria-label="在等什么"
      data-testid="topic-wait-strip"
    >
      {hasBg || hasRevisit ? <div className="ov2-later-head">在等什么</div> : null}
      <BgCommandList t={t} />
      <LaterLine t={t} />
      {hasDrafts ? <DraftLines drafts={t.owner_send} /> : null}
    </section>
  );
};

/** 手机：右栏变成总览下面的一条分段线（同步来自快照，避免异步记忆回填把对话整块顶下去导致首屏位移） */
export const MobileProgress: React.FC<{ topicKey: string }> = ({ topicKey }) => {
  const v: ProgressView = useProgressView(topicKey);
  if (v.total <= 0) return null;
  return <SegBar done={v.done} total={v.total} state={segState(v)} className="a-mprog" />;
};

/** 手机与窄屏的话题记忆块：放在对话流末尾渲染，异步加载完成时不会推动上方已绘制的消息产生布局位移 */
export const MobileTopicMemory: React.FC<{ topicKey: string }> = ({ topicKey }) => {
  const { data } = useTurns(topicKey);
  const [later, setLater] = useState<boolean>(false);
  useEffect(() => {
    const id: number = window.requestAnimationFrame(() => setLater(true));
    return () => window.cancelAnimationFrame(id);
  }, []);
  const v43 = useV43TopicEntries(topicKey, later);
  if (Array.isArray(v43)) {
    return briefOf(v43).total > 0 ? <div className="a-mobmem"><MemoryList entries={v43} scope="topics" /></div> : null;
  }
  return data?.memory?.length ? <div className="a-mobmem"><TopicMemory topicKey={topicKey} items={data.memory} /></div> : null;
};

/** 右栏只放进度：步骤清单、预计还要多久，加所在专项（“最近动静”和时间线重复，夜航 v2 去掉） */

/** 右栏的「交付物」：各轮的产物按文件归在一起，标第几版和时间；支持 artifact_fetch 时最新版本走页内预览，历史旧版本有飞书链接时保持云空间原链查看历史快照 */
const FilesPanel: React.FC<{ files: Deliverable[]; topicKey: string }> = ({ files, topicKey }) => {
  const desktop: boolean = useIsDesktop();
  const topNav = useNavigate();
  const ops: readonly string[] | undefined = useWebOps();
  const { viewportWidth } = useSplitViewport();

  if (!files.length) return <p className="a-note">这个话题还没有登记产物。</p>;

  const openVersion = (
    e: React.MouseEvent,
    name: string,
    ver: FileVersion,
    forceSplit = false,
  ): void => {
    const jobId: string = ver.job_id !== null && ver.job_id !== undefined ? String(ver.job_id) : '';
    if (!topicKey || !jobId) return;
    const item = { name, key: ver.key, link: ver.link, size: ver.size };
    if (forceSplit || (desktop && e.altKey)) {
      e.preventDefault();
      e.stopPropagation();
      openArtifactInSplit({ topicKey, jobId, item, desktop, viewportWidth, navigate: topNav });
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    openArtifactPreview({ topicKey, jobId, item, desktop, viewportWidth, navigate: topNav });
  };

  return (
    <ul className="a-rfiles">
      {files.map((f: Deliverable) => {
        const v: FileVersion = f.versions[0];
        const ver: string = `v${f.versions.length} · 第 ${v.round} 轮${v.at ? ` · ${shortWhen(v.at)}` : ''}`;
        const jobId: string = v.job_id !== null && v.job_id !== undefined ? String(v.job_id) : '';
        const previewable: boolean = Boolean(topicKey) && canPreviewArtifact({ name: f.name, key: v.key }, jobId, ops);
        const refKey: string = previewable ? artifactRefKey({ name: f.name, key: v.key }) : '';
        const previewPath: string = previewable && refKey ? artifactDocPath(topicKey, jobId, refKey) : '';

        return (
          <li key={f.name}>
            {previewable && previewPath ? (
              <div className="a-rf-top">
                <a
                  href={previewPath}
                  className="a-rf-main"
                  data-testid="rail-artifact-preview-link"
                  title={desktop ? `页内预览 ${f.name}（Alt + 点击右侧分屏）` : `页内预览 ${f.name}`}
                  onPointerDown={() => {
                    registerArtifactMeta(topicKey, jobId, refKey, {
                      name: f.name,
                      link: v.link,
                      size: v.size,
                    });
                  }}
                  onClick={(e: React.MouseEvent<HTMLAnchorElement>) => {
                    if (e.button !== 0 || e.ctrlKey || e.shiftKey || e.metaKey) return;
                    openVersion(e, f.name, v);
                  }}
                >
                  <ArtifactFileIcon name={f.name} className="a-rf-fi" />
                  <b>{f.name}</b>
                </a>
                <span className="afiles-acts">
                  {desktop ? (
                    <button
                      type="button"
                      className="afiles-ibtn"
                      data-testid="rail-artifact-split-btn"
                      aria-label={`在右侧分屏打开 ${f.name}`}
                      title="在右侧分屏打开（Alt + 点击）"
                      onClick={(e: React.MouseEvent<HTMLButtonElement>) => openVersion(e, f.name, v, true)}
                    >
                      <Columns2 strokeWidth={1.6} aria-hidden="true" />
                    </button>
                  ) : null}
                  {v.link ? (
                    <a
                      href={v.link}
                      target="_blank"
                      rel="noreferrer"
                      className="afiles-ibtn"
                      aria-label={`在飞书云空间打开 ${f.name}`}
                      title={`在飞书云空间打开 ${f.name}`}
                    >
                      <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                    </a>
                  ) : null}
                </span>
              </div>
            ) : (
              v.link ? <a href={v.link} target="_blank" rel="noreferrer"><b>{f.name}</b></a> : <b>{f.name}</b>
            )}
            <span>{v.uploading ? `${ver} · 上传中` : v.error ? `${ver} · 没传上` : ver}</span>
            {f.versions.length > 1 ? (
              <span className="a-rolder">
                {f.versions.slice(1, 4).map((o: FileVersion, i: number) => {
                  const verNum: number = f.versions.length - 1 - i;
                  return o.link
                    ? (
                      <a
                        key={i}
                        href={o.link}
                        target="_blank"
                        rel="noreferrer"
                        title={`在飞书云空间查看 ${f.name} v${verNum} 历史快照`}
                      >
                        v{verNum}
                      </a>
                    )
                    : <em key={i}>v{verNum}</em>;
                })}
              </span>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
};

/** 右栏的「改动」：写了交付的那几轮（提交、部署、自检），新的在前（U33） */
const ChangesPanel: React.FC<{ rows: ChangeRow[] }> = ({ rows }) =>
  rows.length ? (
    <ul className="a-rfiles">
      {rows.map((r: ChangeRow) => (
        <li key={r.round}>
          <b>第 {r.round} 轮{r.at ? ` · ${shortWhen(r.at)}` : ''}</b>
          <span>{r.bits.join(' · ')}</span>
        </li>
      ))}
    </ul>
  ) : <p className="a-note">这个话题还没有提交或部署。</p>;

export const ProgressRail: React.FC<{ topicKey: string }> = ({ topicKey }) => {
  const v: ProgressView = useProgressView(topicKey);
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const { data } = useTurns(topicKey);
  const v43 = useV43TopicEntries(topicKey);
  const now: number = useTick(v.live ? 1000 : 30000);
  const t: SnapshotTopic | undefined = v.topic;
  const p: TopicProgress | undefined = v.progress;
  const goal: string = t ? topicGoal(t, v.turns) : '';
  const project: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === t?.project_key);
  const eta: string = etaText(p?.eta_seconds);
  // 进度说明：可能卡住、在等命令、这步比平均慢只在 live 态计算，boot 缓存态不亮假警报
  const note = v.live ? liveProgressNote(p, now, snapLive) : { text: '', stuck: false };
  const stuck: boolean = note.stuck;
  const turns: TurnView[] = useMemo(() => data?.turns ?? [], [data?.turns]);
  const files: Deliverable[] = useMemo(() => deliverables(turns), [turns]);
  const changed: ChangeRow[] = useMemo(() => changes(turns), [turns]);
  // 页签写进链接（?rail=，T1253）：刷新、分享、卡片直达回到同一个页签；链接里没写时用这台浏览器上次看的
  const [params, setParams] = useSearchParams();
  const [saved, setSaved] = useState<RailTab>(() => {
    try { return readTab(window.localStorage.getItem(RAIL_TAB_KEY)); } catch { return 'progress'; }
  });
  const linked: string | null = params.get('rail');
  const tab: RailTab = linked ? readTab(linked) : saved;
  const pick = (k: RailTab): void => {
    setSaved(k);
    try { window.localStorage.setItem(RAIL_TAB_KEY, k); } catch { /* 存不了就只记在这一页 */ }
    const next: URLSearchParams = new URLSearchParams(params);
    next.set('rail', k);
    setParams(next, { replace: true });
  };
  return (
    <aside className="a-rail" aria-label="进度">
      {goal ? (
        <div className="a-rgoal" data-testid="topic-drawer-goal">
          <span className="a-rgoal-l">目标</span>
          <p className="a-rgoal-t">{goal}</p>
        </div>
      ) : null}
      <div className="a-rtabs" role="tablist" aria-label="右栏">
        {RAIL_TABS.map((x) => {
          const n: string = tabCount(x.key, files.length, changed.length);
          return (
            <button key={x.key} type="button" role="tab" aria-selected={tab === x.key} className={tab === x.key ? 'on' : ''} onClick={() => pick(x.key)}>
              {x.label}{n ? <i>{n}</i> : null}
            </button>
          );
        })}
      </div>
      {tab === 'files' ? <FilesPanel files={files} topicKey={topicKey} /> : tab === 'changes' ? <ChangesPanel rows={changed} /> : (
      <>
      {v.total > 0 ? (
        <>
          <div className="a-rbig">
            <b>{stepsHeadline(v)}</b>
            {eta ? <span>预计{v.failed ? '继续后' : ''}{eta}</span> : v.live?.started_at ? <span>本轮已跑 {fmtDur(now - v.live.started_at, false)}</span> : null}
          </div>
          <SegBar done={v.done} total={v.total} state={segState(v)} />
        </>
      ) : (
        <div className="a-rbig">
          {/* 停住的跟看板走：点过不管了、看板不列了是灰的已停止，和页头、结论带一个说法 */}
          {/* 在做时不再写“在做”两个字（页头胶囊和输入框上沿的运行胶囊已经说了，T1253）：大字写这一轮跑了多久 */}
          <b>{v.live ? (v.live.started_at ? `本轮已跑 ${fmtDur(now - v.live.started_at, false)}` : '刚开始') : t ? selectTopicView(t, { qKeys: openQuestionKeys(snap), live: snapLive }).word : ''}</b>
          {!v.live && eta ? <span>预计{eta}</span> : null}
        </div>
      )}
      {note.text ? <p className={note.stuck ? 'a-stuck' : 'a-slow'}>{note.text}</p> : null}
      {v.plan.length ? (
        <ol className="a-steps">
          {v.plan.map((s: PlanItem, i: number) => {
            const cur: boolean = s.state === 'doing';
            const fail: boolean = cur && v.failed;
            return (
              <li key={i} className={`a-st ${s.state === 'done' ? 'done' : fail ? 'fail' : cur ? 'cur' : 'todo'}`}>
                <span className="a-smk">
                  {s.state === 'done' ? <Check /> : fail ? <AlertTriangle /> : cur ? <Loader2 className="spin" /> : <i className="a-hole" />}
                </span>
                <span className="a-sn">
                  {s.title}
                  {fail ? <em>出错，待继续</em> : cur ? <em>{stuck ? '可能卡住' : '在做'}</em> : null}
                </span>
              </li>
            );
          })}
        </ol>
      ) : null}
      {project ? (
        <>
          <h3>所在专项</h3>
          <Link className="a-rproj" to={`/projects/${encodeURIComponent(project.key)}`}>
            <b>{project.title}</b>
            <span>
              {project.counts.topics} 个话题
              {project.counts.waiting ? ` · ${project.counts.waiting} 等你` : ''}
              {project.counts.running ? ` · ${project.counts.running} 在做` : ''}
            </span>
          </Link>
        </>
      ) : null}
      {!v.total && !project ? <p className="a-note">这个话题还没有进度数据。</p> : null}
      {Array.isArray(v43) ? (v43.length ? <MemoryList entries={v43} scope="topics" /> : null) : <TopicMemory topicKey={topicKey} items={data?.memory} />}
      </>
      )}
    </aside>
  );
};
