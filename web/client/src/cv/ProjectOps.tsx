/** 专项的「收尾」「停止」「继续」：一行按钮和专项页标题栏的 ⋯ 菜单（T1171 从 V34Bits.tsx 拆出）。新按钮只在 Covey 认这个操作（settings.ops）时画：
 *  旧 Covey 照旧只读，不会点了才说“不认识的操作”。 */
import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Link } from 'react-router-dom';
import { Check, MoreHorizontal, Pencil, Play } from 'lucide-react';
import { toast } from 'sonner';
import type { OutboxRequest, SnapshotProject } from '@shared/api.interface';
import { newOpId, useWebOps } from '@client/src/hooks/use-workbench';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { opWords } from './opWords';
import { canFinish, canStop, isHalted } from './projectData';
import { useOutboxOp, type OpResult, type OutboxOp } from './sendOp';
import { canDo } from './webOps';
import './webops.css';

export type ProjectKind = 'finish' | 'stop' | 'again';

/* 专项上点过的那一颗的回执，记在这一页里（内存，不存本机，10 分钟）：护栏停住的那条收尾后专项接着做，停住条换成普通的按钮行，
 * 回执跟着留在新的那一行（同 RecoverBits 的 useRecentSaid） */
interface ProjectSaid {
  kind: ProjectKind;
  line: string;
  ok: boolean;
  at: number;
}

let projectSaid: ReadonlyMap<string, ProjectSaid> = new Map<string, ProjectSaid>();

const saidListeners = new Set<() => void>();

const SAID_MS = 10 * 60 * 1000;

function putProjectSaid(key: string, v: ProjectSaid): void {
  projectSaid = new Map<string, ProjectSaid>([...projectSaid, [key, v]]);
  saidListeners.forEach((l: () => void) => l());
}

function useProjectSaid(key: string): ProjectSaid | null {
  const all: ReadonlyMap<string, ProjectSaid> = useSyncExternalStore(
    (cb: () => void) => {
      saidListeners.add(cb);
      return () => saidListeners.delete(cb);
    },
    () => projectSaid,
  );
  const v: ProjectSaid | undefined = all.get(key);
  return v && Date.now() - v.at < SAID_MS ? v : null;
}

const KIND_OP: Record<ProjectKind, OutboxRequest['kind']> = { finish: 'project_finish', stop: 'project_stop', again: 'reopen' };

/** 只读底条的「重新打开专项」、停住条和停住卡上的「继续」（reopen）：一发出去专项就先画成在做（pendingOps 的 project_reopen），
 * 按钮所在的那一条马上换掉，所以带 keep 照样等回执、跟取快照；那一条已经不在页上，没办成就用 toast 说为什么（专项同时退回原样） */
export async function reopenProject(op: OutboxOp, key: string): Promise<OpResult> {
  const r: OpResult = await op.run({ op_id: newOpId(), kind: 'reopen', project_key: key, payload: {} }, true);
  if (r.phase === 'failed' || r.phase === 'unsent') toast.error(opWords(r.phase, r.message));
  return r;
}

/** 专项的「收尾」「停止」「继续」能不能点、点了怎么办、回执写什么：一行按钮（ProjectOps）和标题栏的 ⋯ 菜单（ProjectMenu）共用这一份，
 * 条件、停止前的确认、回执都只有一处 */
export interface ProjectOpsState {
  mayFinish: boolean;
  mayStop: boolean;
  mayAgain: boolean;
  /** 最后点的那一颗的回执，或这一页 10 分钟内在这个专项上点过的 */
  said: { line: string; bad: boolean } | null;
  busy: boolean;
  /** 停止前在问“确认停止？” */
  asking: boolean;
  setAsking: (v: boolean) => void;
  /** 办成了的那颗先收起来 */
  shown: (k: ProjectKind) => boolean;
  act: (k: ProjectKind) => Promise<OpResult>;
}

