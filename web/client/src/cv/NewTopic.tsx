import React, { useEffect, useMemo, useState } from 'react';
import type { SnapshotProject } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { usePaneLocation, usePaneNavigate } from './PaneContext';
import { Head } from './Shell';
import { RoleAvatar } from './RoleAvatar';
import { summaryTags, useLaunchBox } from './launch';
import { Composer } from './Composer';
import { LaunchNote, LaunchPanel } from './LaunchPanel';
import { BREAK_KEY, SEND_KEY } from './composerText';
import './launch.css';

/** 新话题草稿页：从侧栏「管家」或任意活跃专项行右侧 + 进入，顶部可切换归属且保留已写正文，发出去直接开工。 */
const DRAFT_KEY = '__new_topic__';

const NewTopicPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const loc = usePaneLocation();
  const nav = usePaneNavigate();
  const urlProject: string = useMemo(() => new URLSearchParams(loc.search).get('project') ?? '', [loc.search]);
  const [picked, setPicked] = useState<string>(urlProject);

  // 点击侧栏不同专项的 + 时同步归属，但草稿仍留在 DRAFT_KEY 里不被清空
  useEffect(() => {
    setPicked(urlProject);
  }, [urlProject]);

  const availableProjects: SnapshotProject[] = useMemo(
    () => (snap?.projects ?? []).filter((p: SnapshotProject) => p.status !== '做完' && p.status !== '已取消'),
    [snap?.projects],
  );

  const supportsProject: boolean = Boolean(useSettings().data?.data?.launch?.supports_project);
  const selectedProject: SnapshotProject | undefined = useMemo(
    () => (supportsProject && picked ? availableProjects.find((p: SnapshotProject) => p.key === picked) : undefined),
    [supportsProject, picked, availableProjects],
  );
  const box = useLaunchBox(selectedProject?.key ?? null);

  if (!box) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="新话题" back={desktop ? undefined : '/lobby'} />
        <p className="t3" style={{ padding: 24 }}>尚未收到新话题配置，更新 Covey 后即可使用。</p>
      </div>
    );
  }

  const pickTarget = (nextKey: string): void => {
    setPicked(nextKey);
    const next = new URLSearchParams(loc.search);
    if (nextKey) next.set('project', nextKey);
    else next.delete('project');
    const qs: string = next.toString();
    void nav(qs ? `/new?${qs}` : '/new', { replace: true });
  };

  const fallbackNote: string = picked && !supportsProject
    ? '当前 Covey 版本暂不支持开新话题时直接归入专项，将作为管家独立话题创建。'
    : picked && supportsProject && snap && !selectedProject
      ? '所选专项已结束或不可用，已切换为管家独立话题。'
      : '';

  const backTo: string | undefined = desktop
    ? undefined
    : selectedProject
      ? `/projects/${encodeURIComponent(selectedProject.key)}`
      : '/lobby';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head
        title="新话题"
        sub={selectedProject ? `归属专项 · ${selectedProject.title}` : '归属 · 管家（独立话题）'}
        back={backTo}
      />
      <div className="lx-page">
        <div className="lx-page-in">
          <div className="lx-scope-card" data-testid="new-topic-scope-bar">
            <div className="lx-scope-row">
              <span className="lx-scope-lbl">归属</span>
              <span className="lx-scope-av">
                <RoleAvatar name={selectedProject ? selectedProject.avatar : 'butler'} size={20} />
              </span>
              {supportsProject && availableProjects.length > 0 ? (
                <select
                  className="lx-scope-sel"
                  aria-label="选择新话题归属"
                  data-testid="new-topic-target"
                  value={selectedProject?.key ?? ''}
                  onChange={(e: React.ChangeEvent<HTMLSelectElement>) => pickTarget(e.target.value)}
                >
                  <option value="">管家（独立话题）</option>
                  {availableProjects.map((p: SnapshotProject) => (
                    <option key={p.key} value={p.key}>{p.title}</option>
                  ))}
                </select>
              ) : (
                <span className="lx-scope-static" data-testid="new-topic-target-static">管家（独立话题）</span>
              )}
            </div>
            {selectedProject ? (
              <div className="lx-scope-hint" data-testid="new-topic-project-hint">
                第一轮自动带入该专项的目标、规矩与记忆，默认不额外叫醒负责人
              </div>
            ) : fallbackNote ? (
              <div className="lx-scope-hint warn" role="status">{fallbackNote}</div>
            ) : null}
          </div>
          <div className="lx-newbox">
            <Composer
              topicKey={DRAFT_KEY}
              maxSeq={0}
              placeholder={selectedProject ? `在「${selectedProject.title}」下描述要做的事…` : '描述要做的事…'}
              launch={box}
              launchOnly
              sendLabel="开始任务"
              extra={summaryTags(box.data, box.sel).join(' · ')}
              hint={`${SEND_KEY} 开始任务 · ${BREAK_KEY} 换行 · 支持粘贴图片或拖入文件`}
            />
          </div>
          <div style={{ marginTop: 8 }}>
            <LaunchNote box={box} />
          </div>
          <LaunchPanel box={box} className="flat lx-cfg" />
        </div>
      </div>
    </div>
  );
};
export default NewTopicPage;
