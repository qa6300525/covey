/**
 * 网页工作台消息级「转给负责人」弹窗：
 * 选择任意可用专项的负责人，带上可选附言和该轮已同步的历史图片（经 reuse_images 免重传），直接发到负责人对话。
 */
import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Send } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { SnapshotProject } from '@shared/api.interface';
import { newOpId, useSnapshot } from '@client/src/hooks/use-workbench';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { sendOp } from './sendOp';
import { buildForwardToLeadPayload, selectableLeadProjects, type ShareRound } from './shareFormat';
import './share.css';

export interface ForwardLeadModalProps {
  sourceTitle: string;
  round: ShareRound;
  onClose: () => void;
}

export const ForwardLeadModal: React.FC<ForwardLeadModalProps> = ({ sourceTitle, round, onClose }) => {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { data: snap } = useSnapshot();
  const [query, setQuery] = useState<string>('');
  const [selectedKey, setSelectedKey] = useState<string>('');
  const [note, setNote] = useState<string>('');
  const [includeOwner, setIncludeOwner] = useState<boolean>(round.owner.length > 0);
  const [sending, setSending] = useState<boolean>(false);

  const projects = useMemo(
    () => selectableLeadProjects(snap?.projects ?? [], query),
    [snap?.projects, query],
  );

  const chosen: SnapshotProject | undefined = useMemo(
    () => projects.find((p) => p.key === selectedKey) ?? projects[0],
    [projects, selectedKey],
  );

  const payload = useMemo(
    () => buildForwardToLeadPayload([round], note, sourceTitle, includeOwner),
    [round, note, sourceTitle, includeOwner],
  );

  const submit = async (): Promise<void> => {
    if (!chosen?.lead_topic_key || sending) return;
    setSending(true);
    try {
      const res = await sendOp(
        {
          op_id: newOpId(),
          kind: 'say',
          topic_key: chosen.lead_topic_key,
          payload: {
            text: payload.text,
            ...(payload.reuseImages.length ? { reuse_images: payload.reuseImages } : {}),
          },
        },
        qc,
      );
      if (res.phase === 'done') {
        const dest = `/projects/${encodeURIComponent(chosen.key)}`;
        toast.success(`已转发给「${chosen.title}」负责人`, {
          action: { label: '去查看', onClick: () => navigate(dest) },
        });
        onClose();
      } else {
        toast.error(res.message || '转发失败，请稍后重试');
      }
    } finally {
      setSending(false);
    }
  };

  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog open onOpenChange={(next) => { if (!next) onClose(); }}>
        <DialogContent
          title="转发给专项负责人"
          size="md"
          noPadding
          className="shm-card shm-card-bui"
          aria-label="转发给专项负责人"
        >
          <div className="shm-body">
            <div className="shm-field">
              <label className="shm-label" htmlFor="fl-q">选择专项</label>
              <input
                id="fl-q"
                className="shm-in"
                value={query}
                placeholder="搜索专项名称或目标…"
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>

            <div className="shm-list">
              {projects.length ? projects.map((p) => (
                <button
                  key={p.key}
                  type="button"
                  className={`shm-row${chosen?.key === p.key ? ' on' : ''}`}
                  onClick={() => setSelectedKey(p.key)}
                >
                  <div className="shm-row-main">
                    <div className="shm-row-title">{p.title}</div>
                    {p.goal ? <div className="shm-row-sub">{p.goal}</div> : null}
                  </div>
                  <span className="shm-note">{p.status}</span>
                </button>
              )) : <p className="shm-note">没有找到可接收转发的专项</p>}
            </div>

            <div className="shm-field">
              <div className="shm-label">
                <span>附言（可选）</span>
                {round.owner.length > 0 ? (
                  <label className="shm-pick">
                    <input type="checkbox" checked={includeOwner} onChange={(e) => setIncludeOwner(e.target.checked)} />
                    <span>一并带上原提问</span>
                  </label>
                ) : null}
              </div>
              <textarea
                className="shm-ta"
                value={note}
                placeholder="写一句交代，比如：帮我拆成话题跟进一下（可不填）"
                onChange={(e) => setNote(e.target.value)}
              />
            </div>

            <p className="shm-note">
              将转发约 {payload.text.length} 字正文{payload.reuseImages.length ? `，并自动附带 ${payload.reuseImages.length} 张历史图片（免重传）` : ''}。
            </p>
          </div>

          <div className="shm-foot">
            <button type="button" className="shm-btn" onClick={onClose}>取消</button>
            <button type="button" className="shm-btn pri" disabled={!chosen || sending} onClick={() => void submit()}>
              <Send /> {sending ? '转发中…' : chosen ? `发给「${chosen.title}」负责人` : '发给负责人'}
            </button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
};
