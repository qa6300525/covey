/**
 * 工作台已入驻应用宿主页（路由 `/apps/:pluginId/:entryId`）：
 * - 同时兼容标准路由与桌面多窗格分屏 KeepAlivePool（直接从 useLocation().pathname 解析）；
 * - 按插件声明的 template 分发：
 *   - `im_chat` → 通用双栏/手机全屏聊天客户端 ImChatApp；
 *   - `external_link` → 安全外链说明页，仅放行 https:// 新标签打开，绝不 iframe；
 *   - `list_detail` / `dashboard` → 预留声明式模板优雅占位（可附原应用链接与插件设置直达）；
 *   - `inbox_source` → 只读收件箱已下线，只说一句去聊天应用看。
 */
import React from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeft, ExternalLink, Layers, Settings } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSettings } from '@client/src/hooks/use-workbench';
import { readCachedPluginsIndex, usePluginsIndex } from '@client/src/hooks/use-plugins';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { pluginsSupported } from './plugins';
import { ImChatApp } from './ImChatApp';
import { WorkbenchIcon } from './WorkbenchIcon';
import { findWorkbenchApp, parseAppRoute, type WorkbenchAppItem } from './workbenchApps';
import './imChat.css';

const TEMPLATE_LABELS: Readonly<Record<WorkbenchAppItem['template'], string>> = {
  im_chat: '通用聊天模板',
  inbox_source: '只读收件箱模板',
  external_link: '安全外链入口',
  list_detail: '列表详情模板（预留）',
  dashboard: '仪表盘模板（预留）',
};

