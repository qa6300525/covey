/**
 * 输入栏 9 列官方小表情面板（按 emoji_catalog 能力位开启，绝不用于给他人消息点表态）：
 * - 顶部轻量搜索框 + 顶部流式「最近使用（MRU，本地记住 18 个）」+ 9 列高密度表情网格 + 底部水平分组切换栏；
 * - 首帧先画前 48 个，下一帧补齐剩余项，只为当前可见分组与常用项按 64 批懒拉 im_emojis 贴图；
 * - 选中后按 [表情名] 文本码插入光标处并记住常用，支持 Esc 与点外部关闭。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Loader2, Search, X } from 'lucide-react';
import { ImEmojiImg } from './ImInteractions';
import { IM_BLOB_PRIO } from './imMediaBlob';
import {
  formatNativeEmojiToken,
  loadImEmojiMru,
  recordImEmojiMru,
  type ImEmojiCatalogGroup,
  type ImEmojiCatalogItem,
} from './imChat';

const FIRST_FRAME_LIMIT = 48;

export interface ImEmojiPickerProps {
  scope: string;
  groups: readonly ImEmojiCatalogGroup[];
  loading: boolean;
  error: string;
  canEmojiAssets: boolean;
  onRequestEmojis: (keys: readonly string[]) => void;
  onRetryCatalog: () => void;
  onPick: (token: string, item: ImEmojiCatalogItem, keepOpen: boolean) => void;
  onClose: () => void;
}

export const ImEmojiPicker: React.FC<ImEmojiPickerProps> = ({
  scope,
  groups,
  loading,
  error,
  canEmojiAssets,
  onRequestEmojis,
  onRetryCatalog,
  onPick,
  onClose,
}) => {
  const [query, setQuery] = useState<string>('');
  const [activeGroupIdx, setActiveGroupIdx] = useState<number>(0);
  const [expandedCount, setExpandedCount] = useState<number>(FIRST_FRAME_LIMIT);
  const [mruKeys, setMruKeys] = useState<string[]>(() => loadImEmojiMru(scope));
  const searchRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setMruKeys(loadImEmojiMru(scope));
  }, [scope]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const safeGroupIdx: number = groups.length > 0 ? Math.min(activeGroupIdx, groups.length - 1) : 0;
  const activeGroup: ImEmojiCatalogGroup | undefined = groups[safeGroupIdx];

  const allByKey = useMemo(() => {
    const map = new Map<string, ImEmojiCatalogItem>();
    for (const g of groups) {
      for (const e of g.emojis) {
        if (!map.has(e.key)) map.set(e.key, e);
      }
    }
    return map;
  }, [groups]);

  const mruItems: ImEmojiCatalogItem[] = useMemo(() => {
    const out: ImEmojiCatalogItem[] = [];
    for (const k of mruKeys) {
      const hit = allByKey.get(k);
      if (hit) out.push(hit);
    }
    return out;
  }, [allByKey, mruKeys]);

  const kw: string = query.trim().toLowerCase();
  const activeItems: ImEmojiCatalogItem[] = useMemo(() => {
    if (!kw) return activeGroup?.emojis ?? [];
    const out: ImEmojiCatalogItem[] = [];
    const seen = new Set<string>();
    for (const g of groups) {
      for (const e of g.emojis) {
        if (seen.has(e.key)) continue;
        if (e.label.toLowerCase().includes(kw) || e.key.toLowerCase().includes(kw)) {
          seen.add(e.key);
          out.push(e);
        }
      }
    }
    return out;
  }, [activeGroup, groups, kw]);

  // 首帧仅挂前 48 枚表情，下一帧补齐余项，保证弹窗首开零卡顿
  useEffect(() => {
    if (activeItems.length <= FIRST_FRAME_LIMIT) {
      setExpandedCount(activeItems.length);
      return undefined;
    }
    setExpandedCount(FIRST_FRAME_LIMIT);
    const raf = window.requestAnimationFrame(() => {
      setExpandedCount(activeItems.length);
    });
    return () => window.cancelAnimationFrame(raf);
  }, [activeItems.length, safeGroupIdx, kw]);

  const visibleItems: ImEmojiCatalogItem[] = useMemo(
    () => activeItems.slice(0, Math.max(FIRST_FRAME_LIMIT, expandedCount)),
    [activeItems, expandedCount],
  );

  // 只为当前分组可见表情与常用区批量懒拉官方贴图，不一次性扫全部目录
  useEffect(() => {
    if (!canEmojiAssets) return;
    const keys: string[] = [];
    const seen = new Set<string>();
    for (const item of [...mruItems, ...visibleItems]) {
      if (!item.key || seen.has(item.key)) continue;
      seen.add(item.key);
      keys.push(item.key);
    }
    if (keys.length) onRequestEmojis(keys);
  }, [canEmojiAssets, mruItems, onRequestEmojis, visibleItems]);

  const handleSelect = (item: ImEmojiCatalogItem, shiftKey: boolean): void => {
    setMruKeys((prev) => recordImEmojiMru(scope, item.key, prev));
    onPick(formatNativeEmojiToken(item), item, shiftKey);
  };

  return (
    <div
      className="im-emoji-pop"
      role="dialog"
      aria-label="选择官方小表情"
      data-testid="im-emoji-picker"
      onClick={(e) => e.stopPropagation()}
    >
      <div className="im-emoji-top">
        <div className="im-emoji-search">
          <Search className="im-emoji-search-ic" aria-hidden="true" />
          <input
            ref={searchRef}
            type="search"
            className="im-emoji-search-in"
            value={query}
            placeholder="搜索表情名称"
            aria-label="搜索表情名称"
            data-testid="im-emoji-search"
            onChange={(e) => setQuery(e.target.value)}
          />
          {query ? (
            <button
              type="button"
              className="im-emoji-clear"
              aria-label="清空搜索"
              onClick={() => setQuery('')}
            >
              <X aria-hidden="true" />
            </button>
          ) : null}
        </div>
        <button
          type="button"
          className="im-ico-btn"
          aria-label="关闭表情面板"
          onClick={onClose}
        >
          <X aria-hidden="true" />
        </button>
      </div>

      <div className="im-emoji-scroll" data-testid="im-emoji-grid-scroll">
        {loading && !groups.length ? (
          <div className="im-emoji-state" role="status">
            <Loader2 className="im-spin" aria-hidden="true" />
            <span>正在加载表情目录…</span>
          </div>
        ) : error && !groups.length ? (
          <div className="im-emoji-state" role="alert">
            <span>{error}</span>
            <button type="button" className="btn sm" onClick={onRetryCatalog}>
              再试一次
            </button>
          </div>
        ) : activeItems.length === 0 ? (
          <div className="im-emoji-state">
            <span>{kw ? `没找到“${query.trim()}”相关表情` : '这个分组里还没有表情'}</span>
          </div>
        ) : (
          <div className="im-emoji-grid" data-testid="im-emoji-grid">
            {!kw && mruItems.length > 0 ? (
              <>
                <div className="im-emoji-sec-title" data-testid="im-emoji-mru-title">最近使用</div>
                {mruItems.map((item) => (
                  <button
                    key={`mru:${item.key}`}
                    type="button"
                    className="im-emoji-cell"
                    title={item.label}
                    aria-label={item.label}
                    data-testid={`im-emoji-mru-${item.key}`}
                    onClick={(e) => handleSelect(item, e.shiftKey)}
                  >
                    <ImEmojiImg
                      scope={scope}
                      emojiKey={item.key}
                      label={item.label}
                      size="picker"
                      priority={IM_BLOB_PRIO.VISIBLE_CHAT}
                    />
                  </button>
                ))}
              </>
            ) : null}

            <div className="im-emoji-sec-title">
              {kw ? `匹配结果（${activeItems.length}）` : activeGroup?.title || '全部表情'}
            </div>
            {visibleItems.map((item) => (
              <button
                key={item.key}
                type="button"
                className="im-emoji-cell"
                title={item.label}
                aria-label={item.label}
                data-testid={`im-emoji-cell-${item.key}`}
                onClick={(e) => handleSelect(item, e.shiftKey)}
              >
                <ImEmojiImg
                  scope={scope}
                  emojiKey={item.key}
                  label={item.label}
                  size="picker"
                  priority={IM_BLOB_PRIO.VISIBLE_CHAT}
                />
              </button>
            ))}
          </div>
        )}
      </div>

      {!kw && groups.length > 1 ? (
        <div className="im-emoji-tabs" role="tablist" aria-label="表情分组" data-hscroll="1">
          {groups.map((g, idx) => (
            <button
              key={g.id}
              type="button"
              role="tab"
              aria-selected={idx === safeGroupIdx}
              className={`im-emoji-tab short${idx === safeGroupIdx ? ' is-on' : ''}`}
              data-testid={`im-emoji-group-${g.id}`}
              onClick={() => setActiveGroupIdx(idx)}
            >
              {g.title}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
};
