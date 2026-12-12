import { useSyncExternalStore } from 'react';
import { dropLegacy, pref, setPref } from './lib';
import { createSubscribers } from '@client/src/lib/subscribers';
import { switchTheme } from '@/components/ui/logic';

/** 界面小状态：主题、侧栏收起。主题和收起记在本地。手机没有侧栏抽屉（T1022：导航只在底部标签栏，「话题」是一整页） */
interface UiState {
  light: boolean;
  /** 跟随系统的深浅色（设置里「外观」选了跟随系统）；light 是按系统解析出来的那一种 */
  auto: boolean;
  collapsed: boolean;
}
/* 跟随系统：covey.themeAuto 记着选了它；covey.theme 照旧写当下解析出来的深浅，入口页的骨架和自托管登录页只读 covey.theme，
 * 不用各自再判断一遍系统设置（只在离开期间系统换了深浅时，下次打开的骨架闪一下旧颜色） */
const SYSTEM_LIGHT = '(prefers-color-scheme: light)';
const systemLight = (): boolean => typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia(SYSTEM_LIGHT).matches;
const auto0: boolean = pref('themeAuto', '0') === '1';
let state: UiState = {
  light: auto0 ? systemLight() : pref('theme', 'dark') === 'light',
  auto: auto0,
  collapsed: pref('collapsed', '0') === '1',
};
if (auto0) setPref('theme', state.light ? 'light' : 'dark');
const { subscribe, emit } = createSubscribers();
const set = (p: Partial<UiState>): void => {
  state = { ...state, ...p };
  emit();
};
export const useUi = (): UiState => useSyncExternalStore(subscribe, () => state);
/** 不订阅地读一次（外壳画 className 时用：换主题不让整个外壳重画，T1081 二期） */
export const getUi = (): UiState => state;
/** 只订阅侧栏收起（外壳顶层不订阅它，只有侧栏那一块重画） */
export const useCollapsed = (): boolean => useSyncExternalStore(subscribe, () => state.collapsed);

/** 浏览器顶栏、状态栏和页面外沿跟着主题：同步 html/body 底色、color-scheme、data-theme 与 theme-color，避免软键盘弹起露出黑底 */
export const CHROME_BG: Record<'light' | 'dark', string> = { light: '#FAFAFB', dark: '#17181A' };
export function applyChrome(light: boolean): void {
  if (typeof document === 'undefined') return;
  const scheme: 'light' | 'dark' = light ? 'light' : 'dark';
  const bg: string = CHROME_BG[scheme];
  const root: HTMLElement = document.documentElement;
  root.dataset.theme = scheme;
  root.classList.toggle('light', light);
  root.style.colorScheme = scheme;
  root.style.backgroundColor = bg;
  if (document.body) {
    document.body.style.colorScheme = scheme;
    document.body.style.backgroundColor = bg;
  }
  let meta: HTMLMetaElement | null = document.querySelector('meta[name="theme-color"]');
  if (!meta) {
    meta = document.createElement('meta');
    meta.name = 'theme-color';
    document.head.appendChild(meta);
  }
  meta.content = bg;
  const statusBar: HTMLMetaElement | null = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
  if (statusBar) statusBar.content = light ? 'default' : 'black';
}
applyChrome(state.light);

/**
 * 换深浅色（方案 A v2 动效 5）：通过 components/ui/logic.ts 的 switchTheme 在切换瞬间给 <html> 挂 .theme-switching
 * （@layer state 内 transition: none !important）停住一帧过渡、强制当前帧一次干净重绘后再于双 rAF 摘除，
 * 消除几十个控件异步变色闪烁，同时保持不经 React 重画外壳与减弱动效直通降级。
 */
function paint(v: boolean, auto: boolean): void {
  setPref('theme', v ? 'light' : 'dark');
  if (typeof document !== 'undefined') {
    switchTheme(() => {
      document.querySelectorAll('.cv').forEach((el: Element) => el.classList.toggle('light', v));
      applyChrome(v);
    });
  }
  set({ light: v, auto });
}
/** 选定深色或浅色（不再跟随系统） */
export const setLight = (v: boolean): void => {
  setPref('themeAuto', '0');
  paint(v, false);
};
/** 跟随系统：现在按系统的深浅画，系统换了页面跟着换 */
export const followSystem = (): void => {
  setPref('themeAuto', '1');
  paint(systemLight(), true);
};
if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
  window.matchMedia(SYSTEM_LIGHT).addEventListener('change', (e: MediaQueryListEvent) => {
    if (state.auto) paint(e.matches, true);
  });
}
export const setCollapsed = (v: boolean): void => {
  setPref('collapsed', v ? '1' : '0');
  set({ collapsed: v });
};

/* 以前的「先放着」只记在这台浏览器上（covey.later）、只改这一端的计数；T647 P1-C3 起并成会告诉 Covey 的「不管了」（dismiss，
 * RecoverBits.tsx DismissButton）。旧缓存打开页面时删掉（lib.ts dropLegacy），不再读 */
try {
  dropLegacy(typeof window === 'undefined' ? null : window.localStorage);
} catch {
  /* 隐私模式 */
}