export function useProjectOps(p: SnapshotProject, finishOnly: boolean | undefined, toastDone: boolean | undefined): ProjectOpsState {
  const ops = useWebOps();
  const recent: ProjectSaid | null = useProjectSaid(p.key);
  const each: Record<ProjectKind, OutboxOp> = { finish: useOutboxOp(), stop: useOutboxOp(), again: useOutboxOp() };
  const [asking, setAsking] = useState<boolean>(false);
  const [last, setLast] = useState<ProjectKind | ''>('');
  const mine: OutboxOp | null = last ? each[last] : null;
  // 这一行自己点的在等或刚回来就写它；否则写这一页 10 分钟内在这个专项上点过的（停住条换成按钮行后接着写）
  const said: { line: string; bad: boolean } | null = mine?.line
    ? { line: mine.line, bad: mine.phase === 'failed' || mine.phase === 'unsent' }
    : recent
      ? { line: recent.line, bad: !recent.ok }
      : null;
  const act = async (k: ProjectKind): Promise<OpResult> => {
    setAsking(false);
    setLast(k);
    // keep：停住条、专项卡办成后会换掉或离开，回执照样等到并记下
    const r: OpResult = await each[k].run({ op_id: newOpId(), kind: KIND_OP[k], project_key: p.key, payload: {} }, true);
    const line: string = opWords(r.phase, r.message);
    putProjectSaid(p.key, { kind: k, line, ok: r.phase === 'done', at: Date.now() });
    if (toastDone && r.phase === 'done') toast.success(line);
    return r;
  };
  return {
    mayFinish: canDo(ops, 'project_finish') && canFinish(p),
    mayStop: !finishOnly && canDo(ops, 'project_stop') && canStop(p),
    mayAgain: !finishOnly && p.status === '停住' && !isHalted(p),
    said,
    busy: each.finish.busy || each.stop.busy || each.again.busy,
    asking,
    setAsking,
    // 办成了的那颗先收起来，等 Covey 推回新状态；点了别的（停了又继续）就回来
    shown: (k: ProjectKind): boolean => (last ? !(last === k && each[k].phase === 'done') : !(recent?.kind === k && recent.ok)),
    act,
  };
}

/** 停止前问的那一句和两颗按钮 */
export const StopConfirm: React.FC<{ p: SnapshotProject; o: ProjectOpsState }> = ({ p, o }) => (
  <span className="pj-confirm" role="group" aria-label="确认停止专项">
    <span className="pj-cq">停止专项「{p.title}」？运行中的任务将一并停止。</span>
    <button type="button" className="btn sm" disabled={o.busy} onClick={() => void o.act('stop')}>确认停止</button>
    <button type="button" className="btn sm txt" onClick={() => o.setAsking(false)}>取消</button>
  </span>
);

/** 专项的「收尾」「停止」（同飞书专项卡的停止专项、停住卡的收尾）：收尾叫负责人总结后结束（有在做、等你的话题，或目标检查表没满足时
 * Covey 照负责人的规矩拒绝，原样说为什么）；停止先问一句再停，免得误点。你自己停的专项另有「继续」（reopen，老操作，旧 Covey 也认），
 * 停完原地就能接着做。回执原地写最后点的那一个；toastDone：所在的卡办成后会离开看板（护栏停住的专项卡），回执另用 toast 说 */
export const ProjectOps: React.FC<{ p: SnapshotProject; finishOnly?: boolean; className?: string; wrap?: boolean; toastDone?: boolean }> = ({
  p,
  finishOnly,
  className,
  wrap,
  toastDone,
}) => {
  const o: ProjectOpsState = useProjectOps(p, finishOnly, toastDone);
  if (!o.mayFinish && !o.mayStop && !o.mayAgain && !o.said) return null;
  const body = (
    <span className={`pj-ops${className ? ` ${className}` : ''}`}>
      {o.asking ? (
        <StopConfirm p={p} o={o} />
      ) : (
        <>
          {o.mayAgain && o.shown('again') ? (
            <button type="button" className="btn sm pri" disabled={o.busy} title="恢复专项并继续推进" onClick={() => void o.act('again')}>
              <Play /> 继续
            </button>
          ) : null}
          {o.mayFinish && o.shown('finish') ? (
            <button type="button" className="btn sm" disabled={o.busy} title="由负责人总结进展与遗留项后结束专项" onClick={() => void o.act('finish')}>
              收尾
            </button>
          ) : null}
          {o.mayStop && o.shown('stop') ? (
            <button type="button" className="btn sm txt" disabled={o.busy} title="停止专项及运行中的任务" onClick={() => o.setAsking(true)}>
              停止
            </button>
          ) : null}
        </>
      )}
      {o.said ? <span className={`rc-said${o.said.bad ? ' bad' : ''}`} role={o.said.bad ? 'alert' : 'status'}>{o.said.line}</span> : null}
    </span>
  );
  return wrap ? <div className="pj-opsbar">{body}</div> : body;
};

export interface ProjectMenuView {
  key: string;
  to: string;
  label: string;
  icon?: React.ReactNode;
  active: boolean;
  onWarm?: () => void;
}

/** 专项页标题栏的 ⋯（收尾、停止不再单独占一整行）：点开是个小菜单，窄桌面页签收起时并入视图切换入口。
 * 能不能点、停止前的确认、回执都和它一样（同一个 useProjectOps）。点菜单外面、按 Esc 收起；菜单收着时办完的，回执另用 toast 说。
 * 既没有能点的操作、也没有视图入口时不画 ⋯ */
