import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Navigate, NavLink, useNavigate, useParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Check, ExternalLink, Search, Sparkles, X } from 'lucide-react';
import { SELFHOST } from '@client/src/selfhost/flag';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import type {
  CouncilPreset,
  LaunchModel,
  SettingsAutoFallback,
  SettingsConfigCouncil,
  SettingsConfigPage,
  SettingsData,
  SettingsError,
  SettingsGroupItem,
  SettingsGroupsPage,
  SettingsLaneQuiet,
  SettingsNodesPage,
  SettingsProxyContact,
  SettingsProxyPage,
  SettingsRedactionPage,
  SettingsRow,
  SettingsTone,
  SettingsWorkspaceItem,
  SettingsWorkspacePage,
} from '@shared/api.interface';
import { postOutbox } from '@client/src/api/workbench';
import { waitOutbox } from './sendOp';
import { newOpId, SETTINGS_KEY, SNAPSHOT_KEY, useSettings } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { Head } from './Head';
import { BADGE_STYLES, PALETTES } from './palettes';
import { TopicBadge } from './RoleAvatar';
import { setBadgeStyle, setPalette, useUi } from './store';
import { ago } from './topicText';
import { ConfirmButton, useTick } from './ui';
import { CustomSelect, HealthDot, parseOptionHealth } from './CustomSelect';
import { ModelOverridesNotice } from './ModelOverridesNotice';
import { ProjectMemoryHealthCard } from './ProjectMemoryHealthCard';
import { RunningDiagCard } from './StuckBanner';
import { SettingsHome } from './SettingsHome';
import { WorkerFailoverCard } from './WorkerFailoverCard';
import { buildSettingsNavGroups, canonicalSettingsTab, diagAlertCount, findNavGroupLabel, resolveSettingsTabs } from './settingsNav';
import { buildSettingsSearchIndex, searchSettings } from './settingsSearch';
import './council.css';
import { sortModels } from './modelSort';
import { pickKind } from './launch';
import { appendLines, dropLine, planTerms, type TermLine, type TermPlan } from './redactionTerms';
import { opWords, plainReceipt } from './opWords';
import './settings.css';

/* ---------- 发件：每个动作一个 id，保存中 → 回执（Covey 回的话，回执前 Covey 已推新快照）→ 立刻重拉快照，2 秒后再拉一次保险 ---------- */
/** late：等满了 Covey 还没回音（不是失败：操作还在发件箱里，Covey 回来会照做；说法同 opWords，P1-C2） */
interface Phase {
  phase: 'saving' | 'done' | 'failed' | 'late';
  message: string;
}
/** 一次保存的结果：late 是等满了还没回音（操作还在发件箱里） */
type OpEnd = 'done' | 'failed' | 'late';
interface Ops {
  st: Record<string, Phase>;
  /** keep：没办成的提示一直留着（表单用：输入还在，人可能没在看）；不给就是 8 秒后收起 */
  run: (id: string, payload: Record<string, unknown>, keep?: boolean) => Promise<OpEnd>;
}

function useOps(): Ops {
  const qc = useQueryClient();
  const [st, setSt] = useState<Record<string, Phase>>({});
  const alive = useRef<boolean>(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const run = useCallback(
    async (id: string, payload: Record<string, unknown>, keep = false): Promise<OpEnd> => {
      const put = (p: Phase): void => {
        if (alive.current) setSt((s: Record<string, Phase>) => ({ ...s, [id]: p }));
      };
      const refetch = (): Promise<unknown> => qc.refetchQueries({ queryKey: SETTINGS_KEY });
      // 失败的提示 8 秒后收起（还是这一条才收）
      const fade = (message: string): void => {
        if (keep) return;
        window.setTimeout(() => {
          if (alive.current) setSt((s: Record<string, Phase>) => (s[id]?.phase === 'failed' && s[id].message === message ? { ...s, [id]: { phase: 'done', message: '' } } : s));
        }, 8000);
      };
      put({ phase: 'saving', message: '' });
      const opId: string = newOpId();
      try {
        await postOutbox({ op_id: opId, kind: 'settings', payload });
      } catch (e) {
        const message = opWords('unsent', errorText(e));
        put({ phase: 'failed', message });
        fade(message);
        return 'failed';
      }
      // Covey 回执前已经推了新快照：长轮询挂着等回执（sendOp 的 waitOutbox），done 就立刻重拉快照，拉到了才算保存完（格子在这之前显示“保存中”）
      const r = await waitOutbox(opId, { ms: 90000 });
      if (r && (r.state === 'done' || r.state === 'failed')) {
        if (r.state === 'done' && payload.what === 'steward_profile') void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
        try {
          await refetch();
        } catch {
          /* 快照这次没拉到，后面还有一次 */
        }
        const message = r.state === 'done' ? plainReceipt(r.message) : opWords('failed', r.message);
        put({ phase: r.state, message });
        window.setTimeout(() => void refetch(), 2000);
        if (r.state === 'failed') fade(message);
        return r.state;
      }
      put({ phase: 'late', message: opWords('timeout') });
      window.setTimeout(() => void refetch(), 2000);
      return 'late';
    },
    [qc],
  );
  return { st, run };
}

const Receipt: React.FC<{ s?: Phase; cell?: boolean }> = ({ s, cell }) => {
  if (!s) return null;
  if (cell) {
    // 配置页的格子：保存中、成功都不占位（格子自己有转圈和半透明）；失败是格子下方浮着的一条，不撑高格子
    return s.phase === 'failed' ? <div className="st-pop" role="alert">{s.message}</div> : s.phase === 'late' ? <div className="st-pop late" role="status">{s.message}</div> : null;
  }
  if (s.phase === 'saving') return <div className="st-rc">保存中…</div>;
  if (s.phase === 'failed') return <div className="st-rc bad">{s.message}</div>;
  return s.message ? <div className="st-rc">{s.message}</div> : null;
};

/* ---------- 零件 ---------- */
const TONE: Record<SettingsTone, string> = { green: 'result', orange: 'waiting', red: 'stopped', neutral: 'queued', blue: 'running' };
const Tag: React.FC<{ tone: SettingsTone; text: string }> = ({ tone, text }) => <span className={`pill tone-${TONE[tone] ?? 'queued'}`}>{text}</span>;

/** 去飞书改：有链接就在新窗口打开机器人；没有就提示去哪里改 */
const FeishuBtn: React.FC<{ feishu: string; link?: boolean }> = ({ feishu, link }) => {
  const [hint, setHint] = useState<boolean>(false);
  const cls: string = link ? 'st-link' : 'btn';
  if (feishu) {
    return (
      <a className={cls} href={feishu} target="_blank" rel="noopener noreferrer">
        去飞书改{link ? null : <ExternalLink />}
      </a>
    );
  }
  return (
    <span className="st-fx">
      <button type="button" className={cls} onClick={() => setHint(!hint)}>去飞书改</button>
      {hint ? <span className="st-hint">在飞书机器人菜单「设置」里改</span> : null}
    </span>
  );
};

const Top: React.FC<{ summary: string; feishu: string; badge?: string; extra?: React.ReactNode }> = ({ summary, feishu, badge, extra }) => (
  <div className="st-top">
    <div className="st-sum">{summary}</div>
    {badge ? <span className="st-save-hint live">{badge}</span> : null}
    {extra}
    <FeishuBtn feishu={feishu} link />
  </div>
);

/** 两步确认：先点“移除”，行内换成“确认移除 / 取消”；文案写清楚丢什么 */
const Confirm: React.FC<{ text: string; ok: string; busy?: boolean; onOk: () => void; onNo: () => void }> = ({ text, ok, busy, onOk, onNo }) => (
  <div className="st-edit st-ask">
    <span className="st-usev">{text}</span>
    <button type="button" className={`btn sm${ok === "确定改" ? " pri" : " danger"}`} disabled={busy} onClick={onOk}>{ok}</button>
    <button type="button" className="btn sm st-quiet" onClick={onNo}>取消</button>
  </div>
);

const Choice: React.FC<{ row: SettingsRow; busy: boolean; onPick: (v: string) => void; compact?: boolean }> = ({ row, busy, onPick, compact }) => {
  // 配置页的格子（compact）：一个选项是只读文字，其余一律下拉；别处照旧：多于 5 个下拉
  const kind: 'one' | 'sel' | 'seg' = compact ? pickKind(row.options) : row.options.length > 5 ? 'sel' : 'seg';
  if (kind === 'one') {
    return <span className="st-one" title={row.text}>{row.options[0]?.text ?? row.text}</span>;
  }
  if (kind === 'sel') {
    const isModelRow = row.label === '模型';
    let opts = row.options.map((o) => {
      const parsed = isModelRow ? parseOptionHealth(o.text) : { clean: o.text };
      return { value: o.value, text: parsed.clean, health: parsed.health, group: undefined as string | undefined };
    });
    if (!opts.some((o) => o.value === row.current)) {
      const parsed = isModelRow ? parseOptionHealth(row.text) : { clean: row.text };
      opts.unshift({ value: row.current, text: parsed.clean, health: parsed.health, group: undefined });
    }
    if (isModelRow) {
      opts = sortModels(
        opts,
        (o) => o.value,
        (o) => o.text,
        (o) => o.health,
      ).map(({ item, family }) => ({ ...item, group: family.label }));
    }
    return (
      <CustomSelect
        label={row.label}
        compact
        searchable={isModelRow}
        showHealthDot={isModelRow}
        options={opts}
        value={row.current}
        disabled={busy}
        onPick={onPick}
      />
    );
  }
  return (
    <div className="st-opts" role="radiogroup" aria-label={row.label}>
      {row.options.map((o) => (
        <button key={o.value} title={o.text} type="button" role="radio" aria-checked={o.value === row.current} className={`st-opt${o.value === row.current ? ' on' : ''}`} disabled={busy} onClick={() => o.value !== row.current && onPick(o.value)}>
          {o.text}
        </button>
      ))}
    </div>
  );
};

/** 字长的项：手机上占整行 */
const WIDE: Set<string> = new Set(['t_model', 'model', 'r_model', 'l_model', 's_model', 't_space', 'space', 'mode', 'subagent']);

const RowView: React.FC<{ row: SettingsRow; ops: Ops; feishu: string; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; cell?: boolean; stale?: boolean }> = ({ row, ops, feishu, mk, cell, stale }) => {
  const s: Phase | undefined = ops.st[row.key];
  const busy: boolean = s?.phase === 'saving';
  // 点了就先照选的画，Covey 推来新快照（current 变了）再以快照为准；没成功就回到快照的值
  const [want, setWant] = useState<string | null>(null);
  // 要先确认的选项（管家的“私聊顶层的消息”改成 topics）：先在行内问，确定才发
  const [ask, setAsk] = useState<string | null>(null);
  useEffect(() => setWant(null), [row.current]);
  const shown: SettingsRow =
    want !== null && s?.phase === 'saving'
      ? { ...row, current: want, text: row.options.find((o) => o.value === want)?.text ?? row.text }
      : row;
  return (
    <div className={cell ? `st-cell${WIDE.has(row.key) ? ' wd' : ''}${row.key === 'subagent' || row.key === 'mode' ? ' x2' : ''}${busy ? ' saving' : ''}${stale ? ' upd' : ''}` : 'st-r'}>
      <div className="st-l">{row.label}</div>
      <div className="st-c">
        {stale ? (
          <span className="st-one st-wait" aria-live="polite">更新中…</span>
        ) : row.editable ? (
          <Choice
            compact={cell}
            row={shown}
            busy={busy}
            onPick={(v: string) => {
              if (v === 'topics' && row.confirm?.topics) {
                setAsk(v);
                return;
              }
              setAsk(null);
              setWant(v);
              void ops.run(row.key, mk ? mk(row, v) : { what: 'row', kind: row.kind, option: v });
            }}
          />
        ) : (
          <div className="st-ro"><span className="st-val" title={row.text}>{row.text}</span><FeishuBtn feishu={feishu} link /></div>
        )}
        {ask !== null && row.confirm?.topics ? (
          <Confirm
            text={row.confirm.topics}
            ok="确定改"
            onOk={() => {
              setAsk(null);
              setWant(ask);
              void ops.run(row.key, { what: 'row', kind: row.kind, option: ask, confirm: true });
            }}
            onNo={() => setAsk(null)}
          />
        ) : null}
        <Receipt s={s} cell={cell} />
      </div>
    </div>
  );
};

const Rows: React.FC<{ rows: SettingsRow[]; ops: Ops; feishu: string; head?: React.ReactNode; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ rows, ops, feishu, head, mk }) => (
  <div className="st-list">
    {head}
    {rows.map((r: SettingsRow) => <RowView key={r.key} row={r} ops={ops} feishu={feishu} mk={mk} />)}
  </div>
);

