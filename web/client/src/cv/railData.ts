/* 看板右栏（T973 第二版，样张 A「交付优先」）每块写什么：最近交付的一行、机器的几个数、额度的每个号、用量一行。
 * 纯函数，单测在 scripts/rail-data.test.mjs。时间都是秒。 */
import type {
  Deliveries,
  DeliveryItem,
  DeliveryState as TopicDeliveryState,
  QuotaSource,
  SettingsDeviceRow,
  SettingsNodeDot,
  SnapshotTopic,
  UsageDay,
  UsageResponse,
} from '@shared/api.interface';
import { isDeliveryLive } from '@shared/deliveries';
import {
  selectBoardQuotaGroups,
  selectBoardQuotaRows,
  type SelectedQuotaGroup,
  type SelectedQuotaRow,
} from './quotaSelectors';
import { selectDeliveryState } from './topicSelectors';

/** 结论的第一句：去掉 Markdown 记号和“结论”这类小标题，取第一行有字的话，到第一个句号（不超过 max 字） */
export function deliveryHead(raw: string, max = 80): string {
  const text: string = String(raw || '')
    .replace(/```[\s\S]*?(```|$)/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/`([^`]*)`/g, '$1');
  for (let line of text.split('\n')) {
    line = line.replace(/^\s*(#{1,6}\s*|>\s*|[-*+]\s+|\d+[.)]\s+|\|)/, '').replace(/[*_]/g, '').replace(/\|/g, ' ').replace(/\s+/g, ' ').replace(/\s+([，。！？；：、）])/g, '$1').trim();
    line = line.replace(/^(结论|结果|小结|总结)\s*[：:]?\s*/, '').trim();
    if (!line || /^[-:|\s]+$/.test(line)) continue;
    const stop: number = line.search(/[。！？!?]/);
    const one: string = stop >= 0 && stop < max ? line.slice(0, stop + 1) : line;
    return one.length > max ? `${one.slice(0, max - 1)}…` : one;
  }
  return '';
}

export type DeliveryChipState = 'live' | 'shipping' | 'merged' | 'files' | 'done';

export interface DeliveryRailView {
  state: DeliveryChipState;
  text: string;
  held?: boolean;
  measured?: boolean;
  tip?: string;
}

/** 一行交付的状态词：代码交付优先按后端实测 delivery_state 判已生效 / 排队阶段 / 暂停，无 delivery_state 或文档交付照旧回退 */
export function deliveryState(
  d: Pick<DeliveryItem, 'deployed' | 'commit' | 'artifacts'> & { delivery_state?: TopicDeliveryState },
  liveDeliveryState?: TopicDeliveryState,
): DeliveryRailView {
  const ds: TopicDeliveryState | undefined = liveDeliveryState ?? d.delivery_state;
  if (ds && ds.kind === 'code') {
    const dv = selectDeliveryState(ds);
    const meta: Pick<DeliveryRailView, 'measured' | 'tip'> = {};
    if (dv.measured !== undefined) meta.measured = dv.measured;
    if (dv.tip) meta.tip = dv.tip;
    if (dv.layer === 'live' || dv.stage === 'live' || dv.stage === 'claimed') {
      return { state: 'live', text: dv.phase || '已上线', ...meta };
    }
    if (dv.layer === 'shipping' || dv.phase) {
      if (dv.stage === 'committed') {
        return { state: 'merged', text: dv.phase || '已提交待部署', ...meta };
      }
      return {
        state: 'shipping',
        text: dv.phase || (dv.held ? '自动上线停住' : '排队上线中'),
        ...(dv.held ? { held: true } : {}),
        ...meta,
      };
    }
  }
  if (d.deployed) return { state: 'live', text: '已上线' };
  if (d.commit) return { state: 'merged', text: `已合主干 ${d.commit.slice(0, 7)}` };
  if (d.artifacts > 0) return { state: 'files', text: `${d.artifacts} 个产物` };
  return { state: 'done', text: '做完' };
}

export interface ResolvedRailDeliveries {
  items: DeliveryItem[];
  topics: number;
  live: number;
  shipping: number;
}

/** 叠加实时快照的 delivery_state 到 /api/stats 最近交付：自动上线顺带把提交推上现网后立即翻绿并同步更新已上线数 */
export function resolveRailDeliveries(
  deliveries: Deliveries,
  topics: readonly SnapshotTopic[],
): ResolvedRailDeliveries {
  const byKey = new Map<string, SnapshotTopic>();
  for (const t of topics) byKey.set(t.key, t);
  let liveDelta = 0;
  let shipping = 0;
  const items: DeliveryItem[] = deliveries.items.map((it: DeliveryItem): DeliveryItem => {
    // 只有近 24 小时这一轮本身写了交付（commit / deployed 或服务端已核验附带 delivery_state）才叠加实时快照，避免后续闲聊轮带出旧交付
    const hasTurnDelivery: boolean = Boolean(it.commit || it.deployed || it.delivery_state);
    const mergedDs: TopicDeliveryState | undefined = hasTurnDelivery
      ? (byKey.get(it.topic_key)?.delivery_state ?? it.delivery_state)
      : undefined;
    const nextDeployed: boolean = isDeliveryLive(mergedDs, it.deployed);
    liveDelta += (nextDeployed ? 1 : 0) - (it.deployed ? 1 : 0);
    if (mergedDs?.layer === 'shipping') shipping += 1;
    if (!mergedDs) return it;
    return { ...it, deployed: nextDeployed, delivery_state: mergedDs };
  });
  const live: number = Math.max(0, Math.min(deliveries.topics, deliveries.live + liveDelta));
  return { items, topics: deliveries.topics, live, shipping };
}

/** 机器一行里的几个数：监控节点那行“CPU 9% · 内存 80% · 盘 51%”拆成格；读不到（?）是 null，不到 0.5% 的“<1%”记成 0.4；80% 及以上算吃紧 */
export interface Meter {
  label: string;
  value: number | null;
  hot: boolean;
}
export function meters(line: string): Meter[] {
  const out: Meter[] = [];
  for (const m of String(line || '').matchAll(/(CPU|GPU|内存|显存|盘)\s*([\d.]+%|<1%|\?)/g)) {
    const value: number | null = m[2] === '?' ? null : m[2] === '<1%' ? 0.4 : Math.round(Number(m[2].replace('%', '')));
    out.push({ label: m[1], value, hot: value !== null && value >= 80 });
  }
  return out;
}

/** 机器一行：名字、点（在线、吃紧、失联、没连过）、几个数；没装监控的写连接状况 */
export interface MachineRow {
  key: string;
  title: string;
  dot: SettingsNodeDot;
  meters: Meter[];
  note: string;
}
export function machineRows(rows: SettingsDeviceRow[] | undefined): MachineRow[] {
  return (rows ?? []).map((r: SettingsDeviceRow): MachineRow => {
    const dot: SettingsNodeDot = r.node ? r.node.dot : r.link?.state === 'ok' ? 'ok' : r.link?.state === 'down' ? 'down' : 'never';
    const ms: Meter[] = meters(r.node?.line ?? '');
    const note: string = ms.length ? '' : r.node ? r.node.line : r.link?.text || (r.local ? '' : '没装监控');
    return { key: r.alias, title: r.title || r.alias, dot, meters: ms, note };
  });
}

/** 额度的一行：经统一额度选择器 quotaSelectors.ts 派生（与设置页共享读数过旧与窗口优先级口径） */
export type QuotaRow = SelectedQuotaRow;

/** 看板右栏按账号分组后的额度块（单池来源不分组，account 为空串；多池来源按账号轻标题分组，子行只留池名） */
export type QuotaGroup = SelectedQuotaGroup;

export function quotaRows(source: QuotaSource, now: number): QuotaRow[] {
  return selectBoardQuotaRows(source, now);
}

/** 看板右栏紧凑额度分组：当同一来源存在多个池时按账号分组，账号名占轻标题行、子行只显示池名，防止省略号吃掉关键区分词 */
export function quotaGroups(source: QuotaSource, now: number): QuotaGroup[] {
  return selectBoardQuotaGroups(source, now);
}

/** 用量一行：本周（近 7 天）和今天的 token，近 7 天每天一根小柱（相对高度 0~1） */
export function usageLine(u: Pick<UsageResponse, 'days'> | null | undefined): { week: number; today: number; bars: number[] } | null {
  const days: UsageDay[] = u?.days ?? [];
  if (!days.length) return null;
  const last: UsageDay[] = days.slice(-7);
  const top: number = Math.max(1, ...last.map((d: UsageDay) => d.tokens));
  return { week: last.reduce((s: number, d: UsageDay) => s + d.tokens, 0), today: days[days.length - 1].tokens, bars: last.map((d: UsageDay) => d.tokens / top) };
}
