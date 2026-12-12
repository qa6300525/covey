/* 专项目标检查表与简报共用的纯函数：满足判定、等用户判定、条目编号排序、话题实时进度、截断与引用拼接。 */
import type { ChecklistItem, SnapshotTopic } from '@shared/api.interface';
import { STATES } from './look.gen';
import { isRunningTone, toneOf } from './lib';

/** 满足了：done 或 dropped（收尾门禁放行的两种） */
export const isMet = (state: string | undefined): boolean => state === 'done' || state === 'dropped';

/** 缺口里说下一步在用户手上（没写 waiting_on 时按文字推断）：和 Covey core/project_checklist.py 的 OWNER_GAP 保持一致 */
export const OWNER_GAP = /(只差|等|要|需要)(?:用户|主人)/u;

/** 一条的下一步在用户手上吗：负责人写过 waiting_on 就照它（'owner' 是，空串不是）；没写过退回按缺口文字推断 */
export const ownerWaits = (item: Pick<ChecklistItem, 'waiting_on' | 'gap'>): boolean =>
  item.waiting_on === undefined ? OWNER_GAP.test(item.gap) : item.waiting_on === 'owner';

/** 等你从什么时候算起：优先用 waiting_since，缺失时退回条目最后改动时刻 */
export const ownerSince = (item: Pick<ChecklistItem, 'waiting_since' | 'at'>): number => item.waiting_since || item.at || 0;

/** 等你的条目该带用户去哪个话题：条目挂的话题在快照里只认出一个时就是它；认不出或不止一个时返回 undefined */
export function ownerTopic(item: Pick<ChecklistItem, 'topic' | 'topics'>, topics: readonly SnapshotTopic[]): SnapshotTopic | undefined {
  const found = new Map<string, SnapshotTopic>();
  for (const ref of [item.topic, ...(item.topics ?? [])]) {
    const r: string = (ref ?? '').trim();
    if (!r) continue;
    const m: RegExpExecArray | null = /^[Tt]?(\d{1,6})$/u.exec(r);
    const t: SnapshotTopic | undefined = topics.find((x: SnapshotTopic) => x.kind === 'topic' && (x.key === r || (!!m && x.number === Number(m[1]))));
    if (t) found.set(t.key, t);
  }
  return found.size === 1 ? [...found.values()][0] : undefined;
}

const idNum = (id: string): number => Number(id.slice(1)) || 0;
export const byId = (a: string, b: string): number => idNum(a) - idNum(b);

/** 交付话题此刻：在不在跑（排队、等你也算没结束）、状态词、那一步、第几步 */
interface TopicNow {
  live: boolean;
  word: string;
  phase: string;
  done: number;
  total: number;
}
export function topicNow(t: SnapshotTopic | undefined): TopicNow {
  if (!t) return { live: false, word: '', phase: '', done: 0, total: 0 };
  const tone = toneOf(t);
  const live: boolean = isRunningTone(tone) || tone === 'queued' || tone === 'waiting';
  // running 只在真的在做时才读：推送里没在跑的话题也可能带着上一轮留下的 running
  const run = t.running && isRunningTone(tone) ? t.running : null;
  const phase: string = (run?.plan_doing || t.progress?.phase || run?.step_label || '').trim();
  const total: number = run?.plan_total || t.progress?.plan_total || 0;
  const done: number = run?.plan_total ? run.plan_done : (t.progress?.plan_done ?? 0);
  return { live, word: STATES[tone].word, phase, done: Math.min(done, total), total };
}

export const cut = (s: string, n: number): string => {
  const chars: string[] = Array.from(s.trim());
  return chars.length <= n ? chars.join('') : `${chars.slice(0, n).join('')}…`;
};

/** 专项里等你的一条的引用：关于 c20「标准前 40 字」· 等你 · 缺口前 60 字 */
export const ownerQuote = (item: Pick<ChecklistItem, 'id' | 'criterion' | 'gap'>): string => {
  const gap: string = item.gap ? ` · ${cut(item.gap, 60)}` : '';
  return `关于 ${item.id}「${cut(item.criterion, 40)}」· 等你${gap}`;
};

/** 引用放在前面，原来的草稿接在下一行 */
export const withQuote = (quote: string, draft: string): string => (draft.trim() ? `${quote}\n${draft}` : `${quote}\n`);
