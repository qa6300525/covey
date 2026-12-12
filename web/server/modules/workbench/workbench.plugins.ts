/**
 * 插件中心与工作台通用 App/聊天插件发件形状校验、敏感载荷擦除与回执整形（数据约定 v80/v81）。
 * 纯函数不碰库、不带 Nest 装饰器，供服务端与 node:test 单测共用。
 */
import {
  PLUGIN_HEAVY_READ_ACTIONS,
  PLUGIN_ID_RE,
  PLUGIN_IM_ATTACHMENT_TYPES,
  PLUGIN_IM_AVATAR_KEYS_MAX,
  PLUGIN_IM_CHAT_FILTERS,
  PLUGIN_IM_EMOJI_KEYS_MAX,
  PLUGIN_IM_FORWARD_COMMENT_MAX_CHARS,
  PLUGIN_IM_FORWARD_MODES,
  PLUGIN_IM_FORWARD_MSGS_MAX,
  PLUGIN_IM_FORWARD_TARGETS_MAX,
  PLUGIN_IM_LINK_PREVIEW_MAX,
  PLUGIN_IM_LINK_URL_MAX_CHARS,
  PLUGIN_IM_MEDIA_KINDS,
  PLUGIN_IM_READ_STATE_MSGS_MAX,
  PLUGIN_IM_RESOURCE_KINDS,
  PLUGIN_IM_RESOURCES_MAX,
  PLUGIN_IM_SEARCH_SENDERS_MAX,
  PLUGIN_IM_SEND_FORMATS,
  PLUGIN_OP_ACTIONS,
  PLUGIN_READ_ACTIONS,
  PLUGIN_READ_DEDUPE_ACTIONS,
  PLUGIN_SENSITIVE_DATA_ACTIONS,
  UPLOAD_MAX_BYTES,
  UPLOAD_MAX_FILES,
  type PluginImAttachmentType,
  type PluginImChatFilter,
  type PluginImForwardMode,
  type PluginImLinkPreviewItem,
  type PluginImMediaKind,
  type PluginImMention,
  type PluginImResourceKind,
  type PluginImSendFormat,
  type PluginImTarget,
  type PluginOpAction,
  type PluginOpPayload,
  type PluginOpResultData,
  type SayFile,
} from '@shared/api.interface';
import { isObj, str } from './workbench.util';

const UPLOAD_ID_RE = /^[0-9a-f]{32}$/u;

const SECRET_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/u;
const TRACK_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;
const MARKET_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;
const SESSION_ID_RE = /^[A-Za-z0-9_.:-]{1,96}$/u;
const DIGEST_RE = /^[A-Za-z0-9_.:-]{8,128}$/u;
const VERSION_RE = /^[A-Za-z0-9._+-]{1,64}$/u;
const PIN_RE = /^\d{4,12}$/u;
const ENTRY_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;
const CLIENT_ID_RE = /^[A-Za-z0-9_.:-]{1,50}$/u;
const ACTION_ID_RE = /^[A-Za-z0-9_.:-]{1,64}$/u;
/** 网页图片编号（Covey 传图时按内容哈希取的十六进制） */
const IMAGE_ID_RE = /^[0-9a-f]{16,64}$/u;

export const PLUGIN_SECRET_MAX_BYTES = 16 * 1024;
export const PLUGIN_CONFIG_MAX_BYTES = 64 * 1024;
export const PLUGIN_IM_SEND_MAX_BYTES = 20 * 1024;
export const PLUGIN_IM_TEXT_MAX_BYTES = 12 * 1024;
export const PLUGIN_WORKBENCH_MAX_BYTES = 32 * 1024;
export const PLUGIN_SENSITIVE_DATA_TTL_MS = 60 * 1000;
const PLUGIN_FIELDS_MAX = 16;
const PLUGIN_FIELD_VAL_MAX = 1024;
const PLUGIN_IM_MENTIONS_MAX = 50;
const PLUGIN_IM_TOPIC_TITLE_MAX_CHARS = 200;
const PLUGIN_IM_POS_MAX = Number.MAX_SAFE_INTEGER;

export const isPluginOpAction = (v: unknown): v is PluginOpAction =>
  typeof v === 'string' && (PLUGIN_OP_ACTIONS as readonly string[]).includes(v);

export const isPluginReadAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_READ_ACTIONS as readonly string[]).includes(v);

export const isPluginHeavyReadAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_HEAVY_READ_ACTIONS as readonly string[]).includes(v);

export const isPluginReadDedupeAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_READ_DEDUPE_ACTIONS as readonly string[]).includes(v);

export const isPluginSensitiveDataAction = (v: unknown): boolean =>
  typeof v === 'string' && (PLUGIN_SENSITIVE_DATA_ACTIONS as readonly string[]).includes(v);

const checkAllowedKeys = (payload: Record<string, unknown>, allowed: readonly string[], action: string): string | null => {
  const extra: string | undefined = Object.keys(payload).find((k: string) => !allowed.includes(k));
  return extra ? `plugin_op(${action}) 不认识 ${extra}` : null;
};

const reqPluginId = (payload: Record<string, unknown>, action: string): string | { error: string } => {
  const id: string = str(payload.plugin_id).trim();
  if (!PLUGIN_ID_RE.test(id)) return { error: `plugin_op(${action}) 的 plugin_id 不合法` };
  return id;
};

const isErr = (v: unknown): v is { error: string } => typeof v === 'object' && v !== null;

const optId = (v: unknown, re: RegExp, label: string): string | undefined | { error: string } => {
  if (v === undefined || v === '') return undefined;
  if (typeof v !== 'string' || !re.test(v.trim())) return { error: `${label} 不合法` };
  return v.trim();
};

const optText = (v: unknown, maxLen: number, label: string, required = false): string | undefined | { error: string } => {
  if (v === undefined || v === '') return required ? { error: `${label} 不能为空` } : undefined;
  if (typeof v !== 'string' || v.includes('\0')) return { error: `${label} 不合法` };
  const clean: string = v.trim();
  if (required && !clean) return { error: `${label} 不能为空` };
  if (Array.from(clean).length > maxLen) return { error: `${label} 最多 ${maxLen} 字` };
  return clean || undefined;
};

const optInt = (v: unknown, lo: number, hi: number, label: string): number | undefined | { error: string } => {
  if (v === undefined) return undefined;
  if (typeof v !== 'number' || !Number.isInteger(v) || v < lo || v > hi) {
    return { error: `${label} 要在 ${lo} 到 ${hi} 之间` };
  }
  return v;
};

const optBool = (v: unknown, label: string): boolean | undefined | { error: string } => {
  if (v === undefined) return undefined;
  if (typeof v !== 'boolean') return { error: `${label} 要是布尔` };
  return v;
};

type ParseRes<T> = { ok: boolean; value?: T; error?: string };

