import React from 'react';
import { Check, Circle, CircleAlert, CircleDashed, Minus, Pause, Play, type LucideIcon } from 'lucide-react';

/** 专项简报里状态和检查项的小图标（T1253）：线性图标，不再用 ▶ ✓ ⏸ ◐ 这类字符当图标（字体一换就变样、和别处的图标不是一套） */
const ICONS: Record<string, LucideIcon> = {
  owner: CircleAlert, wait: CircleAlert, doing: Play, check: CircleDashed, done: Check, next: Circle, stop: Pause, gone: Minus,
};

export const StateIcon: React.FC<{ k: string; size?: number }> = ({ k, size = 12 }) => {
  const I: LucideIcon = ICONS[k] ?? Circle;
  return <I size={size} strokeWidth={2.2} aria-hidden="true" className="st-icon" />;
};
