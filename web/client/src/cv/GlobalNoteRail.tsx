/**
 * 工作区级唯一右侧辅助栏（GlobalNoteRail，方案 A v2）：
 * - 挂在 Shell.tsx 的 .ws-body 内与 .sp-stage 同级，合入「笔记」与「进度与产物」两个页签，消除桌面双侧抽屉互撞；
 * - 默认跟随当前聚焦分屏格的话题/专项，支持一键「锁定当前对象」、520/640px 宽度切换与三档像素自适应（停靠 / 浮层降级）；
 * - 停靠态按 Esc 不关；浮层降级态按 Esc 逐层关且阻断冒泡，不误停后台运行中的 Agent；
 * - 笔记页签支持一键「摊开为独立分屏格」，降格关闭全局栏并升格为 WorkTab(kind='doc') 独立分屏窗格。
 */
import React, { useEffect, useMemo } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeftRight, Columns2, Pin, PinOff, X } from 'lucide-react';
import type { NoteScope, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useSnapshot, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { Segmented } from '@/components/ui/tabs';
import { IconButton } from '@/components/ui/button';
import { isLeftGroup, topicAllows } from './groups';
import { watchEscapeDismiss } from './popDismiss';
import { useCollapsed } from './store';
import { noteDocKey, parseDocKey } from './docRoute';
import { ProgressRail } from './TopicOverview';
import { TopicBadge } from './RoleAvatar';
import { selectTopicView } from './topicSelectors';
import {
  focusedPaneOf,
  MIN_SPLIT_VIEWPORT_W,
  openTargetBeside,
  openTargetInGroup,
  openWorkTabPermanent,
  paneTargetPath,
  parsePaneTarget,
  rootSplitDirOf,
  usePaneLayout,
  useSplitViewport,
  visiblePanesOf,
  type PaneTarget,
} from './splitLayout';
import {
  computeGlobalNoteRailLayout,
  isNotesSupported,
  isProjectNoteEnded,
  type GlobalNoteRailLayout,
} from './noteModel';
import {
  setGlobalNoteRailOpen,
  setGlobalNoteTarget,
  setGlobalRightRailTab,
  toggleNoteFollowMode,
  toggleNoteWidthPreset,
  useGlobalNoteRailState,
  useNoteScopeForTopic,
  type NoteTargetRef,
  type RightRailTab,
} from './noteStore';
import { NoteBody } from './NoteBody';
import './notes.css';

function resolveFocusedTargetFromPane(
  target: PaneTarget | null,
  snap: SnapshotResponse | undefined,
): NoteTargetRef | null {
  if (!target) return null;
  if (target.kind === 'topic') {
    const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === target.key);
    return {
      scope: 'topic',
      key: target.key,
      topicKey: target.key,
      projectKey: t?.project_key,
    };
  }
  if (target.kind === 'project') {
    return {
      scope: 'project',
      key: target.key,
      projectKey: target.key,
    };
  }
  if (target.kind === 'doc') {
    const parsed = parseDocKey(target.key);
    if (parsed?.docKind === 'note') {
      if (parsed.scope === 'project') {
        return { scope: 'project', key: parsed.targetKey, projectKey: parsed.targetKey, fixedScope: 'project' };
      }
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === parsed.targetKey);
      return {
        scope: 'topic',
        key: parsed.targetKey,
        topicKey: parsed.targetKey,
        projectKey: t?.project_key,
        fixedScope: 'topic',
      };
    }
    if (parsed?.docKind === 'canvas' || parsed?.docKind === 'artifact') {
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === parsed.topicKey);
      return {
        scope: 'topic',
        key: parsed.topicKey,
        topicKey: parsed.topicKey,
        projectKey: t?.project_key,
      };
    }
  }
  return null;
}

