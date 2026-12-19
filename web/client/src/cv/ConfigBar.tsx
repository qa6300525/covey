import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation } from 'react-router-dom';
import { ChevronDown, ChevronUp, Server } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type {
  LaunchData,
  LaunchModel,
  SnapshotTopic,
  SwitchMode,
  SwitchPayload,
  TopicPendingSwitch,
} from '@shared/api.interface';
import {
  displayWorkspaceForNode,
  getPeerByUrl,
  normalizePeerLaunchData,
  peerUrlForTopic,
  rawPeerWorkspace,
  topicNodeInfo,
} from '@client/src/api/peer';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, usePeers, useSettingsForTopic } from '@client/src/hooks/use-workbench';
import { LaunchPanel, type PanelBox } from './LaunchPanel';
import { HealthDot } from './CustomSelect';
import { Sheet } from './Sheet';
import { engineText } from './lib';
import { opWords, plainReceipt, STOPPING_WORD } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import { onOpenSwitch } from './switchOpen';
import {
  butlerData,
  canLeadRunningSwitch,
  canTopicRunningSwitch,
  changedFields,
  fromConfig,
  leadData,
  leadRunningBlock,
  switchBlock,
  topicRunningBlock,
  type SwitchRole,
  type SwitchSel,
} from './switchConfig';
import { popPlace, type PopPlace } from './popPlace';
import './launch.css';
import './composer.css';
import './picker.css';

const FIELD_WORD: Record<string, string> = {
  model: '模型', effort: '思考预算', work_mode: '工作模式', workspace: '工作区', run_mode: '运行方式', redaction: '脱敏',
};
type Phase = 'idle' | 'sending' | 'failed';

/**
 * 话题页输入框下沿的配置栏（T616 + UI-B4′）：
 * - 桌面端弹出面板走 createPortal + popPlace 固定定位，彻底摆脱 .conv/.comp overflow 裁切；
 * - 手机端直接复用现有 <Sheet> 底部弹窗，长模型名完整可读；
 * - 专项负责人（kind=lead）运行中支持两态切换：「下一轮生效」（不中断当前轮）与「停止本轮并切换」（走现有停止→结算→切换流程）；
 * - 完整保留 T246 多节点徽标、normalizePeerLaunchData、rawPeerWorkspace 与 onOpenSwitch。
 */
