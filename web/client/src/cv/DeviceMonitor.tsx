import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { SettingsDeviceRow, SettingsNodeGauges, SettingsNodeTrend } from '@shared/api.interface';
import * as DM from './deviceMonitor';
import './devicemonitor.css';

/* 工作空间「本机与设备」每台机器卡里的监控图（数据约定 v50，MachineCard.tsx 画它）：CPU、内存、磁盘三张小图并排（手机上一张一行），
   每张是名字、读数、一行小字和一条近 1 小时或近 24 小时的曲线。照 Persona 的机器监控图：纵轴固定 0–100%，没记录的时段断开，
   鼠标或手指放在曲线上，三张一起读那一刻的数（左右键也能挪，Esc 收起）。纯函数在 deviceMonitor.ts。 */

const H = 40; // 曲线高
const PAD = 3; // 上下留白：100% 和 0% 的线不贴边

/** 量出曲线区的宽，按真实像素画（字和圆点不被拉伸） */
function useWidth(): [React.RefObject<HTMLDivElement>, number] {
  const box = useRef<HTMLDivElement>(null);
  const [w, setW] = useState<number>(0);
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return undefined;
    const measure = (): void => setW(Math.floor(el.clientWidth));
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [box, w];
}

interface SparkProps {
  ps: DM.Point[];
  step: number;
  hover: number | null;
  picked: DM.Point | null;
  onHover: (t: number | null) => void;
  label: string;
}

const Spark: React.FC<SparkProps> = ({ ps, step, hover, picked, onHover, label }) => {
  const [box, w] = useWidth();
  const [t0, t1] = DM.domain(ps);
  const x = (t: number): number => ((t - t0) / (t1 - t0)) * w;
  const y = (v: number): number => H - PAD - (Math.min(100, Math.max(0, v)) / 100) * (H - 2 * PAD);
  const rs: DM.Run[][] = useMemo(() => DM.runs(ps), [ps]);
  const none: boolean = DM.empty(ps);
  const move = (e: React.PointerEvent<SVGRectElement>): void => {
    const rect: DOMRect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    onHover(t0 + ((e.clientX - rect.left) / rect.width) * (t1 - t0));
  };
  const key = (e: React.KeyboardEvent<SVGSVGElement>): void => {
    if (e.key === 'Escape') { onHover(null); return; }
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    onHover(DM.stepTo(ps, hover, (e.key === 'ArrowLeft' ? -1 : 1) * (e.shiftKey ? 10 : 1)));
  };
  const hx: number | null = hover === null ? null : x(picked ? picked.t : Math.min(t1, Math.max(t0, hover)));
  return (
    <div className="dm-spark" ref={box}>
      {w > 0 ? (
        <svg width={w} height={H} style={{ width: w, height: H }} viewBox={`0 0 ${w} ${H}`} role="img" aria-label={label} tabIndex={none ? -1 : 0}
          onKeyDown={key} onBlur={() => onHover(null)}>
          <line className="dm-grid" x1={0} x2={w} y1={y(50)} y2={y(50)} shapeRendering="crispEdges" />
          <line className="dm-base" x1={0} x2={w} y1={H - 0.5} y2={H - 0.5} shapeRendering="crispEdges" />
          {rs.map((r: DM.Run[], i: number) => {
            if (r.length === 1) return <circle key={i} className="dm-one" cx={x(r[0].t)} cy={y(r[0].v)} r={1.5} />;
            const pts: string = DM.polyline(r, x, y);
            return (
              <g key={i}>
                <polygon className="dm-area" points={`${x(r[0].t).toFixed(1)},${H} ${pts} ${x(r[r.length - 1].t).toFixed(1)},${H}`} />
                <polyline className="dm-line" points={pts} />
              </g>
            );
          })}
          {hx !== null ? (
            <g pointerEvents="none">
              <line className={`dm-cross${picked ? '' : ' gap'}`} x1={hx} x2={hx} y1={0} y2={H} shapeRendering="crispEdges" />
              {picked && picked.v !== null ? <circle className="dm-pick" cx={hx} cy={y(picked.v)} r={3.5} /> : null}
            </g>
          ) : null}
          {/* 命中区是整块曲线：指到哪个时刻就读哪个时刻，不用对准 1.5px 的线；手机上竖着划照样滚页面 */}
          {none ? null : <rect className="dm-hit" x={0} y={0} width={w} height={H} onPointerMove={move} onPointerDown={move} onPointerLeave={() => onHover(null)} />}
        </svg>
      ) : null}
      {none ? <span className="dm-none">没有记录</span> : null}
    </div>
  );
};

