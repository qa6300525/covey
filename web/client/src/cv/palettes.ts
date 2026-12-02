/* 多套精选主题配色方案与 T 号徽标风格定义（设置页与侧栏快捷外观面板共用） */

export type PaletteKey = 'mist' | 'paper' | 'sage' | 'rose' | 'obsidian' | 'nord';
export type BadgeStyle = 'soft' | 'mono' | 'vivid';

export interface PaletteMeta {
  key: PaletteKey;
  name: string;
  desc: string;
  light: boolean;
  /** 预览色块：侧栏 / 画布 / 卡片 / 主色 */
  swatches: {
    side: string;
    bg: string;
    card: string;
    accent: string;
  };
}

export const PALETTES: readonly PaletteMeta[] = [
  {
    key: 'mist',
    name: '晨雾微光',
    desc: '珠光雾白 · 皇家靛青（默认）',
    light: true,
    swatches: { side: '#eef1f6', bg: '#f6f8fb', card: '#ffffff', accent: '#4b56d2' },
  },
  {
    key: 'paper',
    name: '宣纸暖陶',
    desc: '温润米白 · 陶土暖棕（久看不累）',
    light: true,
    swatches: { side: '#f1ede4', bg: '#faf8f3', card: '#ffffff', accent: '#bf5b3d' },
  },
  {
    key: 'sage',
    name: '竹青松石',
    desc: '薄荷雾白 · 松石翠绿（自然护眼）',
    light: true,
    swatches: { side: '#eaf1ed', bg: '#f4f8f6', card: '#ffffff', accent: '#21785a' },
  },
  {
    key: 'rose',
    name: '烟粉石英',
    desc: '柔粉石英 · 梅子浆果（温婉雅致）',
    light: true,
    swatches: { side: '#f3ecef', bg: '#faf6f8', card: '#ffffff', accent: '#9b3f6b' },
  },
  {
    key: 'obsidian',
    name: '曜石深空',
    desc: '碳黑石墨 · 星云蓝紫（深色高对比）',
    light: false,
    swatches: { side: '#111318', bg: '#0c0e13', card: '#161922', accent: '#6e7bf2' },
  },
  {
    key: 'nord',
    name: '极夜冰川',
    desc: '北欧深蓝 · 冰川青蓝（柔和夜间）',
    light: false,
    swatches: { side: '#141c27', bg: '#101620', card: '#1a2332', accent: '#38bdf8' },
  },
] as const;

export const BADGE_STYLES: ReadonlyArray<{ key: BadgeStyle; name: string; desc: string }> = [
  { key: 'soft', name: '低饱和微彩', desc: '保留专属色相、淡底柔和不刺眼（默认）' },
  { key: 'mono', name: '极简单色', desc: '统一中性微灰等宽标，极致安静' },
  { key: 'vivid', name: '经典醒目', desc: '实心高对比彩色底白字' },
];

export const isPaletteKey = (v: string): v is PaletteKey =>
  PALETTES.some((p: PaletteMeta) => p.key === v);

export const isBadgeStyle = (v: string): v is BadgeStyle =>
  BADGE_STYLES.some((b) => b.key === v);

export const paletteMeta = (key: PaletteKey): PaletteMeta =>
  PALETTES.find((p: PaletteMeta) => p.key === key) ?? PALETTES[0];
