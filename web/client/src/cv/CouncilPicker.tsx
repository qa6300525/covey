import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, MessagesSquare, Sparkles, X } from 'lucide-react';
import { toast } from 'sonner';
import type { CouncilAngle, CouncilPreset, LaunchModel, SettingsConfigCouncil } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { addPending, patchPending } from '@client/src/lib/conv-store';
import { errorText } from './format';
import { useSendOutbox } from './sendOp';
import { buildCouncilPayload } from './councilPayload';
import './council.css';

export interface ModelFamily {
  id: string;
  label: string;
  rank?: number;
}

export function familyOfModel(m: LaunchModel): ModelFamily {
  const s = `${m.provider_name || ''} ${m.label} ${m.harness}`.toLowerCase();
  if (s.includes('claude') || s.includes('opus') || s.includes('sonnet')) return { id: 'claude', label: 'Claude', rank: 1 };
  if (s.includes('gpt') || s.includes('codex') || s.includes('o3') || s.includes('o4')) return { id: 'openai', label: 'OpenAI', rank: 2 };
  if (s.includes('gemini') || s.includes('agy')) return { id: 'gemini', label: 'Gemini', rank: 3 };
  return { id: m.harness || 'other', label: m.harness_title || m.harness || '其他', rank: 9 };
}

const HealthDot: React.FC<{ health?: LaunchModel['health'] }> = ({ health }) => {
  if (!health || !health.state || health.state === 'ok' || health.state === 'healthy') return null;
  return (
    <span
      className="dot tone-fail"
      title={health.detail || (health.state === 'degraded' ? '模型当前降级' : health.state)}
      style={{ marginRight: 4 }}
    />
  );
};

export interface SortedCouncilModel {
  item: LaunchModel;
  family: ModelFamily;
}

const MODE_OPTIONS: Array<{ value: 'chatroom' | 'classic'; label: string }> = [
  { value: 'chatroom', label: '主持讨论室' },
  { value: 'classic', label: '经典互评' },
];

const PRESET_OPTIONS: Array<{ value: CouncilPreset; label: string; hint: string }> = [
  { value: 'quick', label: '快速把关', hint: '跳过梳理与交锋，2 位异构盲审后直接出结论' },
  { value: 'debate', label: '方案辩论', hint: '高共识跳过交锋直出结论，有分歧定向交锋' },
  { value: 'deep', label: '深度共创', hint: '主方案/挑刺/架构分工立论，交锋修订合成方案' },
];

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

function pickDiverseGuests(models: SortedCouncilModel[], hostKey: string, maxCount = 3): string[] {
  if (!models.length) return [];
  const picked: string[] = [];
  const seenFamilies = new Set<string>();
  const isHealthy = (m: LaunchModel): boolean => m.health?.state !== 'degraded';

  // Pass 1: healthy models from distinct families, avoiding duplicating the host if possible
  for (const { item, family } of models) {
    if (picked.length >= maxCount) break;
    if (item.key === hostKey || !isHealthy(item) || seenFamilies.has(family.label)) continue;
    picked.push(item.key);
    seenFamilies.add(family.label);
  }
  // Pass 2: if fewer than 2 picked, allow same family or host model as long as healthy
  if (picked.length < 2) {
    for (const { item } of models) {
      if (picked.length >= maxCount) break;
      if (picked.includes(item.key) || !isHealthy(item)) continue;
      picked.push(item.key);
    }
  }
  // Pass 3: fallback to any remaining models so at least 2 are selected if catalog has >= 2
  if (picked.length < 2) {
    for (const { item } of models) {
      if (picked.length >= Math.min(2, models.length)) break;
      if (!picked.includes(item.key)) picked.push(item.key);
    }
  }
  return picked;
}

