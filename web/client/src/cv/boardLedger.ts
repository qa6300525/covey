/** 看板顶部「准数与编号总账」纯状态机与口径格式化（无 React 依赖，便于单测）。
 *  规则：
 *  - 两笔账清晰分离：看板上现在总数 = 带 T 号（rows.board）+ 编号前老话题（old_on_board）；
 *    编号总账 T1..TN = LEDGER_ROWS 七行之和，恒等于 latest。
 *  - 数字规范：T 号标识符绝不带千分位逗号（如 T1234），纯计数使用等宽千分位（如 1,825）。
 *  - 覆盖五种运行态：常态有差额（normal）、异常核查态（alert）、零差额小数据态（clean）、
 *    首次加载中（loading，保留快照准数）、接口降级态（fallback，保留快照准数并提供重试）。 */
import {
  LEDGER_OUTSIDE,
  LEDGER_ROWS,
  type LedgerRow,
  type TopicLedger,
} from '@shared/api.interface';
import { ledgerOf } from '@shared/topicLedger';

export type LedgerViewMode = 'normal' | 'alert' | 'clean' | 'loading' | 'fallback';

export type LedgerDotTone = 'ok' | 'warn' | 'muted';

export type LedgerBarTone = 'board' | 'archive' | 'other' | 'warn';

export interface LedgerOutsideChip {
  kind: typeof LEDGER_OUTSIDE[number];
  label: string;
  count: number;
}

export interface LedgerRowView {
  key: LedgerRow;
  name: string;
  desc: string;
  count: number;
  isZero: boolean;
  isAlert: boolean;
  route?: '/topics' | '/search';
  linkText?: string;
  primaryLink?: boolean;
  outsideChips: LedgerOutsideChip[];
}

export interface LedgerBarSegment {
  tone: LedgerBarTone;
  label: string;
  count: number;
  pct: number;
}

export interface BoardLedgerView {
  mode: LedgerViewMode;
  dotTone: LedgerDotTone;
  /** 看板在列准数：有效总账取 rows.board + old_on_board，加载与降级态回退快照计数 */
  boardTotal: number;
  /** 本地快照计数（供加载与降级说明引用） */
  snapshotBoardTotal: number;
  /** 仅 ready 三态（normal / alert / clean）存在，且已通过恒等式校验 */
  ledger: TopicLedger | null;
  latest: number;
  /** latest - rows.board（非在看板的带编号话题数） */
  diff: number;
  /** rows.unlisted + rows.missing（> 0 时触发异常核查态） */
  alertCount: number;
  /** 七行总和（ready 态下严格等于 latest） */
  rowSum: number;
  rows: LedgerRowView[];
  barSegments: LedgerBarSegment[];
  /** 触发胶囊右侧摘要纯文本（供无障碍标签与单测核对） */
  triggerSummaryText: string;
}

interface RowMeta {
  key: LedgerRow;
  name: string;
  desc: string;
  zeroDesc?: string;
  alertDesc?: string;
  isAlertRow?: boolean;
  route?: '/topics' | '/search';
  linkText?: string;
  primaryLink?: boolean;
}

const ROW_META: readonly RowMeta[] = [
  { key: 'board', name: '看板上', desc: '近 30 天带号话题', route: '/topics', linkText: '看话题页' },
  { key: 'archive', name: '历史目录', desc: '超 30 天或已归档，可搜回', route: '/search', linkText: '查历史目录', primaryLink: true },
  { key: 'lead', name: '专项负责人', desc: '早期占过号的负责人' },
  { key: 'empty', name: '空话题', desc: '建过但没跑过任务' },
  { key: 'outside', name: '别的渠道', desc: '不在看板上的外部来源' },
  { key: 'unlisted', name: '已归档未列', desc: '已归档但未进历史目录', zeroDesc: '全部已进历史目录', alertDesc: '已归档但未进历史目录', isAlertRow: true },
  { key: 'missing', name: '没找到', desc: '建话题中断留下的空号', zeroDesc: '无空号', alertDesc: '建话题中断留下的空号', isAlertRow: true },
];

export const OUTSIDE_LABELS: Record<typeof LEDGER_OUTSIDE[number], string> = {
  group: '群聊',
  proxy: '代答',
  answer_only: '直答',
};

/** 纯计数格式化：千分位分隔（配合 CSS tabular-nums 等宽对齐） */
export function formatCount(n: number): string {
  const safe: number = Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
  return safe.toLocaleString('en-US');
}

/** T 号标识符格式化：不带千分位逗号（如 T1234，禁止 T1,234） */
export function formatTopicNo(n: number): string {
  const safe: number = Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
  return `T${safe}`;
}

