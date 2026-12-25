import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { FolderInput } from 'lucide-react';
import { toast } from 'sonner';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { newOpId, SNAPSHOT_KEY, useSnapshot } from '@client/src/hooks/use-workbench';
import { opWords } from './opWords';
import { byProjectStart, ordinaryProject } from './projectData';
import { addPendingJoin, applyPendingJoins, joinable, joinBlock, movable, TOPIC_DRAG_TYPE } from './joinPlan';
import { RoleAvatar } from './RoleAvatar';
import { refreshAfter, sendOp, type OpResult } from './sendOp';
import { Sheet } from './Sheet';
import { canDo } from './v34';
import { useOps } from './V34Bits';
import './join.css';

// 把话题收进专项（v38 project_join）和跨专项移动（project_move）：
// 桌面上从侧栏或专项一览页拖话题到专项上（侧栏的专项、专项一览页的专项卡、看板的专项卡），跨专项移动前弹一句确认；
// 电脑和手机都可在话题页点「移到专项」选择目标专项（跨专项同样先确认）。能不能收/移最后由 Covey 按磁盘记录定，它说不行时原样告诉你。

/** 侧栏里普通话题能不能拖进专项：桌面、侧栏展开、Covey 认 project_join 时 SidebarBody 给 true；手机抽屉一直是 false */
export const TopicDragOn = React.createContext<boolean>(false);

/** 侧栏里专项下话题能不能跨专项拖动：桌面、侧栏展开、Covey 认 project_move 时 SidebarBody 给 true；手机抽屉一直是 false */
export const TopicMoveOn = React.createContext<boolean>(false);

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

/* 跨专项拖动放下后的确认弹窗状态（全页最多一个，由 Shell 里的 ProjectMoveConfirm 渲染） */
interface PendingMoveConfirm {
  topic: SnapshotTopic;
  from: SnapshotProject | null;
  fromKey: string;
  to: SnapshotProject;
  onMoved?: () => void;
}
let confirmState: PendingMoveConfirm | null = null;
const confirmListeners = new Set<() => void>();
function setConfirmState(next: PendingMoveConfirm | null): void {
  if (confirmState === next) return;
  confirmState = next;
  confirmListeners.forEach((l: () => void) => l());
}
const subscribeConfirm = (l: () => void): (() => void) => {
  confirmListeners.add(l);
  return () => confirmListeners.delete(l);
};
const useConfirmState = (): PendingMoveConfirm | null =>
  useSyncExternalStore(subscribeConfirm, () => confirmState, () => null);

/** 侧栏/专项一览页话题行上的拖动：带上话题 key；状态晚一拍再改，拖动开始那一刻不动 DOM（Chrome 会取消这次拖动） */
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

/** 发 project_move 等 Covey 回执；办成了先把话题从来源专项摘除并挂到目标专项下，toast 说结果。办成返回 true */
export function useProjectMove(): (t: SnapshotTopic, fromKey: string, fromTitle: string, to: SnapshotProject) => Promise<boolean> {
  const qc: QueryClient = useQueryClient();
  return useCallback(async (t: SnapshotTopic, fromKey: string, fromTitle: string, to: SnapshotProject): Promise<boolean> => {
    const id = toast.loading(`正在把「${topicName(t)}」从「${fromTitle}」移到「${to.title}」…`);
    const r: OpResult = await sendOp({
      op_id: newOpId(),
      kind: 'project_move',
      topic_key: t.key,
      project_key: to.key,
      payload: { from_project: fromKey },
    });
    if (r.phase === 'done') {
      addPendingJoin(t.key, to.key, Date.now(), fromKey);
      qc.setQueryData<SnapshotResponse>(SNAPSHOT_KEY, (s: SnapshotResponse | undefined) => (s ? applyPendingJoins(s) : s));
      refreshAfter(qc, { topic_key: t.key, payload: {} });
      toast.success(r.message || `已从「${fromTitle}」移到「${to.title}」`, { id });
      return true;
    }
    const line: string = opWords(r.phase, r.message);
    if (r.phase === 'timeout') toast.message(line, { id });
    else toast.error(`没移过去：${line}`, { id });
    return false;
  }, [qc]);
}

const MoveNote: React.FC<{ from: string; to: string; onChecklist: boolean }> = ({ from, to, onChecklist }) => (
  <div className="mj-confirm-note">
    任务不中断，不用重选工作区，保留已有分支和 worktree。完成后回执与后续轮次归「{to}」，原专项分流中的问题会转给你处理。
    {onChecklist ? <div className="mj-confirm-note warn">该话题关联「{from}」未完成的目标检查表条目，移走后会提醒原负责人改派。</div> : null}
  </div>
);

