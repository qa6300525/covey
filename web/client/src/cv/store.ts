import { useSyncExternalStore } from 'react';
import { dropLegacy, pref, setPref } from './lib';
import { isBadgeStyle, isPaletteKey, paletteMeta, type BadgeStyle, type PaletteKey } from './palettes';

/** 挂在 <html> 上、停掉所有过渡防切换闪烁的类名 */
export const THEME_SWITCHING = 'theme-switching';

/** 6 套主题对应的画布根底色（与 themes.css --bg 一致），写入 html/body/theme-color 防切页与冷启白闪/黑闪 */
export const PALETTE_BG: Readonly<Record<PaletteKey, string>> = {
  mist: '#f6f8fb',
  paper: '#faf8f3',
  sage: '#f4f8f5',
  rose: '#faf6f8',
  obsidian: '#0c0e13',
  nord: '#101620',
};

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  );
}

/** 同步 <html>、<body>、theme-color 与状态栏底色到当前主题，消除加载与切页白闪/黑闪 */
export function applyThemeChrome(palette: PaletteKey): void {
  if (typeof document === 'undefined') return;
  const meta = paletteMeta(palette);
  const bg: string = PALETTE_BG[palette] ?? PALETTE_BG.mist;
  const scheme: 'light' | 'dark' = meta.light ? 'light' : 'dark';
  const root: HTMLElement = document.documentElement;
  root.dataset.palette = palette;
  root.dataset.theme = scheme;
  root.classList.toggle('light', meta.light);
  root.style.colorScheme = scheme;
  root.style.setProperty('--cv-root-bg', bg);
  root.style.backgroundColor = bg;
  if (document.body) {
    document.body.style.colorScheme = scheme;
    document.body.style.backgroundColor = bg;
  }
  let metaTheme: HTMLMetaElement | null = document.querySelector('meta[name="theme-color"]');
  if (!metaTheme && document.head) {
    metaTheme = document.createElement('meta');
    metaTheme.name = 'theme-color';
    document.head.appendChild(metaTheme);
  }
  if (metaTheme) metaTheme.content = bg;
  const statusBar: HTMLMetaElement | null = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
  if (statusBar) statusBar.content = meta.light ? 'default' : 'black';
}

/** 切主题一帧干净重绘：挂 .theme-switching 禁用过渡 -> 应用主题并刷新样式 -> 双 rAF 后摘除；减弱动效时直通 */
export function switchTheme(apply: () => void): void {
  if (typeof document === 'undefined' || prefersReducedMotion()) {
    apply();
    return;
  }
  const root: HTMLElement = document.documentElement;
  root.classList.add(THEME_SWITCHING);
  try {
    apply();
    if (typeof getComputedStyle === 'function') {
      void getComputedStyle(root).backgroundColor;
    }
  } finally {
    const clear = (): void => {
      root.classList.remove(THEME_SWITCHING);
    };
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => requestAnimationFrame(clear));
    } else {
      setTimeout(clear, 0);
    }
  }
}

/** 界面小状态：精选配色方案、T 号徽标风格、侧栏收起、手机侧栏抽屉。主题和收起记在本地。 */
export interface UiState {
  light: boolean;
  palette: PaletteKey;
  badgeStyle: BadgeStyle;
  collapsed: boolean;
  /** 专项页右栏显隐（默认展开，可一键收起） */
  projectRail: boolean;
  /** 话题页右栏显隐偏好：'' 为智能按需（有步骤或记忆自动展开，空态自动收起），'1'/'0' 为手动指定 */
  topicRail: '' | '1' | '0';
  menu: boolean;
  /** 手机底部标签打开抽屉时滚到哪一段：专项或话题 */
  focus: '' | 'projects' | 'topics';
}

function initialPalette(): PaletteKey {
  const saved: string = pref('palette', '');
  if (isPaletteKey(saved)) return saved;
  return pref('theme', 'light') === 'dark' ? 'obsidian' : 'mist';
}

function initialBadgeStyle(): BadgeStyle {
  const saved: string = pref('badge_style', 'soft');
  return isBadgeStyle(saved) ? saved : 'soft';
}

function initialTopicRail(): '' | '1' | '0' {
  const saved: string = pref('rail.topic', '');
  return saved === '1' || saved === '0' ? saved : '';
}

const initPal: PaletteKey = initialPalette();
let state: UiState = {
  palette: initPal,
  light: paletteMeta(initPal).light,
  badgeStyle: initialBadgeStyle(),
  collapsed: pref('collapsed', '0') === '1',
  projectRail: pref('rail.project', '1') !== '0',
  topicRail: initialTopicRail(),
  menu: false,
  focus: '',
};
applyThemeChrome(state.palette);
const listeners = new Set<() => void>();
const set = (p: Partial<UiState>): void => {
  state = { ...state, ...p };
  listeners.forEach((l: () => void) => l());
};
export const useUi = (): UiState =>
  useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state,
  );
export const setPalette = (k: PaletteKey): void => {
  const meta = paletteMeta(k);
  setPref('palette', k);
  setPref('theme', meta.light ? 'light' : 'dark');
  switchTheme(() => {
    applyThemeChrome(k);
    set({ palette: k, light: meta.light });
  });
};
export const setBadgeStyle = (s: BadgeStyle): void => {
  setPref('badge_style', s);
  set({ badgeStyle: s });
};
export const setCollapsed = (v: boolean): void => {
  setPref('collapsed', v ? '1' : '0');
  set({ collapsed: v });
};
export const setProjectRail = (v: boolean): void => {
  setPref('rail.project', v ? '1' : '0');
  set({ projectRail: v });
};
export const setTopicRail = (v: boolean): void => {
  const next: '1' | '0' = v ? '1' : '0';
  setPref('rail.topic', next);
  set({ topicRail: next });
};
export const setMenu = (v: boolean, focus: UiState['focus'] = ''): void => set({ menu: v, focus });

try {
  dropLegacy(typeof window === 'undefined' ? null : window.localStorage);
} catch {
  /* 隐私模式 */
}
