import React, { useMemo, useState } from 'react';
import { MISSING, evaluate, fill, namesOf, show, truthy, type Names, type UiNode, type UiSpec, type Value } from './uiSpec';

/**
 * 智能 UI 的 ui 块（covey docs/ui.md 2.6）：回答里的组件树在本页原生画出来，输入的值存在这一块自己的状态里，
 * 指标、文字、进度、图表随输入实时重算，不发请求、不问模型（规格和表达式在 uiSpec.ts，和 Bridge 一条对一条）。
 * 飞书卡片上同一块由 Bridge 画成卡片组件、点了回调重算（covey/cards/ui_card.py）。图表是几行 SVG，不拉图表库。
 * 不开 rehype-raw，不用 dangerouslySetInnerHTML：文字都经 render（Md）或纯文本。
 */

type Render = (md: string) => React.ReactNode;
const TONES: Record<string, string> = { info: 'uib-info', success: 'uib-ok', warning: 'uib-warn', danger: 'uib-warn' };
const PALETTE = [
  'var(--cv-chart-1)',
  'var(--cv-chart-2)',
  'var(--cv-chart-3)',
  'var(--cv-chart-4)',
  'var(--cv-chart-5)',
  'var(--cv-chart-6)',
];

function numberOf(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

const Chart: React.FC<{ node: UiNode; names: Names }> = ({ node, names }) => {
  const labels: string[] = node.labels.map((l: unknown) => fill(l, names));
  const series: { name: string; values: (number | null)[] }[] = node.series.map((s: UiNode) => ({
    name: fill(s.name ?? '', names),
    values: s.values.map((v: unknown) => numberOf(typeof v === 'string' ? evaluate(v, names) : v)),
  }));
  const W = 320;
  const H = 160;
  if (node.kind === 'pie') {
    const vals: number[] = series[0].values.map((v: number | null) => Math.max(0, v ?? 0));
    const total: number = vals.reduce((a: number, b: number) => a + b, 0) || 1;
    let at = -Math.PI / 2;
    return (
      <figure className="uib-chart">
        <svg viewBox="0 0 160 160" role="img" aria-label={fill(node.title ?? '', names) || '饼图'}>
          {vals.map((v: number, i: number) => {
            if (v <= 0) return null;
            const share: number = v / total;
            const a2: number = at + share * Math.PI * 2;
            const start: number = at;
            at = a2;
            if (share >= 0.9999) {
              return (
                <circle key={i} cx={80} cy={80} r={70} fill={PALETTE[i % PALETTE.length]}>
                  <title>{`${labels[i]} ${show(series[0].values[i])}`}</title>
                </circle>
              );
            }
            const large: number = a2 - start > Math.PI ? 1 : 0;
            const d = `M80 80 L${80 + 70 * Math.cos(start)} ${80 + 70 * Math.sin(start)} A70 70 0 ${large} 1 ${80 + 70 * Math.cos(a2)} ${80 + 70 * Math.sin(a2)} Z`;
            return (
              <path key={i} d={d} fill={PALETTE[i % PALETTE.length]} stroke="var(--s1, transparent)">
                <title>{`${labels[i]} ${show(series[0].values[i])}`}</title>
              </path>
            );
          })}
        </svg>
        <figcaption>{labels.map((l: string, i: number) => `${l} ${show(series[0].values[i])}`).join(' · ')}</figcaption>
      </figure>
    );
  }
  const all: number[] = series.flatMap((s) => s.values.filter((v): v is number => v !== null));
  const top: number = Math.max(0, ...all) || 1;
  const low: number = Math.min(0, ...all);
  const y = (v: number): number => H - 18 - ((v - low) / (top - low || 1)) * (H - 28);
  const step: number = (W - 20) / labels.length;
  const barWidth: number = Math.max(2, (step * 0.7) / series.length - 2);
  return (
    <figure className="uib-chart">
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={fill(node.title ?? '', names) || '图表'}>
        <line x1={10} x2={W - 10} y1={y(0)} y2={y(0)} stroke="var(--line2)" />
        {series.map((s, k: number) => {
          if (node.kind === 'bar') {
            return s.values.map((v: number | null, i: number) =>
              v === null ? null : (
                <rect key={`${k}-${i}`} x={10 + i * step + step * 0.15 + (k * step * 0.7) / series.length} width={barWidth}
                  y={Math.min(y(v), y(0))} height={Math.abs(y(0) - y(v))} rx={2} fill={PALETTE[k % PALETTE.length]}>
                  <title>{`${labels[i]} · ${s.name} ${show(v)}`}</title>
                </rect>
              ),
            );
          }
          const segments: string[][] = [];
          let current: string[] = [];
          s.values.forEach((v: number | null, i: number) => {
            if (v === null) {
              if (current.length) segments.push(current);
              current = [];
            } else current.push(`${10 + i * step + step / 2},${y(v)}`);
          });
          if (current.length) segments.push(current);
          return (
            <g key={k}>
              {segments.map((seg: string[], m: number) =>
                seg.length > 1 ? <polyline key={m} fill="none" stroke={PALETTE[k % PALETTE.length]} strokeWidth={2} points={seg.join(' ')} /> : null,
              )}
              {s.values.map((v: number | null, i: number) =>
                v === null ? null : (
                  <circle key={i} cx={10 + i * step + step / 2} cy={y(v)} r={2.5} fill={PALETTE[k % PALETTE.length]}>
                    <title>{`${labels[i]} · ${s.name} ${show(v)}`}</title>
                  </circle>
                ),
              )}
            </g>
          );
        })}
        {labels.map((l: string, i: number) => (
          <text key={i} x={10 + i * step + step / 2} y={H - 4} textAnchor="middle" fontSize={10} fill="var(--t3)">{l}</text>
        ))}
      </svg>
      {series.length > 1 || node.title ? (
        <figcaption>{[fill(node.title ?? '', names), ...series.map((s) => s.name)].filter(Boolean).join(' · ')}</figcaption>
      ) : null}
    </figure>
  );
};

const Input: React.FC<{ node: UiNode; value: Value; names: Names; set: (v: Value) => void }> = ({ node, value, names, set }) => {
  const label: string = fill(node.label ?? '', names);
  if (node.type === 'segmented') {
    return (
      <div className="uib-field">
        {label ? <span className="uib-k">{label}</span> : null}
        <div className="uib-seg" role="radiogroup" aria-label={label || node.id}>
          {node.options.map((o: { label: string; value: Value }, i: number) => (
            <button key={i} type="button" role="radio" aria-checked={o.value === value} className={o.value === value ? 'on' : undefined} onClick={() => set(o.value)}>
              {o.label}
            </button>
          ))}
        </div>
      </div>
    );
  }
  if (node.type === 'select') {
    return (
      <label className="uib-field">
        {label ? <span className="uib-k">{label}</span> : null}
        <select value={JSON.stringify(value)} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => set(JSON.parse(e.target.value) as Value)}>
          {node.options.map((o: { label: string; value: Value }, i: number) => (
            <option key={i} value={JSON.stringify(o.value)}>{o.label}</option>
          ))}
        </select>
      </label>
    );
  }
  if (node.type === 'slider') {
    return (
      <label className="uib-field">
        <span className="uib-k">{label}<b className="uib-tab">{show(value)}</b></span>
        <input type="range" min={node.min} max={node.max} step={node.step} value={Number(value)} onChange={(e: React.ChangeEvent<HTMLInputElement>) => set(Number(e.target.value))} />
      </label>
    );
  }
  return (
    <label className="uib-switch">
      <input type="checkbox" checked={value === true} onChange={(e: React.ChangeEvent<HTMLInputElement>) => set(e.target.checked)} />
      <span>{label}</span>
    </label>
  );
};

