/**
 * 设置页站内搜索索引与匹配（T338 / M115）：
 * 基于当前 settings 快照与 4 组 8 页导航实时构建内存索引，支持中文/英文多词检索并精确跳转到对应分页与锚点。
 * 群聊、设备、代答统一归于 channels 页对应分节（st-sec-groups / st-sec-nodes / st-sec-proxy）。
 * 纯函数，不碰 DOM，供 node:test 直接测。
 */
import type {
  SettingsConfigPage,
  SettingsData,
  SettingsGroupsPage,
  SettingsNodesPage,
  SettingsProxyPage,
  SettingsRow,
  SettingsWorkspacePage,
} from '@shared/api.interface';
import type { SettingsNavGroup } from './settingsNav';

export interface SettingsSearchEntry {
  id: string;
  tab: string;
  tabLabel: string;
  groupLabel: string;
  sectionId?: string;
  title: string;
  sub: string;
  keywords: string;
}

export interface SettingsSearchHit extends SettingsSearchEntry {
  score: number;
}

const isErr = (p: unknown): boolean => !!p && typeof p === 'object' && typeof (p as { error?: unknown }).error === 'string';

const addRows = (
  out: SettingsSearchEntry[],
  rows: readonly SettingsRow[] | undefined,
  tab: string,
  tabLabel: string,
  groupLabel: string,
  sectionTitle: string,
  sectionId: string,
): void => {
  for (const r of rows ?? []) {
    out.push({
      id: `row:${tab}:${sectionId}:${r.key}`,
      tab,
      tabLabel,
      groupLabel,
      sectionId,
      title: `${sectionTitle} · ${r.label}`,
      sub: r.text || `调整${sectionTitle}的${r.label}`,
      keywords: `${r.label} ${r.key} ${r.text} ${sectionTitle} ${tabLabel}`,
    });
  }
};

