import type { ModelHealthBadge } from '@shared/api.interface';

export interface ModelFamily {
  rank: number;
  label: string;
}

const FAMILIES: Array<{ rank: number; label: string; test: (s: string) => boolean }> = [
  { rank: 0, label: 'Claude', test: (s) => /\bclaude\b|opus|sonnet|haiku|fable/.test(s) },
  { rank: 1, label: 'GPT', test: (s) => /\bgpt[\d._-]?|gpt5|\bo[134]-/.test(s) },
  { rank: 2, label: 'Gemini', test: (s) => /\bgemini\b|orchestrator/.test(s) },
  { rank: 3, label: 'DeepSeek', test: (s) => /deepseek/.test(s) },
  { rank: 4, label: 'Seed', test: (s) => /\bseed[-_\s]?|seed\b/.test(s) },
  { rank: 5, label: 'Qwen', test: (s) => /\bqwen/.test(s) },
  { rank: 6, label: 'GLM', test: (s) => /\bglm/.test(s) },
  { rank: 7, label: 'Kimi', test: (s) => /\bkimi|moonshot/.test(s) },
  { rank: 8, label: '自动路由', test: (s) => /\bauto\b|auto-max|routing/.test(s) },
];

/** 按模型标识/名称识别所属模型类型（先剥离 `<harness>:` 路由前缀与渠道后缀，先匹配具体模型家族，再匹配自动路由） */
export function modelFamily(key: string, label = ''): ModelFamily {
  const withoutHarness = key.includes(':') ? key.slice(key.indexOf(':') + 1) : key;
  const bareSlug = withoutHarness.split('/').pop() ?? withoutHarness;
  const primaryLabel = label.split('·')[0] ?? label;
  const primary = `${bareSlug} ${primaryLabel}`.toLowerCase();
  for (const f of FAMILIES) {
    if (f.test(primary)) return { rank: f.rank, label: f.label };
  }
  const full = `${withoutHarness} ${label}`.toLowerCase();
  for (const f of FAMILIES) {
    if (f.test(full)) return { rank: f.rank, label: f.label };
  }
  return { rank: 9, label: '其他' };
}

/** 同类内可用性排序：可用 (0) > 未知 (1) > 不可用 (2) */
export function healthRank(health?: ModelHealthBadge): number {
  const state = health?.state ?? 'unknown';
  if (state === 'healthy') return 0;
  if (state === 'cooldown' || state === 'degraded') return 2;
  return 1;
}

/** 通用稳定排序：先按模型类型排序，同类内按 可用 > 未知 > 不可用 排序，同级保持目录原顺序 */
export function sortModels<T>(
  items: readonly T[],
  getKey: (item: T) => string,
  getLabel: (item: T) => string,
  getHealth: (item: T) => ModelHealthBadge | undefined,
): Array<{ item: T; family: ModelFamily }> {
  return items
    .map((item, idx) => ({
      item,
      idx,
      family: modelFamily(getKey(item), getLabel(item)),
      hr: healthRank(getHealth(item)),
    }))
    .sort((a, b) => a.family.rank - b.family.rank || a.hr - b.hr || a.idx - b.idx)
    .map(({ item, family }) => ({ item, family }));
}
