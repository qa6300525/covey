/** 设置页「模型」页签（两分区渐进收拢）：上区「默认模型」（新话题、管家和负责人、辅助模型 + 轻状态胶囊），下区「受限自动备用」（管家与负责人备用 + 普通话题自动备用）。 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ChevronDown } from 'lucide-react';
import type {
  LaunchModel,
  SettingsConfigCouncil,
  SettingsConfigPage,
  SettingsExtensionSection,
  SettingsLaneQuiet,
  SettingsMainPage,
  SettingsRow,
} from '@shared/api.interface';
import { Collapsible, CollapsiblePanel } from '@/components/ui/collapsible';
import { useTick } from '../ui';
import { Note, type Ops } from '../settingsOps';
import {
  INITIAL_ASSIST_FOLD,
  assistHealthSummary,
  isAssistFoldOpen,
  recentLines,
  syncAssistFoldState,
  toggleAssistFoldState,
  type AssistFoldState,
  type RecentLine,
} from '../assistRecent';
import { formatModelSentence } from '../modelName';
import { whenLine } from '../settingsSearch';
import {
  Top,
  Rows,
  role,
  TOPIC_LAYOUT,
  MAIN_LAYOUT,
  BACKUP_LAYOUT,
  LEAD_LAYOUT,
  ASSIST_LAYOUT,
  Item,
  LineView,
  isModelRow,
  modelRowsOf,
  inPickerOf,
} from './parts';
import { ModelPicker } from './ModelPicker';
import { ExtensionCard } from './ExtensionCard';
import { BackupActiveBanner } from '../SchedulerBackupBar';
import { WorkerFailoverCard, WorkerFailoverInfoPopover } from './WorkerFailoverCard';

/** 辅助模型最近一次：分流、整理专项、自动记记忆各一行，结果、耗时、时间；用了谁放在提示里 */
const RecentRuns: React.FC<{ lines: RecentLine[] }> = ({ lines }) =>
  lines.length ? (
    <div className="st-runs" role="table" aria-label="辅助模型最近一次">
      {lines.map((x: RecentLine) => (
        <div key={x.key} className={`st-run ${x.tone}`} role="row" title={x.who !== '—' ? x.who : undefined}>
          <span className="st-run-f" role="cell">{x.feature}</span>
          <span className={`st-run-o ${x.tone}`} role="cell">{x.result}</span>
          <span className="st-run-t" role="cell">{x.took}</span>
          <span className="st-run-a" role="cell">{x.when}</span>
        </div>
      ))}
    </div>
  ) : <div className="st-runs"><span className="st-faint">还没调过模型</span></div>;

