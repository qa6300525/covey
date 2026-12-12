import React, { useCallback, useEffect, useState } from 'react';
import { Link, Navigate, useLocation, useSearchParams } from 'react-router-dom';
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react';
import type { UsageDetailDay, UsageDetailResponse, UsageResponse } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useUsage, useUsageDetail } from '@client/src/hooks/use-workbench';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from './m/Sheet';
import './m/board-settings.css';
import { pref, setPref } from './lib';
import { fmtTok, shortWhen } from './format';
import { UsageBars } from './UsageBars';
import { UsageReportStudio } from './UsageReportStudio';
import { cachePct, dayWords, mmdd, perDay, tokText, weekWord, weekdayOf, xTicks } from './usageData';
import {
  GROUPS, PRESETS, boundsOf, customRange, daysIn, isGroup, isOneDay, monthGrid, paramsOf, plainDetail, presetRange, presetWord,
  rangeOf, shiftMonth, spanDays, stepDay, topModel, totalsOf, windowOf, type Bounds, type GroupKey, type Preset, type Range, type Ranked,
} from './usageRange';

const RANGE_KEY = 'usage.range';
const GROUP_KEY = 'usage.group';
/** 拆分先列几行，其余点「全部」展开 */
const FIRST_ROWS = 8;

/** 占比：不到 1% 但不是 0 的写“<1%”，不写成 0% */
const share = (part: number, total: number): string => {
  const pct: number = (part / total) * 100;
  return pct > 0 && pct < 0.5 ? '<1%' : `${Math.round(pct)}%`;
};

/** 选的日子怎么写：今天、11-21 周五、11-01 – 11-15 */
function rangeWords(r: Range, today: string): string {
  if (isOneDay(r)) return r.from === today ? `${dayWords(r.from)} · 今天` : dayWords(r.from);
  return `${mmdd(r.from)} – ${mmdd(r.to)}`;
}

/** 月历里选着的那一段：点一天是这一天，再点一天是这两天之间 */
function useCalPick(r: Range): { lo: string; hi: string; click: (d: string) => void; ym: [number, number]; go: (by: number) => void } {
  const [pick, setPick] = useState<{ a: string; z: string | null }>({ a: r.from, z: isOneDay(r) ? null : r.to });
  const [ym, setYm] = useState<[number, number]>([Number(r.to.slice(0, 4)), Number(r.to.slice(5, 7))]);
  return {
    lo: pick.z && pick.z < pick.a ? pick.z : pick.a,
    hi: pick.z && pick.z > pick.a ? pick.z : pick.a,
    click: (d: string): void => setPick(pick.z === null && d !== pick.a ? { a: pick.a, z: d } : { a: d, z: null }),
    ym,
    go: (by: number): void => setYm(shiftMonth(ym[0], ym[1], by)),
  };
}

const pickWords = (lo: string, hi: string): string => (lo === hi ? dayWords(lo) : `${mmdd(lo)} – ${mmdd(hi)} · ${spanDays(lo, hi)} 天`);

/** 月份一行和日子的格子（电脑上的浮层、手机上的底部弹层共用） */
const MonthGrid: React.FC<{ b: Bounds; c: ReturnType<typeof useCalPick> }> = ({ b, c }) => {
  const { lo, hi, click, ym, go } = c;
  const minYm: string = b.min.slice(0, 7);
  const maxYm: string = b.max.slice(0, 7);
  const at: string = `${ym[0]}-${String(ym[1]).padStart(2, '0')}`;
  return (
    <>
      <div className="us-cal-h">
        <button type="button" className="us-ico" aria-label="上个月" disabled={at <= minYm} onClick={() => go(-1)}><ChevronLeft size={16} /></button>
        <b>{ym[0]} 年 {ym[1]} 月</b>
        <button type="button" className="us-ico" aria-label="下个月" disabled={at >= maxYm} onClick={() => go(1)}><ChevronRight size={16} /></button>
      </div>
      <div className="us-cal-g" role="grid">
        {['一', '二', '三', '四', '五', '六', '日'].map((w: string) => <span key={w} className="wk">{w}</span>)}
        {monthGrid(ym[0], ym[1]).flat().map((d: string | null, i: number) => {
          if (!d) return <span key={`e${i}`} />;
          const off: boolean = d < b.min || d > b.max;
          const inside: boolean = d >= lo && d <= hi;
          const cls: string = [inside ? 'in' : '', d === lo ? 'lo' : '', d === hi ? 'hi' : '', d === b.max ? 'now' : ''].filter(Boolean).join(' ');
          return (
            <button key={d} type="button" className={cls} disabled={off} aria-pressed={inside} onClick={() => click(d)}>{Number(d.slice(8))}</button>
          );
        })}
      </div>
    </>
  );
};

