/** 应用品牌名：全名用于 manifest、默认标题与安装提示，简称用于窄空间与子页标题后缀 */
export const APP_FULL_NAME = 'Covey · 我的 AI 团队';
export const APP_SHORT_NAME = 'Covey';

/** 生成浏览器标签页标题：子页用“页面 · Covey”保持紧凑，无子页或等于品牌名时用全名 */
export function formatDocTitle(raw?: string | null): string {
  const trimmed = (raw ?? '').trim();
  if (!trimmed || trimmed === APP_SHORT_NAME || trimmed === APP_FULL_NAME) {
    return APP_FULL_NAME;
  }
  return `${trimmed} · ${APP_SHORT_NAME}`;
}
