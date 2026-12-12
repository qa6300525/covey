import React from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { LaunchModel, SettingsOption } from '@shared/api.interface';
import {
  harnessOptions,
  pickKind,
  modelOptions,
  onDevice,
  pickHarness,
  pickModel,
  pickProvider,
  pickWorkspace,
  providerOptions,
  remoteHarnessesOf,
  summaryTags,
  type LaunchBox,
  type LaunchNodeOption,
} from './launch';
import { isRepoMode } from './launchRepos';
import './settings.css';
import './launch.css';

/** 一个选项是只读文字，其余一律下拉（和设置页「配置」同一套，规则在 launch.ts 的 pickKind） */
const Pick: React.FC<{
  label: string;
  options: SettingsOption[];
  value: string;
  onPick: (v: string) => void;
  disabled?: (v: string) => string;
}> = ({ label, options, value, onPick, disabled }) => {
  const kind = pickKind(options);
  if (kind === 'one') return <span className="st-one" title={options[0]?.text ?? value}>{options[0]?.text ?? value}</span>;
  return (
    <select className="st-sel" title={options.find((o: SettingsOption) => o.value === value)?.text} value={value} aria-label={label} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onPick(e.target.value)}>
      {options.some((o: SettingsOption) => o.value === value) ? null : <option value={value}>{value}</option>}
      {options.map((o: SettingsOption) => (
        <option key={o.value} value={o.value} title={disabled?.(o.value) || o.text} disabled={!!disabled?.(o.value)}>{o.text}</option>
      ))}
    </select>
  );
};

/** 面板只用到的那几样：开新话题的 LaunchBox 是，话题页换配置（v20）也拼得出。
 *  fixedPlace（v36，负责人的换配置）：不画工作区、运行方式两行，选择里照带原值（负责人留在它读的地方）。
 *  T985 起新 Covey 的面板只有 Harness、供应商、模型、思考预算（和工作模式）：不选仓库（话题从主目录开工，用到哪个由 Covey 记下），
 *  也不选执行设备（D2Y4T）；旧 Covey（推了 workspaces）照旧多工作区、运行方式两行 */
export type PanelBox = Pick<LaunchBox, 'data' | 'sel' | 'edit'> & {
  fixedPlace?: boolean;
  executionBlocked?: string;
  nodes?: LaunchNodeOption[];
  selectedNodeKey?: string;
  selectNode?: (peerUrl: string | null) => void;
};

