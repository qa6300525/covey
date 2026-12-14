/**
 * 设置页「资源不可用自动切备」配置卡片（T338 / M901）。
 * 支持网页直接开关、设置重试次数与目标备用模型/思考预算，写入 main-thread.json 覆盖环境变量默认。
 * 若旧版 Bridge 未返回 editable 或未传 onSave，则自动降级为只读展示。
 */
import React, { useEffect, useMemo, useState } from 'react';
import type { LaunchModel, SettingsAutoFallback } from '@shared/api.interface';
import { CustomSelect, type CustomSelectOption } from './CustomSelect';
import { sortModels } from './modelSort';
import './worker-failover.css';

const RETRY_PRESETS: readonly number[] = [0, 1, 2, 3, 5];

function splitModelKey(key: string): { harness: string; model: string } {
  const idx = key.indexOf(':');
  if (idx <= 0) return { harness: key.trim(), model: '' };
  return { harness: key.slice(0, idx).trim(), model: key.slice(idx + 1).trim() };
}

export const WorkerFailoverCard: React.FC<{
  status?: SettingsAutoFallback | null;
  launchModels?: LaunchModel[];
  saving?: boolean;
  receipt?: React.ReactNode;
  onSave?: (payload: { enabled: boolean; retries: number; harness: string; model: string; effort: string }) => void;
}> = ({ status, launchModels = [], saving = false, receipt, onSave }) => {
  const initialKey = status?.harness ? (status.model ? `${status.harness}:${status.model}` : status.harness) : '';
  const [enabled, setEnabled] = useState<boolean>(status?.enabled === true);
  const [retriesInput, setRetriesInput] = useState<string>(String(status?.retries ?? 3));
  const [modelKey, setModelKey] = useState<string>(initialKey);
  const [effort, setEffort] = useState<string>(status?.effort ?? '');

  useEffect(() => {
    if (!status) return;
    setEnabled(status.enabled === true);
    setRetriesInput(String(status.retries ?? 3));
    setModelKey(status.harness ? (status.model ? `${status.harness}:${status.model}` : status.harness) : '');
    setEffort(status.effort ?? '');
  }, [status?.enabled, status?.retries, status?.harness, status?.model, status?.effort]);

  const sortedModels = useMemo(
    () => sortModels(launchModels, (m: LaunchModel) => m.key, (m: LaunchModel) => m.label, (m: LaunchModel) => m.health),
    [launchModels],
  );

  const selectedModel = useMemo(
    () => launchModels.find((m: LaunchModel) => m.key === modelKey) ?? null,
    [launchModels, modelKey],
  );

  const modelOptions: CustomSelectOption[] = useMemo(() => {
    const opts: CustomSelectOption[] = sortedModels.map(({ item, family }) => ({
      value: item.key,
      text: `${item.label} · ${item.harness_title}`,
      group: family.label,
      health: item.health,
    }));
    if (modelKey && !opts.some((o) => o.value === modelKey)) {
      opts.unshift({
        value: modelKey,
        text: status?.target_label || modelKey,
        group: '当前配置',
      });
    }
    return opts;
  }, [sortedModels, modelKey, status?.target_label]);

  const budgetOptions = useMemo(() => {
    const list = selectedModel?.budgets ?? [];
    if (!list.length) return [];
    const opts = [{ value: '', text: '模型默认预算' }, ...list.map((b) => ({ value: b.value, text: b.text }))];
    if (effort && !opts.some((o) => o.value === effort)) {
      opts.push({ value: effort, text: effort });
    }
    return opts;
  }, [selectedModel, effort]);

  if (!status) return null;

  const targetLabel: string =
    status.target_label || [status.harness, status.model, status.effort].filter(Boolean).join(' · ') || '未配置';
  const editable: boolean = !!onSave && status.editable !== false;

  const trimmedRetries = retriesInput.trim();
  const parsedRetries = trimmedRetries === '' ? NaN : Number(trimmedRetries);
  const retriesValid = Number.isInteger(parsedRetries) && parsedRetries >= 0 && parsedRetries <= 10;
  const { harness, model } = splitModelKey(modelKey);
  const targetMissing = enabled && !harness;
  const invalidMsg = !retriesValid
    ? '重试次数需为 0–10 之间的整数'
    : targetMissing
      ? '开启自动切备时请先选择目标备用模型'
      : '';

  const origKey = status.harness ? (status.model ? `${status.harness}:${status.model}` : status.harness) : '';
  const dirty =
    enabled !== status.enabled
    || (retriesValid && parsedRetries !== status.retries)
    || modelKey !== origKey
    || effort !== (status.effort ?? '');

  const handleModelPick = (nextKey: string): void => {
    setModelKey(nextKey);
    const nextModel = launchModels.find((m: LaunchModel) => m.key === nextKey);
    if (nextModel) {
      const levels = (nextModel.budgets ?? []).map((b) => b.value);
      if (effort && levels.length && !levels.includes(effort)) {
        setEffort(nextModel.default_budget || nextModel.start_budget || '');
      }
    }
  };

  const handleSave = (): void => {
    if (!onSave || invalidMsg || !retriesValid) return;
    onSave({
      enabled,
      retries: parsedRetries,
      harness,
      model,
      effort: effort.trim(),
    });
  };

  return (
    <section className="st-sec" id="st-sec-failover" data-testid="worker-failover-card">
      <div className="st-sec-hd">
        <h3 className="st-h">资源不可用自动切备</h3>
        <div className="st-sec-badges">
          <span className={`wf-card-state short${status.enabled ? ' on' : ''}`}>
            {status.enabled ? '已启用' : '未启用'}
          </span>
          <span className="st-mode-badge">
            {editable ? '改完点保存生效' : '只读'}
          </span>
        </div>
      </div>

      {editable ? (
        <div className="st-list">
          <div className="st-r st-sw-r">
            <div className="st-c">
              <div className="st-l2">启用自动切备</div>
              <div className="st-hint2">
                配额耗尽或模型不可用时，按重试次数自动切换至备用模型并续跑；管家话题不参与切备。
              </div>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={enabled}
              aria-label="启用自动切备"
              data-testid="failover-enabled-switch"
              className={`st-sw${enabled ? ' on' : ''}`}
              disabled={saving}
              onClick={() => setEnabled((v: boolean) => !v)}
            >
              <i />
            </button>
          </div>

          <div className="st-r">
            <div className="st-l">触发重试次数</div>
            <div className="st-c wf-ctrl-col">
              <div className="wf-inline">
                <div className="st-opts" role="radiogroup" aria-label="重试次数快捷档位">
                  {RETRY_PRESETS.map((n: number) => (
                    <button
                      key={n}
                      type="button"
                      role="radio"
                      aria-checked={retriesValid && parsedRetries === n}
                      className={`st-opt sm${retriesValid && parsedRetries === n ? ' on' : ''}`}
                      disabled={saving}
                      onClick={() => setRetriesInput(String(n))}
                    >
                      {n === 0 ? '0 次（直接切）' : `${n} 次`}
                    </button>
                  ))}
                </div>
                <label className="wf-num-wrap">
                  <input
                    type="number"
                    min={0}
                    max={10}
                    step={1}
                    value={retriesInput}
                    disabled={saving}
                    aria-label="自定义重试次数"
                    data-testid="failover-retries-input"
                    className="st-in-t wf-num"
                    onChange={(e: React.ChangeEvent<HTMLInputElement>) => setRetriesInput(e.target.value)}
                  />
                  <span className="st-faint">次（0–10）</span>
                </label>
              </div>
            </div>
          </div>

          <div className="st-r">
            <div className="st-l">目标备用模型</div>
            <div className="st-c wf-ctrl-col">
              {modelOptions.length > 0 ? (
                <div className="wf-model-row">
                  <div className="wf-model-sel">
                    <CustomSelect
                      label="目标备用模型"
                      searchable
                      showHealthDot
                      options={modelOptions}
                      value={modelKey}
                      disabled={saving}
                      onPick={handleModelPick}
                    />
                  </div>
                  {budgetOptions.length > 0 ? (
                    <div className="wf-effort-sel">
                      <CustomSelect
                        label="思考预算"
                        options={budgetOptions}
                        value={effort}
                        disabled={saving}
                        onPick={setEffort}
                      />
                    </div>
                  ) : null}
                </div>
              ) : (
                <input
                  className="st-in-t"
                  value={modelKey}
                  disabled={saving}
                  placeholder="格式：harness:model，例如 agy:gemini-4-neon"
                  aria-label="目标备用模型"
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => setModelKey(e.target.value)}
                />
              )}
              {!budgetOptions.length ? (
                <input
                  className="st-in-t wf-effort-inp"
                  value={effort}
                  disabled={saving}
                  placeholder="思考预算（可选，例如 medium / high）"
                  aria-label="思考预算"
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => setEffort(e.target.value)}
                />
              ) : null}
            </div>
          </div>

          <div className="st-bar">
            <span className={`st-why${invalidMsg ? ' bad' : ''}`}>
              {invalidMsg
                || (status.source === 'settings'
                  ? `当前生效：${status.enabled ? `${targetLabel}（重试 ${status.retries} 次后切备）` : '已关闭'} · 来源：网页配置`
                  : `当前生效：${status.enabled ? `${targetLabel}（重试 ${status.retries} 次后切备）` : '已关闭'} · 来源：环境变量默认`)}
            </span>
            <button
              type="button"
              className="btn sm pri"
              disabled={saving || !dirty || !!invalidMsg}
              onClick={handleSave}
              data-testid="failover-save-btn"
            >
              {saving ? '保存中…' : '保存自动切备配置'}
            </button>
          </div>
        </div>
      ) : (
        <div className="wf-card">
          <div className="wf-card-head">
            <span className="wf-card-title">
              <i className={status.enabled ? 'st-dot ok' : 'st-dot never'} aria-hidden="true" />
              <span>资源不可用自动切备用模型</span>
            </span>
          </div>
          <div className="wf-card-grid">
            <div className="wf-card-kv">
              <span className="wf-card-k">目标备用模型</span>
              <span className="wf-card-v" title={targetLabel}>{targetLabel}</span>
            </div>
            <div className="wf-card-kv">
              <span className="wf-card-k">触发阈值</span>
              <span className="wf-card-v">
                {status.enabled ? `连续重试 ${status.retries} 次仍受限后切备` : '已关闭'}
              </span>
            </div>
          </div>
        </div>
      )}
      {receipt}
      <p className="st-note">
        某话题触发自动切备后，话题页顶部会出现琥珀色提示条并支持一键切回原模型；脱敏与只读群权限不会被放宽。
      </p>
    </section>
  );
};
