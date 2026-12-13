import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { ChevronDown, ChevronUp, Server } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { LaunchData, LaunchModel, SnapshotTopic, SwitchPayload } from '@shared/api.interface';
import { displayWorkspaceForNode, getPeerByUrl, normalizePeerLaunchData, peerUrlForTopic, rawPeerWorkspace, topicNodeInfo } from '@client/src/api/peer';
import { newOpId, SNAPSHOT_KEY, turnsKey, usePeers, useSettingsForTopic } from '@client/src/hooks/use-workbench';
import { LaunchPanel, type PanelBox } from './LaunchPanel';
import { HealthDot } from './CustomSelect';
import { engineText } from './lib';
import { opWords, STOPPING_WORD } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import { onOpenSwitch } from './switchOpen';
import { changedFields, fromConfig, leadData, switchBlock, type SwitchSel } from './switchConfig';
import './launch.css';
import './composer.css';

const FIELD_WORD: Record<string, string> = {
  model: '模型', effort: '思考预算', work_mode: '工作模式', workspace: '工作区', run_mode: '运行方式', redaction: '脱敏',
};
type Phase = 'idle' | 'sending' | 'failed';

/**
 * 话题页输入框下沿的配置栏（截图红框那行，T616）：“工作区 covey · Claude Code · Opus”。
 * 话题带 config（Covey v20）且设置里有开新话题的目录（launch）时，点开是和启动卡同样各行的面板，初值是话题现在的配置，
 * 点击模型或配置项即刻生效（乐观更新并后台发 switch）；旧数据没有 config 时只是一行字。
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
  const peers = usePeers();
  const peerUrl: string | undefined = topic ? peerUrlForTopic(topic.key) : undefined;
  const peer = peerUrl ? (peers.find((p) => p.url === peerUrl) ?? getPeerByUrl(peerUrl)) : null;
  const { data: settings } = useSettingsForTopic(topic?.key);
  const rawLaunch: LaunchData | undefined = settings?.data?.launch;
  const all: LaunchData | undefined = useMemo(
    () => (rawLaunch && peerUrl && peer ? normalizePeerLaunchData(rawLaunch, peer) : rawLaunch),
    [rawLaunch, peerUrl, peer],
  );
  const lead: boolean = topic?.kind === 'lead';
  const config = topic?.kind === 'topic' || lead ? topic?.config : undefined;
  // 面板的目录：负责人只列能当负责人的模型（Harness、供应商、模型几行和联动都从它出）；普通话题原样
  const data: LaunchData | undefined = useMemo(() => (all && lead ? leadData(all) : all), [all, lead]);
  const qc = useQueryClient();
  const [open, setOpen] = useState<boolean>(false);
  const [sel, setSel] = useState<SwitchSel | null>(null);
  const [phase, setPhase] = useState<Phase>('idle');
  const [message, setMessage] = useState<string>('');
  const [optimistic, setOptimistic] = useState<{ key: string; sel: SwitchSel } | null>(null);
  const alive = useRef<boolean>(true);
  const wrap = useRef<HTMLSpanElement | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // 初值按整个目录补（负责人现在的模型不在负责人能用的里面时也认得出它，下面说清为什么不能切换）
  const base: SwitchSel | null = useMemo(() => (all && config ? fromConfig(all, config) : null), [all, config]);
  // 服务器快照已同步到新配置（或切换了话题）后，清掉乐观展示
  useEffect(() => {
    if (!optimistic) return;
    if (!topic || topic.key !== optimistic.key || (base && changedFields(base, optimistic.sel).length === 0)) {
      setOptimistic(null);
    }
  }, [optimistic, topic, base]);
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
  }, [live, topic?.key]);
  useEffect(() => {
    if (live && asked && topic && opened !== `${loc.key}:${topic.key}`) {
      setOpened(`${loc.key}:${topic.key}`);
      show();
    }
  }, [live, asked, topic?.key, loc.key]);
  // 点面板外面、按 Esc 收起（pointerdown 兼顾移动端触屏点击收起）
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: PointerEvent): void => {
      const target = e.target as Element | null;
      if (target?.closest?.('[data-cv-picker-pop]')) return;
      if (wrap.current && !wrap.current.contains(target as Node)) setOpen(false);
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('pointerdown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open]);

  const effectiveBase: SwitchSel | null = optimistic && topic?.key === optimistic.key ? optimistic.sel : base;
  const effectiveModelKey: string | undefined = effectiveBase?.model ?? config?.model;
  const effectiveWorkspace: string = effectiveBase?.workspace ?? config?.workspace ?? workspace;
  const nodeInfo = topicNodeInfo(topic, peers);
  const shownWorkspace: string = displayWorkspaceForNode(effectiveWorkspace, nodeInfo);
  const model: LaunchModel | undefined = all && effectiveModelKey ? all.models.find((m: LaunchModel) => m.key === effectiveModelKey) : undefined;
  const effectiveHarness: string = model?.harness ?? topic?.harness ?? '';
  const remoteWs = !nodeInfo.isPeer ? all?.workspaces.find((w) => w.name === effectiveWorkspace) : undefined;
  const remoteAllowed = !!remoteWs?.exec_node && (
    Array.isArray(remoteWs.harnesses)
      ? remoteWs.harnesses.includes(effectiveHarness)
      : (effectiveHarness === 'agy' || effectiveHarness === 'claude' || effectiveHarness === 'codex')
  );
  const remote = remoteAllowed ? remoteWs?.exec_node : undefined;
  const label: string = [
    remote ? `模型在${nodeInfo.label}` : shownWorkspace ? `工作区 ${shownWorkspace}` : '',
    // 话题现在绑定的模型（config.model）在目录里时一律用目录名：topic.model_name 可能还是上一轮实际跑的模型，
    // 和 harness_title 拼在一起会出现「Codex · Gemini 4 Neon」这种换了却看不出来的混搭
    model ? `${model.harness_title} · ${model.label}` : engineText(topic),
  ].filter(Boolean).join(' · ');
  const nodeBadge = (
    <span
      className={`cfg-node${nodeInfo.isPeer || remote ? ' peer' : ''}`}
      title={remote
        ? `模型在${nodeInfo.label}，远端执行 ${remote}${effectiveHarness === 'claude' ? '（不支持回退一步：文件快照仅追踪本机改动）' : ''}`
        : nodeInfo.isPeer ? `机器节点：${nodeInfo.label}（${nodeInfo.nodeId}）` : '机器节点：主节点（本机）'}
      data-testid="config-node-badge"
    >
      <Server aria-hidden="true" />
      <span>{remote ? `远端 · ${remote}` : nodeInfo.label}</span>
    </span>
  );
  if (!all || !data || !config || !base || !effectiveBase) {
    return (
      <span className="t3 cfg-ro" style={{ fontSize: 12 }}>
        {nodeBadge}
        <span className="cfg-tx">{label}</span>
      </span>
    );
  }

  const cur: SwitchSel = sel ?? effectiveBase;
  const blocked: string = switchBlock(all, effectiveBase, cur, busy, lead);

  const applyInstant = (nextSel: SwitchSel, closeAfter: boolean): void => {
    if (!topic) return;
    const nextChanged: string[] = changedFields(effectiveBase, nextSel);
    if (!nextChanged.length) {
      setSel(null);
      setPhase('idle');
      setMessage('');
      return;
    }
    const nextBlocked: string = switchBlock(all, effectiveBase, nextSel, busy, lead);
    if (nextBlocked) {
      setSel(nextSel);
      setPhase('idle');
      setMessage('');
      return;
    }
    const payload: SwitchPayload = peerUrl && peer
      ? { ...nextSel, workspace: rawPeerWorkspace(nextSel.workspace, peer, rawLaunch?.preselect.workspace || 'workspace') }
      : { ...nextSel };
    const topicKey = topic.key;
    const nextModelLabel = all.models.find((m: LaunchModel) => m.key === payload.model)?.label ?? payload.model;
    const what = nextChanged.includes('model')
      ? `已切换至 ${nextModelLabel}`
      : `已更新${nextChanged.map((k: string) => FIELD_WORD[k] ?? k).join('、')}`;
    // 乐观秒切：点选即生效，后台静默发 switch，仅在服务端拒绝时回滚提示
    setOptimistic({ key: topicKey, sel: nextSel });
    setSel(null);
    setPhase('idle');
    setMessage('');
    if (closeAfter) setOpen(false);
    // 界面先换过去，但话照实说：先是“正在换”，Covey 办成了这一条才变成“已切换”，没办成变成原因并换回去
    const tip: string | number = toast.loading(what.replace(/^已切换至 /u, '正在切换至 ').replace(/^已更新/u, '正在更新'));
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'switch', topic_key: topicKey, payload: { ...payload } });
      if (r.phase !== 'done') {
        // 等满了还没回音：操作还在发件箱里，不算没办成，界面不换回去
        if (r.phase !== 'timeout' && alive.current) {
          setOptimistic(null);
        }
        if (r.phase === 'timeout') toast.message(opWords(r.phase, r.message), { id: tip });
        else toast.error(opWords(r.phase, r.message), { id: tip });
        return;
      }
      toast.success(what, { id: tip });
      void qc.invalidateQueries({ queryKey: SNAPSHOT_KEY });
      void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
    })();
  };

  const box: PanelBox = {
    data,
    sel: cur,
    peerUrl,
    edit: (f) => {
      const next = f(data, cur);
      const prevM = all.models.find((x: LaunchModel) => x.key === cur.model);
      const nextM = all.models.find((x: LaunchModel) => x.key === next.model);
      // 在同一 Harness 和供应商下直接点了模型：立刻切换并收起弹窗；切 Harness/供应商/预算等时保持展开方便继续调
      const pickedModelDirectly = next.model !== cur.model && !!prevM && !!nextM && prevM.harness === nextM.harness && prevM.provider === nextM.provider;
      applyInstant(next, pickedModelDirectly);
    },
    setRedaction: (v: 'on' | 'off') => applyInstant({ ...cur, redaction: v }, false),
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
  const foot = (
    <div className="cfg-foot">
      <div className="cfg-note">
        {phase === 'failed' ? (
          <span className="bad" role="alert">{message}</span>
        ) : busy && stopping ? (
          <span className="warn">正在停止当前任务，停止完成后点选即可切换…</span>
        ) : blocked ? (
          <span className={busy ? 'warn' : 'bad'}>{blocked}</span>
        ) : (
          <span>{lead ? '点击模型或预算即刻生效（下一轮按新配置执行）' : '点击模型或配置项即刻生效（下一轮按新配置执行）'}</span>
        )}
      </div>
      {busy && onStop ? (
        <button type="button" className="btn sm" onClick={stopping ? undefined : onStop} disabled={stopping}>
          {stopping ? STOPPING_WORD : '先停止当前任务'}
        </button>
      ) : null}
    </div>
  );
  return (
    <span className="cfg" ref={wrap}>
      <button type="button" className={`cfg-btn${open ? ' on' : ''}`} onClick={toggle} aria-expanded={open} title={lead ? '换负责人的配置：Harness、模型、思考预算' : '换配置：Harness、模型、思考预算、工作区…'} data-testid="config-bar">
        {nodeBadge}
        <HealthDot health={model?.health} />
        <span className="cfg-tx">{label}</span>
        {open ? <ChevronUp /> : <ChevronDown />}
      </button>
      {open ? (
        <div className="cfg-pop" role="dialog" aria-label={lead ? '换负责人的配置' : '换配置'}>
          <div className="cfg-head">
            <b>{lead ? '换负责人的配置' : '换配置'}</b>
            <span className="t3">机器节点：{nodeInfo.label} · {lead ? '同飞书专项卡上的「换配置」' : '同飞书话题里的「换配置」'}</span>
          </div>
          <LaunchPanel box={box} className="flat" foot={foot} />
        </div>
      ) : null}
    </span>
  );
};