/** 配置面板：飞书启动卡的各行，A 版展开时、B 版一直在；话题页换配置也用它（v20） */
export const LaunchPanel: React.FC<{ box: PanelBox; className?: string; foot?: React.ReactNode }> = ({ box, className, foot }) => {
  const { data, sel } = box;
  const m: LaunchModel | undefined = data.models.find((x: LaunchModel) => x.key === sel.model);
  const modes: SettingsOption[] = (m?.work_modes ?? []).map((v: string) => ({ value: v, text: m?.work_mode_texts?.[v] ?? v }));
  const device: boolean = onDevice(data, sel);
  // compat(旧的新话题面板，L3)：推 workspaces、run_modes 的旧 Covey 照旧多工作区、运行方式两行；retire when 在用的 Covey 都报到 ≥ v43（版本握手），再预告一个版本后删
  // 旧 Covey 的工作区、运行方式两行：新 Covey 不推本地 workspaces，负责人的换配置也不画；仅有 exec_node 远端执行目标时单独展示执行位置切换
  const place: boolean = !box.fixedPlace && !isRepoMode(data);
  const allWorkspaces = data.workspaces ?? [];
  const remoteWorkspaces = allWorkspaces.filter((w) => Boolean(w.exec_node));
  const localWorkspaces = allWorkspaces.filter((w) => !w.exec_node);
  const nodeChoices: LaunchNodeOption[] = box.nodes ?? [];
  const hasNodePicker: boolean = !box.fixedPlace && !!box.selectNode && nodeChoices.some((n) => n.isPeer);
  const selectedNodeKey: string = box.selectedNodeKey ?? 'local';
  const hasRemoteExec: boolean = !box.fixedPlace && remoteWorkspaces.length > 0;
  const curWs = allWorkspaces.find((w) => w.name === (sel.workspace ?? ''));
  const curIsRemote: boolean = Boolean(curWs?.exec_node);
  const allowedRemote: string[] = curIsRemote ? remoteHarnessesOf(curWs) : [];
  const filteredWorkspaces = hasRemoteExec
    ? (curIsRemote ? remoteWorkspaces : localWorkspaces)
    : allWorkspaces;
  const switchExecLocation = (remote: boolean): void => {
    if (!remote) {
      const firstLocal = localWorkspaces[0];
      if (firstLocal) box.edit((d, s) => pickWorkspace(d, s, firstLocal.name));
      else box.edit((_d, s) => ({ ...s, workspace: '' }));
      return;
    }
    const firstRemote = remoteWorkspaces[0];
    if (firstRemote) box.edit((d, s) => pickWorkspace(d, s, firstRemote.name));
  };
  const row = (label: string, body: React.ReactNode, note?: string): React.ReactNode => (
    <div className={`lx-r st-cell${['模型', '工作区'].includes(label) ? ' wd' : ''}`}>
      <div className="lx-l st-l">{label}</div>
      <div className="lx-c">
        {body}
        {note ? <div className="lx-n">{note}</div> : null}
      </div>
    </div>
  );
  return (
    <div className={`lx-panel${className ? ` ${className}` : ''}`}>
      {/* 模型那一组：Harness、供应商、模型、思考预算，模型有的话再加工作模式（换个模型只要改这一组） */}
      <div className="st-gr cfg">
        {row('Harness', <Pick label="Harness" options={harnessOptions(data)} value={m?.harness ?? ''} onPick={(v: string) => box.edit((d, s) => pickHarness(d, s, v))} disabled={curIsRemote ? (v: string) => (!allowedRemote.includes(v) ? `远端 · ${curWs?.exec_node} 不支持此 Harness` : '') : undefined} />)}
        {row('供应商', <Pick label="供应商" options={providerOptions(data, m?.harness ?? '')} value={m?.provider ?? ''} onPick={(v: string) => box.edit((d, s) => pickProvider(d, s, v))} />)}
        {row('模型', <Pick label="模型" options={modelOptions(data, m?.harness ?? '', m?.provider ?? '')} value={sel.model} onPick={(v: string) => box.edit((d, s) => pickModel(d, s, v))} />)}
        {row('思考预算', <Pick label="思考预算" options={m?.budgets ?? []} value={sel.effort} onPick={(v: string) => box.edit((_d, s) => ({ ...s, effort: v }))} />)}
        {modes.length ? row('工作模式', <Pick label="工作模式" options={modes} value={sel.work_mode} onPick={(v: string) => box.edit((_d, s) => ({ ...s, work_mode: v }))} />) : null}
      </div>
      {hasNodePicker || hasRemoteExec || place ? (
        <div className="st-gr cfg">
          {hasNodePicker
            ? row(
                '机器节点',
                <div className="lx-switch" role="radiogroup" aria-label="机器节点" data-testid="launch-node-picker">
                  {nodeChoices.map((n) => (
                    <button
                      key={n.key}
                      type="button"
                      role="radio"
                      aria-checked={n.key === selectedNodeKey}
                      className={n.key === selectedNodeKey ? 'on' : ''}
                      title={n.statusDetail}
                      onClick={() => box.selectNode?.(n.peerUrl)}
                    >
                      {n.label}{n.online ? '' : `（${n.statusLabel}）`}
                    </button>
                  ))}
                </div>,
                box.executionBlocked,
              )
            : null}
          {hasRemoteExec
            ? row(
                '执行位置',
                <div className="lx-switch" role="radiogroup" aria-label="执行位置">
                  <button type="button" role="radio" aria-checked={!curIsRemote} className={!curIsRemote ? 'on' : ''} onClick={() => switchExecLocation(false)}>本机</button>
                  {remoteWorkspaces.map((w) => {
                    const online = w.exec_online === true;
                    const suffix = w.exec_online === false ? '（离线）' : w.exec_online === undefined ? '（状态未确认）' : '';
                    return (
                      <button
                        key={w.name}
                        type="button"
                        role="radio"
                        aria-checked={sel.workspace === w.name}
                        className={sel.workspace === w.name ? 'on' : ''}
                        disabled={!online}
                        title={online ? undefined : `远端 · ${w.exec_node} ${w.exec_online === false ? '已离线，请启动执行端' : '状态未确认'}`}
                        onClick={() => box.edit((d, s) => pickWorkspace(d, s, w.name))}
                      >
                        远端 · {w.exec_node}{w.name !== w.exec_node ? ` / ${w.name}` : ''}{suffix}
                      </button>
                    );
                  })}
                </div>,
                box.executionBlocked || (curIsRemote && m?.harness === 'claude' ? '远端执行话题不支持回退一步（文件快照仅追踪本机改动）' : undefined),
              )
            : null}
          {place ? row(
            '工作区',
            <Pick
              label="工作区"
              options={filteredWorkspaces.map((w) => ({
                value: w.name,
                text: w.exec_node ? `${w.name}（远端 · ${w.exec_node}）` : w.device ? `${w.name}（${w.device}）` : w.name,
              }))}
              value={sel.workspace ?? ''}
              onPick={(v: string) => box.edit((d, s) => pickWorkspace(d, s, v))}
            />,
          ) : null}
          {place ? row(
            '运行方式',
            <Pick label="运行方式" options={data.run_modes ?? []} value={device ? 'direct' : (sel.run_mode ?? '')} onPick={(v: string) => box.edit((_d, s) => ({ ...s, run_mode: v }))} disabled={(v: string) => (device && v === 'worktree' ? '设备上只能原目录' : '')} />,
            device ? '设备上只能原目录' : undefined,
          ) : null}
        </div>
      ) : null}
      {foot}
    </div>
  );
};