/** 联动：Harness → 供应商 → 模型 → 思考预算。同一组里前面的项正在保存，后面的项在新快照到来前显示“更新中…” */
const LINK = /^(?:t_|r_|l_)?(harness|provider|model|effort)$/;
const LINK_ORDER: string[] = ['harness', 'provider', 'model', 'effort'];
const linked = (g: SettingsRow[], i: number, ops: Ops): boolean => {
  const me: number = LINK_ORDER.indexOf(LINK.exec(g[i].key)?.[1] ?? '');
  if (me < 1) return false;
  return g.some((r: SettingsRow) => {
    const at: number = LINK_ORDER.indexOf(LINK.exec(r.key)?.[1] ?? '');
    return at >= 0 && at < me && ops.st[r.key]?.phase === 'saving';
  });
};

/** 配置页的紧凑排版：按 key 分行（每行一组格子），数据里没有的 key 跳过；不认识的 key 放到最后一行。start（直接开工）在下线，有就照旧一行显示 */
const Grid: React.FC<{ rows: SettingsRow[]; layout: string[][]; ops: Ops; feishu: string; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ rows, layout, ops, feishu, mk }) => {
  const by: Record<string, SettingsRow> = {};
  rows.forEach((r: SettingsRow) => { by[r.key] = r; });
  const known: Set<string> = new Set(layout.flat());
  const groups: SettingsRow[][] = layout.map((g: string[]) => g.filter((k: string) => by[k]).map((k: string) => by[k])).filter((g: SettingsRow[]) => g.length);
  const rest: SettingsRow[] = rows.filter((r: SettingsRow) => !known.has(r.key));
  if (rest.length) groups.push(rest);
  if (!groups.length) return null;
  return (
    <div className="st-list">
      {groups.map((g: SettingsRow[]) => (
        <div key={g[0].key} className={`st-gr cfg n${Math.min(g.length, 4)}`}>
          {g.map((r: SettingsRow, i: number) => <RowView key={r.key} row={r} ops={ops} feishu={feishu} mk={mk} cell stale={linked(g, i, ops)} />)}
        </div>
      ))}
    </div>
  );
};
const TOPIC_LAYOUT: string[][] = [['t_harness', 't_provider', 't_model', 't_effort'], ['t_space', 't_run_mode', 't_redact']];
const MAIN_LAYOUT: string[][] = [['harness', 'provider', 'model', 'effort'], ['space', 'redact', 'compact'], ['mode']];
const REVIEW_LAYOUT: string[][] = [['r_harness', 'r_provider', 'r_model', 'r_effort']];
/** v36 专项负责人：新建的专项，负责人用的 Harness、模型、思考预算（开了专项才有这一段） */
const LEAD_LAYOUT: string[][] = [['l_harness', 'l_provider', 'l_model', 'l_effort']];
const STEWARD_LAYOUT: string[][] = [['s_harness', 's_provider', 's_model', 's_effort']];
const MORE_LAYOUT: string[][] = [['subagent']];

const Note: React.FC<{ text?: string }> = ({ text }) => (text ? <p className="st-note">{text}</p> : null);

const ErrorPage: React.FC<{ error: string; feishu: string }> = ({ error, feishu }) => (
  <div className="st-empty">
    <p>{error}</p>
    <FeishuBtn feishu={feishu} />
  </div>
);
const isErr = (p: unknown): p is SettingsError => !!p && typeof p === 'object' && typeof (p as SettingsError).error === 'string';

