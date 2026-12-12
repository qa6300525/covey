/**
 * 插件中心纯逻辑（零 React/DOM 依赖，单测 web/scripts/plugins.test.mjs）：
 * 状态词与色相、角标聚合、列表排序、市场 5 态、源健康提示、单路径 SVG 二维码与 PNG 导出、
 * 脱敏高亮切分、受限 JSON Schema 表单校验与脏检查、URL 参数编解码。
 */
import type {
  ModelCatalogHarness,
  PluginAuthState,
  PluginCatalogItem,
  PluginCategory,
  PluginConfigFieldSchema,
  PluginConfigSchema,
  PluginIndexData,
  PluginIndexItem,
  PluginManagedListField,
  PluginMarketSourceMeta,
  PluginModelBinding,
  PluginPermissionItem,
  PluginRunStatus,
  PluginSettingsFieldItem,
  PluginSettingsPageEntry,
  SettingsData,
  SettingsTab,
} from '@shared/api.interface';
import { PLUGIN_ID_RE } from '@shared/api.interface';
import { TOPIC_COLORS } from './look.gen';
import { canDo } from './webOps';

export const PLUGINS_TAB: SettingsTab = { key: 'plugins', label: '插件' };
export const PLUGINS_TO = '/settings/plugins';

/** Bridge 声明支持 plugin_op 时才启用插件中心接口；旧 Bridge 降级展示温和升级提示，零红字报错。 */
export const pluginsSupported = (ops: readonly string[] | undefined): boolean => canDo(ops, 'plugin_op');

export type PluginTone = 'done' | 'run' | 'wait' | 'fail' | 'stop';

export interface PluginStatusMeta {
  label: string;
  tone: PluginTone;
  sub?: string;
}

/** 8 态运行状态灯（严守 docs/ui.md 词表，不出现退役词） */
export const PLUGIN_STATUS_META: Readonly<Record<PluginRunStatus, PluginStatusMeta>> = {
  running: { label: '运行中', tone: 'done' },
  stopped: { label: '按需就绪', tone: 'done', sub: '要用时自动启动' },
  starting: { label: '启动中', tone: 'run' },
  needs_setup: { label: '待配置', tone: 'wait' },
  disabled: { label: '已停用', tone: 'stop' },
  error: { label: '出错', tone: 'fail' },
  error_paused: { label: '已熔断暂停', tone: 'fail' },
  incompatible: { label: '暂不兼容', tone: 'fail' },
};

export const PLUGIN_AUTH_META: Readonly<Record<PluginAuthState, { label: string; tone: PluginTone }>> = {
  none: { label: '无需登录', tone: 'stop' },
  signed_in: { label: '已登录', tone: 'done' },
  signed_out: { label: '未登录', tone: 'wait' },
  pending: { label: '等待确认', tone: 'run' },
  expired: { label: '登录已失效', tone: 'wait' },
  error: { label: '登录异常', tone: 'fail' },
  unknown: { label: '状态未知', tone: 'stop' },
};

export const PLUGIN_SOURCE_LABEL: Readonly<Record<PluginIndexItem['source'], string>> = {
  builtin: '内置',
  official: '官方开源',
  private: '公司私有',
  local: '本地开发',
};

export const PLUGIN_CAP_LABEL: Readonly<Record<string, string>> = {
  channel: '消息渠道',
  connector: '连接器',
  declarative: '对话工具',
  core_hook: '系统扩展',
  environment_adapter: '环境守护',
  acp_agent: '模型后端',
  quota_source: '额度查看',
  workbench: '工作台应用',
  model_gateway: '模型网关',
  background_monitor: '服务巡检',
};

/** 插件中心的图标类别：市场索引的四类，加上不走 category 的环境守护（运行环境适配）和系统内置扩展 */
export type PluginKind = PluginCategory | 'environment' | 'extension';

export const PLUGIN_KIND_LABEL: Readonly<Record<PluginKind, string>> = {
  channel: '消息渠道',
  connector: '连接器',
  tool: '工具与技能',
  agent: '模型与 Agent',
  environment: '环境守护',
  extension: '系统扩展',
};

/** 类别图标的底色，借话题身份色（只分清是哪类，不说状态），避开状态用的绿、橙、红；系统扩展不上色 */
export const PLUGIN_KIND_HUE: Readonly<Record<PluginKind, string | null>> = {
  channel: TOPIC_COLORS[6],
  connector: TOPIC_COLORS[5],
  tool: TOPIC_COLORS[10],
  agent: TOPIC_COLORS[9],
  environment: TOPIC_COLORS[11],
  extension: null,
};

/**
 * 插件属于哪一类（决定图标）。市场卡片用索引里的 category；已装列表和详情页没有这个字段，按能力推，
 * 顺序同市场构建时的缺省推断：渠道 > 模型 > 连接器 > 工具。运行环境适配和系统内置扩展先于 category 判断。
 */
