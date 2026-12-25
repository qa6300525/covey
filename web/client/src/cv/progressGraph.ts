import type { ProgressLink, ProgressMetric, ProgressNode } from '@shared/projectProgress';

export const CARD_W = 150;
export const CARD_H = 60;
const STEP_X = CARD_W + 54;
const STEP_Y = CARD_H + 32;
export interface Position { x: number; y: number }
interface Edge extends ProgressLink { to: string; path: string }

/** Each branch starts at its first known attempt. Skip edges use the gutter above the target row. */
export function progressLayout(nodes: ProgressNode[]) {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const rank = (id: string): number => {
    const known = depth.get(id);
    if (known !== undefined) return known;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const node = byId.get(id);
    const value = Math.max(0, ...(node?.parents ?? []).filter((p) => byId.has(p.id)).map((p) => rank(p.id) + 1));
    depth.set(id, value);
    visiting.delete(id);
    return value;
  };
  const positions = new Map<string, Position>();
  const heights: number[] = [];
  const ordered = [...nodes].sort((a, b) => rank(a.id) - rank(b.id) || a.group.localeCompare(b.group, 'zh') || b.at - a.at || a.id.localeCompare(b.id));
  for (const n of ordered) {
    const col = rank(n.id);
    const row = heights[col] ?? 0;
    positions.set(n.id, { x: 14 + col * STEP_X, y: 22 + row * STEP_Y });
    heights[col] = row + 1;
  }
  const edges: Edge[] = [];
  for (const n of nodes) {
    const to = positions.get(n.id)!;
    n.parents.forEach((p, index) => {
      const from = positions.get(p.id);
      if (!from) return;
      const x = from.x + CARD_W;
      const y = from.y + CARD_H / 2;
      const end = to.y + CARD_H / 2 + (index - (n.parents.length - 1) / 2) * 7;
      const gutter = to.y - 11 - index * 3;
      const path = to.x - from.x === STEP_X
        ? `M${x},${y} C${x + 32},${y} ${to.x - 32},${end} ${to.x - 3},${end}`
        : `M${x},${y} h18 V${gutter} H${to.x - 20} V${end} H${to.x - 3}`;
      edges.push({ ...p, to: n.id, path });
    });
  }
  return { positions, edges, width: Math.max(1, heights.length) * STEP_X - 26, height: Math.max(1, ...heights) * STEP_Y + 4 };
}

export function difference(now: ProgressMetric, then: ProgressMetric): string {
  if (now.name !== then.name || now.unit !== then.unit || !now.basis || now.basis !== then.basis) return '口径不同';
  const delta = Number((now.value - then.value).toPrecision(10));
  return `${delta > 0 ? '+' : ''}${delta}${now.unit === '%' ? ' 个百分点' : now.unit}`;
}

export function matchesAttempt(n: ProgressNode, q: string, number?: number | null): boolean {
  return [n.title, n.group, n.id, n.reason, n.result, n.choice, n.evidence, `#${n.job_id}`, number ? `T${number}` : '']
    .some((v) => v?.toLowerCase().includes(q.trim().toLowerCase()));
}

export interface ProgressHomeMode {
  collapsed: boolean;
  showTools: boolean;
  showMetrics: boolean;
  showBody: boolean;
  toggleLabel: string;
  toggleExpanded: boolean;
}

/** 手机窄屏（!desktop，与 .cv.m / useIsDesktop <1024px 同源）默认完全收起顶部进度摘要主体，仅保留触发入口；桌面端保持默认展开展示。 */
export function progressHomeMode(desktop: boolean, expanded: boolean): ProgressHomeMode {
  return {
    collapsed: !desktop,
    showTools: desktop,
    showMetrics: desktop,
    showBody: desktop,
    toggleLabel: expanded ? '收起完整进展' : '展开完整进展',
    toggleExpanded: expanded,
  };
}
