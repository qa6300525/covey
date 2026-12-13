/** 设置页页壳（方案 A）：电脑端单层分组左栏（常规与偏好 / 环境与记忆 / 运行与系统）+ 右侧单列阅读区；手机端同构分组首页。 */
import React, { Suspense, lazy, useCallback, useEffect, useMemo, useState } from 'react';
import { ErrorBoundary } from 'react-error-boundary';
import { Link, Navigate, NavLink, useLocation, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowLeft, BarChart3, BookMarked, Bot, CalendarClock, Clock, Download, FolderTree, Gauge, Info, MessageSquareReply, Plug, Settings2, SlidersHorizontal,
} from 'lucide-react';
import type {
  SettingsConfigPage,
  SettingsData,
  SettingsError,
  SettingsGroupsPage,
  SettingsMainPage,
  SettingsProxyPage,
  SettingsTopicPage,
  SettingsWorkspacePage,
} from '@shared/api.interface';
import { useMemoryMode, useQuota, useSchedules, useSettings, useSnapshot, useUpgrade } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { SettingsHome } from './SettingsHome';
import { lazyPage } from './pages';
import { parseWorkRoute, useLastWorkPath } from './workTabs';
import { schedulesOn } from './schedules';
import { QUOTA_TAB, capsuleOf, quotaOn, quotaSummary } from './quota';
import { UPGRADE_TAB, upgradeMark, upgradeOn } from './upgrade';
import { ABOUT_TAB, aboutOf, degradedWorkersOf, workerHealthLine } from './about';
import { canDo } from './webOps';
import { Head } from './Shell';
import * as RP from './reposPage';
import { MEMORY_TAB, WORKSPACE_TAB, memoryPending, movedTo, settingsTabs, settingsTabsLeft, withSearch, workspaceOn, workspacePending } from './pathsDevices';
import { AUTONOMY_TAB, GENERAL_TAB, USAGE_TAB, aboutTargetPath, composeSettingsTabs, groupSettingsTabs, resolveStaticNavFlags } from './settingsNav';
import { useSettingsOps, type Ops } from './settingsOps';
import { countByTab, filterGroups, searchGroups, type SearchGroup } from './settingsSearch';
import { resolveAutonomyState } from './autonomy';
import { useTick } from './ui';
import './settings.css';
import { SearchResults, SearchBox } from './settings/SearchResults';
import { AutonomyBoundaryPopover } from './settings/AutonomyBoundaryPopover';
import { usePluginCatalog } from './settings/usePluginCatalog';
import { PLUGINS_TAB, PLUGINS_TO, findProxyPluginPage, pluginsAttentionCount, pluginsHomeSummary, pluginsSupported } from './plugins';
import './settings-paper.css';
import './autonomy-tab.css';

const MainMemory = lazyPage(() => import('./MainMemory.tsx').then((m) => ({ default: m.MainMemory })));
const UsagePanel = lazyPage(() => import('./UsagePage').then((m) => ({ default: m.UsagePanel })));
const UpgradePanel = lazyPage(() => import('./Upgrade.tsx').then((m) => ({ default: m.UpgradePanel })));
const QuotaPanel = lazyPage(() => import('./Quota.tsx').then((m) => ({ default: m.QuotaPanel })));
const AboutTab = lazyPage(() => import('./settings/AboutTab').then((m) => ({ default: m.AboutTab })));
const MemoryPane = lazyPage(() => import('./MemoryCenter.tsx').then((m) => ({ default: m.MemoryPane })));
const WorkspacePane = lazyPage(() => import('./Workspace.tsx').then((m) => ({ default: m.WorkspacePane })));
const GeneralTab = lazyPage(() => import('./settings/GeneralTab').then((m) => ({ default: m.GeneralTab })));
const AutonomyTab = lazyPage(() => import('./settings/AutonomyTab').then((m) => ({ default: m.AutonomyTab })));
const ProxyTab = lazyPage(() => import('./settings/ProxyTab').then((m) => ({ default: m.ProxyTab })));
const TopicTab = lazyPage(() => import('./settings/LegacyTabs').then((m) => ({ default: m.TopicTab })));
const WorkspaceTab = lazyPage(() => import('./settings/LegacyTabs').then((m) => ({ default: m.WorkspaceTab })));
const GroupsTab = lazyPage(() => import('./settings/LegacyTabs').then((m) => ({ default: m.GroupsTab })));
const LazyConfigTab = lazyPage(() => import('./settings/ConfigTab').then((m) => ({ default: m.ConfigTab })));
const LazyMainTab = lazyPage(() => import('./settings/ConfigTab').then((m) => ({ default: m.MainTab })));
const PluginsTab = lazyPage(() => import('./settings/PluginsTab').then((m) => ({ default: m.PluginsTab })));