export const ProjectMenu: React.FC<{
  p: SnapshotProject;
  onRename?: () => void;
  views?: ProjectMenuView[];
  hideOps?: boolean;
}> = ({ p, onRename, views, hideOps = false }) => {
  const o: ProjectOpsState = useProjectOps(p, false, false);
  const [open, setOpen] = useState<boolean>(false);
  const openNow = useRef<boolean>(false);
  openNow.current = open;
  const { setAsking } = o;
  const close = useCallback((): void => {
    setOpen(false);
    setAsking(false);
  }, [setAsking]);
  useEffect(() => {
    close();
  }, [p.key, close]);
  const hasViews: boolean = Boolean(views?.length);
  const hasOps: boolean = !hideOps && (o.mayFinish || o.mayStop || o.mayAgain || Boolean(o.said) || Boolean(onRename));
  if (!hasOps && !hasViews) return null;
  const run = async (k: ProjectKind): Promise<void> => {
    const r: OpResult = await o.act(k);
    if (openNow.current) return;
    const line: string = opWords(r.phase, r.message);
    if (r.phase === 'done') toast.success(line);
    else if (r.phase === 'timeout') toast(line);
    else toast.error(line);
  };
  const items: number = hideOps
    ? 0
    : Number(!!onRename) + Number(o.mayAgain && o.shown('again')) + Number(o.mayFinish && o.shown('finish')) + Number(o.mayStop && o.shown('stop'));
  const menuTitle: string = hasViews
    ? (hasOps ? '切换视图、专项操作' : '切换专项视图')
    : (onRename ? '改名、收尾、停止' : '收尾、停止');
  return (
    <span className="pj-menu">
      <RouteCloseGuard open={open} onClose={close} />
      <Popover
        open={open}
        onOpenChange={(next: boolean) => {
          setOpen(next);
          if (!next) setAsking(false);
        }}
      >
        <PopoverTrigger
          render={(
            <button
              type="button"
              className={`pj-mbtn${open ? ' on' : ''}`}
              aria-label={`专项操作：${menuTitle}`}
              title={menuTitle}
              aria-haspopup="menu"
              aria-expanded={open}
              data-testid="project-menu-btn"
            />
          )}
        >
          <MoreHorizontal />
        </PopoverTrigger>
        <PopoverContent
          side="bottom"
          align="end"
          sideOffset={6}
          className="pj-pop pj-pop-portal w-[280px] p-1.5"
          role="menu"
          aria-label="专项操作"
          data-testid="project-menu-pop"
        >
          {o.asking ? (
            <StopConfirm p={p} o={o} />
          ) : (
            <>
              {hasViews ? (
                <div className="pj-mviews" role="group" aria-label="专项视图">
                  {views!.map((v: ProjectMenuView) => (
                    <Link
                      key={v.key}
                      to={v.to}
                      role="menuitemradio"
                      aria-checked={v.active}
                      aria-current={v.active ? 'page' : undefined}
                      className={`pj-mi pj-mv${v.active ? ' on' : ''}`}
                      data-testid={`project-menu-view-${v.key}`}
                      onClick={close}
                      onMouseEnter={v.onWarm}
                      onFocus={v.onWarm}
                    >
                      <span className="pj-mv-l">
                        {v.icon}
                        <b>{v.label}</b>
                      </span>
                      {v.active ? (
                        <span className="pj-mv-cur">
                          <Check aria-hidden="true" />
                          <span>当前</span>
                        </span>
                      ) : null}
                    </Link>
                  ))}
                </div>
              ) : null}
              {hasViews && hasOps ? <div className="pj-msep" role="separator" /> : null}
              {!hideOps && onRename ? (
                <button
                  type="button"
                  role="menuitem"
                  className="pj-mi"
                  data-testid="project-menu-rename"
                  onClick={() => {
                    close();
                    onRename();
                  }}
                >
                  <b><Pencil /> 改名</b>
                  <span>修改这个专项的名称</span>
                </button>
              ) : null}
              {!hideOps && o.mayAgain && o.shown('again') ? (
                <button type="button" role="menuitem" className="pj-mi" disabled={o.busy} onClick={() => void run('again')}>
                  <b><Play /> 继续</b>
                  <span>恢复专项并继续推进</span>
                </button>
              ) : null}
              {!hideOps && o.mayFinish && o.shown('finish') ? (
                <button type="button" role="menuitem" className="pj-mi" disabled={o.busy} onClick={() => void run('finish')}>
                  <b>收尾</b>
                  <span>由负责人总结进展与遗留项后结束专项</span>
                </button>
              ) : null}
              {!hideOps && o.mayStop && o.shown('stop') ? (
                <button type="button" role="menuitem" className="pj-mi stop" disabled={o.busy} onClick={() => o.setAsking(true)}>
                  <b>停止</b>
                  <span>停止专项及运行中的任务</span>
                </button>
              ) : null}
              {!items && !hasViews && !o.said ? <span className="pj-mnone">这个专项现在没有能做的操作</span> : null}
            </>
          )}
          {!hideOps && o.said ? <span className={`rc-said pj-msaid${o.said.bad ? ' bad' : ''}`} role={o.said.bad ? 'alert' : 'status'}>{o.said.line}</span> : null}
        </PopoverContent>
      </Popover>
    </span>
  );
};
