/* 设置页的搜索（方案 A）：按设置名字、说明、当前值和生效时机过滤，覆盖通用、模型、代答、扩展、工作空间、记忆、用量、账号额度与更新关于。纯函数，单测 npm run test:settings-search。 */
import type {
  PluginCatalogItem,
  PluginIndexData,
  SettingsConfigPage, SettingsData, SettingsError, SettingsExtensionSection, SettingsGroupItem, SettingsGroupsPage,
  SettingsHomePage, SettingsNodesPage, SettingsProxyContact, SettingsProxyPage, SettingsReposPage, SettingsRow,
} from '@shared/api.interface';
import { ABOUT_TAB, aboutOf } from './about';
import { formatModelName, formatModelSentence } from './modelName';
import { PLUGIN_AUTH_META, PLUGIN_CAP_LABEL, PLUGIN_SOURCE_LABEL, PLUGIN_STATUS_META, PLUGINS_TAB, PLUGINS_TO } from './plugins';
import { AUTONOMY_TAB, GENERAL_TAB, aboutTargetPath } from './settingsNav';

/** 一段怎么画：模型分组、单行下拉、时间行、扩展卡、群、白名单、代答开关、快捷跳转链接 */
type GroupLook = 'topic' | 'main' | 'backup' | 'lead' | 'assist' | 'proxy' | 'line' | 'time' | 'ext' | 'groups' | 'contacts' | 'proxy-switch' | 'links';

export type SearchItem =
  | { kind: 'row'; key: string; row: SettingsRow; hay: string }
  | { kind: 'ext'; key: string; section: SettingsExtensionSection; hay: string }
  | { kind: 'group'; key: string; group: SettingsGroupItem; hay: string }
  | { kind: 'contact'; key: string; contact: SettingsProxyContact; hay: string }
  | { kind: 'switch'; key: string; on: boolean; hay: string }
  | { kind: 'link'; key: string; label: string; value: string; to: string; hay: string };

export interface SearchGroup {
  id: string;
  tab: string;
  tabLabel: string;
  title: string;
  look: GroupLook;
  note: string;
  go?: string;
  items: SearchItem[];
}

const norm = (s: string): string => s.toLowerCase().replace(/\s+/gu, ' ').trim();
const termsOf = (q: string): string[] => norm(q).split(' ').filter((t: string) => t.length > 0);
const has = (hay: string, terms: string[]): boolean => terms.every((t: string) => hay.includes(t));

const isPage = <T>(p: T | SettingsError | undefined): p is T => !!p && typeof p === 'object' && typeof (p as SettingsError).error !== 'string';
const isModelRowKey = (k: string): boolean => /^(?:t_|r_|l_|a_|b_|p_|e_)?(harness|provider|model|effort)$/u.test(k) || k === 'assist';
const isModelValueKey = (k: string): boolean => /^(?:t_|r_|l_|a_|b_|p_|e_)?model$/u.test(k);

const rowHay = (r: SettingsRow): string => norm([
  r.label,
  r.text,
  isModelValueKey(r.key) ? formatModelName(r.text) : '',
  r.when ?? '',
].join(' '));
const rows = (list: SettingsRow[] | undefined): SearchItem[] =>
  (list ?? []).map((r: SettingsRow) => ({ kind: 'row' as const, key: r.key, row: r, hay: rowHay(r) }));

const AUTONOMY_SEARCH_NOTE =
  '托管与等待 托管模式 严格手动 夜间托管 忙碌托管 开会 外出 2 小时 4 小时 到今天结束 延长 忙碌托管等待 单话题上限 自动推进 夜间自动推进 近期自动推进 停下来 改选 回落 到期 免打扰 放行边界 超时提醒 未回复 飞书提醒';