function preloadSettingsTab(key: string): void {
  const loaders: Record<string, { preload: () => Promise<unknown> }> = {
    general: GeneralTab,
    config: LazyConfigTab,
    autonomy: AutonomyTab,
    main: LazyMainTab,
    proxy: ProxyTab,
    topic: TopicTab,
    groups: GroupsTab,
    workspace: WorkspacePane,
    memory: MemoryPane,
    plugins: PluginsTab,
    usage: UsagePanel,
    quota: QuotaPanel,
    upgrade: UpgradePanel,
    about: AboutTab,
  };
  const hit = loaders[key];
  if (hit) void hit.preload().catch(() => undefined);
}

const TAB_ICONS: Record<string, React.FC<{ 'aria-hidden'?: boolean }>> = {
  general: SlidersHorizontal,
  config: Bot,
  autonomy: Clock,
  proxy: MessageSquareReply,
  workspace: FolderTree,
  memory: BookMarked,
  plugins: Plug,
  usage: BarChart3,
  quota: Gauge,
  upgrade: Download,
  about: Info,
};

const ErrorPage: React.FC<{ error: string; onRetry?: () => void }> = ({ error, onRetry }) => (
  <div className="st-empty">
    <p>{error}</p>
    {onRetry ? <button type="button" className="btn sm" onClick={onRetry}>重新加载</button> : null}
  </div>
);

const isErr = (p: unknown): p is SettingsError => !!p && typeof p === 'object' && typeof (p as SettingsError).error === 'string';
const isConfigPage = (p: unknown): p is SettingsConfigPage => !!p && typeof p === 'object' && !isErr(p);
const isProxyPage = (p: unknown): p is SettingsProxyPage => !!p && typeof p === 'object' && !isErr(p) && Array.isArray((p as SettingsProxyPage).rows);

/** 自托管构建才有的“账号安全 · 已登录设备” */
const SessionsPanel = __SELFHOST__ ? lazy(() => import('@client/src/selfhost/SessionsPanel')) : null;

/** 超过 200ms 才展示轻骨架，避免快速命中缓存时闪烁“读取中…” */
const useDelayedShow = (active: boolean, ms = 200): boolean => {
  const [shown, setShown] = useState<boolean>(false);
  useEffect(() => {
    if (!active) {
      setShown(false);
      return undefined;
    }
    const id = window.setTimeout(() => setShown(true), ms);
    return () => window.clearTimeout(id);
  }, [active, ms]);
  return shown;
};

const SettingsSkeleton: React.FC = () => (
  <div className="st-skel" aria-busy="true" aria-label="正在加载设置">
    <div className="st-skel-bar short" />
    <div className="st-skel-card">
      <div className="st-skel-row" />
      <div className="st-skel-row" />
      <div className="st-skel-row" />
    </div>
  </div>
);

