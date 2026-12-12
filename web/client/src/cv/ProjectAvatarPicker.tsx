/** 专项负责人头像选择器：
 *  - 桌面端为宽敞双栏浮层（左侧 48px 大格 + 简短名，右侧 156px 实时高清预览、完整梗名与在用状态），支持鼠标悬停与方向键预览、点击即选；
 *  - 手机端复用底部抽屉（Sheet），顶部常驻 96px 高清预览、下方 3 列 56px 大格，先点看高清大图与梗名再点确认选用，全触控区 >= 44px。 */
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import { Check, X } from 'lucide-react';
import { RouteCloseGuard } from '@/components/ui/portal';
import { PROJECT_AVATARS, type ProjectAvatarName, type SnapshotProject } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { AVATAR_GROUPS, avatarLabel, type AvatarGroup } from './AvatarLightbox';
import {
  DESKTOP_PICKER_GRID_SIZE,
  DESKTOP_PICKER_MAX_H,
  DESKTOP_PICKER_PREVIEW_SIZE,
  DESKTOP_PICKER_TARGET_W,
  PHONE_PICKER_GRID_SIZE,
  PHONE_PICKER_PREVIEW_SIZE,
  avatarUsageMeta,
  filterAvatarGroups,
  isDialogCoveredByHigherModal,
  moveGridFocus,
  resolvePickerPreview,
  shortAvatarLabel,
  usedAvatarsByOthers,
} from './avatarPicker';
import { Sheet } from './m/Sheet';
import { pictureUrl, RoleAvatar } from './RoleAvatar';
import { anchorPop, type AnchorPopBox, type RectBox } from './popPlace';
import { mainBoundsOf, portalRoot, visibleViewport } from './useFloatingPop';
import { changeProjectAvatar } from './TitleEdit';
import './avatar-picker.css';

interface PickerState {
  projectKey: string;
  anchor: RectBox;
  inMain: boolean;
}

let state: PickerState | null = null;
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};

export function openAvatarPicker(projectKey: string, anchor: RectBox, inMain = false): void {
  state = { projectKey, anchor, inMain };
  emit();
}

export function closeAvatarPicker(): void {
  if (!state) return;
  state = null;
  emit();
}

function measureGridColumns(optEl: HTMLElement | null): number {
  const grid: HTMLElement | null = optEl?.closest<HTMLElement>('.pj-av-grid') ?? null;
  if (!grid) return 4;
  const cols: number = window.getComputedStyle(grid).gridTemplateColumns.trim().split(/\s+/u).filter(Boolean).length;
  return Math.max(1, cols);
}

