/** 将裸露的模型内部代号（含路由前缀、推理后缀与尾部日期戳）统一格式化为人类可读名称，底层配置键值保持不变。 */
import type { LaunchModel, SettingsOption, SettingsRow } from '@shared/api.interface';

const MODEL_PREFIX_RE = /^(跟上次一样|跟上次|系统默认|默认|自动（[^）]*）)([:：]\s*)(.+)$/u;
/** 新话题空项（没固定）里每一段的来源：Covey 写“跟上次：”“系统默认：”，旧 Covey 写“跟上次一样：” */
const FOLLOW_HEAD_RE = /^(跟上次一样|跟上次|系统默认)([:：]\s*)(.*)$/u;
const FOLLOW_HEADS_RE = /(跟上次一样|跟上次|系统默认)[:：]/gu;
/** 新话题空项的整句：不固定（跟上次：Flux · Gemini 4 Neon） */
const UNPINNED_RE = /^不固定（(.*)）$/u;
const CONTEXT_BRACKET_RE = /\[[^\]]*\]$/u;
const REASONING_SUFFIX_RE = /[-_]reasoning(?:[-_](?:none|minimal|low|medium|high|xhigh|max|ultra|ultracode))?$/iu;
const TRAILING_DATE_RE = /(?:[\s_-]+)(20\d{2}-?(?:0[1-9]|1[0-2])-?(?:0[1-9]|[12]\d|3[01])|[2-3]\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))$/u;
const EFFORT_WORD_RE = /^(?:none|minimal|low|medium|high|xhigh|max|ultra|ultracode|default)$/iu;
const HAS_ASCII_LETTER_RE = /[A-Za-z]/u;
const HAS_CJK_RE = /[\u4e00-\u9fff]/u;
const RAW_SLUG_RE = /[-_]/u;
const LOWER_WORD_RE = /(?:^|[\s_-])[a-z]/u;
const GPT_COMPACT_RE = /^gpt(\d)(\d?)$/u;
const ALNUM_CODE_RE = /^[a-z]+\d+$/u;
const SINGLE_DIGIT_RE = /^\d$/u;
const DIGITS_RE = /^\d+$/u;
const BRANDS: Record<string, string> = {
  deepseek: 'DeepSeek',
  openai: 'OpenAI',
  glm: 'GLM',
  qwen: 'Qwen',
  kimi: 'Kimi',
  minimax: 'MiniMax',
};
const CLAUDE_TIERS: Set<string> = new Set(['opus', 'sonnet', 'haiku']);

/** 先去掉方括号上下文与推理预设后缀，再提取尾部 6 位或 8 位日期戳（供下拉重名消歧使用） */
function trailingDateOf(raw: string): string {
  const stripped: string = raw
    .trim()
    .replace(CONTEXT_BRACKET_RE, '')
    .trim()
    .replace(REASONING_SUFFIX_RE, '')
    .trim();
  const m = TRAILING_DATE_RE.exec(stripped);
  return m ? m[1] : '';
}

/** 将单个模型标识转为人类可读名称；已是可读名或中文说明时原样返回 */
function formatBareModel(raw: string): string {
  const trimmed: string = raw.trim();
  if (!trimmed || !HAS_ASCII_LETTER_RE.test(trimmed) || HAS_CJK_RE.test(trimmed)) return trimmed;

  const hasRoute: boolean = trimmed.includes('/') || trimmed.includes(':');
  const routeTail: string = trimmed.split(/[/:]/u).pop()?.trim() ?? trimmed;
  const noBracket: string = routeTail.replace(CONTEXT_BRACKET_RE, '').trim();
  const hasBracket: boolean = noBracket !== routeTail;
  const noReasoning: string = noBracket.replace(REASONING_SUFFIX_RE, '').trim();
  const hasReasoning: boolean = noReasoning !== noBracket;
  const dateMatch = TRAILING_DATE_RE.exec(noReasoning);
  const core: string = dateMatch ? noReasoning.slice(0, dateMatch.index).trim() : noReasoning;
  const hasDate: boolean = !!dateMatch && core.length > 0;

  if (!core || core.toLowerCase() === 'default') return hasRoute || hasBracket || hasReasoning ? '' : trimmed;

  const looksRawSlug: boolean = hasRoute || hasBracket || hasReasoning || hasDate
    || (RAW_SLUG_RE.test(core) && LOWER_WORD_RE.test(core))
    || /^[a-z][a-z0-9.]*$/u.test(core);
  if (!looksRawSlug) return trimmed;

  // 若主体已是规范空格分隔的可读名且仅尾部附带裸日期（如 "Gemini 4 Neon 261118"），去日期后直接保留原大小写
  if (hasDate && !RAW_SLUG_RE.test(core) && !LOWER_WORD_RE.test(core)) return core;

  const parts: string[] = core.split(/[\s_-]+/u).filter(Boolean).map((w) => w.toLowerCase());
  if (!parts.length) return trimmed;
  if (parts[0] === 'ali' && parts.length > 1) parts.shift();
  if (parts[0] === 'claude' && parts.length > 1 && CLAUDE_TIERS.has(parts[1])) parts.shift();
  while (parts.length > 2 && SINGLE_DIGIT_RE.test(parts[parts.length - 1]) && DIGITS_RE.test(parts[parts.length - 2])) {
    const tail = parts.pop() as string;
    parts[parts.length - 1] = `${parts[parts.length - 1]}.${tail}`;
  }

  const words: string[] = [];
  for (const word of parts) {
    const gpt = GPT_COMPACT_RE.exec(word);
    if (gpt) {
      words.push(`GPT-${gpt[1]}${gpt[2] ? `.${gpt[2]}` : ''}`);
    } else if (words.length > 0 && words[words.length - 1] === 'GPT' && /^\d/u.test(word)) {
      words[words.length - 1] = `${words[words.length - 1]}-${word}`;
    } else if (BRANDS[word]) {
      words.push(BRANDS[word]);
    } else if (word === 'gpt' || ALNUM_CODE_RE.test(word)) {
      words.push(word.toUpperCase());
    } else {
      words.push(word[0].toUpperCase() + word.slice(1));
    }
  }
  return words.join(' ') || trimmed;
}