export const ConfigBar: React.FC<{
  topic: SnapshotTopic | undefined;
  workspace: string;
  busy: boolean;
  onStop?: () => void;
  stopping?: boolean;
}> = ({ topic, workspace, busy, onStop, stopping = false }) => {
  const desktop: boolean = useIsDesktop();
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
  const butler: boolean = topic?.kind === 'butler';
  const config = topic?.kind === 'topic' || lead || butler ? topic?.config : undefined;
  const data: LaunchData | undefined = useMemo(
    () => (all ? (lead ? leadData(all) : butler ? butlerData(all) : all) : all),
    [all, lead, butler],
  );
  const qc = useQueryClient();
  const [open, setOpen] = useState<boolean>(false);
  const [sel, setSel] = useState<SwitchSel | null>(null);
  const [phase, setPhase] = useState<Phase>('idle');
  const [message, setMessage] = useState<string>('');
  const [optimistic, setOptimistic] = useState<{ key: string; sel: SwitchSel } | null>(null);
  const [optimisticPending, setOptimisticPending] = useState<{ key: string; item: TopicPendingSwitch } | null>(null);
  const [place, setPlace] = useState<PopPlace | null>(null);
  const alive = useRef<boolean>(true);
  const wrap = useRef<HTMLSpanElement | null>(null);
  const popRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const base: SwitchSel | null = useMemo(
    () => (all && config ? fromConfig(butler && data ? data : all, config) : null),
    [all, config, butler, data],
  );

  useEffect(() => {
    if (!optimistic) return;
    if (!topic || topic.key !== optimistic.key || (base && changedFields(base, optimistic.sel).length === 0)) {
      setOptimistic(null);
    }
  }, [optimistic, topic, base]);

  useEffect(() => {
    if (!optimisticPending) return;
    if (!topic || topic.key !== optimisticPending.key || config?.pending_switch || (base && base.model === optimisticPending.item.model)) {
      setOptimisticPending(null);
    }
  }, [optimisticPending, topic, config?.pending_switch, base]);

  const live: boolean = !!base && !!topic;
  const loc = useLocation();
  const asked: boolean = new URLSearchParams(loc.search).get('switch') === '1';
  const [opened, setOpened] = useState<string>('');

  const measurePop = useCallback((): void => {
    if (!desktop || !wrap.current || typeof window === 'undefined') return;
    const anchor: Element = wrap.current.closest('.composer') ?? wrap.current;
    const rect: DOMRect = anchor.getBoundingClientRect();
    setPlace(popPlace(rect, window.innerHeight, 8, 8, window.innerWidth, 380));
  }, [desktop]);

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

  useLayoutEffect(() => {
    if (!open || !desktop) {
      setPlace(null);
      return undefined;
    }
    measurePop();
    const onReflow = (): void => measurePop();
    window.addEventListener('resize', onReflow);
    window.addEventListener('scroll', onReflow, true);
    return () => {
      window.removeEventListener('resize', onReflow);
      window.removeEventListener('scroll', onReflow, true);
    };
  }, [open, desktop, measurePop]);

  // 桌面端点弹层外面或按 Esc 收起（手机端由 Sheet 自身处理）
  useEffect(() => {
    if (!open || !desktop) return undefined;
    const away = (e: PointerEvent): void => {
      const target = e.target as Element | null;
      if (target?.closest?.('[data-cv-picker-pop]')) return;
      if (popRef.current && popRef.current.contains(target as Node)) return;
      if (wrap.current && wrap.current.contains(target as Node)) return;
      setOpen(false);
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
  }, [open, desktop]);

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
    butler ? '' : (remote ? `模型在${nodeInfo.label}` : shownWorkspace ? `工作区 ${shownWorkspace}` : ''),
    butler ? '' : (remote && shownWorkspace && shownWorkspace !== remote ? `工作区 ${shownWorkspace}` : ''),
    model ? `${model.harness_title} · ${model.label}` : engineText(topic),
  ].filter(Boolean).join(' · ');

  const pendingSwitch: TopicPendingSwitch | undefined = config?.pending_switch
    ?? (optimisticPending && topic?.key === optimisticPending.key ? optimisticPending.item : undefined);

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
  const switchRole: SwitchRole = butler ? 'butler' : lead;
  const leadRunning: boolean = lead && busy;
  const topicRunning: boolean = !lead && !butler && busy;
  const blocked: string = leadRunning
    ? leadRunningBlock(all, effectiveBase, cur)
    : topicRunning
      ? topicRunningBlock(all, effectiveBase, cur)
      : switchBlock(all, effectiveBase, cur, busy, switchRole);
  const canTwoMode: boolean = canLeadRunningSwitch(all, effectiveBase, cur, busy, lead);
  const canTopicStopSwitch: boolean = canTopicRunningSwitch(all, effectiveBase, cur, busy, switchRole);

  const makePayload = (nextSel: SwitchSel, mode?: SwitchMode): SwitchPayload => {
    const basePayload: SwitchPayload = peerUrl && peer
      ? { ...nextSel, workspace: rawPeerWorkspace(nextSel.workspace, peer, rawLaunch?.preselect.workspace || 'workspace') }
      : { ...nextSel };
    if (!mode) return basePayload;
    return { ...basePayload, mode, ...(mode === 'stop_and_switch' ? { force: true } : {}) };
  };

  const applyInstant = (nextSel: SwitchSel, closeAfter: boolean): void => {
    if (!topic) return;
    const nextChanged: string[] = changedFields(effectiveBase, nextSel);
    if (!nextChanged.length) {
      setSel(null);
      setPhase('idle');
      setMessage('');
      return;
    }
    const nextBlocked: string = switchBlock(all, effectiveBase, nextSel, busy, switchRole);
    if (nextBlocked) {
      setSel(nextSel);
      setPhase('idle');
      setMessage('');
      return;
    }
    const payload: SwitchPayload = makePayload(nextSel);
    const topicKey = topic.key;
    const nextModelLabel = all.models.find((m: LaunchModel) => m.key === payload.model)?.label ?? payload.model;
    const what = nextChanged.includes('model')
      ? `已切换至 ${nextModelLabel}`
      : `已更新${nextChanged.map((k: string) => FIELD_WORD[k] ?? k).join('、')}`;
    setOptimistic({ key: topicKey, sel: nextSel });
    setSel(null);
    setPhase('idle');
    setMessage('');
    if (closeAfter) setOpen(false);
    const tip: string | number = toast.loading(what.replace(/^已切换至 /u, '正在切换至 ').replace(/^已更新/u, '正在更新'));
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'switch', topic_key: topicKey, payload: { ...payload } }, qc);
      if (r.phase !== 'done') {
        if (r.phase !== 'timeout' && alive.current) {
          setOptimistic(null);
        }
        if (r.phase === 'timeout') toast.message(opWords(r.phase, r.message), { id: tip });
        else toast.error(opWords(r.phase, r.message), { id: tip });
        return;
      }
      toast.success(what, { id: tip });
    })();
  };

  const applyLeadMode = (mode: SwitchMode): void => {
    if (!topic || !canTwoMode || phase === 'sending') return;
    const payload: SwitchPayload = makePayload(cur, mode);
    const topicKey = topic.key;
    const nextModelLabel = all.models.find((m: LaunchModel) => m.key === payload.model)?.label ?? payload.model;
    const pendingItem: TopicPendingSwitch = {
      mode,
      force: mode === 'stop_and_switch',
      model: payload.model,
      effort: payload.effort,
      label: nextModelLabel,
      at: Date.now() / 1000,
    };
    setPhase('sending');
    setMessage('');
    setOptimisticPending({ key: topicKey, item: pendingItem });
    const tip: string | number = toast.loading(
      mode === 'stop_and_switch'
        ? `正在停止当前轮并切换至 ${nextModelLabel}…`
        : `正在预约下一轮切换至 ${nextModelLabel}…`,
    );
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'switch', topic_key: topicKey, payload: { ...payload } }, qc);
      if (!alive.current) return;
      if (r.phase !== 'done') {
        if (r.phase !== 'timeout') {
          setOptimisticPending(null);
          setPhase('failed');
          setMessage(opWords(r.phase, r.message));
        } else {
          setPhase('idle');
        }
        if (r.phase === 'timeout') toast.message(opWords(r.phase, r.message), { id: tip });
        else toast.error(opWords(r.phase, r.message), { id: tip });
        return;
      }
      setPhase('idle');
      setSel(null);
      setOpen(false);
      toast.success(plainReceipt(r.message) || (mode === 'stop_and_switch' ? `已请求停止并切换至 ${nextModelLabel}` : `已预约下一轮切换至 ${nextModelLabel}`), { id: tip });
    })();
  };

  /** v63：普通话题运行中原子「停并换模型」（发 stop_and_switch outbox op，保留原话免重输） */
  const applyTopicStopAndSwitch = (): void => {
    if (!topic || !canTopicStopSwitch || phase === 'sending') return;
    const basePayload = makePayload(cur);
    const topicKey = topic.key;
    const nextM = all.models.find((m: LaunchModel) => m.key === basePayload.model);
    const nextModelLabel = nextM?.label ?? basePayload.model;
    setPhase('sending');
    setMessage('');
    const tip: string | number = toast.loading(`正在停止当前轮并切换至 ${nextModelLabel} 重跑…`);
    void (async (): Promise<void> => {
      const r: OpResult = await sendOp(
        {
          op_id: newOpId(),
          kind: 'stop_and_switch',
          topic_key: topicKey,
          payload: {
            ...basePayload,
            ...(nextM ? { target_harness: nextM.harness, target_model: nextM.key } : { target_model: basePayload.model }),
            resend_prompt: true,
            force: true,
          },
        },
        qc,
      );
      if (!alive.current) return;
      if (r.phase !== 'done') {
        if (r.phase !== 'timeout') {
          setPhase('failed');
          setMessage(opWords(r.phase, r.message));
        } else {
          setPhase('idle');
        }
        if (r.phase === 'timeout') toast.message(opWords(r.phase, r.message), { id: tip });
        else toast.error(opWords(r.phase, r.message), { id: tip });
        return;
      }
      setOptimistic({ key: topicKey, sel: cur });
      setPhase('idle');
      setSel(null);
      setOpen(false);
      toast.success(plainReceipt(r.message) || `已停止并切换至 ${nextModelLabel} 重跑`, { id: tip });
    })();
  };

  const box: PanelBox = {
    data,
    sel: cur,
    peerUrl,
    edit: (f) => {
      const next = f(data, cur);
      // 运行中（负责人或普通话题）：选模型/预算时只更新草稿，交由下方按钮明确触发，防止误中断
      if (leadRunning || topicRunning) {
        setSel(next);
        setPhase('idle');
        setMessage('');
        return;
      }
      const prevM = all.models.find((x: LaunchModel) => x.key === cur.model);
      const nextM = all.models.find((x: LaunchModel) => x.key === next.model);
      const pickedModelDirectly = next.model !== cur.model && !!prevM && !!nextM && prevM.harness === nextM.harness && prevM.provider === nextM.provider;
      applyInstant(next, pickedModelDirectly);
    },
    setRedaction: (v: 'on' | 'off') => {
      if (leadRunning || topicRunning) {
        setSel({ ...cur, redaction: v });
        setPhase('idle');
        setMessage('');
        return;
      }
      applyInstant({ ...cur, redaction: v }, false);
    },
    ...(lead || butler ? { fixedPlace: true } : {}),
  };

  const toggle = (): void => {
    if (!open) {
      setSel(null);
      setPhase('idle');
      setMessage('');
    }
    setOpen(!open);
  };

  const pendingBanner = pendingSwitch ? (
    <div
      className={`cfg-pend-banner${pendingSwitch.force ? ' force' : ''}`}
      role="status"
      data-testid="cfg-pending-banner"
    >
      {pendingSwitch.force
        ? `已请求停止本轮，结算完成后将切换至 ${pendingSwitch.label}`
        : `已预约下一轮切换至 ${pendingSwitch.label}（当前轮不受影响）`}
    </div>
  ) : null;

  const foot = (
    <div className="cfg-foot">
      <div className="cfg-note">
        {phase === 'failed' ? (
          <span className="bad" role="alert">{message}</span>
        ) : leadRunning ? (
          blocked ? (
            <span className="bad">{blocked}</span>
          ) : canTwoMode ? (
            <span>负责人正在运行：可选「下一轮生效」（不中断本轮）或「停止本轮并切换」</span>
          ) : (
            <span>负责人正在运行：点选目标模型或预算后，选择「下一轮生效」或「停止本轮并切换」</span>
          )
        ) : topicRunning ? (
          blocked ? (
            <span className="bad">{blocked}</span>
          ) : canTopicStopSwitch ? (
            <span>将中断当前未完成轮次，切换模型并保留原话立即重跑</span>
          ) : (
            <span>当前正在运行：点选目标模型后可一键「停并换模型重跑」</span>
          )
        ) : busy && stopping ? (
          <span className="warn">正在停止当前任务，停止完成后点选即可切换…</span>
        ) : blocked ? (
          <span className={busy ? 'warn' : 'bad'}>{blocked}</span>
        ) : (
          <span>
            {butler
              ? (busy
                ? '管家运行中切换会同步到设置页，下一轮起生效（不中断当前轮）'
                : '点击模型或预算即刻同步到设置页（管家下一轮起生效）')
              : lead
                ? '点击模型或预算即刻生效（下一轮按新配置执行）'
                : '点击模型或配置项即刻生效（下一轮按新配置执行）'}
          </span>
        )}
      </div>
      {leadRunning ? (
        <div className="cfg-lead-modes" data-testid="cfg-lead-modes">
          <button
            type="button"
            className="btn sm pri"
            disabled={!canTwoMode || phase === 'sending'}
            data-testid="cfg-lead-next-turn"
            onClick={() => applyLeadMode('next_turn')}
          >
            下一轮生效
          </button>
          <button
            type="button"
            className="btn sm cfg-force-btn"
            disabled={!canTwoMode || phase === 'sending'}
            data-testid="cfg-lead-stop-switch"
            onClick={() => applyLeadMode('stop_and_switch')}
          >
            停止本轮并切换
          </button>
        </div>
      ) : topicRunning ? (
        <div className="cfg-lead-modes" data-testid="cfg-topic-running-modes">
          <button
            type="button"
            className="btn sm cfg-force-btn"
            disabled={!canTopicStopSwitch || phase === 'sending'}
            data-testid="cfg-topic-stop-switch"
            onClick={applyTopicStopAndSwitch}
          >
            停并换模型重跑
          </button>
          {onStop ? (
            <button type="button" className="btn sm" onClick={stopping ? undefined : onStop} disabled={stopping}>
              {stopping ? STOPPING_WORD : '仅停止'}
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );

  const portalHost: Element | null =
    typeof document === 'undefined' ? null : (wrap.current?.closest('.cv') ?? document.body);
  const needsThemeClass: boolean = portalHost === (typeof document === 'undefined' ? null : document.body);
  const isLight: boolean = typeof document !== 'undefined' && !!document.querySelector('.cv.light');

  const panelInner = (
    <>
      {pendingBanner}
      <LaunchPanel box={box} className="flat" foot={foot} />
    </>
  );

  return (
    <span className="cfg" ref={wrap}>
      <button
        type="button"
        className={`cfg-btn${open ? ' on' : ''}`}
        onClick={toggle}
        aria-expanded={open}
        title={butler ? '换管家的配置：Harness、模型、思考预算（与设置页同步）' : lead ? '换负责人的配置：Harness、模型、思考预算' : '换配置：Harness、模型、思考预算、工作区…'}
        data-testid="config-bar"
      >
        {nodeBadge}
        <HealthDot health={model?.health} />
        <span className="cfg-tx">{label}</span>
        {pendingSwitch ? (
          <span
            className={`cfg-pend short${pendingSwitch.force ? ' force' : ''}`}
            data-testid="cfg-pending-switch"
            title={pendingSwitch.force ? `停止本轮后切至 ${pendingSwitch.label}` : `下一轮切至 ${pendingSwitch.label}`}
          >
            {pendingSwitch.force ? `停切 → ${pendingSwitch.label}` : `下轮 → ${pendingSwitch.label}`}
          </span>
        ) : null}
        {open ? <ChevronUp /> : <ChevronDown />}
      </button>

      {open && desktop && place && portalHost
        ? createPortal(
            <div
              className={needsThemeClass ? (isLight ? 'cv light cv-cfg-portal-root' : 'cv cv-cfg-portal-root') : 'cv-cfg-portal-root'}
              data-testid="config-bar-portal"
            >
              <div
                ref={popRef}
                className="cfg-pop cfg-pop-portal"
                role="dialog"
                aria-label={butler ? '换管家的配置' : lead ? '换负责人的配置' : '换配置'}
                style={{
                  position: 'fixed',
                  left: place.left,
                  width: place.width,
                  bottom: place.bottom,
                  maxHeight: Math.min(place.room, 620),
                }}
              >
                <div className="cfg-head">
                  <b>{butler ? '换管家的配置' : lead ? '换负责人的配置' : '换配置'}</b>
                  <span className="t3">机器节点：{nodeInfo.label} · {butler ? '与设置页「管家」共用配置' : lead ? '同飞书专项卡上的「换配置」' : '同飞书话题里的「换配置」'}</span>
                </div>
                {panelInner}
              </div>
            </div>,
            portalHost,
          )
        : null}

      {open && !desktop ? (
        <Sheet title={butler ? '换管家的配置' : lead ? '换负责人的配置' : '换配置'} onClose={() => setOpen(false)}>
          <div className="cfg-sheet-body" data-testid="config-bar-sheet">
            <div className="cfg-sheet-sub">
              机器节点：{nodeInfo.label} · {butler ? '与设置页「管家」共用配置' : lead ? '同飞书专项卡上的「换配置」' : '同飞书话题里的「换配置」'}
            </div>
            {panelInner}
          </div>
        </Sheet>
      ) : null}
    </span>
  );
};