const PLUGIN_CATEGORIES: ReadonlySet<string> = new Set(['channel', 'connector', 'tool', 'agent']);

export function pluginKindOf(
  item: Pick<PluginIndexItem, 'source' | 'version' | 'capabilities'> & { category?: PluginCategory },
): PluginKind {
  const caps: readonly string[] = item.capabilities ?? [];
  if (caps.includes('environment_adapter')) return 'environment';
  if (isBuiltinExtension(item)) return 'extension';
  if (item.category && PLUGIN_CATEGORIES.has(item.category)) return item.category;
  if (caps.includes('channel')) return 'channel';
  if (caps.includes('acp_agent') || caps.includes('model_gateway')) return 'agent';
  if (caps.includes('connector')) return 'connector';
  return 'tool';
}

/** 将发布方英文标识映射为自然中文，避免直接露开发包名 */
export function formatPluginPublisher(
  publisher: string | undefined,
  source?: PluginIndexItem['source'],
): string {
  const clean: string = String(publisher ?? '').trim();
  const low: string = clean.toLowerCase();
  if (low === 'covey internal') return '公司内部';
  if (low === 'covey' || low === 'covey official') return 'Covey 官方';
  if (clean) return clean;
  if (source === 'official') return 'Covey 官方';
  if (source === 'private') return '公司内部';
  if (source === 'builtin') return '系统内置';
  if (source === 'local') return '本地开发';
  return '';
}

const LOOPBACK_HOSTS: ReadonlySet<string> = new Set(['127.0.0.1', 'localhost', '[::1]', '::1']);

/**
 * 设置子页状态行的链接能不能点，能点就给出地址：https 都能点；本机回环地址（插件自己在本机开的页面）只在网页也是从
 * 本机打开时能点，别处打开时指不到那台机器，只写成文字。其他协议一律不给。
 */
export function statusLinkHref(raw: string | undefined, pageHost: string): string {
  const text: string = String(raw ?? '').trim();
  if (!text) return '';
  let url: URL;
  try {
    url = new URL(text);
  } catch {
    return '';
  }
  if (url.protocol === 'https:') return url.href;
  if (url.protocol === 'http:' && LOOPBACK_HOSTS.has(url.hostname) && LOOPBACK_HOSTS.has(pageHost)) return url.href;
  return '';
}

/** 判断条目是否为随系统版本自带的内置扩展（而非从插件市场安装的插件） */
export function isBuiltinExtension(
  item: Pick<PluginIndexItem, 'source' | 'version' | 'capabilities'>,
): boolean {
  return item.source === 'builtin'
    || item.version === 'bundled'
    || item.capabilities.includes('core_hook');
}

/** 列表行名字后面的一个词：正常不写，只在要人管时写；颜色只给状态 */
export function pluginRowWord(
  item: Pick<PluginIndexItem, 'enabled' | 'status' | 'auth_state' | 'attention'> & Partial<Pick<PluginIndexItem, 'upgrade_state'>>,
): { word: string; tone: PluginTone } | null {
  if (!item.enabled || item.status === 'disabled') return { word: '已停用', tone: 'stop' };
  if (item.status === 'error' || item.status === 'error_paused') return { word: '出错了', tone: 'fail' };
  if (item.status === 'incompatible') return { word: '版本不兼容', tone: 'fail' };
  const needsLogin: boolean = item.auth_state === 'signed_out' || item.auth_state === 'expired' || item.auth_state === 'error';
  if (item.status === 'needs_setup' || (item.attention && needsLogin)) return { word: needsLogin ? '要登录' : '要配置', tone: 'wait' };
  if (item.upgrade_state === 'needs_permission') return { word: '有新版本', tone: 'run' };
  if (item.attention) return { word: '要配置', tone: 'wait' };
  return null;
}

/** 权限清单说成人话：能力说明和额外权限（读家目录、发告警）逐条列，联网和本机目录各一行；数据目录、账号连接 id、外部写确认这类每个插件都一样的模板行不列 */
export function plainPermissionLines(perms: readonly PluginPermissionItem[] | undefined): {
  lines: string[];
  network: string;
  dirs: string[];
} {
  const lines: string[] = [];
  const dirs: string[] = [];
  let network = '';
  for (const p of perms ?? []) {
    const detail: string = String(p.detail ?? '').trim();
    if (!detail) continue;
    if (p.key === 'network_hosts') network = detail;
    else if (p.key.startsWith('host_dir_')) dirs.push(detail);
    else if (p.key.startsWith('summary_') || p.key.startsWith('grant_')) lines.push(detail);
  }
  return { lines, network, dirs };
}

