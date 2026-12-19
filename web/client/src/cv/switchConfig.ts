/**
 * 话题页换配置（Covey 数据约定 v20，T616）的纯函数：面板的初值、和话题现在的配置比有没有变化、什么情况网页上换不了。
 * v36 起专项负责人也能换（同飞书专项卡上的「换配置」）：只列能当负责人的模型（bridge_tools），不换工作区和运行方式。
 * 不碰 DOM、不引别的模块（只有类型）：防回归 scripts/switch-config.test.mjs。
 */
import type { LaunchData, LaunchModel, LaunchPreselect, TopicConfig } from '@shared/api.interface';

export type SwitchSel = LaunchPreselect;

export const SWITCH_FIELDS = ['model', 'effort', 'work_mode', 'workspace', 'run_mode', 'redaction'] as const;

/** 负责人只能用的模型说不过去时的那句（同 Covey app/lead_harness.py 的 CANNOT_LEAD） */
export const LEAD_ONLY = '负责人只能用能接 Bridge 工具的模型（和管家能选的一样）';
/** 管家只能用的模型说不过去时的那句（同 Covey app/web_switch.py 的 BUTLER_CANNOT） */
export const BUTLER_ONLY = '管家只能用能接 Bridge 工具的模型（和负责人能选的一样）';

export type SwitchRole = boolean | 'lead' | 'butler';

/** 面板的初值：话题的配置，补成这个模型能选的（预算不在列表里取 start_budget，工作模式不在取第一个，不能脱敏的模型脱敏视为 off）。
 *  模型不在目录里（目录变了）原样留着：面板上那一行显示原值，要重选模型才能确认 */
export function fromConfig(d: LaunchData, c: TopicConfig): SwitchSel {
  const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === c.model);
  if (!m) return { ...c };
  const effort: string = m.budgets.some((b) => b.value === c.effort) ? c.effort : m.start_budget;
  const work_mode: string = m.work_modes.includes(c.work_mode) ? c.work_mode : (m.work_modes[0] ?? '');
  return { ...c, effort, work_mode, redaction: m.redaction ? c.redaction : 'off' };
}

/** 负责人的面板用的目录（v36）：只留能当负责人的模型（bridge_tools）；Harness、供应商、模型几行和联动都从它出 */
export function leadData(d: LaunchData): LaunchData {
  return { ...d, models: d.models.filter((m: LaunchModel) => m.bridge_tools === true) };
}

/** 管家的面板用的目录：只留能接 Bridge 工具的模型（bridge_tools），隐藏工作模式与脱敏（与设置页「管家」共用 Harness/模型/思考预算） */
export function butlerData(d: LaunchData): LaunchData {
  return {
    ...d,
    models: d.models
      .filter((m: LaunchModel) => m.bridge_tools === true)
      .map((m: LaunchModel) => ({ ...m, work_modes: [], redaction: false })),
  };
}

/** 和话题现在的配置比，哪几项变了（比的是补过的初值，所以只是补齐不算变化） */
export function changedFields(base: SwitchSel, sel: SwitchSel): string[] {
  return SWITCH_FIELDS.filter((k) => (base[k] ?? '') !== (sel[k] ?? ''));
}

/** 网页上不能确认的原因；能确认返回 ''。running：话题在做或排队。
 *  lead（v36，专项负责人）：在做时等它做完（它没有任务卡可停）；模型要能当负责人；工作区和运行方式面板上不画，不查 worktree。
 *  lead === 'butler'（管家）：运行中也允许切换（同步到设置页，下一轮生效，不中断当前轮）；仅限 bridge_tools 模型。 */
export function switchBlock(d: LaunchData, base: SwitchSel, sel: SwitchSel, running: boolean, lead: SwitchRole = false): string {
  const isButler: boolean = lead === 'butler';
  const isLead: boolean = lead === true || lead === 'lead';
  if (running && !isButler) return isLead ? '负责人在做时不能换，请先停止' : '在做时不能换，先停止';
  const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === sel.model);
  if (!m) return '这个模型已不在可选目录里，请重选模型';
  if ((isLead || isButler) && m.bridge_tools !== true) return isButler ? BUTLER_ONLY : LEAD_ONLY;
  if (!changedFields(base, sel).length) return '';
  if (isLead || isButler) return '';
  const ws = d.workspaces.find((w) => w.name === sel.workspace);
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
  if (sel.run_mode === 'worktree' && !(base.run_mode === 'worktree' && base.workspace === sel.workspace)) {
    return '新建独立 worktree 要在飞书的换配置卡上做';
  }
  return '';
}

/** 负责人运行中两态切换（next_turn / stop_and_switch）的校验：忽略运行态阻塞，仅校验模型目录与 bridge_tools 能力。 */
export function leadRunningBlock(d: LaunchData, base: SwitchSel, sel: SwitchSel): string {
  const m: LaunchModel | undefined = d.models.find((x: LaunchModel) => x.key === sel.model);
  if (!m) return '这个模型已不在可选目录里，请重选模型';
  if (m.bridge_tools !== true) return LEAD_ONLY;
  if (!changedFields(base, sel).length) return '';
  return '';
}

/** 负责人运行中是否可触发「下一轮生效 / 停止本轮并切换」两态提交。 */
export function canLeadRunningSwitch(d: LaunchData, base: SwitchSel, sel: SwitchSel, busy: boolean, lead: boolean): boolean {
  if (!lead || !busy) return false;
  if (!changedFields(base, sel).length) return false;
  return leadRunningBlock(d, base, sel) === '';
}

/** v63：普通话题运行中原子「停并换模型」（stop_and_switch）的校验：忽略运行态阻塞，仅校模型目录/远端工作区/worktree 限制。 */
export function topicRunningBlock(d: LaunchData, base: SwitchSel, sel: SwitchSel): string {
  return switchBlock(d, base, sel, false, false);
}

/** v63：普通话题运行中是否可直接触发原子「停并换模型」一键切换。 */
export function canTopicRunningSwitch(d: LaunchData, base: SwitchSel, sel: SwitchSel, busy: boolean, lead: SwitchRole): boolean {
  if (lead || !busy) return false;
  if (!changedFields(base, sel).length) return false;
  return topicRunningBlock(d, base, sel) === '';
}
