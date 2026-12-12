/**
 * 网页分享（长图 / 飞书文档 / 网页快照）与消息转给负责人的纯数据格式化工具（单测可直接导入验证）。
 */
import type { SnapshotProject, TurnView } from '@shared/api.interface';
import type { ShareImage, ShareTurn } from '@shared/shareHtml';
import { topicColor } from './look.gen';
import { hasRich, richBlocks, type RichBlock } from './richBlocks';
import { stripLegacyGreyNote } from './replyVariant';
import { metricLines, type UiSpec } from './uiSpec';
import { REDACT_BLOCK_TOKEN, REDACT_INLINE_TOKEN } from './shareRedact';

export interface ShareFigureImageRef {
  id: string;
  alt: string;
}

function escapeTableCell(s: string): string {
  return s.replace(/\|/gu, '\\|').replace(/\r?\n/gu, ' ').trim();
}

function formatMetricsMarkdown(items: [string, string, string][]): string {
  const hasDelta = items.some(([, , delta]) => Boolean(delta.trim()));
  const head = hasDelta ? '| 指标 | 数值 | 变化 |\n| --- | --- | --- |' : '| 指标 | 数值 |\n| --- | --- |';
  const rows = items.map(([label, value, delta]) => (
    hasDelta
      ? `| ${escapeTableCell(label)} | ${escapeTableCell(value)} | ${escapeTableCell(delta || '—')} |`
      : `| ${escapeTableCell(label)} | ${escapeTableCell(value)} |`
  ));
  return [head, ...rows].join('\n');
}

function formatUiMarkdown(spec: UiSpec): string {
  const out: string[] = [`**${spec.title}**`];
  if (spec.summary) out.push(spec.summary);
  const allLines = metricLines(spec);
  const shown = allLines.slice(0, 16).map((line: string) => `- ${line}`);
  if (allLines.length > 16) {
    shown.push(`- …（其余 ${allLines.length - 16} 项省略）`);
  }
  if (shown.length) out.push(shown.join('\n'));
  return out.join('\n\n');
}

/** 将回答正文里的 figure / ui / metrics 富文本块归一为分享友好 Markdown，同时抽出 figure 默认档位的同步图编号（供长图和分享页拉图嵌入） */
export function normalizeRichForShare(body: string): { markdown: string; figureImages: ShareFigureImageRef[] } {
  const raw = stripLegacyGreyNote(String(body || ''));
  if (!raw || !hasRich(raw)) return { markdown: raw, figureImages: [] };
  const figureImages: ShareFigureImageRef[] = [];
  const seenIds = new Set<string>();
  const transform = (text: string, depth: number): { md: string; changed: boolean } => {
    const blocks: RichBlock[] = richBlocks(text);
    let changed = false;
    const parts: string[] = [];
    for (const b of blocks) {
      if (b.kind === 'figure') {
        changed = true;
        const caption = (b.caption || '图解').replace(/\s+/gu, ' ').trim();
        const states = b.states ?? [];
        const pick = Math.max(0, Math.min(b.pick ?? 0, Math.max(0, states.length - 1)));
        const ordered = states.length ? [states[pick], ...states.filter((_, idx) => idx !== pick)] : [];
        let activeLabel = states[pick]?.[0] || '';
        for (const [label, pic] of ordered) {
          if (typeof pic === 'string' && pic.startsWith('img:')) {
            const id = pic.slice(4).trim().toLowerCase();
            if (id && !seenIds.has(id)) {
              seenIds.add(id);
              figureImages.push({ id, alt: label ? `${label} · ${caption}` : caption });
            }
            activeLabel = label || activeLabel;
            break;
          }
        }
        const suffix = states.length > 1 && activeLabel ? `（展示「${activeLabel}」，共 ${states.length} 档）` : '';
        parts.push(`> 图解：${caption}${suffix}`);
        continue;
      }
      if (b.kind === 'ui' && b.spec) {
        changed = true;
        parts.push(formatUiMarkdown(b.spec as unknown as UiSpec));
        continue;
      }
      if (b.kind === 'metrics' && b.items?.length) {
        changed = true;
        parts.push(formatMetricsMarkdown(b.items));
        continue;
      }
      if (b.kind === 'details' && depth < 2 && b.body && hasRich(b.body)) {
        const inner = transform(b.body, depth + 1);
        if (inner.changed) {
          changed = true;
          const head = `<details${b.open ? ' open' : ''}>\n<summary>${b.title || '详情'}</summary>`;
          parts.push(`${head}\n\n${inner.md}\n</details>`);
          continue;
        }
      }
      if (b.kind === 'callout' && depth < 2 && b.body && hasRich(b.body)) {
        const inner = transform(b.body, depth + 1);
        if (inner.changed) {
          changed = true;
          const toneTag = `[!${(b.tone || 'note').toUpperCase()}]${b.title ? ` ${b.title}` : ''}`;
          const quoted = inner.md.split('\n').map((l: string) => (l ? `> ${l}` : '>')).join('\n');
          parts.push(`> ${toneTag}\n${quoted}`);
          continue;
        }
      }
      parts.push(b.source);
    }
    return { md: changed ? parts.join('\n\n') : text, changed };
  };
  const res = transform(raw, 0);
  return { markdown: res.md, figureImages };
}

