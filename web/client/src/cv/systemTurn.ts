/**
 * Covey 自己起的那一轮在“你说的”那一行（数据约定 v78）：周期任务、到点回来看和长命令的叫醒、叫醒负责人、话题转给管家。
 * 它们在记录里是一条用户行，但不是你说的话：对话里画成一行灰字（谁、为什么起了这一轮），不画成你的气泡。
 * 新数据看 Covey 带来的 source；没有 source 的旧行（只推最近 100 轮，更早的不会再推）按正文开头兜底。
 */
import type { TurnAutoWake, TurnSource, TurnView } from '@shared/api.interface';
import { inferLegacyAutoWake } from './autoWake';

/** 这一行是 Covey 写的、不是你说的：周期任务、两种叫醒、话题转给管家 */
const SYSTEM_SOURCES: ReadonlySet<TurnSource> = new Set<TurnSource>(['schedule', 'bridge_wake', 'wake', 'handover']);

/** 没有 source 的旧行：叫醒的固定开头、周期任务的提醒、话题转给管家的第一行 */
const LEGACY_HEAD = /^(?:\[Bridge (?:叫醒|唤醒)\]|[⏰⚡]\s*周期任务)/u;
const LEGACY_HANDOVER = /^↪\s*\S.*转给管家/u;

/** 画成一行时去掉的开头：叫醒标记、箭头和闹钟这类符号（转交回执按 ↪ 开头认，这一行不能被认成回执） */
const LINE_HEAD = /^(?:\[Bridge (?:叫醒|唤醒)\]\s*|[↪⏰⚡]\s*)/u;
const REVISIT_HEAD = '到了上一轮约定的回看时间，要看的是：';
const LINE_CHARS = 80;

/** 你说的那一行其实是 Covey 起的这一轮 */
export function isSystemOwner(t: Pick<TurnView, 'role' | 'source' | 'body' | 'display'>): boolean {
  if (t.role !== 'owner') return false;
  if (t.source) return SYSTEM_SOURCES.has(t.source);
  const first: string = (t.body ?? '').trimStart().split('\n', 1)[0] ?? '';
  return LEGACY_HEAD.test(first) || LEGACY_HANDOVER.test(first);
}

/** 这一行画成什么字：Covey 给的一行（display），没有就取正文第一行；到点回来看写“到点回来看：要看什么”，太长截断补省略号 */
export function systemLine(t: Pick<TurnView, 'body' | 'display'>): string {
  const raw: string = (t.display || t.body || '').trim();
  let first: string = (raw.split('\n').find((line: string) => line.trim()) ?? '').trim().replace(LINE_HEAD, '');
  if (first.startsWith(REVISIT_HEAD)) first = `到点回来看：${first.slice(REVISIT_HEAD.length).trim()}`;
  return first.length > LINE_CHARS ? `${first.slice(0, LINE_CHARS - 1)}…` : first;
}

/** 画对话时把它当一行事件：role 换成 event、正文换成那一行字；截断前保留或提取结构化 auto_wake 供展开原触发详情 */
export function asSystemEvent<T extends TurnView>(t: T): T {
  const wake: TurnAutoWake | null = t.auto_wake ?? inferLegacyAutoWake(t);
  return wake
    ? { ...t, role: 'event', body: systemLine(t), auto_wake: wake }
    : { ...t, role: 'event', body: systemLine(t) };
}
