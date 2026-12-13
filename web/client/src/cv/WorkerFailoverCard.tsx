/**
 * 设置页「自动切备（只读）」状态卡片（UI-B4′）。
 * 仅只读展示本地 covey/app/auto_fallback.py 当前配置（是否开启、重试阈值、目标备用模型），
 * 不发写操作、不替换本地 auto_fallback.py 切换逻辑。
 */
import React from 'react';
import type { SettingsAutoFallback } from '@shared/api.interface';
import './worker-failover.css';

export const WorkerFailoverCard: React.FC<{ status?: SettingsAutoFallback | null }> = ({ status }) => {
  if (!status) return null;
  const target: string = status.target_label || [status.harness, status.model, status.effort].filter(Boolean).join(' · ') || '未配置';
  return (
    <section className="st-sec" id="st-sec-failover" data-testid="worker-failover-card">
      <h3 className="st-h">自动切备（只读）</h3>
      <div className="wf-card">
        <div className="wf-card-head">
          <span className="wf-card-title">
            <i className={status.enabled ? 'st-dot ok' : 'st-dot never'} aria-hidden="true" />
            <span>资源不可用自动切备用模型</span>
          </span>
          <span className={`wf-card-state short${status.enabled ? ' on' : ''}`}>
            {status.enabled ? '已启用' : '未启用'}
          </span>
        </div>
        <div className="wf-card-grid">
          <div className="wf-card-kv">
            <span className="wf-card-k">目标备用模型</span>
            <span className="wf-card-v" title={target}>{target}</span>
          </div>
          <div className="wf-card-kv">
            <span className="wf-card-k">触发阈值</span>
            <span className="wf-card-v">
              {status.enabled ? `连续重试 ${status.retries} 次仍受限后切备` : '已关闭（仅展示当前配置）'}
            </span>
          </div>
        </div>
        <p className="wf-card-note">
          只读展示本机 auto_fallback 当前生效配置；某话题触发自动切备后，话题页顶部会出现琥珀色提示条，支持一键切回原模型。
        </p>
      </div>
    </section>
  );
};
