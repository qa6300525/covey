/** 管家大厅 / 专项顶部 & 设置页的「已切备用调度模型」状态条与一键切回按钮。 */
import React from 'react';
import { Link } from 'react-router-dom';
import { RotateCcw } from 'lucide-react';
import type { SettingsBackupStatus } from '@shared/api.interface';
import { newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { useOutboxOp } from './sendOp';
import { Receipt, type Ops } from './settingsOps';
import { useTick } from './ui';
import { backupRestorePayload, backupStatusOf, formatBackupSummary } from './schedulerBackup';
import './scheduler-backup.css';

/** 设置页「模型」页签内联横幅：使用设置页统一的 Ops 状态与回执 */
export const BackupActiveBanner: React.FC<{ status: SettingsBackupStatus; ops: Ops; now: number }> = ({ status, ops, now }) => {
  const { headline, meta } = formatBackupSummary(status, now);
  const phase = ops.st['backup_restore'];
  const busy: boolean = phase?.phase === 'saving';
  return (
    <div className="sb-banner" role="status" data-testid="settings-backup-active">
      <div className="sb-main">
        <i className="sb-dot" aria-hidden="true" />
        <div className="sb-copy">
          <div className="sb-title">{headline}</div>
          <div className="sb-meta">{meta}</div>
          {phase ? <Receipt s={phase} /> : null}
        </div>
      </div>
      <div className="sb-acts">
        <button
          type="button"
          className="btn sm sb-btn"
          disabled={busy}
          data-testid="settings-backup-restore-btn"
          onClick={() => void ops.run('backup_restore', backupRestorePayload(status))}
        >
          <RotateCcw size={13} aria-hidden="true" />
          <span>{busy ? '切回中…' : '切回原主模型'}</span>
        </button>
      </div>
    </div>
  );
};

/** 大厅（管家）与专项（负责人）顶部提示条：未切备时不占位；激活时标明当前备用模型并提供一键切回 */
export const SchedulerBackupBar: React.FC<{ role: 'butler' | 'lead' }> = ({ role }) => {
  const settingsQ = useSettings();
  const status: SettingsBackupStatus | null = backupStatusOf(settingsQ.data?.data);
  const now: number = Math.floor(useTick(30000));
  const op = useOutboxOp('scheduler:backup-restore');

  if (!status) return null;
  const { headline, meta } = formatBackupSummary(status, now);
  const bad: boolean = op.phase === 'failed' || op.phase === 'unsent';
  const roleWord: string = role === 'lead' ? '负责人' : '管家';

  return (
    <div className="sb-bar" role="status" data-testid="scheduler-backup-bar">
      <div className="sb-main">
        <i className="sb-dot" aria-hidden="true" />
        <div className="sb-copy">
          <div className="sb-title">
            <span>{headline}</span>
            <span className="sb-scope">仅{roleWord}调度</span>
          </div>
          <div className={`sb-meta${bad ? ' bad' : ''}`}>{op.line || meta}</div>
        </div>
      </div>
      <div className="sb-acts">
        <Link to="/settings/config" className="sb-link">设置</Link>
        {op.phase === 'done' ? null : (
          <button
            type="button"
            className="btn sm sb-btn"
            disabled={op.busy}
            data-testid="scheduler-backup-restore-btn"
            onClick={() => void op.run({ op_id: newOpId(), kind: 'settings', payload: backupRestorePayload(status) })}
          >
            <RotateCcw size={13} aria-hidden="true" />
            <span>{op.busy ? '切回中…' : '切回原主模型'}</span>
          </button>
        )}
      </div>
    </div>
  );
};