/** 输入框上沿一行：左边“交给管家 / 开新话题”，开新话题时是当前选择的小标签和“调整” */
export const LaunchLine: React.FC<{ box: LaunchBox }> = ({ box }) => {
  const fresh: boolean = box.mode === 'new';
  return (
    <div className={`lx-line${fresh && box.open ? ' open' : ''}`}>
      <div className="lx-switch" role="radiogroup" aria-label="这句话交给谁">
        <button type="button" role="radio" aria-checked={!fresh} className={fresh ? '' : 'on'} onClick={() => box.setMode('butler')}>交给管家</button>
        <button type="button" role="radio" aria-checked={fresh} className={fresh ? 'on' : ''} onClick={() => box.setMode('new')}>开新话题</button>
      </div>
      {fresh ? (
        <>
          <div className="lx-tags">
            {summaryTags(box.data, box.sel).map((t: string, i: number) => (
              <span className="lx-tag" key={`${i}-${t}`}>{t}</span>
            ))}
          </div>
          <button type="button" className="lx-edit" aria-expanded={box.open} onClick={() => box.setOpen(!box.open)}>
            {box.open ? '收起' : '调整'}
            {box.open ? <ChevronUp /> : <ChevronDown />}
          </button>
        </>
      ) : null}
    </div>
  );
};

/** 发出后的一行：独立 worktree 的提示、回执、失败原因 */
export const LaunchNote: React.FC<{ box: LaunchBox }> = ({ box }) => {
  const worktree: boolean = !isRepoMode(box.data) && box.sel.run_mode === 'worktree' && !onDevice(box.data, box.sel);
  return (
    <>
      {worktree ? <div className="lx-hint">独立 worktree 需在飞书启动卡中创建</div> : null}
      {box.phase === 'sending' ? <div className="lx-hint">正在开话题…</div> : null}
      {box.phase === 'failed' ? <div className="lx-hint bad" role="alert">{box.message}</div> : null}
      {box.phase === 'late' ? <div className="lx-hint" role="status">{box.message}</div> : null}
      {box.phase === 'done' && box.message ? <div className="lx-hint" role="status">{box.message}</div> : null}
    </>
  );
};