const parseImTarget = (raw: unknown): ParseRes<PluginImTarget> => {
  if (!isObj(raw)) return { ok: false, error: 'target 要是对象' };
  const rec = raw as Record<string, unknown>;
  const extra: string | undefined = Object.keys(rec).find((k: string) => k !== 'kind' && k !== 'contact_id');
  if (extra) return { ok: false, error: `target 不认识 ${extra}` };
  if (rec.kind !== 'contact') return { ok: false, error: 'target.kind 只能是 contact' };
  const cid = optText(rec.contact_id, 128, 'target.contact_id', true);
  if (isErr(cid)) return { ok: false, error: cid.error };
  return { ok: true, value: { kind: 'contact', contact_id: cid as string } };
};

const parseImMentions = (raw: unknown): ParseRes<PluginImMention[] | undefined> => {
  if (raw === undefined) return { ok: true, value: undefined };
  if (!Array.isArray(raw)) return { ok: false, error: 'mentions 要是数组' };
  if (raw.length > PLUGIN_IM_MENTIONS_MAX) return { ok: false, error: `mentions 最多 ${PLUGIN_IM_MENTIONS_MAX} 项` };
  const out: PluginImMention[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const item: unknown = raw[i];
    if (!isObj(item)) return { ok: false, error: `mentions[${i}] 要是对象` };
    const rec = item as Record<string, unknown>;
    const extra: string | undefined = Object.keys(rec).find((k: string) => k !== 'id' && k !== 'name' && k !== 'is_all');
    if (extra) return { ok: false, error: `mentions[${i}] 不认识 ${extra}` };
    const mid = optText(rec.id, 128, `mentions[${i}].id`, true);
    if (isErr(mid)) return { ok: false, error: mid.error };
    const mname = optText(rec.name, 80, `mentions[${i}].name`, true);
    if (isErr(mname)) return { ok: false, error: mname.error };
    const isAll = optBool(rec.is_all, `mentions[${i}].is_all`);
    if (isErr(isAll)) return { ok: false, error: isAll.error };
    out.push({ id: mid as string, name: mname as string, ...(isAll ? { is_all: true } : {}) });
  }
  return { ok: true, value: out };
};

/** 页面给的一串编号（消息、会话、表情 key）：非空列表，逐项去首尾空白、按先后去重；和 Bridge 的 _id_list 同一套规则 */
const parseIdList = (raw: unknown, label: string, most: number, maxLen = 128): ParseRes<string[]> => {
  if (!Array.isArray(raw) || raw.length === 0) return { ok: false, error: `${label} 要是非空列表` };
  if (raw.length > most) return { ok: false, error: `${label} 一次最多 ${most} 个` };
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item !== 'string' || !item.trim() || item.includes('\0') || item.trim().length > maxLen) {
      return { ok: false, error: `${label} 里有不合法的项` };
    }
    if (!out.includes(item.trim())) out.push(item.trim());
  }
  return { ok: true, value: out };
};

