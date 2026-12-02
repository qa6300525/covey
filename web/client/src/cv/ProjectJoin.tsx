import React, { useCallback, useRef, useState, useSyncExternalStore } from 'react';
import { FolderInput } from 'lucide-react';
import { toast } from 'sonner';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId, SNAPSHOT_KEY, useSnapshot } from '@client/src/hooks/use-workbench';
import { opWords } from './opWords';
import { byProjectStart } from './projectData';
import { addPendingJoin, applyPendingJoins, joinable, joinBlock, TOPIC_DRAG_TYPE } from './joinPlan';
import { RoleAvatar } from './RoleAvatar';
import { refreshAfter, sendOp, type OpResult } from './sendOp';
import { Sheet } from './Sheet';
import { canDo } from './v34';
import { useOps } from './V34Bits';
import './join.css';

// 把话题收进专项（v38 project_join）：桌面上从侧栏拖话题到专项上（侧栏的专项、看板的专项卡），手机上在话题页点「移到专项」。
// 只做“收进”：专项之间移动、拖出专项都不做；能不能收最后由 Covey 定，它说不行时原样告诉你。

/** 侧栏里话题能不能拖：桌面、侧栏展开、Covey 认 project_join 时 SidebarBody 给 true；手机抽屉一直是 false，不碰它的手势 */
export const TopicDragOn = React.createContext<boolean>(false);

const topicName = (t: SnapshotTopic): string => `${t.number ? `T${t.number} ` : ''}${t.title}`;

/* 正在拖的话题（这一页只有一个）：各个专项读它决定高亮还是写原因 */
let dragging: SnapshotTopic | null = null;
const dragListeners = new Set<() => void>();
function setDragging(t: SnapshotTopic | null): void {
  if (dragging === t) return;
  dragging = t;
  dragListeners.forEach((l: () => void) => l());
}
const subscribeDrag = (l: () => void): (() => void) => {
  dragListeners.add(l);
  return () => dragListeners.delete(l);
};
const useDragging = (): SnapshotTopic | null => useSyncExternalStore(subscribeDrag, () => dragging, () => null);

/** 侧栏话题行（链接）上的拖动：带上话题 key；状态晚一拍再改，拖动开始那一刻不动 DOM（Chrome 会取消这次拖动） */
export function topicDragProps(t: SnapshotTopic): Pick<React.HTMLAttributes<HTMLElement>, 'onDragStart' | 'onDragEnd'> & { draggable: boolean } {
  return {
    draggable: true,
    onDragStart: (e: React.DragEvent<HTMLElement>) => {
      e.dataTransfer.setData(TOPIC_DRAG_TYPE, t.key);
      e.dataTransfer.effectAllowed = 'move';
      window.setTimeout(() => setDragging(t), 0);
    },
    onDragEnd: () => setDragging(null),
  };
}

/** 发 project_join 等 Covey 回执；办成了先把话题挂到专项下（不等下一次快照），toast 说结果。办成返回 true */
export function useProjectJoin(): (t: SnapshotTopic, p: SnapshotProject) => Promise<boolean> {
  const qc: QueryClient = useQueryClient();
  return useCallback(async (t: SnapshotTopic, p: SnapshotProject): Promise<boolean> => {
    const id = toast.loading(`正在把「${topicName(t)}」收进专项「${p.title}」…`);
    const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'project_join', topic_key: t.key, project_key: p.key, payload: {} });
    if (r.phase === 'done') {
      addPendingJoin(t.key, p.key);
      qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, (s: SnapshotResponse | undefined) => (s ? applyPendingJoins(s) : s));
      refreshAfter(qc, { topic_key: t.key, payload: {} });
      toast.success(r.message || `已收进专项「${p.title}」`, { id });
      return true;
    }
    const line: string = opWords(r.phase, r.message);
    if (r.phase === 'timeout') toast.message(line, { id });
    else toast.error(`没收进去：${line}`, { id });
    return false;
  }, [qc]);
}

export interface JoinDrop {
  /** 放到专项元素上的事件；没在拖话题时是空的 */
  props: Pick<React.HTMLAttributes<HTMLElement>, 'onDragEnter' | 'onDragOver' | 'onDragLeave' | 'onDrop'>;
  /** 加在专项元素 className 后面：拖着话题时能放的 join-can、不能放的 join-dim；悬在上面时 join-ok / join-no */
  cls: string;
  /** 悬在上面时那一行字：松手收进「X」，或不能放的原因 */
  hint: React.ReactNode;
}