/** 空缓存无筛选进入商店时自动触发一次 market_sync（会话内仅一次，防死循环） */
export function shouldAutoSyncEmptyMarket(opts: {
  supported: boolean;
  offline: boolean;
  view: 'installed' | 'market';
  catalogLoaded: boolean;
  catalogItemCount: number;
  hasFilter: boolean;
  alreadyAttempted: boolean;
  busy: boolean;
}): boolean {
  return opts.supported
    && !opts.offline
    && opts.view === 'market'
    && opts.catalogLoaded
    && opts.catalogItemCount === 0
    && !opts.hasFilter
    && !opts.alreadyAttempted
    && !opts.busy;
}

/** 格式化插件版本号：仅数字开头加 v，bundled 显示「随系统版本」，其他原样返回 */
export function formatPluginVersion(version: string): string {
  const clean: string = String(version ?? '').trim();
  if (!clean) return '';
  if (clean === 'bundled') return '随系统版本';
  return /^\d/u.test(clean) ? `v${clean}` : clean;
}

const ATTENTION_STATUSES: ReadonlySet<PluginRunStatus> = new Set([
  'needs_setup',
  'error',
  'error_paused',
  'incompatible',
]);

/** 单个插件是否需要用户介入（计入左栏角标，同一插件去重只计 1 次） */
export function pluginNeedsAttention(item: Pick<PluginIndexItem, 'attention' | 'status' | 'auth_state' | 'upgrade_state'>): boolean {
  if (item.attention) return true;
  if (ATTENTION_STATUSES.has(item.status)) return true;
  if (item.auth_state === 'expired' || item.auth_state === 'error') return true;
  return item.upgrade_state === 'needs_permission';
}

/** 聚合待处理插件数：优先按 items 逐条去重实算，items 为空时回退索引 attention_count */
export function pluginsAttentionCount(index: PluginIndexData | null | undefined): number {
  if (!index) return 0;
  if (Array.isArray(index.items) && index.items.length > 0) {
    let n = 0;
    for (const item of index.items) {
      if (pluginNeedsAttention(item)) n += 1;
    }
    return n;
  }
  return typeof index.attention_count === 'number' && index.attention_count > 0 ? index.attention_count : 0;
}

/** 手机设置首页「插件」副文案 */
export function pluginsHomeSummary(index: PluginIndexData | null | undefined): string {
  if (!index || !Array.isArray(index.items)) return '';
  const installed: PluginIndexItem[] = index.items.filter((it: PluginIndexItem) => !isBuiltinExtension(it));
  const attn: number = pluginsAttentionCount(index);
  if (!installed.length) return '还没有安装';
  return attn > 0 ? `已装 ${installed.length} 个 · ${attn} 个要处理` : `已装 ${installed.length} 个`;
}

/** 已装列表排序：需介入置顶 → 运行中/启动中/按需就绪 → 已停用；同组按名称排 */
function sortRank(item: PluginIndexItem): number {
  if (pluginNeedsAttention(item)) return 0;
  if (item.status === 'running' || item.status === 'starting' || item.status === 'stopped') return 1;
  return 2;
}

export function sortInstalledPlugins(items: readonly PluginIndexItem[]): PluginIndexItem[] {
  return [...items].sort((a: PluginIndexItem, b: PluginIndexItem) => {
    const diff: number = sortRank(a) - sortRank(b);
    if (diff !== 0) return diff;
    return a.name.localeCompare(b.name, 'zh-CN');
  });
}

/**
 * 字符串枚举用分段按钮还是下拉：选项少且每个都短时才用分段按钮；
 * 选项文字一长，分段按钮会把左边的标题挤成一字一行，改用下拉。
 */
export function enumControlKind(labels: readonly string[]): 'seg' | 'select' {
  if (labels.length > 4) return 'select';
  const total: number = labels.reduce((n: number, l: string) => n + l.length, 0);
  return labels.every((l: string) => l.length <= 4) && total <= 12 ? 'seg' : 'select';
}

/** 配置 Schema 里“键”或“分组.键”处的字段 */
export function schemaFieldAt(schema: PluginConfigSchema | undefined, path: string): PluginConfigFieldSchema | undefined {
  const [head, tail] = path.split('.', 2);
  const top: PluginConfigFieldSchema | undefined = schema?.properties?.[head];
  if (!tail) return top;
  return top?.properties?.[tail];
}

/** 市场条目 5 种安装态 */
export type MarketCardState = 'install' | 'upgrade' | 'installed' | 'elsewhere' | 'problem';