/** 跨专项拖动放下后的一句确认弹窗（挂在 Shell 里，侧栏、专项一览页、看板共用） */
export const ProjectMoveConfirm: React.FC = () => {
  const req: PendingMoveConfirm | null = useConfirmState();
  const move = useProjectMove();
  const [busy, setBusy] = useState<boolean>(false);

  const close = useCallback((): void => {
    if (!busy) setConfirmState(null);
  }, [busy]);

  useEffect(() => {
    if (!req) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [req, close]);

  if (!req) return null;
  const fromTitle: string = req.from?.title ?? '原专项';
  const onChecklist: boolean = !!req.from?.checklist_topic_keys?.includes(req.topic.key);
  const submitMove = async (): Promise<void> => {
    setBusy(true);
    const ok: boolean = await move(req.topic, req.fromKey, fromTitle, req.to);
    setBusy(false);
    setConfirmState(null);
    if (ok) req.onMoved?.();
  };

  return (
    <div className="mj-confirm-wrap" role="dialog" aria-modal="true" aria-label="确认跨专项移动" data-testid="project-move-confirm">
      <div className="mj-confirm-scrim" onClick={close} />
      <div className="mj-confirm">
        <div className="mj-confirm-hd">跨专项移动会话</div>
        <div className="mj-confirm-msg">
          确定把「{topicName(req.topic)}」从专项「{fromTitle}」移到「{req.to.title}」吗？
        </div>
        <MoveNote from={fromTitle} to={req.to.title} onChecklist={onChecklist} />
        <div className="mj-confirm-act">
          <button type="button" className="btn sm" disabled={busy} onClick={close}>取消</button>
          <button type="button" className="btn sm pri" disabled={busy} onClick={() => void submitMove()}>
            {busy ? '移动中…' : '确认移动'}
          </button>
        </div>
      </div>
    </div>
  );
};

export interface JoinDrop {
  /** 放到专项元素上的事件；没在拖话题时是空的 */
  props: Pick<React.HTMLAttributes<HTMLElement>, 'onDragEnter' | 'onDragOver' | 'onDragLeave' | 'onDrop'>;
  /** 加在专项元素 className 后面：拖着话题时能放的 join-can、不能放的 join-dim；悬在上面时 join-ok / join-no */
  cls: string;
  /** 悬在上面时那一行字：松手收进「X」/ 移到「X」，或不能放的原因 */
  hint: React.ReactNode;
}

/** 专项 p 当放下的地方：拖着能收/能移的话题悬在上面时高亮，普通话题松手即收、跨专项移动松手弹一句确认；不能放的写原因、不接（光标是禁止）。
 * onJoined：收进/移入以后（侧栏的专项组借它展开，收起着的组里看不到刚放进去的话题） */
export function useJoinDrop(p: SnapshotProject, projects: readonly SnapshotProject[], onJoined?: () => void): JoinDrop {
  const t: SnapshotTopic | null = useDragging();
  const ops = useOps();
  const [over, setOver] = useState<boolean>(false);
  const depth = useRef<number>(0);
  const join = useProjectJoin();
  if (!t && over) {
    depth.current = 0;
    setOver(false);
  }
  if (!t) return { props: {}, cls: '', hint: null };
  const allowMove: boolean = canDo(ops, 'project_move');
  const why: string = joinBlock(t, p, projects, allowMove);
  const srcProject: SnapshotProject | null = t.project_key
    ? (projects.find((x: SnapshotProject) => x.key === t.project_key) ?? null)
    : null;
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
        if (t.project_key) {
          setConfirmState({ topic: t, from: srcProject, fromKey: t.project_key, to: p, onMoved: onJoined });
        } else {
          void join(t, p).then((ok: boolean) => {
            if (ok) onJoined?.();
          });
        }
      }
    },
  };
  const cls: string = over ? (why ? ' join-no' : ' join-ok') : why ? ' join-dim' : ' join-can';
  const okText: string = t.project_key
    ? `松手从「${srcProject?.title ?? '原专项'}」移到「${p.title}」（需确认）`
    : `松手收进「${p.title}」`;
  const hint: React.ReactNode = over ? (
    <span className={`join-hint${why ? ' no' : ''}`} role="status">
      {why ? `不能放：${why}` : okText}
    </span>
  ) : null;
  return { props, cls, hint };
}

