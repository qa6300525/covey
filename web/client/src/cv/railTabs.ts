/* 话题页右栏的分段页签和页头主按钮（U33，用户在三版样张里选的 B）：右栏宽度不变，顶上分「进度 / 交付物 / 改动」；
 * 页头右上角只在球在你手上时放一个主按钮（等你 → 去回答，停住了 → 检查并继续），别的时候不放。
 * 只用网页已有的数据：每一轮的产物（v32 artifacts）和交付（v34 delivery），不新增数据约定。纯函数，单测 npm run test:railtabs */
import type { ArtifactItem, TurnView } from '@shared/api.interface';
import { deliveryBits } from './deliveryWords';

export type RailTab = 'progress' | 'files' | 'changes';
export const RAIL_TABS: readonly { key: RailTab; label: string }[] = [
  { key: 'progress', label: '进度' },
  { key: 'files', label: '交付物' },
  { key: 'changes', label: '改动' },
];
/** 选了哪个页签记在这台浏览器上（所有话题一起） */
export const RAIL_TAB_KEY = 'covey.railTab';
export const readTab = (raw: string | null | undefined): RailTab =>
  raw === 'files' || raw === 'changes' ? raw : 'progress';

/** 回答的那一轮（不是你说的、不是事件行；和 topicText.lastAgent 同一个认法里最基本的两条） */
const answered = (t: TurnView): boolean => t.role !== 'owner' && t.role !== 'event';

export interface FileVersion {
  /** 第几轮（按回答的先后从 1 数） */
  round: number;
  at: number | null;
  /** 这一轮的任务号（供页内按需拉取产物） */
  job_id?: string | null;
  /** 产物编号（24 位十六进制；旧轮次无 key 时按文件名尝试） */
  key?: string;
  size?: number;
  link?: string;
  uploading?: boolean;
  error?: string;
}
export interface Deliverable {
  name: string;
  /** 新的在前 */
  versions: FileVersion[];
}

/** 交付物：各轮登记的产物按文件名归在一起，同名的每一轮算一版；最近动过的文件在前，每个文件新的版本在前 */
export function deliverables(turns: readonly TurnView[]): Deliverable[] {
  const files = new Map<string, Deliverable>();
  const last = new Map<string, number>();
  let round = 0;
  turns.forEach((t: TurnView, i: number) => {
    if (!answered(t)) return;
    round += 1;
    for (const a of t.artifacts ?? ([] as ArtifactItem[])) {
      if (!a?.name) continue;
      const f: Deliverable = files.get(a.name) ?? { name: a.name, versions: [] };
      f.versions.unshift({
        round,
        at: t.ended_at ?? t.started_at,
        ...(t.job_id ? { job_id: t.job_id } : {}),
        ...(a.key ? { key: a.key } : {}),
        ...(a.size !== undefined ? { size: a.size } : {}),
        link: a.link,
        uploading: a.uploading,
        error: a.error,
      });
      files.set(a.name, f);
      last.set(a.name, i);
    }
  });
  return [...files.values()].sort((x: Deliverable, y: Deliverable) => (last.get(y.name) ?? 0) - (last.get(x.name) ?? 0));
}

export interface ChangeRow {
  round: number;
  at: number | null;
  /** 提交 a1b2c3d、已部署：…、已自检（和回答下面的“改动”一行同一套字） */
  bits: string[];
}

/** 改动：写了交付（提交、部署、自检）的那几轮，新的在前 */
export function changes(turns: readonly TurnView[]): ChangeRow[] {
  const rows: ChangeRow[] = [];
  let round = 0;
  for (const t of turns) {
    if (!answered(t)) continue;
    round += 1;
    const bits: string[] = deliveryBits(t.delivery);
    if (bits.length) rows.unshift({ round, at: t.ended_at ?? t.started_at, bits });
  }
  return rows;
}

/** 页签上的数：交付物几个文件、改动几轮；0 不写 */
export const tabCount = (tab: RailTab, files: number, changed: number): string =>
  tab === 'files' && files ? String(files) : tab === 'changes' && changed ? String(changed) : '';

export interface HeadAction {
  label: string;
  /** 点了滚到哪：问题面板（#a-question）或最新那一轮的恢复按钮（.rc-btns） */
  target: 'question' | 'recover';
}

/** 页头主按钮：只在球在你手上时有；在做、有结果、做完都没有（停止在输入框旁，进话题就记为看过） */
export function headAction(tone: string): HeadAction | null {
  if (tone === 'waiting') return { label: '去回答', target: 'question' };
  if (tone === 'stopped') return { label: '检查并继续', target: 'recover' };
  return null;
}
