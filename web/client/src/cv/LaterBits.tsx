/** Covey 定时回看，以及旧版只读兼容的代发草稿条目组件（v79 起看板与话题页的主交互已迁至 OwnerSendCard.tsx）。 */
import React, { useSyncExternalStore } from 'react';
import { Link } from 'react-router-dom';
import { CalendarClock, Send } from 'lucide-react';
import type { OwnerSendDraft, SnapshotTopic } from '@shared/api.interface';
import { peerUrlForTopic } from '@client/src/api/peer';
import { newOpId, usePeerSettings, useSettings, useWebOps } from '@client/src/hooks/use-workbench';
import { TopicBadge } from './RoleAvatar';
import { useOutboxOp, type OpResult } from './sendOp';
import { useTick } from './ui';
import { canCancelRevisit, canTriggerRevisitNow, draftWords, revisitMark, revisitWords } from './laterWords';
import './webops.css';

/* 页面上取消办好的定时回看（内存，这一页）：Covey 回执前已推了新数据，但页面的快照下一次取到才换；这之前不画它，免得“取消了”还挂着 */
let cancelledRevisits: ReadonlySet<string> = new Set<string>();

const cancelListeners = new Set<() => void>();

export function putCancelled(mark: string): void {
  cancelledRevisits = new Set<string>([...cancelledRevisits, mark]);
  cancelListeners.forEach((l: () => void) => l());
}

export function useCancelled(): ReadonlySet<string> {
  return useSyncExternalStore(
    (cb: () => void) => {
      cancelListeners.add(cb);
      return () => cancelListeners.delete(cb);
    },
    () => cancelledRevisits,
  );
}

type LaterTopic = Pick<SnapshotTopic, 'key' | 'revisit'>;

const stillLater = (t: LaterTopic, gone: ReadonlySet<string>): boolean => !!t.revisit && !gone.has(revisitMark(t.key, t.revisit.set_at));

/** 话题是否仍有未取消的定时回看（与 LaterLine 保持同一状态源） */
export function useHasRevisit(t: LaterTopic | undefined): boolean {
  const gone: ReadonlySet<string> = useCancelled();
  return Boolean(t && stillLater(t, gone));
}

/** Covey 定时回看（话题总览、看板的一行）：“Covey 将于 21:40 自动回看：CI 跑完没有”，后面有「取消」（Covey 认 revisit_cancel、还没开始回看时）。
 * 取消的是这一条（带 set_at）：已经回看过、取消过或换了新的，Covey 回明确的话，页面照回执写；办好后这一行消失 */
export const LaterLine: React.FC<{ t: LaterTopic }> = ({ t }) => {
  const now: number = useTick(30000);
  const localOps = useWebOps();
  const { data: peerSettings } = usePeerSettings();
  const peerUrl: string | null = t.key ? peerUrlForTopic(t.key) : null;
  const ops = peerUrl ? (Array.isArray(peerSettings?.[peerUrl]?.data?.ops) ? peerSettings[peerUrl]?.data?.ops : []) : localOps;
  const op = useOutboxOp();
  const nowOp = useOutboxOp();
  const gone: ReadonlySet<string> = useCancelled();
  if (!stillLater(t, gone) || !t.revisit) return null;
  const r = t.revisit;
  const busy: boolean = op.busy || nowOp.busy;
  const done: boolean = op.phase === 'done' || nowOp.phase === 'done';
  const activeOp = nowOp.line ? nowOp : op;
  return (
    <span className="v34-later">
      <CalendarClock />
      <span className="v34-lt">{revisitWords(r, now)}</span>
      {canTriggerRevisitNow(ops, r) && !done ? (
        <button type="button" className="btn sm txt v34-cancel" data-testid="later-revisit-now-btn" disabled={busy} title="不等到点，现在就让 Covey 回看一次"
          onClick={() => {
            void nowOp.run({ op_id: newOpId(), kind: 'revisit_now', topic_key: t.key, payload: { set_at: r.set_at } });
          }}>
          立即回看
        </button>
      ) : null}
      {canCancelRevisit(ops, r) && !done ? (
        <button type="button" className="btn sm txt v34-cancel" disabled={busy} title="不让 Covey 到点自动回看这个话题"
          onClick={() => {
            void op.run({ op_id: newOpId(), kind: 'revisit_cancel', topic_key: t.key, payload: { set_at: r.set_at } }).then((res: OpResult) => {
              if (res.phase === 'done') putCancelled(revisitMark(t.key, r.set_at));
            });
          }}>
          取消
        </button>
      ) : null}
      {activeOp.line && activeOp.phase !== 'done' ? <span className={`t3 v34-said${activeOp.phase === 'failed' || activeOp.phase === 'unsent' ? ' bad' : ''}`} role="status">{activeOp.line}</span> : null}
    </span>
  );
};

