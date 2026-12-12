/**
 * 认出这一页是发版之前打开、没刷新的旧页面以后（data/webBuild.ts）：页面看不见时（切到别的标签、飞书里切走）自动刷新，
 * 草稿先落盘、刷新不丢；看着的时候提示一次，可以马上刷新。Shell 挂一次。
 */
import { useEffect } from 'react';
import { toast } from 'sonner';
import { flushDrafts } from '@client/src/lib/conv-store';
import { useStale } from '../data/webBuild';
import { buildStaleToastOptions, STALE_TOAST_ID } from './toastConfig';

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
    toast('网页有新版本', buildStaleToastOptions(reload, () => {
      toast.dismiss(STALE_TOAST_ID);
    }));
    const onHide = (): void => {
      if (document.visibilityState === 'hidden') reload();
    };
    document.addEventListener('visibilitychange', onHide);
    return () => document.removeEventListener('visibilitychange', onHide);
  }, [stale]);
}