export const ProjectAvatarPicker: React.FC = () => {
  const cur: PickerState | null = useSyncExternalStore(subscribe, () => state);
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const popRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<AnchorPopBox | null>(null);
  const [activeGroup, setActiveGroup] = useState<string>('all');
  const [previewed, setPreviewed] = useState<ProjectAvatarName | null>(null);

  const projects: readonly SnapshotProject[] = snap?.projects ?? [];
  const target: SnapshotProject | undefined = cur ? projects.find((p: SnapshotProject) => p.key === cur.projectKey) : undefined;
  const lastTargetRef = useRef<SnapshotProject | undefined>(undefined);
  if (target) lastTargetRef.current = target;
  const open: boolean = Boolean(cur && target);
  const targetAvatarRef = useRef<string | undefined>(target?.avatar);
  targetAvatarRef.current = target?.avatar;

  const usedByOthers = useMemo(
    () => (cur ? usedAvatarsByOthers(projects, cur.projectKey) : new Map<string, string[]>()),
    [projects, cur],
  );

  const shownGroups: readonly AvatarGroup[] = useMemo(
    () => filterAvatarGroups(AVATAR_GROUPS, activeGroup),
    [activeGroup],
  );

  const visibleGroups: readonly (readonly ProjectAvatarName[])[] = useMemo(
    () => shownGroups.map((group: AvatarGroup) => group.items),
    [shownGroups],
  );

  const visibleNames: readonly ProjectAvatarName[] = useMemo(
    () => visibleGroups.flat(),
    [visibleGroups],
  );

  const groupTitleByAvatar = useMemo(() => {
    const map = new Map<ProjectAvatarName, string>();
    for (const group of AVATAR_GROUPS) {
      for (const item of group.items) map.set(item, group.title);
    }
    return map;
  }, []);

  // 切分组时将候选列表滚回顶部，避免停在上组尾部
  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = 0;
  }, [activeGroup, cur]);

  // 仅在打开新会话时重置分组和预览项为本专项当前头像，后台快照刷新不打断当前浏览态
  useEffect(() => {
    if (!cur) return;
    setActiveGroup('all');
    const curAvatar: string | undefined = targetAvatarRef.current;
    setPreviewed(
      curAvatar && PROJECT_AVATARS.includes(curAvatar as ProjectAvatarName)
        ? (curAvatar as ProjectAvatarName)
        : PROJECT_AVATARS[0] ?? null,
    );
  }, [cur]);

  // 桌面端：定位浮层、自动避让侧栏与视口边界
  useLayoutEffect(() => {
    if (!cur || !desktop) {
      setBox(null);
      return undefined;
    }
    const fit = (): void => {
      const { width: vw, height: vh } = visibleViewport();
      const measuredH: number = Math.min(popRef.current?.offsetHeight || DESKTOP_PICKER_MAX_H, DESKTOP_PICKER_MAX_H);
      const bounds = cur.inMain
        ? mainBoundsOf(document.querySelector<HTMLElement>('.main'), vw, 8)
        : { left: 8, right: vw - 8 };
      const popW: number = DESKTOP_PICKER_TARGET_W;
      const next: AnchorPopBox = anchorPop({
        trigger: cur.anchor,
        width: popW,
        height: measuredH,
        viewport: { width: vw, height: vh },
        bounds,
        align: 'left',
        prefer: 'below',
        gap: 6,
        edge: 8,
      });
      setBox((prev: AnchorPopBox | null) =>
        prev
        && prev.left === next.left
        && prev.width === next.width
        && prev.top === next.top
        && prev.bottom === next.bottom
        && prev.maxHeight === next.maxHeight
          ? prev
          : next,
      );
    };
    fit();
    const raf: number = window.requestAnimationFrame(fit);
    window.addEventListener('resize', fit);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('resize', fit);
    };
  }, [cur, desktop]);

  // 桌面端：打开时移焦到当前头像或首个候选，关闭时归还焦点；监听外部点击与冒泡阶段 Esc（不抢 ⌘K）
  useEffect(() => {
    if (!open || !desktop) return undefined;
    const prevFocus: HTMLElement | null = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const popEl: HTMLDivElement | null = popRef.current;
    const focusTimer: number = window.requestAnimationFrame(() => {
      const root: HTMLDivElement | null = popRef.current;
      if (!root) return;
      const curAvatar: string | undefined = targetAvatarRef.current;
      const preferred: HTMLElement | null = curAvatar
        ? root.querySelector<HTMLElement>(`button[data-avatar="${CSS.escape(curAvatar)}"]`)
        : null;
      const focusTarget: HTMLElement = preferred ?? root.querySelector<HTMLElement>('button[data-avatar]') ?? root;
      focusTarget.focus({ preventScroll: true });
      if (preferred) preferred.scrollIntoView({ block: 'nearest' });
    });
    const away = (e: PointerEvent): void => {
      if (isDialogCoveredByHigherModal(popRef.current)) return;
      if (popRef.current && e.target instanceof Node && popRef.current.contains(e.target)) return;
      closeAvatarPicker();
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      if (isDialogCoveredByHigherModal(popRef.current)) return;
      e.preventDefault();
      closeAvatarPicker();
    };
    document.addEventListener('pointerdown', away, true);
    window.addEventListener('keydown', esc);
    return () => {
      window.cancelAnimationFrame(focusTimer);
      document.removeEventListener('pointerdown', away, true);
      window.removeEventListener('keydown', esc);
      const active: Element | null = document.activeElement;
      const shouldRestore: boolean = !active || active === document.body || Boolean(popEl && popEl.contains(active));
      if (shouldRestore && prevFocus && prevFocus.isConnected) prevFocus.focus({ preventScroll: true });
    };
  }, [open, desktop, cur]);

  const activeTarget: SnapshotProject | undefined = target ?? (!desktop ? lastTargetRef.current : undefined);
  if (!activeTarget) return null;

  const activePreview: ProjectAvatarName | null = resolvePickerPreview(visibleNames, previewed, activeTarget.avatar);
  const previewSrc: string | undefined = activePreview ? pictureUrl(activePreview) : undefined;
  const previewFullLabel: string = activePreview ? avatarLabel(activePreview) : '';
  const previewGroupTitle: string = activePreview ? (groupTitleByAvatar.get(activePreview) ?? '') : '';
  const previewUsage = activePreview ? avatarUsageMeta(activePreview, activeTarget.avatar, usedByOthers) : null;

  const applyAvatar = (name: ProjectAvatarName): void => {
    if (!target) return;
    changeProjectAvatar(qc, target, name);
    closeAvatarPicker();
  };

  const renderGroupTabs = (): React.ReactNode => (
    <div className="pj-av-tabs" role="tablist" aria-label="头像分组筛选" data-testid="avatar-picker-tabs">
      <button
        type="button"
        role="tab"
        aria-selected={activeGroup === 'all'}
        className={`pj-av-tab short${activeGroup === 'all' ? ' on' : ''}`}
        data-group="all"
        onClick={() => setActiveGroup('all')}
      >
        <span>全部</span>
        <i>{PROJECT_AVATARS.length}</i>
      </button>
      {AVATAR_GROUPS.filter((g: AvatarGroup) => g.items.length > 0).map((group: AvatarGroup) => (
        <button
          key={group.key}
          type="button"
          role="tab"
          aria-selected={activeGroup === group.key}
          className={`pj-av-tab short${activeGroup === group.key ? ' on' : ''}`}
          data-group={group.key}
          onClick={() => setActiveGroup(group.key)}
        >
          <span>{group.title}</span>
          <i>{group.items.length}</i>
        </button>
      ))}
    </div>
  );

  // 手机端：底部 Sheet 抽屉，顶部常驻 96px 高清预览，下方 3 列 56px 大格，先点看高清大图再点确认选用
  if (!desktop) {
    const canConfirm: boolean = Boolean(activePreview && activePreview !== activeTarget.avatar);
    return (
      <Sheet
        open={open}
        onClose={closeAvatarPicker}
        title="选择负责人头像"
        className="pj-av-sheet"
        foot={{
          primary: {
            label: canConfirm ? '使用这个头像' : '当前头像',
            disabled: !canConfirm,
            onClick: () => {
              if (activePreview && activePreview !== activeTarget.avatar) applyAvatar(activePreview);
            },
          },
          cancel: '取消',
        }}
      >
        <div className="pj-av-m-preview" data-testid="avatar-picker-preview" aria-live="polite">
          <div className="pj-av-m-stage">
            {previewSrc ? (
              <img
                src={previewSrc}
                alt={previewFullLabel}
                width={PHONE_PICKER_PREVIEW_SIZE}
                height={PHONE_PICKER_PREVIEW_SIZE}
              />
            ) : (
              <RoleAvatar name={activePreview ?? undefined} size={PHONE_PICKER_PREVIEW_SIZE} zoom={false} />
            )}
          </div>
          <div className="pj-av-m-info">
            <p className="pj-av-full" data-testid="avatar-picker-preview-name">{previewFullLabel || '请选择头像'}</p>
            <div className="pj-av-badges">
              {previewGroupTitle ? <span className="pj-av-grp short">{previewGroupTitle}</span> : null}
              {previewUsage ? (
                <span className={`pj-av-status short is-${previewUsage.kind}`} data-testid="avatar-picker-preview-status">
                  {previewUsage.badge}
                </span>
              ) : null}
            </div>
            {previewUsage ? <p className="pj-av-detail">{previewUsage.detail}</p> : null}
          </div>
        </div>
        {renderGroupTabs()}
        <div
          ref={listRef}
          className="pj-av-m-scroll"
          role="listbox"
          aria-label="负责人候选头像"
          data-testid="project-avatar-picker"
        >
          {shownGroups.map((group: AvatarGroup) => (
            <div key={group.key} className="pj-av-sec">
              {shownGroups.length > 1 ? (
                <div className="pj-av-sec-hd">
                  <span>{group.title}</span>
                  <i>{group.items.length}</i>
                </div>
              ) : null}
              <div className="pj-av-m-grid">
                {group.items.map((name: ProjectAvatarName) => {
                  const isCurrent: boolean = activeTarget.avatar === name;
                  const isSelected: boolean = activePreview === name;
                  const full: string = avatarLabel(name);
                  const shortName: string = shortAvatarLabel(full);
                  const usage = avatarUsageMeta(name, activeTarget.avatar, usedByOthers);
                  return (
                    <button
                      key={name}
                      type="button"
                      role="option"
                      aria-selected={isSelected}
                      aria-label={`${full}，${usage.detail}`}
                      className={`pj-av-opt${isCurrent ? ' on' : ''}${isSelected ? ' is-preview' : ''}${usage.kind === 'used' ? ' used' : ''}`}
                      data-avatar={name}
                      onClick={() => setPreviewed(name)}
                    >
                      <span className="pj-av-thumb">
                        <RoleAvatar name={name} size={PHONE_PICKER_GRID_SIZE} zoom={false} lazy />
                      </span>
                      <span className="pj-av-name">{shortName}</span>
                      {isCurrent ? (
                        <span className="pj-av-check" aria-hidden="true"><Check /></span>
                      ) : usage.kind === 'used' ? (
                        <i className="pj-av-used short" aria-hidden="true">在用</i>
                      ) : null}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
      </Sheet>
    );
  }

  // 桌面端：加宽双栏浮层，左侧 48px 大格 + 简短名，右侧 156px 实时大预览 + 完整梗名与在用状态
  const onOptionKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>, name: ProjectAvatarName): void => {
    const next: ProjectAvatarName | null = moveGridFocus(visibleGroups, name, e.key, measureGridColumns(e.currentTarget));
    if (!next) return;
    e.preventDefault();
    setPreviewed(next);
    const nextBtn: HTMLButtonElement | null = popRef.current?.querySelector<HTMLButtonElement>(`button[data-avatar="${CSS.escape(next)}"]`) ?? null;
    if (nextBtn) {
      nextBtn.focus({ preventScroll: false });
      nextBtn.scrollIntoView({ block: 'nearest' });
    }
  };

  const initW: number = DESKTOP_PICKER_TARGET_W;
  const style: React.CSSProperties = box
    ? {
        position: 'fixed',
        left: box.left,
        right: 'auto',
        width: box.width,
        ...(box.top !== undefined ? { top: box.top, bottom: 'auto' } : { top: 'auto', bottom: box.bottom }),
        maxHeight: Math.min(box.maxHeight, DESKTOP_PICKER_MAX_H),
        zIndex: 'var(--z-modal)' as unknown as number,
      }
    : {
        position: 'fixed',
        left: 8,
        top: 8,
        width: initW,
        maxWidth: 'calc(100vw - 16px)',
        zIndex: 'var(--z-modal)' as unknown as number,
        visibility: 'hidden',
      };

  return (
    <>
      <RouteCloseGuard open={open} onClose={closeAvatarPicker} />
      {createPortal(
        <div
          ref={popRef}
          className="pj-av-pop"
          role="dialog"
          aria-modal="false"
          aria-label={`更换「${target.title}」的负责人头像`}
          data-testid="project-avatar-picker"
          tabIndex={-1}
          style={style}
        >
      <div className="pj-av-head">
        <div className="pj-av-head-main">
          <b>选择负责人头像</b>
          <span className="pj-av-head-proj" title={target.title}>{target.title}</span>
        </div>
        <div className="pj-av-head-end">
          <span className="pj-av-total short">{PROJECT_AVATARS.length} 个候选</span>
          <button
            type="button"
            className="pj-av-close"
            aria-label="关闭头像选择"
            title="关闭（Esc）"
            onClick={closeAvatarPicker}
          >
            <X aria-hidden="true" />
          </button>
        </div>
      </div>
      {renderGroupTabs()}
      <div className="pj-av-body">
        <div ref={listRef} className="pj-av-list" role="listbox" aria-label="负责人候选头像">
          {shownGroups.map((group: AvatarGroup) => (
            <div key={group.key} className="pj-av-sec">
              {shownGroups.length > 1 ? (
                <div className="pj-av-sec-hd">
                  <span>{group.title}</span>
                  <i>{group.items.length}</i>
                </div>
              ) : null}
              <div className="pj-av-grid">
                {group.items.map((name: ProjectAvatarName) => {
                  const isCurrent: boolean = target.avatar === name;
                  const isPreview: boolean = activePreview === name;
                  const full: string = avatarLabel(name);
                  const shortName: string = shortAvatarLabel(full);
                  const usage = avatarUsageMeta(name, target.avatar, usedByOthers);
                  return (
                    <button
                      key={name}
                      type="button"
                      role="option"
                      aria-selected={isCurrent}
                      aria-label={`${full}，${usage.detail}`}
                      className={`pj-av-opt${isCurrent ? ' on' : ''}${isPreview ? ' is-preview' : ''}${usage.kind === 'used' ? ' used' : ''}`}
                      title={`${full}（${usage.detail}）`}
                      data-avatar={name}
                      onMouseEnter={() => setPreviewed(name)}
                      onFocus={() => setPreviewed(name)}
                      onKeyDown={(e: React.KeyboardEvent<HTMLButtonElement>) => onOptionKeyDown(e, name)}
                      onClick={() => applyAvatar(name)}
                    >
                      <span className="pj-av-thumb">
                        <RoleAvatar name={name} size={DESKTOP_PICKER_GRID_SIZE} zoom={false} lazy />
                      </span>
                      <span className="pj-av-name">{shortName}</span>
                      {isCurrent ? (
                        <span className="pj-av-check" aria-hidden="true"><Check /></span>
                      ) : usage.kind === 'used' ? (
                        <i className="pj-av-used short" aria-hidden="true">在用</i>
                      ) : null}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </div>
        <aside className="pj-av-preview" data-testid="avatar-picker-preview" aria-live="polite">
          <div className="pj-av-stage">
            {previewSrc ? (
              <img
                src={previewSrc}
                alt={previewFullLabel}
                width={DESKTOP_PICKER_PREVIEW_SIZE}
                height={DESKTOP_PICKER_PREVIEW_SIZE}
              />
            ) : (
              <RoleAvatar name={activePreview ?? undefined} size={DESKTOP_PICKER_PREVIEW_SIZE} zoom={false} />
            )}
          </div>
          <div className="pj-av-meta">
            <p className="pj-av-full" data-testid="avatar-picker-preview-name">{previewFullLabel || '悬停或移动焦点预览'}</p>
            <div className="pj-av-badges">
              {previewGroupTitle ? <span className="pj-av-grp short">{previewGroupTitle}</span> : null}
              {previewUsage ? (
                <span className={`pj-av-status short is-${previewUsage.kind}`} data-testid="avatar-picker-preview-status">
                  {previewUsage.badge}
                </span>
              ) : null}
            </div>
            {previewUsage ? <p className="pj-av-detail">{previewUsage.detail}</p> : null}
            <p className="pj-av-tip">
              {previewUsage?.kind === 'current' ? '当前已选用此头像' : '点击头像即可切换'}
            </p>
          </div>
        </aside>
      </div>
    </div>,
    portalRoot(),
  )}
    </>
  );
};