const ProjectProgressSummary: React.FC<{ project: SnapshotProject; snap: SnapshotResponse | undefined }> = ({ project, snap }) => {
  const { topics, stoppedCount } = useMemo(() => {
    const all: SnapshotTopic[] = (snap?.topics ?? [])
      .filter((t: SnapshotTopic) => t.kind === 'topic' && t.project_key === project.key);
    const stopped: number = all.filter((t: SnapshotTopic) => selectTopicView(t).tone === 'stopped').length;
    const recent: SnapshotTopic[] = [...all]
      .sort((a: SnapshotTopic, b: SnapshotTopic) => (b.updated_at ?? 0) - (a.updated_at ?? 0))
      .slice(0, 12);
    return { topics: recent, stoppedCount: stopped };
  }, [snap?.topics, project.key]);
  return (
    <div className="a-rail gnr-proj-prog" data-testid="project-progress-rail">
      {project.goal ? (
        <div className="a-rgoal">
          <span className="a-rgoal-l">目标</span>
          <p className="a-rgoal-t">{project.goal}</p>
        </div>
      ) : null}
      <div className="a-rbig">
        <b>{project.counts.topics} 个话题</b>
        <span>
          {[
            project.counts.waiting ? `${project.counts.waiting} 等你` : '',
            project.counts.running ? `${project.counts.running} 在做` : '',
            stoppedCount ? `${stoppedCount} 停住了` : '',
          ].filter(Boolean).join(' · ') || '当前平稳'}
        </span>
      </div>
      {topics.length ? (
        <ul className="a-rfiles">
          {topics.map((t: SnapshotTopic) => (
            <li key={t.key}>
              <Link to={`/topics/${encodeURIComponent(t.key)}`} className="gnr-proj-topic">
                <TopicBadge number={t.number} />
                <b>{t.title}</b>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="a-note">这个专项下还没有子话题。</p>
      )}
      <div className="gnr-proj-foot">
        <Link to={`/projects/${encodeURIComponent(project.key)}/brief`} className="btn sm">
          打开专项简报与文件
        </Link>
      </div>
    </div>
  );
};

export const GlobalNoteRail: React.FC<{ hidden?: boolean }> = ({ hidden = false }) => {
  const { open, railTab, followMode, activeTarget, widthPreset } = useGlobalNoteRailState();
  const split = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const userSideCollapsed: boolean = useCollapsed();
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);

  const visiblePanes = useMemo(
    () => visiblePanesOf(split, viewportWidth),
    [split, viewportWidth],
  );

  const focusedPaneTarget: PaneTarget | null = useMemo(() => {
    if (visiblePanes.length > 1) {
      return focusedPaneOf(split).target;
    }
    return parsePaneTarget(loc.pathname, loc.search, loc.hash) ?? focusedPaneOf(split).target;
  }, [visiblePanes.length, split, loc.pathname, loc.search, loc.hash]);

  const focusedNoteTarget: NoteTargetRef | null = useMemo(
    () => resolveFocusedTargetFromPane(focusedPaneTarget, snap),
    [focusedPaneTarget, snap],
  );

  useEffect(() => {
    if (!open || hidden || followMode !== 'auto' || !focusedNoteTarget) return;
    setGlobalNoteTarget(focusedNoteTarget);
  }, [open, hidden, followMode, focusedNoteTarget]);

  const effectiveTarget: NoteTargetRef | null = followMode === 'auto'
    ? (focusedNoteTarget ?? activeTarget)
    : (activeTarget ?? focusedNoteTarget);

  const layout: GlobalNoteRailLayout = useMemo(
    () => computeGlobalNoteRailLayout({
      viewportWidth,
      visiblePaneCount: visiblePanes.length,
      split2Dir: rootSplitDirOf(split.root),
      widthPreset,
      userSideCollapsed,
    }),
    [viewportWidth, visiblePanes.length, split.root, widthPreset, userSideCollapsed],
  );

  // 停靠态按 Esc 不关；仅工作区浮层降级态（<1308px 或三四分屏）经 popDismiss 共享栈逐层关闭并阻断冒泡到 window
  useEffect(() => {
    if (!open || hidden || !layout.closeOnEscape) return undefined;
    return watchEscapeDismiss({
      onClose: () => setGlobalNoteRailOpen(false),
      stopPropagation: true,
    });
  }, [open, hidden, layout.closeOnEscape]);

  const topicKeyForScope: string = effectiveTarget?.topicKey ?? (effectiveTarget?.scope === 'topic' ? effectiveTarget.key : '');
  const topicObj: SnapshotTopic | undefined = topicKeyForScope
    ? snap?.topics.find((t: SnapshotTopic) => t.key === topicKeyForScope)
    : undefined;
  const projectKey: string = effectiveTarget?.scope === 'project'
    ? effectiveTarget.key
    : (topicObj?.project_key ?? effectiveTarget?.projectKey ?? '');
  const projectObj: SnapshotProject | undefined = projectKey
    ? snap?.projects.find((p: SnapshotProject) => p.key === projectKey)
    : undefined;

  const fixedTargetScope: NoteScope | undefined = effectiveTarget?.fixedScope
    ?? (effectiveTarget?.scope === 'project' && !effectiveTarget.topicKey ? 'project' : undefined);
  const topicNoteScope: NoteScope = useNoteScopeForTopic(topicKeyForScope, Boolean(projectKey) && !fixedTargetScope);
  const actualScope: NoteScope = fixedTargetScope ?? topicNoteScope;
  const actualKey: string = actualScope === 'project' ? projectKey : topicKeyForScope;

  const hasProgress: boolean = Boolean(topicKeyForScope || projectObj);
  const noteAllowedForTarget: boolean = noteSupported && (
    actualScope === 'project'
    || (!topicObj?.outside && topicAllows(topicObj, 'note_op'))
  );
  const activeTab: RightRailTab = !noteAllowedForTarget
    ? 'progress'
    : railTab === 'progress' && hasProgress
      ? 'progress'
      : 'notes';

  if (hidden || !open || !effectiveTarget) return null;
  if (activeTab === 'notes' && (!noteAllowedForTarget || !actualKey)) return null;
  if (activeTab === 'progress' && !hasProgress) return null;

  const topicReadOnly: boolean = actualScope === 'project'
    ? isProjectNoteEnded(projectObj)
    : Boolean(topicObj && !topicAllows(topicObj, 'say'));
  const noteReadOnly: boolean = actualScope === 'project'
    ? isProjectNoteEnded(projectObj)
    : isLeftGroup(topicObj) || Boolean(topicObj?.outside) || !topicAllows(topicObj, 'note_op');

  const handlePromoteToSplit = (): void => {
    const docKey: string = noteDocKey(actualScope, actualKey);
    const target: PaneTarget = { kind: 'doc', key: docKey };
    setGlobalNoteRailOpen(false);
    openWorkTabPermanent({ type: 'doc', key: docKey });
    if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
      const res = openTargetInGroup(target);
      void nav(paneTargetPath(focusedPaneOf(res.state).target));
      return;
    }
    const next = openTargetBeside(target);
    void nav(paneTargetPath(focusedPaneOf(next).target));
  };

  const widthPx: number = layout.widthPx;
  const tabItems = noteAllowedForTarget && hasProgress
    ? [
        { value: 'notes' as const, label: '笔记' },
        { value: 'progress' as const, label: '进度与产物' },
      ]
    : null;

  const commonControls = (
    <>
      <button
        type="button"
        className={`nr-ic-btn${followMode === 'pinned' ? ' is-on' : ''}`}
        data-testid="note-follow-toggle"
        aria-pressed={followMode === 'pinned'}
        aria-label={followMode === 'pinned' ? '已锁定当前面板，点击恢复跟随聚焦格' : '锁定当前面板，切格时不自动切换'}
        title={followMode === 'pinned' ? '已锁定（点此恢复跟随聚焦格）' : '跟随聚焦格（点此锁定）'}
        onClick={() => toggleNoteFollowMode(effectiveTarget)}
      >
        {followMode === 'pinned' ? <Pin strokeWidth={1.6} aria-hidden="true" /> : <PinOff strokeWidth={1.6} aria-hidden="true" />}
      </button>
      <button
        type="button"
        className={`nr-ic-btn${widthPreset === 'wide' ? ' is-on' : ''}`}
        data-testid="note-width-toggle"
        aria-pressed={widthPreset === 'wide'}
        aria-label={widthPreset === 'wide' ? '切回 520px 标准宽' : '切至 640px 宽栏模式'}
        title={widthPreset === 'wide' ? '当前 640px 宽栏（点此切回 520px）' : '当前 520px（点此切至 640px 宽栏）'}
        onClick={() => toggleNoteWidthPreset()}
      >
        <ArrowLeftRight strokeWidth={1.6} aria-hidden="true" />
      </button>
    </>
  );

  return (
    <aside
      className={`gnr-rail is-${layout.mode}`}
      data-testid="global-note-rail"
      data-note-mode={layout.mode}
      data-note-width={widthPx}
      data-note-follow={followMode}
      data-rail-tab={activeTab}
      data-note-ui="1"
      aria-label="右侧辅助栏"
      style={{ width: widthPx }}
    >
      {tabItems ? (
        <div className="gnr-tabbar" data-testid="right-rail-tabs">
          <Segmented
            value={activeTab}
            onValueChange={setGlobalRightRailTab}
            items={tabItems}
            label="右侧栏页签"
            size="sm"
          />
          {activeTab === 'progress' ? (
            <div className="gnr-tabbar-acts">
              {commonControls}
              <IconButton
                label="关闭右侧栏"
                size="sm"
                data-testid="note-rail-close"
                onClick={() => setGlobalNoteRailOpen(false)}
              >
                <X strokeWidth={1.6} />
              </IconButton>
            </div>
          ) : null}
        </div>
      ) : activeTab === 'progress' ? (
        <div className="gnr-tabbar" data-testid="right-rail-tabs">
          <span className="gnr-tabbar-title">进度与产物</span>
          <div className="gnr-tabbar-acts">
            {commonControls}
            <IconButton
              label="关闭右侧栏"
              size="sm"
              data-testid="note-rail-close"
              onClick={() => setGlobalNoteRailOpen(false)}
            >
              <X strokeWidth={1.6} />
            </IconButton>
          </div>
        </div>
      ) : null}

      {activeTab === 'progress' ? (
        <div className="gnr-progress-body" data-testid="topic-drawer">
          {topicKeyForScope ? (
            <ProgressRail topicKey={topicKeyForScope} />
          ) : projectObj ? (
            <ProjectProgressSummary project={projectObj} snap={snap} />
          ) : null}
        </div>
      ) : (
        <NoteBody
          topic={topicObj}
          topicKey={topicKeyForScope}
          topicTitle={topicObj?.title || ''}
          project={projectObj}
          projectKey={projectKey}
          fixedScope={fixedTargetScope}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          containerWidth={widthPx}
          onClose={() => setGlobalNoteRailOpen(false)}
          onNavigateTopic={(tk: string) => void nav(`/topics/${encodeURIComponent(tk)}`)}
          headerControls={(
            <>
              {commonControls}
              <button
                type="button"
                className="nr-ic-btn"
                data-testid="note-promote-split"
                aria-label="摊开为独立分屏格"
                title="摊开为独立分屏格（升格为独立文档标签）"
                onClick={handlePromoteToSplit}
              >
                <Columns2 strokeWidth={1.6} aria-hidden="true" />
              </button>
            </>
          )}
        />
      )}
    </aside>
  );
};
