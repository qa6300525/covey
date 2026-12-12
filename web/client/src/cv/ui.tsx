import { usePaneActive } from '@client/src/lib/keepAlive';
import React, { useEffect, useId, useRef, useState } from 'react';
import { AlertTriangle, Check, CheckCircle2, Clock, Loader2, User } from 'lucide-react';
import { useMe } from '@client/src/hooks/use-workbench';
import { STATES, type ToneKey } from './look.gen';
import './look.gen.css';

interface TickBucket {
  timer: number;
  now: number;
  listeners: Set<(now: number) => void>;
}

const tickBuckets = new Map<number, TickBucket>();

/** 当前活跃的共享时钟分桶数（按间隔去重） */
export function activeTickBucketCount(): number {
  return tickBuckets.size;
}

/** 订阅指定毫秒间隔的全局共享时钟桶：同间隔组件共用同一 timer，全部退订后自动释放 */
export function subscribeTickBucket(ms: number, listener: (now: number) => void): () => void {
  if (!Number.isFinite(ms) || ms <= 0 || typeof window === 'undefined') {
    return () => undefined;
  }
  let bucket: TickBucket | undefined = tickBuckets.get(ms);
  if (!bucket) {
    const listeners = new Set<(now: number) => void>();
    const created: TickBucket = {
      timer: 0,
      now: Date.now() / 1000,
      listeners,
    };
    created.timer = window.setInterval(() => {
      const now: number = Date.now() / 1000;
      created.now = now;
      for (const fn of created.listeners) fn(now);
    }, ms);
    tickBuckets.set(ms, created);
    bucket = created;
  }
  bucket.listeners.add(listener);
  return () => {
    const cur: TickBucket | undefined = tickBuckets.get(ms);
    if (!cur) return;
    cur.listeners.delete(listener);
    if (cur.listeners.size === 0) {
      window.clearInterval(cur.timer);
      tickBuckets.delete(ms);
    }
  };
}

/** 按间隔订阅全局共享时钟返回“现在”（秒）；ms<=0 停用定时；保活隐藏时不跑，切回可见再补一次当前时刻 */
export function useTick(ms = 1000): number {
  const [n, setN] = useState<number>(() => Date.now() / 1000);
  // 保活池里藏着的页不跑计时（lib/keepAlive.tsx）；仅从隐藏切回可见时补一下现在的时刻，首次挂载不触发二次渲染
  const live: boolean = usePaneActive();
  const wasLiveRef = useRef<boolean>(live);
  useEffect(() => {
    const wasLive: boolean = wasLiveRef.current;
    wasLiveRef.current = live;
    if (!live) return undefined;
    if (!Number.isFinite(ms) || ms <= 0) return undefined;
    if (!wasLive) setN(Date.now() / 1000);
    return subscribeTickBucket(ms, setN);
  }, [ms, live]);
  return n;
}

/** 状态点：颜色来自 look（.tone-*）；等你、停住了慢慢呼吸，可能卡住外加一圈淡环（docs/ui.md 第 9 节） */
export const Dot: React.FC<{ tone: ToneKey }> = ({ tone }) => <i className={`dot tone-${tone}`} />;

const PILL_ICON: Partial<Record<ToneKey, React.FC<{ className?: string }>>> = {
  waiting: Clock, stopped: AlertTriangle, stuck: AlertTriangle, result: CheckCircle2, running: Loader2, done: Check,
};
/** 状态胶囊 state_pill：图标加状态词，状态色 12% 底 */
export const Pill: React.FC<{ tone: ToneKey; text?: React.ReactNode; big?: boolean }> = ({ tone, text, big }) => {
  const Icon = PILL_ICON[tone];
  return (
    <span className={`pill tone-${tone}${big ? ' big' : ''}`}>
      {Icon ? <Icon className={tone === 'running' ? 'spin' : undefined} /> : <i className={`dot tone-${tone}`} />}
      {text ?? STATES[tone].word}
    </span>
  );
};

const reduced = (): boolean => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

/** 数字变化时滚到新值（300ms）；减少动态效果时直接换 */
export const RollNum: React.FC<{ value: number }> = ({ value }) => {
  const [shown, setShown] = useState<number>(value);
  const from = useRef<number>(value);
  useEffect(() => {
    const start: number = from.current;
    if (start === value || reduced()) {
      from.current = value;
      setShown(value);
      return undefined;
    }
    const t0: number = performance.now();
    let id = 0;
    const step = (t: number): void => {
      const k: number = Math.min(1, (t - t0) / 300);
      const v: number = Math.round(start + (value - start) * (1 - (1 - k) ** 3));
      setShown(v);
      from.current = v;
      if (k < 1) id = requestAnimationFrame(step);
    };
    id = requestAnimationFrame(step);
    return () => cancelAnimationFrame(id);
  }, [value]);
  return <>{shown}</>;
};

