/* 简报里“话题和话题之间的联系”的两样界面（数据在 briefLinks.ts）：
 * - FlowView：进展区切到「脉络」时的样子（用户 11-29 定）。默认是 D 前沿优先（FrontierView）：做完的缩成一排小点，
 *   能动或卡着的条目（前沿）是醒目的卡片，下面是“接下来”和一行“再往后”；右上角「全景 ›」切到 B 紧凑整图（CompactMap）：
 *   串行的条目同一行用 → 连着，做完的是低对比小胶囊，没做完的高亮，只画传递约简后的线。看哪种只记在页面上，不进地址。
 *   两种都能悬停或点选一项：它的整条上下游主线亮起、其余压暗；点选打开上下游抽屉。
 * - FlowDrawer：上下游抽屉。上游前置 → 当前交付 → 下游解锁，关联的条目、话题点了就换成看它；顶上「打开话题」才离开简报。
 * 宽度跟着容器走（电脑、手机一样），没有横向拖动。条目一律写名字（没有短标题时截短完成标准，全文另起一行），不露编号。
 * 手机（手机端重构第 3 批）：脉络是按状态分组、能折起来的一列（PhoneFlow，每行 48px 起，点了打开上下游），不画做完的小圆点、不靠悬停；
 * 上下游抽屉换成标准的底部面板（Sheet，带把手、能往下拖关）。 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, X } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { ACT_CLS, TONE_CLS, lastWord, phaseOf, stepLine, toneWordOf, type ActionView, type Brief, type GEdge } from './briefData';
import {
  STATE_RANK, STATE_WORD, chainOf, doneOrder, edgeOnChain, flowComponents, flowItem, flowOf, frontierOf, itemState, onChain, quoteItem, relLine,
  type Flow, type FlowComponent, type FlowGraph, type FlowItem, type Focus, type Frontier, type ItemState,
} from './briefLinks';
import { listTone } from './topicText';
import { topicHref } from './lib';
import { byId, cut } from './progressData';
import { StateIcon } from './StateIcon';
import { Sheet } from './m/Sheet';
import { flowGroups, type FlowGroup } from './briefOne';

/** 话题的 T 号，无框等宽字体加 7px 状态点；给了 onPick 就是按钮（点了看它的上下游） */
export const TChip: React.FC<{ t: SnapshotTopic; onPick?: (f: Focus) => void }> = ({ t, onPick }) => {
  const cls = `bf-t short pb-s-${TONE_CLS[listTone(t)]}`;
  const title = `T${t.number} ${t.title} · ${toneWordOf(t)}`;
  const inner = <><i className="bf-tdot" aria-hidden="true" />T{t.number}</>;
  return onPick ? (
    <button type="button" className={cls} title={title} onClick={(e: React.MouseEvent) => { e.stopPropagation(); onPick({ topic: t.key }); }}>{inner}</button>
  ) : <span className={cls} title={title}>{inner}</span>;
};

/* ---- 脉络：D 前沿优先（默认）+ 全景 B ---- */
interface Line {
  e: GEdge;
  d: string;
}
interface FlowProps {
  b: Brief;
  /** 抽屉里正在看的条目（点选的），主线跟着它亮 */
  picked: string;
  onPick: (f: Focus) => void;
}

/** 悬停的（没有就点选的）条目的整条上下游主线 */
function useChain(b: Brief, picked: string): { chain: ReturnType<typeof chainOf> | null; hoverOf: (id: string) => { onMouseEnter: () => void; onMouseLeave: () => void } } {
  const [hover, setHover] = useState<string>('');
  const focus: string = hover || picked;
  const chain = useMemo(() => (focus && b.ctx.items.has(focus) ? chainOf(b, focus) : null), [b, focus]);
  const hoverOf = useCallback((id: string) => ({ onMouseEnter: () => setHover(id), onMouseLeave: () => setHover('') }), []);
  return { chain, hoverOf };
}
/** 能点的一块（卡片、胶囊、小点）：回车和空格也算点 */
const pickProps = (id: string, onPick: (f: Focus) => void) => ({
  role: 'button' as const,
  tabIndex: 0,
  onClick: () => onPick({ item: id }),
  onKeyDown: (e: React.KeyboardEvent) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onPick({ item: id }); } },
});
const actOf = (b: Brief, id: string): ActionView | undefined => b.actions.find((v: ActionView) => v.action.items.includes(id));
const actN = (b: Brief, id: string): number => actOf(b, id)?.n ?? Number.MAX_SAFE_INTEGER;

