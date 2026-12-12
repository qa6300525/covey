/* 路由级分包（T1081）：除了外壳（Shell）和看板（首屏），各页按需加载，不再全部打进一个 2.2 MB 的主包（冷启要整包下载、解析）。
 * 首屏画出来、浏览器空闲时把常去的几页（大厅、话题、专项、话题列表）先取好（preloadPages），点进去时已经在了；
 * 取好了的页再渲染时不挂起（lazyPage：已加载的模块同步交给 React.lazy，不闪骨架）。 */
import React, { Suspense } from 'react';
import { whenIdle } from '@client/src/lib/idle';

type Mod<T> = { default: T };
export type LazyPage<T extends React.ComponentType<never>> = React.LazyExoticComponent<T> & { preload: () => Promise<Mod<T>> };

/** React.lazy 加一个 preload；模块已经加载过时同步交出去（React 读到同步完成的 then 就不挂起） */
export function lazyPage<P extends object = Record<string, never>>(
  load: () => Promise<Mod<React.ComponentType<P>>>,
): React.LazyExoticComponent<React.ComponentType<P>> & { preload: () => Promise<Mod<React.ComponentType<P>>> } {
  let mod: Mod<React.ComponentType<P>> | null = null;
  let p: Promise<Mod<React.ComponentType<P>>> | null = null;
  const get = (): Promise<Mod<React.ComponentType<P>>> => {
    p ??= load().then((m: Mod<React.ComponentType<P>>) => {
      mod = m;
      return m;
    }, (e: unknown) => {
      p = null;
      throw e;
    });
    return p;
  };
  const C = React.lazy((): Promise<Mod<React.ComponentType<P>>> => {
    if (mod) {
      const done: Mod<React.ComponentType<P>> = mod;
      // 已经有了：then 同步回调，React.lazy 当场拿到，不挂起
      return { then: (ok: (m: Mod<React.ComponentType<P>>) => unknown) => ok(done) } as unknown as Promise<Mod<React.ComponentType<P>>>;
    }
    return get();
  });
  return Object.assign(C, { preload: get });
}

/** 一页：按需加载，自带一层 Suspense（还没加载到时只在主栏里画占位，外壳照常）；路由里照旧写 element={<XxxPage />} */
type Page = React.FC & { preload: () => Promise<unknown> };
function page(load: () => Promise<Mod<React.ComponentType>>): Page {
  const Lazy = lazyPage(load);
  const P: React.FC = () => (
    <Suspense fallback={<PageFallback />}>
      <Lazy />
    </Suspense>
  );
  return Object.assign(P, { preload: Lazy.preload });
}

export const ButlerPage = page(() => import('./ButlerPage'));
export const ActivityPage = page(() => import('./ActivityPage'));
export const MobileLobbyPage = page(() => import('./MobileLobbyPage'));
export const TopicPage = page(() => import('./TopicPage'));
export const TopicsPage = page(() => import('./TopicsPage'));
export const ProjectsPage = page(() => import('./ProjectsPage'));
export const ProjectPage = page(() => import('./ProjectPage'));
export const NewTopicPage = page(() => import('./NewTopic'));
export const SettingsPage = page(() => import('./Settings'));
export const SearchPage = page(() => import('./Search'));
export const UsageMoved = page(() => import('./UsagePage'));
export const MemoryMoved = page(() => import('./MemoryCenter.tsx'));
export const SchedulesPage = page(() => import('./SchedulesPage'));
export const WorkbenchAppPage = page(() => import('./WorkbenchAppPage'));
export const DocTabPage = page(() => import('./DocTabPage'));
export const BrowserTabPage = page(() => import('./BrowserTabPage'));

/** 按当前路由立即并行预加载对应分包（用于冷启深链与快切回车，不等首屏快照到达） */
export function preloadRoute(pathname: string): void {
  const clean: string = pathname.split(/[?#]/u)[0] || '/';
  let target: Page | null = null;
  if (clean === '/lobby') target = MobileLobbyPage;
  else if (clean === '/butler') target = ButlerPage;
  else if (clean === '/activity') target = ActivityPage;
  else if (clean === '/topics') target = TopicsPage;
  else if (clean.startsWith('/topics/')) target = TopicPage;
  else if (clean === '/projects') target = ProjectsPage;
  else if (clean.startsWith('/projects/')) target = ProjectPage;
  else if (clean === '/new') target = NewTopicPage;
  else if (clean === '/settings' || clean.startsWith('/settings/')) target = SettingsPage;
  else if (clean === '/search') target = SearchPage;
  else if (clean === '/usage') target = UsageMoved;
  else if (clean === '/memory' || clean.startsWith('/memory/')) target = MemoryMoved;
  else if (clean === '/schedules') target = SchedulesPage;
  else if (clean.startsWith('/apps/')) target = WorkbenchAppPage;
  else if (clean.startsWith('/docs/')) target = DocTabPage;
  else if (clean.startsWith('/browser/')) target = BrowserTabPage;
  if (target) void target.preload().catch(() => undefined);
}

/** 首屏以后空闲时先取的页：常去的在前，一页一页取，不和首屏数据抢（移出设置大包避免看板首屏提前拉取 Settings/MemoryCenter） */
const WARM: readonly Page[] = [MobileLobbyPage, ButlerPage, ActivityPage, TopicPage, TopicsPage, ProjectsPage, ProjectPage, SearchPage];
let warmed = false;
export function preloadPages(): void {
  if (warmed) return;
  warmed = true;
  let i = 0;
  const next = (): void => {
    const p: Page | undefined = WARM[i];
    i += 1;
    if (!p) return;
    whenIdle(() => {
      void p.preload().catch(() => undefined).finally(next);
    }, 4000);
  };
  next();
}

/** 页还在加载时主栏里先画的：和成品同样的位置，几条灰条 */
const PageFallback: React.FC = () => (
  <div className="pg-wait" aria-busy="true" aria-label="载入中">
    <div className="pg-wait-h" />
    <div className="pg-wait-b" />
    <div className="pg-wait-b s" />
  </div>
);
