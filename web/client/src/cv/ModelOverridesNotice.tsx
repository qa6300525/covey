/** 设置页「模型」区顶部的外部模型覆写只读提示条：标出被锁在旧版的档位与来源，并提供可展开的手动解除指引（不自动改外部环境）。 */
import React, { useEffect, useState } from 'react';
import { AlertTriangle, ChevronDown, Info } from 'lucide-react';
import type { SettingsModelOverrideItem, SettingsModelOverrides } from '@shared/api.interface';

const TIER_NAMES: Record<string, string> = {
  default: '默认',
  opus: 'Opus',
  sonnet: 'Sonnet',
  fable: 'Fable',
  haiku: 'Haiku',
};

export const tierLabelOf = (tier: string): string =>
  TIER_NAMES[tier] ?? (tier ? tier[0].toUpperCase() + tier.slice(1) : '模型');

export const defaultStepsOpen = (overrides?: SettingsModelOverrides): boolean =>
  overrides?.status === 'stale';

export const ModelOverridesNotice: React.FC<{ overrides?: SettingsModelOverrides }> = ({ overrides }) => {
  const items: SettingsModelOverrideItem[] = overrides?.items ?? [];
  const isStale: boolean = defaultStepsOpen(overrides);
  const [stepsOpen, setStepsOpen] = useState<boolean>(isStale);

  useEffect(() => {
    setStepsOpen(isStale);
  }, [isStale]);

  if (!overrides || items.length === 0) return null;

  const steps: string[] = overrides.steps ?? [];
  const Icon = isStale ? AlertTriangle : Info;

  return (
    <section
      className={`st-ov${isStale ? ' stale' : ''}`}
      role={isStale ? 'alert' : 'status'}
      aria-label={overrides.headline}
      data-testid="model-overrides-notice"
    >
      <div className="st-ov-head">
        <div className="st-ov-title">
          <Icon className="st-ov-ico" aria-hidden="true" />
          <span className="st-ov-h">{overrides.headline}</span>
        </div>
        {steps.length > 0 ? (
          <button
            type="button"
            className="st-ov-toggle"
            aria-expanded={stepsOpen}
            data-testid="model-overrides-toggle"
            onClick={() => setStepsOpen((open: boolean) => !open)}
          >
            <span>{stepsOpen ? '收起解除指引' : '查看解除指引'}</span>
            <ChevronDown className={`st-ov-chev${stepsOpen ? ' open' : ''}`} aria-hidden="true" />
          </button>
        ) : null}
      </div>

      {overrides.detail ? <p className="st-ov-desc">{overrides.detail}</p> : null}

      <ul className="st-ov-list">
        {items.map((item: SettingsModelOverrideItem, idx: number) => (
          <li
            key={`${item.source}-${item.tier}-${item.var}-${idx}`}
            className="st-ov-row"
            data-testid="model-overrides-item"
          >
            <div className="st-ov-main">
              <span className="st-ov-tier">{tierLabelOf(item.tier)}</span>
              <span className="st-ov-val">
                {item.pinned_display || item.pinned}
                {item.stale && (item.native_display || item.native) ? (
                  <span className="st-ov-arrow"> → CLI 原生已支持 {item.native_display || item.native}</span>
                ) : null}
              </span>
            </div>
            <div className="st-ov-meta">
              <span>{item.source_label}</span>
              {item.var ? <code className="st-ov-code">{item.var}</code> : null}
              {item.path ? <code className="st-ov-code">{item.path}</code> : null}
            </div>
          </li>
        ))}
      </ul>

      {stepsOpen && steps.length > 0 ? (
        <div className="st-ov-guide" data-testid="model-overrides-steps">
          <div className="st-ov-gh">解除步骤</div>
          <ol className="st-ov-steps">
            {steps.map((step: string, idx: number) => (
              <li key={idx}>{step}</li>
            ))}
          </ol>
        </div>
      ) : null}
    </section>
  );
};