/** 这一轮是谁答的：管家、负责人或某个话题。name 是分享里写的短名（“负责人”“管家”，话题写标题，T 号画在头像上），
 *  avatar 是管家、负责人的头像图名，number 是话题的 T 号；sameInPicker 为真时仅用于分享成品抬头，不在选轮次列表每行重复显示 */
export interface ShareSpeaker {
  kind: 'butler' | 'lead' | 'topic';
  name: string;
  avatar?: string;
  number?: number | null;
  sameInPicker?: boolean;
}

export interface ShareRound {
  key: string;
  seq: number;
  /** 回答的人的全名（转给负责人时写在正文里） */
  who: string;
  owner: TurnView[];
  agent: TurnView | null;
  /** 大厅、负责人对话里才有：一个对话里有好几方在答，分享里按它画头像、写短名 */
  speaker?: ShareSpeaker;
}

/** 你说的那句话给人看的字：去掉了桥接器加的提及、回复上下文那几段（和对话里显示的一样） */
export const ownerText = (t: TurnView): string => String(t.display ?? t.body ?? '');

/** 头像图在 roundsToShareTurns 的 dataUrls 里用的键 */
export const avatarKey = (name: string): string => `avatar:${name}`;

function fmtClock(epochSec?: number | null): string {
  if (!epochSec) return '';
  const d = new Date(epochSec * 1000);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** 提取一组轮次里全部已同步图片（含回答内 figure 图解默认档位 PNG）的 id（去重，保留顺序，上限 9 张） */
export function collectRoundImageIds(rounds: ShareRound[], limit = 9): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  const addId = (rawId: string): boolean => {
    const id = String(rawId || '').trim().toLowerCase();
    if (!id || seen.has(id)) return false;
    seen.add(id);
    out.push(id);
    return out.length >= limit;
  };
  const push = (t: TurnView | null | undefined, includeFigure = false): void => {
    for (const img of t?.images ?? []) {
      if (img.gone) continue;
      if (addId(img?.id || '')) return;
    }
    if (includeFigure && t?.body) {
      for (const ref of normalizeRichForShare(t.body).figureImages) {
        if (addId(ref.id)) return;
      }
    }
  };
  for (const r of rounds) {
    for (const o of r.owner) {
      push(o, false);
      if (out.length >= limit) return out;
    }
    push(r.agent, true);
    if (out.length >= limit) return out;
  }
  return out;
}

/** 把勾选轮次转成前后端共用的 ShareTurn[]（支持挂入已抓取的 base64 图片映射） */
export function roundsToShareTurns(rounds: ShareRound[], dataUrls?: ReadonlyMap<string, string>): ShareTurn[] {
  return shareTurnsOf(rounds, dataUrls).turns;
}

/** 同 roundsToShareTurns，另给每条记录是第几轮（rounds 里的下标，长图画满时按它说画到了哪一轮）
 *  和这条记录本身带几张图（附图的涂红编号按它给，不管图拉没拉到） */