/** 电脑上的月历浮层内容：「用这段日期」才换 */
const CalendarBody: React.FC<{ b: Bounds; r: Range; onDone: (r: Range) => void; onClose: () => void }> = ({ b, r, onDone, onClose }) => {
  const c = useCalPick(r);
  return (
    <>
      <MonthGrid b={b} c={c} />
      <div className="us-cal-f">
        <span>{pickWords(c.lo, c.hi)}</span>
        <button type="button" className="btn sm txt" onClick={onClose}>取消</button>
        <button type="button" className="btn sm pri" onClick={() => { const next = customRange(c.lo, c.hi, b); if (next) onDone(next); }}>用这段日期</button>
      </div>
    </>
  );
};

/** 手机上的月历：统一的底部弹层，主按钮「用这段日期」在底部一行贴左、「取消」紧跟在右，右下角空着
 * （右下角的平台浮标没点掉时也挡不到两个按钮），选着的日子写在格子下面 */
const CalendarSheet: React.FC<{ b: Bounds; r: Range; onDone: (r: Range) => void; onClose: () => void }> = ({ b, r, onDone, onClose }) => {
  const c = useCalPick(r);
  return (
    <Sheet
      open
      onClose={onClose}
      title="选日期"
      className="us-csheet"
      foot={{ primary: { label: '用这段日期', onClick: () => { const next = customRange(c.lo, c.hi, b); if (next) onDone(next); } } }}
    >
      <div className="us-cal us-cal-in">
        <MonthGrid b={b} c={c} />
        <p className="us-cal-pick" aria-live="polite">{pickWords(c.lo, c.hi)}</p>
      </div>
    </Sheet>
  );
};

/** 工具条：今天 / 7 / 30 / 90 天 / 日期（月历），右边是选的日子；一天时两边有前一天、后一天 */
const RangeBar: React.FC<{ r: Range; b: Bounds; asOf: string; onChange: (r: Range) => void }> = ({ r, b, asOf, onChange }) => {
  const [open, setOpen] = useState<boolean>(false);
  const desktop: boolean = useIsDesktop();
  const close = useCallback(() => setOpen(false), []);
  const custom: boolean = r.preset === null;
  const prev: Range | null = isOneDay(r) ? stepDay(r, -1, b) : null;
  const next: Range | null = isOneDay(r) ? stepDay(r, 1, b) : null;
  const pickBtn = (
    <button
      type="button"
      className="us-pick"
      aria-pressed={custom}
      aria-expanded={open}
      aria-label="选日期"
      onClick={!desktop ? () => setOpen(!open) : undefined}
    >
      <CalendarDays size={14} />{custom ? <span>{isOneDay(r) ? mmdd(r.from) : `${mmdd(r.from)} – ${mmdd(r.to)}`}</span> : null}
    </button>
  );
  return (
    <div className="us-ranges">
      <RouteCloseGuard open={open} onClose={close} />
      <div className="us-seg" role="group" aria-label="看哪几天">
        {PRESETS.map((p: Preset) => (
          <button key={String(p)} type="button" aria-pressed={r.preset === p} onClick={() => { setOpen(false); onChange(presetRange(p, b)); }}>{presetWord(p)}</button>
        ))}
        {desktop ? (
          <Popover open={open} onOpenChange={setOpen}>
            <PopoverTrigger render={pickBtn} />
            <PopoverContent side="bottom" align="start" sideOffset={8} className="us-cal w-[304px] p-3" aria-label="选日期">
              <CalendarBody
                b={b}
                r={r}
                onClose={close}
                onDone={(x: Range) => { setOpen(false); onChange(x); }}
              />
            </PopoverContent>
          </Popover>
        ) : (
          <>
            {pickBtn}
            {open ? <CalendarSheet b={b} r={r} onClose={close} onDone={(x: Range) => { setOpen(false); onChange(x); }} /> : null}
          </>
        )}
      </div>
      <span className="us-when" title={asOf ? `更新于 ${asOf}` : undefined}>
        {isOneDay(r) ? (
          <button type="button" className="us-ico" aria-label="前一天" disabled={!prev} onClick={() => prev && onChange(prev)}><ChevronLeft size={15} /></button>
        ) : null}
        <span>{rangeWords(r, b.max)}</span>
        {isOneDay(r) ? (
          <button type="button" className="us-ico" aria-label="后一天" disabled={!next} onClick={() => next && onChange(next)}><ChevronRight size={15} /></button>
        ) : null}
      </span>
    </div>
  );
};