/** D 前沿优先：做完 n/N 的小点轨 → 前沿卡片 → 接下来 → 再往后 */
export const FrontierView: React.FC<FlowProps & { onPan: () => void }> = ({ b, picked, onPick, onPan }) => {
  const { chain, hoverOf } = useChain(b, picked);
  const fr: Frontier = useMemo(() => frontierOf(b), [b]);
  const done: string[] = useMemo(() => doneOrder(b), [b]);
  const dim = (id: string): string => (chain && !onChain(chain, id) ? ' dim' : '');
  const front: string[] = [...fr.front].sort((x: string, y: string) => STATE_RANK[itemState(b, x)] - STATE_RANK[itemState(b, y)] || actN(b, x) - actN(b, y) || byId(x, y));
  const card = (id: string): React.ReactNode => {
    const it: FlowItem = flowItem(b, id);
    const st: ItemState = itemState(b, id);
    const v: ActionView | undefined = actOf(b, id);
    return (
      <div key={id} className={`fd-card st-${st}${dim(id)}`} title={it.criterion} {...pickProps(id, onPick)} {...hoverOf(id)}>
        <div className="fd-top">
          <span className="fd-st">● {STATE_WORD[st]}</span>
          <b className="lbl">{it.name}</b>
          {it.topics.slice(0, 2).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}
          {it.topics.length > 2 ? <i className="fd-more">+{it.topics.length - 2}</i> : null}
        </div>
        {it.titled ? null : <div className="fd-crit">完成标准：{cut(it.criterion, 80)}</div>}
        <div className="fd-rel">{relLine(b, id)}</div>
        {it.gap ? <div className="fd-gap">缺口：{cut(it.gap, 90)}</div> : null}
        {v ? <div className="fd-act">动作「{v.action.title}」</div> : null}
      </div>
    );
  };
  return (
    <div className="fd">
      <div className="fd-done">
        <b><StateIcon k="done" size={12} /> 做完 {done.length}/{b.ctx.items.size}</b>
        {done.length ? (
          <span className="fd-dots">
            {done.map((id: string) => {
              const it: FlowItem = flowItem(b, id);
              return <span key={id} className={`fd-dot ${it.kind}${dim(id)}`} title={`${it.name} · ${it.word}`} aria-label={it.name} {...pickProps(id, onPick)} {...hoverOf(id)} />;
            })}
          </span>
        ) : null}
        {done.length ? <span className="fd-note">按完成顺序</span> : null}
        <button type="button" className="fd-pan" onClick={onPan}>全部依赖 ›</button>
      </div>
      {front.length ? (
        <>
          <div className="fd-h">当前重点 · {front.length} 项</div>
          <div className="fd-cards">{front.map(card)}</div>
        </>
      ) : <div className="fd-h">全部条目已做完</div>}
      {fr.next.length ? (
        <div className="fd-next">
          <span>↓ 接下来</span>
          {[...fr.next].sort((x: string, y: string) => actN(b, x) - actN(b, y) || byId(x, y)).map((id: string) => {
            const it: FlowItem = flowItem(b, id);
            return (
              <span key={id} className={`fd-chip${dim(id)}`} title={`${it.name} · ${relLine(b, id)}`} {...pickProps(id, onPick)} {...hoverOf(id)}>
                <span className="fd-ring" /><span className="lbl">{it.name}</span>
                {it.topics[0] ? <TChip t={it.topics[0]} /> : null}
              </span>
            );
          })}
        </div>
      ) : null}
      {fr.later.length ? (
        <div className="fd-later">后续 {fr.later.length} 项：{fr.later.slice(0, 4).map((id: string) => quoteItem(b, id, 10)).join(' → ')}{fr.later.length > 4 ? ' …' : ''}</div>
      ) : null}
    </div>
  );
};

