/* 大厅和专项页的负责人对话里，管家、负责人的长回答先收起一部分（docs/ui.md 13 节 U30）：
 * 1200 字以内（含自醒主动汇报）全量直接展示；超过 1200 字留“结论 + 第一节的要点”，
 * 大约 320–400 字，按整段留：不在列表、小标题中间断开，最后一块不是光秃秃的小标题。开头连着几行“→ T12 开工：…”是派活去向，整块留着。
 * 纯函数，不碰页面；单测 scripts/answer-brief.test.mjs（npm run test:brief-answer）。 */

/** 全文超过这么多字才收（中文按字数，普通回答与自醒汇报统一 1200 字） */
export const BRIEF_MIN = 1200;
/** 收起时大约留这么多字：够了就停在段落边界上 */
const HEAD_AIM = 320;
/** 为了把一个列表、一节留完整，最多放宽到这么多字；再长就停在它前面 */
const HEAD_CAP = 480;
/** 第一段短于这么多字时再带下一段（“结论：”“先说结论”这类只起个头的） */
const HEAD_SHORT = 16;
/** 收起后留下的超过全文这个比例就不收：收了也省不了多少 */
const KEEP_MAX = 0.7;

/** 收起时显示的开头（Markdown 原文）、全文字数和收起的字数 */
interface AnswerBrief {
  head: string;
  total: number;
  rest: number;
}

/** 更新代码围栏状态：空串表示在围栏外，非空为开启围栏标记（支持 ``` 与 ~~~，忽略含反引号的同行代码） */
function nextFence(fence: string, line: string): string {
  const trimmed: string = line.trim();
  if (!fence) {
    const backtick: RegExpExecArray | null = /^(`{3,})[^`]*$/u.exec(trimmed);
    if (backtick) return backtick[1];
    const tilde: RegExpExecArray | null = /^(~{3,}).*$/u.exec(trimmed);
    return tilde ? tilde[1] : '';
  }
  const ch: string = fence[0];
  return trimmed.length >= fence.length && trimmed.split('').every((c: string) => c === ch) ? '' : fence;
}

function hasBalancedFences(text: string): boolean {
  let fence = '';
  for (const line of text.split('\n')) fence = nextFence(fence, line);
  return !fence;
}

/** 按空行切段，代码块里的空行不算 */
export function blocksOf(text: string): string[] {
  const out: string[] = [];
  let cur: string[] = [];
  let fence = '';
  for (const line of text.split('\n')) {
    fence = nextFence(fence, line);
    if (!fence && !line.trim()) {
      if (cur.length) out.push(cur.join('\n'));
      cur = [];
      continue;
    }
    cur.push(line);
  }
  if (cur.length) out.push(cur.join('\n'));
  return out;
}

const isHeading = (block: string): boolean => /^#{1,6}\s/.test(block.trim()) && !block.trim().includes('\n');
const isOpener = (block: string): boolean => /[：:]\s*$/.test(block.trim());
const isRoute = (block: string): boolean => block.split('\n').every((line: string) => /^\s*(→|->)\s*\S/.test(line));
/** 列表的一块（“- ”“1. ”开头）：松散列表的几项之间有空行，切出来是几块，要一起留或一起不留 */
const isList = (block: string): boolean => /^\s*([-*+]|\d+[.)])\s/u.test(block);

interface BriefPart {
  text: string;
  join: '\n\n' | '\n';
  tightList?: boolean;
}

/** 将无空行紧排的「开场 + 列表」或单块多行文本拆成可折叠子块，保留原换行连接符；遇到代码围栏不拆开内部行 */
function expandTightBlocks(blocks: string[]): BriefPart[] {
  const out: BriefPart[] = [];
  for (const block of blocks) {
    const firstLine: string = block.trim().split('\n', 1)[0] ?? '';
    if (nextFence('', firstLine) || isRoute(block) || !block.includes('\n')) {
      out.push({ text: block, join: '\n\n' });
      continue;
    }
    const lines: string[] = block.split('\n');
    let scanFence = '';
    let hasOuterList = false;
    for (const line of lines) {
      const wasIn: boolean = Boolean(scanFence);
      scanFence = nextFence(scanFence, line);
      if (!wasIn && !scanFence && isList(line)) {
        hasOuterList = true;
        break;
      }
    }
    if (hasOuterList) {
      const sub: BriefPart[] = [];
      let prose: string[] = [];
      let item: string[] = [];
      let fence = '';
      const flushProse = (): void => {
        if (!prose.length) return;
        sub.push({ text: prose.join('\n'), join: sub.length ? '\n' : '\n\n' });
        prose = [];
      };
      const flushItem = (): void => {
        if (!item.length) return;
        sub.push({ text: item.join('\n'), join: sub.length ? '\n' : '\n\n', tightList: true });
        item = [];
      };
      for (const line of lines) {
        const wasIn: boolean = Boolean(fence);
        fence = nextFence(fence, line);
        const insideFence: boolean = wasIn || Boolean(fence);
        if (!insideFence && isList(line)) {
          flushProse();
          flushItem();
          item.push(line);
        } else if (item.length) {
          item.push(line);
        } else {
          prose.push(line);
        }
      }
      flushProse();
      flushItem();
      out.push(...sub);
      continue;
    }
    if (blocks.length === 1 && lines.length >= 2) {
      let fence = '';
      let fenced: string[] = [];
      let emitted = 0;
      const pushUnit = (unit: string): void => {
        out.push({ text: unit, join: emitted === 0 ? '\n\n' : '\n' });
        emitted += 1;
      };
      for (const line of lines) {
        if (!fence) {
          const opened: string = nextFence('', line);
          if (opened) {
            fence = opened;
            fenced = [line];
          } else {
            pushUnit(line);
          }
        } else {
          fenced.push(line);
          fence = nextFence(fence, line);
          if (!fence) {
            pushUnit(fenced.join('\n'));
            fenced = [];
          }
        }
      }
      if (fenced.length) pushUnit(fenced.join('\n'));
      continue;
    }
    out.push({ text: block, join: '\n\n' });
  }
  return out;
}