/** 拆分的一行：名字、一根横条（占这几天 token 的多少）、token · 占比 · 任务；能点的整行是链接 */
const Row: React.FC<{ row: Ranked; max: number; total: number }> = ({ row, max, total }) => {
  const inner = (
    <>
      <span className="nm" title={row.sub ? `${row.title} · ${row.sub}` : row.title}>
        {row.label ? <i className="lb">{row.label}</i> : null}<span className="tt">{row.title}</span>{row.sub ? <em>{row.sub}</em> : null}
      </span>
      <span className="tr" aria-hidden><i style={{ width: `${max > 0 ? (row.tokens / max) * 100 : 0}%` }} /></span>
      <span className="v"><b>{tokText(row.tokens)}</b><span className="us-pc">{total > 0 ? share(row.tokens, total) : ''}</span><span className="us-n">{row.tasks} 个任务</span></span>
    </>
  );
  return row.link ? <Link className="us-row go" to={row.link}>{inner}</Link> : <div className="us-row">{inner}</div>;
};

/** 按话题 / 专项 / 模型 / Harness 拆开这几天的 token（页签，记住上次看的） */
const Breakdown: React.FC<{ d: UsageDetailResponse; days: UsageDetailDay[]; total: number; scope: string }> = ({ d, days, total, scope }) => {
  // 页签写进链接（?by=，T1253）：刷新、分享回到同一个页签；链接里没写时用这台浏览器上次看的
  const [params, setParams] = useSearchParams();
  const linked: string = params.get('by') ?? pref(GROUP_KEY, 'topic');
  const group: GroupKey = isGroup(linked) ? linked : 'topic';
  const setGroup = (key: GroupKey): void => {
    const next: URLSearchParams = new URLSearchParams(params);
    next.set('by', key);
    setParams(next, { replace: true });
  };
  const [all, setAll] = useState<boolean>(false);
  useEffect(() => setAll(false), [group, scope]);
  const g = GROUPS.find((x) => x.key === group) ?? GROUPS[0];
  const rows: Ranked[] = g.rank(d, days);
  const shown: Ranked[] = all ? rows : rows.slice(0, FIRST_ROWS);
  const max: number = Math.max(1, ...rows.map((x: Ranked) => x.tokens));
  return (
    <section className="us-break">
      <div className="us-tabs" role="tablist" aria-label="按维度查看">
        {GROUPS.map((x) => (
          <button key={x.key} type="button" role="tab" aria-selected={x.key === group} onClick={() => { setGroup(x.key); setPref(GROUP_KEY, x.key); }}>{x.word}</button>
        ))}
      </div>
      {rows.length ? (
        <div className="us-rows">
          {shown.map((row: Ranked) => <Row key={row.key} row={row} max={max} total={total} />)}
          {rows.length > FIRST_ROWS ? (
            <button type="button" className="us-all" onClick={() => setAll(!all)}>{all ? '收起' : `全部 ${rows.length} 个`}</button>
          ) : null}
        </div>
      ) : <p className="us-none">{total > 0 ? '这几天的明细尚未同步' : '没有任务'}</p>}
    </section>
  );
};

