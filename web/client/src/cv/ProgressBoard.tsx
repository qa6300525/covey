import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import type { ProgressNode } from '@shared/projectProgress';
import { fetchProjectProgress } from '@client/src/api/workbench';
import { CARD_H, CARD_W, difference, matchesAttempt, progressLayout } from './progressGraph';
import { shortTime } from '@client/src/lib/workbench-format';

type Pick = (id: string) => void;
const EMPTY: ProgressNode[] = [];
function VersionMap({ nodes, selected, pick }: { nodes: ProgressNode[]; selected: string; pick: Pick }) {
  const scroll = useRef<HTMLDivElement>(null);
  const layout = useMemo(() => progressLayout(nodes), [nodes]);
  const marker = React.useId().replace(/:/g, '');
  useLayoutEffect(() => {
    const box = scroll.current;
    const at = layout.positions.get(selected);
    if (!at || !box) return;
    box.scrollLeft = at.x - (box.clientWidth - CARD_W) / 2;
    box.scrollTop = at.y - (box.clientHeight - CARD_H) / 2;
  }, [layout, selected]);
  return (
    <div className="pg-map" ref={scroll} aria-label="版本关系">
      <div style={{ position: 'relative', width: layout.width, height: layout.height }}>
        <svg width={layout.width} height={layout.height} aria-hidden="true">
          <defs><marker id={marker} markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <path d="M0 0L6 3L0 6" fill="currentColor" />
          </marker></defs>
          {layout.edges.map((e) => <path key={`${e.id}-${e.to}`} d={e.path} fill="none" stroke="currentColor"
            strokeDasharray={{ 演进: '', 沿用: '5 3', 回退: '8 3 2 3', 另试: '2 3' }[e.kind]}
            opacity={e.id === selected || e.to === selected ? 1 : 0.36} strokeWidth="1.6" markerEnd={`url(#${marker})`} />)}
        </svg>
        {nodes.map((n) => {
          const pos = layout.positions.get(n.id)!;
          return <button type="button" key={n.id} className="pg-node" data-current={n.choice === '采用'} aria-pressed={selected === n.id}
            style={{ left: pos.x, top: pos.y, width: CARD_W, height: CARD_H }} onClick={() => pick(n.id)}>
            <strong>{n.title}</strong><small>{n.choice} · {n.group}</small></button>;
        })}
      </div>
    </div>
  );
}

