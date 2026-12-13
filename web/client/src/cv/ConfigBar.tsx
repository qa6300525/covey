import React, { useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation } from 'react-router-dom';
import { usePaneFocused, usePaneNavigate } from './PaneContext';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { LaunchData, LaunchModel, SnapshotTopic, SwitchPayload } from '@shared/api.interface';
import { normalizePeerLaunchData, peerUrlForTopic, rawPeerWorkspace, topicNodeInfo } from '@client/src/api/peer';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, usePeers, usePeerSettings, useSettings } from '@client/src/hooks/use-workbench';
import { shortModelLabel } from './mobileLobby';
import { configWhere, isRepoMode, switchPayload } from './launchRepos';
import { LaunchPanel, type PanelBox } from './LaunchPanel';
import { engineText } from './lib';
import { formatModelName, formatModelSentence } from './modelName';
import { AWAITING_CONFIRM_WORD, opWords } from './opWords';
import { pendingOps, type PendingOp } from '@client/src/data/pendingOps';
import { sendOp, useTopicOverlayOps, type OpResult } from './sendOp';
import { onOpenSwitch, type OpenWhy } from './switchOpen';
import { popPlace, POP_GAP, type PopPlace } from './popPlace';
import {
  changedFields,
  describePendingSwitch,
  fromConfig,
  isSameLeadEngine,
  leadBusySubmitPayload,
  leadData,
  switchBlock,
  type PendingSwitchDisplay,
  type SwitchSel,
} from './switchConfig';
import { MobileConfigNoticeSlotCtx } from './Composer';
import { topicAllows } from './groups';
import { stripOneShotSearchParams } from './topicSlot';
import { portalRoot } from './useFloatingPop';
import { useBackgroundInert } from './bgInert';
import { usePaneActive } from '@client/src/lib/keepAlive';
import './launch.css';
import './composer.css';

const FIELD_WORD: Record<string, string> = {
  model: '模型', effort: '思考预算', work_mode: '工作模式', workspace: '工作区', run_mode: '运行方式', device: '设备',
};
type Phase = 'idle' | 'sending' | 'failed';