const autonomySearchItems = (
  aut: NonNullable<SettingsConfigPage['autonomy']>,
  nightRow?: SettingsRow,
): SearchItem[] => {
  const extraByKey: Record<string, string> = {
    autonomy: `托管与等待 托管模式 严格手动 夜间托管 忙碌托管 开会 外出 2 小时 4 小时 到今天结束 延长 自动推进 夜间自动推进 回落 到期 ${aut.words ?? ''}`,
    busy_wait: '忙碌托管 忙碌托管等待 等待分钟数 自定义 自动推进 托管模式',
    auto_cap: '单话题上限 每段上限 次数 自动推进 托管模式',
    night_auto_advance: '夜间自动推进 夜间托管 夜间无人回复等待 等待时长 自动推进',
    wait_remind: '超时提醒 等你回复 未回复 飞书提醒 等待提醒',
  };
  const list: SettingsRow[] = [
    ...(aut.rows ?? []),
    ...(nightRow ? [nightRow] : []),
    ...(aut.wait_remind ? [aut.wait_remind] : []),
  ];
  return list.map((r: SettingsRow) => ({
    kind: 'row' as const,
    key: r.key,
    row: r,
    hay: norm([rowHay(r), extraByKey[r.key] ?? ''].join(' ')),
  }));
};

