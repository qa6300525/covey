/** 负责人头像选择器与灯箱无障碍辅助纯逻辑：简短梗名提炼、跨专项在用状态计算、分组筛选、键盘网格移动与顶层模态判断。 */
import type { ProjectAvatarName, SnapshotProject } from '@shared/api.interface';

export type AvatarUsageKind = 'current' | 'used' | 'free';

export interface AvatarUsageMeta {
  readonly kind: AvatarUsageKind;
  readonly badge: string;
  readonly detail: string;
  readonly others: readonly string[];
}

export interface AvatarGroupLike {
  readonly key: string;
  readonly title: string;
  readonly items: readonly ProjectAvatarName[];
}

export const DESKTOP_PICKER_TARGET_W = 660;
export const DESKTOP_PICKER_MAX_H = 540;
export const DESKTOP_PICKER_GRID_SIZE = 48;
export const PHONE_PICKER_GRID_SIZE = 56;
export const DESKTOP_PICKER_PREVIEW_SIZE = 156;
export const PHONE_PICKER_PREVIEW_SIZE = 96;

/** 从完整头像名称（如「This Is Fine · 一切正常」）提取卡片下方的简短展示名；不含分隔点时保留全文。 */
export function shortAvatarLabel(fullLabel: string): string {
  const trimmed: string = fullLabel.trim();
  if (!trimmed) return '';
  const parts: string[] = trimmed
    .split(/\s*·\s*/u)
    .map((part: string) => part.trim())
    .filter(Boolean);
  return parts.length > 0 ? parts[parts.length - 1] : trimmed;
}

/** 统计除当前专项外，其他在做的专项正在使用的头像，避免新选头像在侧栏撞脸。 */
export function usedAvatarsByOthers(
  projects: readonly Pick<SnapshotProject, 'key' | 'title' | 'avatar' | 'status'>[],
  currentProjectKey: string,
): Map<string, string[]> {
  const map = new Map<string, string[]>();
  for (const p of projects) {
    if (p.key === currentProjectKey || !p.avatar) continue;
    if (p.status === '做完' || p.status === '收起' || p.status === '已取消') continue;
    const arr: string[] = map.get(p.avatar) ?? [];
    arr.push(p.title);
    map.set(p.avatar, arr);
  }
  return map;
}

function formatOtherProjects(others: readonly string[]): string {
  const shown: string = others.slice(0, 2).map((title: string) => `「${title}」`).join('、');
  return others.length > 2 ? `${shown}等 ${others.length} 个专项` : shown;
}

/** 生成候选头像在预览区与读屏中的统一状态说明。 */
export function avatarUsageMeta(
  name: ProjectAvatarName,
  currentAvatar: string | undefined,
  usedByOthers: ReadonlyMap<string, readonly string[]>,
): AvatarUsageMeta {
  const others: readonly string[] = usedByOthers.get(name) ?? [];
  if (currentAvatar === name) {
    return {
      kind: 'current',
      badge: '当前头像',
      detail: others.length > 0 ? `本专项正在使用（另与${formatOtherProjects(others)}共用）` : '本专项正在使用',
      others,
    };
  }
  if (others.length > 0) {
    return {
      kind: 'used',
      badge: '在用',
      detail: `在做的专项${formatOtherProjects(others)}正在用`,
      others,
    };
  }
  return {
    kind: 'free',
    badge: '空闲可用',
    detail: '目前没有其他在做的专项使用',
    others: [],
  };
}

/** 按分组过滤候选列表；始终跳过空分组，避免扩图或筛选边界出现空标题。 */
export function filterAvatarGroups<G extends AvatarGroupLike>(groups: readonly G[], activeGroup: string): G[] {
  const nonEmpty: G[] = groups.filter((g: G) => g.items.length > 0);
  if (activeGroup === 'all') return nonEmpty;
  const matched: G[] = nonEmpty.filter((g: G) => g.key === activeGroup);
  return matched.length > 0 ? matched : nonEmpty;
}

/** 解析当前预览展示的头像：优先悬停/聚焦/点选中的候选，其次当前在用头像，最后回退首项。 */
export function resolvePickerPreview(
  visibleNames: readonly ProjectAvatarName[],
  focused: ProjectAvatarName | null,
  currentAvatar: string | undefined,
): ProjectAvatarName | null {
  if (visibleNames.length === 0) return null;
  if (focused && visibleNames.includes(focused)) return focused;
  if (currentAvatar && visibleNames.includes(currentAvatar as ProjectAvatarName)) {
    return currentAvatar as ProjectAvatarName;
  }
  return visibleNames[0];
}

