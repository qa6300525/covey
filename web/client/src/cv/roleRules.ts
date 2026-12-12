// 工作空间页「角色规则」一块和页首「这一轮会带什么」（v57，home_files.roles；样张 C）的纯函数：字数怎么数、改了追加对一轮多带多少字、
// 每层的标记、历史一行怎么写。不碰 DOM、只引类型：测试直接导入（scripts/workspace.test.mjs）。
import type { RoleRuleBlock, RoleRules, RuleLayer, RuleLayerKind, RuleRole, RuleTurn } from '@shared/api.interface';

export const ROLE_WORDS: Record<RuleRole, string> = { butler: '管家', lead: '负责人' };
/** 这一角色的规则每一轮给谁带上：保存前的提示里说 */
export const ROLE_REACH: Record<RuleRole, string> = { butler: '管家每一轮都带上', lead: '每个专项的负责人每一轮都带上' };

/** 字数和 Covey 一样按码点数、去掉首尾空白（core/role_rules.py：len(text.strip())） */
export const charsOf = (text: string): number => Array.from(text.trim()).length;
/** 14,147 */
export const num = (n: number): string => Math.round(n).toLocaleString('en-US');

/** 追加正文 n 字时一轮实际多带多少字：标题行 + 正文；没有追加是 0（和 Covey 的 added.said 一个算法） */
export const saidOf = (b: RoleRuleBlock, n: number): number => (n > 0 ? b.added.head + n : 0);

const turnOf = (rules: RoleRules | null | undefined, role: RuleRole | 'topic'): RuleTurn | undefined =>
  rules?.turns.find((t: RuleTurn) => t.role === role);

export interface Impact {
  /** 草稿正文多少字、上限、超了多少 */
  chars: number; limit: number; over: number;
  /** 比现在多带（负数是少带）多少字；改后这一轮约多少字 */
  delta: number; after: number;
  /** 提示的一句；bad 是超了上限（保存不了） */
  words: string; bad: boolean;
}
/** 保存前的提示：改成 draft 以后这一角色每一轮多带（少带）多少字、占这一轮的几成、给谁带 */
export function impact(rules: RoleRules, role: RuleRole, draft: string): Impact {
  const b: RoleRuleBlock = rules[role];
  const chars: number = charsOf(draft);
  const over: number = Math.max(0, chars - rules.limit);
  const delta: number = saidOf(b, chars) - b.added.said;
  const total: number = turnOf(rules, role)?.total ?? 0;
  const after: number = total + delta;
  if (over) return { chars, limit: rules.limit, over, delta, after, words: `超出 ${num(over)} 字，最多 ${num(rules.limit)} 字，保存不了`, bad: true };
  const pct: string = total > 0 && delta !== 0 ? `（${delta > 0 ? '+' : '−'}${Math.max(1, Math.round((Math.abs(delta) / total) * 100))}%）` : '';
  const change: string = delta > 0 ? `多 ${num(delta)} 字${pct}` : delta < 0 ? `少 ${num(-delta)} 字${pct}` : '字数不变';
  const words: string = chars === 0
    ? `保存后清空追加，${ROLE_WORDS[role]}回到默认规则，${change}`
    : `保存后${ROLE_REACH[role]}，${change}，这一轮约 ${num(after)} 字`;
  return { chars, limit: rules.limit, over, delta, after, words, bad: false };
}

/** 每层的标记：谁定的、能不能在这里改 */
export const LAYER_MARKS: Record<RuleLayerKind, { label: string; tone: string }> = {
  covey: { label: '只读', tone: 'tone-queued' },
  home: { label: '主目录', tone: 'tone-idle' },
  role: { label: '只读', tone: 'tone-queued' },
  mine: { label: '你加的', tone: 'tone-done' },
  memory: { label: '记忆', tone: 'tone-idle' },
};
/** 一层的字数：读不到写“读不到”，0 写“—” */
export const layerChars = (l: RuleLayer): string => (l.chars === null ? '读不到' : l.chars === 0 ? '—' : `${num(l.chars)} 字`);
/** 页首一行里一种角色：管家 约 14,147 字 */
export const turnWord = (t: RuleTurn): string => `${t.label} 约 ${num(t.total)} 字`;

/** 历史一行：11-30 02:14 存的 · 286 字 */
export function keptLine(row: { at: number; chars: number }): string {
  const d = new Date(row.at * 1000);
  const p = (n: number): string => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())} 改之前的 · ${num(row.chars)} 字`;
}

/** 编辑器的状态：没在改（框里是磁盘上的）、改了没存、别处改过（打开时的 sha 和现在的不一样） */
export type EditState = 'clean' | 'dirty' | 'conflict';
export function editState(b: RoleRuleBlock, draft: string | null, base: string): EditState {
  if (draft === null || draft.trim() === b.added.text) return 'clean';
  return base === b.added.sha ? 'dirty' : 'conflict';
}