/** 设置条目里能搜的各段，按页签和页面上的顺序；只看 tabs 里有的页签 */
export function searchGroups(
  data: SettingsData,
  tabs: ReadonlyArray<{ key: string; label: string }>,
  pluginsIndex?: PluginIndexData | null,
  pluginsCatalog?: readonly PluginCatalogItem[] | null,
): SearchGroup[] {
  const label = (key: string): string | null => tabs.find((t) => t.key === key)?.label ?? null;
  const out: SearchGroup[] = [];
  const cfg = isPage<SettingsConfigPage>(data.config) ? data.config : null;
  const genLabel: string | null = label(GENERAL_TAB.key);
  const cfgLabel: string | null = label('config');
  const autLabel: string | null = label(AUTONOMY_TAB.key);
  const pxLabel: string | null = label('proxy');
  const upLabel: string | null = label('upgrade');
  const aboutLabel: string | null = label(ABOUT_TAB.key);

  // 1) 通用：外观、话题排序、对话行为（长回答）、定时自动升级（存在「托管与等待」独立页签时，托管与早晚汇总/免打扰迁出）
  if (genLabel) {
    out.push({
      id: 'general:look',
      tab: GENERAL_TAB.key,
      tabLabel: genLabel,
      title: '外观与浏览',
      look: 'links',
      go: '去通用',
      note: '外观 主题 深色 浅色 排序 侧栏 话题排序',
      items: [
        { kind: 'link', key: 'general:theme', label: '外观', value: '深色 / 浅色主题切换', to: '/settings/general', hay: norm('外观 主题 深色 浅色 dark light theme') },
        { kind: 'link', key: 'general:sort', label: '话题排序', value: '状态优先、最近活动、编号倒序或正序', to: '/settings/general', hay: norm('话题排序 侧栏 排序 状态优先 最近活动 编号倒序 编号正序') },
      ],
    });
    if (cfg) {
      if (!autLabel) {
        const hasAutonomy: boolean = Boolean(cfg.autonomy && Array.isArray(cfg.autonomy.rows) && cfg.autonomy.rows.length > 0);
        if (hasAutonomy && cfg.autonomy) {
          out.push({
            id: 'general:autonomy',
            tab: GENERAL_TAB.key,
            tabLabel: genLabel,
            title: '托管模式',
            look: 'line',
            note: AUTONOMY_SEARCH_NOTE,
            items: autonomySearchItems(cfg.autonomy),
          });
        }
        const timeRows: SettingsRow[] = [
          ...(cfg.reminders ?? []),
          ...(!hasAutonomy && cfg.night_auto_advance ? [cfg.night_auto_advance] : []),
          ...(cfg.auto_upgrade ? [cfg.auto_upgrade] : []),
        ];
        if (timeRows.length) {
          out.push({
            id: 'general:reminders',
            tab: GENERAL_TAB.key,
            tabLabel: genLabel,
            title: '提醒与定时',
            look: 'time',
            note: hasAutonomy
              ? '早晚汇总 夜间免打扰 安静时段 提醒 定时自动升级 自动更新'
              : '早晚汇总 夜间免打扰 安静时段 夜间自动推进 自动推进 提醒 定时自动升级 自动更新',
            items: rows(timeRows),
          });
        }
      } else if (cfg.auto_upgrade) {
        out.push({
          id: 'general:auto_upgrade',
          tab: GENERAL_TAB.key,
          tabLabel: genLabel,
          title: '定时自动升级',
          look: 'time',
          note: '定时自动升级 每天 自动更新 升级 检查更新',
          items: rows([cfg.auto_upgrade]),
        });
      }
      const topicRowsAll: SettingsRow[] = Array.isArray(cfg.topic?.rows) ? cfg.topic.rows : [];
      const behaviorRows: SettingsRow[] = topicRowsAll.filter((r: SettingsRow) => !isModelRowKey(r.key));
      if (behaviorRows.length) {
        out.push({
          id: 'general:behavior',
          tab: GENERAL_TAB.key,
          tabLabel: genLabel,
          title: '对话行为',
          look: 'line',
          note: '长回答 云文档 卡片 展示',
          items: rows(behaviorRows),
        });
      }
    }
  }

  // 2) 模型（config）
  if (cfgLabel && cfg) {
    const add = (id: string, title: string, look: GroupLook, note: string, items: SearchItem[]): void => {
      if (items.length) out.push({ id: `config:${id}`, tab: 'config', tabLabel: cfgLabel, title, look, note, items });
    };
    if (cfg.topic) {
      const topicRowsAll: SettingsRow[] = Array.isArray(cfg.topic.rows) ? cfg.topic.rows : [];
      const topicRows = genLabel ? topicRowsAll.filter((r: SettingsRow) => isModelRowKey(r.key)) : topicRowsAll;
      add('topic', cfg.topic.title, 'topic', cfg.topic.note ?? '', rows(topicRows));
    }
    if (cfg.main) add('main', cfg.main.title, 'main', cfg.main.note ?? '', rows(cfg.main.rows));
    if (cfg.backup) {
      add(
        'backup',
        cfg.backup.title || '管家与负责人备用',
        'backup',
        [cfg.backup.note ?? '', '受限自动备用 管家与负责人备用 备用调度模型 备用 调度 限流 额度 自动切换 切回原主模型', cfg.backup.status?.active ? `${cfg.backup.status.backup_label} ${cfg.backup.status.primary_label}` : ''].join(' '),
        rows(cfg.backup.rows),
      );
    }
    if (cfg.lead) add('lead', cfg.lead.title, 'lead', cfg.lead.note ?? '', rows(cfg.lead.rows));
    if (cfg.assist) add('assist', cfg.assist.title, 'assist', [cfg.assist.note ?? '', cfg.assist.words, formatModelSentence(cfg.assist.words)].join(' '), rows(cfg.assist.rows));
    add('more', '子 Agent', 'line', cfg.more_note ?? '', rows(cfg.more));
    if (cfg.worker_failover) {
      const wf = cfg.worker_failover;
      const wfRules = Array.isArray(wf.rules) ? wf.rules : [];
      const wfMax: number = wf.max_rules > 0 ? wf.max_rules : 2;
      const ruleWords: string = wfRules
        .map((r) => [r.from.label ?? r.from.model ?? r.from.harness, r.to.label ?? r.to.model ?? r.to.harness].filter(Boolean).join(' '))
        .join(' ');
      const restingWords: string = (wf.resting ?? []).map((x) => x.label || x.model || x.harness).join(' ');
      const wfTitle: string = wf.title || '普通话题自动备用';
      out.push({
        id: 'config:worker_failover',
        tab: 'config',
        tabLabel: cfgLabel,
        title: wfTitle,
        look: 'links',
        go: '去模型',
        note: [
          wf.note ?? '',
          '受限自动备用 普通话题自动备用 干活话题备用池 备用池 自动换用备用模型 备用规则 规则说明 限流 额度 上游出错 切回原模型 冷却 暂时不会被切过去 安全拒答',
          ruleWords,
          restingWords,
        ].join(' '),
        items: [
          {
            kind: 'link',
            key: 'wf:pool',
            label: wfTitle,
            value: wf.enabled
              ? `已开启 · ${wfRules.length}/${wfMax} 条规则`
              : wfRules.length > 0
                ? `已关闭 · 已存 ${wfRules.length} 条规则，开启后生效`
                : '已关闭 · 受限时按规则自动换用备用模型',
            to: '/settings/config#worker-failover',
            hay: norm([
              '受限自动备用 普通话题自动备用 干活话题备用池 备用池 备用规则 规则说明 自动换用备用模型 冷却 暂时不会被切过去 限流 额度 上游出错 切回原模型',
              wfTitle,
              wf.note ?? '',
              ruleWords,
              restingWords,
            ].join(' ')),
          },
          {
            kind: 'link',
            key: 'wf:refusal',
            label: '安全拒答时自动交接',
            value: wf.on_refusal ? '已开启' : '关闭时在失败卡提供手动切换按钮',
            to: '/settings/config#worker-failover',
            hay: norm('安全拒答 拒答 安全拒答时自动交接 遇到安全拒答自动交接 自动交接 用备用模型接着做 policy refusal'),
          },
        ],
      });
    }
    // 当没有“通用”和“托管与等待”页签（旧单测仅传 config/proxy）时，托管模式与提醒仍归 config 下可搜
    const hasFallbackAutonomy: boolean = Boolean(cfg.autonomy && Array.isArray(cfg.autonomy.rows) && cfg.autonomy.rows.length > 0);
    if (!genLabel && !autLabel && hasFallbackAutonomy && cfg.autonomy) {
      add('autonomy', '托管模式', 'line', AUTONOMY_SEARCH_NOTE, autonomySearchItems(cfg.autonomy));
    }
    const fallbackReminders: SettingsRow[] = [
      ...(cfg.reminders ?? []),
      ...(!hasFallbackAutonomy && cfg.night_auto_advance ? [cfg.night_auto_advance] : []),
    ];
    if (!genLabel && !autLabel && fallbackReminders.length) {
      add(
        'reminders',
        '提醒与汇总',
        'time',
        hasFallbackAutonomy ? '早晚汇总 夜间免打扰 安静时段 提醒' : '早晚汇总 夜间免打扰 安静时段 夜间自动推进 自动推进 提醒',
        rows(fallbackReminders),
      );
    }
  }

  // 2.5) 托管与等待（autonomy）：专注速启、近期自动推进、夜间托管与免打扰、等待与超时提醒、早晚汇总
  if (autLabel && cfg) {
    const hasAutonomy: boolean = Boolean(cfg.autonomy && Array.isArray(cfg.autonomy.rows) && cfg.autonomy.rows.length > 0);
    if (hasAutonomy && cfg.autonomy) {
      out.push({
        id: 'autonomy:mode',
        tab: AUTONOMY_TAB.key,
        tabLabel: autLabel,
        title: '托管与等待',
        look: 'line',
        note: AUTONOMY_SEARCH_NOTE,
        items: autonomySearchItems(cfg.autonomy, cfg.night_auto_advance),
      });
    } else if (cfg.night_auto_advance) {
      out.push({
        id: 'autonomy:night',
        tab: AUTONOMY_TAB.key,
        tabLabel: autLabel,
        title: '夜间自动推进',
        look: 'line',
        note: '夜间自动推进 夜间托管 夜间无人回复等待 自动推进',
        items: rows([cfg.night_auto_advance]),
      });
    }
    const autReminders: SettingsRow[] = cfg.reminders ?? [];
    if (autReminders.length) {
      out.push({
        id: 'autonomy:reminders',
        tab: AUTONOMY_TAB.key,
        tabLabel: autLabel,
        title: '免打扰与早晚汇总',
        look: 'time',
        note: '夜间免打扰 生效时段 安静时段 早晚汇总 汇总卡片 提醒 账单',
        items: rows(autReminders),
      });
    }
  }

  // 扩展（按 tab 归属到 proxy 或 config，全部纳入搜索）
  if (cfg?.extensions?.length) {
    for (const ext of cfg.extensions) {
      const wantsProxy = ext.tab === 'proxy' || (!ext.tab && ext.key === 'agent_anywhere');
      const targetTab = wantsProxy && pxLabel ? 'proxy' : (cfgLabel ? 'config' : null);
      const targetLabel = targetTab ? label(targetTab) : null;
      if (!targetTab || !targetLabel) continue;
      const hay = norm([
        ext.title,
        ext.note ?? '',
        ...(ext.rows ?? []).flatMap((r) => [r.label, r.value, r.hint ?? '']),
        ...(ext.model_rows ?? []).flatMap((r) => [r.label, r.text, isModelValueKey(r.key) ? formatModelName(r.text) : '', r.when ?? '']),
      ].join(' '));
      out.push({
        id: `${targetTab}:ext:${ext.key}`,
        tab: targetTab,
        tabLabel: targetLabel,
        title: ext.title,
        look: 'ext',
        note: ext.note ?? '',
        items: [{ kind: 'ext', key: `ext:${ext.key}`, section: ext, hay }],
      });
    }
  }

  // 3) 代答（proxy）
  if (pxLabel && isPage<SettingsProxyPage>(data.proxy)) {
    const p: SettingsProxyPage = data.proxy;
    out.push({
      id: 'proxy:switch',
      tab: 'proxy',
      tabLabel: pxLabel,
      title: '开关',
      look: 'proxy-switch',
      note: '开启 关闭',
      items: [{ kind: 'switch', key: 'proxy', on: p.enabled, hay: norm(`代答 ${p.enabled ? '开着 开启' : '关着 关闭'}`) }],
    });
    const proxyRows: SettingsRow[] = Array.isArray(p.rows) ? p.rows : [];
    const proxyContacts: SettingsProxyContact[] = Array.isArray(p.contacts) ? p.contacts : [];
    if (proxyRows.length) out.push({ id: 'proxy:model', tab: 'proxy', tabLabel: pxLabel, title: '代答话题的模型', look: 'proxy', note: '', items: rows(proxyRows) });
    if (p.reply_check) out.push({ id: 'proxy:reply_check', tab: 'proxy', tabLabel: pxLabel, title: '发前检查', look: 'line', note: '代答 发前检查 拦截 仅记录', items: rows([p.reply_check]) });
    const people: SearchItem[] = proxyContacts.map((c: SettingsProxyContact) => ({
      kind: 'contact' as const,
      key: c.key,
      contact: c,
      hay: norm([c.name, c.kind, c.from ?? '', c.paused ? '已暂停' : ''].join(' ')),
    }));
    if (people.length) out.push({ id: 'proxy:contacts', tab: 'proxy', tabLabel: pxLabel, title: '白名单', look: 'contacts', note: '暂停 恢复 移除 联系人 群成员', items: people });
  }

  // 4) 工作空间
  const wsLabel: string | null = label('workspace');
  if (wsLabel && !(isPage(data.workspace) && !data.repos)) {
    const items: SearchItem[] = workspaceItems(data);
    if (cfg?.topic?.trusted?.length) {
      items.push({
        kind: 'link',
        key: 'workspace:trusted',
        label: '已授权目录',
        value: `${cfg.topic.trusted.length} 个记住的工作区`,
        to: '/settings/workspace',
        hay: norm(['已授权目录 记住的工作区 信任', ...cfg.topic.trusted.map((t) => t.text)].join(' ')),
      });
    }
    if (items.length) {
      out.push({
        id: 'workspace:all',
        tab: 'workspace',
        tabLabel: wsLabel,
        title: '工作空间',
        look: 'links',
        note: '主目录 产物目录 缓存和临时文件 AGENTS.md 角色规则 搜索排除 技能 常用路径 设备 已授权目录',
        items,
      });
    }
  }

  // 5) 记忆 / 用量 / 账号额度 / 更新 快捷导航命中
  const memLabel: string | null = label('memory');
  if (memLabel) {
    out.push({
      id: 'memory:all',
      tab: 'memory',
      tabLabel: memLabel,
      title: '长期记忆',
      look: 'links',
      go: '去记忆',
      note: '记忆 长期规矩 工作资料 待审核 变更日志 偏好 授权',
      items: [
        { kind: 'link', key: 'memory:canvas', label: '长期规矩与工作资料', value: '查看和编辑跨任务个人偏好与授权', to: '/settings/memory', hay: norm('记忆 长期规矩 工作资料 偏好 授权 画布') },
        { kind: 'link', key: 'memory:review', label: '待审核记忆', value: '确认或忽略系统学到的偏好', to: '/settings/memory/review', hay: norm('待审核 记忆 审批 采纳') },
      ],
    });
  }

  const plgLabel: string | null = label(PLUGINS_TAB.key);
  if (plgLabel) {
    const items: SearchItem[] = [];
    const installedIds = new Set<string>();
    for (const p of pluginsIndex?.items ?? []) {
      installedIds.add(p.id);
      const stLabel: string = PLUGIN_STATUS_META[p.status]?.label ?? p.status;
      const authLabel: string = PLUGIN_AUTH_META[p.auth_state]?.label ?? '';
      const srcLabel: string = PLUGIN_SOURCE_LABEL[p.source] ?? p.source;
      const capLabels: string[] = (p.capabilities ?? []).map((c) => PLUGIN_CAP_LABEL[c] ?? c);
      const upgradeWord: string = p.upgradable_to ? `可升级 ${p.upgradable_to}` : '';
      const value: string = [stLabel, p.auth_account ? `已登录 ${p.auth_account}` : authLabel, p.summary || p.status_note]
        .filter(Boolean)
        .join(' · ');
      items.push({
        kind: 'link',
        key: `plugin:${p.id}`,
        label: p.name,
        value,
        to: `${PLUGINS_TO}/${encodeURIComponent(p.id)}`,
        hay: norm([p.id, p.name, p.summary, p.status_note ?? '', stLabel, authLabel, srcLabel, ...capLabels, upgradeWord].join(' ')),
      });
    }
    for (const m of pluginsCatalog ?? []) {
      if (installedIds.has(m.id) || m.managed_elsewhere) continue;
      const capLabels: string[] = (m.capabilities ?? []).map((c) => PLUGIN_CAP_LABEL[c] ?? c);
      const stateLabel: string = m.incompatible_reason ? '暂不兼容' : '可安装';
      items.push({
        kind: 'link',
        key: `plugin-market:${m.market_id}:${m.id}`,
        label: m.name,
        value: [stateLabel, m.summary].filter(Boolean).join(' · '),
        to: `${PLUGINS_TO}?pick=${encodeURIComponent(m.id)}`,
        hay: norm([m.id, m.name, m.summary, m.market_name ?? '', ...capLabels, stateLabel, '可安装 市场'].join(' ')),
      });
    }
    items.push({
      kind: 'link',
      key: 'plugins:market',
      label: '插件市场',
      value: '浏览官方开源与公司私有源，一键预览安装插件',
      to: `${PLUGINS_TO}?view=market`,
      hay: norm('插件 市场 安装 渠道 飞书 微信 扩展 官方开源 公司私有'),
    });
    out.push({
      id: 'plugins:all',
      tab: PLUGINS_TAB.key,
      tabLabel: plgLabel,
      title: '插件与市场',
      look: 'links',
      go: '去插件',
      note: '插件 市场 消息渠道 收件箱 扫码 未登录 出错 待配置 可升级 卸载 回滚 脱敏日志',
      items,
    });
  }

  const usageLabel: string | null = label('usage');
  if (usageLabel) {
    out.push({
      id: 'usage:all',
      tab: 'usage',
      tabLabel: usageLabel,
      title: '用量统计',
      look: 'links',
      go: '看用量',
      note: '用量 token 消耗 缓存命中 每日明细 统计 战报 海报 导图',
      items: [
        { kind: 'link', key: 'usage:overview', label: '用量战报与明细', value: '导出 2 倍高清战报，按日、话题、专项和模型查明细', to: '/settings/usage', hay: norm('用量 token 消耗 每日明细 缓存命中 统计 战报 海报 导图 色盘 口吻') },
      ],
    });
  }

  const quotaLabel: string | null = label('quota');
  if (quotaLabel) {
    out.push({
      id: 'quota:all',
      tab: 'quota',
      tabLabel: quotaLabel,
      title: '账号与额度',
      look: 'links',
      go: '看额度',
      note: '账号 额度 5 小时 周剩余 日剩余 刷新 冷却',
      items: [
        { kind: 'link', key: 'quota:overview', label: '各来源剩余额度', value: '查看账号池状态与重置倒计时', to: '/settings/quota', hay: norm('账号 额度 剩余 重置 冷却 刷新 账号池') },
      ],
    });
  }

  // 旧群聊页签（兼容）
  const grpLabel: string | null = label('groups');
  if (grpLabel && isPage<SettingsGroupsPage>(data.groups)) {
    const items: SearchItem[] = (data.groups.items ?? []).map((g: SettingsGroupItem) => ({
      kind: 'group' as const,
      key: g.key,
      group: g,
      hay: norm([g.name, g.space, g.state?.text ?? '', g.free ? `免@ ${g.free}` : '', g.when ?? ''].join(' ')),
    }));
    if (items.length) out.push({ id: 'groups:list', tab: 'groups', tabLabel: grpLabel, title: '群', look: 'groups', note: '停用 启用 免@', items });
  }

  // 更新与关于（有更新页时，自动升级若未在通用页出现则仍挂在更新下；“关于与能力”合并挂到更新页或独立关于页）
  if (upLabel) {
    if (!genLabel && cfg?.auto_upgrade) {
      out.push({ id: 'upgrade:auto_upgrade', tab: 'upgrade', tabLabel: upLabel, title: '定时自动升级', look: 'time', note: '定时自动升级 每天 自动更新', items: rows([cfg.auto_upgrade]) });
    }
    out.push({
      id: 'upgrade:check',
      tab: 'upgrade',
      tabLabel: upLabel,
      title: '版本检查与升级',
      look: 'links',
      go: '去更新',
      note: '更新 版本 升级 检查更新 全部更新 提交记录',
      items: [
        { kind: 'link', key: 'upgrade:panel', label: '检查更新与版本状态', value: '查看机器人服务和网页工作台版本', to: '/settings/upgrade', hay: norm('更新 版本 升级 检查更新 全部更新') },
      ],
    });
  }

  const about = aboutOf(data);
  const aboutHostTab = upLabel ? 'upgrade' : aboutLabel ? ABOUT_TAB.key : null;
  const aboutHostLabel = upLabel ?? aboutLabel;
  if (aboutHostTab && aboutHostLabel && about) {
    const targetTo = aboutTargetPath(!!upLabel);
    const items: SearchItem[] = [];
    const add = (key: string, lab: string, value: string): void => {
      items.push({ kind: 'link', key: `about:${key}`, label: lab, value, to: targetTo, hay: norm([lab, value].join(' ')) });
    };
    if (about.host) add('host', '主机名', about.host);
    add('harnesses', '可用运行环境', about.harnesses.join('、') || '一个都没启用');
    for (const [name, why] of about.down) add(`down:${name}`, name, `用不了：${why}`);
    if (about.hosting) add('hosting', '运行环境托管', [about.hosting.summary, about.hosting.next].filter(Boolean).join('；'));
    if (about.extensions.length) add('extensions', '已启用扩展', about.extensions.join('、'));
    out.push({
      id: 'about:all',
      tab: aboutHostTab,
      tabLabel: aboutHostLabel,
      title: '关于本机',
      look: 'links',
      go: '看详情',
      note: '关于本机 关于 主机 运行环境 托管 扩展 Harness 这台机器',
      items,
    });
  }
  return out;
}