/** 结论带 conclusion_band：小标签、大字（数字等宽）、灰色补充，最后是要你做条或分段状态条。背后一块上亮下暗的真渐变，1px 细边 */
export const ConclusionBand: React.FC<{
  label: React.ReactNode;
  /** 首行右侧轻插槽（如看板准数与编号总账触发胶囊） */
  labelRight?: React.ReactNode;
  n?: number | null;
  words: React.ReactNode;
  breathe?: ToneKey | null;
  sub?: React.ReactNode;
  /** 右下角各状态的件数（夜航 v2）：是 0 的压暗，不是 0 的亮 */
  counts?: [ToneKey, number][];
  action?: React.ReactNode;
  children?: React.ReactNode;
}> = ({ label, labelRight, n, words, breathe, sub, counts, action, children }) => (
  <section className="nb-band" aria-live="polite">
    {labelRight ? (
      <div className="nb-l1-row">
        <div className="nb-l1">{label}</div>
        <div className="nb-l1-right" aria-live="off">{labelRight}</div>
      </div>
    ) : (
      <div className="nb-l1">{label}</div>
    )}
    <div className="nb-main">
      <div className="nb-left">
        <div className="nb-l2">
          {typeof n === 'number' ? <b className="nb-n"><RollNum value={n} /></b> : null}
          <span className="nb-w">{words}</span>
          {breathe ? <i className={`dot breathe tone-${breathe}`} aria-hidden /> : null}
        </div>
        {sub ? <div className="nb-l3">{sub}</div> : null}
      </div>
      {counts ? (
        <div className="nb-counts">
          {counts.map(([k, c]) => (
            <span key={k} className={`tone-${k}${c ? '' : ' zero'}`}><b><RollNum value={c} /></b><em><i />{STATES[k].word}</em></span>
          ))}
        </div>
      ) : null}
      {action ? <div className="nb-act1">{action}</div> : null}
    </div>
    {children}
  </section>
);

/** 步骤格（夜航 v2）：每步一格，做完的灰、正在做的用状态色、没到的暗；比满宽进度条更说得清“到第几步” */
export const StepCells: React.FC<{ done: number; total: number; tone?: ToneKey }> = ({ done, total, tone = 'running' }) => {
  if (total <= 0) return null;
  const n: number = Math.min(total, 12);
  const on: number = Math.round((Math.min(done, total) / total) * n);
  return (
    <span className={`nb-steps tone-${tone}`} role="img" aria-label={`步骤 ${done} / ${total}`}>
      {Array.from({ length: n }).map((_, i: number) => <i key={i} className={i < on ? 'on' : i === on && done < total ? 'cur' : ''} />)}
    </span>
  );
};

/** 要你做条 todo_bar */
export const TodoBar: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="nb-todo"><b>要你做</b><span>{children}</span></div>
);

/** 分段状态条 seg_bar：一条 6px 横条按件数分段，下面一行图例 */
export const StateBar: React.FC<{ parts: [ToneKey, number][]; legend?: boolean }> = ({ parts, legend = true }) => {
  const shown: [ToneKey, number][] = parts.filter(([, n]) => n > 0);
  if (!shown.length) return null;
  return (
    <div className="nb-seg">
      <div className="nb-segbar">
        {shown.map(([k, n]) => <i key={k} className={`tone-${k}`} style={{ flexGrow: n }} />)}
      </div>
      {legend ? (
        <div className="nb-legend">
          {shown.map(([k, n]) => (
            <span key={k} className={`tone-${k}`}><i />{n} {STATES[k].word}</span>
          ))}
        </div>
      ) : null}
    </div>
  );
};

/** 迷你折线（磁贴底部）；series 全 0 时不画 */
export const Spark: React.FC<{ series: number[]; color: string; className?: string; h?: number }> = ({ series, color, className, h = 26 }) => {
  const id: string = useId().replace(/:/gu, '');
  const max: number = Math.max(...series, 0);
  if (series.length < 2 || max <= 0) return null;
  const pts: string[] = series.map((v: number, i: number) => `${((i / (series.length - 1)) * 100).toFixed(1)},${(h - 3 - (v / max) * (h - 8)).toFixed(1)}`);
  const line = `M${pts.join(' L')}`;
  return (
    <svg className={className ?? 'sp'} viewBox={`0 0 100 ${h}`} preserveAspectRatio="none">
      <defs>
        <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity=".28" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${line} L100,${h} L0,${h} Z`} fill={`url(#${id})`} stroke="none" />
      <path d={line} fill="none" stroke={color} strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
};

/** 当前登录用户的头像：名字第一个字；取不到时是中性图标，不编名字 */
export const Avatar: React.FC<{ size?: number }> = ({ size }) => {
  const { data } = useMe();
  const name: string = data?.name ?? '';
  const style: React.CSSProperties | undefined = size ? { width: size, height: size } : undefined;
  return (
    <span className="av" style={style} title={name || undefined} aria-label={name ? `当前用户 ${name}` : '当前用户'}>
      {name ? Array.from(name)[0] : <User style={{ width: '60%', height: '60%' }} />}
    </span>
  );
};

/** 字数计数：超了变红（记忆中心和周期任务的表单共用，T1171 合并） */
export const Counter: React.FC<{ n: number; max: number }> = ({ n, max }) => <span className={`mc-count${n > max ? ' over' : ''}`}>{n}/{max}</span>;