/** 正交圆角汇流折线（左出右进）：垂直总干线合流，拐角用平滑圆弧 */
function orthoBusPath(x1: number, y1: number, busX: number, x2: number, y2: number): string {
  if (Math.abs(y2 - y1) < 1.5) return `M${x1.toFixed(1)},${y1.toFixed(1)} L${x2.toFixed(1)},${y2.toFixed(1)}`;
  const r: number = Math.min(8, Math.abs(busX - x1) * 0.48, Math.abs(x2 - busX) * 0.48, Math.abs(y2 - y1) * 0.48);
  const sy: number = y2 > y1 ? 1 : -1;
  return [
    `M${x1.toFixed(1)},${y1.toFixed(1)}`,
    `L${(busX - r).toFixed(1)},${y1.toFixed(1)}`,
    `Q${busX.toFixed(1)},${y1.toFixed(1)} ${busX.toFixed(1)},${(y1 + sy * r).toFixed(1)}`,
    `L${busX.toFixed(1)},${(y2 - sy * r).toFixed(1)}`,
    `Q${busX.toFixed(1)},${y2.toFixed(1)} ${(busX + r).toFixed(1)},${y2.toFixed(1)}`,
    `L${x2.toFixed(1)},${y2.toFixed(1)}`,
  ].join(' ');
}

/** 跨列边的底沿正交绕行折线：从源右出，经底部预留通道平滑绕到目标左侧，不斜穿中间卡片 */
function orthoDetourPath(x1: number, y1: number, outX: number, laneY: number, inX: number, x2: number, y2: number): string {
  const r1: number = Math.min(7, Math.abs(outX - x1) * 0.48, Math.abs(laneY - y1) * 0.48);
  const r2: number = Math.min(7, Math.abs(inX - outX) * 0.48, Math.abs(laneY - y1) * 0.48, Math.abs(laneY - y2) * 0.48);
  const r3: number = Math.min(7, Math.abs(x2 - inX) * 0.48, Math.abs(laneY - y2) * 0.48);
  const sy1: number = laneY > y1 ? 1 : -1;
  const sy2: number = y2 > laneY ? 1 : -1;
  return [
    `M${x1.toFixed(1)},${y1.toFixed(1)}`,
    `L${(outX - r1).toFixed(1)},${y1.toFixed(1)}`,
    `Q${outX.toFixed(1)},${y1.toFixed(1)} ${outX.toFixed(1)},${(y1 + sy1 * r1).toFixed(1)}`,
    `L${outX.toFixed(1)},${(laneY - sy1 * r2).toFixed(1)}`,
    `Q${outX.toFixed(1)},${laneY.toFixed(1)} ${(outX + r2).toFixed(1)},${laneY.toFixed(1)}`,
    `L${(inX - r2).toFixed(1)},${laneY.toFixed(1)}`,
    `Q${inX.toFixed(1)},${laneY.toFixed(1)} ${inX.toFixed(1)},${(laneY + sy2 * r2).toFixed(1)}`,
    `L${inX.toFixed(1)},${(y2 - sy2 * r3).toFixed(1)}`,
    `Q${inX.toFixed(1)},${y2.toFixed(1)} ${(inX + r3).toFixed(1)},${y2.toFixed(1)}`,
    `L${x2.toFixed(1)},${y2.toFixed(1)}`,
  ].join(' ');
}

interface PortDot {
  key: string;
  x: number;
  y: number;
  cls: string;
}

