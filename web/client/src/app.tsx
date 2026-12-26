import React, { useEffect } from 'react';
import { Navigate, Route, Routes, useParams } from 'react-router-dom';

import Shell from './cv/Shell';
import Board from './cv/Board';
import { lazyRoute, type RoutePage } from './cv/lazyRoute';
import { useMe } from './hooks/use-workbench';

// 按路由拆包（T86 体检 #21a）：看板（首页）跟着外壳一起到；别的页各自一块，打开时才下，首屏画完空闲时先预取，切页不用等。
// 各页的页头 Head 已从 Shell 挪到 cv/Head，拆出去的块不会再把外壳带上一份。为什么不用 React.lazy 见 cv/lazyRoute.tsx
const NewTopicPage = lazyRoute(() => import('./cv/NewTopic'));
const ButlerPage = lazyRoute(() => import('./cv/ButlerPage'));
const StewardPage = lazyRoute(() => import('./cv/StewardPage'));
const ProjectsPage = lazyRoute(() => import('./cv/ProjectsPage'));
const ProjectPage = lazyRoute(() => import('./cv/ProjectPage'));
const TopicPage = lazyRoute(() => import('./cv/TopicPage'));
const TopicByNumberPage = lazyRoute(() => import('./cv/TopicByNumberPage'));
const SubagentPage = lazyRoute(() => import('./cv/SubagentPage'));
const SettingsPage = lazyRoute(() => import('./cv/Settings'));
const SearchPage = lazyRoute(() => import('./cv/Search'));
const UsagePage = lazyRoute(() => import('./cv/UsagePage'));
const NotFound = lazyRoute(() => import('./pages/NotFound/NotFound'));
// T379：取消首屏空闲一次性并发拉取全部 11 个路由 chunk，仅温和错峰预取最高频的 2 页，其余路由点击/悬停按需加载
const HOT_PRELOAD_PAGES: RoutePage[] = [TopicPage, ButlerPage];

/** 直接打开某一页时，它的块在这里就开始取，和快照请求一起走；不等外壳画完、页面挂上才取（那样是串行的） */
const LANDING: [RegExp, RoutePage][] = [
  [/^\/steward\b/u, StewardPage],
  [/^\/t\/T?\d+/iu, TopicByNumberPage], [/^\/topics\/num\/T?\d+/iu, TopicByNumberPage],
  [/^\/topics\/[^/]+/u, TopicPage], [/^\/butler\b/u, ButlerPage], [/^\/projects\/[^/]+/u, ProjectPage], [/^\/projects\/?$/u, ProjectsPage],
  [/^\/new\b/u, NewTopicPage], [/^\/subagents\//u, SubagentPage], [/^\/settings\b/u, SettingsPage], [/^\/search\b/u, SearchPage], [/^\/usage\b/u, UsagePage],
];
if (typeof window !== 'undefined') void LANDING.find(([re]) => re.test(window.location.pathname))?.[1].preload();

const MachineTopicRedirect: React.FC = () => {
  const { key = '' } = useParams();
  return <Navigate to={key ? `/topics/${encodeURIComponent(key)}` : '/board'} replace />;
};

const MachineNewRedirect: React.FC = () => {
  const { data } = useMe();
  const ws: string = data?.peers?.[0]?.label ?? data?.peer?.label ?? '';
  return <Navigate to={ws ? `/new?workspace=${encodeURIComponent(ws)}` : '/new'} replace />;
};

const RoutesComponent = () => {
  // 首屏画完、浏览器空下来以后，仅错峰温和预取最高频的 2 个路由（TopicPage / ButlerPage），避免并发下载 11 个 chunk 抢占带宽
  useEffect(() => {
    const timers: number[] = [];
    const warm = (): void => {
      HOT_PRELOAD_PAGES.forEach((p, idx) => {
        const tid = window.setTimeout(() => {
          if (typeof document !== 'undefined' && document.hidden) return;
          void p.preload();
        }, idx * 600);
        timers.push(tid);
      });
    };
    const w = window as Window & { requestIdleCallback?: (fn: () => void, o?: { timeout: number }) => number; cancelIdleCallback?: (id: number) => void };
    if (w.requestIdleCallback) {
      const id: number = w.requestIdleCallback(warm, { timeout: 4000 });
      return () => {
        w.cancelIdleCallback?.(id);
        timers.forEach((t) => window.clearTimeout(t));
      };
    }
    const id: number = window.setTimeout(warm, 1800);
    return () => {
      window.clearTimeout(id);
      timers.forEach((t) => window.clearTimeout(t));
    };
  }, []);
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route path="machine" element={<Navigate to="/board" replace />} />
        <Route path="machine/new" element={<MachineNewRedirect />} />
        <Route path="machine/topics/:key" element={<MachineTopicRedirect />} />
        <Route index element={<Navigate to="/board" replace />} />
        <Route path="board" element={<Board />} />
        <Route path="new" element={<NewTopicPage />} />
        <Route path="butler" element={<ButlerPage />} />
        <Route path="steward" element={<StewardPage />} />
        <Route path="projects" element={<ProjectsPage />} />
        <Route path="projects/:key/*" element={<ProjectPage />} />
        <Route path="t/:number" element={<TopicByNumberPage />} />
        <Route path="topics" element={<Navigate to="/board" replace />} />
        <Route path="topics/num/:number" element={<TopicByNumberPage />} />
        <Route path="topics/:key" element={<TopicPage />} />
        <Route path="subagents/:tid" element={<SubagentPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="settings/:tab" element={<SettingsPage />} />
        <Route path="search" element={<SearchPage />} />
        <Route path="usage" element={<UsagePage />} />
      </Route>
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
};

export default RoutesComponent;
