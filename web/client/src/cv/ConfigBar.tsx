import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { LaunchData, LaunchModel, SnapshotTopic, SwitchPayload } from '@shared/api.interface';
import { newOpId, SNAPSHOT_KEY, turnsKey, useSettings } from '@client/src/hooks/use-workbench';
import { LaunchPanel, type PanelBox } from './LaunchPanel';
import { HealthDot } from './CustomSelect';
import { engineText } from './lib';
import { opWords } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import { onOpenSwitch } from './switchOpen';
import { changedFields, fromConfig, leadData, switchBlock, type SwitchSel } from './switchConfig';
import './launch.css';
import './composer.css';

const FIELD_WORD: Record<string, string> = {
  model: '模型', effort: '思考预算', work_mode: '工作模式', workspace: '工作区', run_mode: '运行方式', redaction: '脱敏',
};
type Phase = 'idle' | 'sending' | 'failed';

/** 负责人改了配置以后怎样（Covey 只改脱敏时会话不变，别的都开新会话、重读专项的状态） */
const leadNext = (changed: string[]): string =>
  changed.every((k: string) => k === 'redaction') ? '从负责人下一轮起生效，会话不变' : '从负责人下一轮起按新配置做（开新会话，重新读一遍专项的状态）';

/**
 * 话题页输入框下沿的配置栏（截图红框那行，T616）：“工作区 covey · Claude Code · Opus”。
 * 话题带 config（Covey v20）且设置里有开新话题的目录（launch）时，点开是和启动卡同样各行的面板，初值是话题现在的配置，
 * 「确认更换」发 switch，同飞书 🔁 换配置的确认；旧数据没有 config 时只是一行字。
 * 专项负责人（kind=lead，Covey v36 起带 config）也用它，同飞书专项卡上的「换配置」：只列能当负责人的模型（bridge_tools），
 * 不画工作区、运行方式（payload 照带现在的值），从负责人下一轮起生效。管家不用它（管家的配置在设置的「配置」里）。
 */