export function marketCardState(
  item: Pick<PluginCatalogItem, 'id' | 'version' | 'incompatible_reason' | 'managed_elsewhere'>,
  installed: PluginIndexItem | undefined,
): { state: MarketCardState; reason?: string } {
  if (item.incompatible_reason) {
    return { state: 'problem', reason: item.incompatible_reason };
  }
  if (item.managed_elsewhere) {
    return { state: 'elsewhere' };
  }
  if (!installed) return { state: 'install' };
  if (installed.source === 'builtin' || installed.source === 'local') {
    return { state: 'elsewhere' };
  }
  if (installed.upgradable_to || installed.version !== item.version) {
    return { state: 'upgrade' };
  }
  return { state: 'installed' };
}

export interface MarketSourceBanner {
  tone: 'fail' | 'wait' | 'neutral';
  text: string;
  locked: boolean;
  retryable: boolean;
}

/** 源健康分级提示：官方源验签失败红条锁死，断网中性灰提示允许缓存，私有源报错琥珀可重试 */
export function marketSourceBanner(source: PluginMarketSourceMeta): MarketSourceBanner | null {
  if (source.quarantined || (source.kind === 'official' && (source.signature === 'invalid' || source.signature === 'key_changed'))) {
    return {
      tone: 'fail',
      text: `${source.name}签名校验未通过，已暂时禁止从该源安装`,
      locked: true,
      retryable: true,
    };
  }
  if (source.error) {
    if (source.kind === 'official') {
      return {
        tone: 'neutral',
        text: `${source.name}刷新没成功，先看缓存目录（${source.error}）`,
        locked: false,
        retryable: true,
      };
    }
    return {
      tone: 'wait',
      text: `${source.name}暂时拉不到：${source.error}`,
      locked: false,
      retryable: true,
    };
  }
  return null;
}

/** 市场筛选（来源、分类或能力、搜索词） */
export function filterMarketItems(
  items: readonly PluginCatalogItem[],
  opts: { source?: string; cat?: string; q?: string },
): PluginCatalogItem[] {
  const src: string = (opts.source ?? '').trim();
  const cat: string = (opts.cat ?? '').trim();
  const terms: string[] = (opts.q ?? '').toLowerCase().trim().split(/\s+/u).filter(Boolean);
  return items.filter((it: PluginCatalogItem) => {
    if (src && src !== 'all' && it.source !== src && it.market_id !== src) return false;
    if (cat && cat !== 'all') {
      const byCat: boolean = it.category === cat;
      const byCap: boolean = it.capabilities.includes(cat as PluginIndexItem['capabilities'][number])
        || (cat === 'agent' && it.capabilities.includes('acp_agent'))
        || (cat === 'tool' && it.capabilities.includes('declarative') && !it.capabilities.includes('channel'));
      if (!byCat && !byCap) return false;
    }
    if (!terms.length) return true;
    const hay: string = [
      it.id,
      it.name,
      it.summary,
      it.publisher,
      formatPluginPublisher(it.publisher, it.source),
      ...it.capabilities.map((c) => PLUGIN_CAP_LABEL[c] ?? c),
    ].join(' ').toLowerCase();
    return terms.every((t: string) => hay.includes(t));
  });
}

/** 仅放行 https:// 外链（插件主页、原应用会话链接） */
export function safeHttpsUrl(raw: string | undefined | null): string | null {
  if (!raw || typeof raw !== 'string') return null;
  const trimmed: string = raw.trim();
  if (!/^https:\/\/[^\s]+$/iu.test(trimmed)) return null;
  try {
    const u = new URL(trimmed);
    return u.protocol === 'https:' ? u.href : null;
  } catch {
    return null;
  }
}

/** 校验插件 ID 合法性 */
export const isValidPluginId = (id: string | undefined): id is string =>
  typeof id === 'string' && PLUGIN_ID_RE.test(id);

const CRC_TABLE: Uint32Array = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (const b of bytes) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type: string, data: Uint8Array): Uint8Array {
  const out = new Uint8Array(12 + data.length);
  const view = new DataView(out.buffer);
  view.setUint32(0, data.length);
  for (let i = 0; i < 4; i += 1) out[4 + i] = type.charCodeAt(i);
  out.set(data, 8);
  view.setUint32(8 + data.length, crc32(out.subarray(4, 8 + data.length)));
  return out;
}

/** zlib 包一层不压缩的 deflate 块：二维码图只有几十 KB，不值得为压缩引依赖 */
function zlibStored(raw: Uint8Array): Uint8Array {
  const blocks: number = Math.max(1, Math.ceil(raw.length / 65535));
  const out = new Uint8Array(2 + raw.length + blocks * 5 + 4);
  out[0] = 0x78;
  out[1] = 0x01;
  let at = 2;
  for (let i = 0; i < blocks; i += 1) {
    const part: Uint8Array = raw.subarray(i * 65535, Math.min(raw.length, (i + 1) * 65535));
    out[at] = i === blocks - 1 ? 1 : 0;
    out[at + 1] = part.length & 0xff;
    out[at + 2] = part.length >>> 8;
    out[at + 3] = ~part.length & 0xff;
    out[at + 4] = (~part.length >>> 8) & 0xff;
    out.set(part, at + 5);
    at += 5 + part.length;
  }
  let a = 1;
  let b = 0;
  for (const byte of raw) {
    a = (a + byte) % 65521;
    b = (b + a) % 65521;
  }
  new DataView(out.buffer).setUint32(at, ((b << 16) | a) >>> 0);
  return out;
}