function joinParts(parts: readonly BriefPart[]): string {
  let out = '';
  for (let i = 0; i < parts.length; i += 1) {
    out += i === 0 ? parts[i].text : `${parts[i].join}${parts[i].text}`;
  }
  return out;
}

/** 回答 ``body`` 收起时给的开头；不用收（不超过 1200 字、只有一段、开头是代码、收了省不了多少）时为 null */
export function answerBrief(body: string | null | undefined): AnswerBrief | null {
  const text: string = (body ?? '').trim();
  if (text.length <= BRIEF_MIN) return null;
  const blocks: string[] = blocksOf(text);
  const parts: BriefPart[] = expandTightBlocks(blocks);
  if (parts.length < 2 || Boolean(nextFence('', parts[0].text.trim().split('\n', 1)[0] ?? ''))) return null;
  const head: BriefPart[] = [parts[0]];
  let i = 0;
  if (!isRoute(parts[0].text)) {
    // 标题、空开场、太短：带上下一段（最多再带两段，标题后面紧跟空开场也带过去）
    while (i < 2 && i + 1 < parts.length && (isHeading(parts[i].text) || isOpener(parts[i].text) || parts[i].text.trim().length < HEAD_SHORT)) {
      i += 1;
      head.push(parts[i]);
    }
  }
  const size = (): number => joinParts(head).length;
  // 结论之后接着带第一节的要点，到大约 HEAD_AIM 字停在段落或完整列表项边界；下一节的小标题来了就停
  while (i + 1 < parts.length && size() < HEAD_AIM) {
    const next: BriefPart = parts[i + 1];
    if (isHeading(next.text) && head.some((b: BriefPart) => !isHeading(b.text) && !isRoute(b.text)) && head.length > 1) break;
    if (size() + next.text.length + next.join.length > HEAD_CAP) break;
    i += 1;
    head.push(next);
  }
  // 停在一个列表中间：放得下整个带上；若前面已有独立正文结论段且放不下，把列表整个退回，否则保留已装下的完整列表项
  if (isList(head[head.length - 1].text) && i + 1 < parts.length && isList(parts[i + 1].text)) {
    let j: number = i;
    let extra = 0;
    while (j + 1 < parts.length && isList(parts[j + 1].text)) {
      extra += parts[j + 1].text.length + parts[j + 1].join.length;
      j += 1;
    }
    const hasLeadProse: boolean = head.some((b: BriefPart) => !isList(b.text) && !isHeading(b.text) && !isOpener(b.text) && !isRoute(b.text));
    if (size() + extra <= HEAD_CAP) {
      head.push(...parts.slice(i + 1, j + 1));
    } else if (hasLeadProse) {
      while (head.length > 1 && isList(head[head.length - 1].text)) head.pop();
    }
  }
  // 兜底检查：确保露出部分代码围栏成对且不以光秃秃的小标题收尾
  while (head.length > 0 && !hasBalancedFences(joinParts(head))) head.pop();
  while (head.length > 1 && isHeading(head[head.length - 1].text)) head.pop();
  if (!head.length) return null;
  const shown: string = joinParts(head);
  if (!hasBalancedFences(shown) || shown.length > text.length * KEEP_MAX || head.length >= parts.length) return null;
  return { head: shown, total: text.length, rest: text.length - shown.length };
}

/** 按钮上的“约 N 字”：百字以内照写，千字以内取整十，再长取整百 */
export function aboutChars(n: number): number {
  if (n < 100) return n;
  return n < 1000 ? Math.round(n / 10) * 10 : Math.round(n / 100) * 100;
}

/** 连着的几行“→ T12 开工：…”各占一行：Markdown 把单个换行当空格，几行去向会挤成一行（T1086）；只在去向行前补硬换行，别的不动 */
export function routeBreaks(body: string): string {
  return body.replace(/\n(?=[ \t]*(→|->)[ \t]*\S)/g, (m: string, _a: string, at: number) => (at > 0 && body[at - 1] !== '\n' ? '  \n' : m));
}