/** 独立的多模型讨论聊天室发起面板（选主持人 + 2～4 位嘉宾 + 讨论视角 + 议题） */
export const CouncilLauncherModal: React.FC<{
  open: boolean;
  onClose: () => void;
  topicKey: string;
  maxSeq: number;
  models: SortedCouncilModel[];
  currentModelKey?: string;
  defaults?: SettingsConfigCouncil;
  initialPrompt?: string;
  busyReason?: string;
  onLaunched?: (usedInitialPrompt: boolean) => void;
}> = ({
  open,
  onClose,
  topicKey,
  maxSeq,
  models,
  currentModelKey,
  defaults,
  initialPrompt = '',
  busyReason = '',
  onLaunched,
}) => {
  const send = useSendOutbox();
  const [moderatorKey, setModeratorKey] = useState<string>('');
  const [guests, setGuests] = useState<string[]>([]);
  const [prefilledDefaultGuests, setPrefilledDefaultGuests] = useState<string[]>([]);
  const [autoGuests, setAutoGuests] = useState<boolean>(true);
  const [preset, setPreset] = useState<CouncilPreset>('debate');
  const [mode, setMode] = useState<'chatroom' | 'classic'>('chatroom');
  const [angle, setAngle] = useState<CouncilAngle>('balanced');
  const [prompt, setPrompt] = useState<string>('');
  const [seededFromInput, setSeededFromInput] = useState<boolean>(false);
  const prevOpenRef = useRef<boolean>(false);
  const taRef = useRef<HTMLTextAreaElement | null>(null);

  const effectiveHostKey: string = moderatorKey || currentModelKey || '';
  const currentHostLabel: string = useMemo(() => {
    if (!currentModelKey) return '主模型';
    const hit = models.find((x: SortedCouncilModel) => x.item.key === currentModelKey);
    return hit ? `${hit.item.label} · ${hit.item.harness_title}` : currentModelKey;
  }, [models, currentModelKey]);

  useEffect(() => {
    const justOpened = open && !prevOpenRef.current;
    prevOpenRef.current = open;
    if (!open) return;
    if (justOpened) {
      const defPreset: CouncilPreset = defaults?.preset || 'debate';
      const defMode: 'chatroom' | 'classic' = defaults?.mode || 'chatroom';
      const availableKeys = new Set(models.map((x: SortedCouncilModel) => x.item.key));
      const defModels = (defaults?.models ?? []).filter((k: string) => availableKeys.has(k)).slice(0, 4);
      setPreset(defPreset);
      setMode(defMode);
      if (defModels.length > 0) {
        setAutoGuests(false);
        setGuests(defModels);
        setPrefilledDefaultGuests(defModels);
      } else {
        setAutoGuests(true);
        setGuests([]);
        setPrefilledDefaultGuests([]);
      }
    }
    const cleanSeed = initialPrompt.trim();
    if (cleanSeed && !cleanSeed.includes('covey-mention:')) {
      setPrompt((prev: string) => (prev.trim() ? prev : cleanSeed));
      setSeededFromInput(true);
    } else {
      setSeededFromInput(false);
    }
    const timer = window.setTimeout(() => taRef.current?.focus(), 20);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, topicKey]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [open, onClose]);

  if (!open) return null;

  const toggleGuest = (key: string): void => {
    setAutoGuests(false);
    setGuests((prev: string[]) => {
      if (prev.includes(key)) return prev.filter((k: string) => k !== key);
      if (prev.length >= 4) return prev;
      return [...prev, key];
    });
  };

  const canSend: boolean = !busyReason && (autoGuests || (guests.length >= 1 && guests.length <= 4)) && prompt.trim().length > 0;

  const submit = (): void => {
    if (busyReason) {
      toast.error(busyReason);
      return;
    }
    if (!autoGuests && (guests.length < 1 || guests.length > 4)) {
      toast.error('请选择 1–4 位嘉宾模型，或切换为自动选择健康异构模型');
      return;
    }
    const cleanText = prompt.trim();
    if (!cleanText) {
      toast.error('请填写要大家讨论的议题');
      taRef.current?.focus();
      return;
    }
    const id = newOpId();
    const payload: Record<string, unknown> = buildCouncilPayload({
      text: cleanText,
      autoGuests,
      guests,
      prefilledDefaultGuests,
      moderatorKey,
      preset,
      angle,
      mode,
    });
    addPending(topicKey, {
      id,
      text: cleanText,
      at: Date.now(),
      baseSeq: maxSeq,
      phase: 'sending',
    });
    send.mutate(
      { op_id: id, kind: 'council', topic_key: topicKey, payload },
      {
        onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }),
        onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }),
      },
    );
    const consumedSeed = seededFromInput && cleanText === initialPrompt.trim();
    setPrompt('');
    setSeededFromInput(false);
    onClose();
    onLaunched?.(consumedSeed);
  };

  return createPortal(
    <div className="cv-root">
      <div
        className="mc-modal-mask"
        role="dialog"
        aria-modal="true"
        aria-label="开启多模型讨论聊天室"
        data-testid="council-launcher-modal"
        onMouseDown={(e: React.MouseEvent) => {
          if (e.target === e.currentTarget) onClose();
        }}
      >
        <div className="mc-modal">
          <div className="mc-modal-hd">
            <div>
              <div className="mc-pop-title">
                <MessagesSquare />
                开启多模型讨论聊天室
              </div>
              <div className="mc-pop-sub">
                主持人拆议题 → 嘉宾各自盲立论 → 短气泡点名交锋 → 你随时插话 → 主持人拍板
              </div>
            </div>
            <button type="button" className="mc-modal-x" onClick={onClose} aria-label="关闭" title="关闭（Esc）">
              <X />
            </button>
          </div>

          <div className="mc-modal-body">
            <div className="mc-field">
              <label className="mc-field-lbl" htmlFor="mc-host-sel">
                <span>主持人（负责拆议题与最终拍板）</span>
              </label>
              <select
                id="mc-host-sel"
                className="mc-host-select"
                value={moderatorKey}
                onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setModeratorKey(e.target.value)}
                data-testid="council-host-select"
              >
                <option value="">跟随当前话题主模型（{currentHostLabel}，推荐）</option>
                {models.map(({ item: m }) => (
                  <option key={m.key} value={m.key}>
                    指定：{m.label} · {m.harness_title}
                  </option>
                ))}
              </select>
            </div>

            <div className="mc-field">
              <div className="mc-field-lbl">
                <span>
                  {autoGuests
                    ? '受邀嘉宾（自动按实时健康状态挑选异构模型）'
                    : `受邀嘉宾（已手动选 ${guests.length} / 4 位）`}
                </span>
                <span className="mc-field-actions">
                  <button
                    type="button"
                    className={`mc-preset-btn${autoGuests ? '' : ' ghost'}`}
                    onClick={() => {
                      setAutoGuests(true);
                      setGuests([]);
                    }}
                    title="由后端在提交瞬间按健康与冷却状态自动挑选异构模型"
                  >
                    <Sparkles /> 自动选择
                  </button>
                  <button
                    type="button"
                    className="mc-preset-btn ghost"
                    onClick={() => {
                      setAutoGuests(false);
                      setGuests(pickDiverseGuests(models, effectiveHostKey, preset === 'quick' ? 2 : 3));
                    }}
                    title="手动预填推荐的异构阵容并可微调"
                  >
                    手选阵容
                  </button>
                </span>
              </div>
              <div className="mc-list" role="listbox" aria-multiselectable="true" data-testid="council-guest-list">
                {(() => {
                  let lastGroup = '';
                  return models.map(({ item: m, family }) => {
                    const checked = guests.includes(m.key);
                    const atMax = !checked && guests.length >= 4;
                    const isHost = !!effectiveHostKey && m.key === effectiveHostKey;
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
                          onClick={() => toggleGuest(m.key)}
                        >
                          <span className="mc-chk">{checked ? <Check /> : null}</span>
                          <HealthDot health={m.health} />
                          <span className="mc-mname" title={`${m.harness_title} · ${m.label}`}>{m.label}</span>
                          <span className="mc-mmeta">{m.harness_title}</span>
                          {isHost ? <span className="mc-main-note">当前主持</span> : null}
                        </button>
                      </React.Fragment>
                    );
                  });
                })()}
              </div>
            </div>

            <div className="mc-opts-row">
              <span className="mc-opts-label">讨论形式</span>
              <div className="mc-seg" role="group" aria-label="讨论形式">
                {PRESET_OPTIONS.map((opt) => (
                  <button
                    type="button"
                    key={opt.value}
                    className={preset === opt.value ? 'on' : undefined}
                    title={opt.hint}
                    onClick={() => setPreset(opt.value)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="mc-opts-row">
              <span className="mc-opts-label">讨论模式</span>
              <div className="mc-seg" role="group" aria-label="讨论模式">
                {MODE_OPTIONS.map((opt) => (
                  <button
                    type="button"
                    key={opt.value}
                    className={mode === opt.value ? 'on' : undefined}
                    onClick={() => setMode(opt.value)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="mc-opts-row">
              <span className="mc-opts-label">讨论视角</span>
              <div className="mc-seg" role="group" aria-label="讨论视角">
                {ANGLE_OPTIONS.map((opt) => (
                  <button
                    type="button"
                    key={opt.value}
                    className={angle === opt.value ? 'on' : undefined}
                    onClick={() => setAngle(opt.value)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="mc-opts-row" data-testid="council-effective-timeout">
              <span className="mc-opts-label">单轮超时</span>
              <span className="mc-pop-sub">
                {defaults?.timeout && defaults.timeout > 0
                  ? `${defaults.timeout}s（已自定义，可在设置页调整）`
                  : `默认 ${defaults?.default_timeout ?? 180}s（可在设置页调整）`}
              </span>
            </div>

            <div className="mc-field">
              <label className="mc-field-lbl" htmlFor="mc-topic-input">
                <span>讨论议题</span>
                <span className="mc-pop-sub">⌘/Ctrl + Enter 直接开启</span>
              </label>
              <textarea
                id="mc-topic-input"
                ref={taRef}
                className="mc-topic-ta"
                rows={4}
                value={prompt}
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setPrompt(e.target.value)}
                onKeyDown={(e: React.KeyboardEvent<HTMLTextAreaElement>) => {
                  if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
                    e.preventDefault();
                    if (canSend) submit();
                  }
                }}
                placeholder="写下要大家探讨的问题、方案取舍或设计分歧（只读查证代码上下文，不改文件）…"
                data-testid="council-topic-input"
              />
            </div>
          </div>

          <div className="mc-modal-ft">
            <span className={`mc-pop-sub${busyReason ? ' warn' : ''}`}>
              {busyReason || (!autoGuests && guests.length < 1 ? '请勾选至少 1 位嘉宾，或点「自动选择」' : (PRESET_OPTIONS.find((p) => p.value === preset)?.hint ?? '飞书同话题串内单卡实况更新，不刷屏私聊顶层'))}
            </span>
            <div className="mc-modal-btns">
              <button type="button" className="btn sm" onClick={onClose}>
                取消
              </button>
              <button
                type="button"
                className="btn sm pri"
                disabled={!canSend}
                onClick={submit}
                data-testid="council-start-submit"
              >
                开始讨论
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
};
