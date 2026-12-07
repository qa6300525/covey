import React, { useMemo, useState } from 'react';
import { Activity, ChevronDown, ChevronUp, Loader2 } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { LaunchModel, ModelHealthBadge, SettingsOption } from '@shared/api.interface';
import { newOpId, PEER_SETTINGS_KEY, SETTINGS_KEY, usePeerSettings, useSettings } from '@client/src/hooks/use-workbench';
import { CustomSelect, HealthDot, type CustomSelectOption } from './CustomSelect';
import { sortModels } from './modelSort';
import {
  harnessOptions,
  onDevice,
  pickHarness,
  pickModel,
  pickProvider,
  pickWorkspace,
  providerOptions,
  summaryTags,
  type LaunchBox,
} from './launch';
import { opWords } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import './settings.css';
import './launch.css';
import './picker.css';

/** 面板只用到的那几样：开新话题的 LaunchBox 是，话题页换配置（v20）也拼得出。
 *  fixedPlace（v36，负责人的换配置）：不画工作区、运行方式两行，选择里照带原值（负责人留在它读的地方） */
export type PanelBox = Pick<LaunchBox, 'data' | 'sel' | 'edit' | 'setRedaction' | 'peerUrl'> & { fixedPlace?: boolean };

function bestHealth(models: LaunchModel[]): ModelHealthBadge | undefined {
  if (models.some((x) => x.health?.state === 'healthy')) {
    return { state: 'healthy', label: '可用', detail: '有近期可用模型' };
  }
  if (models.some((x) => x.health?.state === 'degraded')) {
    return { state: 'degraded', label: '重试中', detail: '有模型正在异常重试' };
  }
  if (models.length > 0 && models.every((x) => x.health?.state === 'cooldown')) {
    return models[0].health;
  }
  return undefined;
}

