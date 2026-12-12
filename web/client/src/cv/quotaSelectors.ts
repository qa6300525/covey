/**
 * 全站唯一的额度选择器（看板右栏、侧栏胶囊共用，和设置页「账号与额度」保持同一套陈旧读数与窗口口径）：
 * - 来源读数超过 2 * ttl 过旧时，与设置页一致返回空读数（不画陈旧进度条，告警由 sourceAlert 说明）；
 * - 窗口优先级 7d → 5h → day，已有周或 5 小时窗口的来源不混入日窗口；
 * - 偏紧/用完统一复用 quota.ts 常量（TIGHT / SPENT / usableOf / offWords / capsuleOf）。
 */
import type { QuotaAccount, QuotaPool, QuotaResponse, QuotaSource, QuotaWindow } from '@shared/api.interface';
import { capsuleOf, leftWords, offWords, SPENT, TIGHT, usableOf, type QuotaCol } from './quota';
import { canDo } from './webOps';

export interface SelectedQuotaRow {
  key: string;
  name: string;
  account: string;
  pool: string;
  pct: number | null;
  h5: number | null;
  tone: 'ok' | 'tight' | 'off';
  note: string;
  left?: string;
}

export interface SelectedQuotaGroup {
  key: string;
  account: string;
  rows: SelectedQuotaRow[];
}

export interface QuotaRowDisplay {
  fullName: string;
  tip: string;
  barWidth: string;
  rightText: string;
}

/** 来源读数超过 ttl 两倍时算太旧，与设置页 quota.ts 保持一致，不画陈旧百分比条 */
export function isQuotaSourceOld(source: QuotaSource, now: number): boolean {
  return source.collected_at > 0 && source.ttl > 0 && now - source.collected_at > 2 * source.ttl;
}

/** 返回当前可用的额度来源列表（不支持 quota_refresh 时恒为空） */
export function selectQuotaSources(
  ops: readonly string[] | null | undefined,
  resp: QuotaResponse | null | undefined,
): QuotaSource[] {
  return canDo(ops, 'quota_refresh') ? (resp?.data?.sources ?? []) : [];
}

/** 侧栏顶部见底/重登胶囊文案（不支持 quota_refresh 时恒为空串） */
export function selectQuotaCapsule(
  ops: readonly string[] | null | undefined,
  resp: QuotaResponse | null | undefined,
): string {
  return canDo(ops, 'quota_refresh') ? capsuleOf(resp?.data) : '';
}

function windowLeft(pool: QuotaPool, kind: QuotaCol, source: QuotaSource, now: number): number | null {
  const lefts: number[] = pool.windows
    .filter((w: QuotaWindow) => w.kind === kind && w.left !== null)
    .filter((w: QuotaWindow) => !(w.resets_at && w.resets_at <= now && (w.checked_at ?? source.collected_at) < w.resets_at))
    .map((w: QuotaWindow) => w.left as number);
  return lefts.length ? Math.min(...lefts) : null;
}

/** 看板右栏每个号/池的紧凑读数行 */
export function selectBoardQuotaRows(source: QuotaSource, now: number): SelectedQuotaRow[] {
  const poolKeys = new Set<string>(source.accounts.flatMap((a: QuotaAccount) => a.pools.map((p: QuotaPool) => p.key)));
  const staleAll: boolean = isQuotaSourceOld(source, now);
  const out: SelectedQuotaRow[] = [];
  for (const a of source.accounts) {
    const pools: (QuotaPool | undefined)[] = a.pools.length ? a.pools : [undefined];
    for (const p of pools) {
      const name: string = poolKeys.size > 1 && p?.label ? `${a.name} · ${p.label}` : a.name;
      const pool: string = p?.label ?? '';
      const usable = usableOf(a, p);
      if (usable === 'no') {
        const back: number = p?.available_at ?? a.available_at ?? 0;
        const left: string = back > now ? leftWords(back, now) : '';
        out.push({
          key: `${a.name}|${p?.key ?? ''}`,
          name,
          account: a.name,
          pool,
          pct: null,
          h5: null,
          tone: 'off',
          note: offWords(a, p) || '用不了',
          ...(left ? { left } : {}),
        });
        continue;
      }
      if (staleAll) {
        out.push({
          key: `${a.name}|${p?.key ?? ''}`,
          name,
          account: a.name,
          pool,
          pct: null,
          h5: null,
          tone: 'ok',
          note: '',
        });
        continue;
      }
      const week: number | null = p ? windowLeft(p, '7d', source, now) : null;
      const five: number | null = p ? windowLeft(p, '5h', source, now) : null;
      const day: number | null = p && week === null && five === null ? windowLeft(p, 'day', source, now) : null;
      const main: number | null = week ?? five ?? day;
      const spent: boolean = [week, five, day].some((v: number | null) => v !== null && v <= SPENT);
      const tight: boolean = spent || [week, five, day].some((v: number | null) => v !== null && v < TIGHT);
      const fiveLow: boolean = five !== null && five < TIGHT && week !== null;
      out.push({
        key: `${a.name}|${p?.key ?? ''}`,
        name,
        account: a.name,
        pool,
        pct: main === null ? null : Math.round(main * 100),
        h5: fiveLow ? Math.round((five as number) * 100) : null,
        tone: usable === 'unknown' ? 'ok' : tight ? 'tight' : 'ok',
        note: usable === 'unknown' ? '读不到' : '',
      });
    }
  }
  return out;
}

/** 看板右栏按账号分组：单池保持扁平，多池按账号标题分组、子行只留池名 */
export function selectBoardQuotaGroups(source: QuotaSource, now: number): SelectedQuotaGroup[] {
  const rows: SelectedQuotaRow[] = selectBoardQuotaRows(source, now);
  if (!rows.length) return [];
  const poolKeys = new Set<string>(source.accounts.flatMap((a: QuotaAccount) => a.pools.map((p: QuotaPool) => p.key)));
  if (poolKeys.size <= 1) return [{ key: source.id, account: '', rows }];
  const groups: SelectedQuotaGroup[] = [];
  const by = new Map<string, SelectedQuotaGroup>();
  for (const r of rows) {
    let g: SelectedQuotaGroup | undefined = by.get(r.account);
    if (!g) {
      g = { key: `${source.id}|${r.account}`, account: r.account, rows: [] };
      by.set(r.account, g);
      groups.push(g);
    }
    g.rows.push({ ...r, name: r.pool || r.name });
  }
  return groups;
}

/** 单行额度展示文本与条宽 */
export function selectQuotaRowDisplay(r: SelectedQuotaRow): QuotaRowDisplay {
  const fullName: string = r.account && r.pool ? `${r.account} · ${r.pool}` : r.name;
  const noteText: string = r.note && r.left && r.note.includes('恢复') ? `${r.note}（${r.left}）` : r.note;
  const tip: string = noteText ? `${fullName} · ${noteText}` : fullName;
  const barWidth: string = `${r.tone === 'off' ? 0 : r.pct ?? 0}%`;
  const rightText: string = r.tone === 'off'
    ? noteText
    : r.pct === null
      ? r.note || '—'
      : `${r.pct}%${r.h5 !== null ? ` · 5h ${r.h5}%` : ''}`;
  return { fullName, tip, barWidth, rightText };
}