export interface DeriveBoardLedgerInput {
  /** GET /api/ledger 返回数据；首次加载未完成时为 undefined，未推送/失败为 null */
  ledger: TopicLedger | null | undefined;
  /** 首次请求尚未返回结果 */
  loading: boolean;
  /** 请求层是否出错 */
  error?: boolean;
  /** 本地快照里当前看板展示的普通话题总数（加载与降级态回退准数） */
  snapshotBoardTotal: number;
}

export function deriveBoardLedgerView(input: DeriveBoardLedgerInput): BoardLedgerView {
  const snapshotBoardTotal: number = Number.isFinite(input.snapshotBoardTotal)
    ? Math.max(0, Math.trunc(input.snapshotBoardTotal))
    : 0;

  if (input.loading && input.ledger === undefined && !input.error) {
    return {
      mode: 'loading',
      dotTone: 'muted',
      boardTotal: snapshotBoardTotal,
      snapshotBoardTotal,
      ledger: null,
      latest: 0,
      diff: 0,
      alertCount: 0,
      rowSum: 0,
      rows: [],
      barSegments: [],
      triggerSummaryText: '总账核对中…',
    };
  }

  const verified: TopicLedger | null = input.error ? null : ledgerOf(input.ledger);
  if (!verified) {
    return {
      mode: 'fallback',
      dotTone: 'muted',
      boardTotal: snapshotBoardTotal,
      snapshotBoardTotal,
      ledger: null,
      latest: 0,
      diff: 0,
      alertCount: 0,
      rowSum: 0,
      rows: [],
      barSegments: [],
      triggerSummaryText: '总账暂不可用',
    };
  }

  const boardTotal: number = verified.rows.board + verified.old_on_board;
  const diff: number = verified.latest - verified.rows.board;
  const alertCount: number = verified.rows.unlisted + verified.rows.missing;
  const rowSum: number = LEDGER_ROWS.reduce((acc: number, key: LedgerRow) => acc + verified.rows[key], 0);
  const mode: LedgerViewMode = alertCount > 0 ? 'alert' : diff === 0 ? 'clean' : 'normal';
  const dotTone: LedgerDotTone = alertCount > 0 ? 'warn' : 'ok';

  const outsideChips: LedgerOutsideChip[] = LEDGER_OUTSIDE
    .map((kind) => ({ kind, label: OUTSIDE_LABELS[kind], count: verified.outside[kind] ?? 0 }))
    .filter((item) => item.count > 0);

  const rows: LedgerRowView[] = ROW_META.map((meta) => {
    const count: number = verified.rows[meta.key];
    const isAlert: boolean = Boolean(meta.isAlertRow && count > 0);
    const isZero: boolean = count === 0;
    const desc: string = meta.isAlertRow
      ? (count > 0 ? (meta.alertDesc ?? meta.desc) : (meta.zeroDesc ?? meta.desc))
      : meta.desc;
    const canLink: boolean = Boolean(meta.route && count > 0);
    return {
      key: meta.key,
      name: meta.name,
      desc,
      count,
      isZero,
      isAlert,
      ...(canLink ? { route: meta.route, linkText: meta.linkText, primaryLink: meta.primaryLink } : {}),
      outsideChips: meta.key === 'outside' && count > 0 ? outsideChips : [],
    };
  });

  const barSegments: LedgerBarSegment[] = [];
  if (verified.latest > 0) {
    const otherCount: number = verified.rows.lead + verified.rows.empty + verified.rows.outside;
    const raw: Array<{ tone: LedgerBarTone; label: string; count: number }> = [
      { tone: 'board', label: '看板上', count: verified.rows.board },
      { tone: 'archive', label: '历史目录', count: verified.rows.archive },
      { tone: 'other', label: '其余去向', count: otherCount },
      { tone: 'warn', label: '待核查', count: alertCount },
    ];
    for (const seg of raw) {
      if (seg.count <= 0) continue;
      barSegments.push({
        ...seg,
        pct: (seg.count / verified.latest) * 100,
      });
    }
  }

  let triggerSummaryText: string;
  if (verified.latest === 0) {
    triggerSummaryText = '还没分过 T 号';
  } else if (mode === 'clean') {
    triggerSummaryText = `最新 ${formatTopicNo(verified.latest)} · 全在看板`;
  } else if (mode === 'alert') {
    triggerSummaryText = `至 ${formatTopicNo(verified.latest)} · ${formatCount(alertCount)} 个待核查`;
  } else {
    triggerSummaryText = `至 ${formatTopicNo(verified.latest)} · 另 ${formatCount(diff)} 号去向`;
  }

  return {
    mode,
    dotTone,
    boardTotal,
    snapshotBoardTotal,
    ledger: verified,
    latest: verified.latest,
    diff,
    alertCount,
    rowSum,
    rows,
    barSegments,
    triggerSummaryText,
  };
}
