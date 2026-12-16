/// <reference types="vite/client" />
import React from 'react';
import { UserRound } from 'lucide-react';
import { topicColor } from './look.gen';
import './badge.css';

// T379：优先加载同目录已生成的 WebP 头像（80 张 154 KB vs PNG 1,113 KB，体积降 86%）
const pictures: Record<string, string> = import.meta.glob<string>('./avatars/*.webp', { eager: true, query: '?url', import: 'default' });

/** 这个头像名有没有图（管家 butler，专项的固定头像名） */
export const hasPicture = (name: string | undefined): boolean => !!name && !!pictures[`./avatars/${name}.webp`];

/** 复用飞书卡片的头像；专项名由 Bridge 同步，未知或尚未分配时显示中性图标。 */
export const RoleAvatar: React.FC<{ name?: string; size?: number }> = React.memo(function RoleAvatar({ name, size = 22 }) {
  const src: string | undefined = pictures[`./avatars/${name ?? ''}.webp`];
  return src
    ? <img className="a-avatar" src={src} alt="" aria-hidden="true" width={size} height={size} loading="lazy" decoding="async" />
    : <UserRound className="a-avatar a-avatar-empty" aria-hidden="true" width={size} height={size} />;
});

/** 话题头像：只注入 CSS 变量 --tb-c（绝不写内联 background，否则会压住主题样式导致深底深字看不清） */
export const TopicBadge: React.FC<{ number: number | null | undefined }> = React.memo(function TopicBadge({ number }) {
  const color: string | null = topicColor(number);
  return color
    ? <span className="a-tbadge" style={{ '--tb-c': color } as React.CSSProperties} aria-hidden="true">T{number}</span>
    : <span className="a-tbadge none" aria-hidden="true">T</span>;
});
