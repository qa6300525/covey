import { useEffect, useRef } from 'react';

/**
 * 弹窗和抽屉打开时按 Esc 关闭。
 *
 * 监听只跟着 `open` 装卸：`onClose` 和 `blocked` 放在 ref 里读最新值。父组件常把
 * `onClose={() => ...}` 写成内联函数，每次轮询重渲染都是新引用；要是放进 effect 依赖，
 * 和它写在同一个 effect 里的初始化（重新预检、清空输入、重拉日志）就会跟着反复重跑，
 * 弹窗看起来一闪一闪。
 */
export function useEscapeClose(open: boolean, onClose: () => void, blocked = false): void {
  const latest = useRef({ onClose, blocked });
  latest.current = { onClose, blocked };
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !latest.current.blocked) latest.current.onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [open]);
}
