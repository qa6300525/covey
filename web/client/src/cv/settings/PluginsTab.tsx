/**
 * 网页设置「插件」（样张 A：单列点进去）：
 * - 一张列表：上面「已安装」、下面「可安装」（市场里还没装的），一个搜索框；系统内置扩展不在这里露面；
 * - 每行：类别图标、名字、一句话，出问题时名字后面一个词（要登录、要配置、出错了…），右侧开关或“安装”；
 * - 点一行进 /settings/plugins/:id，顶上是开关、下面直接是全部配置；安装回执带 op.next === 'auth' 时进页就拉起登录（一次性内存集合）；
 * - 市场目录 5 分钟前端缓存、250ms 防抖搜索；市场目录没校验过的不让装；旧 Bridge（settings.ops 不含 plugin_op）零插件请求、只读展示。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Plug, Search, X } from 'lucide-react';
import type {
  PluginActiveOp,
  PluginCatalogItem,
  PluginIndexData,
  PluginIndexItem,
  PluginMarketSourceMeta,
  SettingsAbout,
} from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Switch } from '@/components/ui/input';
import { toast } from 'sonner';
import {
  PLUGINS_TAB,
  PLUGINS_TO,
  filterMarketItems,
  isBuiltinExtension,
  isValidPluginId,
  marketCardState,
  marketSourceBanner,
  parsePluginsQuery,
  pluginKindOf,
  pluginRowWord,
  shouldAutoSyncEmptyMarket,
  sortInstalledPlugins,
} from '../plugins';
import { sendOp } from '../sendOp';
import { PluginDetail } from './PluginDetail';
import { PluginKindIcon } from './PluginKindIcon';
import { PluginPreviewModal } from './PluginModals';
import { formatPluginCatalogError, usePluginCatalog } from './usePluginCatalog';

/** 一次性内存集合：安装回执携带 op.next === 'auth' 时自动拉起一次登录弹窗，刷新不重复 */
const pendingAuthIds = new Set<string>();

