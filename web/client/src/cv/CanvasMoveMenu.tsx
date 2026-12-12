import React, { useCallback, useEffect, useMemo, useRef } from 'react';
import type { Editor } from '@tiptap/react';
import type { MemoryIndex } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Popover, PopoverContent } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from './m/Sheet';
import type { Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import { findItem, type Found } from './canvasKeys';
import { itemFrom } from './canvasBase';
import type { Menu } from './useCanvasDrag';

/** 记忆画布的「挪到…」菜单（Base UI Popover / Sheet）：桌面按把手坐标锚定在 .cv 内，手机收进底部抽屉 */
export const CanvasMoveMenu: React.FC<{
  menu: Menu | null;
  setMenu: (m: Menu | null) => void;
  editor: Editor | null;
  groups: V.CanvasGroup[];
  index: MemoryIndex;
  projects?: { key: string; title: string }[];
  pool: Pool;
  scope: V.CanvasScope;
  moveTo: (id: string, dest: V.Dest) => void;
}> = ({ menu, setMenu, editor, groups, index, projects, pool, scope, moveTo }) => {
  const desktop: boolean = useIsDesktop();
  const close = useCallback(() => setMenu(null), [setMenu]);
  const popRef = useRef<HTMLDivElement>(null);

  /* ---------- 挪到… ---------- */
  const menuItem: V.CanvasItem | null = useMemo(() => {
    if (!menu || !editor) return null;
    const f: Found | null = findItem(editor.state.doc, menu.id);
    return f ? itemFrom(f.node) : null;
  }, [menu, editor]);
  const scopes = useMemo(() => [...index.scopes, ...(projects ?? []).map((p) => ({ key: `p:${p.key}`, title: p.title }))], [index.scopes, projects]);
  const dests: V.Dest[] = useMemo(() => V.destinations(groups, scopes, pool, { scope, kind: menuItem?.kind }), [groups, scopes, pool, scope, menuItem?.kind]);
  const top: V.Dest[] = dests.filter((d) => !d.sub);
  const subs: V.Dest[] = dests.filter((d) => d.sub);
  const anchor = useMemo(
    () => (menu ? { getBoundingClientRect: () => DOMRect.fromRect({ x: menu.x, y: menu.y, width: 0, height: 0 }) } : null),
    [menu],
  );
  const here: string = menuItem ? V.sectionOf({ scope: menuItem.place.scope, project_key: menuItem.place.project_key, kind: menuItem.kind, said: menuItem.said }) : '';
  const open: boolean = Boolean(menu && menuItem);

  // 画布或外层容器滚动时收起虚拟锚点菜单，防止浮层脱离原行悬在半空
  useEffect(() => {
    if (!open || !desktop) return undefined;
    const onScroll = (e: Event): void => {
      if (popRef.current && e.target instanceof Node && popRef.current.contains(e.target)) return;
      close();
    };
    window.addEventListener('scroll', onScroll, { capture: true, passive: true });
    return () => window.removeEventListener('scroll', onScroll, { capture: true });
  }, [open, desktop, close]);

  if (!open || !menu || !menuItem) return null;

  const list = (
    <>
      {menu.sub ? (
        <>
          <button type="button" className="mcv-menu-back" onClick={() => setMenu({ ...menu, sub: false })} data-testid="memory-move-back">‹ {V.subWord(scope)}</button>
          {subs.length ? null : <div className="mcv-menu-h">还没有别的专项</div>}
        </>
      ) : desktop ? <div className="mcv-menu-h">挪到…</div> : null}
      {(menu.sub ? subs : top).map((d: V.Dest) => {
        const on: boolean = d.section === here && (!d.place || V.placeKey(d.place) === V.placeKey(menuItem.place));
        return (
          <button
            key={`${d.section}:${V.placeKey(d.place)}`}
            type="button"
            role="menuitem"
            className={on ? 'on' : ''}
            disabled={on}
            onClick={() => {
              setMenu(null);
              moveTo(menu.id, d);
            }}
          >
            {d.label}
          </button>
        );
      })}
      {!menu.sub && subs.length ? (
        <button type="button" role="menuitem" className="mcv-menu-sub" onClick={() => setMenu({ ...menu, sub: true })} data-testid="memory-move-sub">
          {V.subWord(scope)}<span aria-hidden="true">›</span>
        </button>
      ) : null}
    </>
  );

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open={open} onClose={close} />
        <Popover open={open} onOpenChange={(next: boolean) => { if (!next) setMenu(null); }}>
          <PopoverContent
            ref={popRef}
            anchor={anchor}
            side="bottom"
            align="start"
            sideOffset={4}
            role="menu"
            aria-label="挪到"
            data-testid="memory-move-menu"
            className="mcv-menu mcv-menu-base p-1"
          >
            {list}
          </PopoverContent>
        </Popover>
      </>
    );
  }

  return (
    <Sheet open={open} onClose={close} title={menu.sub ? V.subWord(scope) : '挪到…'} className="mcv-menu-sheet">
      <div className="mcv-menu mcv-menu-in-sheet" role="menu" data-testid="memory-move-menu">
        {list}
      </div>
    </Sheet>
  );
};
