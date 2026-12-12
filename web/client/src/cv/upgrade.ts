/* 「版本与更新」（数据约定 v39，Covey 推的设置条目 upgrade）：从条目算出页面上的每一句话、按钮能不能点。纯函数，单测在 scripts/upgrade.test.mjs。
 * 只在 Covey 认 upgrade 操作（settings.ops）且推过这个条目时出现；旧 Covey 两样都没有，页面上什么都不多。 */
import type { UpgradeBlocker, UpgradeData, UpgradeResponse } from '@shared/api.interface';
import { ago } from './topicText';
import { canDo } from './webOps';

/** 设置页里的页签 */
export const UPGRADE_TAB = { key: 'upgrade', label: '更新' } as const;

/** 这台 Covey 有「版本与更新」：认 upgrade 操作，也推过条目 */
export const upgradeOn = (ops: readonly string[] | null | undefined, r: UpgradeResponse | null | undefined): boolean =>
  canDo(ops, 'upgrade') && !!r?.data?.live;

/** 侧栏底部、手机底栏「设置」旁的小标记：在升级时写“更新中”，有新版本时写“有新版本”，其余不画（空串） */
export function upgradeMark(d: UpgradeData | null | undefined): string {
  if (!d) return '';
  if (d.running) return '更新中';
  return d.available ? '有新版本' : '';
}

/** 更新通道的中文显示名；未知或未提供时返回原值或空串 */
export function channelLabel(channel: string | null | undefined): string {
  const c: string = (channel || '').trim();
  if (c === 'stable') return '正式版';
  if (c === 'master' || c === 'main') return '开发版';
  return c;
}

/** 页面顶上那一句；被拦着时不说“已经是最新”（查不到上游，其实不知道），原因只在下面红字说一次 */
export function upgradeHeadline(d: UpgradeData): string {
  if (d.running) return '正在更新';
  if (d.checking) return '正在检查更新…';
  if (!d.checked_at) return '尚未检查更新';
  if (d.blocked || d.blockers?.length) return '暂不可更新';
  if (!d.available) return '已经是最新';
  if (d.bridge && d.latest_version && d.releases?.length) {
    return d.releases.length > 1 ? `有 ${d.releases.length} 个新版本（最新 ${d.latest_version}）` : `有新版本 ${d.latest_version}`;
  }
  return d.count > 0 ? `有 ${d.count} 个更新` : '网页有新版本';
}

/** 现在 → 最新 的那一行（有语义化版本号时优先显示版本号，没有时退回 release 哈希） */
export function versionLine(d: UpgradeData): string {
  const liveV: string = (d.live_version || '').trim();
  const latestV: string = (d.latest_version || '').trim();
  if (liveV || latestV) {
    const cur: string = liveV || d.live;
    const nxt: string = latestV || d.latest;
    if (nxt && nxt !== cur) return `现在 ${cur} → 最新 ${nxt}`;
    if (d.latest && d.latest !== d.live) return `现在 ${cur}（${d.live}） → 最新 ${d.latest}`;
    return `现在 ${cur}`;
  }
  if (d.latest && d.latest !== d.live) return `现在 ${d.live} → 最新 ${d.latest}`;
  return `现在 ${d.live}`;
}

/** 底层 release 提交对辅助行：主行已经显示版本号时才单独给出哈希，方便排障与追溯 */
export function releaseHashLine(d: UpgradeData): string {
  if (!d.live_version && !d.latest_version) return '';
  if (d.latest && d.latest !== d.live) return `构建 ${d.live} → ${d.latest}`;
  return `构建 ${d.live}`;
}

/** 网页会不会跟着更新：只在有更新、在更新时说；没有网页工作台是空串 */
export function webLine(d: UpgradeData): string {
  const w = d.web;
  if (!w || (!d.available && !d.running)) return '';
  if (w.manual) return '需手动更新（非自动部署安装）';
  if (w.current) return '网页已是最新版本，本次无需更新';
  if (w.kind === 'selfhost') return '网页将同步重新构建（约需几分钟）';
  if (w.kind === 'miaoda') return '网页将同步重新发布到妙搭（约需几分钟）';
  return '网页将同步更新';
}

/** 点「全部更新」前问的那句话：机器人会不会重启、网页会怎样 */
export function confirmWords(d: UpgradeData): string {
  const parts: string[] = [];
  if (d.bridge) parts.push('机器人将重启数秒，运行中的任务不会中断');
  const w = d.web;
  if (w && !w.manual && !w.current) parts.push(`网页将${w.kind === 'selfhost' ? '重新构建' : '重新发布'}（约需几分钟），完成后刷新页面`);
  return parts.length ? `${parts.join('；')}。` : '';
}

/** 文字里的本机绝对路径只留最后一段（新 Covey 推来时已经去掉了，旧的还带着） */
export const noPaths = (text: string): string => text.replace(/(?<![\w.~/])\/(?:[\w.@+-]+\/)+([\w.@+-]+)\/?/gu, '$1');

/** 去掉本机绝对路径与旧版 Bridge 遗留的终端括注提示（保留报错中正常的仓库相对路径） */
export function cleanWebText(text: string): string {
  return noPaths(text)
    .replace(/[。；，\s]*按上面[“"']?拦下[”"']?的项处理(?:（[^）]*）|\([^)]*\))?/gu, '')
    .replace(/[（(][^）)]*docs\/[\w./-]+[^）)]*[）)]/gu, '')
    .replace(/[；，\s]+$/gu, '')
    .trim();
}

