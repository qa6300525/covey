// 按路由拆出去的页面怎么加载（T86 体检 #21a）。不用 React.lazy：它的块加载完以后，那一页是在“重试”优先级上渲染的，
// 这个优先级永远不会升级成必须完成；在跑的话题每秒都有快照、计时器的更新，一页渲染没做完就被打断重来，机器一忙就一直是空白
// （实测在跑的 T12 直接打开：React.lazy 90 秒都没画出来，没拆包的 28～36 秒）。这里块到了用一次普通的状态更新把页面换上，
// 普通更新 5 秒内一定做完。块已经取回来过（空闲预取、来过这一页）就直接画，不闪空白。
import React, { useEffect, useState } from 'react';

type Page = React.ComponentType<Record<string, never>>;
type Load = () => Promise<{ default: Page }>;

/** 块取不回来（发版后旧文件没了、断网）：刷新一次拿新的入口；这一会话里刷过还不行就把错误交给外面的错误页 */
const RELOAD_KEY = 'covey.chunk-reload';

export interface RoutePage {
  (): React.ReactElement | null;
  /** 先把块取回来（空闲预取用），不渲染 */
  preload: () => Promise<unknown>;
}

export function lazyRoute(load: Load): RoutePage {
  let mod: Page | null = null;
  let pending: Promise<Page> | null = null;
  const get = (): Promise<Page> => {
    pending ??= load().then((m: { default: Page }) => {
      mod = m.default;
      try {
        window.sessionStorage.removeItem(RELOAD_KEY);
      } catch {
        /* 无所谓 */
      }
      return mod;
    });
    pending.catch(() => {
      pending = null; // 下一次再取
    });
    return pending;
  };
  const RoutePageImpl = (): React.ReactElement | null => {
    const [C, setC] = useState<Page | null>(() => mod);
    const [err, setErr] = useState<unknown>(null);
    useEffect(() => {
      if (C) return undefined;
      let alive = true;
      get().then(
        (m: Page) => {
          if (alive) setC(() => m);
        },
        (e: unknown) => {
          if (!alive) return;
          try {
            if (!window.sessionStorage.getItem(RELOAD_KEY)) {
              window.sessionStorage.setItem(RELOAD_KEY, '1');
              window.location.reload();
              return;
            }
          } catch {
            /* 存不了就不刷新 */
          }
          setErr(e instanceof Error ? e : new Error('页面没加载出来'));
        },
      );
      return () => {
        alive = false;
      };
    }, [C]);
    if (err) throw err;
    return C ? <C /> : null;
  };
  const page = RoutePageImpl as RoutePage;
  page.preload = () => get().catch(() => undefined);
  return page;
}
