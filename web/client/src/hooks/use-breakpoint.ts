import { useEffect, useState } from 'react';

/** 电脑外壳（≥768px）：侧栏 + 主栏，没有底部标签栏；更窄是手机：顶栏 + 底部标签 */
const DESKTOP = '(min-width: 768px)';
/** 宽屏（≥1024px）：侧栏展开、右栏在右边；768–1023（平板竖屏、飞书桌面窄窗）侧栏只有图标，右栏挪到主栏下面（T1253） */
const WIDE = '(min-width: 1024px)';

function useMedia(query: string): boolean {
  const [on, setOn] = useState<boolean>(() => typeof window !== 'undefined' && window.matchMedia(query).matches);
  useEffect(() => {
    const mql: MediaQueryList = window.matchMedia(query);
    const onChange = (): void => setOn(mql.matches);
    mql.addEventListener('change', onChange);
    onChange();
    return () => mql.removeEventListener('change', onChange);
  }, [query]);
  return on;
}

/** 电脑外壳（≥768px）：侧栏 + 主栏；否则顶栏 + 底部标签 */
export function useIsDesktop(): boolean {
  return useMedia(DESKTOP);
}

/** 宽屏（≥1024px）：右栏在右边、侧栏可以展开；窄一些的电脑外壳里右栏挪到主栏下面、侧栏只有图标 */
export function useIsWide(): boolean {
  return useMedia(WIDE);
}