/** 话题页页头的「移到专项」：普通话题认 project_join、已在未结束专项里的话题认 project_move 才有 */
export const MoveToProjectButton: React.FC<{ t: SnapshotTopic; onOpen: () => void }> = ({ t, onOpen }) => {
  const ops = useOps();
  const { data: snap } = useSnapshot();
  if (!snap?.projects.some(ordinaryProject)) return null;
  const okJoin: boolean = canDo(ops, 'project_join') && joinable(t, snap.butler_key);
  const okMove: boolean = canDo(ops, 'project_move') && movable(t, snap.butler_key, snap.projects);
  if (!okJoin && !okMove) return null;
  const label: string = t.project_key ? '移到另一个专项' : '移到专项';
  return (
    <button type="button" className="btn sm" onClick={onOpen} title={label} aria-label={`把 ${topicName(t)} ${label}`} data-testid="move-to-project">
      <FolderInput style={{ width: 13, height: 13 }} />移到专项
    </button>
  );
};

/** 选专项的底部面板：按开专项的时间排，新的在前；不能收/移的灰着写原因。跨专项移动先在面板里确认一句，办成就收起 */
export const MoveToProjectSheet: React.FC<{ t: SnapshotTopic; onClose: () => void }> = ({ t, onClose }) => {
  const { data: snap } = useSnapshot();
  const ops = useOps();
  const join = useProjectJoin();
  const move = useProjectMove();
  const [busy, setBusy] = useState<string>('');
  const [armed, setArmed] = useState<SnapshotProject | null>(null);
  const allowMove: boolean = canDo(ops, 'project_move');
  const projects: readonly SnapshotProject[] = snap?.projects ?? [];
  const srcProject: SnapshotProject | undefined = t.project_key
    ? projects.find((x: SnapshotProject) => x.key === t.project_key)
    : undefined;
  const list: SnapshotProject[] = projects.filter(ordinaryProject).sort(byProjectStart);
  const pick = async (p: SnapshotProject): Promise<void> => {
    if (t.project_key) {
      setArmed(p);
      return;
    }
    setBusy(p.key);
    const ok: boolean = await join(t, p);
    setBusy('');
    if (ok) onClose();
  };
  const confirmMove = async (): Promise<void> => {
    if (!armed || !t.project_key || busy) return;
    const current = list.find((p) => p.key === armed.key);
    if (!current || !srcProject || !movable(t, snap?.butler_key, projects) || joinBlock(t, current, projects, allowMove)) {
      setArmed(null);
      toast.error('话题或专项状态有变化，请重新选择');
      return;
    }
    setBusy(armed.key);
    const ok: boolean = await move(t, t.project_key, srcProject.title, current);
    setBusy('');
    setArmed(null);
    if (ok) onClose();
  };
  const onChecklist: boolean = !!srcProject?.checklist_topic_keys?.includes(t.key);
  return (
    <Sheet className="project-sheet" title={t.project_key ? '移到另一个专项' : '移到专项'} onClose={onClose}>
      <div className="mj-list" data-testid="move-sheet">
        {armed && t.project_key ? (
          <div className="mj-sheet-confirm">
            <div className="mj-confirm-msg">
              确定把「{topicName(t)}」从专项「{srcProject?.title ?? '原专项'}」移到「{armed.title}」吗？
            </div>
            <MoveNote from={srcProject?.title ?? '原专项'} to={armed.title} onChecklist={onChecklist} />
            <div className="mj-confirm-act">
              <button type="button" className="btn sm" disabled={!!busy} onClick={() => setArmed(null)}>取消</button>
              <button type="button" className="btn sm pri" disabled={!!busy} onClick={() => void confirmMove()}>
                {busy ? '移动中…' : '确认移动'}
              </button>
            </div>
          </div>
        ) : (
          <>
            <div className="mj-what">
              {t.project_key
                ? `把「${topicName(t)}」从「${srcProject?.title ?? '原专项'}」移到哪个专项？跑着的一轮照跑，两边负责人都会收到回执。`
                : `把「${topicName(t)}」收进哪个专项？跑着的一轮照跑，负责人会收到回执。`}
            </div>
            {list.length ? list.map((p: SnapshotProject) => {
              const why: string = !t.project_key && (!canDo(ops, 'project_join') || !joinable(t, snap?.butler_key))
                ? '暂时不能收进专项' : joinBlock(t, p, projects, allowMove);
              return (
                <button key={p.key} type="button" className="mj-row" disabled={!!why || !!busy} onClick={() => void pick(p)}>
                  <RoleAvatar name={p.avatar} />
                  <span className="mj-name">{p.title}</span>
                  <span className="mj-why">{why || (busy === p.key ? '处理中…' : p.status)}</span>
                </button>
              );
            }) : <div className="mj-what">还没有专项</div>}
          </>
        )}
      </div>
    </Sheet>
  );
};
