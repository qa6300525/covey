import React, { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation } from 'react-router-dom';
import { WifiOff } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot, useSnapshotTier, type SnapshotTier } from '@client/src/hooks/use-workbench';
import { useSyncedAt } from '@client/src/lib/syncMeta';
import { Dot } from './ui';

type SlotListener = () => void;
let inlineHostEl: HTMLElement | null = null;
const slotListeners = new Set<SlotListener>();

/** 注册手机端会话详情页 / 全屏抽屉的流内挂载容器：同一时刻全局严格只渲染唯一一条 OfflineBar，不重复挂 DOM、不压消息 */
export function registerInlineOfflineHost(el: HTMLElement | null): void {
  if (inlineHostEl === el) return;
  inlineHostEl = el;
  for (const fn of slotListeners) fn();
}

/** 仅当当前全局挂点仍是本槽位时才释放，避免保活页交叉切换时误清已激活页的槽位 */
export function unregisterInlineOfflineHost(el: HTMLElement | null): void {
  if (!el || inlineHostEl !== el) return;
  inlineHostEl = null;
  for (const fn of slotListeners) fn();
}

function useInlineOfflineHost(): HTMLElement | null {
  const [host, setHost] = useState<HTMLElement | null>(() => inlineHostEl);
  useEffect(() => {
    const sync = (): void => setHost(inlineHostEl);
    slotListeners.add(sync);
    sync();
    return () => {
      slotListeners.delete(sync);
    };
  }, []);
  return host;
}

/** 浏览器报离线（online / offline 事件） */
function useOnline(): boolean {
  const [on, setOn] = useState<boolean>(() => typeof navigator === 'undefined' || navigator.onLine !== false);
  useEffect(() => {
    const up = (): void => setOn(true);
    const down = (): void => setOn(false);
    window.addEventListener('online', up);
    window.addEventListener('offline', down);
    return () => {
      window.removeEventListener('online', up);
      window.removeEventListener('offline', down);
    };
  }, []);
  return on;
}

/** 连着读不到超过这么久才算“连不上”（偶尔一次没读到不闪提示） */
const DOWN_AFTER_MS = 5000;
/** 冷启本地缓存态超过 250ms 仍未拿到线上快照时，温和提示正在同步（快速响应不闪烁） */
const BOOT_SYNC_DELAY_MS = 250;

const clock = (iso: string | null): string => {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
};

/**
 * 顶部状态条：
 * - 断网或连不上网页服务超过 5 秒时，温和说明当前展示的是何时的数据；
 * - 缓存态（boot）下在没有工作标签栏的页面（手机端、桌面设置页）温和提示“正在同步最新状态…”，不亮红警；
 * - 手机端进入聊天会话详情页或全屏抽屉时，自动借流内槽位落到头栏与消息流之间，长会话滚动绝不压消息；其余页面保持浮条零 CLS。
 */
export const OfflineBar: React.FC = () => {
  const online: boolean = useOnline();
  const desktop: boolean = useIsDesktop();
  const loc = useLocation();
  const { isError, data } = useSnapshot();
  const tier: SnapshotTier = useSnapshotTier();
  const at: string | null = useSyncedAt();
  const inlineHost: HTMLElement | null = useInlineOfflineHost();
  const isAppRoute: boolean = loc.pathname.startsWith('/apps/');
  const useInline: boolean = !desktop && isAppRoute && Boolean(inlineHost);
  const showBootSync: boolean = !desktop || loc.pathname.startsWith('/settings');
  const failing: boolean = isError && !!data;
  const [late, setLate] = useState<boolean>(false);
  useEffect(() => {
    if (!failing) {
      setLate(false);
      return undefined;
    }
    const id: number = window.setTimeout(() => setLate(true), DOWN_AFTER_MS);
    return () => window.clearTimeout(id);
  }, [failing]);

  const bootWaiting: boolean = showBootSync && online && !late && tier === 'boot' && !!data;
  const [syncShown, setSyncShown] = useState<boolean>(false);
  useEffect(() => {
    if (!bootWaiting) {
      setSyncShown(false);
      return undefined;
    }
    const id: number = window.setTimeout(() => setSyncShown(true), BOOT_SYNC_DELAY_MS);
    return () => window.clearTimeout(id);
  }, [bootWaiting]);

  if (!online || late) {
    const when: string = clock(at);
    const node = (
      <div className={`cv-offline${useInline ? ' is-inline' : ''}`} role="status" aria-live="polite" data-testid="offline-bar">
        <WifiOff size={14} aria-hidden="true" />
        <span>{online ? '连不上网页服务' : '网络断了'}：页面上是{when ? ` ${when} ` : '上次'}的数据，{online ? '连上后' : '网络恢复后'}自动更新。</span>
      </div>
    );
    return useInline && inlineHost ? createPortal(node, inlineHost) : node;
  }
  if (!syncShown) return null;
  const node = (
    <div
      className={`cv-offline cv-syncing${isAppRoute ? ' in-app' : ''}${useInline ? ' is-inline' : ''}`}
      role="status"
      aria-live="polite"
      data-testid="boot-sync-bar"
    >
      <Dot tone="running" />
      <span>正在同步最新状态…</span>
    </div>
  );
  return useInline && inlineHost ? createPortal(node, inlineHost) : node;
};
