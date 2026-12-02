/**
 * 认出这一页是发版之前打开、没刷新的旧页面以后（cv/webBuild.ts）：页面看不见时（切到别的标签、飞书里切走）自动刷新，
 * 草稿先落盘、刷新不丢；看着的时候提示一次，可以马上刷新。Shell 挂一次。
 */
import { useEffect } from 'react';
import { toast } from 'sonner';
import { flushDrafts } from '@client/src/lib/conv-store';
import { useStale } from './webBuild';

const TOAST_ID = 'covey-web-stale';

function reload(): void {
  flushDrafts();
  window.location.reload();
}

export function useStaleReload(): void {
  const stale: boolean = useStale();
  useEffect(() => {
    if (!stale || typeof document === 'undefined') return undefined;
    if (document.visibilityState === 'hidden') {
      reload();
      return undefined;
    }
    toast('网页有新版本', {
      id: TOAST_ID,
      description: '这一页还是旧的：切到别处再回来会自动换成新版，草稿不丢',
      duration: Infinity,
      action: { label: '现在刷新', onClick: reload },
    });
    const onHide = (): void => {
      if (document.visibilityState === 'hidden') reload();
    };
    document.addEventListener('visibilitychange', onHide);
    return () => document.removeEventListener('visibilitychange', onHide);
  }, [stale]);
}
