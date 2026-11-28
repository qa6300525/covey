import { useSyncExternalStore } from 'react';
import { dropLegacy, pref, setPref } from './lib';
import { isBadgeStyle, isPaletteKey, paletteMeta, type BadgeStyle, type PaletteKey } from './palettes';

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
  set({ palette: k, light: meta.light });
};
export const setBadgeStyle = (s: BadgeStyle): void => {
  setPref('badge_style', s);
  set({ badgeStyle: s });
};
export const setLight = (v: boolean): void => {
  setPalette(v ? 'mist' : 'obsidian');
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
