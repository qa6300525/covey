/* 对话区左边的刻度导航（T621 / W50 UI-A3）用的纯函数：刻度间距、长短、位置表二分查找、滞回防抖、预览卡位置。不引别的模块，npm run test:rail 直接跑。 */

/** 一条刻度：对话里你说的一句（管家、负责人页）或一轮（话题页） */
export interface Mark {
  /** 跳过去时找的 data-seq */
  seq: number;
  /** 多说话人混排时限定目标 topic_key，防止同序号串跳 */
  topicKey?: string;
  /** 卡片标题：你说的那句（话题页是这一轮的概括） */
  title: string;
  /** 卡片正文：它怎么答的，取开头 */
  body: string;
  /** 卡片右上角：第几轮、几点 */
  meta: string;
  /** 不是你说的（Covey 自己接着做的一轮、负责人或管家转来的）：刻度淡一点 */
  quiet?: boolean;
}

/** 两条刻度的间距（px）：条数少时宽松，多了压紧，最紧 GAP_MIN */
export const GAP_MAX = 10;
export const GAP_MIN = 3;
export function gap(n: number, room: number): number {
  if (n <= 1) return GAP_MAX;
  return Math.max(GAP_MIN, Math.min(GAP_MAX, Math.floor(room / n)));
}

/** 刻度的长度（px）：保留 near 字段向后兼容旧单测；UI-A3 JumpRail 使用 stableTickLength 消除相邻波浪伸缩跳动 */
export const LEN = { base: 10, near: [26, 19, 14, 12] as const, active: 26, hover: 26 };
export function tickLength(i: number, active: number, hover: number | null): number {
  if (hover !== null) {
    const d: number = Math.abs(i - hover);
    if (d < LEN.near.length) return LEN.near[d];
  }
  return i === active ? LEN.active : LEN.base;
}

/** 防跳动刻度宽度：仅拉长当前所在刻度与悬停刻度，避免相邻 7 条一起伸缩造成视觉跳动 */
export function stableTickLength(i: number, active: number, hover: number | null): number {
  if (hover !== null && i === hover) return LEN.hover;
  return i === active ? LEN.active : LEN.base;
}

/** 已经指着一条时，鼠标要越过它的上下边多少像素才换到旁边那条（不超过半条间距） */
export const STICK = 3;

/**
 * 鼠标指着第几条（滞回防手抖）：y 是鼠标在刻度区里的纵坐标，每条占 g 高，共 n 条。
 * 已经指着 prev 时，在它上下各外扩 STICK 像素内不切换，防止点击微抖导致预览卡与跳转目标错位。
 */
export function pickIndex(y: number, g: number, n: number, prev: number | null): number {
  const raw: number = Math.max(0, Math.min(n - 1, Math.floor(y / g)));
  if (prev === null || prev === raw || prev < 0 || prev >= n) return raw;
  const s: number = Math.min(STICK, g / 2);
  return y >= prev * g - s && y < (prev + 1) * g + s ? prev : raw;
}

/** 视口里“眼前这条”的基准线：滚动区顶上往下这么多比例处。跳过去的那条居中摆，基准线放在正中它才算眼前这条 */
export const READ_LINE = 0.5;

/**
 * 眼前这条：顶边在基准线以上的最后一条。tops 是每条在滚动内容里的位置，没画出来的（话题页收起的更早几轮）是 null。
 * 贴着底部时就是最后一条画出来的；一条都没过基准线时是第一条画出来的。
 */
export function activeIndex(tops: (number | null)[], view: { top: number; client: number; height: number }): number {
  let first = -1;
  let last = -1;
  let hit = -1;
  const line: number = view.top + view.client * READ_LINE;
  tops.forEach((t: number | null, i: number) => {
    if (t === null) return;
    if (first < 0) first = i;
    last = i;
    if (t <= line) hit = i;
  });
  if (last < 0) return tops.length - 1;
  if (view.height - view.top - view.client < 4) return last;
  return hit >= 0 ? hit : first;
}

/** 缓存的位置表条目：仅包含已挂载 DOM 的刻度索引与滚动区纵坐标 */
export interface MarkPosition {
  index: number;
  top: number;
}

