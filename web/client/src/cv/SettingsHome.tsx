/**
 * 手机端设置首页（UI-B4′）：
 * 顶部搜索框 + 3 组 iOS 风格入口卡片（常规与偏好 / 环境与记忆 / 运行与系统），
 * 点击分组项进入 `/settings/:tab` 二级单页专注操作。
 */
import React from 'react';
import { ChevronRight, Search, X } from 'lucide-react';
import type { SettingsData } from '@shared/api.interface';
import { tabSummary, type SettingsNavGroup } from './settingsNav';
import type { SettingsSearchHit } from './settingsSearch';

export const SettingsHome: React.FC<{
  groups: readonly SettingsNavGroup[];
  data: SettingsData | null | undefined;
  query: string;
  hits: readonly SettingsSearchHit[];
  onQueryChange: (q: string) => void;
  onSelectTab: (tab: string, sectionId?: string) => void;
  extra?: React.ReactNode;
}> = ({ groups, data, query, hits, onQueryChange, onSelectTab, extra }) => {
  const hasQuery: boolean = query.trim().length > 0;
  return (
    <div className="st-home" data-testid="settings-home">
      <div className="st-search-box">
        <Search className="st-search-ico" aria-hidden="true" />
        <input
          type="search"
          className="st-search-inp"
          value={query}
          placeholder="搜索设置项（模型、静默、配色、脱敏、工作区…）"
          aria-label="搜索设置项"
          data-testid="settings-search-input"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => onQueryChange(e.target.value)}
        />
        {hasQuery ? (
          <button
            type="button"
            className="st-search-clr"
            aria-label="清空搜索"
            onClick={() => onQueryChange('')}
          >
            <X size={14} />
          </button>
        ) : null}
      </div>

      {hasQuery ? (
        <div className="st-sr-list" role="list" data-testid="settings-search-results">
          {hits.length ? hits.map((h) => (
            <button
              key={h.id}
              type="button"
              className="st-sr-item"
              data-testid={`settings-hit-${h.tab}`}
              onClick={() => onSelectTab(h.tab, h.sectionId)}
            >
              <div className="st-sr-main">
                <div className="st-sr-title">{h.title}</div>
                <div className="st-sr-sub">{h.sub}</div>
              </div>
              <span className="st-sr-loc short">{h.groupLabel} · {h.tabLabel}</span>
              <ChevronRight className="st-home-chev" aria-hidden="true" />
            </button>
          )) : (
            <div className="st-sr-empty">没有找到与「{query.trim()}」相关的设置项</div>
          )}
        </div>
      ) : (
        <>
          {extra}
          {groups.map((g) => (
            <section key={g.key} className="st-home-group" data-testid={`settings-group-${g.key}`}>
              <h3 className="st-home-gh">{g.label}</h3>
              <div className="st-list">
                {g.items.map((it) => (
                  <button
                    key={it.key}
                    type="button"
                    className="st-home-row"
                    data-testid={`settings-home-item-${it.key}`}
                    onClick={() => onSelectTab(it.key)}
                  >
                    <div className="st-home-meta">
                      <span className="st-home-label">{it.label}</span>
                      <span className="st-home-desc">{tabSummary(data, it.key, it.desc)}</span>
                    </div>
                    <ChevronRight className="st-home-chev" aria-hidden="true" />
                  </button>
                ))}
              </div>
            </section>
          ))}
        </>
      )}
    </div>
  );
};