/**
 * 把 0/1 字符串点阵画成黑白 PNG 字节（每模块 scale 像素，四周 quiet 模块白边）。
 * 纯代码编码、不靠 canvas：手机上长按能存图、能识别，单测里也能核对是合法 PNG。
 */
export function qrPngBytes(rows: readonly string[], scale = 12, quiet = 2): Uint8Array<ArrayBuffer> {
  const n: number = rows.length;
  const size: number = Math.max(1, (n + quiet * 2) * scale);
  const stride: number = Math.ceil(size / 8);
  const raw = new Uint8Array((stride + 1) * size).fill(0xff);
  for (let y = 0; y < size; y += 1) {
    const line: number = y * (stride + 1);
    raw[line] = 0; // 每行开头的过滤方式：不过滤
    const row: string = rows[Math.floor(y / scale) - quiet] ?? '';
    for (let x = 0; x < size; x += 1) {
      if (row[Math.floor(x / scale) - quiet] !== '1') continue;
      raw[line + 1 + (x >> 3)] &= ~(0x80 >> (x & 7));
    }
  }
  const header = new Uint8Array(13);
  const hv = new DataView(header.buffer);
  hv.setUint32(0, size);
  hv.setUint32(4, size);
  header[8] = 1; // 1 位灰度：0 黑 1 白
  header[9] = 0;
  const parts: Uint8Array[] = [
    new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', header),
    pngChunk('IDAT', zlibStored(raw)),
    pngChunk('IEND', new Uint8Array(0)),
  ];
  const out: Uint8Array<ArrayBuffer> = new Uint8Array(parts.reduce((sum: number, part: Uint8Array) => sum + part.length, 0));
  let at = 0;
  for (const part of parts) {
    out.set(part, at);
    at += part.length;
  }
  return out;
}

/** 二维码 PNG 的 data URL，给 <img> 直接显示 */
export function qrPngDataUrl(rows: readonly string[], scale = 12, quiet = 2): string {
  const bytes: Uint8Array = qrPngBytes(rows, scale, quiet);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return `data:image/png;base64,${btoa(bin)}`;
}

export type SavePngOutcome = 'downloaded' | 'shared' | 'cancelled' | 'manual';

/**
 * 保存一张 PNG：电脑上用 blob 链接下载；手机上能分享文件的调系统分享（存进相册），
 * 不能的（不少内嵌 WebView）返回 manual，让页面提示长按图片保存。
 * 不对 data: 链接点 download：iOS Safari 和内嵌 WebView 会存成一个叫 data 的文件。
 * 要在点击回调里同步调用：系统分享要求还在用户这次点击里。
 */
export function savePngFile(bytes: Uint8Array<ArrayBuffer>, filename: string, desktop: boolean): Promise<SavePngOutcome> {
  const blob = new Blob([bytes], { type: 'image/png' });
  if (!desktop) {
    const file = new File([blob], filename, { type: 'image/png' });
    if (typeof navigator.share !== 'function' || !navigator.canShare?.({ files: [file] })) {
      return Promise.resolve('manual');
    }
    return navigator.share({ files: [file] }).then(
      (): SavePngOutcome => 'shared',
      (err: unknown): SavePngOutcome => (err instanceof Error && err.name === 'AbortError' ? 'cancelled' : 'manual'),
    );
  }
  const href: string = URL.createObjectURL(blob);
  const a: HTMLAnchorElement = document.createElement('a');
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 30_000);
  return Promise.resolve('downloaded');
}

/** 把含 *** 脱敏标记的日志行拆成纯 React 片段，绝不拼接 HTML */
export function splitRedactedText(text: string): Array<{ text: string; redacted: boolean }> {
  if (!text) return [];
  const parts: string[] = text.split(/(\*{3,})/u);
  const out: Array<{ text: string; redacted: boolean }> = [];
  for (const part of parts) {
    if (!part) continue;
    out.push({ text: part, redacted: /^\*{3,}$/u.test(part) });
  }
  return out;
}

