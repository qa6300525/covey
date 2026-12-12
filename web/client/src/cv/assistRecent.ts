/** 设置页「模型」里「辅助模型」的最近一次运行记录、行内轻状态摘要与折叠状态机：分流、整理专项、自动记记忆各一行，
 * 全正常或主动关闭（none / not_enabled）时折成行内 1 行胶囊，出现超时、出错或需处理未调用异常时自动展开明细。纯函数（npm run test:assist） */
import type { SettingsAssistRecent } from '@shared/api.interface';
import { ago } from './topicText';

/** 没调模型的原因（core/assist.py NOT_ASKED）：设置里选了不用、选的用不了、刚失败过、被冷却 */
const NOT_ASKED: Set<string> = new Set(['none', 'not_allowed', 'no_backend', 'broken', 'cooling', 'refusal_gate', 'not_one_shot', 'unusable', 'not_enabled']);

/** 主动关闭或未开启：属于平静未调用，不视为异常、无需自动展开 */
const QUIET_OFF_CODES: Set<string> = new Set(['none', 'not_enabled']);

/** 过一会儿就好、而且有兜底的没成（core/assist.py PASSING）：橙字，写成“超时，按新开处理”，不当成要用户处理的错 */
const PASSING: Record<string, string> = { timeout: '超时', rate_limited: '限流', server_fault: '服务临时故障', request_hung: '请求无响应' };
/** 各功能没成时的兜底（分流按新开一件，整理专项等下一次，自动记记忆本轮跳过） */
const FALLBACK: Record<string, string> = { track: '按新开处理', tidy: '下次再整理', learn: '本轮跳过' };

/** ok 成了；warn 没成但有兜底（橙字）；bad 调了没成、要处理（红字）；off 没调模型（灰字） */
type RecentTone = 'ok' | 'warn' | 'bad' | 'off';

export interface RecentLine {
  key: string;
  /** 功能 */
  feature: string;
  /** 用了谁：Harness · 模型；没问到谁是 — */
  who: string;
  /** 结果 */
  result: string;
  tone: RecentTone;
  /** 原因（成功是空串） */
  why: string;
  /** 耗时 */
  took: string;
  /** 时间（“3 分钟前”，用户点的加“· 手动”） */
  when: string;
}

