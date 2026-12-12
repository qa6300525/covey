/** 侧栏话题与专项行的右键与行尾更多菜单：话题支持改名、置顶、跨专项归属调整（归入专项 / 移出专项）、新标签页打开与复制链接；
 *  专项行支持只看此组、新建话题、原地改名、更换头像、新标签页打开与复制链接。菜单在侧栏这一层只画一个，行只声明开菜单与改名状态。 */
import React, { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import { useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ExternalLink, Filter, FolderInput, FolderOutput, Link2, Pen, Pin, Plus, RotateCw, Smile } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { isPinned } from '@client/src/data/topicPins';
import { newOpId, useSnapshot } from '@client/src/hooks/use-workbench';
import { butlerActionFlags, copyActionLink, projectActionFlags, topicActionFlags, useActionCaps } from './actions';
import { usePinTopic } from './PinBits';
import { moveTopicToProject } from './TitleEdit';
import { openAvatarPicker } from './ProjectAvatarPicker';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { sendOp } from './sendOp';
import { quickRerunAction } from './sideGroupTopics';
import { selectTopicView } from './topicSelectors';
import { portalRoot } from './useFloatingPop';
import './projectmenu.css';

type Menu =
  | {
      kind: 'topic';
      t: SnapshotTopic;
      x: number;
      y: number;
      /** 行（a-tpw）和它的链接：置顶时留在鼠标底下、新标签页和复制链接用链接的地址 */
      row: Element | null;
      href: string;
      /** 触发菜单的是哪一行（TopicRow 的 useId）：同一话题在置顶区和最近话题里各一行，改名只改点的那一行 */
      rid: string;
      trigger?: Element | null;
      triggerId?: string;
    }
  | {
      kind: 'project';
      p: SnapshotProject;
      x: number;
      y: number;
      href: string;
      rid: string;
      scoped?: boolean;
      onToggleScope?: () => void;
      trigger?: Element | null;
      triggerId?: string;
    }
  | {
      kind: 'butler';
      x: number;
      y: number;
      href: string;
      scoped?: boolean;
      onToggleScope?: () => void;
      trigger?: Element | null;
      triggerId?: string;
    };

const SETTLE_MS = 300;
let menu: Menu | null = null;
let renaming = '';
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());
const subscribe = (cb: () => void): (() => void) => {
  listeners.add(cb);
  return () => listeners.delete(cb);
};

export function openMenu(m: Menu): void {
  menu = m;
  emit();
}
export function closeMenu(): void {
  if (!menu) return;
  menu = null;
  emit();
}
export function startRename(rid: string): void {
  menu = null;
  renaming = rid;
  emit();
}
export function stopRename(): void {
  renaming = '';
  emit();
}
/** 这一行（rid）是不是在改名 */
export const useRenaming = (rid: string): boolean => useSyncExternalStore(subscribe, () => renaming === rid);

/** 某个行尾更多按钮（triggerId）当前是否正展开菜单 */
export const useSideMenuOpen = (triggerId: string): boolean => useSyncExternalStore(subscribe, () => menu?.triggerId === triggerId);

/** 侧栏要不要接管话题右键：电脑上、能改名、置顶或调整归属 */
export function useSideMenuOn(): boolean {
  const caps = useActionCaps();
  return caps.canRename || caps.canPin || caps.canMove;
}

/** 话题行上的右键或行尾更多按钮：开菜单（mini 侧栏、不是普通话题的不接管） */
export function onRowMenu(
  t: SnapshotTopic,
  e: React.MouseEvent,
  rid: string,
  opts?: { anchor?: HTMLElement | null; triggerId?: string },
): void {
  if (t.kind !== 'topic') return;
  e.preventDefault();
  if (opts?.anchor) {
    e.stopPropagation();
    if (menu?.trigger === opts.anchor) {
      closeMenu();
      return;
    }
  }
  const rect: DOMRect | null = opts?.anchor ? opts.anchor.getBoundingClientRect() : null;
  const row: Element | null = (e.currentTarget as Element).closest('.a-tpw') ?? (e.currentTarget as Element);
  const a: HTMLAnchorElement | null = row?.querySelector('a.a-tp') ?? null;
  openMenu({
    kind: 'topic',
    t,
    x: rect ? rect.left : e.clientX,
    y: rect ? rect.bottom + 4 : e.clientY,
    row,
    href: a?.href ?? '',
    rid,
    trigger: opts?.anchor ?? null,
    triggerId: opts?.triggerId,
  });
}