/** 格式化模型展示名（支持保留「系统默认：」「跟上次一样：」等引导前缀） */
export function formatModelName(raw: string | null | undefined): string {
  const s: string = String(raw ?? '').trim();
  if (!s) return '';
  const pref = MODEL_PREFIX_RE.exec(s);
  if (pref) {
    const formatted: string = formatBareModel(pref[3]);
    return `${pref[1]}${pref[2]}${formatted || pref[3]}`;
  }
  return formatBareModel(s);
}

/** 空项里“A · B · C”的每一段：来源前缀照留，模型代号去路由前缀和日期尾巴，思考预算词和中文原样 */
function formatFollowParts(inner: string): string {
  return inner.split(' · ').map((seg: string) => {
    const m = FOLLOW_HEAD_RE.exec(seg);
    const head: string = m ? `${m[1]}${m[2]}` : '';
    const body: string = m ? m[3] : seg;
    return head + (EFFORT_WORD_RE.test(body.trim()) ? body : formatModelName(body) || body);
  }).join(' · ');
}

/** 是不是新话题行的空项文案（不固定（…），或旧 Covey 的“跟上次一样：…”“系统默认：…”） */
export const isFollowText = (text: string): boolean => UNPINNED_RE.test(text.trim()) || FOLLOW_HEAD_RE.test(text.trim());

/** 新话题行空项的文案，把里面的模型名整理成和固定选项一样的叫法：
 * 不固定（跟上次：Flux · Gemini 4 Neon 261118）→ 不固定（跟上次：Flux · Gemini 4 Neon）；旧 Covey 的“跟上次一样：…”同样整理；别的原样 */
export function formatFollow(text: string): string {
  const s: string = text.trim();
  const m = UNPINNED_RE.exec(s);
  if (m) return `不固定（${formatFollowParts(m[1])}）`;
  return FOLLOW_HEAD_RE.test(s) ? formatFollowParts(s) : text;
}

/** 按钮上那一段：拆掉“不固定（）”只留里面（跟上次：Flux · Gemini 4 Neon），别的原样 */
export const followBrief = (text: string): string => UNPINNED_RE.exec(text.trim())?.[1] ?? text;

/** 按钮上几段连着写时，和前一段结尾同一个来源的前缀只写一次：
 * [跟上次：Flux · Gemini 4 Neon, 跟上次：max] → [跟上次：Flux · Gemini 4 Neon, max]；中间隔着固定的值就照写 */
export function joinFollows(parts: readonly string[]): string[] {
  const out: string[] = [];
  let last: string = '';
  for (const part of parts) {
    if (!part) continue;
    const m = FOLLOW_HEAD_RE.exec(part);
    out.push(m && m[1] === last ? m[3] : part);
    const heads: RegExpMatchArray[] = [...part.matchAll(FOLLOW_HEADS_RE)];
    last = heads.length ? heads[heads.length - 1][1] : '';
  }
  return out;
}