/** 管家和负责人：两者共用一套配置，压缩阈值收在弹层里 */
const RolesItems: React.FC<{ main?: SettingsConfigPage['main']; lead?: SettingsConfigPage['lead']; ops: Ops; next?: Record<string, SettingsRow[]> }> = ({ main, lead, ops, next }) => {
  const inPicker = (r: SettingsRow): boolean => isModelRow(r) || r.key === 'compact';
  const mainModel: SettingsRow[] = (main?.rows ?? []).filter(inPicker);
  const mainEff: string = whenLine(mainModel);
  const leadEff: string = whenLine(lead?.rows ?? []);
  return (
    <>
      {main && mainModel.length ? (
        <Item label={main.title} hint={main.note} desc={main.title.includes('负责人') ? '大厅管家和各专项负责人共用' : '大厅管家默认模型'}>
          <ModelPicker title={`${main.title}的模型`} rows={mainModel} layout={MAIN_LAYOUT} ops={ops} eff={mainEff} next={next} />
        </Item>
      ) : null}
      {lead && lead.rows.length ? (
        <Item label={lead.title} hint={lead.note} desc="专项负责人用的模型">
          <ModelPicker title={`${lead.title}的模型`} rows={lead.rows} layout={LEAD_LAYOUT} ops={ops} eff={leadEff} next={next} />
        </Item>
      ) : null}
      {(main?.rows ?? []).filter((r: SettingsRow) => !inPicker(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
    </>
  );
};

/** 辅助模型“现在：…”一行：点名了 Harness、模型也用得上时按钮上已写明，不再重复 */
const assistNow = (a: NonNullable<SettingsConfigPage['assist']>): string => {
  const named: boolean = a.rows.some((r: SettingsRow) => role(r.key) === 'model');
  const words: string = a.words ?? '';
  return named && words.startsWith('现在：') ? '' : words;
};

const ASSIST_FOR = '后台分流、整理专项和记记忆';

export const ConfigTab: React.FC<{
  p: SettingsConfigPage;
  launchModels?: readonly LaunchModel[];
  hasProxy?: boolean;
  proxyTarget?: string;
  ops: Ops;
}> = ({ p, launchModels, hasProxy, proxyTarget, ops }) => {
  const { hash } = useLocation();
  const failoverSecRef = useRef<HTMLElement | null>(null);
  const now: number = Math.floor(useTick(30000));
  const topicModel: SettingsRow[] = p.topic.rows.filter(isModelRow);
  const topicEff: string = whenLine(topicModel);
  const backupEff: string = whenLine(p.backup?.rows ?? []);
  const assistEff: string = whenLine(p.assist?.rows ?? []);
  const assistWords: string = p.assist ? formatModelSentence(assistNow(p.assist)) : '';

  const assistLines: RecentLine[] = useMemo(
    () => (p.assist ? recentLines(p.assist.recent, now) : []),
    [p.assist, now],
  );
  const assistHealth = useMemo(
    () => assistHealthSummary(p.assist?.recent, now),
    [p.assist?.recent, now],
  );

  // 全正常或主动关闭（none / not_enabled）默认收成行内 1 行胶囊；出现超时、出错或需处理未调用异常时自动展开，异常集合变化时重置手动收起
  const [assistFold, setAssistFold] = useState<AssistFoldState>(() =>
    syncAssistFoldState(INITIAL_ASSIST_FOLD, assistHealth.abnormalKey),
  );
  useEffect(() => {
    setAssistFold((prev: AssistFoldState) => syncAssistFoldState(prev, assistHealth.abnormalKey));
  }, [assistHealth.abnormalKey]);
  const assistOpen: boolean = assistHealth.hasLines && isAssistFoldOpen(assistFold, assistHealth.abnormalKey);

  // 站内搜索或外链直达 #worker-failover 时定位到整个「受限自动备用」分区，保证标题与规则说明不被滚出视口
  useEffect(() => {
    if (hash !== '#worker-failover' || !failoverSecRef.current) return;
    const reduced: boolean = typeof window !== 'undefined' && (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false);
    failoverSecRef.current.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
  }, [hash]);

  const isProxyExt = (s: SettingsExtensionSection): boolean =>
    s.tab === 'proxy' || (!s.tab && s.key === 'agent_anywhere' && !!hasProxy);
  const configExts: SettingsExtensionSection[] = (p.extensions ?? []).filter((s: SettingsExtensionSection) => !isProxyExt(s));
  const hasProxyExts: boolean = (p.extensions ?? []).some(isProxyExt);
  const hasBackup: boolean = Boolean(p.backup && p.backup.rows.length > 0);
  const hasFailoverSec: boolean = hasBackup || Boolean(p.worker_failover);
  const backupTitle: string = p.backup?.title || '管家与负责人备用';

  return (
    <>
      <section className="st-sec" data-testid="settings-model-defaults">
        <div className="st-sec-head">
          <h3 className="st-h">默认模型</h3>
        </div>
        <div className="st-list st-card">
          <Item label={p.topic.title} hint={p.topic.note} desc="自己开或管家开的话题都用这套">
            <ModelPicker title={`${p.topic.title}默认的模型`} rows={topicModel} layout={TOPIC_LAYOUT} ops={ops} eff={topicEff} next={modelRowsOf(p.next?.topic)} />
          </Item>
          {p.more.map((r: SettingsRow) => (
            <LineView key={r.key} row={r} ops={ops} hint={p.more_note} desc="主模型派出去搜代码和查资料的子 Agent" />
          ))}
          <RolesItems main={p.main} lead={p.lead} ops={ops} next={inPickerOf(p.next?.main)} />
          {p.assist ? (
            <>
              <Item
                label={p.assist.title}
                hint={p.assist.note}
                desc={ASSIST_FOR}
                extra={
                  <>
                    {assistWords ? <div className="st-item-d st-now">{assistWords}</div> : null}
                    {assistHealth.hasLines ? (
                      <button
                        type="button"
                        className={`assist-health-btn ui-hit ${assistHealth.tone}`}
                        aria-expanded={assistOpen}
                        data-testid="assist-health-toggle"
                        onClick={() => setAssistFold((prev: AssistFoldState) => toggleAssistFoldState(prev, assistHealth.abnormalKey))}
                      >
                        <i className="dot" aria-hidden="true" />
                        <span className="assist-health-lbl">{assistHealth.label}</span>
                        <ChevronDown className="assist-health-chev" aria-hidden="true" />
                      </button>
                    ) : (
                      <div className="st-item-d" data-testid="assist-health-empty">{assistHealth.label}</div>
                    )}
                  </>
                }
              >
                <ModelPicker title={`${p.assist.title}`} rows={p.assist.rows} layout={ASSIST_LAYOUT} ops={ops} eff={assistEff} next={p.next?.assist} />
              </Item>
              <Collapsible open={assistOpen}>
                <CollapsiblePanel className="st-runs-panel" data-testid="assist-runs-panel">
                  <RecentRuns lines={assistLines} />
                </CollapsiblePanel>
              </Collapsible>
            </>
          ) : null}
        </div>
      </section>

      {hasFailoverSec ? (
        <section className="st-sec" id="worker-failover" ref={failoverSecRef} data-testid="settings-model-failover">
          <div className="st-sec-head">
            <h3 className="st-h">受限自动备用</h3>
            {p.worker_failover ? <WorkerFailoverInfoPopover note={p.worker_failover.note} backupTitle={backupTitle} /> : null}
          </div>
          <div className="st-list st-card">
            {hasBackup && p.backup ? (
              <>
                <Item
                  label={backupTitle}
                  hint={p.backup.note}
                  desc="撞限流或额度用完时自动切用"
                >
                  <ModelPicker
                    title={backupTitle}
                    rows={p.backup.rows}
                    layout={BACKUP_LAYOUT}
                    ops={ops}
                    eff={backupEff}
                    next={p.next?.backup}
                  />
                </Item>
                {p.backup.status?.active ? (
                  <BackupActiveBanner status={p.backup.status} ops={ops} now={now} />
                ) : null}
              </>
            ) : null}
            {p.worker_failover ? (
              <WorkerFailoverCard
                wf={p.worker_failover}
                catalog={p.model_catalog ?? []}
                ops={ops}
                now={now}
              />
            ) : null}
          </div>
        </section>
      ) : null}

      {p.council ? <CouncilDefaultsSection council={p.council} launchModels={launchModels} ops={ops} /> : null}
      {p.lane_quiet ? <LaneQuietSection lq={p.lane_quiet} ops={ops} /> : null}
      {configExts.map((s: SettingsExtensionSection) => <ExtensionCard key={s.key} s={s} ops={ops} />)}
      {hasProxy || hasProxyExts ? (
        <p className="st-note">
          代答和任意会话 /agent 的模型在<Link className="st-inline-link" to={proxyTarget || '/settings/proxy'}>「代答」</Link>里改。
        </p>
      ) : null}
      {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
    </>
  );
};

const CouncilDefaultsSection: React.FC<{
  council: SettingsConfigCouncil;
  launchModels?: readonly LaunchModel[];
  ops: Ops;
}> = ({ council, launchModels = [], ops }) => {
  const [mode, setMode] = useState<'chatroom' | 'classic'>(council.mode === 'classic' ? 'classic' : 'chatroom');
  const [preset, setPreset] = useState<'quick' | 'debate' | 'deep'>(
    council.preset === 'quick' || council.preset === 'deep' ? council.preset : 'debate',
  );
  const [timeout, setTimeoutVal] = useState<string>(council.timeout ? String(council.timeout) : '');
  const [selectedModels, setSelectedModels] = useState<string[]>(() => (Array.isArray(council.models) ? council.models : []));
  const modelMap = useMemo(() => {
    const map = new Map<string, LaunchModel>();
    for (const m of launchModels) map.set(m.key, m);
    return map;
  }, [launchModels]);
  const toggleModel = (key: string): void => {
    setSelectedModels((prev: string[]) => {
      if (prev.includes(key)) return prev.filter((x: string) => x !== key);
      if (prev.length >= 4) return prev;
      return [...prev, key];
    });
  };
  const moveModel = (idx: number, delta: -1 | 1): void => {
    setSelectedModels((prev: string[]) => {
      const nextIdx = idx + delta;
      if (nextIdx < 0 || nextIdx >= prev.length) return prev;
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(nextIdx, 0, item);
      return copy;
    });
  };
  const st = ops.st['council'];
  const save = (): void => {
    const t = Number.parseInt(timeout.trim(), 10);
    void ops.run('council', {
      what: 'council',
      mode,
      preset,
      models: selectedModels,
      timeout: Number.isFinite(t) && t >= 60 && t <= 600 ? t : 0,
    });
  };
  return (
    <section className="st-sec" data-testid="settings-council">
      <div className="st-sec-head"><h3 className="st-h">{council.title || '多模型讨论室'}</h3></div>
      <div className="st-list st-card">
        <Item label="默认模式" desc="新建讨论室时默认选中">
          <select className="st-sel" value={mode} onChange={(e) => setMode(e.target.value as 'chatroom' | 'classic')}>
            <option value="chatroom">主持讨论室</option>
            <option value="classic">经典互评</option>
          </select>
        </Item>
        <Item label="默认预设" desc="决定开场梳理与交锋深度">
          <select className="st-sel" value={preset} onChange={(e) => setPreset(e.target.value as 'quick' | 'debate' | 'deep')}>
            <option value="quick">快速把关</option>
            <option value="debate">方案辩论</option>
            <option value="deep">深度共创</option>
          </select>
        </Item>
        <Item label="单轮超时（秒）" desc="60–600，留空用默认">
          <input className="st-inp" style={{ width: 96 }} type="number" min={60} max={600} placeholder="默认" value={timeout} onChange={(e) => setTimeoutVal(e.target.value)} />
        </Item>
        {launchModels.length > 0 ? (
          <Item label="默认参会模型" desc="留空自动挑选健康异构模型；最多选 4 个，可调先后顺序">
            <div className="st-council-models" data-testid="settings-council-models">
              {selectedModels.length > 0 ? (
                <div className="st-cm-order" data-testid="settings-council-order">
                  {selectedModels.map((k: string, idx: number) => {
                    const m = modelMap.get(k);
                    const label = m ? `${m.harness_title} · ${m.label}` : k;
                    return (
                      <div key={k} className="st-cm-row">
                        <span className="st-cm-lbl">{idx + 1}. {label}</span>
                        <span className="st-cm-btns">
                          <button type="button" className="btn sm" disabled={idx === 0} aria-label={`上移 ${label}`} onClick={() => moveModel(idx, -1)}>上移</button>
                          <button type="button" className="btn sm" disabled={idx === selectedModels.length - 1} aria-label={`下移 ${label}`} onClick={() => moveModel(idx, 1)}>下移</button>
                          <button type="button" className="btn sm txt" aria-label={`移除 ${label}`} onClick={() => toggleModel(k)}>移除</button>
                        </span>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="st-note">当前未固定模型（新建讨论室自动挑 3 个异构健康模型）</div>
              )}
              <div className="st-cm-picks">
                {launchModels.map((m: LaunchModel) => {
                  const checked: boolean = selectedModels.includes(m.key);
                  const disabled: boolean = !checked && selectedModels.length >= 4;
                  return (
                    <label key={m.key} className={`st-cm-chip${checked ? ' is-on' : ''}`}>
                      <input type="checkbox" checked={checked} disabled={disabled} onChange={() => toggleModel(m.key)} />
                      <span>{m.harness_title} · {m.label}</span>
                    </label>
                  );
                })}
              </div>
            </div>
          </Item>
        ) : null}
        <div className="st-r">
          <div className="st-l" />
          <div className="st-c" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button type="button" className="btn sm pri" disabled={st?.phase === 'saving'} onClick={save}>保存讨论室默认</button>
            {st?.message ? <span className="st-note">{st.message}</span> : null}
          </div>
        </div>
      </div>
    </section>
  );
};

const WEEK_LABELS: Array<[number, string]> = [[1, '一'], [2, '二'], [3, '三'], [4, '四'], [5, '五'], [6, '六'], [7, '日']];

const LaneQuietSection: React.FC<{ lq: SettingsLaneQuiet; ops: Ops }> = ({ lq, ops }) => {
  const [enabled, setEnabled] = useState<boolean>(lq.enabled);
  const [start, setStart] = useState<string>(lq.start || '09:30');
  const [end, setEnd] = useState<string>(lq.end || '18:30');
  const [days, setDays] = useState<number[]>(lq.days?.length ? lq.days : [1, 2, 3, 4, 5]);
  const [feishuResponseOnly, setFeishuResponseOnly] = useState<boolean>(Boolean(lq.feishu_response_only));
  const st = ops.st['lane_quiet'];
  const toggleDay = (d: number): void => {
    setDays((prev) => (prev.includes(d) ? prev.filter((x) => x !== d) : [...prev, d].sort((a, b) => a - b)));
  };
  const save = (): void => {
    void ops.run('lane_quiet', {
      what: 'lane_quiet',
      enabled,
      start,
      end,
      days,
      feishu_response_only: feishuResponseOnly,
    });
  };
  return (
    <section className="st-sec" data-testid="settings-lane-quiet">
      <div className="st-sec-head"><h3 className="st-h">主副线静默与飞书防打扰</h3></div>
      <div className="st-list st-card">
        <Item label="副线工作时段静默" desc="静默时段内副线专项不推飞书私聊顶层">
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
            <span>{enabled ? '已开启' : '已关闭'}</span>
          </label>
        </Item>
        <Item label="静默时段" desc="HH:MM – HH:MM">
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <input className="st-inp" style={{ width: 92 }} value={start} onChange={(e) => setStart(e.target.value)} />
            <span>–</span>
            <input className="st-inp" style={{ width: 92 }} value={end} onChange={(e) => setEnd(e.target.value)} />
          </div>
        </Item>
        <Item label="生效星期">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
            {WEEK_LABELS.map(([d, lbl]) => (
              <button key={d} type="button" className={`btn sm${days.includes(d) ? ' pri' : ''}`} onClick={() => toggleDay(d)}>{lbl}</button>
            ))}
          </div>
        </Item>
        <Item label="飞书仅需回应时提醒" desc="仅在有问题/审批/交互按钮时推送飞书，其余留存在网页工作台">
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <input type="checkbox" checked={feishuResponseOnly} onChange={(e) => setFeishuResponseOnly(e.target.checked)} />
            <span>{feishuResponseOnly ? '已开启' : '已关闭'}</span>
          </label>
        </Item>
        <div className="st-r">
          <div className="st-l" />
          <div className="st-c" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button type="button" className="btn sm pri" disabled={st?.phase === 'saving'} onClick={save}>保存静默设置</button>
            {st?.message ? <span className="st-note">{st.message}</span> : null}
          </div>
        </div>
      </div>
    </section>
  );
};

// compat(v21 的新话题页、管家页和已下线的群聊页，L4)：旧 Covey 推 main 页时照旧画
export const MainTab: React.FC<{ p: SettingsMainPage; ops: Ops }> = ({ p, ops }) => (
  <>
    <Top summary={p.summary} />
    <Rows
      rows={p.rows}
      ops={ops}
      head={p.harness ? <div className="st-r"><div className="st-l">Harness</div><div className="st-c"><div className="st-ro"><span className="st-val">{p.harness}</span></div></div></div> : undefined}
    />
    {p.more?.length ? (
      <>
        <h3 className="st-h">更多</h3>
        <Rows rows={p.more} ops={ops} />
      </>
    ) : null}
    <Note text={p.note} />
    <Note text={p.locked} />
  </>
);