/** 专项行上的右键或行尾更多按钮：开专项菜单（只看此组、新建话题、原地改名、更换头像、新标签页打开、复制链接） */
export function onProjectMenu(
  p: SnapshotProject,
  e: React.MouseEvent,
  rid: string,
  opts?: { scoped?: boolean; onToggleScope?: () => void; anchor?: HTMLElement | null; triggerId?: string },
): void {
  e.preventDefault();
  if (opts?.anchor) {
    e.stopPropagation();
    if (menu?.trigger === opts.anchor) {
      closeMenu();
      return;
    }
  }
  const rect: DOMRect | null = opts?.anchor ? opts.anchor.getBoundingClientRect() : null;
  const row: Element | null = (e.currentTarget as Element).closest('.a-grph') ?? (e.currentTarget as Element);
  const a: HTMLAnchorElement | null = row?.querySelector('a.a-gname') ?? null;
  openMenu({
    kind: 'project',
    p,
    x: rect ? rect.left : e.clientX,
    y: rect ? rect.bottom + 4 : e.clientY,
    href: a?.href ?? '',
    rid,
    scoped: opts?.scoped,
    onToggleScope: opts?.onToggleScope,
    trigger: opts?.anchor ?? null,
    triggerId: opts?.triggerId,
  });
}

/** 管家行上的右键或行尾更多按钮：与专项对称，支持只看此组、新建话题、新标签页打开、复制链接 */
export function onButlerMenu(
  e: React.MouseEvent,
  opts?: { scoped?: boolean; onToggleScope?: () => void; anchor?: HTMLElement | null; triggerId?: string },
): void {
  e.preventDefault();
  if (opts?.anchor) {
    e.stopPropagation();
    if (menu?.trigger === opts.anchor) {
      closeMenu();
      return;
    }
  }
  const rect: DOMRect | null = opts?.anchor ? opts.anchor.getBoundingClientRect() : null;
  const row: Element | null = (e.currentTarget as Element).closest('.a-grph') ?? (e.currentTarget as Element);
  const a: HTMLAnchorElement | null = row?.querySelector('a.a-gname') ?? null;
  openMenu({
    kind: 'butler',
    x: rect ? rect.left : e.clientX,
    y: rect ? rect.bottom + 4 : e.clientY,
    href: a?.href ?? '',
    scoped: opts?.scoped,
    onToggleScope: opts?.onToggleScope,
    trigger: opts?.anchor ?? null,
    triggerId: opts?.triggerId,
  });
}

