import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, Search } from 'lucide-react';
import type { ModelHealthBadge } from '@shared/api.interface';
import './picker.css';

const HARD_ERRORS = new Set(['region_blocked', 'authentication_error', 'quota_exhausted', 'model_blocked']);

export function isHardUnavailable(health?: ModelHealthBadge): boolean {
  return !!health && health.state === 'cooldown' && HARD_ERRORS.has(health.error ?? '');
}

export const HealthDot: React.FC<{ health?: ModelHealthBadge; showUnknown?: boolean }> = ({ health, showUnknown = false }) => {
  const state = health?.state ?? 'unknown';
  if (state === 'unknown' && !showUnknown) return null;
  const hard = isHardUnavailable(health) ? ' hard' : '';
  return <span className={`mh-dot ${state}${hard}`} title={health?.detail || (state === 'unknown' ? '尚未检测' : '')} aria-hidden="true" />;
};

export const HealthPill: React.FC<{ health?: ModelHealthBadge }> = ({ health }) => {
  if (!health || !health.label || health.state === 'unknown') return null;
  const hard = isHardUnavailable(health) ? ' hard' : '';
  return (
    <span className={`mh-pill ${health.state}${hard}`} title={health.detail || health.label}>
      {health.label}
    </span>
  );
};

/** Parse plain-text Feishu/Settings suffix ("Model · 可用" / "Model · 冷却 4分") into clean text + badge when structured health isn't attached. */
export function parseOptionHealth(text: string): { clean: string; health?: ModelHealthBadge } {
  const idx = text.lastIndexOf(' · ');
  if (idx <= 0) return { clean: text };
  const tail = text.slice(idx + 3).trim();
  const clean = text.slice(0, idx);
  if (tail === '可用') return { clean, health: { state: 'healthy', label: '可用', detail: '近期可用' } };
  if (tail === '重试中') return { clean, health: { state: 'degraded', label: '重试中', detail: '正在异常重试' } };
  if (tail === '待复测') return { clean, health: { state: 'half_open', label: '待复测', detail: '冷却已过，下次自动复测' } };
  if (tail.startsWith('冷却 ')) return { clean, health: { state: 'cooldown', label: tail, detail: tail } };
  if (tail === '地区不支持' || tail === '登录失效' || tail === '额度耗尽' || tail === '账号受限') {
    const errMap: Record<string, string> = {
      地区不支持: 'region_blocked',
      登录失效: 'authentication_error',
      额度耗尽: 'quota_exhausted',
      账号受限: 'model_blocked',
    };
    return { clean, health: { state: 'cooldown', label: tail, error: errMap[tail], detail: tail } };
  }
  return { clean: text };
}

export interface CustomSelectOption {
  value: string;
  text: string;
  sub?: string;
  group?: string;
  health?: ModelHealthBadge;
  disabled?: string;
}

export interface CustomSelectProps {
  label: string;
  options: CustomSelectOption[];
  value: string;
  onPick: (value: string) => void;
  disabled?: boolean;
  compact?: boolean;
  searchable?: boolean;
  /** 搜索框里的提示（如“搜索模型…”）；不给就是“搜索…” */
  searchPlaceholder?: string;
  showHealthDot?: boolean;
  headerSummary?: string;
  headerAction?: React.ReactNode;
}

interface MenuRect {
  left: number;
  width: number;
  top?: number;
  bottom?: number;
  maxHeight: number;
}

