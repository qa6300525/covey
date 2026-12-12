/* 回答上面那一行“回你哪句”（docs/ui.md U30 一节的承接锚点）：大厅里几路人的话交错着排，管家、负责人的回答跟你那句话中间
 * 常隔着别人的几条，看不出它回的是哪句。这里按归属把每一轮回答和它回的那句对上：
 *   - 大厅、专项的负责人对话：按话题（topic_key）对，管家的回答只认你发给管家的话，负责人的只认发给它的，不串人；
 *   - 话题页：话题里只有一路，按先后对上一句。
 * 回答就画在那句话正下面时不写（一眼就看得出）；同一句已经回过、后面又来一轮（到点回来看、后台命令跑完、检查并继续）
 * 写“同步进展 · 几点”；你没说过话的（管家派来的话题第一轮）、刚才是别人对它说的（群里同事、管家派活）不写。纯函数，单测在 scripts/room.test.mjs。 */
import type { TurnView } from '@shared/api.interface';
import { shownText } from './topicText';

/** 一轮回答上面那一行：回的是你几点说的哪句，或者是没人问、自己接着做的一轮 */
export type ReplyRef = { kind: 'reply'; at: number | null; text: string } | { kind: 'sync'; at: number | null };

/** 摘几个字：原话前 max 个字，去掉引用、代码块、图、链接的网址和 Markdown 记号，长了带省略号 */
export function replyExcerpt(body: string, max = 24): string {
  const text: string = body
    .replace(/```[\s\S]*?(```|$)/gu, ' ')
    .split('\n')
    .filter((line: string) => !/^\s*>/u.test(line))
    .join(' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/gu, ' ')
    .replace(/\[([^\]]*)\]\([^)]*\)/gu, '$1')
    .replace(/[*_`#|~]+/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
  const chars: string[] = Array.from(text);
  return chars.length > max ? `${chars.slice(0, max).join('')}…` : text;
}

/** 是你自己说的那句（不是负责人、管家转来的，也不是群里同事说的） */
const ownWords = (t: TurnView): boolean => t.role === 'owner' && !t.merged && (!t.by || t.by === 'owner');

/** 每一轮回答（按 key）上面写什么；groups 是对话的分组（你说的几句 + 回答），按先后排；keyOf 给出这一行归谁（大厅按话题，话题页给同一个值） */
export function replyRefs(groups: readonly { owner: readonly TurnView[]; agent: TurnView | null }[], keyOf: (t: TurnView) => string): Map<string, ReplyRef> {
  const out = new Map<string, ReplyRef>();
  // 每一路最近的一句你说的话，和它是不是已经有回答了
  const last = new Map<string, { said: TurnView; answered: boolean }>();
  for (const g of groups) {
    for (const o of g.owner) if (ownWords(o)) last.set(keyOf(o), { said: o, answered: false });
    const a: TurnView | null = g.agent;
    if (!a || a.role === 'owner' || a.role === 'event') continue;
    // 刚才只有别人对它说了话（群里同事、管家派活），你没说：这一轮回的是那句，不写
    const toIt: TurnView[] = g.owner.filter((o: TurnView) => !o.merged && keyOf(o) === keyOf(a));
    if (toIt.length && !toIt.some(ownWords)) continue;
    const p = last.get(keyOf(a));
    if (!p) continue;
    if (p.answered) {
      out.set(a.key, { kind: 'sync', at: a.started_at ?? a.ended_at });
      continue;
    }
    p.answered = true;
    // 那句话就在这一轮正上面（同一组的最后一句）：不写
    if (g.owner[g.owner.length - 1] === p.said) continue;
    out.set(a.key, { kind: 'reply', at: p.said.started_at, text: replyExcerpt(shownText(p.said)) || replyExcerpt(p.said.quote?.text ?? '') });
  }
  return out;
}