export function shareTurnsOf(
  rounds: ShareRound[],
  dataUrls?: ReadonlyMap<string, string>,
): { turns: ShareTurn[]; roundOf: number[]; imageCounts: number[] } {
  const turns: ShareTurn[] = [];
  const roundOf: number[] = [];
  const imageCounts: number[] = [];
  const pickImages = (t: TurnView, extraRefs?: readonly ShareFigureImageRef[]): ShareImage[] | undefined => {
    if (!dataUrls) return undefined;
    const imgs: ShareImage[] = [];
    const seen = new Set<string>();
    for (const im of t.images ?? []) {
      if (im.gone) continue;
      const id = String(im.id || '').trim().toLowerCase();
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const u = dataUrls.get(id);
      if (u) {
        // 脱敏前保留完整附图说明（仅做上限保护），避免截断点劈开敏感令牌导致漏脱敏
        const cleanNote = String(im.note || '').replace(/\s+/gu, ' ').trim();
        const alt = cleanNote.length > 1000 ? `${cleanNote.slice(0, 999)}…` : cleanNote;
        imgs.push({ dataUrl: u, ...(alt ? { alt } : {}) });
      }
    }
    for (const ref of extraRefs ?? []) {
      const id = ref.id.trim().toLowerCase();
      if (!id || seen.has(id)) continue;
      seen.add(id);
      const u = dataUrls.get(id);
      if (u) {
        const cleanAlt = ref.alt.replace(/\s+/gu, ' ').trim();
        const alt = cleanAlt.length > 1000 ? `${cleanAlt.slice(0, 999)}…` : cleanAlt;
        imgs.push({ dataUrl: u, ...(alt ? { alt } : {}) });
      }
    }
    return imgs.length ? imgs : undefined;
  };

  // 一条记录在不在只看它本身有没有字或图，不看图拉没拉到：每条记录挂稳定身份键（轮次键 + 记录键 + 角色），
  // 长图、网页（拉了图）和飞书文档（不拉图）共享同一套稳定编号，增减勾选轮次时涂红不会漂移
  const imagesOf = (t: TurnView, extraRefs?: readonly ShareFigureImageRef[]): number => {
    const ids = new Set<string>();
    for (const im of t.images ?? []) {
      if (im?.id && !im.gone) ids.add(String(im.id).trim().toLowerCase());
    }
    for (const ref of extraRefs ?? []) {
      if (ref.id) ids.add(ref.id.trim().toLowerCase());
    }
    return ids.size;
  };
  const usedTurnKeys = new Set<string>();
  const allocTurnKey = (raw: string): string | undefined => {
    if (!raw) return undefined;
    if (!usedTurnKeys.has(raw)) {
      usedTurnKeys.add(raw);
      return raw;
    }
    let n = 2;
    while (usedTurnKeys.has(`${raw}#${n}`)) n += 1;
    const next = `${raw}#${n}`;
    usedTurnKeys.add(next);
    return next;
  };
  rounds.forEach((r, ri) => {
    const roundKey: string = String(r.key || '').trim();
    r.owner.forEach((o, oi) => {
      const body = ownerText(o).trim();
      const images = pickImages(o);
      if (!body && !imagesOf(o)) return;
      const oId: string = String(o.key || '').trim();
      const key: string | undefined = allocTurnKey(
        oId ? `${roundKey ? `${roundKey}/` : ''}${oId}:owner` : roundKey ? `${roundKey}/o${oi}:owner` : '',
      );
      turns.push({
        ...(key ? { key } : {}),
        role: 'owner',
        who: '我',
        time: fmtClock(o.started_at || o.ended_at),
        body,
        ...(images ? { images } : {}),
      });
      roundOf.push(ri);
      imageCounts.push(imagesOf(o));
    });
    if (r.agent) {
      const norm = normalizeRichForShare(String(r.agent.body || ''));
      const body = norm.markdown.trim();
      const images = pickImages(r.agent, norm.figureImages);
      const imgCount = imagesOf(r.agent, norm.figureImages);
      if (body || imgCount) {
        const aId: string = String(r.agent.key || '').trim();
        const key: string | undefined = allocTurnKey(
          aId ? `${roundKey ? `${roundKey}/` : ''}${aId}:agent` : roundKey ? `${roundKey}/a:agent` : '',
        );
        turns.push({
          ...(key ? { key } : {}),
          role: 'agent',
          who: r.speaker?.name || r.who || 'Covey',
          time: fmtClock(r.agent.ended_at || r.agent.started_at),
          body,
          ...faceOf(r.speaker, dataUrls),
          ...(images ? { images } : {}),
        });
        roundOf.push(ri);
        imageCounts.push(imgCount);
      }
    }
  });
  return { turns, roundOf, imageCounts };
}

/** 回答头的头像：话题画 T 号胶囊（话题自己的颜色），管家、负责人有头像图就用图，都没有时渲染器画名字的首字 */
function faceOf(sp: ShareSpeaker | undefined, dataUrls?: ReadonlyMap<string, string>): Pick<ShareTurn, 'avatar' | 'badge' | 'hue'> {
  if (!sp) return {};
  if (sp.kind === 'topic') {
    const hue: string | null = topicColor(sp.number);
    return sp.number && hue ? { badge: `T${sp.number}`, hue } : {};
  }
  const pic: string | undefined = sp.avatar ? dataUrls?.get(avatarKey(sp.avatar)) : undefined;
  return pic ? { avatar: pic } : {};
}

/** 一组轮次里要拉的头像图名（管家、负责人的），去重 */
export function collectAvatarNames(rounds: ShareRound[]): string[] {
  const names = new Set<string>();
  for (const r of rounds) {
    if (r.speaker?.avatar && r.speaker.kind !== 'topic') names.add(r.speaker.avatar);
  }
  return [...names];
}

/** 只格式化轮次正文 Markdown（不依赖标题/副标题，供分享弹窗缓存，打字改标题时不整份重算） */
export function roundsToBodyMarkdown(rounds: ShareRound[]): string {
  const lines: string[] = [];
  for (const r of rounds) {
    for (const o of r.owner) {
      const body = ownerText(o).trim();
      if (!body) continue;
      const when = fmtClock(o.started_at || o.ended_at);
      lines.push(`### 提问${when ? ` · ${when}` : ''}`, '', body, '');
    }
    if (r.agent && String(r.agent.body || '').trim()) {
      const when = fmtClock(r.agent.ended_at || r.agent.started_at);
      const who = r.who || 'Covey';
      const body = normalizeRichForShare(String(r.agent.body)).markdown.trim();
      if (body) lines.push(`### ${who}${when ? ` · ${when}` : ''}`, '', body, '');
    }
  }
  return lines.join('\n').trim();
}

/** 构造分享 Markdown 头部（标题与可选副标题） */
export function shareMarkdownHeader(title: string, subtitle: string): string {
  const headTitle = (title || 'Covey 对话分享').trim();
  const lines: string[] = [`# ${headTitle}`];
  if (subtitle.trim()) lines.push('', `> ${subtitle.trim()}`);
  return lines.join('\n');
}

/** 将标题头与已缓存的轮次正文拼成最终 Markdown（与 roundsToMarkdown 逐字节一致） */
export function composeShareMarkdown(title: string, subtitle: string, roundsBody: string): string {
  const head: string = shareMarkdownHeader(title, subtitle);
  return roundsBody ? `${head}\n\n${roundsBody}\n` : `${head}\n`;
}

