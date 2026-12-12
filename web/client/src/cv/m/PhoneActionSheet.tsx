/** 手机端共用操作面板：由 cv/actions.ts 统一声明和判定权限，供 SwitcherSheet 长按、话题列表行尾 ⋯ 共用。 */
import React, { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { FolderInput, FolderOutput, Link2, Pencil, Pin, Plus, Share2, Smile } from 'lucide-react';
import type { SnapshotProject } from '@shared/api.interface';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import {
  butlerActionFlags,
  butlerHref,
  closePhoneAction,
  copyActionLink,
  projectActionFlags,
  projectHref,
  topicActionFlags,
  topicHref,
  useActionCaps,
  usePhoneActionTarget,
} from '../actions';
import { pinnedNow, usePinTopic } from '../PinBits';
import { openAvatarPicker } from '../ProjectAvatarPicker';
import { moveTopicToProject, ProjectRenameInput, RenameInput } from '../TitleEdit';
import { Sheet } from './Sheet';

export const PhoneActionSheet: React.FC = () => {
  const target = usePhoneActionTarget();
  const qc = useQueryClient();
  const nav = useNavigate();
  const loc = useLocation();
  const { data: snap } = useSnapshot();
  const caps = useActionCaps();
  const pinTopic = usePinTopic();
  const [renaming, setRenaming] = useState<boolean>(false);
  const prevPathRef = useRef<string>(loc.pathname);
  const lastTargetRef = useRef(target);
  if (target) lastTargetRef.current = target;

  useEffect(() => {
    setRenaming(false);
  }, [target]);

  useEffect(() => {
    if (prevPathRef.current !== loc.pathname) {
      prevPathRef.current = loc.pathname;
      closePhoneAction();
    }
  }, [loc.pathname]);

  const activeTarget = target ?? lastTargetRef.current;
  if (!activeTarget) return null;

  const isOpen: boolean = Boolean(target);
  const done = (): void => {
    setRenaming(false);
    closePhoneAction();
  };

  if (activeTarget.kind === 'butler') {
    const flags = butlerActionFlags(caps);
    return (
      <Sheet open={Boolean(target)} onClose={done} title="管家" className="sw-act-sheet">
        <div className="tm-list">
          {flags.newTopic ? (
            <button
              type="button"
              className="tm-item"
              data-testid="phone-action-butler-new"
              onClick={() => {
                done();
                void nav('/new');
              }}
            >
              <Plus aria-hidden="true" />
              <span className="tm-item-tx"><span>新建话题</span></span>
            </button>
          ) : null}
          {flags.copyLink ? (
            <button
              type="button"
              className="tm-item"
              data-testid="phone-action-copy-link"
              onClick={() => {
                copyActionLink(butlerHref());
                done();
              }}
            >
              <Link2 aria-hidden="true" />
              <span className="tm-item-tx"><span>复制链接</span></span>
            </button>
          ) : null}
        </div>
      </Sheet>
    );
  }

  if (activeTarget.kind === 'project') {
    const p = snap?.projects.find((x: SnapshotProject) => x.key === activeTarget.project.key) ?? activeTarget.project;
    const flags = projectActionFlags(p, caps);
    return (
      <Sheet open={isOpen} onClose={done} title={p.title} className="sw-act-sheet">
        {renaming ? (
          <div className="tm-rename-box">
            <ProjectRenameInput p={p} onDone={done} />
          </div>
        ) : null}
        <div className="tm-list">
          {flags.newTopic ? (
            <button
              type="button"
              className="tm-item"
              data-testid="phone-action-project-new"
              onClick={() => {
                done();
                void nav(`/new?project=${encodeURIComponent(p.key)}`);
              }}
            >
              <Plus aria-hidden="true" />
              <span className="tm-item-tx"><span>新建话题</span></span>
            </button>
          ) : null}
          {flags.rename ? (
            <button
              type="button"
              className="tm-item"
              data-testid="phone-action-project-rename"
              onClick={() => setRenaming(true)}
            >
              <Pencil aria-hidden="true" />
              <span className="tm-item-tx"><span>改名</span></span>
            </button>
          ) : null}
          {flags.avatar ? (
            <button
              type="button"
              className="tm-item"
              data-testid="phone-action-project-avatar"
              onClick={() => {
                done();
                const rect = document.querySelector('.cv .mtop')?.getBoundingClientRect() ?? new DOMRect(0, 0, 0, 46);
                openAvatarPicker(p.key, { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom }, true);
              }}
            >
              <Smile aria-hidden="true" />
              <span className="tm-item-tx"><span>更换头像</span></span>
            </button>
          ) : null}
          {flags.copyLink ? (
            <button
              type="button"
              className="tm-item"
              data-testid="phone-action-copy-link"
              onClick={() => {
                copyActionLink(projectHref(p.key));
                done();
              }}
            >
              <Link2 aria-hidden="true" />
              <span className="tm-item-tx"><span>复制链接</span></span>
            </button>
          ) : null}
        </div>
      </Sheet>
    );
  }

  const t = snap?.topics.find((x) => x.key === activeTarget.topic.key) ?? activeTarget.topic;
  const flags = topicActionFlags(t, caps, snap?.projects ?? []);
  const pinned: boolean = pinnedNow(t);
  const title: string = t.number ? `T${t.number} ${t.title || '未命名话题'}` : (t.title || '未命名话题');

  return (
    <Sheet open={isOpen} onClose={done} title={title} className="sw-act-sheet">
      {renaming ? (
        <div className="tm-rename-box">
          <RenameInput t={t} onDone={done} hint />
        </div>
      ) : null}
      <div className="tm-list">
        {flags.pin ? (
          <button
            type="button"
            className="tm-item"
            data-testid="phone-action-topic-pin"
            onClick={() => {
              pinTopic(t, !pinned);
              done();
            }}
          >
            <Pin aria-hidden="true" />
            <span className="tm-item-tx"><span>{pinned ? '取消置顶' : '置顶话题'}</span></span>
          </button>
        ) : null}
        {flags.rename ? (
          <button
            type="button"
            className="tm-item"
            data-testid="phone-action-topic-rename"
            onClick={() => setRenaming(true)}
          >
            <Pencil aria-hidden="true" />
            <span className="tm-item-tx"><span>改名</span></span>
          </button>
        ) : null}
        {flags.openProject && t.project_key ? (
          <button
            type="button"
            className="tm-item"
            data-testid="phone-action-topic-project"
              onClick={() => {
                done();
                void nav(`/projects/${encodeURIComponent(t.project_key!)}`);
              }}
          >
            <Share2 aria-hidden="true" />
            <span className="tm-item-tx"><span>在专项里看</span></span>
          </button>
        ) : null}
        {flags.moveOut ? (
          <button
            type="button"
            className="tm-item"
            data-testid="phone-action-topic-move-out"
            onClick={() => {
              moveTopicToProject(qc, t, null);
              done();
            }}
          >
            <FolderOutput aria-hidden="true" />
            <span className="tm-item-tx"><span>移出专项</span></span>
          </button>
        ) : null}
        {flags.moveTargets.map((p: SnapshotProject) => (
          <button
            key={p.key}
            type="button"
            className="tm-item"
            data-testid="phone-action-topic-move-in"
            onClick={() => {
              moveTopicToProject(qc, t, p.key, p.title);
              done();
            }}
          >
            <FolderInput aria-hidden="true" />
            <span className="tm-item-tx"><span>归入「{p.title}」</span></span>
          </button>
        ))}
        {flags.copyLink ? (
          <button
            type="button"
            className="tm-item"
            data-testid="phone-action-copy-link"
            onClick={() => {
              copyActionLink(topicHref(t.key));
              done();
            }}
          >
            <Link2 aria-hidden="true" />
            <span className="tm-item-tx"><span>复制链接</span></span>
          </button>
        ) : null}
      </div>
    </Sheet>
  );
};