function formatMsClock(ms: number): string {
  const d = new Date(ms);
  if (Number.isNaN(d.getTime())) return '--:--:--';
  const pad = (v: number): string => String(v).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** 格式化时间戳（秒、毫秒、数字串、ISO 串或 HH:mm:ss）为 HH:mm:ss（日志抽屉行首） */
export function formatLogClock(at: string | number): string {
  if (typeof at === 'string') {
    const trimmed: string = at.trim();
    if (!trimmed) return '--:--:--';
    if (/^\d{2}:\d{2}:\d{2}$/u.test(trimmed)) return trimmed;
    if (/^\d+(?:\.\d+)?$/u.test(trimmed)) {
      const num: number = Number(trimmed);
      if (!Number.isFinite(num)) return '--:--:--';
      return formatMsClock(num > 1e12 ? num : num * 1000);
    }
    const parsed: number = Date.parse(trimmed);
    return Number.isFinite(parsed) ? formatMsClock(parsed) : trimmed;
  }
  if (!Number.isFinite(at)) return '--:--:--';
  return formatMsClock(at > 1e12 ? at : at * 1000);
}

export interface OptimisticToggleState {
  target: boolean;
  baseRev: string;
  pending: boolean;
}

/** 插件详情页启停开关乐观态：点击后先显示目标态，等服务端推送同步或失败回滚 */
export function resolveOptimisticEnabled(serverEnabled: boolean, optimistic: OptimisticToggleState | null): boolean {
  return optimistic ? optimistic.target : serverEnabled;
}

/** 乐观启停态何时可以清理：仅在请求结束后，服务端状态已追平或推来更新版本时才退出乐观覆盖 */
export function shouldClearOptimisticToggle(
  serverEnabled: boolean,
  optimistic: OptimisticToggleState | null,
  currentRev: string,
): boolean {
  if (!optimistic || optimistic.pending) return false;
  if (serverEnabled === optimistic.target) return true;
  return Boolean(currentRev) && currentRev !== optimistic.baseRev;
}

/** 纯网页（未连接飞书机器人）模式下，对依赖飞书机器人的「代答」内联子区返回柔和说明而非报错 */
export function pluginPageUnavailableNotice(
  page: Pick<PluginSettingsPageEntry, 'id' | 'replaces'>,
  feishuEnabled: boolean | undefined,
): string | null {
  if (feishuEnabled !== false) return null;
  if (page.replaces === 'proxy' || page.id === 'proxy') {
    return '当前为纯网页模式，未连接飞书机器人。代答需连接飞书机器人后开启，可先在终端运行 ./install 接入飞书机器人。';
  }
  return null;
}

/** 稳定比较两份受限配置草稿是否发生改动（深比较对象/数组/基本值） */
function stableEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v: unknown, i: number) => stableEqual(v, b[i]));
  }
  if (typeof a === 'object' && typeof b === 'object' && !Array.isArray(a) && !Array.isArray(b)) {
    const ao = a as Record<string, unknown>;
    const bo = b as Record<string, unknown>;
    const aKeys: string[] = Object.keys(ao).filter((k: string) => ao[k] !== undefined);
    const bKeys: string[] = Object.keys(bo).filter((k: string) => bo[k] !== undefined);
    if (aKeys.length !== bKeys.length) return false;
    return aKeys.every((k: string) => stableEqual(ao[k], bo[k]));
  }
  return false;
}

export function isConfigDirty(saved: Record<string, unknown>, draft: Record<string, unknown>): boolean {
  return !stableEqual(saved, draft);
}

/** 深拷贝普通配置值（用于编辑草稿与还原） */
export function cloneConfigValues(values: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(values)) {
    if (Array.isArray(v)) out[k] = [...v];
    else if (v && typeof v === 'object') out[k] = cloneConfigValues(v as Record<string, unknown>);
    else out[k] = v;
  }
  return out;
}

/** 读取点分隔路径（支持顶层 1 层 object 分组字段如 "agent.prefix"） */
export function readConfigPath(values: Record<string, unknown>, path: string): unknown {
  const dot: number = path.indexOf('.');
  if (dot < 0) return values[path];
  const group: string = path.slice(0, dot);
  const key: string = path.slice(dot + 1);
  const sub = values[group];
  return sub && typeof sub === 'object' && !Array.isArray(sub) ? (sub as Record<string, unknown>)[key] : undefined;
}

/** 写入点分隔路径（返回新对象） */
export function writeConfigPath(values: Record<string, unknown>, path: string, nextVal: unknown): Record<string, unknown> {
  const dot: number = path.indexOf('.');
  if (dot < 0) return { ...values, [path]: nextVal };
  const group: string = path.slice(0, dot);
  const key: string = path.slice(dot + 1);
  const prev = values[group];
  const prevObj: Record<string, unknown> = prev && typeof prev === 'object' && !Array.isArray(prev)
    ? (prev as Record<string, unknown>)
    : {};
  return { ...values, [group]: { ...prevObj, [key]: nextVal } };
}