/* ---------- 各页 ---------- */
const CouncilDefaultsSection: React.FC<{
  cfg: SettingsConfigCouncil;
  launchModels: LaunchModel[];
  ops: Ops;
}> = ({ cfg, launchModels, ops }) => {
  const maxModels = cfg.max_models ?? 4;
  const defaultTimeout = cfg.default_timeout ?? 180;
  const minTimeout = cfg.min_timeout ?? 60;
  const maxTimeout = cfg.max_timeout ?? 600;
  const timeoutPresets = cfg.timeout_presets ?? [180, 240, 300, 420, 600];
  const savedTimeout = typeof cfg.timeout === 'number' && Number.isInteger(cfg.timeout) ? cfg.timeout : 0;
  const [preset, setPreset] = useState<'' | CouncilPreset>(cfg.preset ?? '');
  const [mode, setMode] = useState<'' | 'chatroom' | 'classic'>(cfg.mode ?? '');
  const [models, setModels] = useState<string[]>(() => (cfg.models ?? []).slice(0, maxModels));
  const [timeoutInput, setTimeoutInput] = useState<string>(() => (savedTimeout > 0 ? String(savedTimeout) : ''));
  const id = 'council';
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';

  useEffect(() => {
    setPreset(cfg.preset ?? '');
    setMode(cfg.mode ?? '');
    setModels((cfg.models ?? []).slice(0, maxModels));
    setTimeoutInput(savedTimeout > 0 ? String(savedTimeout) : '');
  }, [cfg.preset, cfg.mode, cfg.models, maxModels, savedTimeout]);

  const sorted = React.useMemo(
    () => sortModels(launchModels, (m: LaunchModel) => m.key, (m: LaunchModel) => m.label, (m: LaunchModel) => m.health),
    [launchModels],
  );
  const labelMap = React.useMemo(() => {
    const m = new Map<string, string>();
    for (const { item } of sorted) m.set(item.key, `${item.label} · ${item.harness_title}`);
    return m;
  }, [sorted]);

  const toggleModel = (key: string): void => {
    setModels((prev: string[]) => {
      if (prev.includes(key)) return prev.filter((k: string) => k !== key);
      if (prev.length >= maxModels) return prev;
      return [...prev, key];
    });
  };
  const moveModel = (idx: number, delta: -1 | 1): void => {
    setModels((prev: string[]) => {
      const next = idx + delta;
      if (next < 0 || next >= prev.length) return prev;
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(next, 0, item);
      return copy;
    });
  };

  const trimmedTimeout = timeoutInput.trim();
  const parsedTimeout = trimmedTimeout === '' ? 0 : Number(trimmedTimeout);
  const timeoutValid =
    trimmedTimeout === ''
    || (Number.isInteger(parsedTimeout) && parsedTimeout >= minTimeout && parsedTimeout <= maxTimeout);
  const effectiveTimeout = timeoutValid ? parsedTimeout : savedTimeout;

  const dirty =
    preset !== (cfg.preset ?? '')
    || mode !== (cfg.mode ?? '')
    || effectiveTimeout !== savedTimeout
    || models.length !== (cfg.models ?? []).length
    || models.some((k: string, idx: number) => k !== (cfg.models ?? [])[idx]);

  const save = (): void => {
    if (!timeoutValid) return;
    void ops.run(id, { what: 'council', preset, mode, models, timeout: parsedTimeout });
  };

  const presetOpts = cfg.presets ?? [
    { value: '', label: '默认（方案辩论）' },
    { value: 'quick', label: '快速把关' },
    { value: 'debate', label: '方案辩论' },
    { value: 'deep', label: '深度共创' },
  ];
  const modeOpts = cfg.modes ?? [
    { value: '', label: '默认（主持讨论室）' },
    { value: 'chatroom', label: '主持讨论室' },
    { value: 'classic', label: '经典互评' },
  ];

  return (
    <section className="st-sec" id="st-sec-council" data-testid="settings-council-section">
      <div className="st-sec-hd">
        <h3 className="st-h">{cfg.title}</h3>
        <span className="st-save-hint">改完点保存生效</span>
      </div>
      <div className="st-list">
        <div className="st-r">
          <div className="st-l">默认形式</div>
          <div className="st-c">
            <div className="st-opts" role="radiogroup" aria-label="默认讨论形式">
              {presetOpts.map((opt) => (
                <button
                  type="button"
                  role="radio"
                  aria-checked={preset === opt.value}
                  key={opt.value || 'default'}
                  className={`st-opt sm${preset === opt.value ? ' on' : ''}`}
                  disabled={busy}
                  onClick={() => setPreset(opt.value as '' | CouncilPreset)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="st-r">
          <div className="st-l">默认模式</div>
          <div className="st-c">
            <div className="st-opts" role="radiogroup" aria-label="默认讨论模式">
              {modeOpts.map((opt) => (
                <button
                  type="button"
                  role="radio"
                  aria-checked={mode === opt.value}
                  key={opt.value || 'default'}
                  className={`st-opt sm${mode === opt.value ? ' on' : ''}`}
                  disabled={busy}
                  onClick={() => setMode(opt.value as '' | 'chatroom' | 'classic')}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="st-r">
          <div className="st-l">单轮超时</div>
          <div className="st-c st-ctrl-col">
            <div className="st-ctrl-inline">
              <div className="st-opts" role="radiogroup" aria-label="单轮发言超时快捷档位" data-testid="settings-council-timeout-presets">
                <button
                  type="button"
                  role="radio"
                  aria-checked={trimmedTimeout === ''}
                  className={`st-opt sm${trimmedTimeout === '' ? ' on' : ''}`}
                  disabled={busy}
                  onClick={() => setTimeoutInput('')}
                >
                  默认（{defaultTimeout}s）
                </button>
                {timeoutPresets.map((sec: number) => (
                  <button
                    type="button"
                    role="radio"
                    aria-checked={timeoutValid && parsedTimeout === sec}
                    key={sec}
                    className={`st-opt sm${timeoutValid && parsedTimeout === sec ? ' on' : ''}`}
                    disabled={busy}
                    onClick={() => setTimeoutInput(String(sec))}
                  >
                    {sec}s
                  </button>
                ))}
              </div>
              <label className="st-num-wrap">
                <input
                  type="number"
                  min={minTimeout}
                  max={maxTimeout}
                  step={10}
                  value={timeoutInput}
                  placeholder={String(defaultTimeout)}
                  disabled={busy}
                  aria-label="单轮发言超时（秒）"
                  data-testid="settings-council-timeout-input"
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTimeoutInput(e.target.value)}
                  className="st-in-t st-num-inp"
                />
                <span className="st-faint">秒（{minTimeout}–{maxTimeout}）</span>
              </label>
            </div>
            {!timeoutValid ? (
              <span className="st-fail" data-testid="settings-council-timeout-error">
                请输入 {minTimeout}–{maxTimeout} 之间的整数秒，或留空使用默认
              </span>
            ) : null}
          </div>
        </div>

        <div className="st-r">
          <div className="st-l">默认加入模型</div>
          <div className="st-c st-ctrl-col">
            <div className="st-ctrl-head">
              <span className="st-hint2">
                {models.length === 0
                  ? '留空时按实时健康状态自动挑选异构模型'
                  : `已选 ${models.length} / ${maxModels} 个，按顺序优先邀请`}
              </span>
              {models.length > 0 ? (
                <button
                  type="button"
                  className="st-link"
                  disabled={busy}
                  onClick={() => setModels([])}
                >
                  <Sparkles size={13} /> 清空回退自动选模
                </button>
              ) : null}
            </div>
            {models.length > 0 ? (
              <div className="st-picked-list">
                {models.map((k: string, idx: number) => (
                  <span key={k} className="st-picked-chip">
                    <span>{idx + 1}. {labelMap.get(k) ?? k}</span>
                    <button
                      type="button"
                      className="st-chip-btn"
                      disabled={busy || idx === 0}
                      aria-label="上移"
                      title="上移"
                      onClick={() => moveModel(idx, -1)}
                    >
                      <ArrowUp size={12} />
                    </button>
                    <button
                      type="button"
                      className="st-chip-btn"
                      disabled={busy || idx === models.length - 1}
                      aria-label="下移"
                      title="下移"
                      onClick={() => moveModel(idx, 1)}
                    >
                      <ArrowDown size={12} />
                    </button>
                    <button
                      type="button"
                      className="st-chip-btn"
                      disabled={busy}
                      aria-label="移除"
                      title="移除"
                      onClick={() => toggleModel(k)}
                    >
                      <X size={12} />
                    </button>
                  </span>
                ))}
              </div>
            ) : null}
            {sorted.length > 0 ? (
              <div className="mc-list" role="listbox" aria-multiselectable="true" data-testid="settings-council-models">
                {(() => {
                  let lastGroup = '';
                  return sorted.map(({ item: m, family }) => {
                    const checked = models.includes(m.key);
                    const atMax = !checked && models.length >= maxModels;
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
                          disabled={busy || atMax}
                          onClick={() => toggleModel(m.key)}
                        >
                          <span className="mc-chk">{checked ? <Check /> : null}</span>
                          <HealthDot health={m.health} />
                          <span className="mc-mname" title={`${m.harness_title} · ${m.label}`}>{m.label}</span>
                          <span className="mc-mmeta">{m.harness_title}</span>
                        </button>
                      </React.Fragment>
                    );
                  });
                })()}
              </div>
            ) : null}
          </div>
        </div>

        <div className="st-bar">
          <span className="st-why">网页发起、飞书 /discuss 与检查点拉起讨论室均沿用此默认配置。</span>
          <button
            type="button"
            className="btn sm pri"
            disabled={busy || !dirty || !timeoutValid}
            onClick={save}
            data-testid="settings-council-save"
          >
            {busy ? '保存中…' : '保存讨论室默认配置'}
          </button>
        </div>
      </div>
      <Receipt s={s} />
      <Note text={cfg.note} />
    </section>
  );
};

const WEEKDAY_OPTS: readonly { day: number; label: string }[] = [
  { day: 1, label: '周一' },
  { day: 2, label: '周二' },
  { day: 3, label: '周三' },
  { day: 4, label: '周四' },
  { day: 5, label: '周五' },
  { day: 6, label: '周六' },
  { day: 7, label: '周日' },
];

const LaneQuietSection: React.FC<{ cfg: SettingsLaneQuiet; ops: Ops }> = ({ cfg, ops }) => {
  const [enabled, setEnabled] = useState<boolean>(cfg.enabled);
  const [feishuResponseOnly, setFeishuResponseOnly] = useState<boolean>(cfg.feishu_response_only === true);
  const [start, setStart] = useState<string>(cfg.start || '09:30');
  const [end, setEnd] = useState<string>(cfg.end || '18:30');
  const [days, setDays] = useState<number[]>(() => [...(cfg.days ?? [1, 2, 3, 4, 5])].sort((a, b) => a - b));
  const id = 'lane_quiet';
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';

  useEffect(() => {
    setEnabled(cfg.enabled);
    setFeishuResponseOnly(cfg.feishu_response_only === true);
    setStart(cfg.start || '09:30');
    setEnd(cfg.end || '18:30');
    setDays([...(cfg.days ?? [1, 2, 3, 4, 5])].sort((a, b) => a - b));
  }, [cfg.enabled, cfg.feishu_response_only, cfg.start, cfg.end, cfg.days]);

  const toggleDay = (d: number): void => {
    setDays((prev: number[]) => (prev.includes(d) ? prev.filter((x: number) => x !== d) : [...prev, d].sort((a, b) => a - b)));
  };

  const origDays: number[] = [...(cfg.days ?? [])].sort((a, b) => a - b);
  const dirty: boolean =
    enabled !== cfg.enabled
    || feishuResponseOnly !== (cfg.feishu_response_only === true)
    || start !== cfg.start
    || end !== cfg.end
    || days.length !== origDays.length
    || days.some((d: number, idx: number) => d !== origDays[idx]);

  const timeInvalid: boolean = enabled && (!/^([01]\d|2[0-3]):[0-5]\d$/.test(start) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(end) || start === end);
  const daysInvalid: boolean = enabled && days.length === 0;
  const invalidMsg: string = timeInvalid
    ? (start === end ? '静默开始时间和结束时间不能相同' : '请填写有效的开始和结束时间')
    : daysInvalid
      ? '请至少选择一天生效星期'
      : '';

  const previewText: string = !enabled
    ? (feishuResponseOnly ? '已暂停副线按时段静默 · 全天仅需回应时弹飞书' : '已暂停副线静默：主线与副线全天均照常提醒')
    : `${days.join(',') === '1,2,3,4,5' ? '周一至周五' : days.length === 7 ? '每天' : days.map((d) => WEEKDAY_OPTS[d - 1]?.label ?? '').join('、')} ${start}–${end} 副线静默，其余时段照常提醒${feishuResponseOnly ? ' · 飞书仅需回应时提醒' : ''}`;

  const save = (): void => {
    if (invalidMsg) return;
    void ops.run(
      id,
      { what: 'lane_quiet', enabled, start, end, days, tz: cfg.tz, feishu_response_only: feishuResponseOnly },
      true,
    );
  };

  return (
    <section className="st-sec" id="st-sec-lane-quiet" data-testid="settings-lane-quiet-section">
      <div className="st-sec-hd">
        <h3 className="st-h">飞书提醒过滤与副线静默</h3>
        <span className="st-save-hint">改完点保存生效</span>
      </div>
      <div className="st-list">
        <div className="st-r st-sw-r">
          <div className="st-c">
            <div className="st-l2">仅需我回应才弹飞书</div>
            <div className="st-hint2">
              全天生效（主线+副线）：仅待答问题/暂停拍板、含待决定记忆建议的晚间卡、终态失败/被拒与飞书直聊回复弹飞书；普通完成汇报、图片与整理提议仅留网页工作台，纯信息早晚汇总与节点告警静默不发。
            </div>
          </div>
          <Switch
            on={feishuResponseOnly}
            busy={busy}
            label="仅需我回应才弹飞书"
            onClick={() => setFeishuResponseOnly((v: boolean) => !v)}
          />
        </div>

        <div className="st-r st-sw-r">
          <div className="st-c">
            <div className="st-l2">启用副线按时段静默</div>
            <div className="st-hint2">
              主线专项全天照常提醒；副线专项在静默时段内仅落盘不外推私聊，关闭后不影响上方「仅需我回应才弹飞书」单独保存。
            </div>
          </div>
          <Switch
            on={enabled}
            busy={busy}
            label="启用副线静默"
            onClick={() => setEnabled((v: boolean) => !v)}
          />
        </div>

        <div className={`st-r${!enabled ? ' st-muted-row' : ''}`}>
          <div className="st-l">静默时段</div>
          <div className="st-c st-ctrl-inline">
            <input
              type="time"
              aria-label="静默开始时间"
              data-testid="lane-quiet-start"
              value={start}
              disabled={busy || !enabled}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setStart(e.target.value)}
              className="st-time-inp"
            />
            <span className="st-faint">至</span>
            <input
              type="time"
              aria-label="静默结束时间"
              data-testid="lane-quiet-end"
              value={end}
              disabled={busy || !enabled}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setEnd(e.target.value)}
              className="st-time-inp"
            />
            <span className="st-faint">（{cfg.tz || 'Asia/Shanghai'}）</span>
          </div>
        </div>

        <div className={`st-r${!enabled ? ' st-muted-row' : ''}`}>
          <div className="st-l">生效星期</div>
          <div className="st-c st-ctrl-inline">
            <div className="st-opts" role="group" aria-label="生效星期">
              {WEEKDAY_OPTS.map((opt) => (
                <button
                  type="button"
                  key={opt.day}
                  className={`st-opt sm${days.includes(opt.day) ? ' on' : ''}`}
                  disabled={busy || !enabled}
                  aria-pressed={days.includes(opt.day)}
                  onClick={() => toggleDay(opt.day)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="st-link"
              disabled={busy || !enabled}
              onClick={() => setDays([1, 2, 3, 4, 5])}
            >
              工作日
            </button>
            <button
              type="button"
              className="st-link"
              disabled={busy || !enabled}
              onClick={() => setDays([1, 2, 3, 4, 5, 6, 7])}
            >
              每天
            </button>
          </div>
        </div>

        <div className="st-bar">
          <span className={`st-why${invalidMsg ? ' bad' : ''}`}>
            {invalidMsg || `当前规则：${previewText}`}
          </span>
          <button
            type="button"
            className="btn sm pri"
            disabled={busy || !dirty || !!invalidMsg}
            onClick={save}
            data-testid="settings-lane-quiet-save"
          >
            {busy ? '保存中…' : '保存提醒与静默配置'}
          </button>
        </div>
      </div>
      <Receipt s={s} />
    </section>
  );
};

const StewardPreferences: React.FC<{ section: NonNullable<SettingsConfigPage['steward']>; ops: Ops }> = ({ section, ops }) => {
  const { name = '', persona = '', traits = '', styles } = section;
  const saved = { name, persona, traits };
  const [edits, setEdits] = useState<typeof saved | null>(null);
  const draft = edits ?? saved;
  const receipt = ops.st.steward_profile;
  const saving = receipt?.phase === 'saving';
  const changed = name !== draft.name || persona !== draft.persona || traits !== draft.traits;
  const save = async (): Promise<void> => {
    const result = await ops.run('steward_profile', { what: 'steward_profile', ...draft }, true);
    if (result === 'done') setEdits(null);
  };
  if (!styles) return <Note text="称呼：幕僚长 · 行事风格：标准幕僚长" />;
  return (
    <div className="st-steward">
      <div className="st-r">
        <label className="st-l" htmlFor="st-steward-name">称呼</label>
        <input id="st-steward-name" className="st-in-t" placeholder="留空用「幕僚长」，2 至 12 个连续汉字" value={draft.name}
          disabled={saving} onChange={(e) => setEdits({ ...draft, name: e.target.value })} />
      </div>
      <div className="st-r">
        <span className="st-l">行事风格</span>
        <div className="st-c">
          <CustomSelect label="行事风格" options={styles} value={draft.persona} disabled={saving}
            onPick={(value) => setEdits({ ...draft, persona: value })} />
          <Note text={styles.find((s) => s.value === draft.persona)?.hint} />
        </div>
      </div>
      <div className="st-r">
        <label className="st-l" htmlFor="st-steward-traits">补充特性</label>
        <textarea id="st-steward-traits" className="st-ta" rows={3} placeholder="例如：先说最可能延期的专项，再列证据。"
          value={draft.traits} disabled={saving} onChange={(e) => setEdits({ ...draft, traits: e.target.value })} />
      </div>
      <div className="st-edit">
        <span className="st-usev">偏好从下一轮生效，不改变权限和请示规则。</span>
        <span className="st-cnt st-end">{Array.from(draft.traits).length}/300</span>
        <button type="button" className="btn sm pri" disabled={saving || !changed} onClick={save}>保存偏好</button>
      </div>
      <Receipt s={receipt} />
    </div>
  );
};

/** 模型默认（T338 / M115）：聚焦新话题、管家、独立复核、专项负责人与子 Agent；讨论室/自动切备与提醒静默已拆入独立子页 */
const ConfigTab: React.FC<{
  p: SettingsConfigPage;
  ops: Ops;
  feishu: string;
}> = ({ p, ops, feishu }) => (
  <>
    <Top summary={p.summary} feishu={feishu} badge="模型选完即时生效" />
    <Note text={p.locked} />
    <ModelOverridesNotice overrides={p.model_overrides} />
    <section className="st-sec" id="st-sec-topic">
      <div className="st-sec-hd">
        <h3 className="st-h">{p.topic.title}</h3>
        <span className="st-save-hint">自己开 / 管家开均沿用</span>
      </div>
      <Grid rows={p.topic.rows} layout={TOPIC_LAYOUT} ops={ops} feishu={feishu} />
      <Note text={p.topic.note} />
      {p.topic.start_note ? <Note text={p.topic.start_note} /> : null}
    </section>
    {p.main ? (
      <section className="st-sec" id="st-sec-main">
        <div className="st-sec-hd">
          <h3 className="st-h">{p.main.title}</h3>
          <span className="st-save-hint">仅主人可改</span>
        </div>
        <Grid rows={p.main.rows} layout={MAIN_LAYOUT} ops={ops} feishu={feishu} />
        <Note text={p.main.note} />
      </section>
    ) : null}
    {p.review ? (
      <section className="st-sec" id="st-sec-review">
        <div className="st-sec-hd">
          <h3 className="st-h">{p.review.title}</h3>
          <span className="st-save-hint">新复核生效</span>
        </div>
        <Grid rows={p.review.rows} layout={REVIEW_LAYOUT} ops={ops} feishu={feishu} />
        <Note text={p.review.note} />
      </section>
    ) : null}
    {p.lead ? (
      <section className="st-sec" id="st-sec-lead">
        <div className="st-sec-hd">
          <h3 className="st-h">{p.lead.title}</h3>
          <span className="st-save-hint">新建专项生效</span>
        </div>
        <Grid rows={p.lead.rows} layout={LEAD_LAYOUT} ops={ops} feishu={feishu} />
        <Note text={p.lead.note} />
      </section>
    ) : null}
    {p.steward ? (
      <section className="st-sec" id="st-sec-steward">
        <h3 className="st-h">{p.steward.title}</h3>
        <Grid rows={p.steward.rows} layout={STEWARD_LAYOUT} ops={ops} feishu={feishu} />
        <Note text={p.steward.note} />
        <StewardPreferences section={p.steward} ops={ops} key={JSON.stringify([p.steward.name, p.steward.persona, p.steward.traits])} />
      </section>
    ) : null}
    {p.more.length ? (
      <section className="st-sec" id="st-sec-more">
        <div className="st-sec-hd">
          <h3 className="st-h">更多</h3>
          <span className="st-save-hint">仅 Claude Code 生效</span>
        </div>
        <Grid rows={p.more} layout={MORE_LAYOUT} ops={ops} feishu={feishu} />
        <Note text={p.more_note} />
      </section>
    ) : null}
  </>
);

/** 讨论室与容灾（T338 / M115 + M901）：多模型讨论室默认配置 + 可编辑的资源不可用自动切备 */
const CouncilTab: React.FC<{
  cfg: SettingsConfigPage | null;
  ops: Ops;
  feishu: string;
  launchModels: LaunchModel[];
  autoFallback?: SettingsAutoFallback;
}> = ({ cfg, ops, feishu, launchModels, autoFallback }) => {
  const fbState: Phase | undefined = ops.st['auto_fallback'];
  return (
    <>
      <Top summary="统一配置多模型讨论室默认值与资源受限时的自动切备模型" feishu={feishu} />
      {cfg?.council ? (
        <CouncilDefaultsSection cfg={cfg.council} launchModels={launchModels} ops={ops} />
      ) : (
        <div className="st-empty">
          <p>当前 Covey 版本未推送讨论室默认配置</p>
          <FeishuBtn feishu={feishu} />
        </div>
      )}
      <WorkerFailoverCard
        status={autoFallback}
        launchModels={launchModels}
        saving={fbState?.phase === 'saving'}
        receipt={<Receipt s={fbState} />}
        onSave={(payload) => void ops.run('auto_fallback', { what: 'auto_fallback', ...payload }, true)}
      />
    </>
  );
};

/** 提醒与静默（T338 / M115）：独立承接飞书提醒过滤与副线按时段静默 */
const NotificationsTab: React.FC<{
  cfg: SettingsConfigPage | null;
  ops: Ops;
  feishu: string;
}> = ({ cfg, ops, feishu }) => (
  <>
    <Top summary="控制飞书私聊打扰范围与副线专项静默时段" feishu={feishu} />
    {cfg?.lane_quiet ? (
      <LaneQuietSection cfg={cfg.lane_quiet} ops={ops} />
    ) : (
      <div className="st-empty">
        <p>当前部署未启用主副线静默免打扰（需在服务端配置 COVEY_SIDE_QUIET=1）</p>
        <FeishuBtn feishu={feishu} />
      </div>
    )}
  </>
);

/** 运行诊断（T338 / M115）：收纳后台部件状态、专项记忆水位、运行中任务诊断与自托管登录会话 */
const DiagTab: React.FC<{ data: SettingsData }> = ({ data }) => (
  <div id="st-sec-diag" data-testid="settings-diag-tab">
    <div className="st-sec-hd" style={{ marginTop: 0 }}>
      <h3 className="st-h" style={{ margin: 0 }}>运行诊断</h3>
      <span className="st-save-hint ro">只读诊断</span>
    </div>
    <p className="st-note" style={{ marginTop: 4, marginBottom: 14 }}>
      集中展示后台部件健康、专项记忆水位、运行中任务卡住排查与浏览器登录会话，不再占用其他配置页首屏。
    </p>

    <section className="st-sec" id="st-sec-diag-worker">
      <div className="st-sec-hd">
        <h3 className="st-h">后台部件状态</h3>
        <span className={`wf-card-state short${!data.worker_health?.length ? ' on' : ''}`}>
          {data.worker_health?.length ? `${data.worker_health.length} 项异常退避` : '全部正常'}
        </span>
      </div>
      {data.worker_health?.length ? (
        <ul className="st-problems" role="status" aria-label="后台部件退避状态">
          {data.worker_health.map((w) => (
            <li key={w.name}>
              后台部件 {w.name} 连续出错 {w.consecutive_failures} 次（{w.last_error || '异常'}），当前退避 {w.backoff_seconds}s 自动重试中，详情见 bridge.log
            </li>
          ))}
        </ul>
      ) : (
        <div className="st-list">
          <div className="st-r st-tr">
            <i className="st-dot ok" aria-hidden="true" />
            <span className="st-usev">所有后台同步与守护部件运行正常，无退避重试记录。</span>
          </div>
        </div>
      )}
    </section>

    <section className="st-sec" id="st-sec-diag-memory">
      <ProjectMemoryHealthCard health={data.project_memory_health} showWhenOk />
    </section>

    <section className="st-sec" id="st-sec-diag-running">
      <RunningDiagCard ops={data.ops} />
    </section>

    {SELFHOST ? <Suspense fallback={null}><SessionsPanel /></Suspense> : null}
  </div>
);

const WsItem: React.FC<{ it: SettingsWorkspaceItem; page: SettingsWorkspacePage; ops: Ops; now: number }> = ({ it, page, ops, now }) => {
  const [edit, setEdit] = useState<boolean>(false);
  const [text, setText] = useState<string>(it.note ?? '');
  const [ask, setAsk] = useState<boolean>(false);
  const rid = `wsrm:${it.name}`;
  const id = `note:${it.name}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  const save = (): void => {
    setEdit(false);
    void ops.run(id, { what: 'note', workspace: it.name, note: text.trim() });
  };
  return (
    <div className="st-ws">
      <div className="st-wh">
        <b className="st-wn">{it.name}</b>
        {it.tags.map((t) => <Tag key={t.text} tone={t.tone} text={t.text} />)}
        <span className="st-when">{it.used ? ago(it.used, now) : '还没用过'}</span>
        {it.removable && !ask ? <button type="button" className="st-link danger" disabled={ops.st[rid]?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button> : null}
      </div>
      {ask ? (
        <Confirm
          text="只是不再登记，目录不删"
          ok="确认移除"
          busy={ops.st[rid]?.phase === 'saving'}
          onOk={() => { setAsk(false); void ops.run(rid, { what: 'workspace_remove', workspace: it.name }); }}
          onNo={() => setAsk(false)}
        />
      ) : null}
      <Receipt s={ops.st[rid]} />
      <div className="st-path" title={it.path}>{it.path}</div>
      {page.notes ? (
        edit ? (
          <div className="st-edit">
            <input
              className="st-in-t"
              value={text}
              maxLength={page.note_length}
              autoFocus
              placeholder="写一句它是干什么的"
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setText(e.target.value)}
              onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEdit(false); }}
            />
            <span className="st-cnt">{Array.from(text).length}/{page.note_length}</span>
            <button type="button" className="btn pri sm" onClick={save}>保存</button>
            <button type="button" className="btn sm st-quiet" onClick={() => { setText(it.note ?? ''); setEdit(false); }}>取消</button>
          </div>
        ) : (
          <div className="st-use">
            <span className={it.note ? "st-usev" : "st-faint"}>{it.note ? `用途：${it.note}` : '还没写用途'}</span>
            <button type="button" className="st-link" disabled={busy} onClick={() => { setText(it.note ?? ''); setEdit(true); }}>改用途</button>
          </div>
        )
      ) : null}
      <Receipt s={s} />
    </div>
  );
};

const WorkspaceAdd: React.FC<{ p: SettingsWorkspacePage; ops: Ops }> = ({ p, ops }) => {
  const [path, setPath] = useState<string>('');
  const s: Phase | undefined = ops.st['ws:add'];
  const busy: boolean = s?.phase === 'saving';
  const ps: Phase | undefined = ops.st['ws:prune'];
  const missing: number = p.missing ?? 0;
  const add = (): void => {
    if (!path.trim()) return;
    // 办成了才清空：没办成时路径还在框里，改一改再交（以前一提交就清空，失败要重打）
    void ops.run('ws:add', { what: 'workspace_add', path: path.trim() }, true).then((r: OpEnd) => {
      if (r === 'done') setPath('');
    });
  };
  return (
    <>
      <h3 className="st-h">添加工作区</h3>
      <div className="st-list">
        <div className="st-addr">
          <input className="st-in-t" value={path} maxLength={1000} disabled={busy} placeholder="绝对路径，或 设备别名:路径" aria-label="工作区路径"
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setPath(e.target.value)}
            onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') add(); }} />
          <button type="button" className="btn pri" disabled={busy || !path.trim()} onClick={add}>添加</button>
        </div>
        {missing > 0 ? (
          <div className="st-addr st-prune">
            <span className="st-why">有 {missing} 个目录确认不存在</span>
            <ConfirmButton className="btn" confirm={`确认移除 ${missing} 个`} disabled={ps?.phase === 'saving'} onConfirm={() => void ops.run('ws:prune', { what: 'workspace_prune' })}>移除不存在的（{missing}）</ConfirmButton>
          </div>
        ) : null}
      </div>
      <Receipt s={s} />
      <Receipt s={ps} />
    </>
  );
};

const WorkspaceTab: React.FC<{ p: SettingsWorkspacePage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const now: number = useTick(60000);
  return (
    <>
      <Top summary={p.summary} feishu={feishu} />
      <div className="st-list">
        {p.items.length ? p.items.map((it) => <WsItem key={it.name} it={it} page={p} ops={ops} now={now} />) : <div className="st-r st-tr"><span className="st-faint">还没有工作区</span></div>}
      </div>
      <WorkspaceAdd p={p} ops={ops} />
      <Note text={p.note} />
      <Note text="目录浏览请到飞书设置卡上用。" />
    </>
  );
};

const Switch: React.FC<{ on: boolean; busy: boolean; label: string; onClick: () => void }> = ({ on, busy, label, onClick }) => (
  <button type="button" role="switch" aria-checked={on} aria-label={label} className={`st-sw${on ? ' on' : ''}`} disabled={busy} onClick={onClick}><i /></button>
);

const RedactionTab: React.FC<{ p: SettingsRedactionPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const now: number = useTick(60000);
  return (
    <>
      <Top summary={p.summary} feishu={feishu} />
      {Array.isArray(p.terms) ? <TermsEditor p={p} ops={ops} /> : null}
      <h3 className="st-h">开着脱敏的话题</h3>
      <div className="st-list">
        {p.topics.length ? p.topics.map((t) => (
          <div key={t.number} className="st-r st-tr st-tp">
            <span className="st-no">T{t.number}</span>
            <span className="st-tt">{t.title}</span>
            <span className="st-when">{t.hits} 次{t.last ? ` · ${ago(t.last, now)}` : ''}</span>
          </div>
        )) : <div className="st-r st-tr"><span className="st-faint">现在没有话题开着脱敏</span></div>}
      </div>
      {p.records ? (
        <>
          <h3 className="st-h">记录</h3>
          <div className="st-list">
            {p.records.length ? p.records.map((r, i: number) => (
              <div key={`${r.time}-${i}`} className="st-r st-tr st-tp">
                <span className="st-when st-rt">{typeof r.time === 'number' ? ago(r.time, now) : String(r.time || '')}</span>
                <span className="st-no">{r.number ? `T${r.number}` : ''}</span>
                <span className="st-tt">{r.model}</span>
                <span className="st-when">请求 {r.requests} 次 · 替换 {r.replaced} 处</span>
              </div>
            )) : <div className="st-r st-tr"><span className="st-faint">还没有记录</span></div>}
          </div>
        </>
      ) : null}
      <h3 className="st-h">开关</h3>
      <div className="st-list">
        {p.switches.map((w) => {
          const s: Phase | undefined = ops.st[`redaction:${w.name}`];
          return (
            <div key={w.name} className="st-r st-sw-r">
              <div className="st-c">
                <div className="st-l2">{w.label}</div>
                <div className="st-hint2">{w.hint}</div>
                <Receipt s={s} />
              </div>
              {w.editable ? (
                <Switch on={w.on} busy={s?.phase === 'saving'} label={w.label} onClick={() => void ops.run(`redaction:${w.name}`, { what: 'redaction', name: w.name, on: !w.on })} />
              ) : (
                <span className="st-val">{w.on ? '开' : '关'}</span>
              )}
            </div>
          );
        })}
      </div>
    </>
  );
};

/* ---------- 脱敏词表（v14，T567）：列表看和点删，“批量编辑”切成一行一个词的文本框；两边改的是同一份草稿，一次保存 ---------- */
const CHIPS = 12;
const Chips: React.FC<{ words: string[]; cls: string }> = ({ words, cls }) => (
  <>
    {words.slice(0, CHIPS).map((w: string, i: number) => <span key={`${i}-${w}`} className={`st-chip ${cls}`}>{w}</span>)}
    {words.length > CHIPS ? <span className="st-faint"> 等 {words.length} 个</span> : null}
  </>
);

const LineRow: React.FC<{ l: TermLine; busy: boolean; onDrop: () => void }> = ({ l, busy, onDrop }) => (
  <div className={`st-term ${l.state}`}>
    <span className="st-tw">{l.text}</span>
    {l.state === 'add' ? <span className="st-tk add">新加</span> : null}
    {l.state === 'dup' ? <span className="st-tk">和第 {l.dupOf} 行重复，保存时合并</span> : null}
    {l.state === 'bad' ? <span className="st-tk bad">{l.why}</span> : null}
    <button type="button" className="st-x" aria-label="删掉这个词" disabled={busy} onClick={onDrop}>✕</button>
  </div>
);

const TermsEditor: React.FC<{ p: SettingsRedactionPage; ops: Ops }> = ({ p, ops }) => {
  const base: string = p.terms.join('\n');
  const [draft, setDraft] = useState<string | null>(null);
  const [mode, setMode] = useState<'list' | 'text'>('list');
  const [adding, setAdding] = useState<string>('');
  const [find, setFind] = useState<string>('');
  const s: Phase | undefined = ops.st['redaction:terms'];
  const busy: boolean = s?.phase === 'saving';
  const text: string = draft ?? base;
  const plan: TermPlan = planTerms(text, p.terms, p.ignore_case, p.max_terms, p.max_length);
  // 保存成功后清空草稿（兼容词表变更与「没有变化」两种 done 路径，避免底栏残留并遮蔽远端更新）
  useEffect(() => {
    if (s?.phase === 'done') setDraft(null);
  }, [base, s?.phase]);
  const edit = (t: string): void => setDraft(t === base ? null : t);
  const save = (): void => {
    void ops.run('redaction:terms', { what: 'terms', add: plan.add, remove: plan.remove }).then((res: OpEnd) => {
      if (res === 'done') setDraft(null);
    });
  };
  const q: string = find.trim().toLowerCase();
  const shown: TermLine[] = q ? plan.lines.filter((l: TermLine) => l.text.toLowerCase().includes(q)) : plan.lines;
  const problems: TermLine[] = plan.lines.filter((l: TermLine) => l.state === 'bad');
  return (
    <>
      <div className="st-hrow">
        <h3 className="st-h">词表</h3>
        <div className="st-opts st-mode" role="radiogroup" aria-label="编辑方式">
          <button type="button" role="radio" aria-checked={mode === 'list'} className={`st-opt${mode === 'list' ? ' on' : ''}`} onClick={() => setMode('list')}>列表</button>
          <button type="button" role="radio" aria-checked={mode === 'text'} className={`st-opt${mode === 'text' ? ' on' : ''}`} onClick={() => setMode('text')}>批量编辑</button>
        </div>
      </div>
      <p className="st-note st-lead">一行一个词，词里可以有空格；{p.ignore_case ? '不区分大小写开着，Foo 和 foo 算一个词' : '区分大小写'}。替身词自动生成。</p>
      <div className="st-list">
        {mode === 'list' ? (
          <>
            <div className="st-addr">
              <textarea className="st-ta st-ta-add" rows={1} value={adding} disabled={busy} placeholder="加词：一行一个，可以粘贴多行" aria-label="加词"
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setAdding(e.target.value)} />
              <button type="button" className="btn" disabled={busy || !adding.trim()} onClick={() => { edit(appendLines(text, adding)); setAdding(''); }}>加入</button>
            </div>
            {plan.lines.length > 8 ? (
              <div className="st-addr st-find">
                <input className="st-in-t" value={find} placeholder="找词" aria-label="找词" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setFind(e.target.value)} />
              </div>
            ) : null}
            {shown.map((l: TermLine) => <LineRow key={`${l.line}-${l.text}`} l={l} busy={busy} onDrop={() => edit(dropLine(text, l.line))} />)}
            {!plan.lines.length ? <div className="st-term"><span className="st-faint">词表是空的，上面加第一个词</span></div> : null}
            {q && !shown.length ? <div className="st-term"><span className="st-faint">没有找到</span></div> : null}
            {plan.remove.map((t: string) => (
              <div key={`gone-${t}`} className="st-term gone">
                <span className="st-tw">{t}</span>
                <span className="st-tk bad">要删</span>
                <button type="button" className="st-link" disabled={busy} onClick={() => edit(appendLines(text, t))}>撤回</button>
              </div>
            ))}
          </>
        ) : (
          <div className="st-tbox">
            <textarea className="st-ta" value={text} disabled={busy} spellCheck={false} aria-label="词表，一行一个词"
              rows={Math.min(Math.max(text.split('\n').length + 1, 8), 22)}
              onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => edit(e.target.value)} />
            {problems.length ? (
              <div className="st-probs">{problems.slice(0, 8).map((l: TermLine) => <div key={l.line}>第 {l.line} 行：{l.why}</div>)}
                {problems.length > 8 ? <div>还有 {problems.length - 8} 行</div> : null}</div>
            ) : null}
          </div>
        )}
        {plan.changed || plan.dups || plan.bad ? (
          <div className="st-diff">
            <b>这次：</b>
            {plan.add.length ? <><span className="st-plus">加 {plan.add.length} 个</span><Chips words={plan.add} cls="add" /></> : null}
            {plan.add.length && plan.remove.length ? <span className="st-sep">｜</span> : null}
            {plan.remove.length ? <><span className="st-minus">删 {plan.remove.length} 个</span><Chips words={plan.remove} cls="del" /></> : null}
            {!plan.changed ? <span className="st-faint">词表没有变化</span> : null}
            {plan.dups ? <><span className="st-sep">｜</span><span className="st-faint">合并重复 {plan.dups} 行</span></> : null}
          </div>
        ) : null}
        {plan.changed || draft !== null ? (
          <div className="st-bar">
            <span className={`st-why${plan.bad || plan.over ? ' bad' : ''}`}>
              {plan.bad ? `有 ${plan.bad} 行要先改好才能保存` : plan.over ? `最多 ${p.max_terms} 个词，现在 ${plan.total} 个` : `保存后 ${plan.total} 个词，下一轮起生效`}
            </span>
            <button type="button" className="btn st-quiet" disabled={busy} onClick={() => { setDraft(null); setAdding(''); }}>还原</button>
            <button type="button" className="btn pri" disabled={busy || !plan.canSave} onClick={save}>{busy ? '保存中…' : '保存'}</button>
          </div>
        ) : null}
      </div>
      <Receipt s={s} />
    </>
  );
};

const GroupRow: React.FC<{ g: SettingsGroupItem; ops: Ops }> = ({ g, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const s: Phase | undefined = ops.st[`group:${g.key}`];
  const busy: boolean = s?.phase === 'saving';
  const send = (on: boolean): void => {
    setAsk(false);
    void ops.run(`group:${g.key}`, { what: 'group', group: g.key, on });
  };
  const fid = `free:${g.key}`;
  const fs: Phase | undefined = ops.st[fid];
  const choices = g.free_choices ?? [];
  // 仅在保存进行中展示乐观态；失败/超时或保存完成后回到快照值（避免 8 秒后 fade 把 phase 改回 done 导致回跳失败项）
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => setWant(null), [g.free_mode]);
  const mode: string | null = want !== null && fs?.phase === 'saving' ? want : (g.free_mode ?? null);
  return (
    <div className="st-ws st-gr">
      <div className="st-wh">
        <b className="st-wn">{g.name}</b>
        {g.space ? <span className="st-tag">{g.space}</span> : null}
        {g.state ? <Tag tone={g.state.tone} text={g.state.text} /> : null}
        <span className="st-when">{g.free}</span>
        {g.switch === 'off' && !ask ? <button type="button" className="st-link danger" disabled={busy} onClick={() => setAsk(true)}>停用</button> : null}
        {g.switch === 'on' ? <button type="button" className="btn sm" disabled={busy} onClick={() => send(true)}>启用</button> : null}
      </div>
      {ask ? (
        <div className="st-edit">
          <span className="st-usev">停用后只处理你的消息</span>
          <button type="button" className="btn sm danger" onClick={() => send(false)}>确认停用</button>
          <button type="button" className="btn sm st-quiet" onClick={() => setAsk(false)}>取消</button>
        </div>
      ) : null}
      <Receipt s={s} />
      {choices.length ? (
        <div className="st-use st-free">
          <span className="st-faint">免@</span>
          <div className="st-opts" role="radiogroup" aria-label="免@">
            {choices.map((o) => (
              <button key={o.value} title={o.text} type="button" role="radio" aria-checked={mode === o.value || (o.value === '' && mode === null)} disabled={fs?.phase === 'saving'}
                className={`st-opt sm${mode === o.value || (o.value === '' && mode === null) ? ' on' : ''}`}
                onClick={() => {
                  if (mode === o.value || (o.value === '' && mode === null)) return;
                  setWant(o.value);
                  void ops.run(fid, { what: 'free', group: g.key, mode: o.value });
                }}>{o.text}</button>
            ))}
          </div>
          {mode === 'some' || mode === 'all' ? <span className="st-faint">现在：{g.free}</span> : null}
        </div>
      ) : null}
      <Receipt s={fs} />
    </div>
  );
};

const GroupsTab: React.FC<{ p: SettingsGroupsPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => (
  <>
    <Top summary={p.summary} feishu={feishu} />
    <div className="st-list">
      {p.items.length ? p.items.map((g) => <GroupRow key={g.key} g={g} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">还没有群</span></div>}
    </div>
    <Note text="免@ 里“你和选中的人”“群里所有人”请到飞书设置卡上改。" />
  </>
);

const DOT: Record<string, string> = { ok: 'ok', tight: 'tight', down: 'down', never: 'never' };
const NODE_NAME = /^[a-z][a-z0-9-]{0,23}$/u;

const NodeRow: React.FC<{ n: SettingsNodesPage['items'][number]; ops: Ops }> = ({ n, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const id = `node:${n.alias}`;
  const s: Phase | undefined = ops.st[id];
  const offline: boolean = n.dot === 'down' || n.dot === 'never';
  return (
    <div className="st-ws">
      <div className="st-wh">
        <i className={`st-dot ${DOT[n.dot ?? 'never'] ?? 'never'}`} aria-hidden="true" />
        <b className="st-wn">{n.title}</b>
        <span className={`st-nl ${offline ? 'st-faint' : 'st-usev'}`}>{n.line}</span>
        {!n.local && !ask ? <button type="button" className="st-link danger st-end" disabled={s?.phase === 'saving'} onClick={() => setAsk(true)}>移除</button> : null}
      </div>
      {n.grey ? <div className="st-path">{n.grey}</div> : null}
      {ask ? (
        <Confirm text={`移除设备 ${n.title}？`} ok="确认移除" busy={s?.phase === 'saving'} onOk={() => { setAsk(false); void ops.run(id, { what: 'node_remove', alias: n.alias }); }} onNo={() => setAsk(false)} />
      ) : null}
      <Receipt s={s} />
    </div>
  );
};

const NodeAdd: React.FC<{ can: boolean; ops: Ops }> = ({ can, ops }) => {
  const [name, setName] = useState<string>('');
  const [title, setTitle] = useState<string>('');
  const [ssh, setSsh] = useState<string>('');
  const s: Phase | undefined = ops.st['node:add'];
  const busy: boolean = s?.phase === 'saving';
  const nameOk: boolean = NODE_NAME.test(name);
  const ok: boolean = can && nameOk && !!ssh.trim() && !busy;
  const send = (): void => {
    if (!ok) return;
    void ops.run('node:add', { what: 'node_add', name, title: title.trim(), ssh: ssh.trim() }, true).then((r: OpEnd) => {
      if (r !== 'done') return;
      setName('');
      setTitle('');
      setSsh('');
    });
  };
  return (
    <>
      <h3 className="st-h">添加设备</h3>
      <div className="st-list">
        <div className="st-form">
          <label className="st-fl">名字<input className="st-in-t" value={name} maxLength={24} disabled={!can || busy} placeholder="小写字母开头，如 buildbox" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setName(e.target.value.trim())} /></label>
          <label className="st-fl">显示名<input className="st-in-t" value={title} maxLength={40} disabled={!can || busy} placeholder="可不填" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTitle(e.target.value)} /></label>
          <label className="st-fl">ssh 地址<input className="st-in-t" value={ssh} maxLength={200} disabled={!can || busy} placeholder="user@host -p 22" onChange={(e: React.ChangeEvent<HTMLInputElement>) => setSsh(e.target.value)} onKeyDown={(e: React.KeyboardEvent) => { if (e.key === 'Enter') send(); }} /></label>
          <div className="st-bar st-bar-in">
            <span className={`st-why${name && !nameOk ? ' bad' : ''}`}>
              {!can ? 'Hub 还没开始监听' : name && !nameOk ? '名字只用小写字母、数字和 -，小写字母开头，最多 24 个' : '名字只用小写字母、数字和 -，最多 24 个'}
            </span>
            <button type="button" className="btn pri" disabled={!ok} onClick={send}>添加</button>
          </div>
        </div>
      </div>
      <Receipt s={s} />
      <Note text="网页上只能经 ssh 添加；不填 ssh 的方式请到飞书设置卡上拿命令。" />
    </>
  );
};

const NodesTab: React.FC<{ p: SettingsNodesPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const rs: Phase | undefined = ops.st['node:refresh'];
  return (
    <>
      <Top
        summary={p.summary}
        feishu={feishu}
        extra={<button type="button" className="btn" disabled={rs?.phase === 'saving'} onClick={() => void ops.run('node:refresh', { what: 'refresh' })}>刷新</button>}
      />
      <Receipt s={rs} />
      <div className="st-list">
        {p.items.length ? p.items.map((n) => <NodeRow key={n.alias} n={n} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">还没有设备</span></div>}
        {(p.joins ?? []).filter((j) => j.state !== 'done').map((j) => (
          <div key={`join-${j.alias}`} className="st-ws">
            <div className="st-wh">
              <i className={`st-dot ${j.state === 'joining' ? 'busy' : 'down'}`} aria-hidden="true" />
              <b className="st-wn">{j.alias}</b>
              <span className={`st-nl ${j.state === 'failed' ? 'st-fail' : 'st-usev'}`}>{j.state === 'joining' ? '安装中…' : `没装上：${j.message}`}</span>
            </div>
          </div>
        ))}
      </div>
      <NodeAdd can={p.can_add !== false} ops={ops} />
    </>
  );
};

/* ---------- 代答（v15）：开关、登录状态、问题、模型几行、白名单 ---------- */
const ContactRow: React.FC<{ c: SettingsProxyContact; ops: Ops }> = ({ c, ops }) => {
  const [ask, setAsk] = useState<boolean>(false);
  const id = `contact:${c.key}`;
  const s: Phase | undefined = ops.st[id];
  const busy: boolean = s?.phase === 'saving';
  return (
    <div className="st-ws">
      <div className="st-wh">
        <b className="st-wn">{c.name}</b>
        <span className="st-tag">{c.kind}</span>
        {c.from ? <span className="st-faint">来自 {c.from}</span> : null}
        {c.paused ? <Tag tone="neutral" text="已暂停" /> : null}
        {!ask ? (
          <span className="st-end st-acts2">
            <button type="button" className="st-link" disabled={busy} onClick={() => void ops.run(id, { what: 'proxy', op: c.paused ? 'resume' : 'pause', contact: c.key })}>{c.paused ? '恢复' : '暂停'}</button>
            <button type="button" className="st-link danger" disabled={busy} onClick={() => setAsk(true)}>移除</button>
          </span>
        ) : null}
      </div>
      {ask ? <Confirm text={`把 ${c.name} 从白名单里移除？`} ok="确认移除" busy={busy} onOk={() => { setAsk(false); void ops.run(id, { what: 'proxy', op: 'remove', contact: c.key }); }} onNo={() => setAsk(false)} /> : null}
      <Receipt s={s} />
    </div>
  );
};

const ProxyTab: React.FC<{ p: SettingsProxyPage; ops: Ops; feishu: string }> = ({ p, ops, feishu }) => {
  const s: Phase | undefined = ops.st['proxy:toggle'];
  const probs: string[] = p.problems ?? [];
  return (
    <>
      <Top
        summary={p.summary}
        feishu={feishu}
        extra={
          p.enabled ? (
            <ConfirmButton className="btn" confirm="确认关闭" disabled={s?.phase === 'saving'} onConfirm={() => void ops.run('proxy:toggle', { what: 'proxy', op: 'disable' })} title="关掉以后不再替你回复，要再点一下">
              关闭代答
            </ConfirmButton>
          ) : (
            <button type="button" className="btn pri" disabled={s?.phase === 'saving'} onClick={() => void ops.run('proxy:toggle', { what: 'proxy', op: 'enable' })}>
              开启代答
            </button>
          )
        }
      />
      <Receipt s={s} />
      <div className="st-login">
        <i className={`st-dot ${p.login_ok ? 'ok' : 'tight'}`} aria-hidden="true" />
        <span className={p.login_ok ? 'st-usev' : 'st-warn'}>{p.login_ok ? '网页登录正常' : '网页登录需要在飞书代答卡上处理'}</span>
        {p.login_ok ? null : <FeishuBtn feishu={feishu} link />}
      </div>
      {probs.length ? <ul className="st-problems">{probs.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul> : null}
      <Rows rows={p.rows} ops={ops} feishu={feishu} mk={(row: SettingsRow, option: string) => ({ what: 'proxy', op: 'row', kind: row.kind, option })} />
      <h3 className="st-h">白名单</h3>
      <div className="st-list">
        {p.contacts.length ? p.contacts.map((c) => <ContactRow key={c.key} c={c} ops={ops} />) : <div className="st-r st-tr"><span className="st-faint">白名单是空的</span></div>}
      </div>
      <Note text="按名字查找添加联系人、扫码登录请到飞书代答卡上做。" />
    </>
  );
};

/** 自托管构建才有的“已登录的浏览器”（妙搭上不渲染，也不会加载这一块） */
const SessionsPanel = lazy(() => import('@client/src/selfhost/SessionsPanel'));

const Appearance: React.FC = () => {
  const ui = useUi();
  return (
    <section id="st-sec-appearance">
      <div className="st-sec-hd" style={{ marginTop: 0 }}>
        <h3 className="st-h" style={{ margin: 0 }}>外观与配色</h3>
        <span className="st-save-hint live">本地浏览器即时生效</span>
      </div>
      <div className="st-list" style={{ marginTop: 10 }}>
        <div className="st-pal-grid" role="radiogroup" aria-label="主题配色">
          {PALETTES.map((p) => {
            const on: boolean = ui.palette === p.key;
            return (
              <button
                key={p.key}
                type="button"
                role="radio"
                aria-checked={on}
                className={`st-pal-card${on ? ' on' : ''}`}
                onClick={() => setPalette(p.key)}
              >
                <div className="st-pal-preview" style={{ background: p.swatches.bg }}>
                  <span className="st-pal-side" style={{ background: p.swatches.side }}>
                    <i style={{ background: p.swatches.accent, width: '68%' }} />
                    <i style={{ background: p.light ? '#94a3b8' : '#64748b', width: '85%' }} />
                    <i style={{ background: p.light ? '#cbd5e1' : '#475569', width: '55%' }} />
                  </span>
                  <span className="st-pal-canvas" style={{ background: p.swatches.bg }}>
                    <span className="st-pal-mini-card" style={{ background: p.swatches.card }} />
                    <span className="st-pal-dot" style={{ background: p.swatches.accent }} />
                  </span>
                </div>
                <div className="st-pal-meta">
                  <span className="st-pal-name">{p.name}</span>
                  <span className="st-faint" style={{ fontSize: 11 }}>{p.light ? '浅色' : '深色'}</span>
                </div>
                <div className="st-pal-desc">{p.desc}</div>
              </button>
            );
          })}
        </div>
        <div className="st-r st-sw-r st-cell" style={{ borderTop: '1px solid var(--line)' }}>
          <div className="st-l" style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
            <span>T 号风格</span>
            <TopicBadge number={59} />
            <TopicBadge number={35} />
          </div>
          <div className="st-opts" role="radiogroup" aria-label="T 号风格">
            {BADGE_STYLES.map((b) => (
              <button
                key={b.key}
                type="button"
                role="radio"
                title={b.desc}
                aria-checked={ui.badgeStyle === b.key}
                className={`st-opt${ui.badgeStyle === b.key ? ' on' : ''}`}
                onClick={() => setBadgeStyle(b.key)}
              >
                {b.name}
              </button>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
};

/** 群聊 · 设备 · 代答合并页（T338 / M115）：三项收归同一页按分节展示，支持页内锚点跳转与旧路由兼容 */
const ChannelsTab: React.FC<{ data: SettingsData; ops: Ops; feishu: string }> = ({ data, ops, feishu }) => {
  const hasGroups = data.groups !== undefined;
  const hasNodes = data.nodes !== undefined;
  const hasProxy = data.proxy !== undefined;
  const sections: { id: string; label: string }[] = [];
  if (hasGroups) sections.push({ id: 'st-sec-groups', label: '群聊' });
  if (hasNodes) sections.push({ id: 'st-sec-nodes', label: '设备' });
  if (hasProxy) sections.push({ id: 'st-sec-proxy', label: '代答' });

  const scrollTo = (id: string): void => {
    const el = document.getElementById(id);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      el.classList.add('st-jump-flash');
      window.setTimeout(() => el.classList.remove('st-jump-flash'), 1200);
    }
  };

  if (!sections.length) {
    return <ErrorPage error="当前部署尚未推送群聊、设备或代答配置" feishu={feishu} />;
  }

  return (
    <div data-testid="settings-channels-tab">
      <div className="st-top">
        <div className="st-sum">统一管理飞书群权限与免@、远端 SSH 设备以及飞书代答白名单</div>
        {sections.length > 1 ? (
          <div className="st-jump-strip" role="navigation" aria-label="页内分节跳转">
            {sections.map((sec) => (
              <button
                key={sec.id}
                type="button"
                className="st-jump-btn"
                onClick={() => scrollTo(sec.id)}
              >
                {sec.label}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {hasGroups ? (
        <section className="st-sec st-chan-sec" id="st-sec-groups" data-testid="settings-section-groups">
          <div className="st-sec-hd">
            <h3 className="st-h">群聊</h3>
            <span className="st-save-hint live">选完即时生效</span>
          </div>
          {isErr(data.groups) ? (
            <ErrorPage error={data.groups.error} feishu={feishu} />
          ) : (
            <GroupsTab p={data.groups as SettingsGroupsPage} ops={ops} feishu={feishu} />
          )}
        </section>
      ) : null}

      {hasNodes ? (
        <section className="st-sec st-chan-sec" id="st-sec-nodes" data-testid="settings-section-nodes">
          <div className="st-sec-hd">
            <h3 className="st-h">设备</h3>
            <span className="st-save-hint">本机与远端 SSH 节点</span>
          </div>
          {isErr(data.nodes) ? (
            <ErrorPage error={data.nodes.error} feishu={feishu} />
          ) : (
            <NodesTab p={data.nodes as SettingsNodesPage} ops={ops} feishu={feishu} />
          )}
        </section>
      ) : null}

      {hasProxy ? (
        <section className="st-sec st-chan-sec" id="st-sec-proxy" data-testid="settings-section-proxy">
          <div className="st-sec-hd">
            <h3 className="st-h">代答</h3>
            <span className="st-save-hint">飞书自动代答与白名单</span>
          </div>
          {isErr(data.proxy) ? (
            <ErrorPage error={data.proxy.error} feishu={feishu} />
          ) : (
            <ProxyTab p={data.proxy as SettingsProxyPage} ops={ops} feishu={feishu} />
          )}
        </section>
      ) : null}
    </div>
  );
};

const Body: React.FC<{ data: SettingsData; tab: string; ops: Ops }> = ({ data, tab, ops }) => {
  const f: string = data.feishu;
  if (tab === 'diag') return <DiagTab data={data} />;
  if (tab === 'channels') return <ChannelsTab data={data} ops={ops} feishu={f} />;
  if (tab === 'council') {
    const cfg = data.config && !isErr(data.config) ? (data.config as SettingsConfigPage) : null;
    return <CouncilTab cfg={cfg} ops={ops} feishu={f} launchModels={data.launch?.models ?? []} autoFallback={data.auto_fallback} />;
  }
  if (tab === 'notifications') {
    const cfg = data.config && !isErr(data.config) ? (data.config as SettingsConfigPage) : null;
    return <NotificationsTab cfg={cfg} ops={ops} feishu={f} />;
  }
  const page = (data as unknown as Record<string, unknown>)[tab];
  if (isErr(page)) return <ErrorPage error={page.error} feishu={f} />;
  if (!page) return <ErrorPage error="这一页 Covey 还没推过来" feishu={f} />;
  switch (tab) {
    case 'config': return <ConfigTab p={page as SettingsConfigPage} ops={ops} feishu={f} />;
    case 'workspace': return <WorkspaceTab p={page as SettingsWorkspacePage} ops={ops} feishu={f} />;
    case 'redaction': return <RedactionTab p={page as SettingsRedactionPage} ops={ops} feishu={f} />;
    default: return <ErrorPage error="这一页网页还不会画" feishu={f} />;
  }
};

const SettingsPage: React.FC = () => {
  const { tab } = useParams<{ tab: string }>();
  const nav = useNavigate();
  const desktop: boolean = useIsDesktop();
  const q = useSettings(true);
  const ops: Ops = useOps();
  const snap = q.data ?? null;
  const canonical = canonicalSettingsTab(tab);
  const activeTab: string | undefined = tab ? canonical.tab : undefined;
  const [query, setQuery] = useState<string>('');
  const [pendingAnchor, setPendingAnchor] = useState<{ tab: string; sectionId: string } | null>(() =>
    canonical.sectionId ? { tab: canonical.tab, sectionId: canonical.sectionId } : null
  );

  const tabs = useMemo(() => resolveSettingsTabs(snap?.data), [snap?.data]);
  const groups = useMemo(() => buildSettingsNavGroups(tabs), [tabs]);
  const searchIndex = useMemo(() => buildSettingsSearchIndex(snap?.data, groups), [snap?.data, groups]);
  const hits = useMemo(() => searchSettings(searchIndex, query), [searchIndex, query]);
  const diagCount: number = useMemo(() => diagAlertCount(snap?.data), [snap?.data]);

  const jumpTo = useCallback((nextTab: string, sectionId?: string): void => {
    setQuery('');
    const target = canonicalSettingsTab(nextTab);
    const resolvedSection = sectionId ?? target.sectionId;
    setPendingAnchor(resolvedSection ? { tab: target.tab, sectionId: resolvedSection } : null);
    void nav(`/settings/${target.tab}`);
  }, [nav]);

  useEffect(() => {
    if (tab && canonical.sectionId && canonical.tab !== tab) {
      setPendingAnchor({ tab: canonical.tab, sectionId: canonical.sectionId });
      void nav(`/settings/${canonical.tab}`, { replace: true });
    }
  }, [tab, canonical.tab, canonical.sectionId, nav]);

  useEffect(() => {
    if (!pendingAnchor) return undefined;
    if (activeTab && activeTab !== pendingAnchor.tab) {
      setPendingAnchor(null);
      return undefined;
    }
    const needsSnap = pendingAnchor.tab !== 'appearance';
    if (needsSnap && !snap) return undefined;

    let cancelled = false;
    let rafId = 0;
    let attempts = 0;
    const MAX_ATTEMPTS = 8;

    const tryScroll = (): void => {
      if (cancelled) return;
      const el = document.getElementById(pendingAnchor.sectionId);
      if (el) {
        el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        el.classList.add('st-jump-flash');
        window.setTimeout(() => el.classList.remove('st-jump-flash'), 1200);
        setPendingAnchor(null);
        return;
      }
      attempts += 1;
      if (attempts < MAX_ATTEMPTS) {
        rafId = window.requestAnimationFrame(tryScroll);
      } else {
        setPendingAnchor(null);
      }
    };

    rafId = window.requestAnimationFrame(tryScroll);
    return () => {
      cancelled = true;
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [pendingAnchor, activeTab, snap]);

  if (desktop && snap && (!activeTab || !tabs.some((t) => t.key === activeTab))) {
    return <Navigate to={`/settings/${tabs[0].key}`} replace />;
  }
  if (!desktop && activeTab && snap && !tabs.some((t) => t.key === activeTab)) {
    return <Navigate to="/settings" replace />;
  }

  const tabBody = activeTab === 'appearance' ? (
    <Appearance />
  ) : snap ? (
    <Body data={snap.data} tab={activeTab ?? ''} ops={ops} />
  ) : q.isError ? (
    <div className="st-empty">
      <p role="alert">设置没读到：{errorText(q.error)}</p>
      <button type="button" className="btn" onClick={() => void q.refetch()}>重试</button>
    </div>
  ) : q.data === undefined ? (
    <p className="st-faint">读取中…</p>
  ) : (
    <div className="st-empty">
      <p>Covey 还没推送设置（需要部署新版 Covey）</p>
      <FeishuBtn feishu="" />
    </div>
  );

  // 手机端：/settings 展示 4 组 8 页设置首页，/settings/:tab 展示二级详情页带返回（运行诊断已收归独立子页）
  if (!desktop) {
    if (!activeTab) {
      return (
        <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
          <Head title="设置" />
          <div className="st-wrap">
            <div className="st-in">
              <SettingsHome
                groups={groups}
                data={snap?.data}
                query={query}
                hits={hits}
                onQueryChange={setQuery}
                onSelectTab={jumpTo}
              />
            </div>
          </div>
        </div>
      );
    }
    const currentTab = tabs.find((t) => t.key === activeTab);
    const groupLabel = findNavGroupLabel(groups, activeTab);
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title={currentTab?.label ?? '设置'} sub={groupLabel} back="/settings" />
        <div className="st-wrap">
          <div className="st-in">
            {tabBody}
          </div>
        </div>
      </div>
    );
  }

  const hasQuery: boolean = query.trim().length > 0;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="设置" />
      <div className="st-wrap">
        <div className="st-shell" data-testid="settings-desktop-shell">
          <aside className="st-aside" aria-label="设置分组导航" data-testid="settings-nav">
            <div className="st-search-box">
              <Search className="st-search-ico" aria-hidden="true" />
              <input
                type="search"
                className="st-search-inp"
                value={query}
                placeholder="搜索设置、模型、诊断…"
                aria-label="搜索设置项"
                data-testid="settings-search-input"
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
              />
              {hasQuery ? (
                <button
                  type="button"
                  className="st-search-clr"
                  aria-label="清空搜索"
                  onClick={() => setQuery('')}
                >
                  <X size={13} />
                </button>
              ) : null}
            </div>
            {hasQuery ? (
              <div className="st-sr-list compact" role="list" data-testid="settings-search-results">
                {hits.length ? hits.map((h) => (
                  <button
                    key={h.id}
                    type="button"
                    className="st-sr-item"
                    data-testid={`settings-hit-${h.tab}`}
                    onClick={() => jumpTo(h.tab, h.sectionId)}
                  >
                    <div className="st-sr-main">
                      <div className="st-sr-title">{h.title}</div>
                      <div className="st-sr-sub">{h.groupLabel} · {h.tabLabel}</div>
                    </div>
                  </button>
                )) : (
                  <div className="st-sr-empty">没有匹配项</div>
                )}
              </div>
            ) : (
              <nav className="st-nav" aria-label="设置分页">
                {groups.map((g) => (
                  <div key={g.key} className="st-nav-group" data-testid={`settings-group-${g.key}`}>
                    <div className="st-nav-gh">{g.label}</div>
                    {g.items.map((it) => (
                      <NavLink
                        key={it.key}
                        to={`/settings/${it.key}`}
                        className={({ isActive }) => `st-nav-item${isActive ? ' on' : ''}`}
                        data-testid={`settings-nav-${it.key}`}
                      >
                        <span className="st-nav-label">{it.label}</span>
                        {it.key === 'diag' && diagCount > 0 ? (
                          <span className="st-nav-num short" aria-label={`${diagCount} 项待关注`}>{diagCount}</span>
                        ) : null}
                      </NavLink>
                    ))}
                  </div>
                ))}
              </nav>
            )}
          </aside>
          <div className="st-main">
            {tabBody}
          </div>
        </div>
      </div>
    </div>
  );
};
export default SettingsPage;
