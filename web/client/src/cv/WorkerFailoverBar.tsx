/** 话题顶栏下方的「已切到备用模型」琥珀色提示条与一键切回按钮。 */
import React from 'react';
import { RotateCcw } from 'lucide-react';
import { toast } from 'sonner';
import type { ModelCatalogHarness, TopicWorkerFailover } from '@shared/api.interface';
import { newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { opWords, plainReceipt } from './opWords';
import { useOutboxOp, type OpResult } from './sendOp';
import { formatTopicFailoverBar, workerRestorePayload } from './workerFailover';
import './worker-failover.css';

export const WorkerFailoverBar: React.FC<{
  topicKey: string;
  topicLabel?: string;
  failover?: TopicWorkerFailover;
}> = ({ topicKey, topicLabel, failover }) => {
  const op = useOutboxOp(`worker-backup-restore:${topicKey}`);
  const { data: settingsRes } = useSettings();
  const cfg = settingsRes?.data?.config;
  const catalog: readonly ModelCatalogHarness[] = cfg && !('error' in cfg) && Array.isArray(cfg.model_catalog)
    ? cfg.model_catalog
    : [];

  if (!failover || !topicKey) return null;

  const { lead, currentText, originText, fullTitle } = formatTopicFailoverBar(failover, catalog);
  const tagPrefix: string = topicLabel ? `${topicLabel}：` : '';

  const onRestore = (): void => {
    if (op.busy) return;
    void op
      .run({
        op_id: newOpId(),
        kind: 'settings',
        topic_key: topicKey,
        payload: workerRestorePayload(topicKey),
      })
      .then((r: OpResult) => {
        if (r.phase === 'done') {
          toast.success(`${tagPrefix}${plainReceipt(r.message) || '已切回原模型，下一条消息起生效'}`);
        } else if (r.phase === 'failed' || r.phase === 'unsent') {
          toast.error(`${tagPrefix}${opWords(r.phase, r.message)}`);
        } else {
          toast.message(`${tagPrefix}${opWords('timeout')}`);
        }
      });
  };

  return (
    <div className="wf-bar" role="status" data-testid="worker-failover-bar">
      <div className="wf-bar-head">
        <i className="wf-dot" aria-hidden="true" />
        <span className="wf-lead short">{lead}</span>
      </div>
      <div className="wf-text" title={fullTitle} data-testid="worker-failover-summary">
        <span className="wf-to" data-testid="worker-failover-to">{currentText}</span>
        <span className="wf-sep" aria-hidden="true">·</span>
        <span className="wf-origin" data-testid="worker-failover-origin">{originText}</span>
      </div>
      <button
        type="button"
        className="btn sm wf-restore-btn"
        disabled={op.busy}
        data-testid="worker-failover-restore-btn"
        onClick={onRestore}
      >
        <RotateCcw size={13} aria-hidden="true" />
        <span>{op.busy ? '切回中…' : '切回原模型'}</span>
      </button>
    </div>
  );
};