function Detail({ n, index, pick, number }: { n: ProgressNode; index: Map<string, ProgressNode>; pick: Pick; number?: number | null }) {
  const [compare, setCompare] = useState<string>();
  const others = [...index.values()].filter((r) => r.id !== n.id && r.metrics.length);
  const base = index.get(compare ?? n.parents.find((l) => index.get(l.id)?.metrics.length)?.id ?? '');
  const children = [...index.values()].filter((r) => r.parents.some((p) => p.id === n.id));
  const link = (id: string, label: string) => index.has(id)
    ? <button type="button" className="pg-jump" key={id} onClick={() => pick(id)}>{label} · {index.get(id)?.title}</button>
    : <span key={id}>{label} · 来源不可用</span>;
  return (
    <article className="pg-detail">
      <div className="pg-meta">{n.group} {n.choice} {shortTime(n.at)}</div>
      <h3>{n.title}</h3>
      <p>{n.result}</p>
      {n.reason && <p><b>取舍依据 </b>{n.reason}</p>}
      {n.next && <p><b>下一步 </b>{n.next}</p>}
      <div className="pg-evidence">
        <Link to={`/topics/${encodeURIComponent(n.topic_key)}${n.seq ? `?seq=${n.seq}` : ''}`}>
          {number ? `T${number}` : '话题'} · #{n.job_id} ↗ {n.seq ? '原轮次' : '查看话题'}
        </Link> {n.evidence}
      </div>
      {n.metrics.length ? <section>
        <h4>指标与口径</h4>
        {others.length ? <select value={base?.id || ''} onChange={(e) => setCompare(e.target.value)} aria-label="选择对照">
          <option value="">选择对照</option>
          {others.map((r) => <option key={r.id} value={r.id}>{r.title} · #{r.job_id}</option>)}
        </select> : null}
        {n.metrics.map((m) => {
          const other = base?.metrics.find((v) => v.name === m.name);
          return <p key={m.name}><b>{m.name} {m.value}{m.unit}</b> · {m.basis}
            {other ? <><br />对照 {other.value}{other.unit} · {other.basis} · {difference(m, other)}</> : base ? ' · 对照无此项' : ''}</p>;
        })}
      </section> : null}
      <section>
        <h4>来源与去向</h4>
        {!n.parents.length ? <p>尚未确认来源</p> : null}
        {n.parents.map((l) => <div key={l.id}>{link(l.id, l.kind)} {l.part}</div>)}
        {children.map((r) => link(r.id, '后续'))}
        {n.corrects ? link(n.corrects, '更正了') : null}
        {[...index.values()].filter((r) => r.corrects === n.id).map((r) => link(r.id, '更正见'))}
      </section>
      {n.history.length ? <details>
        <summary>负责人历次取舍 · {n.history.length} / {n.history_count}</summary>
        {n.history.slice().reverse().map((d, i) => <p key={i}>
          {shortTime(d.at)} · 负责人 #{d.job_id} · {d.choice}<br />{d.reason} {d.next}
          {d.parents.map((l) => <span key={l.id}><br />{l.kind} · {index.get(l.id)?.title || '来源不可用'} · {l.part}</span>)}
        </p>)}
      </details> : null}
    </article>
  );
}

interface Props {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  initial: string;
  close: () => void;
  standalone?: boolean;
}
export default function ProgressBoard({ p, topics, initial, close, standalone }: Props) {
  const s = p.progress_summary!;
  const { data, isError, refetch } = useQuery({
    queryKey: ['project-progress', p.key, s.revision], queryFn: () => fetchProjectProgress(p.key),
    staleTime: 60_000, retry: 1,
  });
  const nodes = data?.nodes ?? EMPTY;
  const [selected, setSelected] = useState(initial);
  const [search, setSearch] = useState('');
  const [group, setGroup] = useState('');
  const index = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
  const numbers = useMemo(() => new Map(topics.map((t) => [t.key, t.number])), [topics]);
  const num = (n: ProgressNode) => numbers.get(n.topic_key);
  const groups = [...new Set(nodes.map((n) => n.group))];
  const matched = useMemo(() => group || search.trim()
    ? nodes.filter((n) => (!group || n.group === group) && matchesAttempt(n, search, numbers.get(n.topic_key)))
    : nodes, [group, nodes, numbers, search]);
  const target = selected === 'next'
    ? matched.filter((n) => n.next === s.next).sort((a, b) => (b.history.at(-1)?.at ?? 0) - (a.history.at(-1)?.at ?? 0))[0]
    : matched.find((n) => n.id === selected);
  const node = target ?? matched.find((n) => n.id === s.current?.id) ?? matched[0];
  const detail = useRef<HTMLDivElement>(null);
  useEffect(() => { if (detail.current) detail.current.scrollTop = 0; }, [node?.id]);
  const pick = (id: string) => { setSearch(''); setGroup(''); setSelected(id); };
  return (
    <div className={`pg-board${standalone ? ' pg-full' : ''}`} onKeyDown={(e) => { if (e.key === 'Escape') close(); }}>
      <div className="pg-filter">
        <input type="search" placeholder="查版本、话题或理由" aria-label="查版本、话题或理由" value={search} onChange={(e) => setSearch(e.target.value)} />
        <select value={group} onChange={(e) => setGroup(e.target.value)} aria-label="按路线看">
          <option value="">全部路线</option>{groups.map((g) => <option key={g}>{g}</option>)}
        </select>
        <span>{matched.length}/{s.total}</span>
        {standalone ? <button type="button" className="btn sm" onClick={close}>话题全图</button> : null}
      </div>
      {isError ? <button type="button" className="btn" onClick={() => void refetch()}>读取进展失败，点此重试</button>
        : !data ? <p role="status">读取进展…</p>
          : selected === 'next' && !target && !group && !search ? <p role="status">该安排的来源不在本次同步范围内。可按话题或版本查找相关尝试。</p>
            : !node ? <p role="status">{nodes.length ? '没有匹配的尝试' : s.total ? '来源不可用，等待话题同步' : '暂无已核实的尝试。话题交付后，结果会显示在这里。'}</p>
            : <div className="pg-split">
              <div className="pg-diagram">
                <VersionMap nodes={matched} pick={pick} selected={node.id} />
                <div className="pg-legend">━ 演进 ┄ 沿用 ┈ 另试 ┅ 回退 {s.total > nodes.length ? `仅展示 ${nodes.length} 条可用记录` : ''}</div>
              </div>
              <div className="pg-scroll" ref={detail}><Detail key={node.id} n={node} index={index} pick={pick} number={num(node)} /></div>
            </div>}
    </div>
  );
}
