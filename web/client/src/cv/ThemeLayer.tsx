// 挂到 body 上的层（全局提示框、看大图）也要拿到主题变量（T86 体检 #20a）：以前挂在 .cv 外面，浅色主题下提示框取到根上的深色
// --popover 成了黑底，看大图拿不到 --ease 等变量。这里套一层和外壳同样的配色类名（cv、light、pal-*），它自己不占位置。
import React, { useLayoutEffect } from 'react';
import { applyThemeChrome, useUi, type UiState } from './store';

/** 外壳和这些层共用的配色类名 */
export const themeClass = (ui: Pick<UiState, 'light' | 'palette' | 'badgeStyle'>): string =>
  `cv${ui.light ? ' light' : ''} pal-${ui.palette} bmode-${ui.badgeStyle}`;

export const ThemeLayer: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const ui: UiState = useUi();
  useLayoutEffect(() => {
    applyThemeChrome(ui.palette);
  }, [ui.palette]);
  return <div className={`${themeClass(ui)} cv-layer`}>{children}</div>;
};