/** im_link_preview 的链接：http 或 https 开头，后面紧跟主机名（Bridge 用 urlsplit 要求 netloc 非空，"https:///x" 两边都拒） */
const LINK_URL_RE = /^https?:\/\/[^/?#]/iu;
/** 链接里不许有的字：空白和控制字符 */
const LINK_BAD_CHAR_RE = /[\s\p{Cc}]/u;

/** im_link_preview 的 items：1..PLUGIN_IM_LINK_PREVIEW_MAX 项 {url, msg_id?}，字数按码点数（和 Bridge 的 len 一致）；
 *  url 和 msg_id 都相同的只留第一条，保持页面给的先后 */
const parseLinkItems = (raw: unknown): ParseRes<PluginImLinkPreviewItem[]> => {
  if (!Array.isArray(raw) || raw.length === 0) return { ok: false, error: 'im_link_preview 的 items 要是非空列表' };
  if (raw.length > PLUGIN_IM_LINK_PREVIEW_MAX) return { ok: false, error: `im_link_preview 一次最多 ${PLUGIN_IM_LINK_PREVIEW_MAX} 条链接` };
  const out: PluginImLinkPreviewItem[] = [];
  const seen = new Set<string>();
  for (let i = 0; i < raw.length; i += 1) {
    const item: unknown = raw[i];
    if (!isObj(item)) return { ok: false, error: `items[${i}] 要是对象` };
    const rec = item as Record<string, unknown>;
    const extra: string | undefined = Object.keys(rec).find((k: string) => k !== 'url' && k !== 'msg_id');
    if (extra) return { ok: false, error: `items[${i}] 不认识 ${extra}` };
    const url: string = typeof rec.url === 'string' ? rec.url.trim() : '';
    if (!url || Array.from(url).length > PLUGIN_IM_LINK_URL_MAX_CHARS || LINK_BAD_CHAR_RE.test(url) || !LINK_URL_RE.test(url)) {
      return { ok: false, error: `items[${i}] 的链接不合法：要是 http 或 https 链接，最多 ${PLUGIN_IM_LINK_URL_MAX_CHARS} 字，不带空白` };
    }
    let msgId: string | undefined;
    if (rec.msg_id !== undefined) {
      const m = optText(rec.msg_id, 128, `items[${i}].msg_id`, true);
      if (isErr(m)) return { ok: false, error: m.error };
      msgId = m;
    }
    const key: string = JSON.stringify([url, msgId ?? null]);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({ url, ...(msgId ? { msg_id: msgId } : {}) });
  }
  return { ok: true, value: out };
};

/** v95 im_search、im_chat_resources 的筛选条件（只收页面给了的）：sender_ids 最多 PLUGIN_IM_SEARCH_SENDERS_MAX 个，
 *  time_from / time_to 是秒级非负整数、from 不晚于 to；attachment_types 只有 im_search 认 */
type ImFilters = { sender_ids?: string[]; time_from?: number; time_to?: number; attachment_types?: PluginImAttachmentType[] };
const parseImFilters = (payload: Record<string, unknown>, action: string): ImFilters | { error: string } => {
  const out: ImFilters = {};
  if (payload.sender_ids !== undefined && payload.sender_ids !== null) {
    const ids = parseIdList(payload.sender_ids, 'sender_ids', PLUGIN_IM_SEARCH_SENDERS_MAX);
    if (!ids.ok) return { error: ids.error || 'sender_ids 不合法' };
    out.sender_ids = ids.value;
  }
  for (const key of ['time_from', 'time_to'] as const) {
    const raw: unknown = payload[key];
    if (raw === undefined || raw === null) continue;
    if (typeof raw !== 'number' || !Number.isSafeInteger(raw) || raw < 0) return { error: `${action} 的 ${key} 要是秒级时间戳（非负整数）` };
    out[key] = raw;
  }
  if ((out.time_from ?? 0) > (out.time_to ?? Number.MAX_SAFE_INTEGER)) return { error: `${action} 的 time_from 不能晚于 time_to` };
  if (action === 'im_search' && payload.attachment_types !== undefined && payload.attachment_types !== null) {
    const raw: unknown = payload.attachment_types;
    const known: readonly unknown[] = PLUGIN_IM_ATTACHMENT_TYPES;
    if (!Array.isArray(raw) || raw.length === 0 || raw.some((x: unknown) => !known.includes(x))) {
      return { error: `attachment_types 只能从 ${PLUGIN_IM_ATTACHMENT_TYPES.join('、')} 里选` };
    }
    out.attachment_types = [...new Set(raw as PluginImAttachmentType[])];
  }
  return out;
};

/** v95 im_send / im_reply / im_edit 的 format：不带或 plain 不往下传（旧插件照旧收到纯文本），markdown 才带上 */
const parseSendFormat = (raw: unknown, action: string): { format?: PluginImSendFormat } | { error: string } => {
  if (raw === undefined || raw === null || raw === 'plain') return {};
  if (!(PLUGIN_IM_SEND_FORMATS as readonly unknown[]).includes(raw)) return { error: `${action} 的 format 只能是 plain 或 markdown` };
  return { format: raw as PluginImSendFormat };
};

const parseJsonObj = (raw: unknown, label: string, maxBytes: number): ParseRes<Record<string, unknown> | undefined> => {
  if (raw === undefined) return { ok: true, value: undefined };
  if (!isObj(raw)) return { ok: false, error: `${label} 要是对象` };
  if (Buffer.byteLength(JSON.stringify(raw), 'utf8') > maxBytes) {
    return { ok: false, error: `${label} 超过 ${Math.floor(maxBytes / 1024)} KB 上限` };
  }
  return { ok: true, value: raw as Record<string, unknown> };
};

/** 校验并规整 plugin_op 发件 payload：禁止绑定话题/专项，严守各动作字段白名单与体量上限 */
export function pluginOpShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): PluginOpPayload | { error: string } {
  if (topicKey || projectKey) return { error: 'plugin_op 不带 topic_key 和 project_key' };
  const rawAction: string = str(payload.action).trim();
  if (!isPluginOpAction(rawAction)) return { error: 'plugin_op 的 action 不合法' };
  const action: PluginOpAction = rawAction;

  switch (action) {
    case 'catalog_fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'source', 'cat', 'q', 'market_id'], action);
      if (bad) return { error: bad };
      const out: PluginOpPayload = { action };
      if (payload.source !== undefined) {
        if (typeof payload.source !== 'string' || payload.source.length > 32) return { error: 'source 不合法' };
        if (payload.source.trim()) out.source = payload.source.trim();
      }
      if (payload.cat !== undefined) {
        if (typeof payload.cat !== 'string' || payload.cat.length > 32) return { error: 'cat 不合法' };
        if (payload.cat.trim()) out.cat = payload.cat.trim();
      }
      if (payload.q !== undefined) {
        if (typeof payload.q !== 'string' || Array.from(payload.q).length > 120) return { error: 'q 最多 120 字' };
        if (payload.q.trim()) out.q = payload.q.trim();
      }
      const mid = optId(payload.market_id, MARKET_ID_RE, 'market_id');
      if (isErr(mid)) return mid;
      if (mid) out.market_id = mid;
      return out;
    }

    case 'logs_fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'since_seq', 'limit', 'src', 'q'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const out: PluginOpPayload = { action, plugin_id: id };
      if (payload.since_seq !== undefined) {
        if (typeof payload.since_seq !== 'number' || !Number.isInteger(payload.since_seq) || payload.since_seq < 0) {
          return { error: 'since_seq 要是非负整数' };
        }
        out.since_seq = payload.since_seq;
      }
      if (payload.limit !== undefined) {
        if (typeof payload.limit !== 'number' || !Number.isInteger(payload.limit) || payload.limit < 1 || payload.limit > 500) {
          return { error: 'limit 要在 1 到 500 之间' };
        }
        out.limit = payload.limit;
      }
      if (payload.src !== undefined) {
        if (payload.src !== 'all' && payload.src !== 'program' && payload.src !== 'hub') {
          return { error: 'src 只能是 all、program 或 hub' };
        }
        out.src = payload.src;
      }
      if (payload.q !== undefined) {
        if (typeof payload.q !== 'string' || Array.from(payload.q).length > 120) return { error: 'q 最多 120 字' };
        if (payload.q.trim()) out.q = payload.q.trim();
      }
      return out;
    }

    case 'inbox_fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'limit'], action);
      if (bad) return { error: bad };
      const out: PluginOpPayload = { action };
      const pid = optId(payload.plugin_id, PLUGIN_ID_RE, 'plugin_id');
      if (isErr(pid)) return pid;
      if (pid) out.plugin_id = pid;
      if (payload.limit !== undefined) {
        if (typeof payload.limit !== 'number' || !Number.isInteger(payload.limit) || payload.limit < 1 || payload.limit > 50) {
          return { error: 'limit 要在 1 到 50 之间' };
        }
        out.limit = payload.limit;
      }
      return out;
    }

    case 'preview': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'market_id', 'version'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const out: PluginOpPayload = { action, plugin_id: id };
      const mid = optId(payload.market_id, MARKET_ID_RE, 'market_id');
      if (isErr(mid)) return mid;
      if (mid) out.market_id = mid;
      const ver = optId(payload.version, VERSION_RE, 'version');
      if (isErr(ver)) return ver;
      if (ver) out.version = ver;
      return out;
    }

    case 'preview_cancel':
    case 'preview_status': {
      const bad = checkAllowedKeys(payload, ['action', 'preview_id', 'plugin_id'], action);
      if (bad) return { error: bad };
      const prevId: string = str(payload.preview_id).trim();
      if (!SESSION_ID_RE.test(prevId)) return { error: `plugin_op(${action}) 要合法的 preview_id` };
      const pid = optId(payload.plugin_id, PLUGIN_ID_RE, 'plugin_id');
      if (isErr(pid)) return pid;
      return { action, preview_id: prevId, ...(pid ? { plugin_id: pid } : {}) };
    }

    case 'install':
    case 'upgrade': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'preview_id', 'permissions_digest', 'accept_unofficial_risk'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const prevId: string = str(payload.preview_id).trim();
      if (!SESSION_ID_RE.test(prevId)) return { error: `plugin_op(${action}) 要合法的 preview_id` };
      const digest: string = str(payload.permissions_digest).trim();
      if (!DIGEST_RE.test(digest)) return { error: `plugin_op(${action}) 要合法的 permissions_digest` };
      const acceptRisk: boolean | undefined = typeof payload.accept_unofficial_risk === 'boolean'
        ? payload.accept_unofficial_risk
        : undefined;
      if (payload.accept_unofficial_risk !== undefined && acceptRisk === undefined) {
        return { error: 'accept_unofficial_risk 要是布尔' };
      }
      return {
        action,
        plugin_id: id,
        preview_id: prevId,
        permissions_digest: digest,
        ...(acceptRisk !== undefined ? { accept_unofficial_risk: acceptRisk } : {}),
      };
    }

    case 'rollback': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'version'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const ver = optId(payload.version, VERSION_RE, 'version');
      if (isErr(ver)) return ver;
      return { action, plugin_id: id, ...(ver ? { version: ver } : {}) };
    }

    case 'uninstall': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'keep_data'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (payload.keep_data !== undefined && typeof payload.keep_data !== 'boolean') return { error: 'keep_data 要是布尔' };
      return { action, plugin_id: id, keep_data: payload.keep_data !== false };
    }

    case 'toggle': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'enabled'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (typeof payload.enabled !== 'boolean') return { error: 'toggle 的 enabled 要是布尔' };
      return { action, plugin_id: id, enabled: payload.enabled };
    }

    case 'auto_upgrade_set': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'auto_upgrade'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (typeof payload.auto_upgrade !== 'boolean') return { error: 'auto_upgrade 要是布尔' };
      return { action, plugin_id: id, auto_upgrade: payload.auto_upgrade };
    }

    case 'restart': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      return { action, plugin_id: id };
    }

    case 'check_updates': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id'], action);
      if (bad) return { error: bad };
      const pid = optId(payload.plugin_id, PLUGIN_ID_RE, 'plugin_id');
      if (isErr(pid)) return pid;
      return { action, ...(pid ? { plugin_id: pid } : {}) };
    }

    case 'market_sync': {
      const bad = checkAllowedKeys(payload, ['action', 'market_id'], action);
      if (bad) return { error: bad };
      const mid = optId(payload.market_id, MARKET_ID_RE, 'market_id');
      if (isErr(mid)) return mid;
      return { action, ...(mid ? { market_id: mid } : {}) };
    }

    case 'config_save': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'config', 'check'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      if (!isObj(payload.config)) return { error: 'config_save 的 config 要是对象' };
      const cfg: Record<string, unknown> = payload.config as Record<string, unknown>;
      if (Buffer.byteLength(JSON.stringify(cfg), 'utf8') > PLUGIN_CONFIG_MAX_BYTES) {
        return { error: '配置内容超过 64 KB 上限' };
      }
      const checkVal: boolean | undefined = typeof payload.check === 'boolean' ? payload.check : undefined;
      if (payload.check !== undefined && checkVal === undefined) return { error: 'check 要是布尔' };
      return {
        action,
        plugin_id: id,
        config: cfg,
        ...(checkVal !== undefined ? { check: checkVal } : {}),
      };
    }

    case 'secret_set': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'name', 'value'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const name: string = str(payload.name).trim();
      if (!SECRET_NAME_RE.test(name)) return { error: 'secret_set 的 name 不合法' };
      if (typeof payload.value !== 'string' || !payload.value.trim()) return { error: '密钥不能为空' };
      if (Buffer.byteLength(payload.value, 'utf8') > PLUGIN_SECRET_MAX_BYTES) return { error: '密钥超过 16 KB 上限' };
      return { action, plugin_id: id, name, value: payload.value };
    }

    case 'secret_clear': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'name'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const name: string = str(payload.name).trim();
      if (!SECRET_NAME_RE.test(name)) return { error: 'secret_clear 的 name 不合法' };
      return { action, plugin_id: id, name };
    }

    case 'auth_start':
    case 'auth_logout': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'track_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      return { action, plugin_id: id, ...(tid ? { track_id: tid } : {}) };
    }

    case 'auth_cancel': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'session_id', 'track_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const sid: string = str(payload.session_id).trim();
      if (sid && !SESSION_ID_RE.test(sid)) return { error: 'auth_cancel 的 session_id 不合法' };
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      return { action, plugin_id: id, ...(sid ? { session_id: sid } : {}), ...(tid ? { track_id: tid } : {}) };
    }

    case 'auth_poll': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'session_id', 'track_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const sid: string = str(payload.session_id).trim();
      if (!SESSION_ID_RE.test(sid)) return { error: 'auth_poll 要合法的 session_id' };
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      return { action, plugin_id: id, session_id: sid, ...(tid ? { track_id: tid } : {}) };
    }

    case 'auth_submit': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'session_id', 'track_id', 'pin', 'fields'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const sid: string = str(payload.session_id).trim();
      if (!SESSION_ID_RE.test(sid)) return { error: 'auth_submit 要合法的 session_id' };
      const tid = optId(payload.track_id, TRACK_ID_RE, 'track_id');
      if (isErr(tid)) return tid;
      const out: PluginOpPayload = { action, plugin_id: id, session_id: sid, ...(tid ? { track_id: tid } : {}) };
      if (payload.pin !== undefined) {
        const pin: string = str(payload.pin).trim();
        if (!PIN_RE.test(pin)) return { error: 'PIN 码要是 4 到 12 位纯数字' };
        out.pin = pin;
      }
      if (payload.fields !== undefined) {
        if (!isObj(payload.fields)) return { error: 'fields 要是键值对象' };
        const entries = Object.entries(payload.fields);
        if (entries.length > PLUGIN_FIELDS_MAX) return { error: `fields 最多 ${PLUGIN_FIELDS_MAX} 项` };
        const clean: Record<string, string> = {};
        for (const [k, v] of entries) {
          if (!SECRET_NAME_RE.test(k) || typeof v !== 'string' || v.length > PLUGIN_FIELD_VAL_MAX) {
            return { error: `fields.${k} 不合法` };
          }
          clean[k] = v;
        }
        out.fields = clean;
      }
      if (!out.pin && !out.fields) return { error: 'auth_submit 要提供 pin 或 fields' };
      return out;
    }

    case 'im_chats': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'plugin_id', 'entry_id', 'cursor', 'limit', 'filter', 'since_rev', 'folder', 'force_refresh'],
        action,
      );
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      const limit = optInt(payload.limit, 1, 50, 'limit');
      if (isErr(limit)) return limit;
      const sinceRev = optText(payload.since_rev, 128, 'since_rev');
      if (isErr(sinceRev)) return sinceRev;
      const folder = optText(payload.folder, 128, 'folder');
      if (isErr(folder)) return folder;
      const forceRefresh = optBool(payload.force_refresh, 'force_refresh');
      if (isErr(forceRefresh)) return forceRefresh;
      let flt: PluginImChatFilter | undefined;
      if (payload.filter !== undefined) {
        if (!(PLUGIN_IM_CHAT_FILTERS as readonly unknown[]).includes(payload.filter)) {
          return { error: 'filter 只能是 all、dm、group、unread 或 mention' };
        }
        flt = payload.filter as PluginImChatFilter;
      }
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        ...(cursor ? { cursor } : {}),
        ...(limit !== undefined ? { limit } : {}),
        ...(flt ? { filter: flt } : {}),
        ...(sinceRev ? { since_rev: sinceRev } : {}),
        ...(folder ? { folder } : {}),
        // 页面上点刷新：插件跳过自己的短缓存重拉，发件箱也不复用 2 秒内的同参读（workbench.outbox.ts）。只在为 true 时带上
        ...(forceRefresh ? { force_refresh: true } : {}),
      };
    }

    case 'im_contacts_search': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'query', 'include_bots', 'only_chatted', 'limit'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const query = optText(payload.query, 120, 'query', true);
      if (isErr(query)) return query;
      const includeBots = optBool(payload.include_bots, 'include_bots');
      if (isErr(includeBots)) return includeBots;
      const onlyChatted = optBool(payload.only_chatted, 'only_chatted');
      if (isErr(onlyChatted)) return onlyChatted;
      const limit = optInt(payload.limit, 1, 20, 'limit');
      if (isErr(limit)) return limit;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        query: query as string,
        ...(includeBots !== undefined ? { include_bots: includeBots } : {}),
        ...(onlyChatted !== undefined ? { only_chatted: onlyChatted } : {}),
        ...(limit !== undefined ? { limit } : {}),
      };
    }

    case 'im_chats_search': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'query', 'limit', 'cursor'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const query = optText(payload.query, 120, 'query', true);
      if (isErr(query)) return query;
      const limit = optInt(payload.limit, 1, 20, 'limit');
      if (isErr(limit)) return limit;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        query: query as string,
        ...(limit !== undefined ? { limit } : {}),
        ...(cursor ? { cursor } : {}),
      };
    }

    case 'im_search': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'plugin_id', 'entry_id', 'query', 'limit', 'include_bots', 'include_remote', 'chat_id',
          'sender_ids', 'time_from', 'time_to', 'attachment_types'],
        action,
      );
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const filters = parseImFilters(payload, action);
      if ('error' in filters) return filters;
      // v95：只按发送人、时间或附件类型筛时可以不写关键词
      const query = optText(payload.query, 120, 'query', Object.keys(filters).length === 0);
      if (isErr(query)) return query;
      const limit = optInt(payload.limit, 1, 30, 'limit');
      if (isErr(limit)) return limit;
      const includeBots = optBool(payload.include_bots, 'include_bots');
      if (isErr(includeBots)) return includeBots;
      const includeRemote = optBool(payload.include_remote, 'include_remote');
      if (isErr(includeRemote)) return includeRemote;
      const chatId = optText(payload.chat_id, 128, 'chat_id');
      if (isErr(chatId)) return chatId;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        query: (query as string | undefined) ?? '',
        ...(limit !== undefined ? { limit } : {}),
        ...(includeBots !== undefined ? { include_bots: includeBots } : {}),
        ...(includeRemote !== undefined ? { include_remote: includeRemote } : {}),
        ...(chatId ? { chat_id: chatId } : {}),
        ...filters,
      };
    }

    case 'im_chat_resources': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'plugin_id', 'entry_id', 'chat_id', 'kind', 'query', 'cursor', 'limit', 'sender_ids', 'time_from', 'time_to'],
        action,
      );
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      if (!(PLUGIN_IM_RESOURCE_KINDS as readonly unknown[]).includes(payload.kind)) {
        return { error: `im_chat_resources 的 kind 只能是 ${PLUGIN_IM_RESOURCE_KINDS.join('、')}` };
      }
      const query = optText(payload.query, 120, 'query');
      if (isErr(query)) return query;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      const limit = optInt(payload.limit, 1, PLUGIN_IM_RESOURCES_MAX, 'limit');
      if (isErr(limit)) return limit;
      const filters = parseImFilters(payload, action);
      if ('error' in filters) return filters;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        kind: payload.kind as PluginImResourceKind,
        ...(query ? { query } : {}),
        ...(cursor ? { cursor } : {}),
        ...(limit !== undefined ? { limit } : {}),
        ...filters,
      };
    }

    case 'im_open_dm': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'contact_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const cid = optText(payload.contact_id, 128, 'contact_id', true);
      if (isErr(cid)) return cid;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        contact_id: cid as string,
      };
    }

    case 'im_messages': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'target', 'cursor', 'limit', 'after_msg_id', 'around_pos'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id');
      if (isErr(chatId)) return chatId;
      let target: PluginImTarget | undefined;
      if (payload.target !== undefined) {
        const parsed = parseImTarget(payload.target);
        if (!parsed.ok) return { error: parsed.error || 'target 不合法' };
        target = parsed.value;
      }
      if (!chatId && !target) return { error: 'im_messages 需要提供 chat_id 或 target' };
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      const limit = optInt(payload.limit, 1, 40, 'limit');
      if (isErr(limit)) return limit;
      const afterMsg = optText(payload.after_msg_id, 128, 'after_msg_id');
      if (isErr(afterMsg)) return afterMsg;
      const aroundPos = optInt(payload.around_pos, 1, PLUGIN_IM_POS_MAX, 'around_pos');
      if (isErr(aroundPos)) return aroundPos;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        ...(chatId ? { chat_id: chatId } : {}),
        ...(target ? { target } : {}),
        ...(cursor ? { cursor } : {}),
        ...(limit !== undefined ? { limit } : {}),
        ...(afterMsg ? { after_msg_id: afterMsg } : {}),
        ...(aroundPos !== undefined ? { around_pos: aroundPos } : {}),
      };
    }

    case 'im_threads': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'cursor', 'limit', 'after_thread_pos'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      const limit = optInt(payload.limit, 1, 40, 'limit');
      if (isErr(limit)) return limit;
      const afterPos = optInt(payload.after_thread_pos, 0, PLUGIN_IM_POS_MAX, 'after_thread_pos');
      if (isErr(afterPos)) return afterPos;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        ...(cursor ? { cursor } : {}),
        ...(limit !== undefined ? { limit } : {}),
        ...(afterPos !== undefined ? { after_thread_pos: afterPos } : {}),
      };
    }

    case 'im_thread_messages': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'plugin_id', 'entry_id', 'chat_id', 'thread_id', 'root_msg_id', 'cursor', 'limit', 'after_thread_pos'],
        action,
      );
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      const threadId = optText(payload.thread_id, 128, 'thread_id', true);
      if (isErr(threadId)) return threadId;
      const rootMsgId = optText(payload.root_msg_id, 128, 'root_msg_id');
      if (isErr(rootMsgId)) return rootMsgId;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      const limit = optInt(payload.limit, 1, 50, 'limit');
      if (isErr(limit)) return limit;
      const afterPos = optInt(payload.after_thread_pos, 0, PLUGIN_IM_POS_MAX, 'after_thread_pos');
      if (isErr(afterPos)) return afterPos;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        thread_id: threadId as string,
        ...(rootMsgId ? { root_msg_id: rootMsgId } : {}),
        ...(cursor ? { cursor } : {}),
        ...(limit !== undefined ? { limit } : {}),
        ...(afterPos !== undefined ? { after_thread_pos: afterPos } : {}),
      };
    }

    case 'im_mark_read': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'read_pos', 'thread_id', 'read_ts'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      if (payload.read_pos === undefined) return { error: 'im_mark_read 缺少 read_pos' };
      const readPos = optInt(payload.read_pos, 0, PLUGIN_IM_POS_MAX, 'read_pos');
      if (isErr(readPos)) return readPos;
      const threadId = optText(payload.thread_id, 128, 'thread_id');
      if (isErr(threadId)) return threadId;
      const readTs = optInt(payload.read_ts, 0, PLUGIN_IM_POS_MAX, 'read_ts');
      if (isErr(readTs)) return readTs;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        read_pos: readPos as number,
        ...(threadId ? { thread_id: threadId } : {}),
        ...(readTs !== undefined ? { read_ts: readTs } : {}),
      };
    }

    case 'im_avatars': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'keys'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const raw: unknown = payload.keys;
      if (!Array.isArray(raw) || raw.length === 0) return { error: 'im_avatars 的 keys 要是非空列表' };
      if (raw.length > PLUGIN_IM_AVATAR_KEYS_MAX) return { error: `im_avatars 一次最多 ${PLUGIN_IM_AVATAR_KEYS_MAX} 个头像` };
      const keys: string[] = [];
      for (const k of raw) {
        if (typeof k !== 'string' || !k.trim() || k.trim().length > 256) return { error: 'im_avatars 的头像 key 不合法' };
        if (!keys.includes(k.trim())) keys.push(k.trim());
      }
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}), keys };
    }

    case 'im_media': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'plugin_id', 'entry_id', 'chat_id', 'msg_id', 'resource_key', 'kind', 'variant', 'stale_image_id'],
        action,
      );
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id');
      if (isErr(chatId)) return chatId;
      const msgId = optText(payload.msg_id, 128, 'msg_id');
      if (isErr(msgId)) return msgId;
      const resourceKey = optText(payload.resource_key, 256, 'resource_key');
      if (isErr(resourceKey)) return resourceKey;
      if (!chatId || !msgId || !resourceKey) return { error: 'im_media 需要 chat_id、msg_id 和 resource_key' };
      // v93：多了 audio（语音）、media（视频），和 file 一样走 /api/uploads
      const kind: unknown = payload.kind === undefined ? 'image' : payload.kind;
      if (!(PLUGIN_IM_MEDIA_KINDS as readonly unknown[]).includes(kind)) {
        return { error: 'im_media 的 kind 只能是 image、sticker、file、audio 或 media' };
      }
      // v91：图片要哪一档（气泡 thumb，打开大图 full；不带的是旧页面，Covey 照旧传缩略图再补原图）；
      // 页面取某个编号拿到 410/404 时带上 stale_image_id，Covey 重新传这张图
      if (payload.variant !== undefined && payload.variant !== 'thumb' && payload.variant !== 'full') {
        return { error: 'im_media 的 variant 只能是 thumb 或 full' };
      }
      const stale = optId(payload.stale_image_id, IMAGE_ID_RE, 'stale_image_id');
      if (isErr(stale)) return stale;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId,
        msg_id: msgId,
        resource_key: resourceKey,
        kind: kind as PluginImMediaKind,
        ...(payload.variant === 'thumb' || payload.variant === 'full' ? { variant: payload.variant } : {}),
        ...(stale ? { stale_image_id: stale } : {}),
      };
    }

    case 'im_link_preview': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'items'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      const items = parseLinkItems(payload.items);
      if (!items.ok) return { error: items.error || 'items 不合法' };
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}), chat_id: chatId as string, items: items.value as PluginImLinkPreviewItem[] };
    }

    case 'im_emoji_catalog': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}) };
    }

    case 'im_chat_info': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}), chat_id: chatId as string };
    }

    case 'im_user_profile': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'user_id', 'chat_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const userId = optText(payload.user_id, 128, 'user_id', true);
      if (isErr(userId)) return userId;
      // chat_id 可选：从群里点开的资料卡带上，插件可以按群里的身份取（如群昵称）
      const chatId = optText(payload.chat_id, 128, 'chat_id');
      if (isErr(chatId)) return chatId;
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}), user_id: userId as string, ...(chatId ? { chat_id: chatId } : {}) };
    }

    case 'im_set_pin':
    case 'im_set_mute': {
      const flag: 'pinned' | 'muted' = action === 'im_set_pin' ? 'pinned' : 'muted';
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', flag], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      const on: unknown = payload[flag];
      if (typeof on !== 'boolean') return { error: `${action} 的 ${flag} 要是 true 或 false` };
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        ...(flag === 'pinned' ? { pinned: on } : { muted: on }),
      };
    }

    case 'im_merge_forward':
    case 'im_recall': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'msg_id'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id');
      if (isErr(chatId)) return chatId;
      const msgId = optText(payload.msg_id, 128, 'msg_id');
      if (isErr(msgId)) return msgId;
      if (!chatId || !msgId) return { error: `${action} 需要 chat_id 和 msg_id` };
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}), chat_id: chatId, msg_id: msgId };
    }

    case 'im_emojis': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'keys'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const keys = parseIdList(payload.keys, 'im_emojis 的 keys', PLUGIN_IM_EMOJI_KEYS_MAX);
      if (!keys.ok) return { error: keys.error || 'keys 不合法' };
      return { action, plugin_id: id, ...(eid ? { entry_id: eid } : {}), keys: keys.value as string[] };
    }

    case 'im_read_state': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'msg_ids', 'detail_msg_id', 'cursor'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      const detail = optText(payload.detail_msg_id, 128, 'detail_msg_id');
      if (isErr(detail)) return detail;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      if (payload.msg_ids === undefined && !detail) return { error: 'im_read_state 需要 msg_ids 或 detail_msg_id' };
      if (cursor && !detail) return { error: 'im_read_state 的 cursor 只在查 detail_msg_id 的成员时用' };
      let msgIds: string[] | undefined;
      if (payload.msg_ids !== undefined) {
        const parsed = parseIdList(payload.msg_ids, 'im_read_state 的 msg_ids', PLUGIN_IM_READ_STATE_MSGS_MAX);
        if (!parsed.ok) return { error: parsed.error || 'msg_ids 不合法' };
        msgIds = parsed.value;
      }
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        ...(msgIds ? { msg_ids: msgIds } : {}),
        ...(detail ? { detail_msg_id: detail } : {}),
        ...(cursor ? { cursor } : {}),
      };
    }

    case 'im_forward': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'plugin_id', 'entry_id', 'chat_id', 'msg_ids', 'target_chat_ids', 'mode', 'comment', 'client_msg_id'],
        action,
      );
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      if (!(PLUGIN_IM_FORWARD_MODES as readonly unknown[]).includes(payload.mode)) {
        return { error: 'im_forward 的 mode 只能是 single 或 merge' };
      }
      const msgIds = parseIdList(payload.msg_ids, 'im_forward 的 msg_ids', PLUGIN_IM_FORWARD_MSGS_MAX);
      if (!msgIds.ok) return { error: msgIds.error || 'msg_ids 不合法' };
      const targets = parseIdList(payload.target_chat_ids, 'im_forward 的 target_chat_ids', PLUGIN_IM_FORWARD_TARGETS_MAX);
      if (!targets.ok) return { error: targets.error || 'target_chat_ids 不合法' };
      const comment = optText(payload.comment, PLUGIN_IM_FORWARD_COMMENT_MAX_CHARS, 'comment');
      if (isErr(comment)) return comment;
      const clientMsgId = optId(payload.client_msg_id, CLIENT_ID_RE, 'client_msg_id');
      if (isErr(clientMsgId)) return clientMsgId;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        msg_ids: msgIds.value as string[],
        target_chat_ids: targets.value as string[],
        mode: payload.mode as PluginImForwardMode,
        ...(comment ? { comment } : {}),
        ...(clientMsgId ? { client_msg_id: clientMsgId } : {}),
      };
    }

    case 'im_edit': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'msg_id', 'text', 'mentions', 'format'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id');
      if (isErr(chatId)) return chatId;
      const msgId = optText(payload.msg_id, 128, 'msg_id');
      if (isErr(msgId)) return msgId;
      if (!chatId || !msgId) return { error: 'im_edit 需要 chat_id 和 msg_id' };
      const rawText: unknown = payload.text;
      if (typeof rawText !== 'string' || rawText.includes('\0') || !rawText.trim()) return { error: 'im_edit 的正文不能为空' };
      if (Buffer.byteLength(rawText, 'utf8') > PLUGIN_IM_TEXT_MAX_BYTES) return { error: '消息正文超过 12 KB 上限' };
      const mentionsRes = parseImMentions(payload.mentions);
      if (!mentionsRes.ok) return { error: mentionsRes.error || 'mentions 不合法' };
      const fmt = parseSendFormat(payload.format, action);
      if ('error' in fmt) return fmt;
      const out: PluginOpPayload = {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId,
        msg_id: msgId,
        text: rawText,
        ...(mentionsRes.value && mentionsRes.value.length ? { mentions: mentionsRes.value } : {}),
        ...fmt,
      };
      if (Buffer.byteLength(JSON.stringify(out), 'utf8') > PLUGIN_IM_SEND_MAX_BYTES) {
        return { error: `im_edit 请求载荷超过 ${PLUGIN_IM_SEND_MAX_BYTES / 1024} KB 上限` };
      }
      return out;
    }

    case 'im_members': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'chat_id', 'query', 'cursor', 'limit'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const chatId = optText(payload.chat_id, 128, 'chat_id', true);
      if (isErr(chatId)) return chatId;
      const query = optText(payload.query, 120, 'query');
      if (isErr(query)) return query;
      const cursor = optText(payload.cursor, 256, 'cursor');
      if (isErr(cursor)) return cursor;
      const limit = optInt(payload.limit, 1, 100, 'limit');
      if (isErr(limit)) return limit;
      return {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        chat_id: chatId as string,
        ...(query ? { query } : {}),
        ...(cursor ? { cursor } : {}),
        ...(limit !== undefined ? { limit } : {}),
      };
    }

    case 'im_send':
    case 'im_reply': {
      const allowed = action === 'im_send'
        ? ['action', 'plugin_id', 'entry_id', 'client_msg_id', 'chat_id', 'target', 'text', 'mentions', 'files', 'topic_title', 'format']
        : ['action', 'plugin_id', 'entry_id', 'client_msg_id', 'chat_id', 'reply_to_msg_id', 'in_thread', 'thread_id', 'sync_to_chat', 'text', 'mentions', 'files', 'format'];
      const bad = checkAllowedKeys(payload, allowed, action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid = optId(payload.entry_id, ENTRY_ID_RE, 'entry_id');
      if (isErr(eid)) return eid;
      const clientMsgId: string = str(payload.client_msg_id).trim();
      if (!CLIENT_ID_RE.test(clientMsgId)) return { error: `${action} 缺少合法的 client_msg_id（1..50 字）` };
      const filesRes = parseImFiles(payload.files);
      if (!filesRes.ok) return { error: filesRes.error || 'files 不合法' };
      const files: SayFile[] = filesRes.value ?? [];
      const topicTitle = action === 'im_send' ? optText(payload.topic_title, PLUGIN_IM_TOPIC_TITLE_MAX_CHARS, 'topic_title') : undefined;
      if (isErr(topicTitle)) return topicTitle;
      const rawText = payload.text === undefined || payload.text === null ? '' : payload.text;
      if (typeof rawText !== 'string' || rawText.includes('\0')) {
        return { error: `${action} 的消息正文不合法` };
      }
      if (!rawText.trim() && files.length === 0 && !topicTitle) {
        return { error: `${action} 的消息正文和附件不能同时为空` };
      }
      if (Buffer.byteLength(rawText, 'utf8') > PLUGIN_IM_TEXT_MAX_BYTES) {
        return { error: '消息正文超过 12 KB 上限' };
      }
      const mentionsRes = parseImMentions(payload.mentions);
      if (!mentionsRes.ok) return { error: mentionsRes.error || 'mentions 不合法' };
      const mentions: PluginImMention[] | undefined = mentionsRes.value;
      const fmt = parseSendFormat(payload.format, action);
      if ('error' in fmt) return fmt;
      const out: PluginOpPayload = {
        action,
        plugin_id: id,
        ...(eid ? { entry_id: eid } : {}),
        client_msg_id: clientMsgId,
        text: rawText,
        ...(mentions && mentions.length ? { mentions } : {}),
        ...(files.length ? { files } : {}),
        ...fmt,
      };
      if (action === 'im_send') {
        const chatId = optText(payload.chat_id, 128, 'chat_id');
        if (isErr(chatId)) return chatId;
        let target: PluginImTarget | undefined;
        if (payload.target !== undefined) {
          const parsed = parseImTarget(payload.target);
          if (!parsed.ok) return { error: parsed.error || 'target 不合法' };
          target = parsed.value;
        }
        if (!chatId && !target) return { error: 'im_send 需要提供 chat_id 或 target' };
        if (chatId) out.chat_id = chatId;
        if (target) out.target = target;
        if (topicTitle) out.topic_title = topicTitle;
      } else {
        const chatId = optText(payload.chat_id, 128, 'chat_id', true);
        if (isErr(chatId)) return chatId;
        const replyTo = optText(payload.reply_to_msg_id, 128, 'reply_to_msg_id', true);
        if (isErr(replyTo)) return replyTo;
        const inThread = optBool(payload.in_thread, 'in_thread');
        if (isErr(inThread)) return inThread;
        const threadId = optText(payload.thread_id, 128, 'thread_id');
        if (isErr(threadId)) return threadId;
        const syncToChat = optBool(payload.sync_to_chat, 'sync_to_chat');
        if (isErr(syncToChat)) return syncToChat;
        out.chat_id = chatId as string;
        out.reply_to_msg_id = replyTo as string;
        if (inThread !== undefined) out.in_thread = inThread;
        if (threadId) out.thread_id = threadId;
        if (syncToChat !== undefined) out.sync_to_chat = syncToChat;
      }
      if (Buffer.byteLength(JSON.stringify(out), 'utf8') > PLUGIN_IM_SEND_MAX_BYTES) {
        return { error: `${action} 请求载荷超过 ${PLUGIN_IM_SEND_MAX_BYTES / 1024} KB 上限` };
      }
      return out;
    }

    case 'workbench_view': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'route', 'params', 'state'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid: string = str(payload.entry_id).trim();
      if (!ENTRY_ID_RE.test(eid)) return { error: 'workbench_view 缺少合法的 entry_id' };
      const route = optText(payload.route, 128, 'route');
      if (isErr(route)) return route;
      const paramsRes = parseJsonObj(payload.params, 'params', 8 * 1024);
      if (!paramsRes.ok) return { error: paramsRes.error || 'params 不合法' };
      const stateRes = parseJsonObj(payload.state, 'state', 8 * 1024);
      if (!stateRes.ok) return { error: stateRes.error || 'state 不合法' };
      const out: PluginOpPayload = {
        action,
        plugin_id: id,
        entry_id: eid,
        ...(route ? { route } : {}),
        ...(paramsRes.value ? { params: paramsRes.value } : {}),
        ...(stateRes.value ? { state: stateRes.value } : {}),
      };
      if (Buffer.byteLength(JSON.stringify(out), 'utf8') > PLUGIN_WORKBENCH_MAX_BYTES) {
        return { error: 'workbench_view 请求载荷超过 32 KB 上限' };
      }
      return out;
    }

    case 'workbench_action': {
      const bad = checkAllowedKeys(payload, ['action', 'plugin_id', 'entry_id', 'action_id', 'client_action_id', 'payload', 'state'], action);
      if (bad) return { error: bad };
      const id = reqPluginId(payload, action);
      if (typeof id === 'object') return id;
      const eid: string = str(payload.entry_id).trim();
      if (!ENTRY_ID_RE.test(eid)) return { error: 'workbench_action 缺少合法的 entry_id' };
      const actId: string = str(payload.action_id).trim();
      if (!ACTION_ID_RE.test(actId)) return { error: 'workbench_action 缺少合法的 action_id' };
      const clientActId: string = str(payload.client_action_id).trim();
      if (!CLIENT_ID_RE.test(clientActId)) return { error: 'workbench_action 缺少合法的 client_action_id（1..50 字）' };
      const actPayloadRes = parseJsonObj(payload.payload, 'payload', 16 * 1024);
      if (!actPayloadRes.ok) return { error: actPayloadRes.error || 'payload 不合法' };
      const stateRes = parseJsonObj(payload.state, 'state', 8 * 1024);
      if (!stateRes.ok) return { error: stateRes.error || 'state 不合法' };
      const out: PluginOpPayload = {
        action,
        plugin_id: id,
        entry_id: eid,
        action_id: actId,
        client_action_id: clientActId,
        ...(actPayloadRes.value ? { payload: actPayloadRes.value } : {}),
        ...(stateRes.value ? { state: stateRes.value } : {}),
      };
      if (Buffer.byteLength(JSON.stringify(out), 'utf8') > PLUGIN_WORKBENCH_MAX_BYTES) {
        return { error: 'workbench_action 请求载荷超过 32 KB 上限' };
      }
      return out;
    }
  }
}