/** 供应商在模型名里的写法（Antigravity · Flux · … 的 Flux）：开新话题目录里这个 Harness、这个供应商的模型带的 provider_name；
 * Harness 自带的、目录里没有的、旧 Covey 没推的都是空串，就不写供应商 */
export const providerNameOf = (models: readonly LaunchModel[] | undefined, harness: string, provider: string): string =>
  models?.find((m: LaunchModel) => m.harness === harness && m.provider === provider)?.provider_name ?? '';

/** 设置页模型按钮上那一行：head 是 Harness（加粗），rest 依次是供应商、模型、思考预算。
 * 供应商固定时写 providerName（不是自带的才有）；没固定时它底下没有模型行，写它现在跟着的（跟上次：Flux · Gemini 4 Neon）。
 * 没固定的几行拆掉“不固定（）”，连着同一个来源的前缀只写一次：Antigravity · 跟上次：Flux · Gemini 4 Neon · max */
export function pickerLine(
  rows: { harness?: SettingsRow; provider?: SettingsRow; model?: SettingsRow; effort?: SettingsRow },
  providerName: string,
): { head: string; rest: string[] } {
  const { harness, provider, model, effort } = rows;
  const providerText: string = !provider
    ? ''
    : provider.current
      ? providerName
      : isFollowText(provider.text) ? followBrief(provider.text) : '';
  return {
    head: followBrief(harness?.text ?? ''),
    rest: joinFollows([providerText, followBrief(model?.text ?? ''), followBrief(effort?.text ?? '')]),
  };
}

/** 设置页 Harness、供应商、思考预算这几行：空项文案里的模型名整理好（formatFollow），current、每个 value 不变 */
export function formatFollowRow(row: SettingsRow): SettingsRow {
  const options: SettingsOption[] = row.options.map((o: SettingsOption) => {
    const text: string = formatFollow(o.text);
    return text === o.text ? o : { ...o, text };
  });
  return { ...row, text: formatFollow(row.text), options };
}

/** 格式化设置页辅助模型状态句（支持单句与多子句中文状态句）中的裸露模型代号段，保留思考预算词与其余文案原样 */
export function formatModelSentence(text: string | null | undefined): string {
  const s: string = String(text ?? '');
  if (!s || !s.includes('·')) return formatModelName(s);
  return s.split(/([·，,；;。！？!?]+)/u).map((part, i, arr) => {
    if (i % 2 === 1) return part;
    const prevSep: string = i > 0 ? arr[i - 1] : '';
    if (!prevSep.includes('·')) return part;
    const trimmed: string = part.trim();
    if (!trimmed || EFFORT_WORD_RE.test(trimmed)) return part;
    const formatted: string = formatModelName(trimmed);
    return formatted && formatted !== trimmed ? part.replace(trimmed, formatted) : part;
  }).join('');
}

/** 批量格式化模型下拉选项并消歧：保持每个 option.value 底层键值不变，仅当多个不同项格式化后同名时补日期或保留原区分信息 */
export function formatModelOptions(options: readonly SettingsOption[]): SettingsOption[] {
  const mapped = options.map((opt) => ({
    opt,
    base: isFollowText(opt.text) ? formatFollow(opt.text) : formatModelName(opt.text) || opt.text,
    date: trailingDateOf(opt.text) || trailingDateOf(opt.value),
  }));
  const baseCounts = new Map<string, number>();
  for (const m of mapped) baseCounts.set(m.base, (baseCounts.get(m.base) ?? 0) + 1);

  const dated = mapped.map((m) => {
    const candidate: string = (baseCounts.get(m.base) ?? 0) > 1 && m.date ? `${m.base} (${m.date})` : m.base;
    return { ...m, candidate };
  });
  const finalCounts = new Map<string, number>();
  for (const m of dated) finalCounts.set(m.candidate, (finalCounts.get(m.candidate) ?? 0) + 1);

  return dated.map(({ opt, candidate }) => {
    // 若加日期后仍有多个选项同名（例如上下文窗口 [1m]、不同路由前缀或不同推理后缀），保留原始差异以免下拉框出现重复标签
    const text: string = (finalCounts.get(candidate) ?? 0) > 1 ? opt.text : candidate;
    return text === opt.text ? opt : { ...opt, text };
  });
}

/** 格式化模型设置行的展示文本与选项文案（保持 current 和每个 option.value 底层键值完全不变） */
export function formatModelRow(row: SettingsRow): SettingsRow {
  const options: SettingsOption[] = formatModelOptions(row.options);
  const matched: SettingsOption | undefined = options.find((o) => o.value === row.current);
  const text: string = matched?.text ?? (isFollowText(row.text) ? formatFollow(row.text) : formatModelName(row.text) || row.text);
  return { ...row, text, options };
}