const Node: React.FC<{ node: UiNode; names: Names; values: Names; set: (id: string, v: Value) => void; render: Render }> = ({ node, names, values, set, render }) => {
  if (node.visible_if !== undefined && !truthy(evaluate(node.visible_if, names))) return null;
  const kids = (): React.ReactNode =>
    (node.children ?? []).map((c: UiNode, i: number) => <Node key={i} node={c} names={names} values={values} set={set} render={render} />);
  switch (node.type) {
    case 'stack':
      return <div className="uib-stack">{kids()}</div>;
    case 'grid':
      return <div className="uib-grid" style={{ ['--n' as string]: String(node.columns ?? 2) } as React.CSSProperties}>{kids()}</div>;
    case 'card':
      return (
        <section className="uib-card">
          {node.title ? <div className="uib-h">{fill(node.title, names)}</div> : null}
          {kids()}
        </section>
      );
    case 'heading':
      return <div className="uib-h">{fill(node.text, names)}</div>;
    case 'text':
      return <p className="uib-text">{fill(node.text, names)}</p>;
    case 'markdown':
    case 'callout':
      return <div className={node.type === 'callout' ? 'uib-callout' : undefined}>{render(fill(node.text, names))}</div>;
    case 'metric': {
      const v = 'expr' in node ? evaluate(node.expr, names) : (node.value as Value);
      const tone = String(('tone_expr' in node ? evaluate(node.tone_expr, names) : node.tone) ?? '');
      return (
        <div className="uib-metric">
          <div className="uib-k">{fill(node.label ?? '', names)}</div>
          <div className={`uib-v ${TONES[tone] ?? ''}`}>
            {fill(node.prefix ?? '', names)}{show(v)}<span className="uib-u">{fill(node.suffix ?? '', names)}</span>
          </div>
        </div>
      );
    }
    case 'key_value':
      return (
        <dl className="uib-kv">
          {(node.items ?? []).map((it: UiNode, i: number) => (
            <div key={i}><dt>{fill(it.label ?? '', names)}</dt><dd>{show('expr' in it ? evaluate(it.expr, names) : (it.value as Value))}</dd></div>
          ))}
        </dl>
      );
    case 'progress': {
      const raw = numberOf('expr' in node ? evaluate(node.expr, names) : node.value);
      const ratio: number | null = raw === null ? null : Math.max(0, Math.min(1, raw / (node.max || 1)));
      return (
        <div className="uib-progress">
          <span className="uib-k">{fill(node.label ?? '', names)}</span>
          <div className="uib-bar"><i style={{ width: `${(ratio ?? 0) * 100}%` }} /></div>
          <span className="uib-tab">{ratio === null ? MISSING : `${Math.round(ratio * 100)}%`}</span>
        </div>
      );
    }
    case 'table':
      return (
        <div className="uib-table">
          <table>
            <thead><tr>{node.columns.map((c: unknown, i: number) => <th key={i}>{fill(typeof c === 'object' && c ? (c as UiNode).label : c, names)}</th>)}</tr></thead>
            <tbody>
              {node.rows.map((row: unknown[], r: number) => (
                <tr key={r}>{row.map((cell: unknown, i: number) => <td key={i}>{fill(cell, names)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case 'chart':
      return <Chart node={node} names={names} />;
    case 'button':
      return <a className="uib-btn" href={node.url} target="_blank" rel="noopener noreferrer">{fill(node.label ?? '打开', names)}</a>;
    default:
      return <Input node={node} value={values[node.id]} names={names} set={(v: Value) => set(node.id, v)} />;
  }
};

/** 一个 ui 块：标题、说明、组件树，输入改了就地重算 */
export const UiBlock: React.FC<{ spec: UiSpec; render: Render }> = ({ spec, render }) => {
  const [values, setValues] = useState<Names>({});
  const names: Names = useMemo(() => namesOf(spec, values), [spec, values]);
  const set = (id: string, v: Value): void => setValues((old: Names) => ({ ...old, [id]: v }));
  return (
    <section className="uib" aria-label={spec.title}>
      <div className="uib-title">{spec.title}</div>
      {spec.summary ? <div className="uib-sum">{spec.summary}</div> : null}
      <Node node={spec.root} names={names} values={names} set={set} render={render} />
    </section>
  );
};