/** 配置面板：自定义分段 Harness/预算 + 带可用性标签与一键探活的模型选择器 */
export const LaunchPanel: React.FC<{ box: PanelBox; className?: string; foot?: React.ReactNode }> = ({ box, className, foot }) => {
  // 面板开着（挂着）时设置每 10 秒取一次：模型可用的小绿点、测一下的结果在里面
  useSettings(true);
  usePeerSettings(!!box.peerUrl, box.peerUrl);
  const { data, sel } = box;
  const qc = useQueryClient();
  const [probing, setProbing] = useState<string>('');
  const m: LaunchModel | undefined = data.models.find((x: LaunchModel) => x.key === sel.model);
  const harness = m?.harness ?? '';
  const provider = m?.provider ?? '';
  const harnesses = useMemo(() => harnessOptions(data), [data]);
  const providers = useMemo(() => providerOptions(data, harness), [data, harness]);
  const visibleModels = useMemo(
    () => data.models.filter((x: LaunchModel) => x.harness === harness && x.provider === provider),
    [data.models, harness, provider],
  );
  const modelChoices: CustomSelectOption[] = useMemo(
    () =>
      sortModels(
        visibleModels,
        (x: LaunchModel) => x.key,
        (x: LaunchModel) => x.label,
        (x: LaunchModel) => x.health,
      ).map(({ item: x, family }) => ({
        value: x.key,
        text: x.label,
        group: family.label,
        health: x.health,
      })),
    [visibleModels],
  );
  const modelSummary = useMemo(() => {
    const ok = visibleModels.filter((x) => x.health?.state === 'healthy').length;
    const cool = visibleModels.filter((x) => x.health?.state === 'cooldown' || x.health?.state === 'degraded').length;
    const parts = [`共 ${visibleModels.length} 个模型`];
    if (ok) parts.push(`${ok} 可用`);
    if (cool) parts.push(`${cool} 异常/冷却`);
    return parts.join(' · ');
  }, [visibleModels]);

  const budgets = m?.budgets ?? [];
  const modes: CustomSelectOption[] = (m?.work_modes ?? []).map((v: string) => ({ value: v, text: m?.work_mode_texts?.[v] ?? v }));
  const device: boolean = onDevice(data, sel);
  const place: boolean = !box.fixedPlace;

  const runProbe = (keys: string[], tag: string): void => {
    if (!keys.length || probing) return;
    setProbing(tag);
    const payload = keys.length === 1 ? { what: 'probe_model', model: keys[0] } : { what: 'probe_model', models: keys.slice(0, 6) };
    void (async (): Promise<void> => {
      try {
        const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'settings', payload }, undefined, undefined, 45000, box.peerUrl);
        if (r.phase === 'done') {
          toast.success(r.message || '探活完成');
        } else {
          toast.error(opWords(r.phase, r.message));
        }
        const key = box.peerUrl ? PEER_SETTINGS_KEY : SETTINGS_KEY;
        void qc.invalidateQueries({ queryKey: key });
        window.setTimeout(() => void qc.invalidateQueries({ queryKey: key }), 1500);
      } finally {
        setProbing('');
      }
    })();
  };

  return (
    <div className={`lx-panel${className ? ` ${className}` : ''}`}>
      <div className="mp-wrap">
        {/* 第一行：Harness 分段切换 + 供应商 */}
        <div className="mp-row">
          <div className="mp-field">
            <span className="mp-label">Harness</span>
            {harnesses.length <= 1 ? (
              <span className="mp-static-chip">{harnesses[0]?.text ?? harness}</span>
            ) : (
              <div className="mp-seg" role="radiogroup" aria-label="Harness">
                {harnesses.map((h: SettingsOption) => {
                  const hHealth = bestHealth(data.models.filter((x) => x.harness === h.value));
                  const on = h.value === harness;
                  return (
                    <button
                      key={h.value}
                      type="button"
                      role="radio"
                      aria-checked={on}
                      className={`mp-seg-btn${on ? ' on' : ''}`}
                      onClick={() => box.edit((d, s) => pickHarness(d, s, h.value))}
                    >
                      <HealthDot health={hHealth} />
                      <span>{h.text}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="mp-field grow">
            <span className="mp-label">供应商</span>
            {providers.length <= 1 ? (
              <span className="mp-static-chip">{providers[0]?.text ?? '自带'}</span>
            ) : providers.length <= 4 ? (
              <div className="mp-seg" role="radiogroup" aria-label="供应商">
                {providers.map((p: SettingsOption) => {
                  const pHealth = bestHealth(data.models.filter((x) => x.harness === harness && x.provider === p.value));
                  const on = p.value === provider;
                  return (
                    <button
                      key={p.value}
                      type="button"
                      role="radio"
                      aria-checked={on}
                      className={`mp-seg-btn${on ? ' on' : ''}`}
                      onClick={() => box.edit((d, s) => pickProvider(d, s, p.value))}
                    >
                      <HealthDot health={pHealth} />
                      <span>{p.text}</span>
                    </button>
                  );
                })}
              </div>
            ) : (
              <CustomSelect
                label="供应商"
                compact
                showHealthDot
                options={providers.map((p: SettingsOption) => ({
                  value: p.value,
                  text: p.text,
                  health: bestHealth(data.models.filter((x) => x.harness === harness && x.provider === p.value)),
                }))}
                value={provider}
                onPick={(v: string) => box.edit((d, s) => pickProvider(d, s, v))}
              />
            )}
          </div>
        </div>

        {/* 第二行：模型主选择器（带彩色可用性徽章）+ 一键测活 */}
        <div className="mp-row">
          <div className="mp-field grow">
            <span className="mp-label">模型</span>
            <div className="mp-model-bar">
              <CustomSelect
                label="模型"
                searchable
                searchPlaceholder="搜索模型…"
                showHealthDot
                options={modelChoices}
                value={sel.model}
                onPick={(v: string) => box.edit((d, s) => pickModel(d, s, v))}
                headerSummary={modelSummary}
                headerAction={
                  visibleModels.length > 1 ? (
                    <button
                      type="button"
                      className="cs-head-act"
                      disabled={!!probing}
                      title="探活当前列表前 4 个模型并刷新标签"
                      onClick={() => runProbe(visibleModels.slice(0, 4).map((x) => x.key), 'batch')}
                    >
                      {probing === 'batch' ? <Loader2 className="mp-spin" style={{ width: 12, height: 12 }} /> : <Activity style={{ width: 12, height: 12 }} />}
                      <span>{probing === 'batch' ? '检测中…' : '测前 4 个'}</span>
                    </button>
                  ) : null
                }
              />
              {sel.model ? (
                <button
                  type="button"
                  className="mp-probe-btn"
                  disabled={!!probing}
                  title="向当前所选模型发一次轻量探活请求，立刻更新可用性标签"
                  onClick={() => runProbe([sel.model], 'one')}
                >
                  {probing === 'one' ? <Loader2 className="mp-spin" aria-hidden="true" /> : <Activity aria-hidden="true" />}
                  <span>{probing === 'one' ? '检测中…' : '测一下'}</span>
                </button>
              ) : null}
            </div>
          </div>
        </div>

        {/* 第三行：思考预算（<=5 档直接分段按钮，一步点选） */}
        <div className="mp-row">
          <div className="mp-field grow">
            <span className="mp-label">思考预算</span>
            {budgets.length <= 1 ? (
              <span className="mp-static-chip">{budgets[0]?.text ?? (sel.effort || '模型自动管理')}</span>
            ) : budgets.length <= 5 ? (
              <div className="mp-seg" role="radiogroup" aria-label="思考预算">
                {budgets.map((b: SettingsOption) => {
                  const on = b.value === sel.effort;
                  return (
                    <button
                      key={b.value}
                      type="button"
                      role="radio"
                      aria-checked={on}
                      className={`mp-seg-btn${on ? ' on' : ''}`}
                      onClick={() => box.edit((_d, s) => ({ ...s, effort: b.value }))}
                    >
                      {b.text}
                    </button>
                  );
                })}
              </div>
            ) : (
              <CustomSelect
                label="思考预算"
                compact
                options={budgets.map((b: SettingsOption) => ({ value: b.value, text: b.text }))}
                value={sel.effort}
                onPick={(v: string) => box.edit((_d, s) => ({ ...s, effort: v }))}
              />
            )}
          </div>
        </div>

        {/* 附加配置区（普通话题：工作区、运行方式、工作模式、脱敏） */}
        {modes.length || place || m?.redaction ? (
          <div className="mp-extras">
            {place ? (
              <div className="mp-extra-item">
                <span className="mp-label">工作区</span>
                <CustomSelect
                  label="工作区"
                  compact
                  searchable
                  searchPlaceholder="搜索工作区…"
                  options={data.workspaces.map((w) => ({ value: w.name, text: w.device ? `${w.name}（${w.device}）` : w.name }))}
                  value={sel.workspace}
                  onPick={(v: string) => box.edit((d, s) => pickWorkspace(d, s, v))}
                />
              </div>
            ) : null}
            {place ? (
              <div className="mp-extra-item">
                <span className="mp-label">运行方式</span>
                <CustomSelect
                  label="运行方式"
                  compact
                  options={data.run_modes.map((r) => ({
                    value: r.value,
                    text: r.text,
                    disabled: device && r.value === 'worktree' ? '设备上只能原目录' : undefined,
                  }))}
                  value={device ? 'direct' : sel.run_mode}
                  onPick={(v: string) => box.edit((_d, s) => ({ ...s, run_mode: v }))}
                />
                {device ? <span className="mp-extra-note">设备上只能原目录</span> : null}
              </div>
            ) : null}
            {modes.length ? (
              <div className="mp-extra-item">
                <span className="mp-label">工作模式</span>
                <CustomSelect
                  label="工作模式"
                  compact
                  options={modes}
                  value={sel.work_mode}
                  onPick={(v: string) => box.edit((_d, s) => ({ ...s, work_mode: v }))}
                />
              </div>
            ) : null}
            {m?.redaction ? (
              <div className="mp-extra-item">
                <span className="mp-label">脱敏</span>
                <div className="mp-seg" role="radiogroup" aria-label="敏感词脱敏">
                  {[
                    { value: 'off', text: '不脱敏' },
                    { value: 'on', text: '脱敏' },
                  ].map((opt) => (
                    <button
                      key={opt.value}
                      type="button"
                      role="radio"
                      aria-checked={sel.redaction === opt.value}
                      className={`mp-seg-btn${sel.redaction === opt.value ? ' on' : ''}`}
                      onClick={() => box.setRedaction(opt.value as 'on' | 'off')}
                    >
                      {opt.text}
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
      {foot}
    </div>
  );
};

/** 输入框上沿一行：左边“交给管家 / 开新话题”，开新话题时是当前选择的小标签和“调整” */
export const LaunchLine: React.FC<{ box: LaunchBox }> = ({ box }) => {
  const fresh: boolean = box.mode === 'new';
  return (
    <div className="lx-line">
      <div className="lx-switch" role="radiogroup" aria-label="这句话交给谁">
        <button type="button" role="radio" aria-checked={!fresh} className={fresh ? '' : 'on'} onClick={() => box.setMode('butler')}>交给管家</button>
        <button type="button" role="radio" aria-checked={fresh} className={fresh ? 'on' : ''} onClick={() => box.setMode('new')}>开新话题</button>
      </div>
      {fresh ? (
        <>
          <div className="lx-tags">
            {summaryTags(box.data, box.sel).map((t: string, i: number) => (
              <span className="lx-tag" key={`${i}-${t}`}>{t}</span>
            ))}
          </div>
          <button type="button" className="lx-edit" aria-expanded={box.open} onClick={() => box.setOpen(!box.open)}>
            {box.open ? '收起' : '换配置'}
            {box.open ? <ChevronUp /> : <ChevronDown />}
          </button>
        </>
      ) : null}
    </div>
  );
};

/** 发出后的一行：独立 worktree 的提示、回执、失败原因 */
export const LaunchNote: React.FC<{ box: LaunchBox }> = ({ box }) => {
  const worktree: boolean = box.sel.run_mode === 'worktree' && !onDevice(box.data, box.sel);
  return (
    <>
      {worktree ? <div className="lx-hint">独立 worktree 要在飞书启动卡上点开始（建 worktree 只有启动卡能做）</div> : null}
      {box.phase === 'sending' ? <div className="lx-hint">正在开话题…</div> : null}
      {box.phase === 'failed' ? <div className="lx-hint bad" role="alert">{box.message}</div> : null}
      {box.phase === 'late' ? <div className="lx-hint" role="status">{box.message}</div> : null}
      {box.phase === 'done' && box.message ? <div className="lx-hint" role="status">{box.message}</div> : null}
    </>
  );
};
