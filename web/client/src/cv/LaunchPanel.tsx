import React, { useMemo, useState } from 'react';
import { Activity, ChevronDown, ChevronUp, Loader2, Server } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type { LaunchModel, LaunchWorkspace, ModelHealthBadge, SettingsOption } from '@shared/api.interface';
import { displayWorkspaceForNode } from '@client/src/api/peer';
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
  remoteExecNodes,
  remoteHarnessesOf,
  summaryTags,
  workspacesForExecNode,
  type LaunchBox,
  type LaunchNodeOption,
} from './launch';
import { opWords } from './opWords';
import { sendOp, type OpResult } from './sendOp';
import { launchPlaceHint } from './workspaceView';
import './settings.css';
import './launch.css';
import './picker.css';

/** 面板只用到的那几样：开新话题的 LaunchBox 是，话题页换配置（v20）也拼得出。
 *  fixedPlace（v36，负责人的换配置）：不画工作区、运行方式两行，选择里照带原值（负责人留在它读的地方） */
export type PanelBox = Pick<LaunchBox, 'data' | 'sel' | 'edit' | 'setRedaction' | 'peerUrl'> & {
  fixedPlace?: boolean;
  phase?: LaunchBox['phase'];
  nodes?: LaunchNodeOption[];
  selectedNodeKey?: string;
  selectedNodeLabel?: string;
  selectNode?: (peerUrl: string | null) => void;
  activeWorkspaces?: LaunchWorkspace[];
  nodeHint?: string;
};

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

export const LaunchProject: React.FC<{ box: LaunchBox }> = ({ box }) => {
  const independent = box.sel.run_mode === 'worktree' && !onDevice(box.data, box.sel);
  const node = box.activeWorkspaces.find((w) => w.name === box.sel.workspace)?.exec_node;
  const hint = launchPlaceHint(box.project, box.sel.workspace, box.inherited, independent);
  return (
    <div className="lx-project">
      {box.projects.length || box.projectKey ? (
        <>
          <span className="mp-label">所属专项</span>
          <CustomSelect
            label="所属专项"
            searchable
            searchPlaceholder="搜索专项…"
            options={[
              { value: '', text: '普通话题（不加入专项）' },
              ...box.projects.map((p) => ({ value: p.key, text: p.title })),
            ]}
            value={box.projectKey}
            onPick={box.selectProject}
            disabled={box.phase === 'sending'}
          />
        </>
      ) : null}
      <div className="lx-place-hint" role="status">
        {node ? `远端 · ${node} · ${hint} · 仅原目录` : hint}
        {box.project ? ' · 开好后收进专项' : null}
      </div>
    </div>
  );
};