export const CustomSelect: React.FC<CustomSelectProps> = ({
  label,
  options,
  value,
  onPick,
  disabled = false,
  compact = false,
  searchable = false,
  searchPlaceholder = '搜索…',
  showHealthDot = false,
  headerSummary,
  headerAction,
}) => {
  const [open, setOpen] = useState<boolean>(false);
  const [query, setQuery] = useState<string>('');
  const [activeIdx, setActiveIdx] = useState<number>(-1);
  const [rect, setRect] = useState<MenuRect | null>(null);
  const [isLight, setIsLight] = useState<boolean>(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  const selected = useMemo(
    () => options.find((o) => o.value === value) ?? (value ? { value, text: value } : undefined),
    [options, value],
  );

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter(
      (o) =>
        o.text.toLowerCase().includes(q) ||
        o.value.toLowerCase().includes(q) ||
        (o.sub && o.sub.toLowerCase().includes(q)) ||
        (o.health?.label && o.health.label.toLowerCase().includes(q)),
    );
  }, [options, query]);

  const measure = (): void => {
    const el = triggerRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const width = Math.min(Math.max(r.width, 260), Math.min(480, vw - 20));
    const left = Math.max(10, Math.min(r.left, vw - width - 10));
    const spaceBelow = vh - r.bottom - 14;
    const spaceAbove = r.top - 14;
    const openUp = spaceBelow < 220 && spaceAbove > spaceBelow;
    if (openUp) {
      setRect({ left, width, bottom: vh - r.top + 6, maxHeight: Math.max(140, Math.min(340, spaceAbove)) });
    } else {
      setRect({ left, width, top: r.bottom + 6, maxHeight: Math.max(140, Math.min(340, spaceBelow)) });
    }
    const root = el.closest('.cv');
    setIsLight(!!root?.classList.contains('light'));
  };

  useLayoutEffect(() => {
    if (!open) return undefined;
    measure();
    const onScrollOrResize = (): void => measure();
    window.addEventListener('resize', onScrollOrResize);
    window.addEventListener('scroll', onScrollOrResize, true);
    return () => {
      window.removeEventListener('resize', onScrollOrResize);
      window.removeEventListener('scroll', onScrollOrResize, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) {
      setQuery('');
      setActiveIdx(-1);
      return undefined;
    }
    const curIdx = filtered.findIndex((o) => o.value === value);
    setActiveIdx(curIdx >= 0 ? curIdx : 0);
    if (searchable && options.length >= 7 && typeof window.matchMedia === 'function' && !window.matchMedia('(pointer: coarse)').matches) {
      window.requestAnimationFrame(() => searchRef.current?.focus());
    }
    const onDown = (e: PointerEvent): void => {
      const target = e.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        // 下拉开着时 Esc 只关下拉：外面的换配置面板也在 document 上听 Esc，这里在捕获阶段先拿到并拦住，不然两层一起关
        e.stopPropagation();
        e.stopImmediatePropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onDown);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('pointerdown', onDown);
      document.removeEventListener('keydown', onKey, true);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const choose = (opt: CustomSelectOption): void => {
    if (opt.disabled) return;
    setOpen(false);
    if (opt.value !== value) onPick(opt.value);
    triggerRef.current?.focus();
  };

  const onKeyDown = (e: React.KeyboardEvent): void => {
    if (!open) {
      if (e.key === 'Enter' || e.key === ' ' || e.key === 'ArrowDown') {
        e.preventDefault();
        if (!disabled) setOpen(true);
      }
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      setActiveIdx((prev) => (filtered.length ? (prev + 1) % filtered.length : -1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActiveIdx((prev) => (filtered.length ? (prev - 1 + filtered.length) % filtered.length : -1));
    } else if (e.key === 'Enter' && activeIdx >= 0 && filtered[activeIdx]) {
      e.preventDefault();
      choose(filtered[activeIdx]);
    }
  };

  const showSearch = searchable && options.length >= 7;

  const portalHost: Element | null =
    typeof document === 'undefined' ? null : (triggerRef.current?.closest('.cv') ?? document.body);
  const needsThemeClass = portalHost === (typeof document === 'undefined' ? null : document.body);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`cs-trigger${compact ? ' compact' : ''}${open ? ' open' : ''}`}
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        title={selected?.health?.detail ? `${selected.text}（${selected.health.detail}）` : selected?.text}
        onClick={() => !disabled && setOpen((v) => !v)}
        onKeyDown={onKeyDown}
      >
        {showHealthDot ? <HealthDot health={selected?.health} showUnknown /> : null}
        <span className="cs-val">{selected?.text ?? ''}</span>
        <HealthPill health={selected?.health} />
        <ChevronDown className="cs-chev" aria-hidden="true" />
      </button>
      {open && rect && portalHost
        ? createPortal(
            <div
              className={needsThemeClass ? (isLight ? 'cv light cv-portal-root' : 'cv cv-portal-root') : 'cv-portal-root'}
              data-cv-picker-pop="1"
            >
              <div
                ref={menuRef}
                className="cs-menu"
                role="listbox"
                aria-label={label}
                style={{
                  left: rect.left,
                  width: rect.width,
                  ...(rect.top !== undefined ? { top: rect.top } : {}),
                  ...(rect.bottom !== undefined ? { bottom: rect.bottom } : {}),
                  maxHeight: rect.maxHeight,
                }}
                onKeyDown={onKeyDown}
              >
                {headerSummary || headerAction ? (
                  <div className="cs-head">
                    <span>{headerSummary ?? ''}</span>
                    {headerAction}
                  </div>
                ) : null}
                {showSearch ? (
                  <div className="cs-search">
                    <Search aria-hidden="true" />
                    <input
                      ref={searchRef}
                      type="text"
                      value={query}
                      placeholder={searchPlaceholder}
                      onChange={(e) => {
                        setQuery(e.target.value);
                        setActiveIdx(0);
                      }}
                    />
                  </div>
                ) : null}
                <div className="cs-list">
                  {filtered.length ? (() => {
                    const groups = new Set(filtered.map((o) => o.group).filter(Boolean));
                    const showGroups = groups.size >= 2;
                    let lastGroup: string | undefined;
                    return filtered.map((opt, idx) => {
                      const isSel = opt.value === value;
                      const muted = opt.health?.state === 'cooldown' || opt.health?.state === 'degraded';
                      const needHead = showGroups && !!opt.group && opt.group !== lastGroup;
                      if (opt.group) lastGroup = opt.group;
                      return (
                        <React.Fragment key={opt.value}>
                          {needHead ? <div className="cs-group" role="presentation">{opt.group}</div> : null}
                          <button
                            type="button"
                            role="option"
                            aria-selected={isSel}
                            disabled={!!opt.disabled}
                            title={opt.disabled || opt.health?.detail || opt.text}
                            className={`cs-item${isSel ? ' on' : ''}${idx === activeIdx ? ' hi' : ''}${muted ? ' muted' : ''}`}
                            onMouseEnter={() => setActiveIdx(idx)}
                            onClick={() => choose(opt)}
                          >
                            {showHealthDot ? <HealthDot health={opt.health} showUnknown /> : null}
                            <span className="cs-item-tx">{opt.text}</span>
                            {opt.sub ? <span className="cs-item-sub">{opt.sub}</span> : null}
                            <HealthPill health={opt.health} />
                            {isSel ? <Check className="cs-check" aria-hidden="true" /> : null}
                          </button>
                        </React.Fragment>
                      );
                    });
                  })() : (
                    <div className="cs-empty">没有匹配的选项</div>
                  )}
                </div>
              </div>
            </div>,
            portalHost,
          )
        : null}
    </>
  );
};