function cleanBlockerList(items: readonly UpgradeBlocker[] | undefined): UpgradeBlocker[] {
  const out: UpgradeBlocker[] = [];
  for (const item of items ?? []) {
    const title: string = cleanWebText(item.title || '');
    if (!title) continue;
    const detail: string = cleanWebText(item.detail || '');
    const action: string = cleanWebText(item.action || '');
    out.push({
      code: item.code || 'blocked',
      title,
      ...(detail ? { detail } : {}),
      ...(action ? { action } : {}),
    });
  }
  return out;
}

/** 结构化拦下原因清单（状态检查阶段） */
export const blockerItems = (d: Pick<UpgradeData, 'blockers'>): UpgradeBlocker[] => cleanBlockerList(d.blockers);

/** 上次更新预检失败的结构化拦下原因清单 */
export const lastBlockerItems = (d: Pick<UpgradeData, 'last'>): UpgradeBlocker[] => cleanBlockerList(d.last?.blockers);

/** 不能更新的原因，页面上红字那一行（有结构化拦下项但无纯文本时由标题拼接） */
export function blockedLine(d: Pick<UpgradeData, 'blocked' | 'blockers'>): string {
  const plain: string = cleanWebText(d.blocked || '');
  if (plain) return plain;
  const items: UpgradeBlocker[] = blockerItems(d);
  return items.map((b: UpgradeBlocker) => b.title).join('；');
}

/** 「全部更新」能不能点；不能点时 why 是原因（按钮的悬停提示，页面上不再写一遍） */
export function runState(d: UpgradeData): { ok: boolean; why: string } {
  if (d.running) return { ok: false, why: '正在更新中' };
  if (d.checking) return { ok: false, why: '正在检查更新' };
  if (d.blocked || d.blockers?.length) return { ok: false, why: blockedLine(d) };
  if (!d.available) return { ok: false, why: d.checked_at ? '已经是最新' : '请先检查更新' };
  return { ok: true, why: '' };
}

/** 按钮回执那一行出不出：做完了不出（结果已经在顶上那一句、红字里），在发、在等、没办成才出 */
export const receiptShown = (phase: string | null | undefined): boolean => !!phase && phase !== 'done';

/** 「检查更新」能不能点：在查、在升级时不能 */
export const canCheck = (d: UpgradeData): boolean => !d.running && !d.checking;

/** 上次检查的那一行灰字；没查过是空串 */
export const checkedLine = (d: UpgradeData, now: number): string => (d.checked_at ? `上次检查 ${ago(d.checked_at, now)}` : '');

/** 上次从网页点的升级：结果说法、等级和要不要标红；正常结束与中性状态一律不标红 */
export function lastLine(d: UpgradeData, now: number): { text: string; bad: boolean; tone: 'ok' | 'warn' | 'bad' } | null {
  const l = d.last;
  if (!l) return null;
  const st: string = (l.state || '').trim().toLowerCase();
  const when: string = l.at ? `（${ago(l.at, now)}）` : '';
  const msg: string = cleanWebText(l.message || '');
  if (st === 'done' || st === 'ok' || st === 'success') {
    return { text: `上次更新完了${when}${msg ? `：${msg}` : ''}`, bad: false, tone: 'ok' };
  }
  if (st === 'current' || st === 'up_to_date' || st === 'noop' || st === 'skipped') {
    return { text: `已是最新版本，无需更新${when}${msg ? `：${msg}` : ''}`, bad: false, tone: 'ok' };
  }
  if (st === 'partial') {
    const head: string = d.web?.manual ? '上次已更新机器人，网页需手动更新' : '上次只更新了机器人，网页未同步更新';
    return { text: `${head}${when}${msg ? `：${msg}` : ''}`, bad: false, tone: 'warn' };
  }
  return { text: `上次没更新上${when}${msg ? `：${msg}` : ''}`, bad: true, tone: 'bad' };
}

/** 把原始提交列表归类成一句人话摘要：优先使用后端截断前统计的全量分项计数；网页改动数只信后端按 web/ 路径的统计，未提供时不猜测 */
export function summarizeChanges(d: Pick<UpgradeData, 'changes' | 'count' | 'core_count' | 'ext_count' | 'web_count'>): string {
  const total: number = Math.max(d.count, d.changes.length);
  if (!total) return '';
  const hasFull: boolean = typeof d.core_count === 'number' || typeof d.ext_count === 'number';
  let coreN = 0;
  let extN = 0;
  const webN: number = typeof d.web_count === 'number' && d.web_count > 0 ? d.web_count : 0;
  if (hasFull) {
    coreN = d.core_count ?? 0;
    extN = d.ext_count ?? 0;
  } else {
    for (const c of d.changes) {
      if (c.repo === 'covey-internal') extN += 1;
      else coreN += 1;
    }
  }
  const parts: string[] = [];
  if (coreN && extN) parts.push(`核心 ${coreN} 项 · 扩展 ${extN} 项`);
  else if (coreN) parts.push(`核心 ${coreN} 项`);
  else if (extN) parts.push(`扩展 ${extN} 项`);
  if (webN) parts.push(`含网页工作台改动 ${webN} 项`);
  if (!parts.length) return `共 ${total} 项更新`;
  if (!hasFull && d.changes.length < total) {
    return `共 ${total} 项更新（最近 ${d.changes.length} 条含${parts.join('，')}）`;
  }
  return `共 ${total} 项更新（${parts.join('，')}）`;
}

/** 列出来的之外还有几个新提交（count 是两个库合计） */
export const moreChanges = (d: UpgradeData): number => Math.max(0, d.count - d.changes.length);
