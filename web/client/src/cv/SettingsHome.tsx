import React from 'react';
import { Link } from 'react-router-dom';
import {
  BarChart3, Bot, BookMarked, CalendarClock, ChevronRight, Clock, Download, FolderTree, Gauge, Info, MessageSquareReply, Palette, Plug, Settings2, SlidersHorizontal,
} from 'lucide-react';
import type { SettingsNavGroup } from './settingsNav';
import { ThemeSeg } from './settings/GeneralTab';
import './m/board-settings.css';

/** 手机设置首页（方案 A）：与电脑左栏 100% 同构的 3 大组列表（常规与偏好 / 环境与记忆 / 运行与系统），加自动化「周期任务」入口。
 *  最上面两行最常用的不用点进去：外观（深色、浅色、跟随系统，当场换）和额度概览（各来源几个号能用，点了进「账号额度」）。 */
const ICONS: Record<string, React.FC<{ 'aria-hidden'?: boolean }>> = {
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

interface HomeMarks {
  pending: number;
  workspace: number;
  plugins: number;
  upgrade: boolean;
  quota: boolean;
  autonomyBusy?: boolean;
}

/** 外观一行：三选一和「通用」页是同一个组件，选了当场换 */
const Looks: React.FC = () => (
  <div className="shome-row shome-look" data-testid="settings-home-look">
    <Palette aria-hidden />
    <span className="shome-t">外观</span>
    <ThemeSeg className="shome-seg" />
  </div>
);

export const SettingsHome: React.FC<{
  groups: SettingsNavGroup[];
  marks: HomeMarks;
  schedules: boolean;
  /** 额度概览一行（quota.ts quotaSummary）；没有额度来源是空串，不画那一行 */
  quota: string;
  /** 插件副文案（如“已装 3 个 · 1 个待处理”） */
  pluginsSummary?: string;
  search: React.ReactNode;
  results: React.ReactNode | null;
}> = ({ groups, marks, schedules, quota, pluginsSummary, search, results }) => (
  <div className="shome">
    {search}
    {results ?? (
      <>
        <section className="shome-sec shome-top" aria-label="常用">
          <div className="shome-list">
            <Looks />
            {quota ? (
              <Link to="/settings/quota" className="shome-row shome-quota" data-testid="settings-home-quota">
                <Gauge aria-hidden />
                <span className="shome-t">额度</span>
                <span className="shome-qs">{quota}</span>
                {marks.quota ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
                <ChevronRight className="shome-go" aria-hidden />
              </Link>
            ) : null}
          </div>
        </section>
        {groups.map((grp) => (
          <section key={grp.key} className="shome-sec" data-testid={`settings-home-group-${grp.key}`}>
            <h3 className="shome-h">{grp.label}</h3>
            <nav className="shome-list" aria-label={grp.label}>
              {grp.tabs.map((t) => {
                const Icon = ICONS[t.key] ?? Settings2;
                return (
                  <Link key={t.key} to={`/settings/${t.key}`} className="shome-row" data-testid={`settings-home-${t.key}`}>
                    <Icon aria-hidden />
                    <span className="shome-t">{t.label}</span>
                    {t.key === 'workspace' && marks.workspace ? <em className="a-badge wait" title={`有 ${marks.workspace} 条建议待处理`}>{marks.workspace}</em> : null}
                    {t.key === 'memory' && marks.pending ? <em className="a-badge wait" title={`有 ${marks.pending} 条记忆待审核`}>{marks.pending}</em> : null}
                    {t.key === 'plugins' && pluginsSummary ? <span className="shome-qs">{pluginsSummary}</span> : null}
                    {t.key === 'plugins' && marks.plugins ? <em className="a-badge wait" title={`有 ${marks.plugins} 个插件待处理`} data-testid="settings-plugins-pending">{marks.plugins}</em> : null}
                    {t.key === 'autonomy' && marks.autonomyBusy ? <i className="aut-tabdot" aria-label="忙碌托管开启中" data-testid="settings-home-autonomy-busy-dot" /> : null}
                    {t.key === 'upgrade' && marks.upgrade ? <i className="up-tabdot" aria-label="有新版本" /> : null}
                    {t.key === 'quota' && marks.quota ? <i className="q-tabdot" aria-label="有账号待处理" /> : null}
                    <ChevronRight className="shome-go" aria-hidden />
                  </Link>
                );
              })}
            </nav>
          </section>
        ))}
        {schedules ? (
          <section className="shome-sec">
            <h3 className="shome-h">自动化</h3>
            <nav className="shome-list" aria-label="自动化">
              <Link to="/schedules" className="shome-row" data-testid="settings-home-schedules">
                <CalendarClock aria-hidden />
                <span className="shome-t">周期任务</span>
                <ChevronRight className="shome-go" aria-hidden />
              </Link>
            </nav>
          </section>
        ) : null}
      </>
    )}
  </div>
);
