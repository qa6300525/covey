/// <reference types="vite/client" />
import React from 'react';
import { UserRound } from 'lucide-react';
import { avatarLabel, openAvatarZoom } from './AvatarLightbox';
import { topicColor, topicIndex } from './look.gen';
import './badge.css';

const thumbs: Record<string, string> = import.meta.glob<string>('./avatars/*.webp', { eager: true, query: '?url&no-inline', import: 'default' });
const pictures: Record<string, string> = import.meta.glob<string>('./avatars/*.png', { eager: true, query: '?url&no-inline', import: 'default' });
const FULL_AVATAR_MIN_SIZE = 65;

/** 取出高清原图头像地址（放大预览、大图选择器与分享导出按需使用）；未知时 undefined */
export const pictureUrl = (name: string | undefined): string | undefined => (name ? pictures[`./avatars/${name}.png`] : undefined);

/** 取出列表小图 96x96 WebP 地址（缺省回退原图 PNG） */
export const thumbUrl = (name: string | undefined): string | undefined => (name ? thumbs[`./avatars/${name}.webp`] ?? pictures[`./avatars/${name}.png`] : undefined);

/** 这个头像名有没有图（管家 butler，专项的固定头像名） */
export const hasPicture = (name: string | undefined): boolean => Boolean(thumbUrl(name) || pictureUrl(name));

/** 复用飞书卡片的头像；列表小图用 96x96 WebP，大预览或点击放大按需加载 480x480 原图 PNG。
 *  默认不放大，避免拦截侧栏、大厅、列表等整行导航点击；仅在页头、对话发言头像等非导航位置显式传 zoom 开启放大观察。 */
export const RoleAvatar: React.FC<{
  name?: string;
  size?: number;
  zoom?: boolean;
  zoomLabel?: string;
  onChangeAvatar?: () => void;
  lazy?: boolean;
}> = ({ name, size = 22, zoom, zoomLabel, onChangeAvatar, lazy = false }) => {
  const fullSrc: string | undefined = pictureUrl(name);
  const src: string | undefined = size >= FULL_AVATAR_MIN_SIZE ? (fullSrc ?? thumbUrl(name)) : (thumbUrl(name) ?? fullSrc);
  if (!src) {
    return <UserRound className="a-avatar a-avatar-empty" aria-hidden="true" width={size} height={size} />;
  }
  const canZoom: boolean = zoom ?? false;
  if (!canZoom) {
    return (
      <img
        className="a-avatar"
        src={src}
        alt=""
        aria-hidden="true"
        width={size}
        height={size}
        draggable={false}
        loading={lazy ? 'lazy' : undefined}
        decoding={lazy ? 'async' : undefined}
      />
    );
  }
  const friendly: string = avatarLabel(name);
  const trigger = (e: React.SyntheticEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    openAvatarZoom({ name: name ?? '', src: fullSrc ?? src, label: zoomLabel, onChangeAvatar });
  };
  return (
    <img
      className="a-avatar a-avatar-zoom"
      src={src}
      alt={zoomLabel || friendly || '头像'}
      title={`点击放大查看${friendly ? `（${friendly}）` : '头像'}`}
      width={size}
      height={size}
      draggable={false}
      loading={lazy ? 'lazy' : undefined}
      decoding={lazy ? 'async' : undefined}
      role="button"
      tabIndex={0}
      data-avatar-zoom={name ?? ''}
      onClick={trigger}
      onKeyDown={(e: React.KeyboardEvent<HTMLImageElement>) => {
        if (e.key === 'Enter' || e.key === ' ') trigger(e);
      }}
    />
  );
};

/** 话题 T 号轻彩胶囊：沿用与飞书卡片一致的 12 色色相（topicIndex），淡底配同色相高可读字色；没有号码时灰底「T」。 */
export const TopicBadge: React.FC<{ number: number | null | undefined; className?: string }> = ({ number, className }) => {
  const idx: number = topicIndex(number);
  const color: string | null = topicColor(number);
  const cls: string = className ? `a-tbadge ${className}` : 'a-tbadge';
  return idx >= 0 && color
    ? (
      <span
        className={cls}
        data-tid-idx={idx}
        style={{
          '--tc': color,
          '--tid-bg': `var(--ui-tid-${idx}-bg)`,
          '--tid-fg': `var(--ui-tid-${idx}-fg)`,
        } as React.CSSProperties}
        aria-hidden="true"
      >
        T{number}
      </span>
    )
    : <span className={`${cls} none`} aria-hidden="true">T</span>;
};
