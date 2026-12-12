/* 对话区左边的刻度导航（T621）用的纯函数：刻度间距、长短，哪一条是眼前这条，预览卡放在哪。不引别的模块，npm run test:rail 直接跑。 */

/** 一条刻度：对话里你说的一句（管家、负责人页）或一轮（话题页） */
export interface Mark {
  /** 跳过去时找的 data-seq */
  seq: number;
  /** 大厅/负责人页混排多说话人时限定目标 topic_key，防止同序号串跳 */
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

/** 刻度的长度（px）：眼前这条最长，鼠标指着的那条也一样长（颜色不同）。
 *  T779 去掉了“旁边几条依次变长”的放大镜：每挪一条就有七条一起伸缩，看着一直在跳 */
export const LEN = { base: 10, hover: 26, active: 26 };
export function tickLength(i: number, active: number, hover: number | null): number {
  if (hover !== null && i === hover) return LEN.hover;
  return i === active ? LEN.active : LEN.base;
}

/** 已经指着一条时，鼠标要越过它的上下边多少像素才换到旁边那条（不超过半条间距） */
export const STICK = 3;

/**
 * 鼠标指着第几条（T779）：y 是鼠标在刻度区里的纵坐标，每条占 g 高，共 n 条。
 * 已经指着 prev 时，鼠标还在它上下各外扩 STICK 的范围里就不换：刻度只有 3~10px 高，手一抖、按下到松开挪了一两像素，
 * 预览卡就换成了旁边那条，点下去跳到的也不是看着的那条。
 */
export function pickIndex(y: number, g: number, n: number, prev: number | null): number {
  const raw: number = Math.max(0, Math.min(n - 1, Math.floor(y / g)));
  if (prev === null || prev === raw || prev < 0 || prev >= n) return raw;
  const s: number = Math.min(STICK, g / 2);
  return y >= prev * g - s && y < (prev + 1) * g + s ? prev : raw;
}

/** 视口里“眼前这条”的基准线：滚动区顶上往下这么多比例处。跳过去的那条居中摆，基准线放在正中它才算眼前这条 */
const READ_LINE = 0.5;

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

/**
 * 按刻度列表解析每个刻度在滚动区中的纵坐标（纯函数，供 JumpRail 与单测）：
 * 刻度带 topicKey（大厅/负责人混排）时严格按 (topicKey, seq) 匹配，窗口外未挂载返回 null，绝不回落到无 topicKey 的 seq 错指其他说话人。
 */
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

/** 仅在对话滚动区真实纵向溢出且具备左右留白空间时展示左侧刻度条，避免短对话或窄分屏左侧紧贴正文 */
export const JUMP_RAIL_MIN_OVERFLOW = 64;
export const JUMP_RAIL_MIN_WIDTH = 860;
/** 首次划入刻度条的悬停意图延迟（ms）：横穿分屏窗格边界路过刻度区时不误弹挡字；已展开态切换刻度仍零延迟 */
export const JUMP_RAIL_HOVER_DELAY_MS = 140;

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