type Metric = 'tokens' | 'topics' | 'tasks';
const METRICS: { key: Metric; word: string; unit: string }[] = [
  { key: 'tokens', word: 'token', unit: 'token' }, { key: 'topics', word: '话题', unit: '个话题' }, { key: 'tasks', word: '任务', unit: '个任务' },
];

/** 每天一行，新的在上；选中的日子亮着，点一行看那一天 */
const DayTable: React.FC<{ d: UsageDetailResponse; days: UsageDetailDay[]; today: string; r: Range; detailed: boolean; onPick: (date: string) => void }> = ({ d, days, today, r, detailed, onPick }) => (
  <table className="us-table">
    <thead>
      <tr><th>日期</th><th>token</th><th>话题</th><th>任务</th>{detailed ? <th className="md">主要模型</th> : null}<th className="ch">缓存命中</th></tr>
    </thead>
    <tbody>
      {[...days].reverse().map((day: UsageDetailDay, i: number, list: UsageDetailDay[]) => {
        const pct: number | null = cachePct(day);
        const wk: boolean = list.length > 7 && i > 0 && weekdayOf(day.date) === 0;
        const on: boolean = isOneDay(r) && day.date === r.from;
        const model: string = detailed && day.tasks ? topModel(d, day) : '';
        return (
          <tr key={day.date} className={`${on ? 'on' : ''}${wk ? ' wk' : ''}`} onClick={() => onPick(day.date)}>
            <td>{dayWords(day.date)}{day.date === today ? <span className="today">今天</span> : null}</td>
            <td className={day.tokens ? 'tok' : 'zero'}>{tokText(day.tokens)}</td>
            <td className={day.topics ? '' : 'zero'}>{day.topics}</td>
            <td className={day.tasks ? '' : 'zero'}>{day.tasks}</td>
            {detailed ? <td className={`md${model ? '' : ' zero'}`}>{model || '—'}</td> : null}
            <td className={`ch${pct === null ? ' zero' : ''}`}>{pct === null ? '—' : `${pct}%`}</td>
          </tr>
        );
      })}
    </tbody>
  </table>
);