const Body: React.FC<{ data: SettingsData; tab: string; ops: Ops; sessions?: React.ReactNode; proxyTarget?: string }> = ({ data, tab, ops, sessions, proxyTarget }) => {
  const cfg = isConfigPage(data.config) ? data.config : undefined;
  if (tab === GENERAL_TAB.key) {
    return <GeneralTab config={cfg} ops={ops} sessions={sessions} />;
  }
  const page = (data as unknown as Record<string, unknown>)[tab];
  const f: string = data.feishu;
  if (isErr(page)) return <ErrorPage error={page.error} />;
  if (!page) return <ErrorPage error="这一页还没同步过来，稍后刷新试试" />;
  switch (tab) {
    case 'config': return <LazyConfigTab p={page as SettingsConfigPage} launchModels={data.launch?.models} hasProxy={isProxyPage(data.proxy) || Boolean(proxyTarget)} proxyTarget={proxyTarget} ops={ops} />;
    case 'topic': return <TopicTab p={page as SettingsTopicPage} ops={ops} />;
    case 'main': return <LazyMainTab p={page as SettingsMainPage} ops={ops} />;
    case 'workspace': return <WorkspaceTab p={page as SettingsWorkspacePage} ops={ops} />;
    case 'groups': return <GroupsTab p={page as SettingsGroupsPage} ops={ops} />;
    case 'proxy': return <ProxyTab p={page as SettingsProxyPage} extensions={cfg?.extensions} ops={ops} feishu={f} />;
    default: return <ErrorPage error="打不开这一页" />;
  }
};