/** 负责人改了配置以后怎样（都开新会话、重读专项的状态） */
const leadNext = (): string => '将在负责人下一轮生效（开启新会话并重新读取专项状态）';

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
  stopLabel?: string;
}> = ({ topic, workspace, busy, onStop, stopping = false, stopLabel }) => {
  const desktop: boolean = useIsDesktop();
  const mobileNoticeSlot: HTMLDivElement | null = useContext(MobileConfigNoticeSlotCtx);
  const { data: settings } = useSettings();
  const peers = usePeers();
  const { data: peerSettings } = usePeerSettings();
  const peerUrl: string | null = topic?.key ? peerUrlForTopic(topic.key) : null;
  const peerObj = useMemo(() => (peerUrl ? peers.find((p) => p.url === peerUrl) ?? null : null), [peerUrl, peers]);
  const nodeInfo = topic ? topicNodeInfo({ key: topic.key, node: topic.node }, peers) : null;
  const topicOps: readonly PendingOp[] = useTopicOverlayOps(topic?.key);
  const switchAwaiting: boolean = topicOps.some((op: PendingOp) => op.kind === 'switch' && op.phase === 'awaiting_confirm');
  const peerRawLaunch: LaunchData | undefined = peerUrl ? peerSettings?.[peerUrl]?.data?.launch : undefined;
  const all: LaunchData | undefined = useMemo(
    () => (peerUrl ? (peerRawLaunch && peerObj ? normalizePeerLaunchData(peerRawLaunch, peerObj) : peerRawLaunch) : settings?.data?.launch),
    [peerUrl, peerRawLaunch, peerObj, settings?.data?.launch],
  );
  const lead: boolean = topic?.kind === 'lead';
  const config = topic?.kind === 'topic' || lead ? topic?.config : undefined;
  // 面板的目录：负责人只列能当负责人的模型（Harness、供应商、模型几行和联动都从它出）；普通话题原样
  const data: LaunchData | undefined = useMemo(() => (all && lead ? leadData(all) : all), [all, lead]);
  const qc = useQueryClient();
  const [open, setOpen] = useState<boolean>(false);
  // 怎么打开的（T879）：从「换个模型」（失败卡、看板带 ?switch=1）打开时标题写“换个模型”
  const [why, setWhy] = useState<OpenWhy>(undefined);
  const [sel, setSel] = useState<SwitchSel | null>(null);
  const [phase, setPhase] = useState<Phase>('idle');
  const [message, setMessage] = useState<string>('');
  const alive = useRef<boolean>(true);
  const wrap = useRef<HTMLSpanElement | null>(null);
  const popRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // 初值按整个目录补（负责人现在的模型不在负责人能用的里面时也认得出它，下面说清为什么不能确认）
  const base: SwitchSel | null = useMemo(() => (all && config ? fromConfig(all, config) : null), [all, config]);
  // 没成功的一轮上的「换个模型」（v33 how=switch）直接展开这里，不再让你去飞书点「换配置」；
  // 从看板点过来的带 ?switch=1，面板能用了就展开一次
  const live: boolean = !!base && !!topic;
  const loc = useLocation();
  const paneNav = usePaneNavigate();
  const asked: boolean = new URLSearchParams(loc.search).get('switch') === '1';
  const [opened, setOpened] = useState<string>('');
  const show = (reason?: OpenWhy): void => {
    setSel(null);
    setPhase('idle');
    setMessage('');
    setWhy(reason);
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
      show('model');
      const cleanUrl: string | null = stripOneShotSearchParams(loc, ['switch']);
      if (cleanUrl) paneNav(cleanUrl, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, asked, topic?.key, loc.key]);
  // 面板放在哪（T789）：电脑上按输入框的框固定定位，不受对话区 overflow 裁切；输入框长高、窗口变、滚动时重算。
  // 手机（输入区底座 .mdock 里）是贴底的整宽抽屉加一层遮罩（T1156）：原来按 .mcfg 的框算，只有配置栏那么宽（让出「请人一起看」后约屏宽的 2/3），
  // 两列的格子里 Harness、供应商、思考预算被截成“A…”“Antigr…”“x…”
  const paneActive: boolean = usePaneActive();
  const [place, setPlace] = useState<PopPlace | null>(null);
  const [sheet, setSheet] = useState<boolean>(false);
  useBackgroundInert(open && sheet && paneActive);
  useEffect(() => {
    if (!paneActive) setOpen(false);
  }, [paneActive]);
  const prevPathRef = useRef<string>(loc.pathname);
  useEffect(() => {
    if (prevPathRef.current !== loc.pathname) {
      prevPathRef.current = loc.pathname;
      setOpen(false);
    }
  }, [loc.pathname]);
  useLayoutEffect(() => {
    if (!open) {
      setPlace(null);
      setSheet(false);
      return undefined;
    }
    if (wrap.current?.closest('.mdock')) {
      setSheet(true);
      return undefined;
    }
    const host: HTMLElement | null = wrap.current?.closest<HTMLElement>('.composer, .mcfg') ?? null;
    if (!host) return undefined;
    const gap: number = host.classList.contains('composer') ? POP_GAP : 6;
    const fit = (): void => {
      const next: PopPlace = popPlace(host.getBoundingClientRect(), window.innerHeight, gap);
      setPlace((cur: PopPlace | null) => (cur && cur.left === next.left && cur.width === next.width && cur.bottom === next.bottom && cur.room === next.room ? cur : next));
    };
    fit();
    let roRaf = 0;
    const scheduleFit = (): void => {
      if (roRaf) return;
      roRaf = window.requestAnimationFrame(() => {
        roRaf = 0;
        fit();
      });
    };
    const ro: ResizeObserver | null = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(scheduleFit);
    ro?.observe(host);
    window.addEventListener('resize', scheduleFit);
    window.addEventListener('scroll', scheduleFit, true);
    return () => {
      if (roRaf) window.cancelAnimationFrame(roRaf);
      ro?.disconnect();
      window.removeEventListener('resize', scheduleFit);
      window.removeEventListener('scroll', scheduleFit, true);
    };
  }, [open]);
  const paneFocused: boolean = usePaneFocused();
  // 点面板外面、按 Esc 收起（发送中不收，非聚焦窗格不误响应 Esc）
  useEffect(() => {
    if (!open) return undefined;
    const away = (e: MouseEvent): void => {
      const target = e.target as Node;
      if (phase !== 'sending' && wrap.current && !wrap.current.contains(target) && !popRef.current?.contains(target)) setOpen(false);
    };
    const esc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && phase !== 'sending' && paneFocused) setOpen(false);
    };
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open, phase, paneFocused]);

  const model: LaunchModel | undefined = all && config ? all.models.find((m: LaunchModel) => m.key === config.model) : undefined;
  // 话题实际关联仓库时写“仓库 a、b”；去工作区模式下未关联仓库与负责人对话不再回退拼出“主目录 x”，旧 Covey 照旧写工作区
  const where: string = configWhere(all, topic?.repos, config?.workspace ?? workspace, lead);
  const rawModel: string = topic?.model_name || model?.label || '';
  const shownModel: string = formatModelName(rawModel) || rawModel;
  // 不在 Harness 自带账号上的模型，中间写供应商（Antigravity · Flux · Gemini 4 Neon）；目录没推这个字段的旧 Covey 看话题自己的
  const engine: string = model
    ? [model.harness_title, model.provider_name ?? topic?.provider_name ?? '', shownModel].filter(Boolean).join(' · ')
    : engineText(topic);
  const shortLabel: string = shortModelLabel(shownModel || engine);
  const label: string = [where, engine].filter(Boolean).join(' · ');
  if (!all || !data || !config || !base || (topic && !topicAllows(topic, 'switch'))) {
    const roWhy: string = topic && !topicAllows(topic, 'switch')
      ? '当前话题暂不可换配置'
      : !all || !data
        ? '未加载模型目录，可在设置或飞书查看'
        : '当前配置暂不可换';
    return (
      <span className="t3 cfg-ro" style={{ fontSize: 12 }} title={label ? `${label}（${roWhy}）` : roWhy} aria-label={roWhy} data-ro-why={roWhy}>
        {desktop ? (
          <>
            {where && engine ? <span className="cfg-where">{where} · </span> : null}
            <span className="cfg-eng">{engine || where}</span>
          </>
        ) : (
          <span className="cfg-short" data-testid="mobile-model-btn">{shortLabel}</span>
        )}
      </span>
    );
  }

  const cur: SwitchSel = sel ?? base;
  const changed: string[] = changedFields(base, cur);
  const blocked: string = switchBlock(all, base, cur, busy, lead);
  const leadBusy: boolean = lead && busy;
  const sameLeadEngine: boolean = leadBusy && changed.length > 0 && isSameLeadEngine(all, base, cur);
  const rawPending: PendingSwitchDisplay | null = describePendingSwitch(config?.pending_switch);
  const shownPendingLabel: string = rawPending ? (formatModelSentence(rawPending.label) || rawPending.label) : '';
  const pendingSwitch: PendingSwitchDisplay | null = rawPending && shownPendingLabel !== rawPending.label
    ? {
      ...rawPending,
      label: shownPendingLabel,
      text: rawPending.text.replace(rawPending.label, shownPendingLabel),
      shortText: rawPending.shortText.replace(rawPending.label, shownPendingLabel),
    }
    : rawPending;
  const box: PanelBox = {
    data,
    sel: cur,
    edit: (f) => setSel(f(data, cur)),
    ...(lead ? { fixedPlace: true } : {}),
  };
  const toggle = (): void => {
    if (!open) {
      setSel(null);
      setPhase('idle');
      setMessage('');
      setWhy(undefined);
    }
    setOpen(!open);
  };
  const forModel: boolean = why === 'model';
  const submitSwitch = (force?: boolean): void => {
    if (!topic || blocked || !changed.length) return;
    // 旧 Covey 原样；新 Covey 去掉 workspace、run_mode、仓库（不带 repos：话题照旧用 Covey 记下的仓库）
    const basePayload: SwitchPayload = switchPayload(all, cur) as unknown as SwitchPayload;
    const payload: SwitchPayload = peerUrl && basePayload.workspace
      ? { ...basePayload, workspace: rawPeerWorkspace(basePayload.workspace, peerObj) }
      : basePayload;
    const sendPayload: SwitchPayload = leadBusySubmitPayload(payload, lead, busy, force);
    const nextModel: LaunchModel | undefined = all.models.find((m: LaunchModel) => m.key === payload.model);
    const willWaitPending: boolean = leadBusy && (force === true || !isSameLeadEngine(all, base, cur));
    const pendingLabel: string = nextModel
      ? [nextModel.harness_title, nextModel.provider_name ?? '', formatModelName(nextModel.label) || nextModel.label].filter(Boolean).join(' · ')
      : payload.model;
    const opId: string = newOpId();
    const nowMs: number = Date.now();
    // 立即切换或同引擎热写时乐观切换底部配置栏；跨引擎延迟切或强停待停稳时仅挂待切提示，避免错误覆写现行运行模型
    pendingOps.upsert({
      opId,
      kind: 'switch',
      outboxKind: 'switch',
      topicKey: topic.key,
      phase: 'sending',
      message: '',
      createdAt: nowMs,
      updatedAt: nowMs,
      settled: false,
      intent: {
        type: 'switch',
        model: payload.model,
        effort: payload.effort ?? '',
        workMode: payload.work_mode ?? '',
        ...(payload.workspace !== undefined ? { workspace: payload.workspace } : {}),
        ...(payload.run_mode !== undefined ? { runMode: payload.run_mode } : {}),
        ...(payload.device !== undefined ? { device: payload.device } : {}),
        ...(nextModel ? {
          modelName: nextModel.label,
          harness: nextModel.harness,
          harnessTitle: nextModel.harness_title,
          ...(nextModel.provider_name ? { providerName: nextModel.provider_name } : {}),
        } : {}),
        ...(willWaitPending ? {
          pendingOnly: {
            label: pendingLabel,
            force: force === true,
            ...(config.pending_switch?.at !== undefined ? { prevAt: config.pending_switch.at } : {}),
          },
        } : {}),
      },
    });
    setPhase('idle');
    setMessage('');
    setSel(null);
    setOpen(false);
    void sendOp({ op_id: opId, kind: 'switch', topic_key: topic.key, payload: { ...sendPayload } }, qc).then((r: OpResult) => {
      if (r.phase === 'done') {
        toast.success(opWords('done', r.message || '已换配置'));
        return;
      }
      if (r.phase === 'timeout') {
        toast.message(`${AWAITING_CONFIRM_WORD}：换配置留在发件箱里，Covey 收到后会生效`);
        return;
      }
      toast.error(opWords(r.phase === 'unsent' ? 'unsent' : 'failed', r.message));
    });
  };
  const unchangedHint: string = lead
    ? (pendingSwitch
      ? '与当前配置一致，修改任意一项可替换当前待切目标'
      : `与当前配置一致，修改任意一项后可${leadBusy ? '切换' : '更换'}`)
    : forModel
      ? '与当前配置一致，选择其他模型后可更换'
      : '与当前配置一致，修改任意一项后可更换';
  const changedNames: string = changed.map((k: string) => FIELD_WORD[k] ?? k).join('、');
  const changedHint: string = leadBusy
    ? (sameLeadEngine
      ? `改了${changedNames}：下一轮直接生效，不打断当前轮`
      : `改了${changedNames}：跨引擎切换，本轮做完自动换或立即停下换`)
    : lead
      ? `改了${changedNames}：${leadNext()}`
      : `改了${changedNames}：下一条消息起生效${isRepoMode(all) ? '（更换模型会开启新会话）' : '（更换模型或工作区会开启新会话）'}`;
  const submitDisabled: boolean = !!blocked || !changed.length || phase === 'sending';
  const foot = (
    <div className={`cfg-foot${leadBusy ? ' is-dual' : ''}`}>
      <div className="cfg-note" data-testid="switch-note">
        {phase === 'failed' ? (
          <span className="bad" role="alert">{message}</span>
        ) : phase === 'sending' ? (
          <span>正在换…</span>
        ) : blocked ? (
          <span className={busy && !lead ? 'warn' : 'bad'}>{blocked}</span>
        ) : changed.length ? (
          <span>{changedHint}</span>
        ) : (
          <span>{unchangedHint}</span>
        )}
      </div>
      {leadBusy ? (
        <div className="cfg-acts" data-testid="switch-actions">
          <button type="button" className="btn sm txt cfg-cancel" onClick={() => setOpen(false)} disabled={phase === 'sending'}>取消</button>
          <button
            type="button"
            className="btn sm cfg-force-btn"
            onClick={() => submitSwitch(true)}
            disabled={submitDisabled}
            data-testid="switch-force"
          >
            停止本轮并切换
          </button>
          <button
            type="button"
            className="btn sm pri"
            onClick={() => submitSwitch(false)}
            disabled={submitDisabled}
            data-testid="switch-confirm"
          >
            下一轮生效
          </button>
        </div>
      ) : (
        <>
          <button type="button" className="btn sm" onClick={() => setOpen(false)} disabled={phase === 'sending'}>取消</button>
          <button
            type="button"
            className="btn sm pri"
            onClick={() => submitSwitch()}
            disabled={submitDisabled}
            data-testid="switch-confirm"
          >
            确认更换
          </button>
        </>
      )}
    </div>
  );
  const busyBarTone: string = pendingSwitch
    ? (pendingSwitch.force ? ' is-force' : ' is-defer')
    : lead
      ? ' is-lead-busy'
      : '';
  const busyBarText: string = lead
    ? (pendingSwitch
      ? pendingSwitch.text
      : '负责人正在处理当前轮，可直接切换配置')
    : '运行中暂不可换配置，请先停止当前任务';
  const popNode: React.ReactNode = open && paneActive ? (
    <>
      {sheet ? <div className="cfg-scrim" aria-hidden="true" onClick={() => phase !== 'sending' && setOpen(false)} /> : null}
      <div
        ref={popRef}
        className={`cfg-pop${sheet ? ' sheet' : place ? ' fixed' : ''}`}
        role="dialog"
        aria-modal={sheet ? 'true' : undefined}
        aria-label={forModel ? '换个模型' : lead ? '换负责人的配置' : '换配置'}
        style={!sheet && place ? ({ left: place.left, width: place.width, bottom: place.bottom, '--room': `${place.room}px` } as React.CSSProperties) : undefined}
      >
        <div className="cfg-head">
          <b>{forModel ? (lead ? '给负责人换个模型' : '换个模型') : lead ? '换负责人的配置' : '换配置'}</b>
          {nodeInfo?.isPeer ? <span className="cfg-node" data-testid="config-node-badge">{nodeInfo.label}</span> : null}
          <span className="t3">{forModel ? '其余配置不变' : leadBusy ? '运行中可切换' : '下一轮生效'}</span>
        </div>
        {busy || pendingSwitch ? (
          <div
            className={`cfg-busy-bar${busyBarTone}`}
            role="status"
            data-testid="config-busy-bar"
            data-pending-mode={pendingSwitch?.mode}
          >
            <span>{busyBarText}</span>
            {busy && onStop ? (
              <button type="button" className="btn sm" disabled={stopping} onClick={onStop} data-testid="config-stop-first">
                {stopping ? (stopLabel || '正在停…') : lead ? '停止当前轮' : '先停止再换'}
              </button>
            ) : null}
          </div>
        ) : null}
        <LaunchPanel box={box} className="flat" foot={foot} />
      </div>
    </>
  ) : null;
  const cfgSub: string = pendingSwitch
    ? pendingSwitch.text
    : busy
      ? (lead ? '运行中可切换' : '运行中暂不可换（点开可先停止）')
      : '';
  const btnTitle: string = `${pendingSwitch
    ? pendingSwitch.text
    : busy
      ? (lead ? '负责人运行中，点开可选下一轮生效或停止本轮并切换' : '运行中暂不可换配置，请先停止当前任务')
      : lead ? '更换负责人配置' : '更换话题配置'}${switchAwaiting ? `（${AWAITING_CONFIRM_WORD}）` : ''}`;
  const mobilePendingNode: React.ReactNode = !desktop && pendingSwitch && mobileNoticeSlot
    ? createPortal(
      <div
        className={`cfg-mpending is-${pendingSwitch.mode}`}
        role="status"
        data-testid="config-pending-note"
        data-pending-mode={pendingSwitch.mode}
        title={pendingSwitch.text}
      >
        {pendingSwitch.text}
      </div>,
      mobileNoticeSlot,
    )
    : null;
  return (
    <span className="cfg" ref={wrap}>
      <button
        type="button"
        className={`cfg-btn${open ? ' on' : ''}${busy ? ' is-busy' : ''}${pendingSwitch ? ` is-pending is-${pendingSwitch.mode}` : ''}`}
        onClick={toggle}
        aria-expanded={open}
        title={btnTitle}
        data-cfg-sub={cfgSub || undefined}
        data-testid="config-bar"
      >
        {desktop ? (
          <>
            {nodeInfo?.isPeer ? <span className="cfg-node" data-testid="config-node-badge">{nodeInfo.label}</span> : null}
            {/* 两段：放不下时先截“仓库 a、b / 工作区 x”，Harness 和模型名留全 */}
            <span className="cfg-tx" title={label}>
              {where && engine ? <span className="cfg-where">{where} · </span> : null}
              <span className="cfg-eng">{engine || where}</span>
            </span>
            {pendingSwitch ? (
              <span
                className={`cfg-pending-note is-${pendingSwitch.mode}`}
                data-testid="config-pending-note"
                data-pending-mode={pendingSwitch.mode}
                title={pendingSwitch.text}
              >
                {pendingSwitch.shortText}
              </span>
            ) : busy ? (
              <span className="cfg-busy-note" data-testid="config-busy-note">
                {lead ? '运行中可切换' : '运行中暂不可换'}
              </span>
            ) : null}
          </>
        ) : (
          <span className="cfg-short" data-testid="mobile-model-btn" title={btnTitle}>
            {shortLabel}
          </span>
        )}
        {open ? <ChevronUp strokeWidth={1.6} /> : <ChevronDown strokeWidth={1.6} />}
      </button>
      {mobilePendingNode}
      {sheet && popNode ? createPortal(popNode, portalRoot()) : popNode}
    </span>
  );
};