/* ---------- 工作空间（B1） ---------- */
const WS_TO = '/settings/workspace';
const at = (where: string): string => `${WS_TO}?at=${where}`;

export function workspaceItems(data: Pick<SettingsData, 'home' | 'repos' | 'nodes'>): SearchItem[] {
  const out: SearchItem[] = [];
  const add = (key: string, label: string, value: string, to: string, also: string): void => {
    out.push({ kind: 'link', key: `workspace:${key}`, label, value, to, hay: norm([label, value, also].join(' ')) });
  };
  const home: SettingsHomePage | null = isPage<SettingsHomePage>(data.home) ? data.home : null;
  const repos: SettingsReposPage | null = isPage<SettingsReposPage>(data.repos) && Array.isArray(data.repos.items) ? data.repos : null;
  const nodes: SettingsNodesPage | null = isPage<SettingsNodesPage>(data.nodes) && Array.isArray(data.nodes.items) ? data.nodes : null;
  const homePath: string = home?.path || (repos?.home?.tail ? `…/${repos.home.tail.replace(/^(?:…|\.\.\.)?\/*/u, '')}` : '');
  if (homePath) add('home', '主目录', [homePath, home ? (home.kind === 'seeded' ? 'Covey 新建' : '已有目录') : ''].filter(Boolean).join(' · '), at('home'), 'home 工作目录 workdir 开工 接管');
  if (home) {
    const c = home.config;
    add('runs', '产物目录', c?.configured ? c.runs_template : '未设置，话题的输出放在 Covey 的状态目录里', at('home'), 'runs 输出 产物 模板 脚本目录 sessions');
    add('cache', '缓存和临时文件', c?.cache_env ? '放在产物目录' : '系统默认', at('home'), 'cache tmp tmpdir 临时 缓存 pip npm uv');
    const a = home.agents;
    add('agents', 'AGENTS.md', a ? (a.rules ? `Covey 标准段第 ${a.rules.version} 版 + 自己的约定 ${a.own_lines} 行` : '整份由你维护') : '还没有', at('agents'),
      'claude.md 打理规范 标准段 自己的约定 环境 规范');
    add('rules', '角色规则', '管家、负责人的默认规则（只读）和我的追加；这一轮带多少字', at('rules'),
      '规则 规矩 我的追加 追加 管家 负责人 默认规则 恢复默认 提示词 prompt 字数 这一轮');
    add('ignore', '搜索排除', home.ignore ? `.ignore · ${home.ignore.lines} 行` : '没有 .ignore', at('skills'), '.ignore ignore rg 忽略 排除');
    const skills = Array.isArray(home.skills) ? home.skills : [];
    add('skills', '技能', skills.length ? `.skills/ · ${skills.length} 项` : '没有 .skills/', at('skills'), 'skills skill .skills 技能');
  }
  if (repos) add('paths', '常用路径', `${repos.items.length} 条`, WS_TO, '仓库 目录 repos 路径 worktree');
  if (nodes) {
    const n: number = Array.isArray(nodes.rows) ? nodes.rows.length : nodes.items.length;
    add('devices', '本机与设备', `${n} 台`, at('devices'), '设备 机器 节点 监控 ssh devices nodes');
  }
  return out;
}

