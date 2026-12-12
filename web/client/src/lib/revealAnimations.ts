/** 保活池里的页 display:none 再露出来，浏览器会把里面的 CSS 动画全部从头再播（状态徽标轻弹出、步骤逐条上浮……），切回来的页
 *  要等 0.3–1 秒才看全。露出的那一帧调它：有终点的 CSS 动画直接放到终点，回来的页和离开时一样；一直转的（转圈、呼吸）照常。
 *  纯函数，单测在 scripts/switch-perf.test.mjs。 */
export function finishReplayedAnimations(root: Pick<Element, 'getAnimations'>): number {
  let n = 0;
  for (const a of root.getAnimations({ subtree: true })) {
    if (typeof CSSAnimation !== 'undefined' && !(a instanceof CSSAnimation)) continue;
    const end: CSSNumberish | undefined = a.effect?.getComputedTiming().endTime;
    if (typeof end !== 'number' || !Number.isFinite(end)) continue;
    a.finish();
    n += 1;
  }
  return n;
}
