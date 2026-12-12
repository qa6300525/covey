/**
 * 旁栏精读笔记发件形状校验、快照摘要与回执整形（数据约定 v82）。
 * 纯函数不碰库、不带 Nest 装饰器，供服务端与 node:test 单测共用。
 */
import {
  NOTE_CONFLICT_KINDS,
  NOTE_MAX_BYTES,
  NOTE_OP_ACTIONS,
  NOTE_SCOPES,
  NOTE_SYNC_MODES,
  NOTE_TITLE_MAX,
  type NoteConflictKind,
  type NoteDocComment,
  type NoteDocComments,
  type NoteDocReply,
  type NoteDocView,
  type NoteFeishuMeta,
  type NoteMeta,
  type NoteOpAction,
  type NoteOpConflict,
  type NoteOpDoc,
  type NoteOpPayload,
  type NoteOpResult,
  type NoteScope,
  type NoteSyncMode,
} from '@shared/api.interface';
import { arr, finite, isObj, obj, str } from './workbench.util';

const TOPIC_ID_RE = /^[0-9a-f]{16,128}$/u;
const PROJECT_ID_RE = /^[0-9a-z]{6,32}$/u;
const REV_RE = /^[0-9a-f]{1,64}$/u;
const PARENT_TOKEN_RE = /^[A-Za-z0-9_-]{4,128}$/u;
const CONFIRM_TOKEN_RE = /^[A-Za-z0-9_-]{8,128}$/u;
const DOC_TOKEN_RE = /^[A-Za-z0-9_-]{8,128}$/u;
/** 一次 doc_comments 回执里最多带几张评论卡片（Covey 最多读 5 页、每页 100 张） */
const COMMENTS_MAX = 500;
/** 飞书文档链接只认飞书和 Lark 自己域名的子域。租户自有域名只有 Covey 经 lark-cli 认得出（covey/feishu/docs.py inspect_doc），
 * 网页服务端拿不到 lark-cli，只放这三个：页面会把这个链接嵌进 iframe */