/** 消费回执后擦除发件箱里含明文密钥或验证码的请求体，与 SQL UPDATE 保持同一契约 */
function parseImFiles(raw: unknown): { ok: boolean; value?: SayFile[]; error?: string } {
  if (raw === undefined || raw === null) return { ok: true };
  if (!Array.isArray(raw)) return { ok: false, error: 'files 要是数组' };
  if (raw.length > UPLOAD_MAX_FILES) return { ok: false, error: `一次最多附带 ${UPLOAD_MAX_FILES} 个附件` };
  const out: SayFile[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const item: unknown = raw[i];
    if (!isObj(item)) return { ok: false, error: `files[${i}] 要是对象` };
    const row = item as Record<string, unknown>;
    const id: string = str(row.id).trim();
    const name: string = str(row.name).trim().slice(0, 200);
    const mime: string = str(row.mime).trim().slice(0, 128) || 'application/octet-stream';
    const size: number = typeof row.size === 'number' && Number.isFinite(row.size) ? Math.floor(row.size) : -1;
    if (!UPLOAD_ID_RE.test(id)) return { ok: false, error: `files[${i}] 附件编号不对` };
    if (!name) return { ok: false, error: `files[${i}] 文件名不能为空` };
    if (size <= 0 || size > UPLOAD_MAX_BYTES) return { ok: false, error: `files[${i}] 大小超出范围` };
    out.push({ id, name, mime, size });
  }
  return { ok: true, value: out };
}