const SettingsPage: React.FC = () => {
  const { tab, sub, pageId } = useParams<{ tab: string; sub?: string; pageId?: string }>();
  const loc = useLocation();
  const [sp, setSp] = useSearchParams();
  const q = useSettings();
  const mem = useMemoryMode();
  const ops: Ops = useSettingsOps();
  const snap = q.data ?? null;

  // 搜索词同步到 URL 参数 ?q=（chinese-and-web 状态写进链接），且切页时自动清空，彻底消除跳转卡死 Bug
  const urlQuery: string = sp.get('q') ?? '';
  const [query, setQueryState] = useState<string>(urlQuery);
  useEffect(() => {
    setQueryState(urlQuery);
  }, [urlQuery]);

  const setQuery = useCallback((next: string): void => {
    setQueryState(next);
    const updated = new URLSearchParams(sp);
    if (next.trim()) updated.set('q', next);
    else updated.delete('q');
    setSp(updated, { replace: true });
  }, [sp, setSp]);

  const clearSearch = useCallback((): void => {
    setQueryState('');
  }, []);

  // 路由路径切换时（如在搜索结果中点击跳转到其他页签）自动退出搜索态
  useEffect(() => {
    if (!sp.has('q')) setQueryState('');
  }, [loc.pathname, sp]);

  const staticNav = useMemo(() => resolveStaticNavFlags(snap?.data, mem.mode), [snap?.data, mem.mode]);
  const memoryOn: boolean = staticNav.memory;
  const pending: number = mem.mode === 'v43' ? memoryPending(mem.index?.counts) : 0;
  const wsPending: number = mem.mode === 'v43' ? workspacePending(mem.index?.counts) : 0;
  const upgradable: boolean = canDo(snap?.data.ops, 'upgrade');
  const up = useUpgrade(upgradable);
  const upgradeShown: boolean = staticNav.upgrade;
  const covTabs: { key: string; label: string }[] = snap ? settingsTabsLeft(RP.tabsWithRepos(snap.data.tabs, snap.data)) : [];
  const oldWorkspace: boolean = covTabs.some((t) => t.key === WORKSPACE_TAB.key);
  const base: { key: string; label: string }[] = snap ? settingsTabs(covTabs, { workspace: workspaceOn(snap.data), memory: memoryOn }) : [];
  const quotable: boolean = canDo(snap?.data.ops, 'quota_refresh');
  const qt = useQuota(quotable);
  const quotaShown: boolean = staticNav.quota;
  const pluginsOn: boolean = pluginsSupported(snap?.data.ops);
  const pluginsQ = usePluginsIndex(pluginsOn, tab === PLUGINS_TAB.key);
  const pluginsPending: number = pluginsOn ? pluginsAttentionCount(pluginsQ.data?.data) : 0;
  const about = aboutOf(snap?.data);
  const proxyPluginPage = useMemo(
    () => findProxyPluginPage(snap?.data, pluginsOn ? pluginsQ.data?.data : null),
    [snap?.data, pluginsOn, pluginsQ.data?.data],
  );
  const proxyPluginPath: string | undefined = proxyPluginPage
    ? `${PLUGINS_TO}/${encodeURIComponent(proxyPluginPage.pluginId)}/pages/${encodeURIComponent(proxyPluginPage.pageId)}`
    : undefined;
  const visibleBase: { key: string; label: string }[] = useMemo(
    () => (proxyPluginPage ? base.filter((t) => t.key !== 'proxy') : base),
    [base, proxyPluginPage],
  );

  const tabs: { key: string; label: string }[] = useMemo(() => (
    snap ? composeSettingsTabs({
      baseTabs: visibleBase,
      autonomyTab: AUTONOMY_TAB,
      pluginsTab: PLUGINS_TAB,
      quotaTab: quotaShown ? QUOTA_TAB : null,
      upgradeTab: upgradeShown ? UPGRADE_TAB : null,
      aboutTab: about ? { key: ABOUT_TAB.key, label: '关于' } : null,
    }) : []
  ), [snap, visibleBase, quotaShown, upgradeShown, about]);

  const groups = useMemo(() => groupSettingsTabs(tabs), [tabs]);
  const qMark: boolean = quotaOn(snap?.data.ops, qt.data) && !!capsuleOf(qt.data?.data);
  const mark: boolean = upgradeOn(snap?.data.ops, up.data) && !!upgradeMark(up.data?.data);
  const first: string | undefined = tabs[0]?.key;
  const desktop: boolean = useIsDesktop();
  const lastWork: string = useLastWorkPath();
  const { data: workSnap } = useSnapshot();
  const backLabel: string = useMemo(() => {
    const parsed = parseWorkRoute(lastWork.split('?')[0]);
    if (parsed?.type === 'topic') {
      const t = workSnap?.topics.find((x) => x.key === parsed.key);
      return t?.number ? `返回 T${t.number}` : '返回刚才的话题';
    }
    if (parsed?.type === 'project') {
      const p = workSnap?.projects.find((x) => x.key === parsed.key);
      return p ? `返回 ${p.title}` : '返回刚才的专项';
    }
    return '返回工作区';
  }, [lastWork, workSnap]);

  const schedQ = useSchedules(staticNav.schedules);
  const schedOn: boolean = staticNav.schedules && schedulesOn(snap?.data.ops, schedQ.data);
  const searching: boolean = query.trim().length > 0 && (desktop || !tab);
  const { catalog: pluginsCatalogData } = usePluginCatalog(pluginsOn, searching || (tab === PLUGINS_TAB.key && !sub));
  const searchable: SearchGroup[] = useMemo(
    () => (snap ? searchGroups(snap.data, tabs, pluginsOn ? pluginsQ.data?.data : null, pluginsCatalogData?.items ?? null) : []),
    [snap, tabs, pluginsOn, pluginsQ.data?.data, pluginsCatalogData?.items],
  );
  const found: SearchGroup[] = useMemo(() => filterGroups(searchable, query), [searchable, query]);
  const counts: Record<string, number> = countByTab(found);
  const cfg = snap && isConfigPage(snap.data.config) ? snap.data.config : undefined;
  const rawAutBusy: boolean = cfg?.autonomy?.mode === 'busy';
  const autNow: number = useTick(rawAutBusy ? 30000 : 0);
  const autonomyBusy: boolean = resolveAutonomyState(cfg, autNow).mode === 'busy';
  const moreNote: string = cfg ? cfg.more_note : '';
  const nextCtx = useMemo(() => ({
    configNext: cfg?.next,
    proxyNext: snap && isProxyPage(snap.data.proxy) ? snap.data.proxy.next : undefined,
  }), [cfg?.next, snap]);
  const showSkel: boolean = useDelayedShow(q.isLoading, 200);

  // 旧地址一步跳转
  const moved: string | null = movedTo(tab, sub);
  if (moved) return <Navigate to={withSearch(moved, loc.search)} replace />;
  if (pageId && (tab !== PLUGINS_TAB.key || !sub)) return <Navigate to={withSearch(`/settings/${tab ?? GENERAL_TAB.key}`, loc.search)} replace />;
  if (sub && tab !== MEMORY_TAB.key && tab !== PLUGINS_TAB.key) return <Navigate to={withSearch(`/settings/${tab}`, loc.search)} replace />;

  // 顶层「代答」渐进切换：有启用插件接管代答设置页时，访问 /settings/proxy 自动跳转到该插件子页
  if (snap && tab === 'proxy' && proxyPluginPath) {
    return <Navigate to={withSearch(proxyPluginPath, loc.search)} replace />;
  }

  const waiting: boolean = (tab === MEMORY_TAB.key && mem.mode === 'loading')
    || (tab === UPGRADE_TAB.key && upgradable && up.isLoading)
    || (tab === QUOTA_TAB.key && quotable && (qt.isLoading || (qt.isError && !qt.data)));

  // /settings/about：当存在“更新”页时合并跳转到 /settings/upgrade?at=about 自动展开“关于与能力”
  if (snap && !waiting && tab === ABOUT_TAB.key && upgradeShown) {
    return <Navigate to={withSearch(aboutTargetPath(true), loc.search)} replace />;
  }
  // 无更新页时，/settings/upgrade?at=about 退回独立 /settings/about
  if (snap && !waiting && tab === UPGRADE_TAB.key && !upgradeShown && sp.get('at') === 'about' && about) {
    return <Navigate to={withSearch('/settings/about', loc.search)} replace />;
  }

  if (snap && first && !waiting && tab !== ABOUT_TAB.key && (desktop ? !tab || !tabs.some((t) => t.key === tab) : !!tab && !tabs.some((t) => t.key === tab))) {
    return <Navigate to={withSearch(desktop ? `/settings/${first}` : '/settings', loc.search)} replace />;
  }

  // 手机首页（/settings）：3 大组同构列表
  if (!desktop && !tab) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title="设置" back="/lobby" />
        <div className="st-wrap">
          {q.isLoading ? (showSkel ? <div className="st-in st-flat"><SettingsSkeleton /></div> : null)
            : snap ? (
              <SettingsHome
                groups={groups}
                marks={{ pending, workspace: oldWorkspace ? 0 : wsPending, plugins: pluginsPending, upgrade: mark, quota: qMark, autonomyBusy }}
                schedules={schedOn}
                quota={quotaShown && quotable ? quotaSummary(qt.data?.data) : ''}
                pluginsSummary={pluginsOn ? pluginsHomeSummary(pluginsQ.data?.data) : ''}
                search={<SearchBox q={query} onChange={setQuery} showShortcut={false} />}
                results={searching ? (
                  <div className="st-body">
                    <SearchResults found={found} q={query} ops={ops} moreNote={moreNote} nextCtx={nextCtx} onNavigate={clearSearch} />
                  </div>
                ) : null}
              />
            ) : q.isError ? (
              <div className="st-in st-flat">
                <ErrorPage error="设置没读出来，检查网络后再试试" onRetry={() => void q.refetch()} />
              </div>
            ) : (
              <div className="st-in st-flat">
                <ErrorPage error="设置还没同步过来，确认 Covey 在运行后再刷新" onRetry={() => void q.refetch()} />
              </div>
            )}
        </div>
      </div>
    );
  }

  const pluginSubName: string = tab === PLUGINS_TAB.key && sub
    ? pluginsQ.data?.data?.items.find((x) => x.id === sub)?.name ?? sub
    : '';
  const pageTitle: string = tab === UPGRADE_TAB.key
    ? '更新与关于'
    : tab === ABOUT_TAB.key
      ? '关于本机'
      : pluginSubName || tabs.find((t) => t.key === tab)?.label || '设置';
  const mobileBack: string = tab === PLUGINS_TAB.key && sub && pageId
    ? `${PLUGINS_TO}/${encodeURIComponent(sub)}`
    : tab === PLUGINS_TAB.key && sub
      ? PLUGINS_TO
      : '/settings';
  const sessionsNode: React.ReactNode = SessionsPanel ? <Suspense fallback={null}><SessionsPanel /></Suspense> : undefined;

  const degradedWorkers = useMemo(
    () => degradedWorkersOf(snap?.data.worker_health),
    [snap?.data.worker_health],
  );

  const contentNode = q.isLoading ? (showSkel ? <SettingsSkeleton /> : null)
    : snap ? (
      <div className="st-body">
        {degradedWorkers.length > 0 ? (
          <div className="st-card wh-banner" role="status" data-testid="worker-health-banner">
            <div className="wh-banner-hd">后台服务异常（{degradedWorkers.length} 项退避重试中）</div>
            <ul className="wh-list">
              {degradedWorkers.map((w) => (
                <li key={w.name}>
                  <span className="wh-name">{w.name}</span>：{workerHealthLine(w)}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <ErrorBoundary
          resetKeys={[loc.pathname, loc.search]}
          fallbackRender={({ resetErrorBoundary }) => (
            <ErrorPage
              error="这一页渲染出错了，点下方按钮重试，或切换到其他设置项"
              onRetry={resetErrorBoundary}
            />
          )}
        >
        <Suspense fallback={<SettingsSkeleton />}>
          {searching ? (
            <SearchResults found={found} q={query} ops={ops} moreNote={moreNote} nextCtx={nextCtx} onNavigate={clearSearch} />
          ) : tab === WORKSPACE_TAB.key && !oldWorkspace ? (
            <>
              <h2 className="st-ph">{WORKSPACE_TAB.label}</h2>
              <WorkspacePane />
            </>
          ) : tab === MEMORY_TAB.key ? (
            <>
              <h2 className="st-ph">{MEMORY_TAB.label}</h2>
              {mem.mode === 'v37' ? <MainMemory /> : <MemoryPane sub={sub} />}
            </>
          ) : tab === PLUGINS_TAB.key ? (
            <PluginsTab
              supported={pluginsOn}
              sub={sub}
              pageId={pageId}
              index={pluginsQ.data?.data ?? null}
              indexLoading={pluginsQ.isLoading}
              indexError={pluginsQ.isError}
              about={about}
              onRetryIndex={() => void pluginsQ.refetch()}
            />
          ) : tab === AUTONOMY_TAB.key ? (
            <>
              <div className="aut-page-head">
                <h2 className="st-ph">{AUTONOMY_TAB.label}</h2>
                <AutonomyBoundaryPopover />
              </div>
              {isErr(snap.data.config) ? (
                <ErrorPage error={snap.data.config.error} onRetry={() => void q.refetch()} />
              ) : !cfg ? (
                <ErrorPage error="这一页还没同步过来，稍后刷新试试" onRetry={() => void q.refetch()} />
              ) : (
                <AutonomyTab config={cfg} ops={ops} />
              )}
            </>
          ) : tab === USAGE_TAB.key ? (
            <>
              <h2 className="st-ph">{USAGE_TAB.label}</h2>
              <UsagePanel />
            </>
          ) : tab === ABOUT_TAB.key ? (
            <>
              <h2 className="st-ph">关于本机</h2>
              <AboutTab about={about} />
            </>
          ) : tab === UPGRADE_TAB.key ? (
            <>
              <h2 className="st-ph">更新与关于</h2>
              <UpgradePanel about={about} aboutOpenDefault={sp.get('at') === 'about'} />
            </>
          ) : tab === QUOTA_TAB.key ? (
            <>
              <h2 className="st-ph">{QUOTA_TAB.label}</h2>
              <QuotaPanel />
            </>
          ) : (
            <>
              <h2 className="st-ph">{pageTitle}</h2>
              <Body data={snap.data} tab={tab ?? GENERAL_TAB.key} ops={ops} sessions={sessionsNode} proxyTarget={proxyPluginPath} />
            </>
          )}
        </Suspense>
        </ErrorBoundary>
      </div>
    ) : q.isError ? (
      <ErrorPage error="设置没读出来，检查网络后再试试" onRetry={() => void q.refetch()} />
    ) : (
      <ErrorPage error="设置还没同步过来，确认 Covey 在运行后再刷新" onRetry={() => void q.refetch()} />
    );

  // 电脑端（方案 A）：单层分组左栏 + 右侧单列通纸正文（已隐藏主侧栏，绝无双侧栏嵌套）
  if (desktop) {
    return (
      <div className="st-shell" data-testid="settings-shell">
        <aside className="st-rail" aria-label="设置导航" data-testid="settings-rail">
          <div className="st-rail-top">
            <Link to={lastWork} className="st-back" title={backLabel} data-testid="settings-back">
              <ArrowLeft aria-hidden="true" />
              <span>{backLabel}</span>
            </Link>
            <div className="st-rail-search">
              <SearchBox q={query} onChange={setQuery} showShortcut />
            </div>
          </div>
          <nav className="st-gnav" aria-label="设置分类">
            {groups.map((grp) => (
              <div key={grp.key} className="st-group" data-testid={`settings-group-${grp.key}`}>
                <div className="st-ghead">{grp.label}</div>
                {grp.tabs.map((t) => {
                  const Icon = TAB_ICONS[t.key] ?? Settings2;
                  return (
                    <NavLink
                      key={t.key}
                      to={`/settings/${t.key}`}
                      onClick={clearSearch}
                      onMouseEnter={() => preloadSettingsTab(t.key)}
                      onFocus={() => preloadSettingsTab(t.key)}
                      data-testid={`settings-nav-${t.key}`}
                      className={({ isActive }) => ['st-gitem', isActive && !searching ? 'on' : '', searching && !counts[t.key] ? 'dim' : ''].filter(Boolean).join(' ')}
                    >
                      <Icon aria-hidden />
                      <span className="st-gitem-t">{t.label}</span>
                      {searching && counts[t.key] ? <span className="st-tabn">{counts[t.key]}</span> : null}
                      {t.key === WORKSPACE_TAB.key && !oldWorkspace && wsPending && !searching ? (
                        <em className="a-badge wait" title={`有 ${wsPending} 条常用路径或 AGENTS.md 建议待处理`} data-testid="settings-workspace-pending">{wsPending}</em>
                      ) : null}
                      {t.key === MEMORY_TAB.key && pending && !searching ? (
                        <em className="a-badge wait" title={`有 ${pending} 条记忆待审核`} data-testid="settings-memory-pending">{pending}</em>
                      ) : null}
                      {t.key === PLUGINS_TAB.key && pluginsPending && !searching ? (
                        <em className="a-badge wait" title={`有 ${pluginsPending} 个插件待处理`} data-testid="settings-plugins-pending">{pluginsPending}</em>
                      ) : null}
                      {t.key === AUTONOMY_TAB.key && autonomyBusy && !searching ? (
                        <i className="aut-tabdot" aria-label="忙碌托管开启中" data-testid="settings-autonomy-busy-dot" />
                      ) : null}
                      {t.key === UPGRADE_TAB.key && mark ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                      {t.key === QUOTA_TAB.key && qMark ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
                    </NavLink>
                  );
                })}
              </div>
            ))}
            {schedOn ? (
              <div className="st-group" data-testid="settings-group-automation">
                <div className="st-ghead">自动化</div>
                <Link
                  to="/schedules"
                  onClick={clearSearch}
                  data-testid="settings-nav-schedules"
                  className="st-gitem"
                >
                  <CalendarClock aria-hidden />
                  <span className="st-gitem-t">周期任务</span>
                </Link>
              </div>
            ) : null}
          </nav>
        </aside>
        <main className="st-main">
          <div className="st-in st-flat">{contentNode}</div>
        </main>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head
        title={pageTitle}
        back={mobileBack}
        right={tab === AUTONOMY_TAB.key ? <AutonomyBoundaryPopover compact /> : undefined}
      />
      <div className="st-wrap">
        <div className="st-in st-flat">{contentNode}</div>
      </div>
    </div>
  );
};
export default SettingsPage;