/** 把勾选轮次转成排版清晰的 Markdown（供导出飞书云文档或剪贴板复制） */
export function roundsToMarkdown(title: string, subtitle: string, rounds: ShareRound[]): string {
  return composeShareMarkdown(title, subtitle, roundsToBodyMarkdown(rounds));
}

/** 构造发往特定专项负责人的转发正文与复用图片列表 */
export function buildForwardToLeadPayload(
  rounds: ShareRound[],
  note: string,
  sourceTitle: string,
  includeOwner = true,
): { text: string; reuseImages: string[] } {
  const parts: string[] = [];
  const cleanNote = note.trim();
  if (cleanNote) parts.push(cleanNote);

  const header = sourceTitle.trim() ? `【转发自网页对话：${sourceTitle.trim()}】` : '【转发自网页对话】';
  const bodyLines: string[] = [header];

  const usedRounds: ShareRound[] = rounds.map((r) => (includeOwner ? r : { ...r, owner: [] }));
  for (const r of usedRounds) {
    for (const o of r.owner) {
      const t = String(o.body || '').trim();
      if (t) bodyLines.push(`用户：${t}`);
    }
    if (r.agent && String(r.agent.body || '').trim()) {
      const who = r.who || 'Covey';
      const body = normalizeRichForShare(String(r.agent.body)).markdown.trim();
      if (body) bodyLines.push(`${who}：\n${body}`);
    }
  }
  parts.push(bodyLines.join('\n\n'));
  const rawText = parts.join('\n\n');
  const maxChars = 19500;
  const text = rawText.length > maxChars ? `${rawText.slice(0, maxChars)}\n\n…（已截断，原对话共 ${rawText.length} 字）` : rawText;
  const reuseImages = collectRoundImageIds(usedRounds, 9);
  return { text, reuseImages };
}

/** 筛选可接收转发的专项（排除已取消与缺少 lead_topic_key 的项，按状态活跃度与更新时间排序） */
export function selectableLeadProjects(projects: SnapshotProject[], query = ''): SnapshotProject[] {
  const q = query.trim().toLowerCase();
  const rank = (status: string): number => {
    if (status === '等你' || status === '停住了') return 0;
    if (status === '在做') return 1;
    if (status === '收起' || status === '停住') return 2;
    return 3;
  };
  return projects
    .filter((p) => p.status !== '已取消' && !!p.lead_topic_key)
    .filter((p) => !q || p.title.toLowerCase().includes(q) || (p.goal || '').toLowerCase().includes(q))
    .sort((a, b) => rank(a.status) - rank(b.status) || (b.updated_at || 0) - (a.updated_at || 0));
}

