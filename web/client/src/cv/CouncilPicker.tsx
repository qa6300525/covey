import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Sparkles, X } from 'lucide-react';
import type { CouncilAngle, LaunchModel } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { HealthDot } from './CustomSelect';
import { sortModels } from './modelSort';
import './council.css';

export interface CouncilDraft {
  models: string[];
  rounds: 1 | 2;
  angle: CouncilAngle;
}

export const DEFAULT_COUNCIL_DRAFT: CouncilDraft = {
  models: [],
  rounds: 2,
  angle: 'balanced',
};

const ANGLE_OPTIONS: Array<{ value: CouncilAngle; label: string }> = [
  { value: 'balanced', label: '均等评审' },
  { value: 'critique', label: '挑刺与风险' },
  { value: 'architecture', label: '架构与落地' },
];

export const ANGLE_LABEL: Record<string, string> = {
  balanced: '均等评审',
  critique: '挑刺与风险',
  architecture: '架构与落地',
};

/** 输入框上沿的「邀请模型讨论」触发按钮 + 多选浮层 */
export const CouncilTrigger: React.FC<{
  draft: CouncilDraft;
  onChange: (next: CouncilDraft) => void;
  currentModelKey?: string;
  disabled?: boolean;
}> = ({ draft, onChange, currentModelKey, disabled = false }) => {
  const [open, setOpen] = useState<boolean>(false);
  // 面板开着时设置每 10 秒取一次（模型可用的小绿点在里面）
  const { data: settings } = useSettings(open);
  const models = useMemo(
    () =>
      sortModels(
        settings?.data?.launch?.models ?? [],
        (m: LaunchModel) => m.key,
        (m: LaunchModel) => m.label,
        (m: LaunchModel) => m.health,
      ),
    [settings],
  );
  const wrapRef = useRef<HTMLSpanElement | null>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e: MouseEvent): void => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  if (!models.length) return null;

  const toggleModel = (key: string): void => {
    const has: boolean = draft.models.includes(key);
    const nextModels: string[] = has
      ? draft.models.filter((k: string) => k !== key)
      : draft.models.length >= 3
        ? draft.models
        : [...draft.models, key];
    onChange({ ...draft, models: nextModels });
  };
  const effectiveRounds: 1 | 2 = draft.models.length <= 1 ? 1 : draft.rounds;

  return (
    <span className="mc-trigger" ref={wrapRef}>
      <button
        type="button"
        className={`mc-invite${open || draft.models.length ? ' open' : ''}`}
        onClick={() => setOpen(!open)}
        title="在当前话题内邀请 1–3 个模型并行评审或互评，再由主模型汇总定稿"
        data-testid="council-invite"
      >
        <Sparkles />
        {draft.models.length ? `已选 ${draft.models.length} 个模型` : '邀请模型讨论'}
      </button>
      {open ? (
        <div className="mc-pop" role="dialog" aria-label="邀请模型讨论">
          <div className="mc-pop-hd">
            <span className="mc-pop-title"><Sparkles />邀请模型讨论</span>
            <span className="mc-pop-sub">最多选 3 个 · 只读评审</span>
          </div>
          <div className="mc-list" role="listbox" aria-multiselectable="true">
            {(() => {
              let lastGroup = '';
              return models.map(({ item: m, family }) => {
                const checked: boolean = draft.models.includes(m.key);
                const atMax: boolean = !checked && draft.models.length >= 3;
                const isMain: boolean = !!currentModelKey && m.key === currentModelKey;
                const needHead = family.label !== lastGroup;
                lastGroup = family.label;
                return (
                  <React.Fragment key={m.key}>
                    {needHead ? <div className="mc-group" role="presentation">{family.label}</div> : null}
                    <button
                      type="button"
                      role="option"
                      aria-selected={checked}
                      className={`mc-opt${checked ? ' on' : ''}`}
                      disabled={atMax}
                      onClick={() => toggleModel(m.key)}
                    >
                      <span className="mc-chk">{checked ? <Check /> : null}</span>
                      <HealthDot health={m.health} />
                      <span className="mc-mname" title={`${m.harness_title} · ${m.label}`}>{m.label}</span>
                      <span className="mc-mmeta">{m.harness_title}</span>
                      {isMain ? <span className="mc-main-note">主模型</span> : null}
                    </button>
                  </React.Fragment>
                );
              });
            })()}
          </div>
          <div className="mc-opts-row">
            <span className="mc-opts-label">讨论轮次</span>
            <div className="mc-seg" role="group" aria-label="讨论轮次">
              <button
                type="button"
                className={effectiveRounds === 1 ? 'on' : undefined}
                onClick={() => onChange({ ...draft, rounds: 1 })}
              >
                1 轮快评
              </button>
              <button
                type="button"
                className={effectiveRounds === 2 ? 'on' : undefined}
                disabled={draft.models.length < 2}
                title={draft.models.length < 2 ? '至少选 2 个模型才能开启交叉互评' : undefined}
                onClick={() => onChange({ ...draft, rounds: 2 })}
              >
                2 轮互评
              </button>
            </div>
          </div>
          <div className="mc-opts-row">
            <span className="mc-opts-label">评审视角</span>
            <div className="mc-seg" role="group" aria-label="评审视角">
              {ANGLE_OPTIONS.map((opt) => (
                <button
                  type="button"
                  key={opt.value}
                  className={draft.angle === opt.value ? 'on' : undefined}
                  onClick={() => onChange({ ...draft, angle: opt.value })}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
          <div className="mc-pop-foot">
            <span className="mc-pop-sub">
              {disabled
                ? '当前轮执行中，可先选好模型，结束后发送'
                : draft.models.length
                  ? '选好后在下方输入问题回车即发'
                  : '勾选受邀模型，主模型最后统一汇总'}
            </span>
            <button type="button" className="btn sm pri" onClick={() => setOpen(false)}>选好了</button>
          </div>
        </div>
      ) : null}
    </span>
  );
};

/** 已选受邀模型时，在输入框上方展示的紧凑芯片条 */
export const CouncilStrip: React.FC<{
  draft: CouncilDraft;
  onChange: (next: CouncilDraft) => void;
  currentModelKey?: string;
}> = ({ draft, onChange, currentModelKey }) => {
  const { data: settings } = useSettings();
  const modelMap = useMemo(() => {
    const m = new Map<string, LaunchModel>();
    for (const row of settings?.data?.launch?.models ?? []) m.set(row.key, row);
    return m;
  }, [settings]);

  if (!draft.models.length) return null;

  const remove = (key: string): void => {
    const nextModels = draft.models.filter((k: string) => k !== key);
    onChange({
      ...draft,
      models: nextModels,
      rounds: nextModels.length <= 1 ? 1 : draft.rounds,
    });
  };

  const cycleRounds = (): void => {
    if (draft.models.length < 2) return;
    onChange({ ...draft, rounds: draft.rounds === 2 ? 1 : 2 });
  };

  const cycleAngle = (): void => {
    const idx = ANGLE_OPTIONS.findIndex((o) => o.value === draft.angle);
    const next = ANGLE_OPTIONS[(idx + 1) % ANGLE_OPTIONS.length].value;
    onChange({ ...draft, angle: next });
  };

  return (
    <div className="mc-strip" data-testid="council-strip">
      <span className="mc-strip-hd"><Sparkles />讨论：</span>
      {draft.models.map((key: string) => {
        const m = modelMap.get(key);
        return (
          <span className="mc-chip" key={key}>
            {m ? <HealthDot health={m.health} /> : null}
            <span>{m?.label ?? key}</span>
            <button type="button" className="mc-chip-x" onClick={() => remove(key)} aria-label={`移除 ${m?.label ?? key}`}>
              <X />
            </button>
          </span>
        );
      })}
      <CouncilTrigger draft={draft} onChange={onChange} currentModelKey={currentModelKey} />
      <button
        type="button"
        className="mc-pill-btn"
        onClick={cycleRounds}
        disabled={draft.models.length < 2}
        title={draft.models.length >= 2 ? '点击切换 1 轮快评 / 2 轮互评' : '选 2 个以上模型可开启 2 轮互评'}
      >
        {draft.rounds === 2 && draft.models.length >= 2 ? '2 轮互评' : '1 轮快评'}
      </button>
      <button type="button" className="mc-pill-btn" onClick={cycleAngle} title="点击切换评审视角">
        {ANGLE_LABEL[draft.angle] ?? '均等评审'}
      </button>
      <button
        type="button"
        className="mc-clear"
        onClick={() => onChange({ ...DEFAULT_COUNCIL_DRAFT })}
      >
        清空
      </button>
    </div>
  );
};
