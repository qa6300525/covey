/**
 * 话题页换配置（Covey 数据约定 v20，T616）的纯函数：面板的初值、和话题现在的配置比有没有变化、什么情况网页上换不了。
 * v36 起专项负责人也能换（同飞书专项卡上的「换配置」）：只列能当负责人的模型（bridge_tools），不换工作区和运行方式。
 * 不碰 DOM、不引别的模块（只有类型）：防回归 scripts/switch-config.test.mjs。
 */
import type { LaunchData, LaunchModel, LaunchPreselect, PendingSwitchInfo, SwitchPayload, TopicConfig } from '@shared/api.interface';

// compat(旧的新话题面板，L3)：推 workspaces、run_modes 的旧 Covey 照旧多工作区、运行方式两行；retire when 在用的 Covey 都报到 ≥ v43（版本握手），再预告一个版本后删
/* 不引 launchRepos（本文件的单测不带路径别名，只能引类型）：新 Covey 判定在这里留一份，规则同 launchRepos.ts */
const isRepoMode = (d: LaunchData): boolean => !d.workspaces;

/** 换配置的选择：和话题的配置同一套键。T985 起不再有 repos：网页换配置不选仓库，话题用到的仓库由 Covey 在后台记下 */
export type SwitchSel = LaunchPreselect;

export const SWITCH_FIELDS = ['model', 'effort', 'work_mode', 'workspace', 'run_mode', 'device'] as const;

/** 负责人只能用的模型说不过去时的那句（同 Covey app/project/lead_harness.py 的 CANNOT_LEAD） */
export const LEAD_ONLY = '负责人仅支持可调用内置工具的模型';

/** 面板的初值：话题的配置，补成这个模型能选的（预算不在列表里取 start_budget，工作模式不在取第一个）。
 *  模型不在目录里（目录变了）原样留着：面板上那一行显示原值，要重选模型才能确认 */
export function fromConfig(d: LaunchData, c: TopicConfig): SwitchSel {
  const { pending_switch: _pending, ...base } = c;
  void _pending;
  const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === base.model);
  if (!m) return { ...base };
  const effort: string = m.budgets.some((b) => b.value === base.effort) ? base.effort : m.start_budget;
  const work_mode: string = m.work_modes.includes(base.work_mode) ? base.work_mode : (m.work_modes[0] ?? '');
  return { ...base, effort, work_mode };
}

/** 负责人的面板用的目录（v36）：只留能当负责人的模型（bridge_tools）；Harness、供应商、模型几行和联动都从它出 */
export function leadData(d: LaunchData): LaunchData {
  return { ...d, models: d.models.filter((m: LaunchModel) => m.bridge_tools === true) };
}

/** 和话题现在的配置比，哪几项变了（比的是补过的初值，所以只是补齐不算变化） */
export function changedFields(base: SwitchSel, sel: SwitchSel): string[] {
  return SWITCH_FIELDS.filter((k) => (base[k] ?? '') !== (sel[k] ?? ''));
}

/** 网页上不能确认的原因；能确认返回 ''。running：话题在做或排队。
 *  lead（专项负责人）：运行中支持不打断当前轮（下一轮生效）或停止本轮并切换；模型要能当负责人；工作区和运行方式面板上不画，不查 worktree */
export function switchBlock(d: LaunchData, base: SwitchSel, sel: SwitchSel, running: boolean, lead = false): string {
  if (running && !lead) return '运行中暂不可切换，请先停止';
  const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === sel.model);
  if (!m) return '当前模型已不在可选列表中，请重新选择';
  if (lead && m.bridge_tools !== true) return LEAD_ONLY;
  if (!changedFields(base, sel).length) return '';
  if (lead) return '';
  const ws = (d.workspaces ?? []).find((w) => w.name === sel.workspace);
  if (ws?.exec_node) {
    const allowed = Array.isArray(ws.harnesses) ? ws.harnesses : ['agy', 'claude', 'codex'];
    if (!allowed.includes(m.harness)) {
      if (!allowed.length) {
        return `远端执行 ${ws.exec_node} 当前没有可用的 Harness（请检查 exec_targets.json 配置）`;
      }
      return `远端执行 ${ws.exec_node} 暂不支持 ${m.harness_title}，请改选支持远端执行的 Harness`;
    }
  }
  // 原地回到话题现在的 worktree 不用新建；换工作区或从原目录换过去都要新建，只有飞书的换配置卡能建
  // 只有旧 Covey（有 workspaces、run_mode）才有这条；新 Covey 没有运行方式
  if (!isRepoMode(d) && sel.run_mode === 'worktree' && !(base.run_mode === 'worktree' && base.workspace === sel.workspace)) {
    return '新建独立 worktree 需在飞书端操作';
  }
  return '';
}

/** 负责人待切换配置在配置栏与弹窗里的展示口径 */
export interface PendingSwitchDisplay {
  label: string;
  /** true：已请当前轮停下（含旧版未推 force 时的默认口径）；false：不打断当前轮，做完再换 */
  force: boolean;
  mode: 'force' | 'defer';
  text: string;
  /** 桌面与分屏配置栏用的紧凑提示，把空间优先留给目标模型名 */
  shortText: string;
}

/** 按 config.pending_switch.force 区分“停稳后将切换为 XXX”和“本轮做完后切换为 XXX”；无有效待切返回 null */
export function describePendingSwitch(pending: PendingSwitchInfo | undefined): PendingSwitchDisplay | null {
  const label: string = pending?.label?.trim() ?? '';
  if (!label) return null;
  const force: boolean = pending?.force !== false;
  return {
    label,
    force,
    mode: force ? 'force' : 'defer',
    text: force ? `停稳后将切换为 ${label}` : `本轮做完后切换为 ${label}`,
    shortText: force ? `停稳切到 ${label}` : `下轮切到 ${label}`,
  };
}

/** 负责人运行中选「下一轮生效」时，是否仍在同一 Harness 与同一工作模式下（后端热写下一轮配置，不停当前轮也不挂待切） */
export function isSameLeadEngine(d: LaunchData, base: SwitchSel, sel: SwitchSel): boolean {
  const cur: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === base.model);
  const next: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === sel.model);
  if (!cur || !next) return false;
  return cur.harness === next.harness && (base.work_mode ?? '') === (sel.work_mode ?? '');
}

/** 组装 switch 发件负载：仅负责人运行中携带布尔 force（true 停止本轮并切换，false 下一轮生效），普通话题与空闲负责人不带 */
export function leadBusySubmitPayload(basePayload: SwitchPayload, lead: boolean, busy: boolean, force?: boolean): SwitchPayload {
  if (!lead || !busy) return basePayload;
  return { ...basePayload, force: force === true };
}