export function defaultShareTitle(topicTitle: string | undefined, rounds: ShareRound[]): string {
  const clean = (topicTitle || '').trim();
  if (clean && clean !== '大厅' && clean !== '管家') return clean.slice(0, 60);
  for (const r of rounds) {
    const firstOwner = r.owner.map(ownerText).find((t) => t.trim())?.trim();
    if (firstOwner) return firstOwner.split('\n')[0].slice(0, 50);
    const firstAgent = r.agent?.body?.trim();
    if (firstAgent) return firstAgent.replace(/^#+\s*/u, '').split('\n')[0].slice(0, 50);
  }
  return 'Covey 对话分享';
}

/** 服务端与飞书导入接口的硬上限：提交前先在前端校验，避免超限白发请求 */
export const MAX_SHARE_TURNS = 50;
export const MAX_SHARE_PAYLOAD_BYTES = 2_000_000;
export const MAX_FEISHU_DOC_BYTES = 200_000;

const UTF8_ENCODER = new TextEncoder();

export function utf8ByteLength(text: string): number {
  return UTF8_ENCODER.encode(text).byteLength;
}

/** 基于已缓存的正文字节数 O(1) 校验飞书云文档体积（逐字节等价于 validateFeishuDoc，打字不重编整篇正文） */
export function validateFeishuDocPrepared(
  title: string,
  subtitle: string,
  roundsBodyBytes: number,
  hasBody: boolean,
): { ok: true; bytes: number; error: '' } | { ok: false; bytes: number; error: string } {
  const headBytes: number = utf8ByteLength(shareMarkdownHeader(title, subtitle));
  const bytes: number = hasBody ? headBytes + 2 + roundsBodyBytes + 1 : headBytes + 1;
  if (bytes > MAX_FEISHU_DOC_BYTES) {
    return {
      ok: false,
      bytes,
      error: `选中内容约 ${Math.ceil(bytes / 1024)} KB，超过飞书文档单次 200 KB 上限，请减少勾选轮次或先复制 Markdown`,
    };
  }
  return { ok: true, bytes, error: '' };
}

/** 导出飞书云文档前的体积校验（与服务端 200 KB UTF-8 上限对齐） */
export function validateFeishuDoc(markdown: string): { ok: true; bytes: number; error: '' } | { ok: false; bytes: number; error: string } {
  const bytes = utf8ByteLength(markdown);
  if (bytes > MAX_FEISHU_DOC_BYTES) {
    return {
      ok: false,
      bytes,
      error: `选中内容约 ${Math.ceil(bytes / 1024)} KB，超过飞书文档单次 200 KB 上限，请减少勾选轮次或先复制 Markdown`,
    };
  }
  return { ok: true, bytes, error: '' };
}

/** 基于已缓存的 turns 条数与 JSON 字节数 O(1) 校验网页分享体积（逐字节等价于 validateWebShare，打字不重序列化 turns） */
export function validateWebSharePrepared(input: {
  title: string;
  subtitle?: string;
  turnsCount: number;
  turnsJsonBytes: number;
  theme: 'light' | 'dark';
  expiresAt?: number | null;
}): { ok: true; turnsCount: number; bytes: number; error: '' } | { ok: false; turnsCount: number; bytes: number; error: string } {
  const { turnsCount } = input;
  if (!turnsCount) {
    return { ok: false, turnsCount: 0, bytes: 0, error: '勾选的对话没有可分享的正文或图片' };
  }
  if (turnsCount > MAX_SHARE_TURNS) {
    return {
      ok: false,
      turnsCount,
      bytes: 0,
      error: `已选 ${turnsCount} 条记录，超过在线分享最多 ${MAX_SHARE_TURNS} 条的上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  const shellBytes: number = utf8ByteLength(
    JSON.stringify({
      title: input.title,
      ...(input.subtitle !== undefined ? { subtitle: input.subtitle } : {}),
      turns: [],
      theme: input.theme,
      ...(input.expiresAt !== undefined ? { expiresAt: input.expiresAt } : {}),
    }),
  );
  const bytes: number = shellBytes - 2 + input.turnsJsonBytes;
  if (bytes > MAX_SHARE_PAYLOAD_BYTES) {
    return {
      ok: false,
      turnsCount,
      bytes,
      error: `分享内容（含内嵌图片）约 ${(bytes / 1024 / 1024).toFixed(2)} MB，超过在线分享 2 MB 上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  return { ok: true, turnsCount, bytes, error: '' };
}

/** 生成在线网页分享前的条数与体积校验（与服务端 50 条记录、2 MB JSON 上限对齐） */
export function validateWebShare(input: {
  title: string;
  subtitle?: string;
  turns: ShareTurn[];
  theme: 'light' | 'dark';
  expiresAt?: number | null;
}): { ok: true; turnsCount: number; bytes: number; error: '' } | { ok: false; turnsCount: number; bytes: number; error: string } {
  const turnsCount = input.turns.length;
  if (!turnsCount) {
    return { ok: false, turnsCount: 0, bytes: 0, error: '勾选的对话没有可分享的正文或图片' };
  }
  if (turnsCount > MAX_SHARE_TURNS) {
    return {
      ok: false,
      turnsCount,
      bytes: 0,
      error: `已选 ${turnsCount} 条记录，超过在线分享最多 ${MAX_SHARE_TURNS} 条的上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  const bytes = utf8ByteLength(JSON.stringify(input));
  if (bytes > MAX_SHARE_PAYLOAD_BYTES) {
    return {
      ok: false,
      turnsCount,
      bytes,
      error: `分享内容（含内嵌图片）约 ${(bytes / 1024 / 1024).toFixed(2)} MB，超过在线分享 2 MB 上限，请减少勾选轮次或改用下载离线网页`,
    };
  }
  return { ok: true, turnsCount, bytes, error: '' };
}

/** 已选轮次的稳定内容指纹：快照轮询重建数组引用或选中运行中轮次流式变化时，不反复触发长图重绘 */
export function roundSelectionSignature(rounds: ShareRound[]): string {
  return rounds
    .map((r) => {
      const oSig = r.owner
        .map((o) => {
          const t: string = ownerText(o);
          return `${o.key}:${t.length}:${t.slice(0, 24)}:${t.slice(-24)}:${(o.images ?? []).map((im) => im.id).join(',')}`;
        })
        .join(';');
      const a = r.agent;
      const aSig = !a
        ? ''
        : a.status === 'running'
          ? `${a.key}:running`
          : `${a.key}:${a.status}:${a.body.length}:${a.body.slice(0, 24)}:${a.body.slice(-24)}:${(a.images ?? []).map((im) => im.id).join(',')}`;
      const sp: ShareSpeaker | undefined = r.speaker;
      return `${r.key}|${r.who}|${sp ? `${sp.kind}:${sp.name}:${sp.avatar ?? ''}:${sp.number ?? ''}` : ''}|${oSig}|${aSig}`;
    })
    .join('\n');
}

// ---------- 选轮次（分享弹窗左栏）：每轮一行的摘要、按时段分组、连选一段、顶上的摘要和快捷范围 ----------

const pad2 = (n: number): string => String(n).padStart(2, '0');

/** 时分：19:09 */
function fmtHm(epochSec: number): string {
  const d = new Date(epochSec * 1000);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** 月日：12-08 */
function fmtMd(epochSec: number): string {
  const d = new Date(epochSec * 1000);
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/** Markdown 变成一行纯文字：去掉粗体、斜体、删除线、反引号、标题井号、引用和列表符号、表格竖线和 HTML 标签，链接和图片只留文字 */
export function plainText(md: string): string {
  return String(md ?? '')
    .replace(/\r\n?/gu, '\n')
    .split('\n')
    .filter((line) => !/^\s*(?:`{3,}|~{3,})/u.test(line) && !/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/u.test(line)
      && !/^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$/u.test(line))
    .map((line) => line
      .replace(/^\s{0,3}#{1,6}\s+/u, '')
      .replace(/^\s*(?:>\s?)+/u, '')
      .replace(/^\s*[-*+]\s+(?:\[[ xX]\]\s+)?/u, '')
      .replace(/^\s*\d+[.)]\s+/u, '')
      .replace(/\|/gu, ' '))
    .join(' ')
    .replace(/!\[([^\]]*)\]\([^)\s]*\)/gu, '$1')
    .replace(/\[([^\]]+)\]\([^)\s]*\)/gu, '$1')
    .replace(/<\/?[a-z][^>]*>/giu, ' ')
    .replace(/\*\*([^*]+)\*\*/gu, '$1')
    .replace(/~~([^~]+)~~/gu, '$1')
    .replace(/`([^`]+)`/gu, '$1')
    .replace(/(^|[^\w*])\*([^*\s][^*]*)\*/gu, '$1$2')
    .replace(/\s+/gu, ' ')
    .trim();
}

const SNIPPET_CHARS = 120;
/** 单独占一行的短标签（“调度记录：”）：摘要跳过它，取下面真正的第一句 */
const LABEL_LINE = /^\s*(?:\*\*)?[^\s:：*]{1,8}[:：](?:\*\*)?\s*$/u;

/** 截到 SNIPPET_CHARS 个字，截了补省略号 */
const clip = (text: string): string => (text.length > SNIPPET_CHARS ? `${text.slice(0, SNIPPET_CHARS - 1)}…` : text);

/** 回答的第一句：跳过开头单独一行的短标签，去掉 Markdown 记号，到第一个句号、问号、感叹号或换行为止 */
export function firstSentence(md: string): string {
  const lines: string[] = String(md ?? '').replace(/\r\n?/gu, '\n').split('\n').filter((l) => l.trim());
  while (lines.length > 1 && LABEL_LINE.test(lines[0])) lines.shift();
  for (const line of lines) {
    const text: string = plainText(line);
    if (!text) continue;
    const end: number = text.search(/[。！？]|[!?](?=\s|$)/u);
    return clip(end >= 0 ? text.slice(0, end + 1) : text);
  }
  return '';
}

/** 你问的那句：引用的那几行（“> 引用 …”）不算，只留你自己说的 */
export function askOf(text: string): string {
  const own: string = String(text ?? '').replace(/\r\n?/gu, '\n').split('\n').filter((l) => !/^\s*>/u.test(l)).join('\n');
  return clip(plainText(own) || plainText(text));
}

/** 列表里一轮的样子：你问的（没问就是空串）、回答第一句、能搜的全文（小写） */
export interface RoundDigest {
  ask: string;
  answer: string;
  text: string;
  /** 这一轮的时刻（秒）：回答的结束时刻，没有就用开始或你发话的时刻 */
  at: number | null;
  /** Covey 自己起的一轮（叫醒负责人、到点回来看），不是你刚说的话 */
  auto: boolean;
}

export function roundAt(r: ShareRound): number | null {
  return r.agent?.ended_at || r.agent?.started_at || r.owner[0]?.started_at || r.owner[0]?.ended_at || null;
}

export function roundDigest(r: ShareRound): RoundDigest {
  const asked: string = r.owner.map(ownerText).find((t) => t.trim()) ?? '';
  const answer: string = r.agent ? firstSentence(stripLegacyGreyNote(r.agent.body)) : '';
  return {
    ask: asked ? askOf(asked) : '',
    answer: answer || (r.agent?.status === 'running' ? '正在回答…' : '（没有正文）'),
    text: `${r.owner.map(ownerText).join('\n')}\n${r.agent?.body ?? ''}\n${r.speaker && !r.speaker.sameInPicker ? r.speaker.name : ''}`.toLowerCase(),
    at: roundAt(r),
    auto: Boolean(r.agent?.auto) && !asked,
  };
}

/** 一天分四段：凌晨 0–6、上午 6–12、下午 12–18、晚上 18–24 */
const PARTS: readonly { name: string; span: string }[] = [
  { name: '凌晨', span: '6:00 前' },
  { name: '上午', span: '6:00–12:00' },
  { name: '下午', span: '12:00–18:00' },
  { name: '晚上', span: '18:00 以后' },
];

/** 轮次按“日期 + 时段”分组（rows 已按先后排好）：组头写“12-08 晚上 · 18:00 以后”和这组几轮；没有时刻的单成一组 */
export function groupByPart<T extends { at: number | null }>(rows: T[]): { id: string; label: string; rows: T[] }[] {
  const out: { id: string; label: string; rows: T[] }[] = [];
  for (const row of rows) {
    let id = 'none';
    let label = '时间不详';
    if (row.at) {
      const part = PARTS[Math.floor(new Date(row.at * 1000).getHours() / 6)];
      id = `${fmtMd(row.at)}|${part.name}`;
      label = `${fmtMd(row.at)} ${part.name} · ${part.span}`;
    }
    const last = out[out.length - 1];
    if (last && last.id.startsWith(`${id}#`)) last.rows.push(row);
    else out.push({ id: `${id}#${out.length}`, label, rows: [row] });
  }
  return out;
}