/** 配置面板：自定义分段 Harness/预算 + 带可用性标签与一键探活的模型选择器 */
export const LaunchPanel: React.FC<{ box: PanelBox; className?: string; foot?: React.ReactNode }> = ({ box, className, foot }) => {
  // 面板开着（挂着）时设置每 10 秒取一次：模型可用的小绿点、测一下的结果在里面
  useSettings(true);
  usePeerSettings(!!box.peerUrl, box.peerUrl);
  const { data, sel } = box;
  const launch = 'projectKey' in box ? box as LaunchBox : null;
  const [advanced, setAdvanced] = useState(false);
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
  const nodeChoices: LaunchNodeOption[] = box.nodes ?? [];
  const hasNodePicker: boolean = place && !!box.selectNode && nodeChoices.length > 0 &&
    (nodeChoices.some((n) => n.isPeer) || !data.workspaces.some((w) => w.exec_node));
  const selectedNodeKey: string = box.selectedNodeKey ?? (box.peerUrl ?? 'local');
  const selectedNode: LaunchNodeOption | undefined = nodeChoices.find((n) => n.key === selectedNodeKey);
  const workspaceList: LaunchWorkspace[] = box.activeWorkspaces ?? data.workspaces;
  const remoteGroups = useMemo(() => remoteExecNodes(workspaceList), [workspaceList]);
  const current = workspaceList.find((w) => w.name === sel.workspace);
  const allowedRemote = current?.exec_node ? remoteHarnessesOf(current) : [];
  const unsupportedHarnesses = current?.exec_node
    ? harnesses.filter((h) => !allowedRemote.includes(h.value)).map((h) => h.text)
    : [];
  const local = useMemo(() => workspacesForExecNode(workspaceList, undefined), [workspaceList]);
  const localDefault = local.find((w) => w.name === data.preselect.workspace) ?? local[0];
  const chooseWorkspace = launch?.chooseWorkspace ?? ((name: string) => box.edit((d, s) => pickWorkspace(d, s, name)));
  const activePlaceWorkspaces = useMemo(
    () => workspacesForExecNode(workspaceList, current?.exec_node),
    [workspaceList, current?.exec_node],
  );
  const workspaceOptions: CustomSelectOption[] = useMemo(
    () =>
      activePlaceWorkspaces.map((w) => {
        if (current?.exec_node) {
          const isDefaultRoot = w.name === current.exec_node && activePlaceWorkspaces.length > 1;
          return {
            value: w.name,
            text: isDefaultRoot ? `${w.name}（默认目录）` : w.name,
          };
        }
        const cleanName = selectedNode?.isPeer
          ? displayWorkspaceForNode(w.name, { isPeer: true, label: selectedNode.shortLabel })
          : w.name;
        return {
          value: w.name,
          text: w.device ? `${cleanName}（${w.device}）` : cleanName,
        };
      }),
    [activePlaceWorkspaces, current?.exec_node, selectedNode?.isPeer, selectedNode?.shortLabel],
  );
  const nodeHealthOf = (n: LaunchNodeOption): ModelHealthBadge =>
    n.online
      ? { state: 'healthy', label: n.statusLabel, detail: n.statusDetail }
      : { state: 'cooldown', label: n.statusLabel, detail: n.statusDetail };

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
        {launch && !className ? <LaunchProject box={launch} /> : null}
        {/* 机器节点选择（新建会话时展示主节点与全部已接入副节点及其在线状态） */}
        {hasNodePicker ? (
          <div className="mp-row">
            <div className="mp-field grow">
              <span className="mp-label">机器节点</span>
              {nodeChoices.length <= 4 ? (
                <div className="mp-seg mp-place-options" role="radiogroup" aria-label="机器节点" data-testid="launch-node-picker">
                  {nodeChoices.map((n: LaunchNodeOption) => {
                    const on = n.key === selectedNodeKey;
                    return (
                      <button
                        key={n.key}
                        type="button"
                        role="radio"
                        aria-checked={on}
                        disabled={box.phase === 'sending'}
                        className={`mp-seg-btn mp-node-btn${on ? ' on' : ''}${n.online ? '' : ' off'}`}
                        title={n.statusDetail}
                        onClick={() => box.selectNode?.(n.peerUrl)}
                      >
                        <span className={`mp-node-dot ${n.state}`} aria-hidden="true" />
                        <Server className="mp-node-ico" aria-hidden="true" />
                        <span>{n.label}</span>
                        <span className={`mp-node-st ${n.state}`}>{n.statusLabel}</span>
                      </button>
                    );
                  })}
                </div>
              ) : (
                <CustomSelect
                  label="机器节点"
                  compact
                  searchable
                  searchPlaceholder="搜索机器节点…"
                  showHealthDot
                  disabled={box.phase === 'sending'}
                  options={nodeChoices.map((n: LaunchNodeOption) => ({
                    value: n.key,
                    text: n.label,
                    sub: n.statusDetail,
                    health: nodeHealthOf(n),
                  }))}
                  value={selectedNodeKey}
                  onPick={(v: string) => {
                    const target = nodeChoices.find((n) => n.key === v);
                    if (target) box.selectNode?.(target.peerUrl);
                  }}
                />
              )}
            </div>
          </div>
        ) : null}
        {hasNodePicker && box.nodeHint ? (
          <div className="mp-node-hint" role="status">{box.nodeHint}</div>
        ) : null}
        {place && !hasNodePicker && box.peerUrl && box.selectNode && (
          <div className="mp-node-hint" role="status">
            原机器已退出新建列表。请重新选择执行位置。
            <button type="button" className="btn" onClick={() => box.selectNode?.(null)}>返回本机</button>
          </div>
        )}

        {place && remoteGroups.length > 0 ? (
          <div className="mp-row mp-exec">
            <div className="mp-field grow">
              <span className="mp-label">执行位置</span>
              <div className="mp-seg mp-place-options" role="radiogroup" aria-label="执行位置">
                {localDefault && (
                  <button type="button" role="radio" aria-checked={!current?.exec_node}
                    className={`mp-seg-btn${!current?.exec_node ? ' on' : ''}`}
                    disabled={box.phase === 'sending'}
                    onClick={() => { if (current?.exec_node) chooseWorkspace(localDefault.name); }}>
                    {selectedNode?.isPeer ? selectedNode.shortLabel : '本机'}
                  </button>
                )}
                {remoteGroups.map((g) => {
                  const active = current?.exec_node === g.node;
                  return (
                    <button key={g.node} type="button" role="radio" aria-checked={active}
                      className={`mp-seg-btn${active ? ' on' : ''}`}
                      disabled={box.phase === 'sending' || !g.online}
                      onClick={() => { if (!active) chooseWorkspace(g.defaultWorkspace.name); }}>
                      远端 · {g.node}
                      {g.online === false ? '（离线）' : !g.online ? '（状态未知）' : ''}
                    </button>
                  );
                })}
              </div>
            </div>
            {current?.exec_node && (
              <div className="mp-exec-note" role="status">
                模型在{selectedNode?.shortLabel ?? '主节点'}，文件读写和命令在 <strong>{current.exec_node}</strong>
                {current.name !== current.exec_node ? `（工作目录：${current.name}）` : ''}。
                {!allowedRemote.length
                  ? '当前没有可用的 Harness（请检查 exec_targets.json 配置）。'
                  : unsupportedHarnesses.length > 0
                    ? `当前暂不支持 ${unsupportedHarnesses.join(' / ')}。`
                    : ''}
                {harness === 'claude' ? '远端执行暂不支持 Claude Code「回退一步」（文件快照仅追踪本机改动）。' : ''}
              </div>
            )}
          </div>
        ) : null}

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
                  const remoteAllowed = !current?.exec_node || allowedRemote.includes(h.value);
                  return (
                    <button
                      key={h.value}
                      type="button"
                      role="radio"
                      aria-checked={on}
                      className={`mp-seg-btn${on ? ' on' : ''}`}
                      disabled={!remoteAllowed}
                      title={!remoteAllowed ? `远端执行 ${current?.exec_node} 暂不支持 ${h.text}` : undefined}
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

        {launch ? (
          <button type="button" className="lx-advanced" aria-expanded={advanced} onClick={() => setAdvanced(!advanced)}>
            高级设置
            <span>{current?.exec_node ? '工作目录 · 仅原目录' : '工作区与运行方式'}</span>
            {advanced ? <ChevronUp size={15} /> : <ChevronDown size={15} />}
          </button>
        ) : null}
        {place && (!launch || advanced) ? (
          <div className="mp-extras" data-testid="launch-place">
            {place && workspaceOptions.length > 0 ? (
              <div className="mp-extra-item">
                <span className="mp-label">{current?.exec_node ? '工作目录' : '工作区'}</span>
                <CustomSelect
                  label={current?.exec_node ? '工作目录' : '工作区'}
                  compact
                  searchable
                  searchPlaceholder={current?.exec_node ? '搜索远端工作目录…' : '搜索工作区…'}
                  options={workspaceOptions}
                  value={sel.workspace}
                  onPick={chooseWorkspace}
                />
              </div>
            ) : null}
            {place && !current?.exec_node ? (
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
            {launch && !current?.exec_node ? (
              <button type="button" className="lx-restore" onClick={launch.restorePlace}>恢复默认</button>
            ) : null}
          </div>
        ) : null}
        {modes.length || m?.redaction ? (
          <div className="mp-extras">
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
  useSettings(fresh && !box.open && box.activeWorkspaces.some((w) => w.name === box.sel.workspace && !!w.exec_node));
  return (
    <div className="lx-line">
      <div className="lx-switch" role="radiogroup" aria-label="这句话交给谁">
        <button type="button" role="radio" aria-checked={!fresh} className={fresh ? '' : 'on'} onClick={() => box.setMode('butler')}>交给管家</button>
        <button type="button" role="radio" aria-checked={fresh} className={fresh ? 'on' : ''} onClick={() => box.setMode('new')}>开新话题</button>
      </div>
      {fresh ? (
        <>
          <div className="lx-tags">
            {box.project ? <span className="lx-tag">{box.project.title}</span> : null}
            {summaryTags(box.data, box.sel, box.selectedNodeLabel).map((t: string, i: number) => (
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
      {box.phase === 'sending' ? <div className="lx-hint">{box.message || (box.project ? '正在开话题，请留在本页等待收进专项…' : '正在开话题…')}</div> : null}
      {box.executionBlocked && <div className="lx-hint bad" role="status">{box.executionBlocked}</div>}
      {box.phase === 'failed' ? <div className="lx-hint bad" role="alert">{box.message}</div> : null}
      {box.phase === 'late' ? <div className="lx-hint" role="status">{box.message}</div> : null}
      {box.phase === 'done' && box.message ? <div className="lx-hint" role="status">{box.message}</div> : null}
    </>
  );
};