/** 旧版只读兼容的代发草稿行：仅在旧版入口或兜底展示时提供去飞书原卡的只读链接，v79 网页确认/改稿主路径在 OwnerSendCard.tsx */
export const DraftLines: React.FC<{ drafts: OwnerSendDraft[] | undefined }> = ({ drafts }) => {
  const feishu: string = useSettings().data?.data?.feishu ?? '';
  if (!drafts?.length) return null;
  return (
    <span className="v34-drafts">
      {drafts.map((d: OwnerSendDraft) => (
        <span className="v34-draft" key={d.id}>
          <Send />
          <span className="v34-dt">代发草稿 {draftWords(d)}</span>
          {d.link || feishu ? (
            <a className="v34-go" href={d.link || feishu} target="_blank" rel="noopener noreferrer">去飞书确认</a>
          ) : <span className="t3">在飞书话题的草稿卡上确认</span>}
        </span>
      ))}
    </span>
  );
};

/** 旧版看板只读代发草稿分节（已由 OwnerSendCard.tsx 的 OwnerSendBoardPanel 取代，保留供兼容回归核对） */
export const DraftPanel: React.FC<{ topics: SnapshotTopic[] }> = ({ topics }) => {
  const drafting: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => !!t.owner_send?.length);
  if (!drafting.length) return null;
  return (
    <section className="v34-panel" aria-label="等你在飞书确认的代发草稿">
      <h2 className="nb-sh">等你在飞书确认的代发<em>{drafting.reduce((n: number, t: SnapshotTopic) => n + (t.owner_send?.length ?? 0), 0)}</em></h2>
      <div className="nb-rows">
        {drafting.map((t: SnapshotTopic) => (
          <div className="nb-row v34-row" key={`d-${t.key}`}>
            <TopicBadge number={t.number} />
            <Link className="v34-tt" to={`/topics/${encodeURIComponent(t.key)}`}>{t.title}</Link>
            <DraftLines drafts={t.owner_send} />
          </div>
        ))}
      </div>
    </section>
  );
};

/** 看板右栏的「Covey 定时回看」（Covey 自己排好的安排，不是要你做的事）：按时刻排，一个话题两行（T 号和标题、几点回看什么和「取消」）；没有就不画 */
export const RevisitPanel: React.FC<{ topics: SnapshotTopic[] }> = ({ topics }) => {
  const gone: ReadonlySet<string> = useCancelled();
  const later: SnapshotTopic[] = topics.filter((t: SnapshotTopic) => stillLater(t, gone)).sort((a, b) => (a.revisit?.at ?? 0) - (b.revisit?.at ?? 0));
  if (!later.length) return null;
  return (
    <section className="br-card br-rev" aria-label="Covey 定时回看">
      <h3 className="br-h"><b>Covey 定时回看</b><span className="br-sub">{later.length} 条</span></h3>
      {later.map((t: SnapshotTopic) => (
        <div className="nr-item" key={`r-${t.key}`}>
          <Link className="nr-t" to={`/topics/${encodeURIComponent(t.key)}`} title={t.title}>
            <TopicBadge number={t.number} />
            <span>{t.title}</span>
          </Link>
          <LaterLine t={t} />
        </div>
      ))}
    </section>
  );
};