/** 点一下：勾上或取消一轮；最后一轮不让取消（分享至少要一轮） */
export function toggleKey(selected: readonly string[], key: string): string[] {
  if (selected.includes(key)) return selected.length > 1 ? selected.filter((k) => k !== key) : [...selected];
  return [...selected, key];
}

/** Shift + 点：从上次点的那轮（anchor）到这轮整段勾上，原来勾的都留着（order 可以是筛选后看得见的那几轮） */
export function selectSpan(order: readonly string[], selected: readonly string[], anchor: string, key: string): string[] {
  const a: number = order.indexOf(anchor);
  const b: number = order.indexOf(key);
  const [lo, hi] = a < 0 || b < 0 ? [b, b] : a <= b ? [a, b] : [b, a];
  const span: string[] = lo < 0 ? [key] : order.slice(lo, hi + 1);
  return [...selected, ...span.filter((k) => !selected.includes(k))];
}

/** 行尾的「从这开始」「到这结束」：选中变成连着的一段，另一头用现在已选的最末（最前）一轮 */
export function selectFrom(order: readonly string[], selected: readonly string[], key: string, edge: 'start' | 'end'): string[] {
  const at: number = order.indexOf(key);
  if (at < 0) return [...selected];
  const idx: number[] = selected.map((k) => order.indexOf(k)).filter((i) => i >= 0);
  if (edge === 'start') {
    const hi: number = Math.max(at, ...idx);
    return order.slice(at, hi + 1);
  }
  const lo: number = Math.min(at, ...idx);
  return order.slice(lo, at + 1);
}