/** 从当前设置快照和四组八页导航构建全量可检索条目。 */
export function buildSettingsSearchIndex(
  data: SettingsData | null | undefined,
  groups: readonly SettingsNavGroup[],
): SettingsSearchEntry[] {
  const groupByTab = new Map<string, string>();
  const labelByTab = new Map<string, string>();
  const out: SettingsSearchEntry[] = [];

  for (const g of groups) {
    for (const it of g.items) {
      groupByTab.set(it.key, g.label);
      labelByTab.set(it.key, it.label);
      out.push({
        id: `tab:${it.key}`,
        tab: it.key,
        tabLabel: it.label,
        groupLabel: g.label,
        title: it.label,
        sub: it.desc,
        keywords: `${it.key} ${it.label} ${g.label} ${it.desc}`,
      });
    }
  }

  // 外观与配色固定项（6 套主题 + T 号风格）
  const appGroup = groupByTab.get('appearance') ?? '提醒与外观';
  const appLabel = labelByTab.get('appearance') ?? '外观与配色';
  out.push(
    {
      id: 'appearance:palettes',
      tab: 'appearance',
      tabLabel: appLabel,
      groupLabel: appGroup,
      sectionId: 'st-sec-appearance',
      title: '主题配色（6 套主题）',
      sub: '晨雾微光、宣纸暖陶、竹青松石、烟粉石英、曜石深空、极夜冰川',
      keywords: '主题 配色 浅色 深色 暗色 晨雾 宣纸 竹青 烟粉 曜石 极夜 薄雾 纸墨 青瓷 玫瑰 黑曜 北欧 mist paper sage rose obsidian nord palette theme 外观',
    },
    {
      id: 'appearance:badge',
      tab: 'appearance',
      tabLabel: appLabel,
      groupLabel: appGroup,
      sectionId: 'st-sec-appearance',
      title: 'T 号风格',
      sub: '低饱和微彩、极简单色、经典醒目',
      keywords: 't号 编号 样式 徽标 微彩 单色 醒目 badge',
    },
  );

  // 模型默认页与拆分出的讨论室/提醒页动态分段
  const cfgGroup = groupByTab.get('config') ?? '模型与对话';
  const cfgLabel = labelByTab.get('config') ?? '模型默认';
  const councilGroup = groupByTab.get('council') ?? '模型与对话';
  const councilLabel = labelByTab.get('council') ?? '讨论室与容灾';
  const notifyGroup = groupByTab.get('notifications') ?? '提醒与外观';
  const notifyLabel = labelByTab.get('notifications') ?? '提醒与静默';
  const chanGroup = groupByTab.get('channels') ?? '连接与诊断';
  const chanLabel = labelByTab.get('channels') ?? '群聊 · 设备 · 代答';
  const diagGroup = groupByTab.get('diag') ?? '连接与诊断';
  const diagLabel = labelByTab.get('diag') ?? '运行诊断';

  const cfg = data?.config && !isErr(data.config) ? (data.config as SettingsConfigPage) : null;
  if (cfg) {
    if (cfg.topic) addRows(out, cfg.topic.rows, 'config', cfgLabel, cfgGroup, cfg.topic.title || '新话题', 'st-sec-topic');
    if (cfg.main) addRows(out, cfg.main.rows, 'config', cfgLabel, cfgGroup, cfg.main.title || '管家', 'st-sec-main');
    if (cfg.review) addRows(out, cfg.review.rows, 'config', cfgLabel, cfgGroup, cfg.review.title || '独立复核', 'st-sec-review');
    if (cfg.lead) addRows(out, cfg.lead.rows, 'config', cfgLabel, cfgGroup, cfg.lead.title || '专项负责人', 'st-sec-lead');
    if (cfg.steward) addRows(out, cfg.steward.rows, 'config', cfgLabel, cfgGroup, cfg.steward.title || '幕僚长', 'st-sec-steward');
    if (cfg.steward?.styles) {
      const { name, persona, styles } = cfg.steward;
      out.push({
        id: 'config:steward', tab: 'config', tabLabel: cfgLabel, groupLabel: cfgGroup, sectionId: 'st-sec-steward',
        title: '幕僚长 · 称呼与行事风格', sub: `${name || '幕僚长'} · ${styles.find((s) => s.value === persona)?.text || '标准幕僚长'}`,
        keywords: `幕僚长 称呼 行事风格 补充特性 ${name || ''} ${styles.map((s) => s.text).join(' ')}`,
      });
    }
    if (cfg.more?.length) addRows(out, cfg.more, 'config', cfgLabel, cfgGroup, '更多', 'st-sec-more');
    if (cfg.council) {
      out.push({
        id: 'config:council',
        tab: 'council',
        tabLabel: councilLabel,
        groupLabel: councilGroup,
        sectionId: 'st-sec-council',
        title: cfg.council.title || '多模型讨论室默认配置',
        sub: '默认讨论形式、模式、单轮超时与优先加入模型',
        keywords: '讨论室 council 模型 超时 辩论 主持 互评 默认',
      });
    }
    if (cfg.lane_quiet) {
      out.push({
        id: 'config:lane_quiet',
        tab: 'notifications',
        tabLabel: notifyLabel,
        groupLabel: notifyGroup,
        sectionId: 'st-sec-lane-quiet',
        title: '主副线静默免打扰',
        sub: '仅需我回应才弹飞书、副线静默时段与生效星期',
        keywords: '主副线 主线 副线 静默 免打扰 飞书 提醒 时段 lane quiet',
      });
    }
  }
  if (data?.auto_fallback) {
    out.push({
      id: 'config:auto_fallback',
      tab: 'council',
      tabLabel: councilLabel,
      groupLabel: councilGroup,
      sectionId: 'st-sec-failover',
      title: '资源不可用自动切备',
      sub: data.auto_fallback.enabled
        ? `已启用 · 目标 ${data.auto_fallback.target_label || '未配置'}（重试 ${data.auto_fallback.retries} 次后切备）`
        : '当前未启用 · 可配置资源不可用时的自动切备模型与重试次数',
      keywords: '自动切备 备用 回退 兜底 容灾 限流 额度 auto_fallback failover',
    });
  }

  // 工作区动态项
  const ws = data?.workspace && !isErr(data.workspace) ? (data.workspace as SettingsWorkspacePage) : null;
  if (ws) {
    const gLabel = groupByTab.get('workspace') ?? '工作环境';
    const tLabel = labelByTab.get('workspace') ?? '工作区';
    for (const it of ws.items ?? []) {
      out.push({
        id: `ws:${it.name}`,
        tab: 'workspace',
        tabLabel: tLabel,
        groupLabel: gLabel,
        title: `工作区 · ${it.name}`,
        sub: it.note ? `${it.note} · ${it.path}` : it.path,
        keywords: `${it.name} ${it.path} ${it.note ?? ''} 工作区 目录 workspace`,
      });
    }
  }

  // 合并页「群聊 · 设备 · 代答」的分节入口与全量动态项
  const grp = data?.groups && !isErr(data.groups) ? (data.groups as SettingsGroupsPage) : null;
  if (grp || data?.groups) {
    out.push({
      id: 'channels:groups',
      tab: 'channels',
      tabLabel: chanLabel,
      groupLabel: chanGroup,
      sectionId: 'st-sec-groups',
      title: '群聊管理',
      sub: grp?.summary || '飞书群启用状态与免@策略',
      keywords: '群聊 飞书群 免@ 停用 启用 groups group',
    });
  }
  if (grp) {
    for (const g of grp.items ?? []) {
      out.push({
        id: `group:${g.key}`,
        tab: 'channels',
        tabLabel: chanLabel,
        groupLabel: chanGroup,
        sectionId: 'st-sec-groups',
        title: `群聊 · ${g.name}`,
        sub: g.free || g.space || '群聊权限与免@',
        keywords: `${g.name} ${g.space ?? ''} ${g.free ?? ''} 群聊 免@ group`,
      });
    }
  }

  const nodes = data?.nodes && !isErr(data.nodes) ? (data.nodes as SettingsNodesPage) : null;
  if (nodes || data?.nodes) {
    out.push({
      id: 'channels:nodes',
      tab: 'channels',
      tabLabel: chanLabel,
      groupLabel: chanGroup,
      sectionId: 'st-sec-nodes',
      title: '设备管理',
      sub: nodes?.summary || '本机与远端 SSH 设备状态、添加与刷新',
      keywords: '设备 节点 ssh 远端 机器 刷新 nodes node',
    });
  }
  if (nodes) {
    for (const n of nodes.items ?? []) {
      out.push({
        id: `node:${n.alias}`,
        tab: 'channels',
        tabLabel: chanLabel,
        groupLabel: chanGroup,
        sectionId: 'st-sec-nodes',
        title: `设备 · ${n.title}`,
        sub: n.line || n.alias,
        keywords: `${n.title} ${n.alias} ${n.line} ${n.grey ?? ''} 设备 节点 ssh node`,
      });
    }
  }

  const proxy = data?.proxy && !isErr(data.proxy) ? (data.proxy as SettingsProxyPage) : null;
  if (proxy || data?.proxy) {
    out.push({
      id: 'channels:proxy',
      tab: 'channels',
      tabLabel: chanLabel,
      groupLabel: chanGroup,
      sectionId: 'st-sec-proxy',
      title: '飞书代答',
      sub: proxy?.summary || '飞书代答开关、模型配置与联系人白名单',
      keywords: '代答 飞书代答 自动回复 白名单 联系人 proxy',
    });
  }
  if (proxy) {
    addRows(out, proxy.rows, 'channels', chanLabel, chanGroup, '代答', 'st-sec-proxy');
    for (const c of proxy.contacts ?? []) {
      out.push({
        id: `proxy-contact:${c.key}`,
        tab: 'channels',
        tabLabel: chanLabel,
        groupLabel: chanGroup,
        sectionId: 'st-sec-proxy',
        title: `代答白名单 · ${c.name}`,
        sub: [c.kind, c.from ? `来自 ${c.from}` : '', c.paused ? '已暂停' : '启用中'].filter(Boolean).join(' · '),
        keywords: `${c.name} ${c.kind} ${c.from ?? ''} 代答 白名单 联系人 proxy`,
      });
    }
  }

  // 运行诊断独立页（桌面与手机均可直达）
  if (data?.worker_health?.length) {
    out.push({
      id: 'diag:worker_health',
      tab: 'diag',
      tabLabel: diagLabel,
      groupLabel: diagGroup,
      sectionId: 'st-sec-diag-worker',
      title: '后台部件退避状态',
      sub: `${data.worker_health.length} 个后台部件退避重试中`,
      keywords: '后台 部件 worker 退避 诊断 异常 health',
    });
  }
  if (data?.project_memory_health) {
    out.push({
      id: 'diag:memory_health',
      tab: 'diag',
      tabLabel: diagLabel,
      groupLabel: diagGroup,
      sectionId: 'st-sec-diag-memory',
      title: '专项记忆水位诊断',
      sub: `已查 ${data.project_memory_health.scanned} 个专项的只读水位健康状态`,
      keywords: '记忆 水位 专项 诊断 归档 memory health',
    });
  }
  out.push(
    {
      id: 'diag:running',
      tab: 'diag',
      tabLabel: diagLabel,
      groupLabel: diagGroup,
      sectionId: 'st-sec-diag-running',
      title: '运行中任务只读诊断',
      sub: '实时排查卡住或超时的运行中任务',
      keywords: '运行中 任务 卡住 诊断 排查 stuck running',
    },
    {
      id: 'diag:sessions',
      tab: 'diag',
      tabLabel: diagLabel,
      groupLabel: diagGroup,
      sectionId: 'st-sec-sessions',
      title: '已登录的浏览器',
      sub: '查看自托管网页登录会话或全部登出',
      keywords: '登录 浏览器 会话 登出 session logout',
    },
  );

  return out;
}

