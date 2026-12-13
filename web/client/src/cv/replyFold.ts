/**
 * UP-13（纯前端）：手机端长回复默认折叠、一键展开无损原稿。
 * - 不截断、不改写 turn.body：折叠仅用 CSS max-height 视觉裁切，展开即完整无损原稿（严保 T292 表格 <br> 与代码块）。
 * - 桌面端（>=1024px）永不折叠；进行中轮次、隐藏正文、搜索/目录跳转高亮轮次不折叠。
 */

export const MOBILE_FOLD_MIN_CHARS = 600;
export const MOBILE_FOLD_MIN_LINES = 16;
export const MOBILE_FOLD_MAX_HEIGHT_PX = 320;

export interface ReplyStats {
  chars: number;
  lines: number;
}

export function replyStats(body: string): ReplyStats {
  const trimmed: string = body.trim();
  if (!trimmed) return { chars: 0, lines: 0 };
  return {
    chars: trimmed.length,
    lines: trimmed.split(/\r?\n/u).length,
  };
}

export interface MobileFoldCheck {
  desktop: boolean;
  live?: boolean;
  hideBody?: boolean;
  highlighted?: boolean;
}

export function shouldFoldMobileReply(body: string | null | undefined, opts: MobileFoldCheck): boolean {
  if (!body || opts.desktop || opts.live || opts.hideBody || opts.highlighted) return false;
  const stats: ReplyStats = replyStats(body);
  return stats.chars >= MOBILE_FOLD_MIN_CHARS || stats.lines >= MOBILE_FOLD_MIN_LINES;
}

export function replyFoldButtonText(expanded: boolean, stats: ReplyStats): string {
  if (expanded) return '收起长回复';
  if (stats.chars >= MOBILE_FOLD_MIN_CHARS) {
    return `展开完整原稿（约 ${stats.chars.toLocaleString('en-US')} 字）`;
  }
  return `展开完整原稿（${stats.lines} 行）`;
}