export function filterGroups(groups: SearchGroup[], q: string): SearchGroup[] {
  const terms: string[] = termsOf(q);
  if (!terms.length) return [];
  const head = (g: SearchGroup): string => norm(`${g.tabLabel} ${g.title}`);
  const out: SearchGroup[] = [];
  for (const g of groups) {
    const items: SearchItem[] = g.items.filter((it: SearchItem) => has(`${head(g)} ${it.hay}`, terms));
    if (items.length) out.push({ ...g, items });
  }
  if (out.length) return out;
  return groups.filter((g: SearchGroup) => has(`${head(g)} ${norm(g.note)}`, terms));
}

export function countByTab(found: SearchGroup[]): Record<string, number> {
  const n: Record<string, number> = {};
  for (const g of found) n[g.tab] = (n[g.tab] ?? 0) + g.items.length;
  return n;
}

export function whenLine(list: SettingsRow[]): string {
  const by = new Map<string, string[]>();
  for (const r of list) {
    const w: string = (r.when ?? '').trim();
    if (!w) continue;
    by.set(w, [...(by.get(w) ?? []), r.label]);
  }
  if (!by.size) return '';
  const ordered: [string, string[]][] = [...by.entries()].sort((a, b) => b[1].length - a[1].length);
  if (ordered.length === 1) return ordered[0][0];
  return [ordered[0][0], ...ordered.slice(1).map(([w, labels]: [string, string[]]) => `${labels.join('、')}：${w}`)].join('；');
}

export const sameWhen = (list: ReadonlyArray<{ when?: string }>): string =>
  [...new Set(list.map((x) => (x.when ?? '').trim()).filter((w: string) => w.length > 0))].join('；');