/** 从 tops 构建位置表并检测是否单调递增（供滚动期 O(log N) 二分查找） */
export function buildMarkPositions(tops: readonly (number | null)[]): { positions: MarkPosition[]; monotonic: boolean } {
  const positions: MarkPosition[] = [];
  let monotonic = true;
  let prevTop = -Infinity;
  for (let i = 0; i < tops.length; i += 1) {
    const t: number | null = tops[i];
    if (t === null) continue;
    if (t < prevTop) monotonic = false;
    prevTop = t;
    positions.push({ index: i, top: t });
  }
  return { positions, monotonic };
}

/** 按缓存的升序位置表用 scrollTop 二分查找当前“眼前这条”刻度索引（滚动期零 DOM 布局强测） */
export function activeIndexFromPositions(
  positions: readonly MarkPosition[],
  totalMarks: number,
  view: { top: number; client: number; height: number },
): number {
  if (!positions.length) return Math.max(0, totalMarks - 1);
  if (view.height - view.top - view.client < 4) return positions[positions.length - 1].index;
  const line: number = view.top + view.client * READ_LINE;
  if (positions[0].top > line) return positions[0].index;
  let lo = 0;
  let hi: number = positions.length - 1;
  while (lo < hi) {
    const mid: number = (lo + hi + 1) >> 1;
    if (positions[mid].top <= line) lo = mid;
    else hi = mid - 1;
  }
  return positions[lo].index;
}

/** 按刻度列表解析每个刻度在滚动区中的纵坐标；带 topicKey 时严格按 (topicKey, seq) 匹配 */
export function resolveMarkTops(
  marks: readonly Pick<Mark, 'seq' | 'topicKey'>[],
  nodes: readonly { seq: number; topicKey?: string; top: number }[],
): (number | null)[] {
  const atByTopic = new Map<string, number>();
  const atBySeq = new Map<number, number>();
  for (const n of nodes) {
    if (!atBySeq.has(n.seq)) atBySeq.set(n.seq, n.top);
    if (n.topicKey) {
      const k = `${n.topicKey}:${n.seq}`;
      if (!atByTopic.has(k)) atByTopic.set(k, n.top);
    }
  }
  return marks.map((m) => (
    m.topicKey ? (atByTopic.get(`${m.topicKey}:${m.seq}`) ?? null) : (atBySeq.get(m.seq) ?? null)
  ));
}

/** 预览卡的顶边：和指着的刻度对齐（卡片标题那一行对着刻度），不出滚动区上下沿 */
export function cardTop(tickY: number, cardH: number, boxH: number, pad = 8): number {
  const want: number = tickY - 22;
  return Math.max(pad, Math.min(want, boxH - cardH - pad));
}

/** 一行字：去掉 Markdown 记号、压成一行，超长截断 */
export function oneLine(s: string, max: number): string {
  const t: string = (s || '')
    .replace(/```[\s\S]*?(```|$)/gu, ' ')
    .replace(/!?\[([^\]]*)\]\([^)]*\)/gu, '$1')
    .replace(/^\s*(#{1,6}|[-*+]|\d+[.)]|>)\s+/gmu, '')
    .replace(/[*`~|]+/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
  return t.length > max ? `${t.slice(0, max)}…` : t;
}

/** 仅在对话滚动区真实纵向溢出且具备左右留白空间时展示左侧刻度条 */
export const JUMP_RAIL_MIN_OVERFLOW = 64;
export const JUMP_RAIL_MIN_WIDTH = 680;
/** 首次划入刻度条的悬停意图延迟（ms）：路过时不误弹挡字；已展开态切换刻度零延迟 */
export const JUMP_RAIL_HOVER_DELAY_MS = 120;

export function shouldShowJumpRail(
  marksCount: number,
  box: { scrollHeight: number; clientHeight: number; clientWidth: number },
): boolean {
  if (marksCount < 2) return false;
  if (box.clientHeight <= 0 || box.clientWidth < JUMP_RAIL_MIN_WIDTH) return false;
  return box.scrollHeight > box.clientHeight + JUMP_RAIL_MIN_OVERFLOW;
}

/** 判定指针坐标是否仍在刻度区矩形范围内（含微小容差），用于浏览器漏发 pointerleave 时的兜底收起 */
export function isPointInsideRect(
  x: number,
  y: number,
  rect: { left: number; right: number; top: number; bottom: number },
  pad = 2,
): boolean {
  return x >= rect.left - pad && x <= rect.right + pad && y >= rect.top - pad && y <= rect.bottom + pad;
}