export function tookWords(ms: number): string {
  if (!ms || ms < 0) return '—';
  if (ms < 1000) return `${Math.round(ms)} 毫秒`;
  return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} 秒`;
}

/** 结果一句：正常；“超时，按新开处理”；“出错：登录失效或没有权限”；“未调用：设置里选了不用模型” */
function resultOf(r: SettingsAssistRecent, tone: RecentTone): string {
  if (tone === 'ok') return '正常';
  if (tone === 'warn') return `${PASSING[r.code]}，${FALLBACK[r.feature] ?? '下次再试'}`;
  const head: string = tone === 'off' ? '未调用' : '出错';
  return r.words ? `${head}：${r.words}` : head;
}

export function recentLine(r: SettingsAssistRecent, now: number): RecentLine {
  const notAsked: boolean = !r.ok && NOT_ASKED.has(r.code);
  const tone: RecentTone = r.ok ? 'ok' : notAsked ? 'off' : PASSING[r.code] ? 'warn' : 'bad';
  return {
    key: r.feature,
    feature: r.label,
    who: r.name ? `${r.name}${r.model ? ` · ${r.model}` : ''}` : '—',
    result: resultOf(r, tone),
    tone,
    why: r.ok ? '' : r.words,
    took: notAsked ? '—' : tookWords(r.ms),
    when: `${ago(r.at, now) || '—'}${r.manual ? ' · 手动' : ''}`,
  };
}

/** 列哪几行、什么顺序（T898：调模型的后台功能只剩分流、整理专项、自动记记忆；Covey 那边是 app/assist.py SHOWN） */
export const SHOWN: readonly string[] = ['track', 'tidy', 'learn'];
const LABEL: Record<string, string> = { track: '分流', tidy: '整理专项', learn: '自动记记忆' };
/** 旧版 Covey 单独记的补话题要点，并进整理专项那一行（整理时先补要点再判断，取较新的一次） */
const ROW_OF: Record<string, string> = { backfill: 'tidy' };

/** 按显示顺序挑出每个后台功能最近一次的原始记录，供列表展示和健康摘要共用单一数据源 */
function latestAssistRows(rows: readonly SettingsAssistRecent[] | undefined): SettingsAssistRecent[] {
  const latest: Map<string, SettingsAssistRecent> = new Map();
  for (const r of rows ?? []) {
    const key: string = ROW_OF[r.feature] ?? r.feature;
    if (!SHOWN.includes(key)) continue;
    const had: SettingsAssistRecent | undefined = latest.get(key);
    if (!had || r.at > had.at) latest.set(key, { ...r, feature: key, label: LABEL[key] ?? r.label });
  }
  return SHOWN.filter((key: string) => latest.has(key)).map((key: string) => latest.get(key) as SettingsAssistRecent);
}

/** 每个功能最近一次一行；旧版 Covey 还发来的、现在已下线（实时归并、巡逻）或不再调模型（看看、晚间候选、整理记忆）的几行不列 */
export function recentLines(rows: readonly SettingsAssistRecent[] | undefined, now: number): RecentLine[] {
  return latestAssistRows(rows).map((row: SettingsAssistRecent) => recentLine(row, now));
}

export interface AssistHealthSummary {
  hasLines: boolean;
  /** 存在超时/限流、明确出错或需处理的未调用异常（排除主动关闭 none / 未开启 not_enabled） */
  abnormal: boolean;
  /** 当前异常项集合指纹：空串表示无异常，集合或原因变化时用于重置用户先前的手动收起 */
  abnormalKey: string;
  tone: RecentTone;
  label: string;
}

/** 将需要关注的异常项分级：明确出错与不可用/断路/缺后端等归 bad，超时/限流/冷却归 warn；none / not_enabled 返回 null */
function attentionToneOf(r: SettingsAssistRecent, line: RecentLine): 'bad' | 'warn' | null {
  if (r.ok) return null;
  if (QUIET_OFF_CODES.has(r.code)) return null;
  if (line.tone === 'warn' || r.code === 'cooling') return 'warn';
  return 'bad';
}

/** 汇总辅助模型最近运行状态（单数据源：直接消费原始 rows 与 now）：
 * 全正常或主动关闭（none / not_enabled）时收成 1 行胶囊，存在异常或需处理的未调用原因时自动展开并直接写出原因。 */
export function assistHealthSummary(
  rows: readonly SettingsAssistRecent[] | undefined,
  now: number,
): AssistHealthSummary {
  const latest: SettingsAssistRecent[] = latestAssistRows(rows);
  if (!latest.length) {
    return { hasLines: false, abnormal: false, abnormalKey: '', tone: 'off', label: '还没调过模型' };
  }

  const items = latest.map((row: SettingsAssistRecent) => {
    const line: RecentLine = recentLine(row, now);
    return { row, line, attention: attentionToneOf(row, line) };
  });

  const bads = items.filter((x) => x.attention === 'bad');
  const warns = items.filter((x) => x.attention === 'warn');
  const problems = [...bads, ...warns];
  if (problems.length > 0) {
    const first = problems[0];
    const tone: RecentTone = bads.length > 0 ? 'bad' : 'warn';
    const tail: string = problems.length > 1
      ? ` 等 ${problems.length} 项异常`
      : first.line.when && first.line.when !== '—'
        ? ` · ${first.line.when}`
        : '';
    const abnormalKey: string = items
      .filter((x) => x.attention !== null)
      .map((x) => `${x.row.feature}:${x.row.code}:${x.row.words}`)
      .join('|');
    return {
      hasLines: true,
      abnormal: true,
      abnormalKey,
      tone,
      label: `${first.line.feature}${first.line.result}${tail}`,
    };
  }

  const okCount: number = items.filter((x) => x.row.ok).length;
  const quietOffCount: number = items.length - okCount;
  if (okCount === 0) {
    return {
      hasLines: true,
      abnormal: false,
      abnormalKey: '',
      tone: 'off',
      label: items.length === 1 ? `${items[0].line.feature}未调用` : `${items.length} 项未调用`,
    };
  }

  let maxAt = 0;
  for (const x of items) {
    if (x.row.at > maxAt) maxAt = x.row.at;
  }
  const latestWhen: string = maxAt > 0 ? ago(maxAt, now) : '';
  const parts: string[] = [`${okCount} 项运行正常`];
  if (quietOffCount > 0) parts.push(`${quietOffCount} 项未调用`);
  if (latestWhen) parts.push(`最近 ${latestWhen}`);
  return {
    hasLines: true,
    abnormal: false,
    abnormalKey: '',
    tone: 'ok',
    label: parts.join(' · '),
  };
}

export interface AssistFoldState {
  manualOpen: boolean | null;
  seenAbnormalKey: string;
}

export const INITIAL_ASSIST_FOLD: AssistFoldState = { manualOpen: null, seenAbnormalKey: '' };

/** 当异常项集合发生变化（新出现、增减、错因变化或全部恢复正常）时重置手动折叠态，否则保留用户当前选择 */
export function syncAssistFoldState(state: AssistFoldState, abnormalKey: string): AssistFoldState {
  if (state.seenAbnormalKey === abnormalKey) return state;
  return { manualOpen: null, seenAbnormalKey: abnormalKey };
}

/** 计算当前明细是否应展开：尊重同一异常集合内的手动切换，未手动操作时有异常即展开 */
export function isAssistFoldOpen(state: AssistFoldState, abnormalKey: string): boolean {
  const synced: AssistFoldState = syncAssistFoldState(state, abnormalKey);
  return synced.manualOpen !== null ? synced.manualOpen : Boolean(abnormalKey);
}

/** 用户点击辅助状态胶囊切换展开/收起，记住当前异常集合下的选择 */
export function toggleAssistFoldState(state: AssistFoldState, abnormalKey: string): AssistFoldState {
  const synced: AssistFoldState = syncAssistFoldState(state, abnormalKey);
  const currentlyOpen: boolean = synced.manualOpen !== null ? synced.manualOpen : Boolean(abnormalKey);
  return { manualOpen: !currentlyOpen, seenAbnormalKey: abnormalKey };
}
