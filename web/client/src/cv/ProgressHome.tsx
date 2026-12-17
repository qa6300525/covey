import React from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, GitMerge, Search } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import type { ProgressCard } from '@shared/projectProgress';
import { isRunning, isWaiting } from './lib';
import { SessionChip } from './SessionChip';
import './projectProgress.css';

export const ProgressBoard = React.lazy(() => import('./ProgressBoard'));

function Sources({ card }: { card: ProgressCard }) {
  const sources = card.sources;
  return (
    <>
      {sources.length ? (
        <>
          <span className="pg-parents">{sources.map((s, i) => <span key={i}>{s}</span>)}</span>
          <svg width="32" height="48" viewBox="0 0 32 48" fill="none" stroke="currentColor" aria-hidden="true">
            <path d={sources.length === 1 ? 'M0 24 H29' : 'M0 11 C22 11 9 24 24 24 H29'} />
            {sources.length > 1 ? <path d="M0 37 C22 37 9 24 24 24" strokeDasharray="3 2" /> : null}
            <path d="M24 19 L29 24 L24 29" />
          </svg>
        </>
      ) : null}
      <span className="pg-now"><strong>{card.title}</strong><small>当前采用 · {card.group}</small></span>
    </>
  );
}

interface HomeProps {
  p: SnapshotProject;
  topics: SnapshotTopic[];
  lead: SnapshotTopic;
  expanded: boolean;
  taken: Set<string>;
  open: (id?: string) => void;
}
const topicLabel = (t: SnapshotTopic) => t.number ? `T${t.number}` : t.title;
const readKey = (pid: string) => `covey:progress:${pid}`;
export function ProgressHome({ p, topics, lead, taken, expanded, open }: HomeProps) {
  const s = p.progress_summary!;
  const { current, focus } = s;
  const [read, setRead] = React.useState(() => {
    try { return localStorage.getItem(readKey(p.key)); } catch { return null; }
  });
  React.useEffect(() => {
    if (!expanded && read) return;
    setRead(s.revision);
    try { localStorage.setItem(readKey(p.key), s.revision); } catch { /* Private browsing. */ }
  }, [expanded, read, p.key, s.revision]);
  const waiting = topics.find((t) => !taken.has(t.key) && isWaiting(t));
  const running = topics.find((t) => isRunning(t));
  const gap = topics.find((t) => t.key === s.gap_topic);
  const urgent = waiting ?? (s.gap ? gap : !focus ? running : undefined);
  const label = waiting ? '等你' : s.gap ? '缺口' : focus?.choice ?? (running ? '在做' : '当前进展');
  const text = waiting ? `${topicLabel(waiting)} · ${waiting.title}` : s.gap || (focus
    ? `${focus.title} · ${focus.reason || focus.result}`
    : running ? `${topicLabel(running)} · ${running.running?.plan_doing || running.running?.step_label || running.title}` : p.goal || p.status);
  const next = s.next || (running ? `${topicLabel(running)} · ${running.running?.plan_doing || running.running?.step_label || running.title}` : '');
  const note = <><b>{label}</b><span>{text}</span></>;
  const nextLine = <><em>下一步</em><span>{next}</span></>;
  const metrics = current?.metrics ?? [];
  return (
    <section className="pg-home" aria-label="专项进展">
      <div className="pg-tools">
        <Link to={`/projects/${encodeURIComponent(p.key)}/graph`}>{topics.length} 个话题 ›</Link>
        <button type="button" onClick={() => open()}><Search size={14} />找路线</button>
        <span className="pg-spacer" />
        <SessionChip topic={lead} />
      </div>
      <div className="pg-card">
        <div className="pg-title">
          <GitMerge size={16} /><strong>{read && read !== s.revision ? '进展有更新' : '专项进展'}</strong>
          <button type="button" className="pg-metrics" onClick={() => open(current?.id)}>
            {metrics.length ? <><span>{metrics[0].basis}</span>{metrics.map((m) => <b key={m.name}>{m.name} {m.value}{m.unit}</b>)}</> : <span>{current?.title || (s.total ? `${s.total} 次尝试` : '')}</span>}
          </button>
          <button type="button" className="pg-toggle" aria-expanded={false} onClick={() => open(current?.id || focus?.id)}>
            展开完整进展<ChevronDown size={16} />
          </button>
        </div>
        <div className="pg-body">
          {current ? <button type="button" className="pg-mini" onClick={() => open(current.id)}><Sources card={current} /></button> : null}
          <div className="pg-lines">
            {urgent ? <Link className="pg-line" to={`/topics/${encodeURIComponent(urgent.key)}`}>{note}</Link>
              : <button type="button" className="pg-line" onClick={() => open(focus?.id)}>{note}</button>}
            {next && next !== text ? (s.next
              ? <button type="button" className="pg-line" onClick={() => open('next')}>{nextLine}</button>
              : running && <Link className="pg-line" to={`/topics/${encodeURIComponent(running.key)}`}>{nextLine}</Link>) : null}
          </div>
        </div>
      </div>
    </section>
  );
}
