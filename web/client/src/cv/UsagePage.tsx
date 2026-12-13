import React, { useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { DollarSign, RotateCcw, SlidersHorizontal } from 'lucide-react';
import type {
  ResourceQuota,
  ResourceQuotaCatalogItem,
  UsageBreakdownRow,
  UsageDay,
  UsageHarness,
  UsagePricingItem,
  UsageResponse,
  UsageSpan,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useUsage } from '@client/src/hooks/use-workbench';
import { Head } from './Head';
import { fmtTok, hhmm, pref, setPref } from './lib';
import { QuotaCardsContent } from './QuotaOrb';
import { useOutboxOp } from './sendOp';
import { UsageBars } from './UsageBars';
import {
  RANGES,
  buildStackLegend,
  cachePct,
  costText,
  dayWords,
  filterDaysByProvider,
  mmdd,
  perDay,
  rangeLabel,
  rankDotColor,
  rowMetricValue,
  shownDays,
  spanOf,
  tokText,
  uncachedInput,
  weekWord,
  weekdayOf,
  xTicks,
  type StackedLegendItem,
  type UsageDimension,
  type UsageMetric,
} from './usageData';

const RANGE_KEY = 'usage.days';
const METRIC_KEY = 'usage.metric';
const DIM_KEY = 'usage.dim';

/** 选的是最近几天：地址里的 ?days= 先，没有就用上次选的，再没有是 7 */
function rangeOf(asked: string | null): number {
  for (const v of [asked, pref(RANGE_KEY, '')]) {
    const n = Number(v);
    if (RANGES.includes(n)) return n;
  }
  return 7;
}

function savedMetric(): UsageMetric {
  const v: string = pref(METRIC_KEY, 'cost');
  return v === 'tokens' || v === 'cost' || v === 'tasks' ? v : 'cost';
}

function savedDim(): UsageDimension {
  const v: string = pref(DIM_KEY, 'model');
  return v === 'provider' || v === 'harness' ? v : 'model';
}

/** 占比：不到 1% 但不是 0 的写“<1%”，不写成 0% */
const share = (part: number, total: number): string => {
  if (!(total > 0) || !(part > 0)) return '0%';
  const pct: number = (part / total) * 100;
  return pct < 0.5 ? '<1%' : `${Math.round(pct)}%`;
};

function legacyHarnessToBreakdown(rows: UsageHarness[]): UsageBreakdownRow[] {
  return rows.map((h: UsageHarness): UsageBreakdownRow => ({
    key: h.title,
    title: h.title,
    tasks: h.tasks,
    tokens: h.tokens,
    input: h.input,
    cache: h.cache,
    cache_write: 0,
    output: Math.max(0, h.tokens - h.input),
    untracked: h.untracked,
    cost_usd: 0,
    unpriced: 0,
    stopped: 0,
    retried_ok: 0,
    timed_tasks: 0,
    tps: null,
    ttft_s: null,
  }));
}

/** 模型单价管理面板：查看内置参考价、设自定义价或恢复默认（$/百万 token） */
const PricingManager: React.FC<{
  catalog: UsagePricingItem[];
  onSaved: () => void;
}> = ({ catalog, onSaved }) => {
  const op = useOutboxOp();
  const [editingKey, setEditingKey] = useState<string>('');
  const [inp, setInp] = useState<string>('');
  const [out, setOut] = useState<string>('');
  const [cRead, setCRead] = useState<string>('');
  const [cWrite, setCWrite] = useState<string>('');

  const startEdit = (item: UsagePricingItem): void => {
    setEditingKey(item.key);
    const r = item.rate ?? item.builtin_rate;
    setInp(r ? String(r.input) : '');
    setOut(r ? String(r.output) : '');
    setCRead(r ? String(r.cache_read) : '');
    setCWrite(r ? String(r.cache_write) : '');
  };

  const saveRate = async (key: string): Promise<void> => {
    const inputNum = Number(inp);
    const outputNum = Number(out);
    if (!Number.isFinite(inputNum) || inputNum < 0 || !Number.isFinite(outputNum) || outputNum < 0) return;
    const crNum = cRead.trim() === '' ? Number((inputNum * 0.1).toFixed(4)) : Number(cRead);
    const cwNum = cWrite.trim() === '' ? inputNum : Number(cWrite);
    const res = await op.run({
      op_id: newOpId(),
      kind: 'settings',
      payload: {
        what: 'model_pricing',
        action: 'set',
        model_key: key,
        rate: {
          input: inputNum,
          output: outputNum,
          cache_read: Number.isFinite(crNum) && crNum >= 0 ? crNum : 0,
          cache_write: Number.isFinite(cwNum) && cwNum >= 0 ? cwNum : inputNum,
        },
      },
    });
    if (res.phase === 'done') {
      setEditingKey('');
      onSaved();
    }
  };

  const resetRate = async (key: string): Promise<void> => {
    const res = await op.run({
      op_id: newOpId(),
      kind: 'settings',
      payload: {
        what: 'model_pricing',
        action: 'reset',
        model_key: key,
      },
    });
    if (res.phase === 'done') {
      setEditingKey('');
      onSaved();
    }
  };

  const { busy } = op;

  return (
    <section className="us-pricing" aria-label="模型单价管理">
      <div className="us-pricing-head">
        <div>
          <h3>模型参考单价（美元 / 百万 token）</h3>
          <p className="us-note">
            主流模型自带公开 API 参考单价；网关折扣或内部自研模型可在此设定自定义单价，保存后历史与当前费用立即重算。
          </p>
        </div>
        {op.line ? <span className="us-op-msg">{op.line}</span> : null}
      </div>
      <div className="us-pricing-list">
        {catalog.map((item: UsagePricingItem) => {
          const isEditing: boolean = editingKey === item.key;
          const r = item.rate;
          return (
            <div key={item.key} className="us-pricing-row">
              <div className="us-pricing-main">
                <span className="us-pricing-title">
                  <b>{item.title}</b>
                  <code>{item.key}</code>
                  <span className={`us-badge src-${item.source}`}>
                    {item.source === 'custom' ? '自定义' : item.source === 'builtin' ? '内置参考' : '未设单价'}
                  </span>
                </span>
                <span className="us-pricing-vals">
                  {r ? (
                    <>
                      输入 <b>${r.input}</b> · 缓存 <b>${r.cache_read}</b> · 写入 <b>${r.cache_write}</b> · 输出 <b>${r.output}</b>
                    </>
                  ) : (
                    <span className="muted">未配置单价（不计入费用合计）</span>
                  )}
                </span>
                <span className="us-pricing-acts">
                  <button type="button" disabled={busy} onClick={() => (isEditing ? setEditingKey('') : startEdit(item))}>
                    {isEditing ? '取消' : r ? '改单价' : '设单价'}
                  </button>
                  {item.source === 'custom' ? (
                    <button type="button" className="ghost" disabled={busy} title="恢复内置默认单价" onClick={() => void resetRate(item.key)}>
                      <RotateCcw size={12} />
                      <span>默认</span>
                    </button>
                  ) : null}
                </span>
              </div>
              {isEditing ? (
                <div className="us-pricing-form">
                  <label>
                    <span>输入 ($/1M)</span>
                    <input type="number" step="0.01" min="0" value={inp} onChange={(e) => setInp(e.target.value)} placeholder="如 2.5" />
                  </label>
                  <label>
                    <span>缓存命中 ($/1M)</span>
                    <input type="number" step="0.01" min="0" value={cRead} onChange={(e) => setCRead(e.target.value)} placeholder="默认输入的 10%" />
                  </label>
                  <label>
                    <span>缓存写入 ($/1M)</span>
                    <input type="number" step="0.01" min="0" value={cWrite} onChange={(e) => setCWrite(e.target.value)} placeholder="默认同输入" />
                  </label>
                  <label>
                    <span>输出 ($/1M)</span>
                    <input type="number" step="0.01" min="0" value={out} onChange={(e) => setOut(e.target.value)} placeholder="如 10" />
                  </label>
                  <button type="button" className="save" disabled={busy || inp.trim() === '' || out.trim() === ''} onClick={() => void saveRate(item.key)}>
                    保存单价
                  </button>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </section>
  );
};

/** 资源占比与费用明细列表（对标 magpie：彩色点、标题、费用/Token/任务一致性占比条与速率首字停住明细） */
const BreakdownSection: React.FC<{
  span: UsageSpan;
  activeProvider?: UsageBreakdownRow;
  onClearProvider?: () => void;
  onSelectProvider?: (key: string) => void;
  dimension: UsageDimension;
  onDimension: (dim: UsageDimension) => void;
  metric: UsageMetric;
  hasCostData: boolean;
}> = ({ span, activeProvider, onClearProvider, onSelectProvider, dimension, onDimension, metric, hasCostData }) => {
  const models: UsageBreakdownRow[] = activeProvider ? (activeProvider.models ?? []) : (span.models ?? []);
  const providers: UsageBreakdownRow[] = span.providers ?? [];
  const harnesses: UsageBreakdownRow[] = span.harness_details?.length
    ? span.harness_details
    : legacyHarnessToBreakdown(span.harnesses);

  const effectiveDim: UsageDimension = activeProvider ? 'model' : dimension;
  const rawRows: UsageBreakdownRow[] =
    effectiveDim === 'model' && (activeProvider || models.length)
      ? models
      : effectiveDim === 'provider' && providers.length
        ? providers
        : harnesses;

  const totalCost: number = activeProvider ? activeProvider.cost_usd : (span.cost_usd ?? 0);
  const totalTokens: number = activeProvider ? activeProvider.tokens : span.tokens;
  const totalTasks: number = activeProvider ? activeProvider.tasks : span.tasks;
  const effectiveMetric: UsageMetric = metric === 'cost' && !(hasCostData && totalCost > 0) ? 'tokens' : metric;

  const shown: UsageBreakdownRow[] = useMemo(() => {
    const filtered: UsageBreakdownRow[] = rawRows.filter((r: UsageBreakdownRow) => r.tasks > 0 || r.tokens > 0);
    return [...filtered].sort((a: UsageBreakdownRow, b: UsageBreakdownRow) => {
      const diff: number = rowMetricValue(b, effectiveMetric) - rowMetricValue(a, effectiveMetric);
      if (diff !== 0) return diff;
      if (b.cost_usd !== a.cost_usd) return b.cost_usd - a.cost_usd;
      if (b.tokens !== a.tokens) return b.tokens - a.tokens;
      return b.tasks - a.tasks;
    });
  }, [rawRows, effectiveMetric]);

  const maxVal: number = Math.max(
    1e-9,
    ...shown.map((r: UsageBreakdownRow) => rowMetricValue(r, effectiveMetric)),
  );

  const canSwitchDim: boolean = !activeProvider && (models.length > 0 || providers.length > 0);

  return (
    <section className="us-bd">
      <div className="us-bd-head">
        {activeProvider ? (
          <>
            <h2 className="us-sec" style={{ margin: 0 }}>
              {activeProvider.title} · 各模型{models.length ? ` (${models.length})` : ''}
            </h2>
            {onClearProvider ? (
              <button type="button" className="us-price-btn" style={{ marginLeft: 'auto' }} onClick={onClearProvider}>
                查看全部渠道
              </button>
            ) : null}
          </>
        ) : canSwitchDim ? (
          <div className="us-seg" role="tablist" aria-label="分组维度">
            <button type="button" role="tab" aria-selected={dimension === 'model'} aria-pressed={dimension === 'model'} onClick={() => onDimension('model')}>
              按模型{models.length ? ` (${models.length})` : ''}
            </button>
            <button type="button" role="tab" aria-selected={dimension === 'provider'} aria-pressed={dimension === 'provider'} onClick={() => onDimension('provider')}>
              按渠道{providers.length ? ` (${providers.length})` : ''}
            </button>
            <button type="button" role="tab" aria-selected={dimension === 'harness'} aria-pressed={dimension === 'harness'} onClick={() => onDimension('harness')}>
              按 Harness{harnesses.length ? ` (${harnesses.length})` : ''}
            </button>
          </div>
        ) : (
          <h2 className="us-sec" style={{ margin: 0 }}>各 Harness</h2>
        )}
      </div>

      {shown.length === 0 ? (
        <p className="us-note">所选时间段没有任务记录。</p>
      ) : (
        <div className="us-rank-list">
          {shown.map((r: UsageBreakdownRow, idx: number) => {
            const color: string = rankDotColor(idx);
            const barVal: number = rowMetricValue(r, effectiveMetric);
            const widthPct: number = barVal > 0 ? Math.max(1.5, (barVal / maxVal) * 100) : 0;
            const cPct: number | null = cachePct(r);
            const tokShareStr: string = totalTokens > 0 ? share(r.tokens, totalTokens) : '0%';
            const costShareStr: string = totalCost > 0 && r.cost_usd > 0 ? share(r.cost_usd, totalCost) : '';
            const taskShareStr: string = totalTasks > 0 ? share(r.tasks, totalTasks) : '0%';
            const clickableProvider: boolean = !activeProvider && effectiveDim === 'provider' && Boolean(onSelectProvider) && providers.length > 1;

            return (
              <div key={r.key} className="us-rank-item">
                <div className="us-rank-top">
                  <span className="us-rank-name">
                    <i className="us-dot" style={{ background: color }} aria-hidden />
                    {clickableProvider ? (
                      <button
                        type="button"
                        title={`筛选 ${r.title} 查看其下模型明细`}
                        style={{ border: 0, background: 'transparent', padding: 0, font: 'inherit', color: 'inherit', cursor: 'pointer', textAlign: 'left' }}
                        onClick={() => onSelectProvider?.(r.key)}
                      >
                        <b>{r.title}</b>
                      </button>
                    ) : (
                      <b title={r.key}>{r.title}</b>
                    )}
                    {r.price_source === 'custom' ? <span className="us-badge src-custom">自定义价</span> : null}
                    {r.price_source === 'unpriced' && r.tokens > 0 ? <span className="us-badge src-unpriced">未设单价</span> : null}
                  </span>
                  <span className="us-rank-right">
                    {effectiveMetric === 'cost' ? (
                      <>
                        <b className="cost">{costText(r.cost_usd, false, r.unpriced)}</b>
                        {costShareStr ? <span className="pct">{costShareStr}</span> : null}
                      </>
                    ) : effectiveMetric === 'tasks' ? (
                      <>
                        <b>{r.tasks.toLocaleString('en-US')} 次</b>
                        <span className="pct">{taskShareStr}</span>
                      </>
                    ) : (
                      <>
                        <b>{tokText(r.tokens)}</b>
                        <span className="pct">{tokShareStr}</span>
                      </>
                    )}
                  </span>
                </div>
                <div className="us-rank-bar" aria-hidden>
                  <i style={{ width: `${widthPct}%`, background: color }} />
                </div>
                <div className="us-rank-sub">
                  {effectiveMetric !== 'cost' && hasCostData && (r.cost_usd > 0 || r.unpriced > 0) ? (
                    <span>
                      {costText(r.cost_usd, true, r.unpriced)}
                      {costShareStr ? `（${costShareStr}）` : ''}
                    </span>
                  ) : null}
                  {effectiveMetric !== 'tasks' ? (
                    <span>{r.tasks.toLocaleString('en-US')} 个任务（{taskShareStr}）</span>
                  ) : null}
                  {effectiveMetric !== 'tokens' ? (
                    <span>
                      {r.untracked === r.tasks && r.tokens === 0
                        ? 'token 无记录'
                        : `${tokText(r.tokens)} token（${tokShareStr}）`}
                    </span>
                  ) : r.untracked === r.tasks && r.tokens === 0 ? (
                    <span>token 无记录</span>
                  ) : null}
                  {cPct !== null ? <span>缓存命中 {cPct}%</span> : null}
                  {r.tps !== null ? (
                    <span>
                      {r.tps} token/秒{r.timed_tasks > 0 ? ` · ${r.timed_tasks.toLocaleString('en-US')} 次计时` : ''}
                    </span>
                  ) : null}
                  {r.ttft_s !== null ? <span>首字 {r.ttft_s} 秒</span> : null}
                  {r.stopped > 0 ? <span className="warn">{r.stopped.toLocaleString('en-US')} 次停住</span> : null}
                  {r.retried_ok > 0 ? <span>{r.retried_ok.toLocaleString('en-US')} 次重试后做完</span> : null}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};

/** 每天一行，新的在上；点一行，图上那根亮 */
const DayTable: React.FC<{
  days: UsageDay[];
  today: string;
  picked: string | null;
  onPick: (date: string) => void;
  hasCost: boolean;
}> = ({ days, today, picked, onPick, hasCost }) => (
  <table className="us-table">
    <thead>
      <tr>
        <th>日期</th>
        <th>token</th>
        {hasCost ? <th>估算费用</th> : null}
        <th>任务</th>
        <th>话题</th>
        <th>缓存命中</th>
      </tr>
    </thead>
    <tbody>
      {[...days].reverse().map((d: UsageDay, i: number, all: UsageDay[]) => {
        const pct: number | null = cachePct(d);
        const wk: boolean = all.length > 7 && i > 0 && weekdayOf(d.date) === 0;
        const dayCost: number = d.cost_usd ?? 0;
        return (
          <tr key={d.date} id={`usage-${d.date}`} className={`${d.date === picked ? 'on' : ''}${wk ? ' wk' : ''}`} onClick={() => onPick(d.date)}>
            <td>{dayWords(d.date)}{d.date === today ? <span className="today">今天</span> : null}</td>
            <td className={d.tokens ? 'tok' : 'zero'}>{tokText(d.tokens)}</td>
            {hasCost ? (
              <td className={dayCost > 0 ? 'tok' : 'zero'}>
                {dayCost > 0 ? costText(dayCost, true, d.unpriced ?? 0) : d.unpriced ? '未设单价' : '—'}
              </td>
            ) : null}
            <td className={d.tasks ? '' : 'zero'}>{d.tasks}</td>
            <td className={d.topics ? '' : 'zero'}>{d.topics}</td>
            <td className={pct === null ? 'zero' : ''}>{pct === null ? '—' : `${pct}%`}</td>
          </tr>
        );
      })}
    </tbody>
  </table>
);

const Body: React.FC<{
  u: UsageResponse;
  n: number;
  desktop: boolean;
  providerFilter: string;
  onProviderFilter: (key: string) => void;
  metric: UsageMetric;
  onMetric: (m: UsageMetric) => void;
  dimension: UsageDimension;
  onDimension: (d: UsageDimension) => void;
}> = ({ u, n, desktop, providerFilter, onProviderFilter, metric, onMetric, dimension, onDimension }) => {
  const [picked, setPicked] = useState<string | null>(null);
  const rawDays: UsageDay[] = shownDays(u, n);
  const fullSpan = spanOf(u, n);
  const days: UsageDay[] = useMemo(() => filterDaysByProvider(rawDays, providerFilter), [rawDays, providerFilter]);

  // 选中单个渠道时用该渠道的汇总数字，否则用整段精确数字
  const activeProvider: UsageBreakdownRow | undefined =
    providerFilter !== 'all'
      ? (fullSpan.providers ?? []).find((p: UsageBreakdownRow) => p.key === providerFilter)
      : undefined;

  const shownTokens: number = activeProvider ? activeProvider.tokens : fullSpan.tokens;
  const shownInput: number = activeProvider ? activeProvider.input : fullSpan.input;
  const shownCache: number = activeProvider ? activeProvider.cache : fullSpan.cache;
  const shownCacheWrite: number = activeProvider ? activeProvider.cache_write : (fullSpan.cache_write ?? 0);
  const shownOutput: number = activeProvider ? activeProvider.output : fullSpan.output;
  const shownTasks: number = activeProvider ? activeProvider.tasks : fullSpan.tasks;
  const shownCost: number = activeProvider ? activeProvider.cost_usd : (fullSpan.cost_usd ?? 0);
  const shownUnpriced: number = activeProvider ? activeProvider.unpriced : (fullSpan.unpriced ?? 0);
  const shownStopped: number = activeProvider ? activeProvider.stopped : (fullSpan.stopped ?? 0);
  const shownRetriedOk: number = activeProvider ? activeProvider.retried_ok : (fullSpan.retried_ok ?? 0);
  const shownTps: number | null = activeProvider ? activeProvider.tps : (fullSpan.tps ?? null);

  const hasCostData: boolean =
    typeof fullSpan.cost_usd === 'number' || rawDays.some((d: UsageDay) => typeof d.cost_usd === 'number');
  const chartMetric: UsageMetric = metric === 'cost' && !(hasCostData && shownCost > 0) ? 'tokens' : metric;

  const today: string = u.days[u.days.length - 1]?.date ?? '';
  const pct: number | null = cachePct({ input: shownInput, cache: shownCache });
  const uncached: number = uncachedInput({ input: shownInput, cache: shownCache, cache_write: shownCacheWrite });
  const ticks = new Set<number>(xTicks(days, desktop ? 12 : 5));
  const short: boolean = rawDays.length < n;

  // 堆叠柱状图维度与图例：选了单个渠道时按该渠道下的模型彩色堆叠；看全部渠道时与下方分组维度同步
  const stackDim: UsageDimension = activeProvider ? 'model' : dimension;
  const activeRowsForStack: UsageBreakdownRow[] = activeProvider
    ? (activeProvider.models ?? [])
    : dimension === 'model' && (fullSpan.models?.length ?? 0) > 0
      ? fullSpan.models!
      : dimension === 'provider' && (fullSpan.providers?.length ?? 0) > 0
        ? fullSpan.providers!
        : (fullSpan.harness_details ?? []);

  const stackLegend: StackedLegendItem[] = useMemo(() => {
    const sorted = [...activeRowsForStack].sort(
      (a: UsageBreakdownRow, b: UsageBreakdownRow) => rowMetricValue(b, chartMetric) - rowMetricValue(a, chartMetric),
    );
    return buildStackLegend(sorted, stackDim);
  }, [activeRowsForStack, chartMetric, stackDim]);

  const pick = (date: string): void => {
    setPicked(date);
    document.getElementById(`usage-${date}`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  };

  return (
    <>
      <div className="us-kpis">
        <div className="us-kpi">
          <span className="us-kpi-lbl">Token</span>
          <strong className="us-kpi-val">{fmtTok(shownTokens)}</strong>
          <span className="us-kpi-sub">
            未缓存 {tokText(uncached)} · 输出 {tokText(shownOutput)} · 缓存 {tokText(shownCache)}
            {shownCacheWrite > 0 ? ` · 写入 ${tokText(shownCacheWrite)}` : ''}
          </span>
        </div>
        <div className="us-kpi">
          <span className="us-kpi-lbl">任务</span>
          <strong className="us-kpi-val">{shownTasks.toLocaleString('en-US')}</strong>
          <span className="us-kpi-sub">
            {providerFilter === 'all' && fullSpan.exact ? `${fullSpan.topics} 个话题` : `日均 ${Math.round(perDay(shownTasks, Math.max(1, days.length)))}`}
            {shownStopped > 0 ? <em className="warn"> · {shownStopped.toLocaleString('en-US')} 次停住</em> : null}
            {shownRetriedOk > 0 ? ` · ${shownRetriedOk.toLocaleString('en-US')} 次重试后做完` : ''}
          </span>
        </div>
        {hasCostData ? (
          <div className="us-kpi">
            <span className="us-kpi-lbl">估算费用</span>
            <strong className="us-kpi-val cost">{costText(shownCost, true, shownUnpriced)}</strong>
            <span className="us-kpi-sub">
              {shownUnpriced > 0 ? `${shownUnpriced.toLocaleString('en-US')} 次没有单价` : '按模型参考/自定义单价'}
              {days.length > 1 && shownCost > 0 ? ` · 日均 ${costText(perDay(shownCost, days.length), true)}` : ''}
            </span>
          </div>
        ) : null}
        <div className="us-kpi">
          <span className="us-kpi-lbl">缓存命中率</span>
          <strong className="us-kpi-val">{pct === null ? '—' : `${pct}%`}</strong>
          <span className="us-kpi-sub">
            占总输入{shownTps !== null ? ` · 均速 ${shownTps} tok/s` : days.length > 1 ? ` · 日均 ${tokText(perDay(shownTokens, days.length))}` : ''}
          </span>
        </div>
      </div>

      <div className="us-chart-card">
        <div className="us-chart-head">
          <div className="us-seg" role="group" aria-label="趋势指标">
            <button type="button" aria-pressed={chartMetric === 'tokens'} onClick={() => onMetric('tokens')}>Token</button>
            {hasCostData && shownCost > 0 ? (
              <button type="button" aria-pressed={chartMetric === 'cost'} onClick={() => onMetric('cost')}>费用</button>
            ) : null}
            <button type="button" aria-pressed={chartMetric === 'tasks'} onClick={() => onMetric('tasks')}>任务</button>
          </div>
          {stackLegend.length > 0 ? (
            <div className="us-legend" aria-hidden>
              {stackLegend.map((item: StackedLegendItem) => (
                <span key={item.key} className="us-legend-item">
                  <i style={{ background: item.color }} />
                  <span>{item.title}</span>
                </span>
              ))}
            </div>
          ) : null}
        </div>
        <div className="us-chart">
          <UsageBars
            days={days}
            today={today}
            height={desktop ? 180 : 140}
            axis
            peak
            metric={chartMetric}
            dimension={stackLegend.length > 0 ? stackDim : undefined}
            legend={stackLegend}
            label={(d: UsageDay, i: number) =>
              n === 1 ? '今天' : n <= 7 ? (d.date === today ? '今天' : weekWord(d.date)) : ticks.has(i) ? mmdd(d.date) : null
            }
            picked={picked}
            onPick={pick}
            asOf={hhmm(u.at)}
            name={`最近 ${rangeLabel(n)}每天的用量，左右键看每一天，回车在下面的表里找到那天`}
          />
        </div>
      </div>

      {short && days[0] ? <p className="us-note">记录从 {mmdd(days[0].date)} 开始，之前的天没有数。</p> : null}

      <BreakdownSection
        span={fullSpan}
        activeProvider={activeProvider}
        onClearProvider={() => onProviderFilter('all')}
        onSelectProvider={onProviderFilter}
        dimension={dimension}
        onDimension={onDimension}
        metric={chartMetric}
        hasCostData={hasCostData}
      />

      <h2 className="us-sec">每天</h2>
      <DayTable days={days} today={today} picked={picked} onPick={setPicked} hasCost={hasCostData} />
      <p className="us-note">
        按任务开始的那天统计，含缓存命中和子任务；本地未启动的卡片不计入汇总。费用按模型的未缓存输入、缓存命中、缓存写入、输出单价（公开参考价或本机自定义价）分项估算，异构子任务模型单独按自身单价核算。
        {fullSpan.untracked ? ` 另有 ${fullSpan.untracked} 个任务没有 token 记录（如还没收到回复就停住），算在任务数里，不在 token 和费用里。` : ''}
        {u.at ? ` 更新于 ${hhmm(u.at)}。` : ''}
      </p>
    </>
  );
};

function QuotaPanel({
  resources,
  catalog,
  reload,
}: {
  resources: ResourceQuota[];
  catalog?: ResourceQuotaCatalogItem[];
  reload: () => void;
}) {
  const [managing, setManaging] = useState<boolean>(false);
  return (
    <section className="us-quota" aria-labelledby="resource-quota-title">
      <div className="us-quota-head">
        <h2 id="resource-quota-title">资源额度</h2>
        <button
          type="button"
          className={`qo-manage-btn${managing ? ' on' : ''}`}
          onClick={() => setManaging(!managing)}
        >
          <SlidersHorizontal />
          <span>{managing ? '收起管理' : '管理'}</span>
        </button>
      </div>
      <p className="us-note">账号额度包含 Covey 之外的使用（也可从右侧全局悬浮球随时查看与管理）。</p>
      <QuotaCardsContent resources={resources} catalog={catalog} managing={managing} reload={reload} layout="grid" />
    </section>
  );
}

/** 用量页：今天 / 7 / 30 / 90 天每天的 token、估算费用、任务与各模型 / 渠道 / Harness 的占比 */
const UsagePage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data: u, isLoading, refetch } = useUsage();
  const [params, setParams] = useSearchParams();
  const n: number = rangeOf(params.get('days'));
  const [providerFilter, setProviderFilter] = useState<string>('all');
  const [metric, setMetric] = useState<UsageMetric>(savedMetric);
  const [dimension, setDimension] = useState<UsageDimension>(savedDim);
  const [pricingOpen, setPricingOpen] = useState<boolean>(false);

  const choose = (days: number): void => {
    setPref(RANGE_KEY, String(days));
    setParams({ days: String(days) }, { replace: true });
  };
  const chooseMetric = (m: UsageMetric): void => {
    setMetric(m);
    setPref(METRIC_KEY, m);
  };
  const chooseDimension = (d: UsageDimension): void => {
    setDimension(d);
    setPref(DIM_KEY, d);
  };

  const span = u ? spanOf(u, n) : null;
  const days: UsageDay[] = u ? shownDays(u, n) : [];
  const providerOptions: UsageBreakdownRow[] = span?.providers ?? [];
  const effectiveProvider: string =
    providerFilter === 'all' || providerOptions.some((p: UsageBreakdownRow) => p.key === providerFilter)
      ? providerFilter
      : 'all';

  return (
    <div className="us-page">
      <Head title="用量" sub={desktop ? '用了哪些模型与渠道、各占多少、估算多少钱' : undefined} back="/" />
      <div className="scroll">
        <div className="us-col">
          {u?.resourceQuota && (
            <QuotaPanel
              resources={u.resourceQuota}
              catalog={u.resourceQuotaCatalog}
              reload={() => {
                void refetch();
              }}
            />
          )}
          <div className="us-ranges">
            <div className="us-seg" role="group" aria-label="看最近几天">
              {RANGES.map((r: number) => (
                <button key={r} type="button" aria-pressed={r === n} onClick={() => choose(r)}>
                  {rangeLabel(r)}
                </button>
              ))}
            </div>
            {providerOptions.length > 1 ? (
              <select
                className="us-select"
                aria-label="筛选资源渠道"
                value={effectiveProvider}
                onChange={(e) => setProviderFilter(e.target.value)}
              >
                <option value="all">全部渠道</option>
                {providerOptions.map((p: UsageBreakdownRow) => (
                  <option key={p.key} value={p.key}>
                    {p.title}
                  </option>
                ))}
              </select>
            ) : null}
            {span && days.length ? (
              <span className="us-when">
                {days.length === 1 ? mmdd(days[0].date) : `${mmdd(days[0].date)} – ${mmdd(days[days.length - 1].date)}`}
              </span>
            ) : null}
            {u?.pricingCatalog && u.pricingCatalog.length > 0 ? (
              <button
                type="button"
                className={`us-price-btn${pricingOpen ? ' on' : ''}`}
                onClick={() => setPricingOpen(!pricingOpen)}
              >
                <DollarSign size={13} />
                <span>{pricingOpen ? '收起单价' : '单价管理'}</span>
              </button>
            ) : null}
          </div>

          {pricingOpen && u?.pricingCatalog ? (
            <PricingManager
              catalog={u.pricingCatalog}
              onSaved={() => {
                void refetch();
              }}
            />
          ) : null}

          {u ? (
            <Body
              u={u}
              n={n}
              desktop={desktop}
              providerFilter={effectiveProvider}
              onProviderFilter={setProviderFilter}
              metric={metric}
              onMetric={chooseMetric}
              dimension={dimension}
              onDimension={chooseDimension}
            />
          ) : (
            <p className="us-empty">
              {isLoading ? (
                '正在读用量…'
              ) : (
                <>
                  Covey 还没推按天的用量：Covey 更新后一分钟内就有。
                  <br />
                  <Link to="/board">回看板</Link>
                </>
              )}
            </p>
          )}
        </div>
      </div>
    </div>
  );
};
export default UsagePage;
