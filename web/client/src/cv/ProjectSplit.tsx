import React, { useState } from 'react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { branchDraft, splitReason } from './projectBranch';
import { Sheet } from './Sheet';
import './join.css';

export const ProjectSplit: React.FC<{
  p: SnapshotProject;
  topics: SnapshotTopic[];
  fill: (draft: string) => string;
  onClose: () => void;
}> = ({ p, topics, fill, onClose }) => {
  const [keys, setKeys] = useState<string[]>([]);
  const [title, setTitle] = useState('');
  const [goal, setGoal] = useState('');
  const [review, setReview] = useState(false);
  const [error, setError] = useState('');
  const selected = topics.filter((t) => keys.includes(t.key));
  const stale = selected.length !== keys.length || selected.some((t) => splitReason(p, t));
  const draft = branchDraft(p, topics, keys, title, goal);
  const confirm = (): void => {
    if (!draft) return;
    if (!review) {
      setReview(true);
      return;
    }
    const why = fill(draft);
    if (why) {
      setError(why);
      return;
    }
    onClose();
    toast.message('已填入负责人对话，尚未发送。发送后以话题实际归属为准。');
  };
  return (
    <Sheet className="project-sheet" title={review ? '确认拆出新专项' : '拆出新专项'} onClose={onClose}>
      <div className="split-form" key={review ? 'review' : 'edit'}>
        {review ? (
          <>
            <div className="mj-confirm-msg">从「{p.title}」拆出 {keys.length} 个话题到「{title.trim()}」</div>
            <div className="split-goal">{goal.trim()}</div>
            <ul>{selected.map((t) => <li key={t.key}>{t.number ? `T${t.number} · ` : ''}{t.title}</li>)}</ul>
            <div className="mj-confirm-note">
              任务不中断，不用重选工作区，保留已有分支和 worktree。
              下一步只填写草稿，发送后由本专项负责人核对并一次拆出。以话题实际归属为准。
            </div>
          </>
        ) : (
          <>
            <label>新专项名称
              <input maxLength={40} value={title} placeholder="不超过 40 字" onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label>目标与完成标准
              <textarea rows={3} maxLength={2000} placeholder="要做到什么，怎样算完成" value={goal} onChange={(e) => setGoal(e.target.value)} />
            </label>
            <div>选择话题 · 已选 {keys.length} 个</div>
            <div className="split-topics">
              {topics.map((t) => {
                const why = splitReason(p, t);
                return (
                  <label key={t.key} className="split-topic">
                    <input type="checkbox" disabled={!!why} checked={keys.includes(t.key)}
                      onChange={(e) => setKeys(e.target.checked ? [...keys, t.key] : keys.filter((k) => k !== t.key))} />
                    <span>{t.number ? `T${t.number} · ` : ''}{t.title}{why ? <small>{why}</small> : null}</span>
                  </label>
                );
              })}
            </div>
          </>
        )}
        {stale ? (
          <div role="alert">话题归属或检查表有变化，不能按原选择拆出。
            <button type="button" className="btn sm" onClick={() => { setKeys([]); setReview(false); setError(''); }}>重新选择</button>
          </div>
        ) : error ? (
          <div role="alert">{error}
            <textarea aria-label="拆分指令" rows={5} readOnly value={draft} onFocus={(e) => e.target.select()} />
          </div>
        ) : null}
        <div className="mj-confirm-act">
          <button type="button" className="btn sm" onClick={() => {
            if (!review) return onClose();
            setError('');
            setReview(false);
          }}>{review ? '上一步' : '取消'}</button>
          <button type="button" className="btn sm pri" disabled={!draft} onClick={confirm}>
            {review ? '带入负责人对话' : '下一步'}
          </button>
        </div>
      </div>
    </Sheet>
  );
};