/** 专项 p 当放下的地方：拖着能收的话题悬在上面时高亮，松手就收；不能收的写原因、不接（光标是禁止）。
 * onJoined：收进了以后（侧栏的专项组借它展开，收起着的组里看不到刚放进去的话题） */
export function useJoinDrop(p: SnapshotProject, projects: readonly SnapshotProject[], onJoined?: () => void): JoinDrop {
  const t: SnapshotTopic | null = useDragging();
  const [over, setOver] = useState<boolean>(false);
  const depth = useRef<number>(0);
  const join = useProjectJoin();
  if (!t && over) {
    depth.current = 0;
    setOver(false);
  }
  if (!t) return { props: {}, cls: '', hint: null };
  const why: string = joinBlock(t, p, projects);
  const props: JoinDrop['props'] = {
    onDragEnter: (e: React.DragEvent<HTMLElement>) => {
      depth.current += 1;
      setOver(true);
      if (!why) e.preventDefault();
    },
    onDragOver: (e: React.DragEvent<HTMLElement>) => {
      if (why) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
    },
    onDragLeave: () => {
      depth.current = Math.max(0, depth.current - 1);
      if (!depth.current) setOver(false);
    },
    onDrop: (e: React.DragEvent<HTMLElement>) => {
      e.preventDefault();
      depth.current = 0;
      setOver(false);
      const key: string = e.dataTransfer.getData(TOPIC_DRAG_TYPE);
      setDragging(null);
      if (!why && key === t.key) {
        void join(t, p).then((ok: boolean) => {
          if (ok) onJoined?.();
        });
      }
    },
  };
  const cls: string = over ? (why ? ' join-no' : ' join-ok') : why ? ' join-dim' : ' join-can';
  const hint: React.ReactNode = over ? (
    <span className={`join-hint${why ? ' no' : ''}`} role="status">
      {why ? `不能放：${why}` : `松手收进「${p.title}」`}
    </span>
  ) : null;
  return { props, cls, hint };
}

/** 手机话题页页头的「移到专项」：Covey 认 project_join、这是能收的普通话题才有 */
export const MoveToProjectButton: React.FC<{ t: SnapshotTopic; onOpen: () => void }> = ({ t, onOpen }) => {
  const ops = useOps();
  const { data: snap } = useSnapshot();
  if (!canDo(ops, 'project_join') || !snap?.projects.length || !joinable(t, snap.butler_key)) return null;
  return (
    <button type="button" className="btn sm" onClick={onOpen} title="移到专项" aria-label={`把 ${topicName(t)} 移到专项`} data-testid="move-to-project">
      <FolderInput style={{ width: 13, height: 13 }} />
    </button>
  );
};

/** 选专项的底部面板：按开专项的时间排，新的在前；不能收的灰着写原因。收进了就收起 */
export const MoveToProjectSheet: React.FC<{ t: SnapshotTopic; onClose: () => void }> = ({ t, onClose }) => {
  const { data: snap } = useSnapshot();
  const join = useProjectJoin();
  const [busy, setBusy] = useState<string>('');
  const list: SnapshotProject[] = [...(snap?.projects ?? [])].sort(byProjectStart);
  const pick = async (p: SnapshotProject): Promise<void> => {
    setBusy(p.key);
    const ok: boolean = await join(t, p);
    setBusy('');
    if (ok) onClose();
  };
  return (
    <Sheet title="移到专项" onClose={onClose}>
      <div className="mj-list" data-testid="move-sheet">
        <div className="mj-what">把「{topicName(t)}」收进哪个专项？跑着的一轮照跑，负责人会收到回执。</div>
        {list.length ? list.map((p: SnapshotProject) => {
          const why: string = joinBlock(t, p, snap?.projects ?? []);
          return (
            <button key={p.key} type="button" className="mj-row" disabled={!!why || !!busy} onClick={() => void pick(p)}>
              <RoleAvatar name={p.avatar} />
              <span className="mj-name">{p.title}</span>
              <span className="mj-why">{why || (busy === p.key ? '收进中…' : p.status)}</span>
            </button>
          );
        }) : <div className="mj-what">还没有专项</div>}
      </div>
    </Sheet>
  );
};
