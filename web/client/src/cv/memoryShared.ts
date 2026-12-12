/** 记忆画布（memoryCanvas.ts）和记忆中心（memoryCenter.ts）共用的小工具（T1171 合并：两边原来各有一份逐字相同的）。 */
import type { MemoryEntry, MemoryScope } from '@shared/api.interface';

export interface Place {
  scope: MemoryScope;
  project_key?: string;
  topic_key?: string;
}

/** 日期写成 11-28（上海时区） */
export const mmdd = (sec: number): string =>
  new Date(sec * 1000).toLocaleDateString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' }).replace(/\//gu, '-');

/** 这一条记下的时刻（秒）：出处里带的，没有是 0 */
export const atOf = (e: Pick<MemoryEntry, 'origin'>): number => (typeof e.origin?.at === 'number' ? e.origin.at : 0);

/** 画布里一节按记下的先后排（文档读起来从上往下，新写的接在后面） */
export const byOld = (a: MemoryEntry, b: MemoryEntry): number => atOf(a) - atOf(b) || a.code.localeCompare(b.code);

/** 记忆中心按新的在前排 */
export const byNew = (a: MemoryEntry, b: MemoryEntry): number => atOf(b) - atOf(a) || a.code.localeCompare(b.code);