export const PluginsTab: React.FC<{
  supported: boolean;
  sub?: string;
  pageId?: string;
  index: PluginIndexData | null;
  indexLoading: boolean;
  indexError: boolean;
  about: SettingsAbout | null;
  onRetryIndex: () => void;
}> = ({ supported, sub, pageId, index, indexLoading, indexError, about, onRetryIndex }) => {
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [sp, setSp] = useSearchParams();
  const qState = useMemo(() => parsePluginsQuery(sp), [sp]);
  const rootRef = useRef<HTMLDivElement>(null);

  // 市场目录状态（与 Settings 左栏全局搜索共用 5 分钟内存缓存与在途去重）
  const {
    catalog,
    loading: catalogLoading,
    error: catalogErr,
    fetchCatalog,
    clearCache: clearCatalogCache,
  } = usePluginCatalog(supported, !sub);
  const [searchInput, setSearchInput] = useState<string>('');
  const [debouncedQ, setDebouncedQ] = useState<string>('');
  const [toggleBusy, setToggleBusy] = useState<ReadonlySet<string>>(() => new Set());
  const [syncMarketBusy, setSyncMarketBusy] = useState<boolean>(false);
  const [previewReq, setPreviewReq] = useState<{
    mode: 'install' | 'upgrade';
    pluginId: string;
    pluginName: string;
    currentVersion?: string;
    targetVersion?: string;
    marketId?: string;
  } | null>(null);

  const searchTimerRef = useRef<number>(0);
  const autoSyncAttemptedRef = useRef<boolean>(false);

  // 搜索词只留在这一页：250ms 防抖后再过滤。不写进地址栏的 q，设置页把 ?q= 当成全设置搜索
  const onSearchChange = (next: string): void => {
    setSearchInput(next);
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    searchTimerRef.current = window.setTimeout(() => setDebouncedQ(next), 250);
  };

  useEffect(() => () => {
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
  }, []);

  // 切回桌面端时本页搜索框会隐藏，自动清空残留本地搜索词避免列表仍停在筛选态
  useEffect(() => {
    if (!desktop) return;
    if (searchTimerRef.current) window.clearTimeout(searchTimerRef.current);
    setSearchInput('');
    setDebouncedQ('');
  }, [desktop]);

  const updateQuery = useCallback((patch: Record<string, string | null>): void => {
    const next = new URLSearchParams(sp);
    for (const [k, v] of Object.entries(patch)) {
      if (!v || v === 'all') next.delete(k);
      else next.set(k, v);
    }
    setSp(next, { replace: true });
  }, [sp, setSp]);

  const allInstalledItems: PluginIndexItem[] = useMemo(() => sortInstalledPlugins(index?.items ?? []), [index?.items]);
  // 系统内置扩展不在插件中心露面：要在这里管的做成市场插件
  const installedPlugins: PluginIndexItem[] = useMemo(
    () => allInstalledItems.filter((it: PluginIndexItem) => !isBuiltinExtension(it)),
    [allInstalledItems],
  );
  const installedById = useMemo(
    () => new Map<string, PluginIndexItem>(allInstalledItems.map((it: PluginIndexItem) => [it.id, it])),
    [allInstalledItems],
  );
  const activeOpByPlugin = useMemo(() => {
    const m = new Map<string, PluginActiveOp>();
    for (const op of index?.active_ops ?? []) m.set(op.plugin_id, op);
    return m;
  }, [index?.active_ops]);

  const markets: PluginMarketSourceMeta[] = useMemo(
    () => (catalog?.markets?.length ? catalog.markets : index?.markets ?? []),
    [catalog?.markets, index?.markets],
  );
  const hasMarketFilter: boolean = Boolean(debouncedQ.trim());

  const quarantinedMarketIds = useMemo(
    () => new Set<string>(
      markets
        .filter((m: PluginMarketSourceMeta) => Boolean(marketSourceBanner(m)?.locked))
        .map((m: PluginMarketSourceMeta) => m.id),
    ),
    [markets],
  );
  const filteredMarket: PluginCatalogItem[] = useMemo(
    () => filterMarketItems(catalog?.items ?? [], { source: 'all', cat: 'all', q: debouncedQ }),
    [catalog?.items, debouncedQ],
  );

  const offline: boolean = indexError && Boolean(index);

  const onSyncMarket = useCallback(async (marketId?: string, opts?: { silent?: boolean }): Promise<void> => {
    if (syncMarketBusy || offline) return;
    setSyncMarketBusy(true);
    try {
      const res = await sendOp(
        { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'market_sync', ...(marketId ? { market_id: marketId } : {}) } },
        qc,
        undefined,
        undefined,
        25_000,
      );
      if (res.phase !== 'done') {
        const status: number | undefined = typeof (res as { status?: unknown }).status === 'number'
          ? (res as { status: number }).status
          : undefined;
        if (!opts?.silent) toast.error(formatPluginCatalogError(res.message || '刷新市场源没成功', status));
        return;
      }
      clearCatalogCache();
      await fetchCatalog(true);
      if (!opts?.silent) toast.success('已刷新市场索引');
    } finally {
      setSyncMarketBusy(false);
    }
  }, [syncMarketBusy, offline, qc, clearCatalogCache, fetchCatalog]);

  // 空缓存且无筛选进入商店时自动同步一次市场目录，避免首屏误报“没有找到匹配的插件”
  useEffect(() => {
    if (
      !shouldAutoSyncEmptyMarket({
        supported: supported && !sub,
        offline,
        view: 'market',
        catalogLoaded: catalog !== null && !catalogLoading && !catalogErr,
        catalogItemCount: catalog?.items?.length ?? 0,
        hasFilter: hasMarketFilter,
        alreadyAttempted: autoSyncAttemptedRef.current,
        busy: syncMarketBusy,
      })
    ) {
      return;
    }
    autoSyncAttemptedRef.current = true;
    void onSyncMarket(undefined, { silent: true });
  }, [supported, sub, offline, catalog, catalogLoading, catalogErr, hasMarketFilter, syncMarketBusy, onSyncMarket]);

  const pickedId: string = qState.pick.trim();
  const q: string = debouncedQ.trim().toLowerCase();
  const shownInstalled: PluginIndexItem[] = pickedId
    ? installedPlugins.filter((it: PluginIndexItem) => it.id === pickedId)
    : q
      ? installedPlugins.filter((it: PluginIndexItem) => `${it.name} ${it.summary} ${it.id}`.toLowerCase().includes(q))
      : installedPlugins;
  // 可安装：市场里还没装的；装过的在上面一组，不在这里再列一遍
  const allAvailable: PluginCatalogItem[] = filteredMarket.filter(
    (item: PluginCatalogItem) => !installedById.has(item.id) && !item.managed_elsewhere,
  );
  const available: PluginCatalogItem[] = pickedId
    ? allAvailable.filter((item: PluginCatalogItem) => item.id === pickedId)
    : allAvailable;
  const pickedName: string = shownInstalled[0]?.name ?? available[0]?.name ?? '';

  useEffect(() => {
    if (!supported || sub || !pickedId) return;
    const el: HTMLElement | null = rootRef.current?.querySelector<HTMLElement>('[data-picked="1"]') ?? null;
    el?.scrollIntoView({ block: 'center' });
  }, [supported, sub, pickedId, shownInstalled.length, available.length]);

  // 旧 Bridge 兼容态：不发任何 plugin_op / /api/plugins/* 请求，零红字报错
  if (!supported) {
    const oldExts: string[] = about?.extensions ?? [];
    return (
      <div className="plg-root" data-testid="plugins-legacy-compat">
        <div className="plg-head-row">
          <h2 className="st-ph">{PLUGINS_TAB.label}</h2>
        </div>
        <div className="plg-notice neutral">
          <Plug aria-hidden="true" />
          <span>当前本机 Covey 还未升级到支持网页插件中心的版本，更新 Covey 后即可在这里逛市场、装卸插件和扫码登录。</span>
        </div>
        <section className="st-sec">
          <h3 className="st-h">当前已加载的扩展（只读）</h3>
          <div className="st-list st-card">
            {oldExts.length ? (
              oldExts.map((name: string) => (
                <div key={name} className="st-item">
                  <div className="st-item-t">
                    <div className="st-item-l mono">{name}</div>
                    <div className="st-item-d">当前由本机旧版配置托管</div>
                  </div>
                </div>
              ))
            ) : (
              <div className="st-item">
                <div className="st-item-t">
                  <div className="st-item-d">还没有启用扩展</div>
                </div>
              </div>
            )}
          </div>
          <p className="st-note">
            可先前往<Link className="st-inline-link" to="/settings/upgrade">「更新」</Link>升级 Covey，再回来管理插件。
          </p>
        </section>
      </div>
    );
  }

  // 钻取单插件 5 段式详情页（/settings/plugins/:id）
  if (sub) {
    if (!isValidPluginId(sub)) {
      return (
        <div className="plg-root">
          <div className="st-empty">
            <p>插件标识格式不对</p>
            <Link className="btn sm" to={PLUGINS_TO}>返回插件列表</Link>
          </div>
        </div>
      );
    }
    const wantAutoAuth: boolean = qState.action === 'login' || pendingAuthIds.has(sub);
    return (
      <PluginDetail
        pluginId={sub}
        pageId={pageId}
        summaryItem={installedById.get(sub)}
        activeOp={activeOpByPlugin.get(sub)}
        offline={indexError && Boolean(index)}
        autoOpenAuth={wantAutoAuth}
        autoAuthTrack={qState.action === 'login' ? qState.track : ''}
        autoOpenLogs={qState.drawer === 'logs'}
        onConsumeAutoAuth={() => {
          pendingAuthIds.delete(sub);
          if (qState.action === 'login') updateQuery({ action: null, track: null });
        }}
      />
    );
  }

  const onInstallCommittedDone = ({ pluginId, openAuth }: { pluginId: string; openAuth: boolean }): void => {
    setPreviewReq(null);
    clearCatalogCache();
    if (openAuth) pendingAuthIds.add(pluginId);
    void navigate(`${PLUGINS_TO}/${encodeURIComponent(pluginId)}`);
  };

  const setEnabled = async (item: PluginIndexItem, next: boolean): Promise<void> => {
    if (toggleBusy.has(item.id) || offline) return;
    setToggleBusy((prev) => new Set(prev).add(item.id));
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'toggle', plugin_id: item.id, enabled: next } },
      qc,
    );
    setToggleBusy((prev) => {
      const out = new Set(prev);
      out.delete(item.id);
      return out;
    });
    if (res.phase !== 'done') {
      toast.error(`没办成：${res.message || '开关没切过去'}`);
      return;
    }
    if (next) toast.success(`已开启${item.name}`);
    else toast.success(`已停用${item.name}`, { action: { label: '撤销', onClick: () => void setEnabled({ ...item, enabled: false }, true) } });
  };

  const pendingAutoSync: boolean = shouldAutoSyncEmptyMarket({
    supported: supported && !sub,
    offline,
    view: 'market',
    catalogLoaded: catalog !== null && !catalogLoading && !catalogErr,
    catalogItemCount: catalog?.items?.length ?? 0,
    hasFilter: hasMarketFilter,
    alreadyAttempted: autoSyncAttemptedRef.current,
    busy: syncMarketBusy,
  });
  const marketBusy: boolean = syncMarketBusy || pendingAutoSync || catalogLoading;

  const renderInstalledRow = (item: PluginIndexItem): React.ReactNode => {
    const word = pluginRowWord(item);
    const picked: boolean = Boolean(pickedId && item.id === pickedId);
    return (
      <div
        key={item.id}
        role="button"
        tabIndex={0}
        className={picked ? 'plg-li plg-picked' : 'plg-li'}
        data-picked={picked ? '1' : undefined}
        data-testid={`plugin-row-${item.id}`}
        onClick={() => void navigate(`${PLUGINS_TO}/${encodeURIComponent(item.id)}`)}
        onKeyDown={(e: React.KeyboardEvent) => {
          if (e.key === 'Enter' && e.target === e.currentTarget) void navigate(`${PLUGINS_TO}/${encodeURIComponent(item.id)}`);
        }}
      >
        <PluginKindIcon kind={pluginKindOf(item)} />
        <span className="plg-li-body">
          <span className="plg-li-top">
            <span className="plg-li-name">{item.name}</span>
            {word ? <span className={`plg-li-word ${word.tone}`} data-testid={`plugin-row-word-${item.id}`}>{word.word}</span> : null}
          </span>
          {item.summary ? <span className="plg-li-desc">{item.summary}</span> : null}
        </span>
        {/* 外层包裹拦住点击冒泡，避免开关禁用态（pointer-events: none）时点击穿透触发整行跳转 */}
        <span
          className="plg-li-sw-wrap"
          onClick={(e: React.MouseEvent) => e.stopPropagation()}
          onKeyDown={(e: React.KeyboardEvent) => e.stopPropagation()}
        >
          <Switch
            checked={item.enabled}
            aria-label={item.enabled ? `停用${item.name}` : `开启${item.name}`}
            className="plg-li-sw"
            disabled={offline || toggleBusy.has(item.id)}
            data-testid={`plugin-row-switch-${item.id}`}
            onCheckedChange={(next: boolean) => void setEnabled(item, next)}
          />
        </span>
      </div>
    );
  };

  const renderMarketRow = (item: PluginCatalogItem): React.ReactNode => {
    const locked: boolean = quarantinedMarketIds.has(item.market_id);
    const cardSt = marketCardState(item, undefined);
    const picked: boolean = Boolean(pickedId && item.id === pickedId);
    return (
      <div
        key={`${item.market_id}:${item.id}`}
        className={picked ? 'plg-li plg-picked' : 'plg-li'}
        data-picked={picked ? '1' : undefined}
        data-testid={`market-item-${item.id}`}
      >
        <PluginKindIcon kind={pluginKindOf(item)} />
        <span className="plg-li-body">
          <span className="plg-li-top">
            <span className="plg-li-name">{item.name}</span>
            {cardSt.state === 'problem' ? <span className="plg-li-word stop">{cardSt.reason || '暂不兼容'}</span> : null}
          </span>
          {item.summary ? <span className="plg-li-desc">{item.summary}</span> : null}
        </span>
        {cardSt.state === 'install' ? (
          <button
            type="button"
            className="btn sm"
            disabled={offline || locked}
            title={locked ? '这个市场的目录没通过校验，先不装' : undefined}
            data-testid={`market-install-${item.id}`}
            onClick={() => setPreviewReq({
              mode: 'install',
              pluginId: item.id,
              pluginName: item.name,
              targetVersion: item.version,
              marketId: item.market_id,
            })}
          >
            {locked ? '先不装' : '安装'}
          </button>
        ) : null}
      </div>
    );
  };

  return (
    <div ref={rootRef} className="plg-root plg-list" data-testid="plugins-page">
      <div className="plg-head-row">
        <h2 className="st-ph">{PLUGINS_TAB.label}</h2>
        {/* 电脑端已由设置左栏唯一搜索框统一检索设置与已安装/市场插件，手机端无左栏才在本页留一只搜索框 */}
        {!desktop ? (
          <label className="plg-find">
            <Search aria-hidden="true" />
            <input
              type="search"
              value={searchInput}
              placeholder="搜索插件"
              aria-label="搜索插件"
              data-testid="plugins-search-input"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => onSearchChange(e.target.value)}
            />
            {searchInput ? (
              <button type="button" className="plg-find-x" aria-label="清空搜索" onClick={() => onSearchChange('')}>
                <X aria-hidden="true" />
              </button>
            ) : null}
          </label>
        ) : null}
      </div>

      {offline ? (
        <div className="plg-banner wait" role="status" data-testid="plugins-offline-banner">
          <AlertTriangle aria-hidden="true" />
          <span>和本机的 Covey 断开了，下面是断开前的样子；连上后能接着改</span>
        </div>
      ) : null}

      {pickedId ? (
        <div className="plg-pick-bar" role="status" data-testid="plugins-pick-bar">
          <span>{pickedName ? `已定位到「${pickedName}」` : marketBusy ? '正在市场里查找这个插件…' : `列表里没找到「${pickedId}」`}</span>
          <button type="button" className="plg-foot-link" data-testid="plugins-pick-clear" onClick={() => updateQuery({ pick: null })}>
            查看全部
          </button>
        </div>
      ) : null}

      {indexLoading && !index ? (
        <div className="st-skel" aria-busy="true">
          <div className="st-skel-row" />
          <div className="st-skel-row" />
          <div className="st-skel-row" />
        </div>
      ) : indexError && !index ? (
        <div className="plg-banner fail" role="alert">
          <span>插件列表没读出来</span>
          <button type="button" className="btn sm" onClick={onRetryIndex}>再读一次</button>
        </div>
      ) : (
        <>
          {shownInstalled.length ? (
            <section data-testid="plugins-installed-section">
              <h3 className="plg-gl">已安装 · {shownInstalled.length}</h3>
              <div className="plg-rows" data-testid="plugins-installed-list">{shownInstalled.map(renderInstalledRow)}</div>
            </section>
          ) : !q && !pickedId ? (
            <p className="plg-empty" data-testid="plugins-empty-state">还没装插件，下面挑一个装上</p>
          ) : null}

          {available.length ? (
            <section data-testid="plugins-market-list">
              <h3 className="plg-gl">可安装 · {available.length}</h3>
              <div className="plg-rows">{available.map(renderMarketRow)}</div>
            </section>
          ) : marketBusy && !q ? (
            <p className="plg-empty" role="status">正在看市场里有什么新插件…</p>
          ) : catalogErr && !q ? (
            <div className="plg-banner wait" role="status">
              <span>市场目录没读到：{formatPluginCatalogError(catalogErr)}</span>
              <button type="button" className="btn sm" onClick={() => void onSyncMarket()}>再试一次</button>
            </div>
          ) : null}

          {q && !shownInstalled.length && !available.length ? (
            <p className="plg-empty" data-testid="plugins-search-empty">
              没有叫“{debouncedQ.trim()}”的插件，换个词试试
              <button type="button" className="plg-foot-link" onClick={() => onSearchChange('')}>清空搜索</button>
            </p>
          ) : null}
        </>
      )}

      {previewReq ? (
        <PluginPreviewModal
          open
          mode={previewReq.mode}
          pluginId={previewReq.pluginId}
          pluginName={previewReq.pluginName}
          currentVersion={previewReq.currentVersion}
          targetVersion={previewReq.targetVersion}
          marketId={previewReq.marketId}
          activeOp={activeOpByPlugin.get(previewReq.pluginId)}
          onClose={() => setPreviewReq(null)}
          onCommittedDone={onInstallCommittedDone}
        />
      ) : null}
    </div>
  );
};