export function scrubPluginPayload(payload: Record<string, unknown>): Record<string, unknown> {
  const action: string = str(payload.action).trim();
  if (action === 'secret_set') {
    return {
      action: 'secret_set',
      plugin_id: str(payload.plugin_id),
      name: str(payload.name),
      scrubbed: true,
    };
  }
  if (action === 'auth_submit') {
    const tid: string = str(payload.track_id);
    return {
      action: 'auth_submit',
      plugin_id: str(payload.plugin_id),
      ...(tid ? { track_id: tid } : {}),
      scrubbed: true,
    };
  }
  return payload;
}

/** 敏感回执（auth_*、secret_set）的 _data 超过 60 秒即视作已过期，即使后台清理未触发也不再向前端回传 */
export function isSensitivePluginDataExpired(action: unknown, ackedAt: unknown, nowMs: number = Date.now()): boolean {
  if (!isPluginSensitiveDataAction(action)) return false;
  if (!ackedAt) return false;
  const ts: number = ackedAt instanceof Date ? ackedAt.getTime() : Date.parse(String(ackedAt));
  if (!Number.isFinite(ts)) return false;
  return nowMs - ts >= PLUGIN_SENSITIVE_DATA_TTL_MS;
}

/** v80：plugin_op 回执里的结构化结果 data（仅放行普通 JSON 对象） */
export function pluginOpResultOf(v: unknown): PluginOpResultData | undefined {
  if (!isObj(v)) return undefined;
  return v as PluginOpResultData;
}