/** 已选的分成几段连着的：每段的起止下标（order 里的） */
export function segmentsOf(order: readonly string[], selected: readonly string[]): { from: number; to: number }[] {
  const set = new Set(selected);
  const out: { from: number; to: number }[] = [];
  order.forEach((k, i) => {
    if (!set.has(k)) return;
    const last = out[out.length - 1];
    if (last && last.to === i - 1) last.to = i;
    else out.push({ from: i, to: i });
  });
  return out;
}

const spanText = (a: number, b: number): string => (a === b ? `${a}` : `${a}–${b}`);

/** “第 105–114 轮”：几个号（从 1 数、排好）连成段写；超过 3 段只写首尾和轮数 */
export function roundsLabel(numbers: readonly number[]): string {
  if (!numbers.length) return '';
  const segs: [number, number][] = [];
  for (const n of numbers) {
    const last = segs[segs.length - 1];
    if (last && last[1] === n - 1) last[1] = n;
    else segs.push([n, n]);
  }
  if (segs.length > 3) return `第 ${numbers[0]}–${numbers[numbers.length - 1]} 轮里的 ${numbers.length} 轮`;
  return `第 ${segs.map(([a, b]) => spanText(a, b)).join('、')} 轮`;
}

/** 时间段：“12-08 19:09 → 20:23”，跨天写两头的日期；只有一个时刻写一个 */
export function spanLabel(times: readonly (number | null)[]): string {
  const ts: number[] = times.filter((t): t is number => !!t);
  if (!ts.length) return '';
  const a: number = Math.min(...ts);
  const b: number = Math.max(...ts);
  if (fmtClock(a) === fmtClock(b)) return fmtClock(a);
  return `${fmtClock(a)} → ${fmtMd(a) === fmtMd(b) ? fmtHm(b) : fmtClock(b)}`;
}

/** 字数：不到一万写“约 860 字”，过万写“约 1.2 万字” */
export function charsLabel(n: number): string {
  if (n < 10_000) return `约 ${Math.max(0, Math.round(n))} 字`;
  return `约 ${(n / 10_000).toFixed(1)} 万字`;
}

export interface PickSummary {
  /** 大字：“第 105–114 轮” */
  title: string;
  /** 下一行：“12-08 19:09 → 20:23 · 10 轮 · 你问了 2 次 · 约 1.0 万字” */
  line: string;
  /** 不连着的时候每段一个：段首的 key 和“第 3–5 轮”这样的字 */
  segments: { key: string; label: string }[];
  count: number;
}

/** 左栏顶上的摘要：轮号按 all 里的先后从 1 数 */
export function pickSummary(all: readonly ShareRound[], selected: readonly string[]): PickSummary {
  const order: string[] = all.map((r) => r.key);
  const segs = segmentsOf(order, selected);
  const picked: ShareRound[] = segs.flatMap((s) => all.slice(s.from, s.to + 1));
  const numbers: number[] = segs.flatMap((s) => Array.from({ length: s.to - s.from + 1 }, (_, i) => s.from + i + 1));
  const asked: number = picked.reduce((n, r) => n + r.owner.filter((o) => ownerText(o).trim()).length, 0);
  const chars: number = picked.reduce((n, r) => n + r.owner.reduce((m, o) => m + ownerText(o).length, 0) + (r.agent?.body.length ?? 0), 0);
  const span: string = spanLabel(picked.map(roundAt));
  return {
    title: roundsLabel(numbers),
    line: [span, `${picked.length} 轮`, asked ? `你问了 ${asked} 次` : '', charsLabel(chars)].filter(Boolean).join(' · '),
    segments: segs.length > 1 ? segs.map((s) => ({ key: order[s.from], label: `第 ${spanText(s.from + 1, s.to + 1)} 轮` })) : [],
    count: picked.length,
  };
}

