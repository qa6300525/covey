import { useEffect, useState } from 'react';
import { ticker } from '@client/src/cv/tick';

const QUERY = '(min-width: 1024px)';

/** 桌面（≥1024px）：侧栏 + 两栏；否则顶栏 + 底部标签 */
export function useIsDesktop(): boolean {
  const [on, setOn] = useState<boolean>(() => typeof window !== 'undefined' && window.matchMedia(QUERY).matches);
  useEffect(() => {
    const mql: MediaQueryList = window.matchMedia(QUERY);
    const onChange = (): void => setOn(mql.matches);
    mql.addEventListener('change', onChange);
    onChange();
    return () => mql.removeEventListener('change', onChange);
  }, []);
  return on;
}

/** 每隔 ms 重算一次“现在”（毫秒），给“最后同步”的灰点用；和 useTick 共用一个计时器（cv/tick.ts） */
export function useNow(ms: number): number {
  const [now, setNow] = useState<number>(() => Date.now());
  useEffect(() => ticker.subscribe(ms, setNow), [ms]);
  return now;
}