export const FEISHU_DOC_HOSTS = ['feishu.cn', 'larksuite.com', 'larkoffice.com'] as const; // privacy: allow 飞书公开的文档域名，不是内部名
// eslint-disable-next-line no-control-regex
const URL_NOISE_RE = /[\s\x00-\x1f\x7f\u0085\u2028\u2029\\]/u;
/** 主机部分只许 ASCII 域名字符和端口：挡掉 userinfo（a.feishu.cn@evil）、IPv6、全角字符（解析器会把它们规整成别的域名） */
const URL_AUTHORITY_RE = /^https:\/\/[A-Za-z0-9.-]+(?::\d{1,5})?(?=[/?#]|$)/iu;
const HOST_RE = /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$/u;
/** 最后一段是数字或 0x 开头时浏览器按 IPv4 解析 */
const IP_LABEL_RE = /^(?:0x[0-9a-f]*|[0-9]+)$/u;
/** 点段（含 %2e）：URL 解析器会把 /docx/<token>/../../x 规整成 /x，所以在原串的路径上先拦 */
const DOT_SEGMENT_RE = /(?:^|\/)(?:\.|%2e){1,2}(?:[/?#]|$)/iu;
const DOC_PATH_RE = /^\/(docx|wiki)\/[A-Za-z0-9_-]{8,128}(?:\/.*)?$/u;

/** 飞书文档（/docx/）或知识库（/wiki/）链接按浏览器打开它的样子校验：https、默认端口、没有 userinfo、是域名不是 IP、没有点段、
 * host 是 FEISHU_DOC_HOSTS 的子域。合格时返回去掉首尾空白的原串，不合格返回 undefined。和 covey/feishu/docs.py doc_url_shape、
 * parse_doc_url 是同一套规则 */
export function feishuDocUrlOf(raw: string): string | undefined {
  const clean: string = raw.trim();
  const authority: RegExpExecArray | null = URL_AUTHORITY_RE.exec(clean);
  if (!clean || clean.length > 1000 || URL_NOISE_RE.test(clean) || !authority) return undefined;
  if (DOT_SEGMENT_RE.test(clean.slice(authority[0].length).split(/[?#]/u)[0] ?? '')) return undefined;
  let url: URL;
  try {
    url = new URL(clean);
  } catch {
    return undefined;
  }
  const host: string = url.hostname;
  if (url.protocol !== 'https:' || url.username || url.password || url.port !== '' || !HOST_RE.test(host)) return undefined;
  if (IP_LABEL_RE.test(host.slice(host.lastIndexOf('.') + 1)) || !DOC_PATH_RE.test(url.pathname)) return undefined;
  return FEISHU_DOC_HOSTS.some((base: string) => host.endsWith(`.${base}`)) ? clean : undefined;
}

const clipText = (text: string, max: number): string => {
  const chars: string[] = Array.from(text);
  return chars.length > max ? `${chars.slice(0, max - 1).join('')}…` : text;
};

export const isNoteOpAction = (v: unknown): v is NoteOpAction =>
  typeof v === 'string' && (NOTE_OP_ACTIONS as readonly string[]).includes(v);

export const isNoteScope = (v: unknown): v is NoteScope =>
  typeof v === 'string' && (NOTE_SCOPES as readonly string[]).includes(v);

export const isNoteSyncMode = (v: unknown): v is NoteSyncMode =>
  typeof v === 'string' && (NOTE_SYNC_MODES as readonly string[]).includes(v);

const isNoteConflictKind = (v: unknown): v is NoteConflictKind =>
  typeof v === 'string' && (NOTE_CONFLICT_KINDS as readonly string[]).includes(v);

const checkAllowedKeys = (payload: Record<string, unknown>, allowed: readonly string[], action: string): string | null => {
  const extra: string | undefined = Object.keys(payload).find((k: string) => !allowed.includes(k));
  return extra ? `note_op(${action}) 不认识 ${extra}` : null;
};

/** 校验并规整 note_op 发件 payload：严格约束作用域绑定、动作字段白名单与 200 KB 正文上限 */
export function noteOpShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): NoteOpPayload | { error: string } {
  const rawAction: string = str(payload.action).trim();
  if (!isNoteOpAction(rawAction)) return { error: 'note_op 的 action 不合法' };
  const rawScope: string = str(payload.scope).trim();
  if (!isNoteScope(rawScope)) return { error: 'note_op 的 scope 只能是 topic 或 project' };
  const action: NoteOpAction = rawAction;
  const scope: NoteScope = rawScope;

  if (scope === 'topic') {
    if (!topicKey || projectKey) return { error: 'note_op(topic) 要 topic_key、不带 project_key' };
    if (!TOPIC_ID_RE.test(topicKey)) return { error: 'note_op(topic) 的 topic_key 不合法' };
  } else {
    if (!projectKey || topicKey) return { error: 'note_op(project) 要 project_key、不带 topic_key' };
    if (!PROJECT_ID_RE.test(projectKey)) return { error: 'note_op(project) 的 project_key 不合法' };
  }

  switch (action) {
    case 'fetch': {
      const bad = checkAllowedKeys(payload, ['action', 'scope'], action);
      if (bad) return { error: bad };
      return { action, scope };
    }

    case 'save': {
      const bad = checkAllowedKeys(
        payload,
        ['action', 'scope', 'markdown', 'base_rev', 'force', 'unsent_count', 'last_sent_at'],
        action,
      );
      if (bad) return { error: bad };
      if (typeof payload.markdown !== 'string') return { error: 'note_op(save) 要 markdown 文本' };
      if (Buffer.byteLength(payload.markdown, 'utf8') > NOTE_MAX_BYTES) {
        return { error: `笔记正文太长（最多 ${NOTE_MAX_BYTES} 字节）` };
      }
      const out: NoteOpPayload = { action, scope, markdown: payload.markdown };
      if (payload.base_rev !== undefined) {
        if (typeof payload.base_rev !== 'string') return { error: 'base_rev 必须是字符串' };
        const rev: string = payload.base_rev.trim();
        if (rev !== '' && !REV_RE.test(rev)) return { error: 'base_rev 格式不合法' };
        out.base_rev = rev;
      }
      if (payload.force !== undefined) {
        if (typeof payload.force !== 'boolean') return { error: 'force 必须是布尔值' };
        out.force = payload.force;
      }
      if (payload.unsent_count !== undefined) {
        if (typeof payload.unsent_count !== 'number' || !Number.isInteger(payload.unsent_count) || payload.unsent_count < 0) {
          return { error: 'unsent_count 必须是非负整数' };
        }
        out.unsent_count = payload.unsent_count;
      }
      if (payload.last_sent_at !== undefined) {
        if (typeof payload.last_sent_at !== 'number' || !Number.isInteger(payload.last_sent_at) || payload.last_sent_at < 0) {
          return { error: 'last_sent_at 必须是非负整数' };
        }
        out.last_sent_at = payload.last_sent_at;
      }
      return out;
    }

    case 'doc_create': {
      const bad = checkAllowedKeys(payload, ['action', 'scope', 'title', 'parent_token', 'fallback_bot'], action);
      if (bad) return { error: bad };
      const out: NoteOpPayload = { action, scope };
      if (payload.title !== undefined) {
        if (typeof payload.title !== 'string') return { error: 'title 必须是文本' };
        const cleanTitle: string = payload.title.replace(/\s+/gu, ' ').trim();
        if (Array.from(cleanTitle).length > NOTE_TITLE_MAX) return { error: `文档标题最多 ${NOTE_TITLE_MAX} 字` };
        if (cleanTitle) out.title = cleanTitle;
      }
      if (payload.parent_token !== undefined && payload.parent_token !== '') {
        if (typeof payload.parent_token !== 'string' || !PARENT_TOKEN_RE.test(payload.parent_token.trim())) {
          return { error: 'parent_token 格式不合法' };
        }
        out.parent_token = payload.parent_token.trim();
      }
      if (payload.fallback_bot !== undefined) {
        if (typeof payload.fallback_bot !== 'boolean') return { error: 'fallback_bot 必须是布尔值' };
        out.fallback_bot = payload.fallback_bot;
      }
      return out;
    }

    case 'doc_bind': {
      const bad = checkAllowedKeys(payload, ['action', 'scope', 'doc_url'], action);
      if (bad) return { error: bad };
      if (typeof payload.doc_url !== 'string') return { error: 'doc_bind 要提供飞书文档链接 doc_url' };
      const cleanUrl: string | undefined = feishuDocUrlOf(payload.doc_url);
      if (!cleanUrl) return { error: '请输入飞书（feishu.cn、larksuite.com、larkoffice.com）上的文档（/docx/）或知识库（/wiki/）链接' }; // privacy: allow 飞书公开的文档域名，不是内部名
      return { action, scope, doc_url: cleanUrl };
    }

    case 'doc_sync': {
      const bad = checkAllowedKeys(payload, ['action', 'scope', 'sync_mode', 'append_markdown', 'confirm_token'], action);
      if (bad) return { error: bad };
      const out: NoteOpPayload = { action, scope };
      if (payload.sync_mode !== undefined) {
        const mode: string = str(payload.sync_mode).trim();
        if (!isNoteSyncMode(mode)) return { error: 'sync_mode 只能是 append、overwrite_check 或 overwrite_force' };
        out.sync_mode = mode;
      } else {
        out.sync_mode = 'append';
      }
      if (payload.append_markdown !== undefined) {
        if (typeof payload.append_markdown !== 'string') return { error: 'append_markdown 必须是文本' };
        if (Buffer.byteLength(payload.append_markdown, 'utf8') > NOTE_MAX_BYTES) {
          return { error: `追加内容太长（最多 ${NOTE_MAX_BYTES} 字节）` };
        }
        out.append_markdown = payload.append_markdown;
      }
      if (payload.confirm_token !== undefined && payload.confirm_token !== '') {
        if (typeof payload.confirm_token !== 'string' || !CONFIRM_TOKEN_RE.test(payload.confirm_token.trim())) {
          return { error: 'confirm_token 格式不合法' };
        }
        out.confirm_token = payload.confirm_token.trim();
      }
      return out;
    }

    case 'doc_unbind': {
      const bad = checkAllowedKeys(payload, ['action', 'scope', 'doc_token'], action);
      if (bad) return { error: bad };
      if (payload.doc_token === undefined || payload.doc_token === '') return { action, scope };
      if (typeof payload.doc_token !== 'string' || !DOC_TOKEN_RE.test(payload.doc_token.trim())) {
        return { error: 'doc_token 格式不合法' };
      }
      return { action, scope, doc_token: payload.doc_token.trim() };
    }

    case 'doc_fetch_view':
    case 'doc_comments': {
      const bad = checkAllowedKeys(payload, ['action', 'scope'], action);
      if (bad) return { error: bad };
      return { action, scope };
    }

    case 'doc_append_excerpt': {
      const bad = checkAllowedKeys(payload, ['action', 'scope', 'excerpt', 'source_topic_key', 'source_seq'], action);
      if (bad) return { error: bad };
      if (typeof payload.excerpt !== 'string' || !payload.excerpt.trim()) return { error: 'doc_append_excerpt 要摘录文本 excerpt' };
      if (Buffer.byteLength(payload.excerpt, 'utf8') > NOTE_MAX_BYTES) {
        return { error: `摘录太长（最多 ${NOTE_MAX_BYTES} 字节）` };
      }
      const out: NoteOpPayload = { action, scope, excerpt: payload.excerpt };
      if (payload.source_topic_key !== undefined) {
        if (typeof payload.source_topic_key !== 'string' || !TOPIC_ID_RE.test(payload.source_topic_key)) {
          return { error: 'source_topic_key 不是合法的话题编号' };
        }
        out.source_topic_key = payload.source_topic_key;
      }
      if (payload.source_seq !== undefined) {
        if (typeof payload.source_seq !== 'number' || !Number.isInteger(payload.source_seq) || payload.source_seq < 1) {
          return { error: 'source_seq 必须是正整数' };
        }
        out.source_seq = payload.source_seq;
      }
      return out;
    }
  }
}

function noteFeishuMetaOf(v: unknown): NoteFeishuMeta | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const docToken: string = str(o.doc_token).trim();
  // 页面拿这个链接嵌 iframe：Covey 读回的 note.md 被改过时，这里是进页面前最后一道
  const docUrl: string | undefined = feishuDocUrlOf(str(o.doc_url));
  if (!docToken || !docUrl) return undefined;
  const docType: 'docx' | 'wiki' = o.doc_type === 'wiki' ? 'wiki' : 'docx';
  const out: NoteFeishuMeta = {
    doc_token: docToken.slice(0, 128),
    doc_url: docUrl.slice(0, 1000),
    doc_type: docType,
  };
  const title: string = str(o.doc_title).trim();
  if (title) out.doc_title = clipText(title, 120);
  const revId: number | undefined = finite(o.last_revision_id);
  if (revId !== undefined && revId >= 0) out.last_revision_id = Math.round(revId);
  const syncedAt: number | undefined = finite(o.synced_at);
  if (syncedAt !== undefined && syncedAt >= 0) out.synced_at = Math.round(syncedAt);
  if (o.diverged === true) out.diverged = true;
  const pending: number | undefined = finite(o.pending_append);
  if (!out.diverged && pending !== undefined && pending > 0) out.pending_append = Math.round(pending);
  return out;
}

/** 整形 topic / project 上的轻量 note_meta 摘要；缺失或形状不对返回 undefined */
export function noteMetaOf(v: unknown): NoteMeta | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const rev: string = str(o.rev).trim();
  if (!REV_RE.test(rev)) return undefined;
  const updatedAt: number | undefined = finite(o.updated_at);
  const itemCount: number | undefined = finite(o.item_count);
  const unsentCount: number | undefined = finite(o.unsent_count);
  if (updatedAt === undefined || updatedAt < 0) return undefined;
  if (itemCount === undefined || itemCount < 0) return undefined;
  if (unsentCount === undefined || unsentCount < 0) return undefined;
  const out: NoteMeta = {
    rev,
    updated_at: Math.round(updatedAt),
    item_count: Math.round(itemCount),
    unsent_count: Math.round(unsentCount),
  };
  if (o.encoding_error === true) out.encoding_error = true;
  const feishu: NoteFeishuMeta | undefined = noteFeishuMetaOf(o.feishu);
  if (feishu) out.feishu = feishu;
  return out;
}

function noteConflictOf(v: unknown): NoteOpConflict | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  if (!isNoteConflictKind(o.kind)) return undefined;
  const message: string = str(o.message).trim();
  if (!message) return undefined;
  const out: NoteOpConflict = {
    kind: o.kind,
    message: clipText(message, 300),
  };
  if (typeof o.remote_rev === 'string' && o.remote_rev.trim()) {
    out.remote_rev = o.remote_rev.trim().slice(0, 64);
  } else {
    const revNum: number | undefined = finite(o.remote_rev);
    if (revNum !== undefined && revNum >= 0) out.remote_rev = Math.round(revNum);
  }
  const comments: number | undefined = finite(o.comment_count);
  if (comments !== undefined && comments > 0) out.comment_count = Math.round(comments);
  const blocks: string[] = arr<unknown>(o.rich_blocks)
    .filter((item: unknown): item is string => typeof item === 'string' && !!item.trim())
    .map((item: string) => item.trim().slice(0, 40))
    .slice(0, 24);
  if (blocks.length) out.rich_blocks = blocks;
  const token: string = str(o.confirm_token).trim();
  if (token && CONFIRM_TOKEN_RE.test(token)) out.confirm_token = token;
  return out;
}

function noteDocOf(v: unknown): NoteOpDoc | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const url: string = str(o.url).trim();
  const token: string = str(o.token).trim();
  if (!/^https?:\/\//iu.test(url) || !token) return undefined;
  const title: string = clipText(str(o.title).trim(), 120) || '飞书云文档';
  const out: NoteOpDoc = {
    url: url.slice(0, 1000),
    token: token.slice(0, 128),
    title,
  };
  const revId: number | undefined = finite(o.revision_id);
  if (revId !== undefined && revId >= 0) out.revision_id = Math.round(revId);
  if (o.mode === 'user' || o.mode === 'bot_copy') out.mode = o.mode;
  return out;
}

function noteDocViewOf(v: unknown): NoteDocView | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  if (typeof o.markdown !== 'string') return undefined;
  const out: NoteDocView = { markdown: o.markdown, title: clipText(str(o.title).trim(), 120) };
  const revId: number | undefined = finite(o.revision_id);
  if (revId !== undefined && revId >= 0) out.revision_id = Math.round(revId);
  const fetchedAt: number | undefined = finite(o.fetched_at);
  if (fetchedAt !== undefined && fetchedAt >= 0) out.fetched_at = Math.round(fetchedAt);
  if (o.truncated === true) out.truncated = true;
  return out;
}

const timeOf = (v: unknown): number => Math.max(0, Math.round(finite(v) ?? 0));

function noteDocReplyOf(v: unknown): NoteDocReply | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const replyId: string = str(o.reply_id).trim();
  if (!replyId) return undefined;
  return { reply_id: replyId.slice(0, 64), text: str(o.text), created_at: timeOf(o.created_at) };
}

function noteDocCommentOf(v: unknown): NoteDocComment | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const commentId: string = str(o.comment_id).trim();
  if (!commentId) return undefined;
  const out: NoteDocComment = {
    comment_id: commentId.slice(0, 64),
    quote: str(o.quote),
    text: str(o.text),
    replies: arr<unknown>(o.replies)
      .map(noteDocReplyOf)
      .filter((r: NoteDocReply | undefined): r is NoteDocReply => r !== undefined),
    created_at: timeOf(o.created_at),
    updated_at: timeOf(o.updated_at),
    whole: o.whole === true,
  };
  if (o.more_replies === true) out.more_replies = true;
  return out;
}

function noteDocCommentsOf(v: unknown): NoteDocComments | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const unresolved: unknown[] = arr<unknown>(o.unresolved);
  const resolved: unknown[] = arr<unknown>(o.resolved);
  const cards = (list: unknown[]): NoteDocComment[] =>
    list
      .slice(0, COMMENTS_MAX)
      .map(noteDocCommentOf)
      .filter((c: NoteDocComment | undefined): c is NoteDocComment => c !== undefined);
  const out: NoteDocComments = { unresolved: cards(unresolved), resolved: cards(resolved) };
  // 超过上限被截掉的也算没读全，和 Covey 只读了前几页一样标出来，不悄悄少几条
  if (o.truncated === true || unresolved.length > COMMENTS_MAX || resolved.length > COMMENTS_MAX) out.truncated = true;
  return out;
}

/** v82：整形 note_op 回执里的瞬态 _data 结果 */
export function noteOpResultOf(v: unknown): NoteOpResult | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  if (!isNoteOpAction(o.action) || !isNoteScope(o.scope)) return undefined;
  const out: NoteOpResult = {
    action: o.action,
    scope: o.scope,
  };
  if (typeof o.markdown === 'string') out.markdown = o.markdown;
  const meta: NoteMeta | undefined = noteMetaOf(o.meta);
  if (meta) out.meta = meta;
  if (typeof o.feishu_ready === 'boolean') out.feishu_ready = o.feishu_ready;
  const hint: string = str(o.feishu_hint).trim();
  if (hint) out.feishu_hint = clipText(hint, 240);
  const conflict: NoteOpConflict | undefined = noteConflictOf(o.conflict);
  if (conflict) out.conflict = conflict;
  const doc: NoteOpDoc | undefined = noteDocOf(o.doc);
  if (doc) out.doc = doc;
  const view: NoteDocView | undefined = noteDocViewOf(o.view);
  if (view) out.view = view;
  const comments: NoteDocComments | undefined = noteDocCommentsOf(o.comments);
  if (comments) out.comments = comments;
  return out;
}
