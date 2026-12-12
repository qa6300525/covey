/** 本机长命令（covey bg，数据约定 v77）列表与「停掉」按钮：话题页「在等什么」区域与看板右栏复用。 */
import React, { useSyncExternalStore } from 'react';
import { Link } from 'react-router-dom';
import { Terminal } from 'lucide-react';
import type { SnapshotTopic, TopicBgCommand } from '@shared/api.interface';
import { newOpId, useWebOps } from '@client/src/hooks/use-workbench';
import { TopicBadge } from './RoleAvatar';
import { useOutboxOp, type OpResult } from './sendOp';
import { useTick } from './ui';
import { bgLogWords, bgMark, bgStatusWords, canStopBg, shortLogPath } from './bgWords';
import './webops.css';

/* 网页上刚停掉的长命令（内存）：Covey 回执前已带新快照回来，但缓存落定前先隐藏，避免“已停掉”还挂着 */
let stoppedBgMarks: ReadonlySet<string> = new Set<string>();
const stopListeners = new Set<() => void>();

export function putStopped(mark: string): void {
  stoppedBgMarks = new Set<string>([...stoppedBgMarks, mark]);
  stopListeners.forEach((cb: () => void) => cb());
}

export function useStoppedBg(): ReadonlySet<string> {
  return useSyncExternalStore(
    (cb: () => void) => {
      stopListeners.add(cb);
      return () => stopListeners.delete(cb);
    },
    () => stoppedBgMarks,
  );
}

type BgTopic = Pick<SnapshotTopic, 'key' | 'bg_commands'>;

export const visibleBg = (t: BgTopic, gone: ReadonlySet<string>): TopicBgCommand[] =>
  (t.bg_commands ?? []).filter((c: TopicBgCommand) => !gone.has(bgMark(t.key, c.id)));

/** 话题是否仍有活跃且未停掉的本机长命令（与 BgCommandList 保持同一状态源） */
export function useHasBgCommands(t: BgTopic | undefined): boolean {
  const gone: ReadonlySet<string> = useStoppedBg();
  return Boolean(t && visibleBg(t, gone).length > 0);
}

const BgCommandRow: React.FC<{ topicKey: string; cmd: TopicBgCommand; now: number; compact?: boolean }> = ({ topicKey, cmd, now, compact }) => {
  const ops = useWebOps();
  const op = useOutboxOp();
  const title: string = cmd.label || cmd.id;
  const status: string = bgStatusWords(cmd, now);
  const logText: string = bgLogWords(cmd.log_activity, now);
  const logShort: string = shortLogPath(cmd.log_path);
  const showStop: boolean = canStopBg(ops, cmd) && op.phase !== 'done';

  return (
    <div className={`bg-row${compact ? ' compact' : ''}`}>
      <div className="bg-head">
        <Terminal aria-hidden="true" />
        <span className="bg-name" title={cmd.command || title}>{title}</span>
        {cmd.label ? <span className="bg-id">{cmd.id}</span> : null}
        <span className="bg-st">{status}</span>
        {showStop ? (
          <button
            type="button"
            className="btn sm txt v34-cancel bg-stop-btn"
            disabled={op.busy}
            title="停掉这条长命令及其进程组"
            onClick={() => {
              void op.run({ op_id: newOpId(), kind: 'bg_stop', topic_key: topicKey, payload: { bg_id: cmd.id } }).then((res: OpResult) => {
                if (res.phase === 'done') putStopped(bgMark(topicKey, cmd.id));
              });
            }}
          >
            停掉
          </button>
        ) : cmd.kind === 'watch' ? (
          <span className="bg-watch-tag" title="外部进程不是 Covey 启动的，不提供停掉按钮">外部进程</span>
        ) : null}
      </div>
      {!compact && cmd.command ? <div className="bg-cmd" title={cmd.command}>{cmd.command}</div> : null}
      <div className="bg-meta">
        <span>日志 {logText}</span>
        {logShort ? <span className="bg-logp" title={cmd.log_path}>{logShort}</span> : null}
      </div>
      {op.line && op.phase !== 'done' ? (
        <div className={`t3 v34-said${op.phase === 'failed' || op.phase === 'unsent' ? ' bad' : ''}`} role="status">{op.line}</div>
      ) : null}
    </div>
  );
};

/** 话题总览卡「在等什么」区域里的长命令列表 */
export const BgCommandList: React.FC<{ t: BgTopic; compact?: boolean }> = ({ t, compact }) => {
  const now: number = useTick(15000);
  const gone: ReadonlySet<string> = useStoppedBg();
  const rows: TopicBgCommand[] = visibleBg(t, gone);
  if (!rows.length) return null;
  return (
    <div className="bg-list" aria-label="在跑的长命令">
      {rows.map((cmd: TopicBgCommand) => (
        <BgCommandRow key={cmd.id} topicKey={t.key} cmd={cmd} now={now} compact={compact} />
      ))}
    </div>
  );
};

/** 看板右栏的「长命令」卡：紧邻 Covey 定时回看，列有活跃长命令的话题与停掉操作；没有就不画 */
export const BgCommandPanel: React.FC<{ topics: SnapshotTopic[] }> = ({ topics }) => {
  const gone: ReadonlySet<string> = useStoppedBg();
  const active: Array<{ topic: SnapshotTopic; rows: TopicBgCommand[] }> = topics
    .map((topic: SnapshotTopic) => ({ topic, rows: visibleBg(topic, gone) }))
    .filter((entry) => entry.rows.length > 0)
    .sort((a, b) => Math.min(...a.rows.map((c) => c.started_at)) - Math.min(...b.rows.map((c) => c.started_at)));
  if (!active.length) return null;
  const total: number = active.reduce((sum: number, entry) => sum + entry.rows.length, 0);
  return (
    <section className="br-card br-bg" aria-label="本机长命令">
      <h3 className="br-h"><b>本机长命令</b><span className="br-sub">{total} 条</span></h3>
      {active.map(({ topic }) => (
        <div className="nr-item" key={`bg-${topic.key}`}>
          <Link className="nr-t" to={`/topics/${encodeURIComponent(topic.key)}`} title={topic.title}>
            {topic.number ? <TopicBadge number={topic.number} /> : null}
            <span>{topic.title}</span>
          </Link>
          <BgCommandList t={topic} compact />
        </div>
      ))}
    </section>
  );
};