interface TileProps {
  m: (typeof DM.METRICS)[number];
  g: SettingsNodeGauges | null;
  tr: SettingsNodeTrend | undefined;
  range: DM.Range;
  hover: number | null;
  onHover: (t: number | null) => void;
  down: boolean;
  now: number;
}

const Tile: React.FC<TileProps> = ({ m, g, tr, range, hover, onHover, down, now }) => {
  const cur: number | null = DM.valueOf(g, m.key);
  const ps: DM.Point[] = useMemo(() => DM.withNow(DM.points(tr, m.key), down ? null : g?.at, cur), [tr, m.key, down, g?.at, cur]);
  const step: number = tr?.step ?? 60;
  const picked: DM.Point | null = hover === null ? null : DM.nearest(ps, hover, step);
  const shown: number | null = hover === null ? cur : picked?.v ?? null;
  const tight: boolean = !down && DM.tight(m.key, cur); // 这张图的状态看现在的数：悬停到别的时刻也不变色
  const why: string = cur === null && hover === null ? DM.missingWhy(m.key, g) : '';
  const [sub, subMore] = DM.subParts(m.key, g);
  return (
    <div className={`dm-tile${tight ? ' tight' : ''}`} data-metric={m.key} title={m.key === 'disk' ? DM.diskTitle(g) || undefined : undefined}>
      <div className="dm-hd">
        <span className="dm-k">{m.label}</span>
        {tight && hover === null ? <span className="pill tone-waiting dm-lv">{DM.tightWord(m.key)}</span> : null /* 悬停时这里写时刻，手机上放不下两个；线照旧是橙的 */}
        {DM.whenText(hover, down, g?.at, now) ? <span className="dm-when">{DM.whenText(hover, down, g?.at, now)}</span> : null}
      </div>
      <div className={`dm-v${shown === null ? ' none' : ''}`} title={why || undefined}>{DM.pctText(shown)}</div>
      <div className="dm-sub" title={why || undefined}>
        {why ? [sub, '还没测到'].filter(Boolean).join(' · ') : <>{sub}{subMore ? <span className="dm-more">{subMore}</span> : null}</>}
      </div>
      <Spark ps={ps} step={step} hover={hover} picked={picked} onHover={onHover} label={DM.summary(m.label, range, cur, ps)} />
    </div>
  );
};

/** 一台机器的监控图：三张小图共用一个悬停时刻 */
export const DeviceMonitor: React.FC<{ r: SettingsDeviceRow; range: DM.Range; now: number }> = ({ r, range, now }) => {
  const [hover, setHover] = useState<number | null>(null);
  const node = r.node;
  if (!node) return null;
  const g: SettingsNodeGauges | null = node.now ?? null;
  const tr: SettingsNodeTrend | undefined = node.trend?.[range];
  const down: boolean = node.dot === 'down';
  return (
    <div className={`dm${down ? ' stale' : ''}`} data-testid="device-monitor" role="group" aria-label={`${r.title} 的监控`}>
      {DM.METRICS.map((m) => (
        <Tile key={m.key} m={m} g={g} tr={tr} range={range} hover={hover} onHover={setHover} down={down} now={now} />
      ))}
    </div>
  );
};
