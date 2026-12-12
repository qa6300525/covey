/** 设置页「通用」页签（方案 A）：收口外观、话题排序、提醒与定时、对话行为与自托管账号安全，彻底拆掉旧“模型”杂物筐。 */
import React, { useEffect, useState } from 'react';
import { AlertTriangle, Clock } from 'lucide-react';
import type { SettingsConfigPage, SettingsRow } from '@shared/api.interface';
import { followSystem, setLight, useUi } from '../store';
import { saveTopicSort, SIDE_TOPIC_SORT_OPTIONS, useSideTopicSort, type SideTopicSort } from '../sidePrefs';
import { Receipt, type Ops } from '../settingsOps';
import { useTick } from '../ui';
import {
  AUTONOMY_BOUNDARY_NOTE,
  BUSY_SPAN_CHOICES,
  autonomySwitchPayload,
  resolveAutonomyState,
} from '../autonomy';
import { Item, LineView, TimeRow, isModelRow } from './parts';
import '../autonomy.css';

const REMINDER_DESC: Record<string, string> = {
  digest_times: '每天按点发待办和进展汇总',
  quiet_hours: '这段时间不发普通提醒',
  auto_upgrade: '空闲时按点检查并更新 Covey',
};

const TOPIC_BEHAVIOR_DESC: Record<string, string> = {
  reply_doc: '飞书里长回答怎么发',
};

/** 外观三选一（深色、浅色、跟随系统，store.ts）：通用页和手机设置首页顶上用的是这同一份 */
export const ThemeSeg: React.FC<{ className: string }> = ({ className }) => {
  const ui = useUi();
  return (
    <div className={className} role="radiogroup" aria-label="外观">
      <button
        type="button"
        role="radio"
        aria-checked={!ui.auto && !ui.light}
        className={ui.auto || ui.light ? '' : 'on'}
        onClick={() => setLight(false)}
      >
        深色
      </button>
      <button
        type="button"
        role="radio"
        aria-checked={!ui.auto && ui.light}
        className={!ui.auto && ui.light ? 'on' : ''}
        onClick={() => setLight(true)}
      >
        浅色
      </button>
      <button
        type="button"
        role="radio"
        aria-checked={ui.auto}
        className={ui.auto ? 'on' : ''}
        onClick={() => followSystem()}
      >
        跟随系统
      </button>
    </div>
  );
};