/** 按关键词过滤设置条目：支持空格分词 AND 匹配，标题精确/前缀命中排前。 */
export function searchSettings(
  index: readonly SettingsSearchEntry[],
  rawQuery: string,
  limit = 24,
): SettingsSearchHit[] {
  const q: string = rawQuery.trim().toLowerCase();
  if (!q) return [];
  const terms: string[] = q.split(/\s+/u).filter(Boolean);
  const hits: SettingsSearchHit[] = [];
  for (const item of index) {
    const titleLow = item.title.toLowerCase();
    const subLow = item.sub.toLowerCase();
    const kwLow = item.keywords.toLowerCase();
    const hay = `${titleLow} ${subLow} ${kwLow}`;
    if (!terms.every((t) => hay.includes(t))) continue;
    let score = 0;
    if (titleLow === q) score += 100;
    else if (titleLow.startsWith(q)) score += 60;
    else if (titleLow.includes(q)) score += 40;
    for (const t of terms) {
      if (titleLow.includes(t)) score += 20;
      else if (subLow.includes(t)) score += 10;
      else score += 5;
    }
    hits.push({ ...item, score });
  }
  hits.sort((a, b) => b.score - a.score || a.title.localeCompare(b.title, 'zh-CN'));
  return hits.slice(0, limit);
}
