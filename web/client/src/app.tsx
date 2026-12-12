import React from 'react';
import { Route, Routes } from 'react-router-dom';

import Shell from './cv/Shell';
import Board from './cv/Board';
// 除外壳和看板（首屏）外，各页按需加载（T1081，cv/pages.tsx：每页自带 Suspense，首屏以后空闲时再先取常去的几页）
import {
  ActivityPage, BrowserTabPage, ButlerPage, DocTabPage, MemoryMoved, MobileLobbyPage, NewTopicPage, ProjectPage, ProjectsPage, SchedulesPage, SearchPage, SettingsPage, TopicPage, TopicsPage, UsageMoved, WorkbenchAppPage,
} from './cv/pages';
import NotFound from './pages/NotFound/NotFound';

const DESKTOP_MEDIA = '(min-width: 768px)';

/** 手机屏宽（< 768px）下在入口模块加载阶段即并行预加载 /lobby，与首屏数据请求和冷启重定向重叠 */
function preloadMobileLobbyIfNeeded(): void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
  if (!window.matchMedia(DESKTOP_MEDIA).matches) {
    void MobileLobbyPage.preload().catch(() => undefined);
  }
}

preloadMobileLobbyIfNeeded();

const RoutesComponent = () => {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<Board />} />
        <Route path="lobby" element={<MobileLobbyPage />} />
        <Route path="new" element={<NewTopicPage />} />
        <Route path="butler" element={<ButlerPage />} />
        <Route path="activity" element={<ActivityPage />} />
        <Route path="projects" element={<ProjectsPage />} />
        <Route path="projects/:key/*" element={<ProjectPage />} />
        <Route path="topics" element={<TopicsPage />} />
        <Route path="topics/:key" element={<TopicPage />} />
        <Route path="apps/:pluginId/:entryId" element={<WorkbenchAppPage />} />
        <Route path="apps/:pluginId/:entryId/*" element={<WorkbenchAppPage />} />
        <Route path="docs/note/:scope/:targetKey" element={<DocTabPage />} />
        <Route path="docs/artifact/:topicKey/:jobId/:artifactKey" element={<DocTabPage />} />
        <Route path="docs/canvas/:topicKey/:turnKey/:canvasIdx" element={<DocTabPage />} />
        <Route path="docs/*" element={<DocTabPage />} />
        <Route path="browser/:key" element={<BrowserTabPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="settings/:tab" element={<SettingsPage />} />
        {/* 「工作空间」「记忆」在设置左侧目录里：/settings/workspace、/settings/memory[/review|log]；以前的 /memory、/settings/memory/paths（和旧页签名）带着参数跳过去 */}
        <Route path="settings/:tab/:sub" element={<SettingsPage />} />
        <Route path="settings/:tab/:sub/pages/:pageId" element={<SettingsPage />} />
        {/* compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到新地址；retire when 不再有旧链接在流通（不看 Covey 版本：现版 Covey 生成的都是新地址），目前保留 */}
        <Route path="memory" element={<MemoryMoved />} />
        <Route path="memory/:tab" element={<MemoryMoved />} />
        <Route path="search" element={<SearchPage />} />
        <Route path="usage" element={<UsageMoved />} />
        <Route path="schedules" element={<SchedulesPage />} />
      </Route>
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
};

export default RoutesComponent;
