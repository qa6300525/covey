/** 话题/专项就地改名、归属调整与头像更换：所有乐观意图统一由 data/pendingOps.ts 托管并在视图读取前叠加，
 *  不再在模块内维护 4 张独立意图表；仅在请求失败或 Covey 明确拒绝时撤回，超时进入“等 Covey 确认”。 */
import React, { useEffect, useRef, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { PROJECT_TITLE_MAX, TOPIC_TITLE_MAX, type ProjectAvatarName, type SnapshotProject, type SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSettings, useTurns } from '@client/src/hooks/use-workbench';
import { RENAME_MS } from '@client/src/data/topicRename';
import { AWAITING_CONFIRM_WORD } from './opWords';
import { sendOp } from './sendOp';
import { canDo } from './webOps';
import { topicAllows } from './groups';
import { topicDisplayTitle } from './topicText';

/** 这个部署能不能改名：Bridge 认 topic_rename */
export function useCanRename(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_rename');
}

/** 这个部署能不能给专项改名：Bridge 认 project_rename */
export function useCanProjectRename(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'project_rename');
}

/** 这个部署能不能跨专项移动话题归属：Bridge 认 topic_move */
export function useCanTopicMove(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'topic_move');
}

/** 这个部署能不能更换专项负责人头像：Bridge 认 project_avatar */
export function useCanProjectAvatar(): boolean {
  const ops: readonly string[] | undefined = useSettings().data?.data?.ops;
  return canDo(ops, 'project_avatar');
}

const clean = (s: string): string => s.split(/\s+/u).filter(Boolean).join(' ');

function rename(qc: QueryClient, t: SnapshotTopic, title: string): void {
  void sendOp({ op_id: newOpId(), kind: 'topic_rename', topic_key: t.key, payload: { title } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase === 'done') {
      if (!title) toast.message('已恢复成自动的标题');
      return;
    }
    if (r.phase === 'timeout') toast.message(`${AWAITING_CONFIRM_WORD}：改名留在发件箱里，Covey 收到后会生效`);
    else toast.error(r.message || '没改成');
  });
}

export function renameProject(qc: QueryClient, p: SnapshotProject, title: string): void {
  const cleaned: string = clean(title);
  if (!cleaned) {
    toast.error('专项名字不能为空');
    return;
  }
  if (cleaned === p.title) return;
  void sendOp({ op_id: newOpId(), kind: 'project_rename', project_key: p.key, payload: { title: cleaned } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase === 'done') return;
    if (r.phase === 'timeout') toast.message(`${AWAITING_CONFIRM_WORD}：专项改名留在发件箱里，Covey 收到后会生效`);
    else toast.error(r.message || '专项改名没成功');
  });
}

export function changeProjectAvatar(qc: QueryClient, p: SnapshotProject, avatar: ProjectAvatarName): void {
  if (p.avatar === avatar) return;
  void sendOp({ op_id: newOpId(), kind: 'project_avatar', project_key: p.key, payload: { avatar } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase === 'done') {
      toast.success('已更换专项头像');
      return;
    }
    if (r.phase === 'timeout') toast.message(`${AWAITING_CONFIRM_WORD}：更换头像留在发件箱里，Covey 收到后会生效`);
    else toast.error(r.message || '更换头像没成功');
  });
}

export function moveTopicToProject(qc: QueryClient, t: SnapshotTopic, targetProjectKey: string | null, targetTitle?: string): void {
  if (t.kind !== 'topic') {
    toast.error('管家和负责人主话题不能移动归属');
    return;
  }
  if (t.chat || t.outside || !topicAllows(t, 'topic_move')) {
    toast.error(t.outside ? '外部直答话题不能归入专项' : '群里的话题不能归入专项');
    return;
  }
  const curKey: string | null = t.project_key || null;
  const nextKey: string | null = targetProjectKey || null;
  if (curKey === nextKey) return;
  void sendOp({ op_id: newOpId(), kind: 'topic_move', topic_key: t.key, payload: { project_key: nextKey } }, qc, undefined, undefined, RENAME_MS).then((r) => {
    if (r.phase === 'done') {
      toast.success(nextKey ? `已归入专项「${targetTitle || '目标专项'}」` : '已移出专项');
      return;
    }
    if (r.phase === 'timeout') toast.message(`${AWAITING_CONFIRM_WORD}：归属调整留在发件箱里，Covey 收到后会生效`);
    else toast.error(r.message || '调整归属没成功');
  });
}