/** 按受限 JSON Schema 对字段做前端预检，返回 { fieldPath: 中文报错 } */
function validateField(
  path: string,
  field: PluginConfigFieldSchema,
  val: unknown,
  required: boolean,
  errors: Record<string, string>,
): void {
  const empty: boolean = val === undefined
    || val === null
    || val === ''
    || (Array.isArray(val) && val.length === 0)
    || (field.format === 'model_binding'
      && typeof val === 'object'
      && !Array.isArray(val)
      && Object.values(val as Record<string, unknown>).every((v) => !String(v ?? '').trim()));
  if (empty) {
    if (required) errors[path] = `请填写${field.title || path}`;
    return;
  }
  if (field.type === 'string') {
    const s: string = typeof val === 'string' ? val : String(val);
    if (typeof field.min_length === 'number' && s.length < field.min_length) {
      errors[path] = `至少需要 ${field.min_length} 个字`;
      return;
    }
    if (typeof field.max_length === 'number' && s.length > field.max_length) {
      errors[path] = `最多 ${field.max_length} 个字`;
      return;
    }
    if (field.format === 'uri' && !/^https?:\/\/[^\s]+$/iu.test(s.trim())) {
      errors[path] = '请填写完整的 http:// 或 https:// 地址';
      return;
    }
    if (field.format === 'email' && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/u.test(s.trim())) {
      errors[path] = '邮箱格式不对';
      return;
    }
    if (field.pattern) {
      try {
        if (!new RegExp(field.pattern, 'u').test(s)) {
          errors[path] = '格式不符合要求';
          return;
        }
      } catch {
        /* 忽略非法正则 */
      }
    }
  } else if (field.type === 'number' || field.type === 'integer') {
    const n: number = typeof val === 'number' ? val : Number(val);
    if (!Number.isFinite(n)) {
      errors[path] = '请填写数字';
      return;
    }
    if (field.type === 'integer' && !Number.isInteger(n)) {
      errors[path] = '请填写整数';
      return;
    }
    if (typeof field.minimum === 'number' && n < field.minimum) {
      errors[path] = `不能小于 ${field.minimum}`;
      return;
    }
    if (typeof field.maximum === 'number' && n > field.maximum) {
      errors[path] = `不能大于 ${field.maximum}`;
      return;
    }
  }
}

export function validateConfigSchema(
  schema: PluginConfigSchema | undefined,
  draft: Record<string, unknown>,
): Record<string, string> {
  const errors: Record<string, string> = {};
  if (!schema?.properties) return errors;
  const topReq = new Set<string>(schema.required ?? []);
  for (const [k, field] of Object.entries(schema.properties)) {
    if (field.type === 'object' && field.format !== 'model_binding' && field.properties) {
      const subReq = new Set<string>(field.required ?? []);
      const subVal = draft[k];
      const subObj: Record<string, unknown> = subVal && typeof subVal === 'object' && !Array.isArray(subVal)
        ? (subVal as Record<string, unknown>)
        : {};
      for (const [sk, sf] of Object.entries(field.properties)) {
        validateField(`${k}.${sk}`, sf, subObj[sk], subReq.has(sk), errors);
      }
    } else {
      validateField(k, field, draft[k], topReq.has(k), errors);
    }
  }
  return errors;
}

export interface PluginsQueryState {
  view: 'installed' | 'market';
  source: string;
  cat: string;
  q: string;
  pick: string;
  action: string;
  /** 只走登录的某一步（凭证 id），空则按缺的顺序全走 */
  track: string;
  drawer: string;
}

export function parsePluginsQuery(sp: URLSearchParams): PluginsQueryState {
  return {
    view: sp.get('view') === 'market' ? 'market' : 'installed',
    source: sp.get('source') ?? 'all',
    cat: sp.get('cat') ?? 'all',
    q: sp.get('q') ?? '',
    pick: sp.get('pick') ?? '',
    action: sp.get('action') ?? '',
    track: sp.get('track') ?? '',
    drawer: sp.get('drawer') ?? '',
  };
}

export function isValidPageId(id: string | undefined): boolean {
  return Boolean(id && /^[a-z0-9][a-z0-9_-]{0,31}$/u.test(id));
}

/** 找出接管顶层「代答」导航的插件设置页（优先读后端下发的 proxy_redirect，其次查已启用插件清单） */
export function findProxyPluginPage(
  settings: SettingsData | null | undefined,
  pluginsIndex: PluginIndexData | null | undefined,
): { pluginId: string; pageId: string; title: string } | null {
  const redir = settings?.proxy_redirect;
  if (redir && isValidPluginId(redir.plugin_id) && isValidPageId(redir.page_id)) {
    return {
      pluginId: redir.plugin_id,
      pageId: redir.page_id,
      title: redir.title || '代答设置',
    };
  }
  const items: PluginIndexItem[] = pluginsIndex?.items ?? [];
  for (const item of items) {
    if (!item.enabled || !item.settings_pages?.length) continue;
    const hit: PluginSettingsPageEntry | undefined = item.settings_pages.find((p) => p.replaces === 'proxy');
    if (hit && isValidPageId(hit.id)) {
      return { pluginId: item.id, pageId: hit.id, title: hit.title || '代答设置' };
    }
  }
  return null;
}