export const ConfigBar: React.FC<{
  topic: SnapshotTopic | undefined;
  workspace: string;
  busy: boolean;
  onStop?: () => void;
  stopping?: boolean;
}> = ({ topic, workspace, busy, onStop, stopping = false }) => {
  const { data: settings } = useSettings();
  const all: LaunchData | undefined = settings?.data?.launch;
  const lead: boolean = topic?.kind === 'lead';
  const config = topic?.kind === 'topic' || lead ? topic?.config : undefined;
  // 面板的目录：负责人只列能当负责人的模型（Harness、供应商、模型几行和联动都从它出）；普通话题原样
  const data: LaunchData | undefined = useMemo(() => (all && lead ? leadData(all) : all), [all, lead]);
  const qc = useQueryClient();
  const [open, setOpen] = useState<boolean>(false);
  const [sel, setSel] = useState<SwitchSel | null>(null);
  const [phase, setPhase] = useState<Phase>('idle');
  const [message, setMessage] = useState<string>('');
  const [optimistic, setOptimistic] = useState<{ key: string; model: string; workspace: string } | null>(null);
  const alive = useRef<boolean>(true);
  const wrap = useRef<HTMLSpanElement | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // 服务器快照已同步到新配置（或切换了话题）后，清掉乐观展示
  useEffect(() => {
    if (!optimistic) return;
    if (!topic || topic.key !== optimistic.key || (config?.model === optimistic.model && (config?.workspace ?? workspace) === optimistic.workspace)) {
      setOptimistic(null);
    }
  }, [optimistic, topic, config?.model, config?.workspace, workspace]);
  // 初值按整个目录补（负责人现在的模型不在负责人能用的里面时也认得出它，下面说清为什么不能确认）
  const base: SwitchSel | null = useMemo(() => (all && config ? fromConfig(all, config) : null), [all, config]);
  // 没成功的一轮上的「换个模型」（v33 how=switch）直接展开这里，不再让你去飞书点「换配置」；
  // 从看板点过来的带 ?switch=1，面板能用了就展开一次
  const live: boolean = !!base && !!topic;
  const loc = useLocation();
  const asked: boolean = new URLSearchParams(loc.search).get('switch') === '1';
  const [opened, setOpened] = useState<string>('');
  const show = (): void => {
    setSel(null);
    setPhase('idle');
    setMessage('');
    setOpen(true);
    window.requestAnimationFrame(() => wrap.current?.scrollIntoView({ block: 'nearest' }));
  };
  useEffect(() => {
    if (!live || !topic) return undefined;
    return onOpenSwitch(topic.key, show);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, topic?.key]);
  useEffect(() => {
    if (live && asked && topic && opened !== `${loc.key}:${topic.key}`) {
      setOpened(`${loc.key}:${topic.key}`);
      show();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, asked, topic?.key, loc.key]);
  // 点面板外面、按 Esc 收起（发送中不收，免得回执没人看）
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: MouseEvent): void => {
      const target = e.target as Element | null;
      if (target?.closest?.('[data-cv-picker-pop]')) return;
      if (phase !== 'sending' && wrap.current && !wrap.current.contains(target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && phase !== 'sending') setOpen(false);
    };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open, phase]);

  const effectiveModelKey: string | undefined = optimistic && topic?.key === optimistic.key ? optimistic.model : config?.model;
  const effectiveWorkspace: string = (optimistic && topic?.key === optimistic.key ? optimistic.workspace : undefined) ?? config?.workspace ?? workspace;
  const model: LaunchModel | undefined = all && effectiveModelKey ? all.models.find((m: LaunchModel) => m.key === effectiveModelKey) : undefined;
  const label: string = [
    effectiveWorkspace ? `工作区 ${effectiveWorkspace}` : '',
    // 话题现在绑定的模型（config.model）在目录里时一律用目录名：topic.model_name 可能还是上一轮实际跑的模型，
    // 和 harness_title 拼在一起会出现「Codex · Gemini 4 Neon」这种换了却看不出来的混搭
    model ? `${model.harness_title} · ${model.label}` : engineText(topic),
  ].filter(Boolean).join(' · ');
  if (!all || !data || !config || !base) return <span className="t3 cfg-ro" style={{ fontSize: 12 }}>{label}</span>;

  const cur: SwitchSel = sel ?? base;
  const changed: string[] = changedFields(base, cur);
  const blocked: string = switchBlock(all, base, cur, busy, lead);
  const box: PanelBox = {
    data,
    sel: cur,
    edit: (f) => setSel(f(data, cur)),
    setRedaction: (v: 'on' | 'off') => setSel({ ...cur, redaction: v }),
    ...(lead ? { fixedPlace: true } : {}),
  };
  const toggle = (): void => {
    if (!open) {
      setSel(null);
      setPhase('idle');
      setMessage('');
    }
    setOpen(!open);
  };
  const confirm = (): void => {
    if (!topic || blocked || !changed.length || phase === 'sending') return;
    const payload: SwitchPayload = { ...cur };
    const topicKey = topic.key;
    const nextModelLabel = all.models.find((m: LaunchModel) => m.key === payload.model)?.label ?? payload.model;
    // 乐观秒切：前端已完成本地合法性校验，立即收起面板并更新底栏配置显示；后台静默确认，仅在失败时回滚提示
    setOptimistic({ key: topicKey, model: payload.model, workspace: payload.workspace });
    setPhase('idle');
    setMessage('');
    setSel(null);
    setOpen(false);
    toast.message(`已切换至 ${nextModelLabel}`);
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'switch', topic_key: topicKey, payload: { ...payload } });
      if (r.phase !== 'done') {
        if (alive.current) {
          setOptimistic(null);
        }
        toast.error(opWords(r.phase, r.message));
        return;
      }
      void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
      void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
    })();
  };
  const foot = (
    <div className="cfg-foot">
      <div className="cfg-note">
        {phase === 'failed' ? (
          <span className="bad" role="alert">{message}</span>
        ) : phase === 'sending' ? (
          <span>正在换…</span>
        ) : busy && stopping ? (
          <span className="warn">正在停止当前任务，停止完成后即可确认更换…</span>
        ) : blocked ? (
          <span className={busy ? 'warn' : 'bad'}>{blocked}</span>
        ) : changed.length ? (
          <span>改了{changed.map((k: string) => FIELD_WORD[k] ?? k).join('、')}：{lead ? leadNext(changed) : '从下一句话起按新配置做（模型、工作区变了会开新会话，带上最近几轮）'}</span>
        ) : (
          <span>{lead ? '这是负责人现在的配置，改哪项点哪项' : '这是话题现在的配置，改哪项点哪项'}</span>
        )}
      </div>
      {busy && onStop ? (
        <button type="button" className="btn sm" onClick={stopping ? undefined : onStop} disabled={stopping || phase === 'sending'}>
          {stopping ? '停止中…' : '先停止当前任务'}
        </button>
      ) : null}
      <button type="button" className="btn sm" onClick={() => setOpen(false)} disabled={phase === 'sending'}>取消</button>
      <button
        type="button"
        className="btn sm pri"
        onClick={confirm}
        disabled={!!blocked || !changed.length || phase === 'sending'}
        data-testid="switch-confirm"
      >
        确认更换
      </button>
    </div>
  );
  return (
    <span className="cfg" ref={wrap}>
      <button type="button" className={`cfg-btn${open ? ' on' : ''}`} onClick={toggle} aria-expanded={open} title={lead ? '换负责人的配置：Harness、模型、思考预算' : '换配置：Harness、模型、思考预算、工作区…'} data-testid="config-bar">
        <HealthDot health={model?.health} />
        <span className="cfg-tx">{label}</span>
        {open ? <ChevronUp /> : <ChevronDown />}
      </button>
      {open ? (
        <div className="cfg-pop" role="dialog" aria-label={lead ? '换负责人的配置' : '换配置'}>
          <div className="cfg-head">
            <b>{lead ? '换负责人的配置' : '换配置'}</b>
            <span className="t3">{lead ? '同飞书专项卡上的「换配置」' : '同飞书话题里的「换配置」'}</span>
          </div>
          <LaunchPanel box={box} className="flat" foot={foot} />
        </div>
      ) : null}
    </span>
  );
};
