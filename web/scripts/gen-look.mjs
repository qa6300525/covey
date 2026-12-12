#!/usr/bin/env node
/**
 * 网页的词、颜色和设计令牌：从 look.json 生成 look.gen.ts、look.gen.css 和 tokens.css，不手抄。
 *
 * look.json 来自 covey 仓库（状态词表在 core/look.py，色板和刻度在 core/tokens.py）：
 *       python3 -B scripts/export_look.py --out <本工程>/client/src/cv/look.json
 * 然后：node scripts/gen-look.mjs          重新生成
 *       node scripts/gen-look.mjs --check  只核对生成结果和 look.json 一致（不一致退出 1）
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const look = JSON.parse(readFileSync(join(dir, 'look.json'), 'utf8'));
const HEAD = '由 scripts/gen-look.mjs 从 look.json（covey scripts/export_look.py）生成，不要手改';

const keys = Object.keys(look.states);

const ts = `/* ${HEAD} */
/** 状态词表的 key（core/look.py STATES，网页数据约定 v5 topic.tone） */
export type ToneKey = ${keys.map((k) => `'${k}'`).join(' | ')};
/** act 要你处理，tell 告诉你一声，back 背景 */
export type ToneGroup = 'act' | 'tell' | 'back';
export interface StateLook {
  word: string;
  heading: string;
  group: ToneGroup;
  web: string;
}
export const STATES: Record<ToneKey, StateLook> = {
${keys.map((k) => {
  const s = look.states[k];
  return `  ${k}: { word: ${JSON.stringify(s.word)}, heading: ${JSON.stringify(s.heading)}, group: '${s.group}', web: '${s.web}' },`;
}).join('\n')}
};
export const TONE_KEYS: readonly ToneKey[] = [${keys.map((k) => `'${k}'`).join(', ')}];
/** 最急的那件在前：结论带先说它 */
export const PRESSING: readonly ToneKey[] = [${look.pressing.map((k) => `'${k}'`).join(', ')}];
export const BRAND: string = '${look.brand.web}';
/** 话题的身份色（core/look.py TOPIC_COLORS）：T 号头像的底色，深浅模式同一个，上面是白字；只分清是哪个话题，不说状态 */
export const TOPIC_COLORS: readonly string[] = [${look.topics.colors.map((c) => `'${c}'`).join(', ')}];
/** 号码 × TOPIC_STEP 模颜色数取色：相邻的号码颜色一定不同（core/look.py topic_color） */
export const TOPIC_STEP: number = ${look.topics.step};
/** 选项的“推荐”标（core/look.py RECOMMENDED_MARK）：“（推荐）”“(Recommended)”，大小写不论；“不推荐……”不算。不带 g，test 不留状态 */
export const RECOMMENDED_MARK: RegExp = new RegExp(${JSON.stringify(look.recommended.source)}, '${look.recommended.ignore_case ? 'i' : ''}u');
/** 话题的身份色是 TOPIC_COLORS 的第几个（core/look.py topic_color）：号码 × TOPIC_STEP 模颜色数，相邻号码一定不同、连着 12 个不重样；
 *  轻彩 T 号（tokens.css 的 --ui-tid-<i>-bg / -fg）也按它取。没有号码（null、0）是 -1 */
export function topicIndex(number: number | null | undefined): number {
  if (typeof number !== 'number' || !Number.isFinite(number) || number < 1) return -1;
  return (Math.trunc(number) * TOPIC_STEP) % TOPIC_COLORS.length;
}
/** 话题头像（T 号）的底色，同 core/look.py topic_color；没有号码（null、0）是 null */
export function topicColor(number: number | null | undefined): string | null {
  const i = topicIndex(number);
  return i < 0 ? null : TOPIC_COLORS[i] ?? null;
}
`;

// 状态类到 --c 的对应。颜色本身在 tokens.css（core/tokens.py）：:root 上不再另给一套夜航值，弹层都挂在 .cv 里读 .cv 的令牌
const css = `/* ${HEAD} */
${[...keys, 'project'].map((k) => `.tone-${k},.cv .dot.tone-${k}{--c:var(--st-${k})}`).join('\n')}
`;

/** tokens.css：core/tokens.py sheet() 原样打印，层 → 块（选择器、上面一行注释）→ 组（上面一行注释、令牌） */
const TOKENS_HEAD = `/* ${HEAD}。改颜色、刻度改 core/tokens.py 再导出。
 * 全站设计令牌：尺寸刻度、暖石纸感浅/深色板（现有页面读）、方案 A v2 色板与轻彩 T 号（components/ui 读）、状态色、层级与安全区。
 * 写在 @layer theme，处于旧样式表（legacy）和新写各层之下，便于各层局部读取与覆写。
 * 键盘打开态（html[data-kb="1"] / .cv.kb-open）在 @layer state 中将 --sa-b 归零，避免键盘上方留出 Home 条空带。 */`;
function tokensCss(blocks) {
  const layers = [];
  for (const b of blocks) {
    if (!layers.length || layers[layers.length - 1].name !== b.layer) layers.push({ name: b.layer, blocks: [] });
    layers[layers.length - 1].blocks.push(b);
  }
  const block = (b) => {
    const head = b.note ? [`  /* ${b.note} */`] : [];
    const groups = b.groups.map((g) => [...(g.note ? [`    /* ${g.note} */`] : []), ...Object.entries(g.values).map(([k, v]) => `    ${k}: ${v};`)].join('\n'));
    return [...head, `  ${b.selector.split(', ').join(',\n  ')} {`, groups.join('\n\n'), '  }'].join('\n');
  };
  return `${TOKENS_HEAD}\n${layers.map((l) => `@layer ${l.name} {\n${l.blocks.map(block).join('\n\n')}\n}`).join('\n\n')}\n`;
}

const outs = [['look.gen.ts', ts], ['look.gen.css', css], ['tokens.css', tokensCss(look.tokens)]];
if (process.argv.includes('--check')) {
  const bad = outs.filter(([name, text]) => {
    try {
      return readFileSync(join(dir, name), 'utf8') !== text;
    } catch {
      return true;
    }
  });
  if (bad.length) {
    console.error(`和 look.json 不一致：${bad.map(([n]) => n).join('、')}；改 core/tokens.py 或 core/look.py 以后先 python3 -B scripts/export_look.py --out web/client/src/cv/look.json，再跑 node scripts/gen-look.mjs`);
    process.exit(1);
  }
  console.log('look.gen.*、tokens.css 和 look.json 一致');
} else {
  for (const [name, text] of outs) writeFileSync(join(dir, name), text);
  console.log(`写了 ${outs.map(([n]) => n).join('、')}`);
}