const Body: React.FC<{ d: UsageDetailResponse; detailed: boolean; u: UsageResponse | null | undefined; desktop: boolean }> = ({ d, detailed, u, desktop }) => {
  const [params, setParams] = useSearchParams();
  const [metric, setMetric] = useState<Metric>('tokens');
  const b: Bounds | null = boundsOf(d.days, d.first);
  if (!b) return null;
  const r: Range = rangeOf(params, pref(RANGE_KEY, ''), b);
  const today: string = b.max;
  const choose = (picked: Range): void => {
    // 月历里只选了今天这一天，就是「今天」那一段（按钮亮着，明天打开还是今天）
    const next: Range = picked.preset === null && isOneDay(picked) && picked.from === today ? presetRange('today', b) : picked;
    if (next.preset !== null) setPref(RANGE_KEY, String(next.preset));
    const by: string | null = params.get('by');
    setParams({ ...paramsOf(next), ...(by ? { by } : {}) }, { replace: true });
  };
  const pickDay = (date: string): void => {
    const next: Range | null = customRange(date, date, b);
    if (next) choose(date === today ? presetRange('today', b) : next);
  };
  const days: UsageDetailDay[] = daysIn(d.days, r.from, r.to);
  const win = windowOf(r, b);
  const shown: UsageDetailDay[] = daysIn(d.days, win.from, win.to);
  const span = !detailed && r.preset !== null && r.preset !== 'today' ? u?.spans.find((s) => s.days === r.preset) : undefined;
  const t = totalsOf(days, detailed, span ? span.topics : null, d.topics);
  const pct: number | null = cachePct(t);
  const one: boolean = isOneDay(r);
  const ticks = new Set<number>(xTicks(shown, desktop ? 12 : 5));
  const m = METRICS.find((x) => x.key === metric) ?? METRICS[0];
  const asOf: string = shortWhen(d.at);
  const scope: string = `${r.from}~${r.to}`;
  return (
    <>
      <RangeBar r={r} b={b} asOf={asOf} onChange={choose} />
      <div className="us-sum" title={`按任务开始日期统计，token 含缓存命中与子任务${t.untracked ? `；另有 ${t.untracked} 个任务没有 token 记录` : ''}${asOf ? `。更新于 ${asOf}` : ''}`}>
        <span className="us-big">{fmtTok(t.tokens)}<small>token</small></span>
        {!one && days.length > 1 ? <span className="us-avg">日均 {tokText(perDay(t.tokens, days.length))}</span> : null}
      </div>
      <div className="us-meta">
        {t.tasks} 个任务{t.exactTopics ? ` · ${t.topics} 个话题` : ''}{pct === null ? '' : ` · 缓存命中 ${pct}%`}
      </div>
      <div className="us-chart">
        <div className="us-mt" role="group" aria-label="切换统计指标">
          {METRICS.map((x) => <button key={x.key} type="button" aria-pressed={x.key === metric} onClick={() => setMetric(x.key)}>{x.word}</button>)}
        </div>
        <UsageBars
          days={shown}
          today={today}
          height={desktop ? 168 : 132}
          axis
          peak
          value={(day) => day[metric]}
          unit={m.unit}
          whole={metric !== 'tokens'}
          label={(day, i: number) => (shown.length <= 7 ? (day.date === today ? '今天' : weekWord(day.date)) : ticks.has(i) ? mmdd(day.date) : null)}
          picked={one ? r.from : null}
          onPick={pickDay}
          asOf={asOf}
          name={`${shown.length} 天每日${m.word}，左右键查看每天，回车只看当天`}
        />
      </div>
      {detailed ? <Breakdown d={d} days={days} total={t.tokens} scope={scope} /> : null}
      <h3 className="us-sec">每日明细</h3>
      <DayTable d={d} days={shown} today={today} r={r} detailed={detailed} onPick={pickDay} />
    </>
  );
};

/** 用量（设置左侧目录里，/settings/usage）：选哪几天（今天、7 / 30 / 90 天、月历里的一天或一段），那几天的 token、任务、话题、缓存命中，
 * 按话题 / 专项 / 模型 / Harness 拆开排，每天的柱子和表（docs/ui.md 5.4「专门去查」）。Covey 推了用量明细（v51）才有拆分，
 * 旧 Covey 只有按天的数。没有自己的页头，标题是设置页右栏的「用量」 */
export const UsagePanel: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data: detail, isLoading: detailLoading } = useUsageDetail();
  const { data: u, isLoading } = useUsage();
  // 等明细接口首次返回后再决定画完整拆分版还是按天降级版，避免先画无拆分表再插入拆分块引发首屏跳动
  const pending: boolean = detailLoading || (!detail && isLoading);
  const d: UsageDetailResponse | null = pending ? null : detail ?? (u ? plainDetail(u) : null);
  return (
    <div className="us-col us-in">
      <UsageReportStudio />
      <h3 className="us-detail-head">用量明细</h3>
      {pending ? (
        <div className="us-skel" aria-busy="true" aria-label="正在读取用量">
          <p className="us-empty">正在读取用量…</p>
        </div>
      ) : d ? <Body d={d} detailed={!!detail} u={u} desktop={desktop} /> : (
        <p className="us-empty">
          尚未收到每日用量数据：Covey 更新后通常 1 分钟内同步。<br /><Link className="btn us-back" to="/">回看板</Link>
        </p>
      )}
    </div>
  );
};

// compat(旧地址跳转，L8)：旧书签和已发出的飞书卡片、文档里的旧链接跳到新地址；retire when 不再有旧链接在流通（不看 Covey 版本：现版 Covey 生成的都是新地址），目前保留
/** 以前的 /usage（看板右栏的用量卡、旧链接）：带着参数跳到设置里的「用量」 */
const UsageMoved: React.FC = () => {
  const loc = useLocation();
  return <Navigate to={`/settings/usage${loc.search}`} replace />;
};
export default UsageMoved;
