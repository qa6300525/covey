/** 看板顶部托管快捷切换胶囊（电脑与手机共用同一真源与 Base UI Popover）：
 *  一眼看清当前托管档位（忙碌时展示剩余时长 / 到期时刻），点开一键切换严格手动、夜间托管或忙碌定时档。 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { AlertTriangle, Check, ChevronDown, ChevronRight, Clock, Moon, ShieldCheck } from 'lucide-react';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import type { SettingsConfigPage, SettingsError } from '@shared/api.interface';
import { useSettings } from '@client/src/hooks/use-workbench';
import { useSettingsOps } from './settingsOps';
import { useTick } from './ui';
import {
  BUSY_SPAN_CHOICES,
  autonomyCapsuleSummary,
  autonomySwitchPayload,
  resolveAutonomyState,
  type AutonomyViewState,
} from './autonomy';
import './autonomy.css';

type AutonomyOption = 'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today';

const isConfigPage = (p: SettingsConfigPage | SettingsError | undefined): p is SettingsConfigPage =>
  !!p && typeof p === 'object' && typeof (p as SettingsError).error !== 'string';

const ModeIcon: React.FC<{ mode: AutonomyViewState['mode']; className?: string }> = ({ mode, className }) => {
  if (mode === 'busy') return <Clock className={className} aria-hidden="true" />;
  if (mode === 'night') return <Moon className={className} aria-hidden="true" />;
  return <ShieldCheck className={className} aria-hidden="true" />;
};

export const AutonomyCapsule: React.FC<{ compact?: boolean }> = ({ compact = false }) => {
  const { data } = useSettings();
  const rawCfg = data?.data?.config;
  const config: SettingsConfigPage | null = isConfigPage(rawCfg) ? rawCfg : null;
  const rawBusy: boolean = config?.autonomy?.mode === 'busy';
  const now: number = useTick(rawBusy ? 30000 : 0);
  const ops = useSettingsOps();
  const [open, setOpen] = useState<boolean>(false);
  const [pendingOpt, setPendingOpt] = useState<AutonomyOption | null>(null);
  const close = useCallback((): void => setOpen(false), []);
  const op = ops.st.autonomy_capsule;
  const saving: boolean = op?.phase === 'saving';
  const prevPhaseRef = useRef(op?.phase);

  useEffect(() => {
    if (op?.phase !== 'saving') setPendingOpt(null);
    if (prevPhaseRef.current === 'saving' && op?.phase === 'done') {
      setOpen(false);
    }
    prevPhaseRef.current = op?.phase;
  }, [op?.phase]);

  if (!config || (!config.autonomy && !config.night_auto_advance)) return null;

  const state: AutonomyViewState = resolveAutonomyState(config, now);
  const cap = autonomyCapsuleSummary(state, compact);
  const editable: boolean = !state.modeRow || state.modeRow.editable;

  const pick = (opt: AutonomyOption): void => {
    if (!editable || saving) return;
    if ((opt === 'manual' && state.mode === 'manual') || (opt === 'night' && state.mode === 'night')) {
      setOpen(false);
      return;
    }
    setPendingOpt(opt);
    void ops.run('autonomy_capsule', autonomySwitchPayload(opt, state));
  };

  return (
    <>
      <RouteCloseGuard open={open} onClose={close} />
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          render={(
            <button
              type="button"
              className="aut-cap"
              data-testid="board-autonomy-capsule"
              data-mode={state.mode}
              aria-label={cap.aria}
            >
              <span className={`aut-cap-pill short tone-${cap.tone}${cap.warnQuiet ? ' is-warn' : ''}`}>
                <ModeIcon mode={state.mode} className="aut-cap-ic" />
                <span className="aut-cap-lbl">{cap.label}</span>
                {cap.detail ? (
                  <>
                    <span className="aut-cap-sep" aria-hidden="true">·</span>
                    <span className="aut-cap-time">{cap.detail}</span>
                  </>
                ) : null}
                <ChevronDown className="aut-cap-chev" aria-hidden="true" />
              </span>
            </button>
          )}
        />
        <PopoverContent
          side="bottom"
          align="end"
          sideOffset={8}
          className="aut-pop"
          data-testid="autonomy-popover"
          aria-label="切换托管模式"
        >
          <div className="aut-pop-head">
            <span className="aut-pop-title">托管模式</span>
            <span className={`aut-pop-tag short tone-${cap.tone}`}>{state.modeLabel}</span>
          </div>

          {state.mode === 'busy' && state.busyUntilClock ? (
            <div className="aut-pop-banner" data-testid="autonomy-pop-busy-status">
              <Clock aria-hidden="true" />
              <span>
                {state.busyLeftText ? `剩 ${state.busyLeftText} · ` : ''}
                到 {state.busyUntilClock} 自动回到{state.returnModeLabel}
              </span>
            </div>
          ) : state.mode === 'night' && state.quietHoursOff ? (
            <div className="aut-pop-banner" data-testid="autonomy-pop-quiet-warn">
              <AlertTriangle aria-hidden="true" />
              <span>当前未开夜间免打扰，开启后夜间托管才会生效</span>
            </div>
          ) : null}

          <div className="aut-pop-list" role="radiogroup" aria-label="常规托管档位">
            <button
              type="button"
              role="radio"
              aria-checked={state.mode === 'manual'}
              className={`aut-opt${state.mode === 'manual' ? ' is-on' : ''}`}
              data-testid="autonomy-pop-manual"
              disabled={!editable || saving}
              onClick={() => pick('manual')}
            >
              <span className="aut-opt-row">
                <ShieldCheck className="aut-opt-ic" aria-hidden="true" />
                <span>严格手动</span>
                {state.mode === 'manual' ? <Check className="aut-opt-chk" aria-hidden="true" /> : null}
              </span>
              <span className="aut-opt-desc">全部问题卡一律等你本人确认</span>
            </button>

            <button
              type="button"
              role="radio"
              aria-checked={state.mode === 'night'}
              className={`aut-opt${state.mode === 'night' ? ' is-on' : ''}`}
              data-testid="autonomy-pop-night"
              disabled={!editable || saving}
              onClick={() => pick('night')}
            >
              <span className="aut-opt-row">
                <Moon className="aut-opt-ic" aria-hidden="true" />
                <span>夜间托管</span>
                {state.mode === 'night' ? <Check className="aut-opt-chk" aria-hidden="true" /> : null}
              </span>
              <span className="aut-opt-desc">
                {state.quietWindow
                  ? `夜间免打扰（${state.quietWindow}）内按推荐项继续`
                  : '开启夜间免打扰后，时段内按推荐项继续'}
              </span>
            </button>
          </div>

          <div className="aut-pop-div" role="separator" />

          <div className="aut-pop-busy">
            <div className="aut-pop-busy-h">
              <span className="aut-pop-busy-t">
                <Clock aria-hidden="true" />
                <span>忙碌托管</span>
              </span>
              <span className="aut-pop-busy-sub">到点自动回落</span>
            </div>
            {state.supported ? (
              <div className="aut-pop-spans" role="group" aria-label="忙碌托管时长">
                {BUSY_SPAN_CHOICES.map((c) => (
                  <button
                    key={c.option}
                    type="button"
                    className={`aut-span-btn${pendingOpt === c.option ? ' is-on' : ''}`}
                    data-testid={`autonomy-pop-${c.option}`}
                    disabled={!editable || saving}
                    title={c.desc}
                    onClick={() => pick(c.option)}
                  >
                    {c.shortLabel}
                  </button>
                ))}
              </div>
            ) : (
              <p className="aut-pop-note">当前服务版本暂不支持忙碌托管，升级后即可按时长自动回落。</p>
            )}
          </div>

          {!editable ? (
            <div className="aut-pop-rc">当前网页只读，请在飞书里切换托管模式</div>
          ) : saving ? (
            <div className="aut-pop-rc" role="status">正在切换…</div>
          ) : op?.phase === 'failed' ? (
            <div className="aut-pop-rc is-err" role="alert">{op.message}</div>
          ) : op?.phase === 'late' ? (
            <div className="aut-pop-rc is-warn" role="status">{op.message}</div>
          ) : null}

          <div className="aut-pop-foot">
            <p className="aut-pop-note">仅常规低风险单选题会自动推进，部署、删除、花钱、外发等高危确认一律等你定。</p>
            <Link
              to="/settings/general"
              className="aut-pop-link"
              data-testid="autonomy-pop-settings-link"
              onClick={close}
            >
              <span>调整等待时间与单话题上限</span>
              <ChevronRight aria-hidden="true" />
            </Link>
          </div>
        </PopoverContent>
      </Popover>
    </>
  );
};