/** 单个连通子图：桌面自适应多列阶段排布（带正交汇流总干线），窄屏或超深链自动转为纵向阶段堆叠，零横向滚动 */
const ComponentGraph: React.FC<{
  comp: FlowComponent;
  b: Brief;
  chain: ReturnType<typeof chainOf> | null;
  containerW: number;
  onPick: (f: Focus) => void;
  hoverOf: (id: string) => { onMouseEnter: () => void; onMouseLeave: () => void };
}> = ({ comp, b, chain, containerW, onPick, hoverOf }) => {
  const box = useRef<HTMLDivElement>(null);
  const nodes = useRef(new Map<string, HTMLElement>());
  const [lines, setLines] = useState<Line[]>([]);
  const [dots, setDots] = useState<PortDot[]>([]);
  const [svgSize, setSvgSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const finished = useCallback((id: string): boolean => ['done', 'gone'].includes(itemState(b, id)), [b]);
  const cols: string[][] = comp.columns;
  const colIndex = useMemo(() => {
    const m = new Map<string, number>();
    cols.forEach((col: string[], ci: number) => col.forEach((id: string) => m.set(id, ci)));
    return m;
  }, [cols]);

  // 根据实测容器宽度与阶段数自动选排布：绝不撑爆容器，也不把节点挤扁
  const isWideGrid: boolean =
    cols.length <= 1
      ? true
      : cols.length === 2
        ? containerW >= 360
        : cols.length === 3
          ? containerW >= 480
          : cols.length === 4
            ? containerW >= 660
            : false;

  const hasDetour: boolean = useMemo(
    () => comp.edges.some((e: GEdge) => (colIndex.get(e.to) ?? 0) - (colIndex.get(e.from) ?? 0) >= 2),
    [comp.edges, colIndex],
  );

  const lineCls = useCallback(
    (e: GEdge): string => {
      if (chain) return edgeOnChain(chain, e) ? 'on' : 'dim';
      // 仅真正未满足且阻塞下游的边高亮；已做完的前置即使指向未完成目标也降噪为细灰线
      return !finished(e.from) && !finished(e.to) ? 'block' : 'done';
    },
    [chain, finished],
  );

  const measure = useCallback((): void => {
    const root: HTMLDivElement | null = box.current;
    if (!root || !isWideGrid) {
      setLines([]);
      setDots([]);
      return;
    }
    const r: DOMRect = root.getBoundingClientRect();
    const w: number = Math.ceil(r.width);
    const h: number = Math.ceil(r.height);
    setSvgSize((cur) => (cur.w === w && cur.h === h ? cur : { w, h }));

    interface MeasuredEdge {
      e: GEdge;
      fromCol: number;
      toCol: number;
      x1: number;
      y1: number;
      x2: number;
      y2: number;
    }
    const measured: MeasuredEdge[] = [];
    let maxNodeBottom = 0;
    for (const id of comp.nodes) {
      const nodeEl: HTMLElement | undefined = nodes.current.get(id);
      if (nodeEl) maxNodeBottom = Math.max(maxNodeBottom, nodeEl.getBoundingClientRect().bottom - r.top);
    }
    for (const e of comp.edges) {
      const a: HTMLElement | undefined = nodes.current.get(e.from);
      const z: HTMLElement | undefined = nodes.current.get(e.to);
      if (!a || !z) continue;
      const p: DOMRect = a.getBoundingClientRect();
      const q: DOMRect = z.getBoundingClientRect();
      if (q.left <= p.right + 2) continue;
      measured.push({
        e,
        fromCol: colIndex.get(e.from) ?? 0,
        toCol: colIndex.get(e.to) ?? 0,
        x1: p.right - r.left,
        y1: p.top + p.height / 2 - r.top,
        x2: q.left - r.left,
        y2: q.top + q.height / 2 - r.top,
      });
    }

    // 相邻列边按目标节点分汇流总干线（同一目标共用一根 busX，多目标在列缝内微幅分道防重叠）
    const gutterTargets = new Map<number, string[]>();
    for (const m of measured) {
      if (m.toCol - m.fromCol !== 1) continue;
      const list: string[] = gutterTargets.get(m.fromCol) ?? [];
      if (!list.includes(m.e.to)) list.push(m.e.to);
      gutterTargets.set(m.fromCol, list);
    }
    // 按目标纵坐标从上到下稳定排序分道
    for (const list of gutterTargets.values()) {
      list.sort((a: string, z: string) => {
        const ra = nodes.current.get(a)?.getBoundingClientRect();
        const rz = nodes.current.get(z)?.getBoundingClientRect();
        return (ra?.top ?? 0) - (rz?.top ?? 0);
      });
    }

    let detourIdx = 0;
    const out: Line[] = [];
    const targetDot = new Map<string, { x: number; y: number; rank: number; cls: string }>();
    const rankOf = (cls: string): number => (cls === 'on' ? 3 : cls === 'block' ? 2 : cls === 'done' ? 1 : 0);

    for (const m of measured) {
      let d: string;
      if (m.toCol - m.fromCol === 1) {
        const targets: string[] = gutterTargets.get(m.fromCol) ?? [m.e.to];
        const tIdx: number = targets.indexOf(m.e.to);
        const gutterMid: number = (m.x1 + m.x2) / 2;
        const spread: number = targets.length > 1 ? ((tIdx - (targets.length - 1) / 2) * Math.min(8, (m.x2 - m.x1 - 12) / targets.length)) : 0;
        const busX: number = gutterMid + spread;
        d = orthoBusPath(m.x1, m.y1, busX, m.x2 - 1, m.y2);
      } else {
        const laneY: number = maxNodeBottom + 10 + detourIdx * 8;
        detourIdx += 1;
        d = orthoDetourPath(m.x1, m.y1, m.x1 + 12, laneY, m.x2 - 12, m.x2 - 1, m.y2);
      }
      out.push({ e: m.e, d });
      const cls: string = lineCls(m.e);
      const rk: number = rankOf(cls);
      const prev = targetDot.get(m.e.to);
      if (!prev || rk > prev.rank) targetDot.set(m.e.to, { x: m.x2 - 1, y: m.y2, rank: rk, cls });
    }
    setLines(out);
    setDots([...targetDot.entries()].map(([key, v]) => ({ key, x: v.x, y: v.y, cls: v.cls })));
  }, [comp, colIndex, isWideGrid, lineCls]);

  useLayoutEffect(() => {
    measure();
    const raf: number = window.requestAnimationFrame(measure);
    const root: HTMLDivElement | null = box.current;
    if (!root || typeof ResizeObserver === 'undefined') return () => window.cancelAnimationFrame(raf);
    const ro = new ResizeObserver(() => measure());
    ro.observe(root);
    return () => {
      window.cancelAnimationFrame(raf);
      ro.disconnect();
    };
  }, [measure]);

  const ref = (id: string) => (el: HTMLElement | null) => {
    if (el) nodes.current.set(id, el);
    else nodes.current.delete(id);
  };

  const renderNode = (id: string): React.ReactNode => {
    const it: FlowItem = flowItem(b, id);
    const st: ItemState = itemState(b, id);
    const dim: string = chain && !onChain(chain, id) ? ' dim' : '';
    if (finished(id)) {
      return (
        <div key={id} ref={ref(id)} className={`fm-pill ${st}${dim}`} title={`${it.name} · ${it.word}`} {...pickProps(id, onPick)} {...hoverOf(id)}>
          <i />
          <span className="lbl">{it.name}</span>
        </div>
      );
    }
    return (
      <div key={id} ref={ref(id)} className={`fm-card st-${st}${dim}${chain?.self.has(id) ? ' on' : ''}`} title={it.criterion} {...pickProps(id, onPick)} {...hoverOf(id)}>
        <div className="fm-card-top">
          <i className="fm-dot" aria-hidden="true" />
          <span className="lbl">{it.name}</span>
        </div>
        <div className="fm-card-meta">
          {it.topics.slice(0, 2).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}
          <small>{STATE_WORD[st]}</small>
        </div>
      </div>
    );
  };

  const renderColumnNodes = (ids: string[]): React.ReactNode => {
    const activeIds: string[] = ids.filter((id: string) => !finished(id));
    const doneIds: string[] = ids.filter((id: string) => finished(id));
    if (!activeIds.length || !doneIds.length) return ids.map(renderNode);
    return (
      <>
        {activeIds.map(renderNode)}
        <div className="fm-col-sep"><span>已满足前置</span></div>
        {doneIds.map(renderNode)}
      </>
    );
  };

  if (!isWideGrid) {
    return (
      <div className="fm-stack" data-testid="brief-flow-stack">
        {cols.map((ids: string[], ci: number) => (
          <div key={ci} className="fm-stage">
            <div className="fm-stage-rail" aria-hidden="true">
              <span className={`fm-stage-dot${ids.some((id: string) => !finished(id)) ? ' active' : ''}`} />
              {ci < cols.length - 1 ? <span className="fm-stage-line" /> : null}
            </div>
            <div className="fm-stage-body">
              {renderColumnNodes(ids)}
            </div>
          </div>
        ))}
      </div>
    );
  }

  const colTemplate: string = cols
    .map((ids: string[]) => (ids.some((id: string) => !finished(id)) ? 'minmax(0, 1.15fr)' : 'minmax(0, 0.82fr)'))
    .join(' ');
  const lineRank = (cls: string): number => (cls === 'on' ? 3 : cls === 'block' ? 2 : cls === 'done' ? 1 : 0);
  const sortedLines = [...lines].sort((a: Line, c: Line) => lineRank(lineCls(a.e)) - lineRank(lineCls(c.e)));

  return (
    <div
      className={`fm-grid${hasDetour ? ' has-detour' : ''}`}
      ref={box}
      style={{ gridTemplateColumns: colTemplate }}
      data-testid="brief-flow-grid"
    >
      <svg className="fm-lines" width={svgSize.w || undefined} height={svgSize.h || undefined} aria-hidden="true">
        {sortedLines.map(({ e, d }: Line) => <path key={`${e.from}>${e.to}`} d={d} className={lineCls(e)} />)}
        {dots.map((pt: PortDot) => <circle key={pt.key} cx={pt.x} cy={pt.y} r={2.2} className={`fm-pt ${pt.cls}`} />)}
      </svg>
      {cols.map((ids: string[], ci: number) => (
        <div key={ci} className="fm-col">
          {renderColumnNodes(ids)}
        </div>
      ))}
    </div>
  );
};

/** 全部依赖图：按连通子图分组，活跃链路置顶、已完成历史子图默认收拢；桌面多列正交汇流、窄屏纵向阶段树，彻底消除横向滚动与长距离乱线 */
export const CompactMap: React.FC<FlowProps & { onBack: () => void }> = ({ b, picked, onPick, onBack }) => {
  const { chain, hoverOf } = useChain(b, picked);
  const fg: FlowGraph = useMemo(() => flowComponents(b), [b]);
  const wrapRef = useRef<HTMLDivElement>(null);
  const [containerW, setContainerW] = useState<number>(800);
  const [showHistory, setShowHistory] = useState<boolean>(false);

  useLayoutEffect(() => {
    const el: HTMLDivElement | null = wrapRef.current;
    if (!el) return undefined;
    const sync = (): void => {
      const w: number = Math.floor(el.getBoundingClientRect().width);
      if (w > 0) setContainerW((cur: number) => (Math.abs(cur - w) <= 2 ? cur : w));
    };
    sync();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const finished = (id: string): boolean => ['done', 'gone'].includes(itemState(b, id));
  const nDone: number = [...b.ctx.items.keys()].filter(finished).length;
  const hasLinked: boolean = fg.active.length > 0 || fg.done.length > 0;
  // 全部条目都已完成时自动展开历史子图，不留空白
  const historyOpen: boolean = fg.active.length === 0 || showHistory;

  const renderLooseItem = (id: string): React.ReactNode => {
    const it: FlowItem = flowItem(b, id);
    const st: ItemState = itemState(b, id);
    const dim: string = chain && !onChain(chain, id) ? ' dim' : '';
    if (finished(id)) {
      return (
        <span key={id} className={`fm-pill ${st}${dim}`} title={`${it.name} · ${it.word}`} {...pickProps(id, onPick)} {...hoverOf(id)}>
          <i />
          <span className="lbl">{it.name}</span>
        </span>
      );
    }
    return (
      <span key={id} className={`fm-card fm-card-inline st-${st}${dim}${chain?.self.has(id) ? ' on' : ''}`} title={it.criterion} {...pickProps(id, onPick)} {...hoverOf(id)}>
        <i className="fm-dot" aria-hidden="true" />
        <span className="lbl">{it.name}</span>
        {it.topics.slice(0, 2).map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}
        <small>{STATE_WORD[st]}</small>
      </span>
    );
  };

  return (
    <div className="fm" ref={wrapRef} data-testid="brief-flow-map">
      <div className="fd-done">
        <button type="button" className="fd-back" onClick={onBack}>‹ 返回重点</button>
        <b>全部依赖 · 做完 {nDone}/{b.ctx.items.size}</b>
      </div>
      {hasLinked ? null : <div className="bo-muted bf-none">暂未配置前后依赖</div>}
      {fg.active.map((comp: FlowComponent) => (
        <ComponentGraph
          key={comp.key}
          comp={comp}
          b={b}
          chain={chain}
          containerW={containerW}
          onPick={onPick}
          hoverOf={hoverOf}
        />
      ))}
      {fg.looseActive.length ? (
        <div className="fm-loose fm-loose-active">
          <span className="fm-loosehd">独立在做</span>
          {fg.looseActive.map(renderLooseItem)}
        </div>
      ) : null}
      {fg.done.length ? (
        <div className="fm-hist" data-testid="brief-flow-history">
          {fg.active.length > 0 ? (
            <button
              type="button"
              className="fm-hist-toggle"
              aria-expanded={historyOpen}
              data-testid="brief-flow-history-toggle"
              onClick={() => setShowHistory((v: boolean) => !v)}
            >
              {historyOpen ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}
              <span>已做完的历史依赖</span>
              <em>{fg.doneItemCount} 项{fg.done.length > 1 ? ` · ${fg.done.length} 组` : ''}</em>
            </button>
          ) : null}
          {historyOpen ? (
            <div className="fm-hist-body">
              {fg.done.map((comp: FlowComponent) => (
                <ComponentGraph
                  key={comp.key}
                  comp={comp}
                  b={b}
                  chain={chain}
                  containerW={containerW}
                  onPick={onPick}
                  hoverOf={hoverOf}
                />
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
      {fg.looseDone.length ? (
        <div className="fm-loose" data-testid="brief-flow-loose">
          <span className="fm-loosehd">没有先后的</span>
          {fg.looseDone.map(renderLooseItem)}
        </div>
      ) : null}
    </div>
  );
};

/** 进展区的「脉络」：默认前沿，一键切全景；看哪种只记在页面上（换专项时整页重建，回到前沿） */
export const FlowView: React.FC<FlowProps> = (props: FlowProps) => {
  const [pan, setPan] = useState<boolean>(false);
  if (!props.b.ctx.items.size) return <div className="bo-muted bf-none">负责人还没写目标检查表，脉络里没有可排的条目</div>;
  return pan ? <CompactMap {...props} onBack={() => setPan(false)} /> : <FrontierView {...props} onPan={() => setPan(true)} />;
};

/* ---- 手机的脉络：按状态分组的阶段列表 ---- */
export const PhoneFlow: React.FC<{ b: Brief; onPick: (f: Focus) => void }> = ({ b, onPick }) => {
  const groups: FlowGroup[] = useMemo(() => flowGroups(b), [b]);
  const [shut, setShut] = useState<Set<ItemState>>(() => new Set<ItemState>(['done', 'gone']));
  if (!b.ctx.items.size) return <div className="bo-muted bf-none">负责人还没写目标检查表，脉络里没有可排的条目</div>;
  const toggle = (st: ItemState): void => setShut((prev: Set<ItemState>) => {
    const next = new Set<ItemState>(prev);
    if (next.has(st)) next.delete(st);
    else next.add(st);
    return next;
  });
  return (
    <div className="pf" data-testid="brief-phone-flow">
      {groups.map((g: FlowGroup) => {
        const open: boolean = !shut.has(g.state);
        return (
          <section key={g.state} className={`pf-g st-${g.state}`}>
            <button type="button" className="pf-gh" aria-expanded={open} onClick={() => toggle(g.state)}>
              {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
              <b>{STATE_WORD[g.state]}</b>
              <em>{g.ids.length}</em>
            </button>
            {open ? g.ids.map((id: string) => {
              const it: FlowItem = flowItem(b, id);
              const ts: string = it.topics.slice(0, 2).map((t: SnapshotTopic) => `T${t.number}`).join('、') + (it.topics.length > 2 ? ` 等 ${it.topics.length} 个` : '');
              return (
                <button key={id} type="button" className="pf-it" onClick={() => onPick({ item: id })}>
                  <span className={`pf-ic pb-k-${it.kind}`} aria-hidden="true"><StateIcon k={it.kind} size={12} /></span>
                  <span className="pf-tx">
                    <b>{it.name}</b>
                    <small>{[ts, g.state === 'done' ? '' : relLine(b, id)].filter(Boolean).join(' · ')}</small>
                  </span>
                  <ChevronRight className="pf-chev" aria-hidden="true" />
                </button>
              );
            }) : null}
          </section>
        );
      })}
    </div>
  );
};

/* ---- 上下游抽屉 ---- */
const ItemRow: React.FC<{ it: FlowItem; onPick: (f: Focus) => void; current?: boolean }> = ({ it, onPick, current }) => (
  <div className={`bf-it pb-k-${it.kind}${current ? ' cur' : ''}`}>
    <button type="button" className="bf-itn" onClick={() => onPick({ item: it.id })} disabled={current}>
      <span className="bf-ic"><StateIcon k={it.kind} size={11} /></span>
      <span>{it.name}</span>
      <em>{it.word}</em>
    </button>
    {current && !it.titled && it.criterion ? <small>完成标准：{cut(it.criterion, 200)}</small> : null}
    {it.gap && current ? <small>缺口：{cut(it.gap, 120)}</small> : null}
    {it.topics.length ? <span className="bf-ts">{it.topics.map((t: SnapshotTopic) => <TChip key={t.key} t={t} onPick={onPick} />)}</span> : null}
  </div>
);

export const FlowDrawer: React.FC<{ b: Brief; focus: Focus; onPick: (f: Focus) => void; onClose: () => void; sheet?: boolean }> = ({ b, focus, onPick, onClose, sheet }) => {
  const f: Flow = useMemo(() => flowOf(b, focus), [b, focus]);
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (sheet) return undefined;
    const key = (e: KeyboardEvent): void => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  }, [onClose, sheet]);
  useEffect(() => { panel.current?.focus(); }, [focus]);
  const t: SnapshotTopic | undefined = f.topic;
  const now: string = t ? [stepLine(t), phaseOf(t)].filter(Boolean).join(' · ') || lastWord(t) : '';
  const sections = (
    <>
      <section className="bf-sec">
        <h4>前置依赖</h4>
        {f.up.length ? f.up.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} />) : <p className="bo-muted">{f.self.length ? '无前置依赖' : '—'}</p>}
        {f.upMore ? <p className="bo-muted">更上游还有 {f.upMore} 项</p> : null}
      </section>
      <section className="bf-sec cur">
        <h4>当前目标</h4>
        {f.self.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} current={!t || f.self.length === 1} />)}
        {t && !f.self.length ? <p className="bo-muted">该话题暂未关联检查表条目</p> : null}
        {f.acts.length ? (
          <p className="bf-acts">动作：{f.acts.map((a, i: number) => <span key={i} className={`pb-s-${ACT_CLS[a.state]}`}>「{a.title}」<em>{a.word}</em></span>)}</p>
        ) : null}
        {t && now ? <p className="bf-now">{cut(now, 120)}</p> : null}
      </section>
      <section className="bf-sec">
        <h4>后续影响</h4>
        {f.down.length ? f.down.map((it: FlowItem) => <ItemRow key={it.id} it={it} onPick={onPick} />) : <p className="bo-muted">{f.self.length ? '无后续依赖' : '—'}</p>}
        {f.downMore ? <p className="bo-muted">后续还有 {f.downMore} 项</p> : null}
      </section>
    </>
  );
  // 手机：标准底部面板，标题是这一项（话题写 T 号和名字），「打开话题」在面板最上面整行；里面点关联的条目、话题就换成看它
  if (sheet) {
    const title: string = t ? `T${t.number} ${t.title}` : f.item ? f.item.name : '找不到这一项';
    return (
      <Sheet open onClose={onClose} title={title} className="bf-sheet">
        <p className="bf-sw">{t ? toneWordOf(t) : f.item?.word ?? ''}</p>
        {t ? <Link className="btn pri bf-open" to={topicHref(t)}>打开话题</Link> : null}
        {sections}
      </Sheet>
    );
  }
  return (
    <div className="bf-scrim" onClick={onClose} role="presentation">
      <aside className="bf-drawer" ref={panel} tabIndex={-1} role="dialog" aria-label="上下游" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <header className="bf-dh">
          <span className="bf-dt">
            {t ? <><TChip t={t} /> <b>{t.title}</b><small>{toneWordOf(t)}</small></> : f.item ? <><b>{f.item.name}</b><small>{f.item.word}</small></> : <b>找不到这一项</b>}
          </span>
          {t ? <Link className="btn sm pri" to={topicHref(t)}>打开话题</Link> : null}
          <button type="button" className="btn sm" onClick={onClose} aria-label="关上"><X size={14} aria-hidden="true" /></button>
        </header>
        {sections}
      </aside>
    </div>
  );
};