/** 专项就地改名输入框（侧栏与专项页头共用）：回车保存、Esc 取消、失焦保存，空名自动取消并提示 */
export const ProjectRenameInput: React.FC<{ p: SnapshotProject; onDone: () => void; hint?: boolean }> = ({ p, onDone, hint }) => {
  const qc: QueryClient = useQueryClient();
  const [text, setText] = useState<string>(p.title);
  const box = useRef<HTMLInputElement>(null);
  const done = useRef<boolean>(false);
  const composing = useRef<boolean>(false);
  useEffect(() => {
    box.current?.focus();
    box.current?.select();
  }, []);
  const finish = (save: boolean): void => {
    if (done.current) return;
    done.current = true;
    onDone();
    if (!save) return;
    const next: string = clean(text);
    if (!next) {
      toast.error('专项名字不能为空');
      return;
    }
    if (next === p.title) return;
    renameProject(qc, p, next);
  };
  return (
    <span className="rn-edit" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
      <input
        ref={box}
        className="rn-input"
        value={text}
        maxLength={PROJECT_TITLE_MAX}
        aria-label="专项名字"
        placeholder="输入专项名称"
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (composing.current || e.keyCode === 229 || e.nativeEvent.isComposing) return;
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            finish(true);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            finish(false);
          }
        }}
        onBlur={() => finish(true)}
      />
      {hint ? <span className="rn-hint">回车保存 · Esc 取消</span> : null}
    </span>
  );
};

/** 改名的输入框（页头和侧栏右键「改名」共用）：回车保存、Esc 取消、失焦也保存；清空保存是恢复成自动的标题。onDone 收起它 */
export const RenameInput: React.FC<{ t: SnapshotTopic; onDone: () => void; hint?: boolean }> = ({ t, onDone, hint }) => {
  const qc: QueryClient = useQueryClient();
  const [text, setText] = useState<string>(t.title);
  const box = useRef<HTMLInputElement>(null);
  const done = useRef<boolean>(false);
  const composing = useRef<boolean>(false);
  useEffect(() => {
    box.current?.focus();
    box.current?.select();
  }, []);
  const finish = (save: boolean): void => {
    if (done.current) return; // 回车保存以后输入框失焦，不再保存一次
    done.current = true;
    onDone();
    if (!save) return;
    const next: string = clean(text);
    if (!next) {
      if (t.title_custom) rename(qc, t, ''); // 清空：恢复成自动的标题；本来就是自动的就什么也不做
      return;
    }
    if (next === t.title) return;
    rename(qc, t, next);
  };
  return (
    <span className="rn-edit" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
      <input
        ref={box}
        className="rn-input"
        value={text}
        maxLength={TOPIC_TITLE_MAX}
        aria-label="话题名字"
        placeholder="清空保存就恢复自动的标题"
        onCompositionStart={() => { composing.current = true; }}
        onCompositionEnd={() => { composing.current = false; }}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (composing.current || e.keyCode === 229 || e.nativeEvent.isComposing) return;
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            finish(true);
          } else if (e.key === 'Escape') {
            e.preventDefault();
            finish(false);
          }
        }}
        onBlur={() => finish(true)}
      />
      {hint ? <span className="rn-hint">回车保存 · Esc 取消 · 清空恢复自动标题</span> : null}
    </span>
  );
};

/** 专项页头里的标题：电脑上点一下直接改名，手机上也可由 ⋯ 菜单「改名」进入行内输入框 */
export const ProjectTitleEdit: React.FC<{
  p: SnapshotProject;
  editing?: boolean;
  onEditingChange?: (v: boolean) => void;
  tapToEdit?: boolean;
}> = ({ p, editing: extEditing, onEditingChange, tapToEdit = true }) => {
  const can: boolean = useCanProjectRename() && p.status !== '已取消';
  const [innerEditing, setInnerEditing] = useState<boolean>(false);
  const editing: boolean = extEditing ?? innerEditing;
  const setEditing = (v: boolean): void => {
    setInnerEditing(v);
    onEditingChange?.(v);
  };
  if (!can) return <>{p.title}</>;
  if (editing) return <ProjectRenameInput p={p} onDone={() => setEditing(false)} hint={tapToEdit} />;
  if (!tapToEdit) return <>{p.title}</>;
  return (
    <span
      className="rn-name"
      role="button"
      tabIndex={0}
      title="点一下改名"
      onClick={(e: React.MouseEvent) => {
        e.stopPropagation();
        setEditing(true);
      }}
      onKeyDown={(e: React.KeyboardEvent) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          e.stopPropagation();
          setEditing(true);
        }
      }}
    >
      {p.title}
    </span>
  );
};

/** 页头里的标题：能改名时点一下（或键盘回车）变成输入框 */
export const TitleEdit: React.FC<{ t: SnapshotTopic }> = ({ t }) => {
  const can: boolean = useCanRename() && t.kind === 'topic' && topicAllows(t, 'topic_rename');
  const [editing, setEditing] = useState<boolean>(false);
  const { data: turnsData } = useTurns(t.key, !t.title);
  const shown: string = topicDisplayTitle(t, turnsData?.turns ?? []);
  if (!can) return <>{shown || '未命名话题'}</>;
  if (editing) return <RenameInput t={t} onDone={() => setEditing(false)} hint />;
  return (
    <span
      className="rn-name"
      role="button"
      tabIndex={0}
      title={t.title_custom ? '点一下改名（这是你起的名字，清空保存就恢复自动的标题）' : '点一下改名'}
      onClick={() => setEditing(true)}
      onKeyDown={(e: React.KeyboardEvent) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          setEditing(true);
        }
      }}
    >
      {shown || <span className="rn-empty">未命名话题</span>}
    </span>
  );
};
