/* 冷启静默期（T1081 二期）：首份线上快照落地后 600 毫秒内，FLIP 不起动画、页面不起过渡（Shell.tsx 给 .cv 挂 .cv-boot）。
 * 首屏刚换上线上数据时几十个元素一起动，正好撞上第一下点击（T1087 实测桌面冷启点击 INP 1.2–1.7 秒） */
let quiet = true;
export const bootQuiet = (): boolean => quiet;
export const endBootQuiet = (): void => {
  quiet = false;
};
export const BOOT_QUIET_MS = 600;
/** 最长静默多久（从外壳挂上算）：离线冷启时首份线上快照一直不来，到点照样放开 */
export const BOOT_QUIET_MAX_MS = 3000;
/** 静默期还剩多久：线上快照到了是再等 600 毫秒，没到是等到挂上后满 3 秒；两样都不超过挂上后 3 秒（纯函数，单测在 scripts/flip.test.mjs） */
export function bootQuietLeft(fetched: boolean, startedAt: number, now: number): number {
  const left: number = Math.max(0, startedAt + BOOT_QUIET_MAX_MS - now);
  return fetched ? Math.min(BOOT_QUIET_MS, left) : left;
}
