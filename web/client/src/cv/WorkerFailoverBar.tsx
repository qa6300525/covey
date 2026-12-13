/**
 * 话题页顶栏下方的「已自动切备」琥珀色提示条 + 一键切回原模型（UI-B4′）。
 * 强制挂载在 TopicPage.tsx（绝不碰 Conversation.tsx）。
 * 仅读取 topic.config.fallback 只读字段，一键切回走现有标准 switch 操作（不改本地 auto_fallback.py 核心逻辑）。
 */
import React, { useState } from 'react';
import { RotateCcw } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { SnapshotTopic, SwitchPayload } from '@shared/api.interface';
import { getPeerByUrl, peerUrlForTopic, rawPeerWorkspace } from '@client/src/api/peer';
import { newOpId, SNAPSHOT_KEY, turnsKey, usePeers, useSettingsForTopic } from '@client/src/hooks/use-workbench';
import { isRunning, toneOf } from './lib';
import { opWords, plainReceipt } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import './worker-failover.css';

export const WorkerFailoverBar: React.FC<{ topic: SnapshotTopic | undefined }> = ({ topic }) => {
  const qc = useQueryClient();
  const peers = usePeers();
  const [busySend, setBusySend] = useState<boolean>(false);
  const { data: settings } = useSettingsForTopic(topic?.key);
  const cfg = topic?.config;
  const fallback = cfg?.fallback;
  if (!topic || !cfg || !fallback?.active || !fallback.origin_model) return null;

  const running: boolean = isRunning(topic) || toneOf(topic) === 'queued';
  const currentLabel: string = fallback.current_label || topic.model_name || cfg.model;
  const originLabel: string = fallback.origin_label || fallback.origin_model;
  const fullTitle = `当前已自动切至备用模型：${currentLabel}（原模型：${originLabel}）`;

  const onRestore = (): void => {
    if (busySend || running) return;
    const peerUrl = peerUrlForTopic(topic.key);
    const peer = peerUrl ? (peers.find((p) => p.url === peerUrl) ?? getPeerByUrl(peerUrl)) : null;
    const workspace = peerUrl && peer
      ? rawPeerWorkspace(cfg.workspace, peer, settings?.data?.launch?.preselect.workspace || 'workspace')
      : cfg.workspace;
    const payload: SwitchPayload = {
      model: fallback.origin_model,
      effort: fallback.origin_effort ?? '',
      work_mode: fallback.origin_work_mode ?? '',
      workspace,
      run_mode: cfg.run_mode,
      redaction: cfg.redaction,
    };
    setBusySend(true);
    const tip: string | number = toast.loading(`正在切回原模型 ${originLabel}…`);
    void (async (): Promise<void> => {
      try {
        const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'switch', topic_key: topic.key, payload: { ...payload } });
        if (r.phase === 'done') {
          toast.success(plainReceipt(r.message) || `已切回原模型 ${originLabel}`, { id: tip });
          void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
          void qc.invalidateQueries({ queryKey: turnsKey(topic.key) });
        } else if (r.phase === 'timeout') {
          toast.message(opWords(r.phase, r.message), { id: tip });
        } else {
          toast.error(opWords(r.phase, r.message), { id: tip });
        }
      } finally {
        setBusySend(false);
      }
    })();
  };

  return (
    <div className="wf-bar" role="status" data-testid="worker-failover-bar">
      <div className="wf-bar-head">
        <i className="wf-dot" aria-hidden="true" />
        <span className="wf-lead short">已自动切备</span>
      </div>
      <div className="wf-text" title={fullTitle} data-testid="worker-failover-summary">
        <span className="wf-to" data-testid="worker-failover-to">当前 {currentLabel}</span>
        <span className="wf-sep" aria-hidden="true">·</span>
        <span className="wf-origin" data-testid="worker-failover-origin">原模型 {originLabel}</span>
      </div>
      <button
        type="button"
        className="btn sm wf-restore-btn"
        disabled={busySend || running}
        title={running ? '当前轮还在运行，请等待结束或先停止再切回原模型' : `一键切回原模型：${originLabel}`}
        data-testid="worker-failover-restore-btn"
        onClick={onRestore}
      >
        <RotateCcw size={13} aria-hidden="true" />
        <span>{busySend ? '切回中…' : '切回原模型'}</span>
      </button>
    </div>
  );
};
