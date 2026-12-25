import type { LaunchWorkspace, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnRanWith } from '@shared/api.interface';

// 不扩展网页传输协议。老快照缺失可选信息时，保留已有的仓名。
function field(record: unknown, key: string): unknown {
  return record && typeof record === 'object' ? (record as Record<string, unknown>)[key] : undefined;
}
function word(record: unknown, key: string): string {
  const value = field(record, key);
  return typeof value === 'string' ? value.trim() : '';
}

export const projectWorkspace = (project?: SnapshotProject): string => word(project, 'workspace');

export function inheritedWorkspace(project: SnapshotProject | undefined, choices: readonly LaunchWorkspace[]): string {
  const name = projectWorkspace(project);
  const match = choices.find((w) => w.name === name);
  return match && !match.exec_node && !match.device ? name : '';
}

export function launchPlaceHint(project: SnapshotProject | undefined, workspace: string, inherited: boolean, independent: boolean): string {
  const text = inherited ? `沿用专项主仓 ${workspace}` : `工作区 ${workspace}`;
  if (independent) return `${text} · 独立 worktree`;
  // 这里只描述专项的托管能力。网页 launch 走自己的启动路径。
  return inherited && field(project, 'auto_worktree') === true ? `${text} · 负责人开题支持并发写隔离` : text;
}

function placeLabel(workspace: string, main: string, remote: boolean, record: unknown, config?: unknown): string {
  const tree = field(record, 'worktree') ?? field(config, 'worktree');
  const branch = word(tree, 'branch') || word(record, 'branch') || word(config, 'branch');
  const isolated = !!tree || field(record, 'auto_worktree') === true || field(config, 'auto_worktree') === true ||
    word(record, 'run_mode') === 'worktree' || word(config, 'run_mode') === 'worktree';
  if (!isolated && !remote && main && main === workspace) return '';
  return [workspace, isolated ? '独立 worktree' : '', branch].filter(Boolean).join(' · ');
}

export function topicPlace(
  topic: SnapshotTopic, workspace: string, project: SnapshotProject | undefined, remote: boolean,
): string {
  const main = project && project.key === topic.project_key ? projectWorkspace(project) : '';
  return placeLabel(workspace, main, remote || !!topic.node || !!word(topic, 'exec_node'), topic, topic.config);
}

/** 老回答不能用现在的专项或最新一轮配置推断当时的主仓、节点或分支。 */
export function turnPlace(r?: TurnRanWith): string {
  const node = word(r, 'exec_node') || word(r, 'node');
  const label = placeLabel(word(r, 'workspace'), word(r, 'project_workspace'), !!node, r);
  return [node ? `远端 · ${node}` : '', label].filter(Boolean).join(' · ');
}

// 开题回执可能没有 T 号。绝不能从标题或主人输入的引用里抽出另一个 T 号来改归属。
export function openedNumber(message: string): number {
  const num = Number(/^已开\s+T(\d+)(?=「|\s|：|$)/u.exec(message)?.[1]);
  return Number.isSafeInteger(num) && num > 0 ? num : 0;
}

export function newLocalTopic(
  snap: SnapshotResponse, number: number, previous: ReadonlySet<string>, local: (key: string) => boolean,
): SnapshotTopic | undefined {
  if (!number) return undefined;
  const matches = snap.topics.filter((t) => t.kind === 'topic' && t.number === number && !t.node && local(t.key));
  return matches.length === 1 && !previous.has(matches[0].key) ? matches[0] : undefined;
}
