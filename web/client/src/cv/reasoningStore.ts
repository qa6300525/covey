/**
 * v63 思考块展开态持久化与 2 行实时滚动思考摘要纯逻辑（可直接被 Node 单测验证）。
 * 解决：live_events 32 条滑窗滚动或新 content 插入导致 NarrativeGroup.id 变化时，
 * 子组件局部 useState 被重置折叠的问题。
 */
export interface ReasoningSummary {
  lines: string[];
  chars: number;
  count: number;
}

function hashText(s: string): string {
  let h = 2166136261;
  const n = Math.min(s.length, 96);
  for (let i = 0; i < n; i += 1) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0).toString(36);
}

/** 根据思考片段首段前缀生成与滑窗位置/分组编号无关的稳定块标识 */
export function stableReasoningBlockKey(items: readonly string[]): string {
  const first = (items.find((x) => x.trim().length > 0) ?? '').trim();
  if (!first) return 'empty';
  return `r:${hashText(first)}`;
}

/** 提取尾部最多 2 行实时滚动思考摘要 + 总字符数 */
export function reasoningSummaryLines(items: readonly string[], maxLines = 2, maxLineChars = 120): ReasoningSummary {
  const cleaned = items.map((s) => s.trim()).filter(Boolean);
  if (!cleaned.length) return { lines: [], chars: 0, count: 0 };
  const chars = cleaned.reduce((acc, s) => acc + s.length, 0);
  const rawLines: string[] = [];
  for (const chunk of cleaned) {
    for (const ln of chunk.split(/\r?\n+/u)) {
      const t = ln.replace(/^>\s*/u, '').replace(/^[-*•]\s*/u, '').trim();
      if (t) rawLines.push(t);
    }
  }
  const tail = rawLines.slice(-maxLines).map((ln) => (ln.length > maxLineChars ? `${ln.slice(0, maxLineChars - 1)}…` : ln));
  return { lines: tail, chars, count: cleaned.length };
}

const MAX_TURNS = 80;

export class ExpandedReasoningStore {
  private readonly byTurn = new Map<string, Set<string>>();
  private readonly listeners = new Set<() => void>();

  private emit(): void {
    for (const fn of [...this.listeners]) fn();
  }

  subscribe(fn: () => void): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  isExpanded(turnKey: string, blockKey: string): boolean {
    if (!turnKey || !blockKey) return false;
    return this.byTurn.get(turnKey)?.has(blockKey) ?? false;
  }

  setExpanded(turnKey: string, blockKey: string, open: boolean): void {
    if (!turnKey || !blockKey) return;
    let set = this.byTurn.get(turnKey);
    if (open) {
      if (!set) {
        set = new Set<string>();
        this.byTurn.set(turnKey, set);
      }
      if (set.has(blockKey)) return;
      set.add(blockKey);
      // LRU 保有上限
      this.byTurn.delete(turnKey);
      this.byTurn.set(turnKey, set);
      while (this.byTurn.size > MAX_TURNS) {
        const oldest = this.byTurn.keys().next().value;
        if (oldest !== undefined) this.byTurn.delete(oldest);
      }
      this.emit();
    } else if (set?.has(blockKey)) {
      set.delete(blockKey);
      if (set.size === 0) this.byTurn.delete(turnKey);
      this.emit();
    }
  }

  toggle(turnKey: string, blockKey: string): boolean {
    const next = !this.isExpanded(turnKey, blockKey);
    this.setExpanded(turnKey, blockKey, next);
    return next;
  }

  clearTurn(turnKey: string): void {
    if (this.byTurn.delete(turnKey)) this.emit();
  }

  clearAll(): void {
    if (this.byTurn.size > 0) {
      this.byTurn.clear();
      this.emit();
    }
  }
}

export const expandedReasoningStore = new ExpandedReasoningStore();