/** 菜单本身：固定在鼠标处（贴边时往里收），点别处、Esc、滚动、换页都收起 */
export const SideMenu: React.FC = () => {
  const m: Menu | null = useSyncExternalStore(subscribe, () => menu);
  const qc = useQueryClient();
  const nav = useNavigate();
  const loc = useLocation();
  const { data: snap } = useSnapshot();
  const caps = useActionCaps();
  const pin = usePinTopic();
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  useEffect(() => {
    closeMenu();
  }, [loc.pathname]);
  useLayoutEffect(() => {
    if (!m) {
      setPos(null);
      return undefined;
    }
    const fit = (): void => {
      const w: number = box.current?.offsetWidth || (m.kind === 'topic' ? 224 : 200);
      const h: number = box.current?.offsetHeight || 200;
      const left: number = Math.max(8, Math.min(m.x, window.innerWidth - w - 8));
      const top: number = Math.max(8, Math.min(m.y, window.innerHeight - h - 8));
      setPos((cur) => (cur && cur.left === left && cur.top === top ? cur : { left, top }));
    };
    fit();
    const raf: number = window.requestAnimationFrame(fit);
    return () => window.cancelAnimationFrame(raf);
  }, [m]);
  useEffect(() => {
    if (!m) return undefined;
    const away = (e: Event): void => {
      if (box.current && e.target instanceof Node && box.current.contains(e.target)) return;
      if (m.trigger && e.target instanceof Node && m.trigger.contains(e.target)) return;
      closeMenu();
    };
    const key = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') closeMenu();
    };
    // 打开前那一下的滚动（右键前把行滚进视野）事件会晚一帧才到：刚打开的 SETTLE_MS 里不因滚动收起；滚轮随时收起
    const opened: number = performance.now();
    const scrolled = (): void => {
      if (performance.now() - opened > SETTLE_MS) closeMenu();
    };
    document.addEventListener('mousedown', away, true);
    document.addEventListener('scroll', scrolled, true);
    document.addEventListener('wheel', closeMenu, { capture: true, passive: true });
    window.addEventListener('blur', closeMenu);
    window.addEventListener('resize', closeMenu);
    document.addEventListener('keydown', key);
    box.current?.querySelector('button')?.focus();
    return () => {
      document.removeEventListener('mousedown', away, true);
      document.removeEventListener('scroll', scrolled, true);
      document.removeEventListener('wheel', closeMenu, true);
      window.removeEventListener('blur', closeMenu);
      window.removeEventListener('resize', closeMenu);
      document.removeEventListener('keydown', key);
    };
  }, [m]);
  if (!m) return null;
  const act = (f: () => void) => (): void => {
    closeMenu();
    f();
  };
  if (m.kind === 'butler') {
    const W = 200;
    const left: number = pos?.left ?? Math.max(8, Math.min(m.x, window.innerWidth - W - 8));
    const top: number = pos?.top ?? Math.max(8, Math.min(m.y, window.innerHeight - 160 - 8));
    const bFlags = butlerActionFlags(caps);
    return createPortal(
      <div ref={box} className="pj-pop tp-ctx" role="menu" aria-label="管家的菜单" data-testid="side-butler-menu" style={{ position: 'fixed', left, top, right: 'auto', width: W, zIndex: 75 }}>
        {m.onToggleScope ? (
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            data-testid="side-menu-scope-toggle"
            onClick={act(() => m.onToggleScope?.())}
          >
            <b><Filter aria-hidden="true" />{m.scoped ? '恢复全部负责人' : '只看此组'}</b>
          </button>
        ) : null}
        {bFlags.newTopic ? (
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            data-testid="side-menu-butler-new"
            onClick={act(() => { void nav('/new'); })}
          >
            <b><Plus aria-hidden="true" />新建话题</b>
          </button>
        ) : null}
        {m.href ? (
          <>
            <button type="button" role="menuitem" className="pj-mi" onClick={act(() => window.open(m.href, '_blank', 'noopener,noreferrer'))}>
              <b><ExternalLink aria-hidden="true" />在新标签页打开</b>
            </button>
            <button
              type="button"
              role="menuitem"
              className="pj-mi"
              onClick={act(() => copyActionLink(m.href))}
            >
              <b><Link2 aria-hidden="true" />复制链接</b>
            </button>
          </>
        ) : null}
      </div>,
      portalRoot(),
    );
  }
  if (m.kind === 'project') {
    const W = 200;
    const left: number = pos?.left ?? Math.max(8, Math.min(m.x, window.innerWidth - W - 8));
    const top: number = pos?.top ?? Math.max(8, Math.min(m.y, window.innerHeight - 180 - 8));
    const pFlags = projectActionFlags(m.p, caps);
    return createPortal(
      <div ref={box} className="pj-pop tp-ctx" role="menu" aria-label={`专项 ${m.p.title} 的菜单`} data-testid="side-project-menu" style={{ position: 'fixed', left, top, right: 'auto', width: W, zIndex: 75 }}>
        {m.onToggleScope ? (
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            data-testid="side-menu-scope-toggle"
            onClick={act(() => m.onToggleScope?.())}
          >
            <b><Filter aria-hidden="true" />{m.scoped ? '恢复全部负责人' : '只看此组'}</b>
          </button>
        ) : null}
        {pFlags.newTopic ? (
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            data-testid="side-menu-project-new"
            onClick={act(() => { void nav(`/new?project=${encodeURIComponent(m.p.key)}`); })}
          >
            <b><Plus aria-hidden="true" />新建话题</b>
          </button>
        ) : null}
        {pFlags.rename ? (
          <button type="button" role="menuitem" className="pj-mi" data-testid="side-menu-project-rename" onClick={act(() => { renaming = m.rid; emit(); })}>
            <b><Pen aria-hidden="true" />改名</b>
          </button>
        ) : null}
        {pFlags.avatar ? (
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            data-testid="side-menu-project-avatar"
            onClick={act(() => {
              openAvatarPicker(m.p.key, { left: m.x, right: m.x + 8, top: m.y, bottom: m.y + 8 }, false);
            })}
          >
            <b><Smile aria-hidden="true" />更换头像</b>
          </button>
        ) : null}
        {m.href ? (
          <>
            <button type="button" role="menuitem" className="pj-mi" onClick={act(() => window.open(m.href, '_blank', 'noopener,noreferrer'))}>
              <b><ExternalLink aria-hidden="true" />在新标签页打开</b>
            </button>
            <button
              type="button"
              role="menuitem"
              className="pj-mi"
              onClick={act(() => copyActionLink(m.href))}
            >
              <b><Link2 aria-hidden="true" />复制链接</b>
            </button>
          </>
        ) : null}
      </div>,
      portalRoot(),
    );
  }
  const pinned: boolean = isPinned(m.t);
  const tFlags = topicActionFlags(m.t, caps, snap?.projects ?? []);
  const rerun = selectTopicView(m.t).stopped ? quickRerunAction(m.t) : null;
  const W = 224;
  const left: number = pos?.left ?? Math.max(8, Math.min(m.x, window.innerWidth - W - 8));
  const top: number = pos?.top ?? Math.max(8, Math.min(m.y, window.innerHeight - 240 - 8));
  return createPortal(
    <div ref={box} className="pj-pop tp-ctx" role="menu" aria-label={`T${m.t.number ?? ''} 的菜单`} data-testid="side-topic-menu" style={{ position: 'fixed', left, top, right: 'auto', width: W, zIndex: 75 }}>
      {rerun ? (
        <button
          type="button"
          role="menuitem"
          className="pj-mi"
          data-testid="side-menu-topic-rerun"
          onClick={act(() => {
            void sendOp(
              { op_id: newOpId(), kind: 'recover', topic_key: m.t.key, payload: { ...rerun.payload } },
              qc,
            ).then((res) => {
              if (res.phase === 'done') toast.success(`已发起「${rerun.label}」`);
              else if (res.phase === 'timeout') toast.message(`${AWAITING_CONFIRM_WORD}：「${rerun.label}」留在发件箱里，Covey 收到后会执行`);
              else toast.error(opWords(res.phase === 'unsent' ? 'unsent' : 'failed', res.message) || '快捷重跑失败，可点进话题再试');
            });
          })}
        >
          <b><RotateCw aria-hidden="true" />{rerun.label}</b>
        </button>
      ) : null}
      {tFlags.rename ? (
        <button type="button" role="menuitem" className="pj-mi" data-testid="side-menu-topic-rename" onClick={act(() => { renaming = m.rid; emit(); })}>
          <b><Pen aria-hidden="true" />改名</b>
        </button>
      ) : null}
      {tFlags.pin ? (
        <button type="button" role="menuitem" className="pj-mi" onClick={act(() => pin(m.t, !pinned, m.row))}>
          <b><Pin aria-hidden="true" className={pinned ? 'pin-on' : undefined} />{pinned ? '取消置顶' : '置顶'}</b>
        </button>
      ) : null}
      {tFlags.move && (tFlags.moveOut || tFlags.moveTargets.length > 0) ? (
        <div className="tp-ctx-grp" role="group" aria-label="调整专项归属">
          {tFlags.moveOut ? (
            <button type="button" role="menuitem" className="pj-mi" data-testid="side-menu-move-out" onClick={act(() => moveTopicToProject(qc, m.t, null))}>
              <b><FolderOutput aria-hidden="true" />移出专项</b>
            </button>
          ) : null}
          {tFlags.moveTargets.map((p: SnapshotProject) => (
            <button
              key={p.key}
              type="button"
              role="menuitem"
              className="pj-mi"
              onClick={act(() => moveTopicToProject(qc, m.t, p.key, p.title))}
            >
              <b><FolderInput aria-hidden="true" /><span className="tp-ctx-trunc">归入「{p.title}」</span></b>
            </button>
          ))}
        </div>
      ) : null}
      {m.href ? (
        <>
          <button type="button" role="menuitem" className="pj-mi" onClick={act(() => window.open(m.href, '_blank', 'noopener,noreferrer'))}>
            <b><ExternalLink aria-hidden="true" />在新标签页打开</b>
          </button>
          <button
            type="button"
            role="menuitem"
            className="pj-mi"
            onClick={act(() => copyActionLink(m.href))}
          >
            <b><Link2 aria-hidden="true" />复制链接</b>
          </button>
        </>
      ) : null}
    </div>,
    portalRoot(),
  );
};