/** 分享出去的副标题：“12-08 19:09 → 20:23 · 第 105–114 轮” */
export function shareSubtitle(all: readonly ShareRound[], selected: readonly string[]): string {
  const order: string[] = all.map((r) => r.key);
  const segs = segmentsOf(order, selected);
  const numbers: number[] = segs.flatMap((s) => Array.from({ length: s.to - s.from + 1 }, (_, i) => s.from + i + 1));
  const span: string = spanLabel(segs.flatMap((s) => all.slice(s.from, s.to + 1)).map(roundAt));
  return [span, roundsLabel(numbers)].filter(Boolean).join(' · ');
}

/** 快捷范围：当前这轮、最近 10 轮、今天、我问过的、全部（只有一轮时只给当前这轮） */
export function quickRanges(all: readonly ShareRound[], initialKey: string, nowSec: number): { id: string; label: string; keys: string[] }[] {
  const out: { id: string; label: string; keys: string[] }[] = [{ id: 'one', label: '当前这轮', keys: [initialKey] }];
  if (all.length < 2) return out;
  if (all.length > 10) out.push({ id: 'last10', label: '最近 10 轮', keys: all.slice(-10).map((r) => r.key) });
  const today: string = fmtMd(nowSec);
  const todays: string[] = all.filter((r) => {
    const at = roundAt(r);
    return at !== null && fmtMd(at) === today && Math.abs(nowSec - at) < 86_400;
  }).map((r) => r.key);
  if (todays.length && todays.length < all.length) out.push({ id: 'today', label: '今天', keys: todays });
  const asked: string[] = all.filter((r) => r.owner.some((o) => ownerText(o).trim())).map((r) => r.key);
  if (asked.length && asked.length < all.length) out.push({ id: 'asked', label: `我问过的 ${asked.length}`, keys: asked });
  out.push({ id: 'all', label: `全部 ${all.length}`, keys: all.map((r) => r.key) });
  return out;
}

/** 长图画满时预览下面那句话，和「只留装得下的 N 轮」要留下的轮次 */
export interface CutNotice {
  text: string;
  keep: string[];
}

/**
 * 长图画满了说清楚画到哪一轮：picked 是这次画的轮次（先后排好），roundOf 是每条记录属于 picked 的第几个，
 * done 是整条画完的记录数，started 是动了笔的记录数（比 done 多 1 就是有一条画了一半），number 给出一轮在全部轮次里的号。
 */
export function cutNotice(
  picked: readonly string[],
  roundOf: readonly number[],
  done: number,
  started: number,
  number: (key: string) => number,
): CutNotice | null {
  if (done >= roundOf.length) return null;
  const cutRound: number = roundOf[done];
  const firstTurnOfCut: number = roundOf.indexOf(cutRound);
  const halfway: boolean = started > done || done > firstTurnOfCut;
  const keep: string[] = picked.slice(0, cutRound);
  const lost: number[] = picked.slice(halfway ? cutRound + 1 : cutRound).map(number);
  const reached: string = halfway
    ? `长图画到第 ${number(picked[cutRound])} 轮中途就满了`
    : keep.length ? `长图画到第 ${number(keep[keep.length - 1])} 轮就满了` : '长图第一轮就装不下';
  const tail: string = lost.length ? `，${roundsLabel(lost)}会被截掉` : '，这一轮后半段会被截掉';
  return { text: `${reached}${tail}`, keep };
}

/** 脱敏记号换成看得懂的字（飞书文档里不认 [[…]]） */
export const readableRedaction = (text: string): string => text
  .split(REDACT_BLOCK_TOKEN).join('【已隐私涂红】')
  .split(REDACT_INLINE_TOKEN).join('【已脱敏】');

/** 整份飞书文档的 Markdown：标题、副标题和正文都从脱敏过的那份拿 */
export function shareDocMarkdown(doc: { title: string; subtitle?: string; turns: readonly ShareTurn[] }): string {
  return readableRedaction(composeShareMarkdown(doc.title, doc.subtitle ?? '', turnsToBodyMarkdown(doc.turns)));
}

/** 飞书文档的正文：从脱敏过的记录拼（和长图、网页同一套隐私规则），脱敏记号换成看得懂的字 */
export function turnsToBodyMarkdown(turns: readonly ShareTurn[]): string {
  const lines: string[] = [];
  for (const t of turns) {
    const body: string = t.body.trim();
    if (!body) continue;
    const who: string = t.role === 'owner' ? '提问' : `${t.badge ? `${t.badge} ` : ''}${t.who || 'Covey'}`;
    lines.push(`### ${who}${t.time ? ` · ${t.time}` : ''}`, '', body, '');
  }
  return readableRedaction(lines.join('\n').trim());
}