export const GeneralTab: React.FC<{
  config?: SettingsConfigPage;
  ops: Ops;
  sessions?: React.ReactNode;
}> = ({ config, ops, sessions }) => {
  const topicSort: SideTopicSort = useSideTopicSort();
  const rawBusy: boolean = config?.autonomy?.mode === 'busy';
  const now: number = useTick(rawBusy ? 30000 : 0);
  const [wantAut, setWantAut] = useState<'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today' | null>(null);
  const autPhase = ops.st.autonomy?.phase;
  useEffect(() => {
    if (autPhase !== 'saving') setWantAut(null);
  }, [config?.autonomy?.mode, config?.autonomy?.busy_until, autPhase]);

  const autState = resolveAutonomyState(config, now);
  const shownMode = wantAut
    ? (wantAut === 'manual' ? 'manual' : wantAut === 'night' ? 'night' : 'busy')
    : autState.mode;
  const autEditable: boolean = !autState.modeRow || autState.modeRow.editable;
  const autSaving: boolean = autPhase === 'saving';
  const pickAutonomy = (opt: 'manual' | 'night' | 'busy_2h' | 'busy_4h' | 'busy_today'): void => {
    if (!autEditable || autSaving) return;
    if ((opt === 'manual' && autState.mode === 'manual') || (opt === 'night' && autState.mode === 'night')) return;
    setWantAut(opt);
    void ops.run('autonomy', autonomySwitchPayload(opt, autState));
  };

  const reminders: SettingsRow[] = config?.reminders ?? [];
  const quietHoursOff: boolean = reminders.some((r: SettingsRow) => r.key === 'quiet_hours' && r.current === 'off');
  const nightAuto = config?.night_auto_advance;
  const autoUpgrade: SettingsRow | undefined = config?.auto_upgrade;
  const behaviorRows: SettingsRow[] = (config?.topic.rows ?? []).filter((r: SettingsRow) => !isModelRow(r));
  const hasScheduleCard: boolean = reminders.length > 0 || (!autState.supported && !!nightAuto) || !!autoUpgrade;

  const showNightWaitRow: boolean = Boolean(
    autState.supported
    && autState.nightWaitRow
    && (shownMode === 'night' || (autState.mode === 'busy' && autState.returnMode === 'night')),
  );
  const nightWaitRow: SettingsRow | undefined = showNightWaitRow && autState.nightWaitRow
    ? {
        ...autState.nightWaitRow,
        label: '夜间托管等待',
        current: autState.nightWaitRow.current === 'off' ? String(autState.nightMinutes || 10) : autState.nightWaitRow.current,
        options: autState.nightWaitRow.options.filter((o) => o.value !== 'off'),
      }
    : undefined;

  const modeDesc: string = shownMode === 'busy'
    ? '忙碌期间，常规低风险单选题无人回复将按推荐项继续，到点自动回落'
    : shownMode === 'night'
      ? autState.quietWindow
        ? `夜间免打扰时段（${autState.quietWindow}）内，常规低风险单选题按推荐项继续`
        : '夜间免打扰时段内，常规低风险单选题按推荐项继续'
      : '默认模式，全部问题卡一律等你本人确认';

  const showQuietWarn: boolean = autState.quietHoursOff
    && (shownMode === 'night' || (autState.mode === 'busy' && autState.returnMode === 'night'));

  const modeExtra: React.ReactNode = (
    <>
      {autState.mode === 'busy' && autState.busyUntilClock ? (
        <div className="aut-status-busy" data-testid="autonomy-busy-status">
          <Clock aria-hidden="true" />
          <span>
            忙碌托管中
            {autState.busyLeftText ? ` · 剩 ${autState.busyLeftText}` : ''}
            {` · 到 ${autState.busyUntilClock} 自动回到${autState.returnModeLabel}`}
          </span>
        </div>
      ) : null}
      {showQuietWarn ? (
        <div className="aut-quiet-warn" data-testid="autonomy-quiet-warn" role="status">
          <AlertTriangle aria-hidden="true" />
          <span>
            {shownMode === 'night'
              ? '当前未开启「夜间免打扰」时段，夜间托管暂不会生效；在下方开启免打扰后即生效。'
              : '当前未开启「夜间免打扰」时段；忙碌到期回到夜间托管后，需开启免打扰才会生效。'}
          </span>
        </div>
      ) : null}
    </>
  );

  return (
    <>
      <section className="st-sec">
        <h3 className="st-h">外观与浏览</h3>
        <div className="st-list st-card">
          <Item label="外观" desc="只影响当前浏览器">
            <ThemeSeg className="st-seg" />
          </Item>
          <Item label="话题排序" desc={SIDE_TOPIC_SORT_OPTIONS.find((o) => o.key === topicSort)?.desc ?? '按状态优先'}>
            <div className="st-selc">
              <select
                className="st-sel"
                value={topicSort}
                aria-label="话题排序"
                onChange={(e: React.ChangeEvent<HTMLSelectElement>) => saveTopicSort(e.target.value as SideTopicSort)}
              >
                {SIDE_TOPIC_SORT_OPTIONS.map((o) => (
                  <option key={o.key} value={o.key}>{o.label}</option>
                ))}
              </select>
            </div>
          </Item>
        </div>
      </section>

      {autState.supported ? (
        <section className="st-sec" data-testid="settings-autonomy-section">
          <h3 className="st-h">托管模式</h3>
          <div className="st-list st-card">
            <Item
              top
              label="托管模式"
              hint={autState.modeRow?.when}
              desc={modeDesc}
              extra={modeExtra}
            >
              <div className="aut-ctrl" data-testid="autonomy-mode-item">
                {autEditable ? (
                  <>
                    <div className="st-seg aut-seg" role="radiogroup" aria-label="托管模式">
                      <button
                        type="button"
                        role="radio"
                        aria-checked={shownMode === 'manual'}
                        className={shownMode === 'manual' ? 'on' : ''}
                        data-testid="autonomy-tier-manual"
                        disabled={autSaving}
                        onClick={() => pickAutonomy('manual')}
                      >
                        严格手动
                      </button>
                      <button
                        type="button"
                        role="radio"
                        aria-checked={shownMode === 'night'}
                        className={shownMode === 'night' ? 'on' : ''}
                        data-testid="autonomy-tier-night"
                        disabled={autSaving}
                        onClick={() => pickAutonomy('night')}
                      >
                        夜间托管
                      </button>
                      <button
                        type="button"
                        role="radio"
                        aria-checked={shownMode === 'busy'}
                        className={shownMode === 'busy' ? 'on' : ''}
                        data-testid="autonomy-tier-busy"
                        disabled={autSaving}
                        onClick={() => {
                          if (shownMode !== 'busy') pickAutonomy('busy_2h');
                        }}
                      >
                        忙碌托管
                      </button>
                    </div>
                    <div className="aut-spans" role="group" aria-label="忙碌托管快捷时长">
                      <span className="aut-spans-lbl">忙碌快捷时长</span>
                      {BUSY_SPAN_CHOICES.map((c) => (
                        <button
                          key={c.option}
                          type="button"
                          className={`aut-span-chip${wantAut === c.option ? ' is-on' : ''}`}
                          data-testid={`autonomy-span-${c.option}`}
                          disabled={autSaving}
                          title={c.desc}
                          onClick={() => pickAutonomy(c.option)}
                        >
                          {c.shortLabel}
                        </button>
                      ))}
                    </div>
                  </>
                ) : (
                  <span className="st-one" title={`${autState.modeLabel}（网页上只读）`}>
                    {autState.modeLabel}
                  </span>
                )}
                <Receipt s={ops.st.autonomy} cell />
              </div>
            </Item>

            {nightWaitRow ? (
              <LineView
                key={nightWaitRow.key}
                row={nightWaitRow}
                ops={ops}
                desc={
                  autState.quietWindow
                    ? `免打扰时段（${autState.quietWindow}）内，多久没人回就按推荐项继续`
                    : '夜间免打扰时段内，多久没人回就按推荐项继续'
                }
              />
            ) : null}

            {autState.busyWaitRow ? (
              <LineView
                key={autState.busyWaitRow.key}
                row={autState.busyWaitRow}
                ops={ops}
                desc="忙碌托管期间，问题卡无人回复多久后按推荐项继续"
              />
            ) : null}

            {autState.capRow ? (
              <LineView
                key={autState.capRow.key}
                row={autState.capRow}
                ops={ops}
                desc="每个话题每段连续自动推进的上限，达到后必等你确认"
              />
            ) : null}
          </div>
          <p className="st-note aut-boundary">{AUTONOMY_BOUNDARY_NOTE}</p>
        </section>
      ) : null}

      {hasScheduleCard ? (
        <section className="st-sec">
          <h3 className="st-h">提醒与定时</h3>
          <div className="st-list st-card">
            {reminders.map((r: SettingsRow) => (
              <TimeRow key={r.key} row={r} ops={ops} desc={REMINDER_DESC[r.key]} />
            ))}
            {!autState.supported && nightAuto ? (
              <LineView
                key={nightAuto.key}
                row={nightAuto}
                ops={ops}
                desc={
                  nightAuto.current !== 'off' && (quietHoursOff || !nightAuto.window)
                    ? <span style={{ color: 'var(--wait)' }}>当前未开夜间免打扰时段，开启免打扰后才会生效</span>
                    : nightAuto.window
                      ? `免打扰时段（${nightAuto.window}）内，题面标明允许时按推荐项继续`
                      : '夜间免打扰时段内，题面标明允许时按推荐项继续'
                }
              />
            ) : null}
            {autoUpgrade ? (
              <TimeRow row={autoUpgrade} ops={ops} desc={REMINDER_DESC.auto_upgrade} />
            ) : null}
          </div>
        </section>
      ) : null}

      {behaviorRows.length ? (
        <section className="st-sec">
          <h3 className="st-h">对话行为</h3>
          <div className="st-list st-card">
            {behaviorRows.map((r: SettingsRow) => (
              <LineView key={r.key} row={r} ops={ops} desc={TOPIC_BEHAVIOR_DESC[r.key]} />
            ))}
          </div>
        </section>
      ) : null}

      {sessions ? <section className="st-sec">{sessions}</section> : null}
    </>
  );
};