/** 在按分组拆开的候选网格中响应方向键与 Home/End：左右线性跨组，上下组内按列移动并在跨组时保持同列对齐。 */
export function moveGridFocus(
  groups: readonly (readonly ProjectAvatarName[])[],
  current: ProjectAvatarName | null,
  key: string,
  cols: number,
): ProjectAvatarName | null {
  const nonEmpty: readonly (readonly ProjectAvatarName[])[] = groups.filter((items: readonly ProjectAvatarName[]) => items.length > 0);
  if (nonEmpty.length === 0) return null;
  const flat: ProjectAvatarName[] = nonEmpty.flat();
  if (key === 'Home') return flat[0];
  if (key === 'End') return flat[flat.length - 1];
  if (key === 'ArrowRight') {
    const idx: number = current ? flat.indexOf(current) : -1;
    return flat[idx < 0 ? 0 : Math.min(flat.length - 1, idx + 1)];
  }
  if (key === 'ArrowLeft') {
    const idx: number = current ? flat.indexOf(current) : -1;
    return flat[idx < 0 ? 0 : Math.max(0, idx - 1)];
  }
  if (key !== 'ArrowDown' && key !== 'ArrowUp') return null;

  const step: number = Math.max(1, Math.floor(cols));
  let gi = -1;
  let ii = -1;
  if (current) {
    for (let g = 0; g < nonEmpty.length; g += 1) {
      const found: number = nonEmpty[g].indexOf(current);
      if (found >= 0) {
        gi = g;
        ii = found;
        break;
      }
    }
  }
  if (gi < 0) return flat[0];

  const items: readonly ProjectAvatarName[] = nonEmpty[gi];
  const row: number = Math.floor(ii / step);
  const col: number = ii % step;
  const totalRows: number = Math.ceil(items.length / step);

  if (key === 'ArrowDown') {
    if (row + 1 < totalRows) {
      return items[Math.min(items.length - 1, (row + 1) * step + col)];
    }
    if (gi + 1 < nonEmpty.length) {
      const nextItems: readonly ProjectAvatarName[] = nonEmpty[gi + 1];
      return nextItems[Math.min(nextItems.length - 1, col)];
    }
    return items[ii];
  }

  if (row > 0) {
    return items[(row - 1) * step + col];
  }
  if (gi > 0) {
    const prevItems: readonly ProjectAvatarName[] = nonEmpty[gi - 1];
    const lastRowStart: number = Math.floor((prevItems.length - 1) / step) * step;
    return prevItems[Math.min(prevItems.length - 1, lastRowStart + col)];
  }
  return items[ii];
}

/** 计算模态弹层焦点陷阱中按 Tab / Shift+Tab 的下一个目标下标。 */
export function nextTrapFocusIndex(count: number, currentIndex: number, shiftKey: boolean): number {
  if (count <= 0) return -1;
  if (currentIndex < 0 || currentIndex >= count) return shiftKey ? count - 1 : 0;
  return shiftKey ? (currentIndex - 1 + count) % count : (currentIndex + 1) % count;
}

function effectiveZIndex(el: HTMLElement): number {
  let cur: HTMLElement | null = el;
  while (cur && cur !== document.body && cur !== document.documentElement) {
    const z: string = window.getComputedStyle(cur).zIndex;
    if (z && z !== 'auto') {
      const parsed: number = Number.parseInt(z, 10);
      if (Number.isFinite(parsed)) return parsed;
    }
    cur = cur.parentElement;
  }
  return 0;
}

function isElementVisibleModal(el: HTMLElement): boolean {
  if (el.hidden || el.inert || el.closest('[hidden], [inert]')) return false;
  const st: CSSStyleDeclaration = window.getComputedStyle(el);
  return st.display !== 'none' && st.visibility !== 'hidden';
}

/** 判断指定模态弹层上方是否叠着更高层级的可见模态框（例如打开灯箱后再按 ⌘K 呼出快速切换）。 */
export function isDialogCoveredByHigherModal(dialog: HTMLElement | null, doc: Document | null = typeof document !== 'undefined' ? document : null): boolean {
  if (!dialog || !doc) return false;
  const ownZ: number = effectiveZIndex(dialog);
  const modals: NodeListOf<HTMLElement> = doc.querySelectorAll<HTMLElement>('[role="dialog"][aria-modal="true"]');
  for (const other of modals) {
    if (other === dialog || dialog.contains(other) || !isElementVisibleModal(other)) continue;
    const otherZ: number = effectiveZIndex(other);
    if (otherZ > ownZ) return true;
    if (otherZ === ownZ && Boolean(dialog.compareDocumentPosition(other) & Node.DOCUMENT_POSITION_FOLLOWING)) {
      return true;
    }
  }
  return false;
}