/** 规范化 4 级模型绑定值（兼容旧字符串 "harness:model" 与新对象 {harness, provider, model, effort}） */
export function normalizeModelBinding(raw: unknown): PluginModelBinding {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    const obj = raw as Record<string, unknown>;
    const out: PluginModelBinding = {};
    const h = typeof obj.harness === 'string' ? obj.harness.trim() : '';
    const p = typeof obj.provider === 'string' ? obj.provider.trim() : '';
    const m = typeof obj.model === 'string' ? obj.model.trim() : '';
    const e = typeof obj.effort === 'string' ? obj.effort.trim() : '';
    if (h) out.harness = h;
    if (p) out.provider = p;
    if (m) out.model = m;
    if (e) out.effort = e;
    return out;
  }
  if (typeof raw === 'string' && raw.trim()) {
    const text = raw.trim();
    const idx = text.indexOf(':');
    if (idx > 0) {
      return { harness: text.slice(0, idx).trim(), model: text.slice(idx + 1).trim() };
    }
    return { model: text };
  }
  return {};
}

/** 将 4 级模型绑定格式化为按钮可读摘要 */
export function formatModelBindingLabel(raw: unknown, catalog: readonly ModelCatalogHarness[]): string {
  const binding = normalizeModelBinding(raw);
  if (!binding.harness && !binding.model) return '跟随默认模型';
  const hEntry = catalog.find((h) => h.harness === binding.harness);
  const hLabel = hEntry?.label || binding.harness || '';
  let mLabel = binding.model || '';
  let eLabel = binding.effort || '';
  if (hEntry) {
    for (const prov of hEntry.providers) {
      if (binding.provider && prov.id !== binding.provider) continue;
      const mEntry = prov.models.find((m) => m.id === binding.model);
      if (mEntry) {
        mLabel = mEntry.label || mEntry.id;
        if (binding.effort) {
          const eEntry = mEntry.efforts.find((ef) => ef.value === binding.effort);
          eLabel = eEntry?.label || binding.effort;
        }
        break;
      }
    }
  }
  return [hLabel, mLabel, eLabel].filter(Boolean).join(' · ') || '跟随默认模型';
}

const MANAGED_LIST_TONE_MAP: Readonly<Record<string, PluginTone>> = {
  ok: 'done',
  done: 'done',
  run: 'run',
  wait: 'wait',
  warn: 'wait',
  fail: 'fail',
  stop: 'stop',
};

/** 将受管列表条目的状态 tone 映射为统一色相类（ok→done、warn→wait） */
export function managedListToneClass(tone: string | undefined): PluginTone {
  return MANAGED_LIST_TONE_MAP[String(tone ?? '').trim().toLowerCase()] ?? 'stop';
}

/** 按受管列表表单字段定义生成初始值表（select 无预设值时落到第一项） */
export function managedListInitialValues(fields: readonly PluginManagedListField[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const field of fields) {
    if (typeof field.value === 'string' && field.value) {
      out[field.name] = field.value;
    } else if (field.type === 'select') {
      out[field.name] = field.options?.[0]?.value ?? '';
    } else {
      out[field.name] = '';
    }
  }
  return out;
}

/** 校验并整理受管列表表单输入；缺少必填项时返回明确错误文案且不改动原始输入 */
export function validateManagedListValues(
  fields: readonly PluginManagedListField[],
  values: Readonly<Record<string, string>>,
): { ok: true; payload: Record<string, string> } | { ok: false; error: string } {
  const payload: Record<string, string> = {};
  for (const field of fields) {
    const raw: string = String(values[field.name] ?? '').trim();
    if (field.required && !raw) {
      return { ok: false, error: `请先填写「${field.label}」` };
    }
    if (field.type === 'select' && field.options?.length && raw && !field.options.some((o) => o.value === raw)) {
      return { ok: false, error: `「${field.label}」所选项不在可选范围` };
    }
    payload[field.name] = raw;
  }
  return { ok: true, payload };
}

/** 解析 status 行可选的一键复制命令：空串或纯空白返回 null，按钮文案默认「复制命令」 */
export function statusCopySpec(
  field: Pick<PluginSettingsFieldItem, 'copy_text' | 'copy_label'>,
): { text: string; label: string } | null {
  const text: string = typeof field.copy_text === 'string' ? field.copy_text.trim() : '';
  if (!text) return null;
  const label: string = typeof field.copy_label === 'string' && field.copy_label.trim()
    ? field.copy_label.trim()
    : '复制命令';
  return { text, label };
}