const ReservedTemplateView: React.FC<{ app: WorkbenchAppItem }> = ({ app }) => {
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();

  return (
    <div className="im-generic-page" data-testid="workbench-app-generic" data-template={app.template}>
      {!desktop ? (
        <header className="im-chat-hdr">
          <div className="im-chat-hdr-l">
            <button
              type="button"
              className="im-m-ico"
              aria-label="返回消息大厅"
              onClick={() => void navigate('/lobby')}
            >
              <ArrowLeft aria-hidden="true" />
            </button>
            <div className="im-chat-hdr-txt">
              <h1 className="im-chat-hdr-title">{app.title}</h1>
              <span className="im-chat-hdr-sub">{TEMPLATE_LABELS[app.template]}</span>
            </div>
          </div>
        </header>
      ) : null}

      <div className="im-generic-scroll">
        <div className="im-generic-inner">
          <div className="im-generic-hdr">
            <div className="im-generic-title-row">
              <span className="im-generic-ico" aria-hidden="true">
                <WorkbenchIcon name={app.icon} />
              </span>
              <div>
                <h2>{app.title}</h2>
                <p className="im-generic-desc">
                  {app.description || `由插件「${app.pluginName}」提供的工作台入口。`}
                </p>
              </div>
            </div>
            <span className="im-tpl-tag short">{TEMPLATE_LABELS[app.template]}</span>
          </div>

          {app.template === 'external_link' ? (
            <div className="im-generic-card" data-testid="workbench-external-link-card">
              <h3>安全外部链接</h3>
              <p>
                为隔离账号凭据与浏览器安全边界，外部系统不会以内嵌窗口加载，点击下方按钮将在新标签页安全打开。
              </p>
              <div className="im-generic-acts">
                {app.externalUrl ? (
                  <a
                    href={app.externalUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="im-send-btn"
                    data-testid="workbench-external-open"
                  >
                    <span>{app.openExternalLabel}</span>
                    <ExternalLink aria-hidden="true" />
                  </a>
                ) : (
                  <span className="im-generic-warn">该入口未提供有效的 https:// 外部地址</span>
                )}
                <Link to={`/settings/plugins/${encodeURIComponent(app.pluginId)}`} className="im-hdr-btn">
                  <Settings aria-hidden="true" />
                  <span>插件设置</span>
                </Link>
              </div>
            </div>
          ) : app.template === 'inbox_source' ? (
            <div className="im-generic-card" data-testid="workbench-inbox-retired">
              <h3>只读收件箱已下线</h3>
              <p>消息请在工作台的聊天应用里看，那里能搜人、看群、直接回复。</p>
            </div>
          ) : (
            <div className="im-generic-card" data-testid="workbench-reserved-card">
              <div className="im-generic-card-head">
                <Layers aria-hidden="true" />
                <h3>通用声明式模板占位</h3>
              </div>
              <p>
                {app.template === 'list_detail'
                  ? '「列表详情」模板槽位已在工作台注册，待插件实现 workbench.view / workbench.action 数据视图后即可零前端代码直接展示列表、详情与一键预填草稿。'
                  : '「仪表盘」模板槽位已在工作台注册，待插件输出声明式组件树后即可直接以暖石纸感原生渲染指标与快捷动作。'}
              </p>
              <div className="im-generic-acts">
                {app.externalUrl ? (
                  <a
                    href={app.externalUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="im-send-btn"
                  >
                    <span>{app.openExternalLabel}</span>
                    <ExternalLink aria-hidden="true" />
                  </a>
                ) : null}
                <Link to={`/settings/plugins/${encodeURIComponent(app.pluginId)}`} className="im-hdr-btn">
                  <Settings aria-hidden="true" />
                  <span>查看插件详情</span>
                </Link>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

const WorkbenchAppPage: React.FC = () => {
  const loc = useLocation();
  const desktop: boolean = useIsDesktop();
  const paneActive: boolean = usePaneActive();
  const settingsQ = useSettings();
  const ops = settingsQ.data?.data?.ops;
  // 直达 /apps/<plugin>/<page> 时不等 /api/settings 返回即并行拉取并复用本地缓存清单立即挂载应用读 IndexedDB；
  // 仅当 /api/settings 明确返回且不含 plugin_op 时才显示不支持提示
  const cachedIdx = readCachedPluginsIndex();
  const explicitlyUnsupported: boolean = ops !== undefined && !pluginsSupported(ops);
  const indexEnabled: boolean = !explicitlyUnsupported && (ops !== undefined || Boolean(cachedIdx) || loc.pathname.startsWith('/apps/'));
  const idx = usePluginsIndex(indexEnabled, paneActive);
  const parsed = parseAppRoute(loc.pathname);

  if (explicitlyUnsupported) {
    return (
      <div className="im-generic-page" data-testid="workbench-app-unsupported">
        <div className="im-generic-scroll">
          <div className="im-generic-inner">
            <div className="im-generic-card">
              <h3>当前服务尚未启用插件工作台能力</h3>
              <p>升级本机 Bridge 后即可在工作台直接使用已入驻应用。</p>
              <div className="im-generic-acts">
                <Link to={desktop ? '/' : '/lobby'} className="im-hdr-btn">返回工作台</Link>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (idx.isLoading && !idx.data) {
    return (
      <div className="im-generic-page" data-testid="workbench-app-loading" role="status">
        <div className="im-generic-scroll">
          <div className="im-generic-inner">
            <div className="im-generic-card">
              <p>正在加载工作台应用…</p>
            </div>
          </div>
        </div>
      </div>
    );
  }

  const app: WorkbenchAppItem | null = parsed
    ? findWorkbenchApp(idx.data?.data, parsed.pluginId, parsed.entryId)
    : null;

  if (!app) {
    return (
      <div className="im-generic-page" data-testid="workbench-app-missing">
        <div className="im-generic-scroll">
          <div className="im-generic-inner">
            <div className="im-generic-card">
              <h3>这个应用当前未启用或已卸载</h3>
              <p>你可以在插件中心重新启用或安装它，工作台会自动恢复对应入口。</p>
              <div className="im-generic-acts">
                <Link to="/settings/plugins" className="im-send-btn">前往插件中心</Link>
                <Link to={desktop ? '/' : '/lobby'} className="im-hdr-btn">返回工作台</Link>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (app.template === 'im_chat') {
    return <ImChatApp app={app} paneActive={paneActive} />;
  }
  return <ReservedTemplateView app={app} />;
};

export default WorkbenchAppPage;
