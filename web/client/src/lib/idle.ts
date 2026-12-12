/* 让路的几种时机（T1081）：空闲时做（requestIdleCallback，Safari 没有就退回定时器）、点击处理完、请求发出去以后再改界面。
 * 纯浏览器小工具，不碰 React。 */

type IdleHandle = number;
interface IdleWin {
  requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number;
  cancelIdleCallback?: (h: number) => void;
}

/** 空闲时跑 fn（最晚 timeout 毫秒后一定跑）；返回取消函数 */
export function whenIdle(fn: () => void, timeout = 1500): () => void {
  if (typeof window === 'undefined') {
    fn();
    return () => undefined;
  }
  const w = window as unknown as IdleWin;
  if (typeof w.requestIdleCallback === 'function') {
    const h: IdleHandle = w.requestIdleCallback(fn, { timeout });
    return () => w.cancelIdleCallback?.(h);
  }
  const t: number = window.setTimeout(fn, 200);
  return () => window.clearTimeout(t);
}

/**
 * 请求已经发出去以后再改界面（T765 F2 停止按钮的做法，T1081 推到发话、答题）：点击里直接 setState，React 会在点击事件结束时
 * 同步把整段对话重画一遍，请求要排在这次渲染后面才真正发出（axios 的拦截器、react-query 的 mutate 都走微任务）。
 * 放到下一个任务（宏任务）里，微任务里的请求先发出去
 */
export function afterSend(fn: () => void): void {
  if (typeof window === 'undefined') fn();
  else window.setTimeout(fn, 0);
}

/** 同一帧里多次调用只跑最后一次（滚动、键盘这类高频事件按帧合并） */
export function perFrame<A extends unknown[]>(fn: (...a: A) => void): ((...a: A) => void) & { cancel: () => void } {
  let id = 0;
  let last: A | null = null;
  const run = (...a: A): void => {
    last = a;
    if (id) return;
    id = window.requestAnimationFrame(() => {
      id = 0;
      const args: A | null = last;
      last = null;
      if (args) fn(...args);
    });
  };
  run.cancel = (): void => {
    if (id) window.cancelAnimationFrame(id);
    id = 0;
    last = null;
  };
  return run;
}
