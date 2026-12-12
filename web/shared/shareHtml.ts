/**
 * 对话网页分享的纯渲染器（前后端共用，零外部依赖）：
 * - 前端「下载离线网页 (.html)」和「新标签页预览」直接调用 renderShareDocument；
 * - 服务端 GET /share/:token 渲染只读在线网页也调用同一个 renderShareDocument，保证两处视觉与安全策略完全一致。
 * - 所有用户输入正文严格 HTML 转义、链接仅放行 http/https/mailto、内嵌图仅放行安全的 data:image/*;base64，彻底防止 XSS。
 */

export interface ShareImage {
  dataUrl: string;
  alt?: string;
}

export interface ShareTurn {
  /** 稳定的轮次身份键（前端手动涂红按它绑定区块编号，避免增减勾选轮次后下标漂移；服务端落库时忽略） */
  key?: string;
  role: 'owner' | 'agent';
  who: string;
  time?: string;
  body: string;
  images?: ShareImage[];
  /** 回答头的头像图（管家、负责人的，data:image）；没有时看 badge，再没有画名字首字 */
  avatar?: string;
  /** 话题的 T 号（“T12”），画成话题颜色的胶囊放在名字前 */
  badge?: string;
  /** badge 的底色（话题的身份色，#RRGGBB） */
  hue?: string;
}

export interface ShareDocumentInput {
  title: string;
  subtitle?: string;
  createdAt?: number;
  expiresAt?: number | null;
  turns: ShareTurn[];
  theme?: 'light' | 'dark';
}

export interface ShareMeta {
  token: string;
  url: string;
  title: string;
  subtitle?: string;
  turns_count: number;
  created_at: number;
  expires_at: number | null;
}

export interface CreateShareRequest {
  title: string;
  subtitle?: string;
  turns: ShareTurn[];
  expires_days?: number;
  theme?: 'light' | 'dark';
}

export interface CreateShareResponse {
  token: string;
  url: string;
  title: string;
  created_at: number;
  expires_at: number | null;
}

const SAFE_DATA_IMG_RE = /^data:image\/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/=]+$/u;
const SAFE_HREF_RE = /^(?:https?:\/\/|mailto:)/iu;
const REDACT_INLINE_LITERAL = '[[已脱敏]]';
const REDACT_BLOCK_LITERAL = '[[已隐私涂红]]';
const REDACT_INLINE_HTML = '<span class="sh-redact" aria-label="已隐私脱敏">已脱敏</span>';
const REDACT_BLOCK_HTML = '<div class="sh-redact-blk" aria-label="已隐私涂红">已隐私涂红</div>';

function renderRedactionTokens(escaped: string): string {
  return escaped
    .split(REDACT_BLOCK_LITERAL).join(REDACT_BLOCK_HTML)
    .split(REDACT_INLINE_LITERAL).join(REDACT_INLINE_HTML);
}

function trimKeepRedactionToken(raw: string, maxLen: number, ellipsis = false): string {
  if (raw.length <= maxLen) return raw;
  let cut = ellipsis ? maxLen - 1 : maxLen;
  const openIdx = raw.lastIndexOf('[[', cut);
  if (openIdx >= 0 && raw.indexOf(']]', openIdx) + 2 > cut) cut = openIdx;
  const head = raw.slice(0, cut).trimEnd();
  return ellipsis ? `${head}…` : head;
}

export interface NormalizedShareInput {
  title: string;
  subtitle?: string;
  turns: ShareTurn[];
  expiresAt: number | null;
  theme: 'light' | 'dark';
}

const MAX_SHARE_TURNS = 50;
const MAX_SHARE_IMAGES_PER_TURN = 6;
const MAX_SHARE_PAYLOAD_CHARS = 2_000_000;
/** 头像图是缩成 44px 的小图，几 KB；放宽到 64 KB，再大就不要了（画首字） */
const MAX_AVATAR_CHARS = 64_000;
const BADGE_RE = /^T\d{1,6}$/u;
const HUE_RE = /^#[0-9A-Fa-f]{6}$/u;

/** 校验并整理客户端提交的网页分享内容（纯函数，前后端和单测共用） */
export function normalizeShareInput(
  raw: unknown,
  nowSec: number = Math.floor(Date.now() / 1000),
): { ok: true; value: NormalizedShareInput } | { ok: false; error: string } {
  const d = (raw && typeof raw === 'object' ? raw : {}) as Partial<CreateShareRequest>;
  const asStr = (v: unknown): string => (typeof v === 'string' ? v : '');
  const title = asStr(d.title).split(/\s+/u).filter(Boolean).join(' ').slice(0, 120) || 'Covey 对话分享';
  const subtitle = asStr(d.subtitle).split(/\s+/u).filter(Boolean).join(' ').slice(0, 160);
  if (!Array.isArray(d.turns) || !d.turns.length) {
    return { ok: false, error: '请至少选择一条对话再生成分享' };
  }
  if (d.turns.length > MAX_SHARE_TURNS) {
    return { ok: false, error: `单次网页分享最多包含 ${MAX_SHARE_TURNS} 条记录` };
  }
  const turns: ShareTurn[] = [];
  for (const item of d.turns) {
    const t = (item && typeof item === 'object' ? item : {}) as Record<string, unknown>;
    const role: 'owner' | 'agent' = t.role === 'owner' ? 'owner' : 'agent';
    const who = trimKeepRedactionToken(asStr(t.who).trim(), 60, true) || (role === 'owner' ? '我' : 'Covey');
    const time = asStr(t.time).slice(0, 40);
    const body = asStr(t.body);
    const rawImgs = Array.isArray(t.images) ? t.images.slice(0, MAX_SHARE_IMAGES_PER_TURN) : [];
    const images: ShareImage[] = [];
    for (const rawImg of rawImgs) {
      const im = (rawImg && typeof rawImg === 'object' ? rawImg : {}) as Record<string, unknown>;
      const dataUrl = asStr(im.dataUrl);
      if (isSafeShareImageUrl(dataUrl)) {
        const alt = trimKeepRedactionToken(asStr(im.alt).trim(), 80, true);
        images.push({ dataUrl, ...(alt ? { alt } : {}) });
      }
    }
    if (!body.trim() && !images.length) continue;
    const avatar = asStr(t.avatar);
    const badge = asStr(t.badge);
    const hue = asStr(t.hue);
    turns.push({
      role,
      who,
      ...(time ? { time } : {}),
      body,
      ...(images.length ? { images } : {}),
      ...(role === 'agent' && avatar.length <= MAX_AVATAR_CHARS && isSafeShareImageUrl(avatar) ? { avatar } : {}),
      ...(role === 'agent' && BADGE_RE.test(badge) ? { badge, ...(HUE_RE.test(hue) ? { hue } : {}) } : {}),
    });
  }
  if (!turns.length) {
    return { ok: false, error: '勾选的对话没有可分享的正文或图片' };
  }
  const daysRaw = d.expires_days;
  let expiresAt: number | null = nowSec + 7 * 86400;
  if (daysRaw === 0) {
    expiresAt = null;
  } else if (typeof daysRaw === 'number' && Number.isFinite(daysRaw) && daysRaw > 0) {
    const clamped = Math.min(365, Math.max(1, Math.round(daysRaw)));
    expiresAt = nowSec + clamped * 86400;
  }
  const theme: 'light' | 'dark' = d.theme === 'dark' ? 'dark' : 'light';
  const value: NormalizedShareInput = { title, ...(subtitle ? { subtitle } : {}), turns, expiresAt, theme };
  if (new TextEncoder().encode(JSON.stringify(value)).byteLength > MAX_SHARE_PAYLOAD_CHARS) {
    return { ok: false, error: '分享内容（含内嵌图片）超过 2 MB，请减少勾选轮次或改用离线网页下载' };
  }
  return { ok: true, value };
}

export function isSafeShareImageUrl(url: string): boolean {
  return typeof url === 'string' && url.length <= 1_800_000 && SAFE_DATA_IMG_RE.test(url);
}

export function escapeHtml(raw: string): string {
  return String(raw ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

export function safeLinkHref(url: string): string | null {
  const trimmed = String(url ?? '').trim();
  if (!trimmed || !SAFE_HREF_RE.test(trimmed)) return null;
  return trimmed;
}

/** 扫描替换支持嵌套方括号（如 [[已脱敏]]）的 Markdown 链接，避免链接文字脱敏后退化成裸 Markdown */
function replaceMarkdownLinks(input: string, onLink: (label: string, hrefRaw: string) => string): string {
  let out = '';
  let i = 0;
  while (i < input.length) {
    if (input[i] === '[' && input[i + 1] !== '[') {
      let j = i + 1;
      let depth = 1;
      let valid = true;
      while (j < input.length && depth > 0) {
        if (input[j] === '\n') {
          valid = false;
          break;
        }
        if (input[j] === '[') depth += 1;
        else if (input[j] === ']') depth -= 1;
        j += 1;
      }
      if (valid && depth === 0 && input[j] === '(') {
        const label = input.slice(i + 1, j - 1);
        let k = j + 1;
        let pDepth = 1;
        while (k < input.length && pDepth > 0) {
          if (/\s/u.test(input[k])) break;
          if (input[k] === '(') pDepth += 1;
          else if (input[k] === ')') pDepth -= 1;
          k += 1;
        }
        if (pDepth === 0 && k > j + 2) {
          const hrefRaw = input.slice(j + 1, k - 1);
          out += onLink(label, hrefRaw);
          i = k;
          continue;
        }
      }
    }
    out += input[i];
    i += 1;
  }
  return out;
}

/** 行内 Markdown 渲染（所有原文先转义，再还原安全格式；受保护的链接标签不向 href 属性注入脱敏 HTML） */
function renderInline(raw: string): string {
  const codes: string[] = [];
  const links: string[] = [];
  let text = escapeHtml(raw);
  text = text.replace(/`([^`\n]+)`/g, (_m, inner: string) => {
    const idx = codes.length;
    codes.push(`<code>${renderRedactionTokens(inner)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  text = replaceMarkdownLinks(text, (label: string, hrefRaw: string) => {
    const decoded = hrefRaw.replace(/&amp;/g, '&');
    if (decoded.includes(REDACT_INLINE_LITERAL) || decoded.includes(REDACT_BLOCK_LITERAL)) {
      const renderedLabel = renderRedactionTokens(label).trim();
      const idx = links.length;
      links.push(!renderedLabel || renderedLabel === REDACT_INLINE_HTML ? REDACT_INLINE_HTML : `${renderedLabel} ${REDACT_INLINE_HTML}`);
      return `\u0000LINK${idx}\u0000`;
    }
    const safe = safeLinkHref(decoded);
    if (!safe) return `${label} (${hrefRaw})`;
    const idx = links.length;
    links.push(`<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${renderRedactionTokens(label)}</a>`);
    return `\u0000LINK${idx}\u0000`;
  });
  text = text.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  text = text.replace(/(?<![A-Za-z0-9_])__([^_\n]+)__(?![A-Za-z0-9_])/g, '<strong>$1</strong>');
  text = text.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
  text = text.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  text = text.replace(/(^|[^A-Za-z0-9_])_([^_\n]+)_(?![A-Za-z0-9_])/g, '$1<em>$2</em>');
  text = renderRedactionTokens(text);
  text = text.replace(/\u0000LINK(\d+)\u0000/g, (_m, i: string) => links[Number(i)] ?? '');
  text = text.replace(/\u0000CODE(\d+)\u0000/g, (_m, i: string) => codes[Number(i)] ?? '');
  return text;
}

const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/u;

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/u, '').replace(/\|$/u, '');
  return trimmed.split('|').map((c) => c.trim());
}

const QUOTE_CHARS = 40;

/**
 * 提问气泡里写的字（长图和网页分享页共用，拿的是脱敏以后的正文）：
 * - 不露 Markdown 记号：粗体、删除线、反引号去掉，链接只留文字，标题井号去掉，列表符号换成“•”；
 * - 开头引用的那几行（“> 引用 X：…”）缩成一行 quote：“负责人：前 40 个字…”，脱敏记号不从中间截断。
 */
export function ownerShareText(body: string): { quote: string; text: string } {
  const lines: string[] = String(body ?? '').replace(/\r\n?/gu, '\n').split('\n');
  let i = 0;
  while (i < lines.length && !lines[i].trim()) i += 1;
  const quoted: string[] = [];
  while (i < lines.length && /^\s*>/u.test(lines[i])) {
    quoted.push(lines[i].replace(/^\s*(?:>\s?)+/u, '').trim());
    i += 1;
  }
  // 只去成对的粗体、删除线、反引号：__init__.py、a__b 这类字原样留着
  const strip = (t: string): string => replaceMarkdownLinks(t, (label: string) => label)
    .replace(/\*\*([^*\n]+)\*\*/gu, '$1')
    .replace(/~~([^~\n]+)~~/gu, '$1')
    .replace(/`([^`\n]+)`/gu, '$1');
  let quote: string = strip(quoted.filter(Boolean).join(' ')).replace(/^引用\s*/u, '').replace(/^[^：:\n]{1,40}\s负责人([：:])/u, '负责人$1').replace(/^([^：:\n]{1,40}[：:])\s+/u, '$1').trim();
  if (quote.length > QUOTE_CHARS) {
    let cut = QUOTE_CHARS - 1;
    const open: number = quote.lastIndexOf('[[', cut);
    if (open >= 0 && quote.indexOf(']]', open) + 2 > cut) cut = open;
    quote = `${quote.slice(0, cut).trimEnd()}…`;
  }
  const text: string = lines.slice(i)
    .map((l) => strip(l)
      .replace(/^\s{0,3}#{1,6}\s+/u, '')
      .replace(/^(\s*)[-*+]\s+(?:\[[ xX]\]\s+)?/u, '$1• ')
      .replace(/^\s*(?:>\s?)+/u, ''))
    .join('\n')
    .replace(/\n{3,}/gu, '\n\n')
    .trim();
  return { quote, text };
}

/** 块级 Markdown 转安全 HTML（支持标题、代码块、表格、列表/任务项、引用与提示框、details 折叠、分隔线） */
export function renderShareMarkdown(md: string): string {
  const lines = String(md ?? '').replace(/\r\n/g, '\n').split('\n');
  const out: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    if (trimmed === REDACT_BLOCK_LITERAL) {
      out.push(REDACT_BLOCK_HTML);
      i += 1;
      continue;
    }

    // Fenced code block (with clean fallback for raw figure / ui / metrics blocks)
    const fence = /^(`{3,}|~{3,})\s*([^\s`~]*)\s*$/u.exec(trimmed);
    if (fence) {
      const marker = fence[1][0];
      const len = fence[1].length;
      const rawLang = (fence[2] || '').toLowerCase();
      const lang = escapeHtml(fence[2] || '');
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const cur = lines[i].trim();
        if (cur.startsWith(marker.repeat(len)) && cur.replace(new RegExp(`\\${marker}`, 'g'), '').trim() === '') {
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      if (rawLang === 'metrics') {
        const rows: [string, string, string][] = [];
        for (const rawRow of codeLines) {
          const t = rawRow.trim();
          if (!t || /^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$/u.test(t)) continue;
          if (t.includes('|')) {
            const c = splitTableRow(t);
            if (c.length >= 2 && c[0] && c[1]) rows.push([c[0], c[1], c.slice(2).filter(Boolean).join(' · ')]);
          } else {
            const pair = /^([^:：]+?)\s*[:：]\s*(.+)$/u.exec(t);
            if (pair) rows.push([pair[1].trim(), pair[2].trim(), '']);
          }
        }
        if (rows.length) {
          const hasDelta = rows.some((r) => Boolean(r[2]));
          const head = hasDelta
            ? '<thead><tr><th>指标</th><th>数值</th><th>变化</th></tr></thead>'
            : '<thead><tr><th>指标</th><th>数值</th></tr></thead>';
          const body = `<tbody>${rows.map((r) => (
            hasDelta
              ? `<tr><td>${renderInline(r[0])}</td><td>${renderInline(r[1])}</td><td>${renderInline(r[2] || '—')}</td></tr>`
              : `<tr><td>${renderInline(r[0])}</td><td>${renderInline(r[1])}</td></tr>`
          )).join('')}</tbody>`;
          out.push(`<div class="sh-tbl"><table>${head}${body}</table></div>`);
          continue;
        }
      }
      if (rawLang === 'figure') {
        const capLines: string[] = [];
        for (const rawRow of codeLines) {
          const t = rawRow.trim();
          if (!t) continue;
          if (/(?:img:[0-9a-f]{8,64}|img_[A-Za-z0-9_-]+|\/\S+\.(?:png|jpe?g|webp|gif))(?:\s*\||$)/iu.test(t)) continue;
          capLines.push(t);
        }
        const caption = capLines.join(' ').trim();
        if (caption) {
          out.push(`<blockquote><p>图解：${renderInline(caption)}</p></blockquote>`);
          continue;
        }
      }
      if (rawLang === 'ui') {
        try {
          const parsed = JSON.parse(codeLines.join('\n')) as Record<string, unknown>;
          if (parsed && typeof parsed === 'object' && typeof parsed.title === 'string' && parsed.title.trim()) {
            const title = renderInline(parsed.title.trim());
            const summary = typeof parsed.summary === 'string' && parsed.summary.trim() ? `<p>${renderInline(parsed.summary.trim())}</p>` : '';
            out.push(`<blockquote><p><strong>${title}</strong></p>${summary}</blockquote>`);
            continue;
          }
        } catch {
          /* 非合法 JSON 回落原代码块 */
        }
      }
      const codeHtml = renderRedactionTokens(escapeHtml(codeLines.join('\n')));
      out.push(
        `<div class="sh-code"><div class="sh-code-head"><span>${lang || 'text'}</span><button type="button" class="sh-copy" data-copy>复制</button></div><pre><code>${codeHtml}</code></pre></div>`,
      );
      continue;
    }

    // <details><summary>...</summary>...</details>
    if (/^<details>\s*$/iu.test(trimmed)) {
      i += 1;
      let summary = '展开明细';
      const innerLines: string[] = [];
      while (i < lines.length && !/^<\/details>\s*$/iu.test(lines[i].trim())) {
        const sumMatch = /^<summary>([\s\S]*?)<\/summary>\s*$/iu.exec(lines[i].trim());
        if (sumMatch && !innerLines.length) summary = sumMatch[1].trim() || summary;
        else innerLines.push(lines[i]);
        i += 1;
      }
      if (i < lines.length) i += 1;
      out.push(`<details class="sh-det"><summary>${renderInline(summary)}</summary><div class="sh-det-body">${renderShareMarkdown(innerLines.join('\n'))}</div></details>`);
      continue;
    }

    // Horizontal rule
    if (/^(?:-{3,}|\*{3,}|_{3,})$/u.test(trimmed)) {
      out.push('<hr />');
      i += 1;
      continue;
    }

    // Heading
    const heading = /^(#{1,6})\s+(.+)$/u.exec(line);
    if (heading) {
      const level = Math.min(4, Math.max(1, heading[1].length));
      out.push(`<h${level}>${renderInline(heading[2].trim())}</h${level}>`);
      i += 1;
      continue;
    }

    // GFM Table
    if (i + 1 < lines.length && line.includes('|') && TABLE_SEP_RE.test(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        bodyRows.push(splitTableRow(lines[i]));
        i += 1;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInline(h)}</th>`).join('')}</tr></thead>`;
      const tbody = `<tbody>${bodyRows.map((r) => `<tr>${headers.map((_, ci) => `<td>${renderInline(r[ci] ?? '')}</td>`).join('')}</tr>`).join('')}</tbody>`;
      out.push(`<div class="sh-tbl"><table>${thead}${tbody}</table></div>`);
      continue;
    }

    // Blockquote / GitHub callout (> [!NOTE])
    if (/^>\s?/u.test(trimmed)) {
      const qLines: string[] = [];
      while (i < lines.length && /^>\s?/u.test(lines[i].trim())) {
        qLines.push(lines[i].trim().replace(/^>\s?/u, ''));
        i += 1;
      }
      const callout = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/iu.exec(qLines[0] ?? '');
      if (callout) {
        const kind = callout[1].toUpperCase();
        const labels: Record<string, string> = { NOTE: '说明', TIP: '提示', IMPORTANT: '重点', WARNING: '注意', CAUTION: '警告' };
        const headTitle = callout[2].trim();
        const rest = qLines.slice(1).join('\n').trim();
        out.push(
          `<div class="sh-call sh-call-${kind.toLowerCase()}"><div class="sh-call-h">${labels[kind] ?? kind}${headTitle ? ` · ${renderInline(headTitle)}` : ''}</div>${rest ? renderShareMarkdown(rest) : ''}</div>`,
        );
      } else {
        out.push(`<blockquote>${renderShareMarkdown(qLines.join('\n'))}</blockquote>`);
      }
      continue;
    }

    // Unordered / Ordered list
    const ulMatch = /^\s*[-*+]\s+(.+)$/u.exec(line);
    const olMatch = /^\s*\d+\.\s+(.+)$/u.exec(line);
    if (ulMatch || olMatch) {
      const ordered = !!olMatch;
      const items: string[] = [];
      while (i < lines.length) {
        const m = ordered ? /^\s*\d+\.\s+(.+)$/u.exec(lines[i]) : /^\s*[-*+]\s+(.+)$/u.exec(lines[i]);
        if (!m) break;
        const body = m[1];
        const task = /^\[([ xX])\]\s+(.+)$/u.exec(body);
        if (task) {
          const checked = task[1].toLowerCase() === 'x';
          items.push(`<li class="sh-task">${checked ? '<span class="sh-chk on">✓</span>' : '<span class="sh-chk"></span>'}<span>${renderInline(task[2])}</span></li>`);
        } else {
          items.push(`<li>${renderInline(body)}</li>`);
        }
        i += 1;
      }
      out.push(ordered ? `<ol>${items.join('')}</ol>` : `<ul>${items.join('')}</ul>`);
      continue;
    }

    // Paragraph
    const pLines: string[] = [line];
    i += 1;
    while (
      i < lines.length
      && lines[i].trim()
      && !/^(#{1,6}\s+|`{3,}|~{3,}|>\s?|\s*[-*+]\s+|\s*\d+\.\s+|<details>\s*$|(?:-{3,}|\*{3,}|_{3,})$)/iu.test(lines[i].trim())
    ) {
      if (i + 1 < lines.length && lines[i].includes('|') && TABLE_SEP_RE.test(lines[i + 1])) break;
      pLines.push(lines[i]);
      i += 1;
    }
    out.push(`<p>${pLines.map((l) => renderInline(l)).join('<br />')}</p>`);
  }

  return out.join('\n');
}

function fmtShareTime(epochSec?: number): string {
  const d = epochSec ? new Date(epochSec * 1000) : new Date();
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** opts.noScript：分享弹窗里的沙箱预览用，不带切换深浅色和复制代码的小脚本（沙箱不让跑，带着只会在控制台报错） */
export function renderShareDocument(doc: ShareDocumentInput, opts?: { scriptNonce?: string; noScript?: boolean }): string {
  const rawTitle = (doc.title || 'Covey 对话分享').trim().slice(0, 120);
  const pageTitle = escapeHtml(rawTitle.split(REDACT_INLINE_LITERAL).join('已脱敏'));
  const title = renderRedactionTokens(escapeHtml(rawTitle));
  const subtitle = doc.subtitle ? renderRedactionTokens(escapeHtml(doc.subtitle.trim().slice(0, 160))) : '';
  const created = fmtShareTime(doc.createdAt);
  const expires = doc.expiresAt ? fmtShareTime(doc.expiresAt) : '';
  const initialTheme = doc.theme === 'dark' ? 'dark' : 'light';
  const nonceAttr = opts?.scriptNonce && /^[A-Za-z0-9+/=_-]+$/u.test(opts.scriptNonce) ? ` nonce="${opts.scriptNonce}"` : '';

  const turnsHtml = (doc.turns ?? []).map((t) => {
    const rawWho = trimKeepRedactionToken((t.who || (t.role === 'owner' ? '我' : 'Covey')).trim(), 60, true) || (t.role === 'owner' ? '我' : 'Covey');
    const who = renderRedactionTokens(escapeHtml(rawWho));
    const when = t.time ? `<span class="sh-time">${escapeHtml(t.time.slice(0, 40))}</span>` : '';
    const safeImgs = (t.images ?? []).filter((img) => isSafeShareImageUrl(img.dataUrl));
    const imgsHtml = safeImgs.length
      ? `<div class="sh-imgs">${safeImgs.map((img) => {
          const cleanAlt = (img.alt || '附图')
            .split(REDACT_BLOCK_LITERAL).join('已隐私涂红')
            .split(REDACT_INLINE_LITERAL).join('已脱敏');
          return `<img src="${img.dataUrl}" alt="${escapeHtml(cleanAlt)}" class="sh-img" loading="lazy" />`;
        }).join('')}</div>`
      : '';
    if (!t.body.trim() && !safeImgs.length) return '';
    if (t.role === 'owner') {
      // 提问对齐对话区柔和淡蓝微尖角气泡：不写“我 · 时间”，引用缩成带细蓝竖线的一行淡字，正文不露 Markdown 记号
      const bodyTrimmed = t.body.trim();
      const said = ownerShareText(t.body);
      const quoteHtml = bodyTrimmed && bodyTrimmed !== REDACT_BLOCK_LITERAL && said.quote
        ? `<div class="sh-quote">引用「${renderRedactionTokens(escapeHtml(said.quote))}」</div>`
        : '';
      const bodyHtml = !bodyTrimmed
        ? ''
        : bodyTrimmed === REDACT_BLOCK_LITERAL
          ? REDACT_BLOCK_HTML
          : said.text ? `<div class="sh-owner-body">${renderRedactionTokens(escapeHtml(said.text)).replace(/\n/g, '<br />')}</div>` : '';
      return `<section class="sh-turn sh-owner"><div class="sh-bubble">${quoteHtml}${bodyHtml}${imgsHtml}</div></section>`;
    }
    // 回答平铺：暖石圆角回答头横条（彩色 6px 圆角 T 号徽标、圆头像图或名字首字）、短名、淡一档的时间
    const face = t.avatar && t.avatar.length <= MAX_AVATAR_CHARS && isSafeShareImageUrl(t.avatar)
      ? `<img class="sh-av sh-av-pic" src="${t.avatar}" alt="" />`
      : t.badge && BADGE_RE.test(t.badge)
        ? `<span class="sh-tag"${t.hue && HUE_RE.test(t.hue) ? ` style="background:${t.hue}"` : ''}>${escapeHtml(t.badge)}</span>`
        : `<span class="sh-av">${escapeHtml(Array.from(rawWho.split(REDACT_INLINE_LITERAL).join('').trim())[0] ?? 'C')}</span>`;
    return `<section class="sh-turn sh-agent"><div class="sh-who">${face}<b>${who}</b>${when}</div><div class="sh-md">${renderShareMarkdown(t.body)}</div>${imgsHtml}</section>`;
  }).join('\n');

  return `<!doctype html>
<html lang="zh-CN" data-theme="${initialTheme}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="robots" content="noindex, nofollow" />
<title>${pageTitle} · Covey</title>
<style>
:root{--bg:#FFFFFF;--side:#F3F1EB;--card:#F5F3EC;--line:rgba(28,27,24,.09);--t1:#1C1B18;--t2:#4A4740;--t3:#5B574E;--t4:#7E786D;--brand:#1F54C7;--bubble:#E4EEFB;--bubble-bd:rgba(31,84,199,.16);--quote-fg:#4D6280;--quote-bar:rgba(31,84,199,.45);--who-bg:#F4F2ED;--who-bd:rgba(28,27,24,.08);--code-bg:#F6F4EE;--icode-bg:#EFECE4;--icode-bd:rgba(28,27,24,.06);--icode-fg:#1F54C7;--redact-bg:#F3E8E6;--redact-bd:#D9B8B4;--redact-fg:#8E2323;--redact-hatch:rgba(184,38,38,.12);}
html[data-theme="dark"]{--bg:#1C1B18;--side:#131210;--card:#24221E;--line:rgba(245,240,230,.10);--t1:#EFECE6;--t2:#B8B3A8;--t3:#A6A094;--t4:#8B8579;--brand:#68A2FF;--bubble:#1D2A40;--bubble-bd:rgba(104,162,255,.22);--quote-fg:#9BB2D4;--quote-bar:rgba(104,162,255,.55);--who-bg:#25231F;--who-bd:rgba(245,240,230,.09);--code-bg:#161513;--icode-bg:#272521;--icode-bd:rgba(245,240,230,.09);--icode-fg:#7AB0FF;--redact-bg:#2B1B1B;--redact-bd:#5D3636;--redact-fg:#F3B4B6;--redact-hatch:rgba(244,114,118,.16);}
*{box-sizing:border-box}
body{margin:0;background:var(--side);color:var(--t1);font:15px/1.67 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Segoe UI","Microsoft YaHei","Noto Sans CJK SC",sans-serif;-webkit-font-smoothing:antialiased}
.sh-shell{max-width:780px;margin:20px auto;padding:0 14px}
.sh-wrap{background:var(--bg);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.sh-head{padding:24px 28px 18px;border-bottom:1px solid var(--line);display:flex;align-items:flex-start;justify-content:space-between;gap:16px}
.sh-head h1{margin:0;font-size:19px;font-weight:600;line-height:1.4}
.sh-sub{margin-top:5px;font-size:12.5px;color:var(--t3);display:flex;flex-wrap:wrap;gap:10px}
.sh-theme{border:1px solid var(--line);background:var(--who-bg);color:var(--t2);border-radius:8px;padding:6px 10px;font-size:12px;cursor:pointer;flex:none}
.sh-body{padding:24px 28px 26px;display:flex;flex-direction:column;gap:20px}
.sh-agent+.sh-owner{margin-top:20px}
.sh-owner+.sh-owner{margin-top:-10px}
.sh-owner{display:flex;justify-content:flex-end}
.sh-bubble{max-width:84%;background:var(--bubble);border:1px solid var(--bubble-bd);border-radius:14px 14px 5px 14px;padding:13px 18px}
.sh-quote{font-size:13px;line-height:19px;color:var(--quote-fg);border-left:2.5px solid var(--quote-bar);padding-left:8px;margin-bottom:8px;word-break:break-word}
.sh-owner-body{font-size:15px;line-height:24px;color:var(--t1);word-break:break-word}
.sh-who{display:flex;align-items:center;gap:8px;min-height:34px;padding:5px 10px;margin-bottom:12px;border-radius:8px;background:var(--who-bg);border:1px solid var(--who-bd);font-size:14px}
.sh-who b{font-weight:600;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sh-av{width:22px;height:22px;flex:none;border-radius:50%;background:var(--brand);color:#fff;font-size:11px;font-weight:600;display:inline-flex;align-items:center;justify-content:center}
.sh-av-pic{object-fit:cover;background:var(--card)}
.sh-tag{flex:none;height:22px;min-width:22px;padding:0 7px;border-radius:6px;background:var(--brand);color:#fff;font-size:12px;font-weight:600;line-height:22px;text-align:center;font-variant-numeric:tabular-nums}
.sh-time{font-size:12px;color:var(--t4);font-variant-numeric:tabular-nums;flex:none}
.sh-md h1,.sh-md h2{font-size:18px;font-weight:600;margin:20px 0 8px}
.sh-md h3{font-size:15px;font-weight:600;margin:14px 0 6px}
.sh-md h4{font-size:14px;font-weight:600;margin:12px 0 4px}
.sh-md p{margin:0 0 12px;color:var(--t1)}
.sh-md p:last-child{margin-bottom:0}
.sh-md ul,.sh-md ol{margin:0 0 12px;padding-left:22px}
.sh-md li{margin:5px 0;line-height:1.65}
.sh-md li.sh-task{list-style:none;margin-left:-18px;display:flex;align-items:flex-start;gap:6px}
.sh-chk{display:inline-flex;align-items:center;justify-content:center;width:15px;height:15px;margin-top:5px;border:1px solid var(--line);border-radius:4px;font-size:10px;flex:none}
.sh-chk.on{background:#16a34a;border-color:#16a34a;color:#fff}
.sh-md a{color:var(--brand);text-decoration:none}
.sh-md a:hover{text-decoration:underline}
.sh-md code{font:13px/1.5 ui-monospace,"SF Mono","JetBrains Mono","DejaVu Sans Mono",monospace;background:var(--icode-bg);border:1px solid var(--icode-bd);color:var(--icode-fg);padding:1.5px 5.5px;border-radius:4.5px}
.sh-code{margin:12px 0;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--code-bg)}
.sh-code-head{display:flex;align-items:center;justify-content:space-between;padding:6px 12px;border-bottom:1px solid var(--line);font-size:11px;color:var(--t3)}
.sh-copy{border:1px solid var(--line);background:var(--bg);color:var(--t2);border-radius:6px;padding:2px 8px;font-size:11px;cursor:pointer}
.sh-code pre{margin:0;padding:12px;overflow:auto;font:12.5px/1.6 ui-monospace,"SF Mono","JetBrains Mono","DejaVu Sans Mono",monospace}
.sh-code pre code{background:transparent;border:0;color:var(--t1);padding:0}
.sh-tbl{margin:12px 0;border:1px solid var(--line);border-radius:10px;overflow:auto}
.sh-tbl table{width:100%;border-collapse:collapse;font-size:13px}
.sh-tbl th,.sh-tbl td{padding:7px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.sh-tbl th{background:var(--card);font-weight:600;color:var(--t2);white-space:nowrap}
.sh-tbl tr:last-child td{border-bottom:0}
.sh-md blockquote{margin:10px 0;padding:2px 12px;border-left:2.5px solid var(--brand);color:var(--t2)}
.sh-call{margin:10px 0;padding:8px 12px;border-left:2.5px solid var(--brand);background:var(--card);border-radius:0 8px 8px 0}
.sh-call-h{font-size:12px;font-weight:600;color:var(--t2);margin-bottom:4px}
.sh-det{margin:10px 0;border:1px solid var(--line);border-radius:10px;padding:8px 12px;background:var(--card)}
.sh-det summary{cursor:pointer;font-size:13px;font-weight:500;color:var(--t2)}
.sh-det-body{margin-top:8px;padding-left:10px;border-left:1px solid var(--line)}
.sh-md hr{border:0;border-top:1px solid var(--line);margin:16px 0}
.sh-imgs{display:flex;flex-wrap:wrap;gap:10px;margin-top:10px}
.sh-img{max-width:100%;max-height:360px;border-radius:10px;border:1px solid var(--line);cursor:zoom-in;object-fit:contain;background:var(--card)}
.sh-foot{padding:12px 8px 4px;font-size:12px;color:var(--t4);display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
.sh-foot-brand{display:inline-flex;align-items:center;gap:6px}
.sh-foot-brand b{font-weight:600;color:var(--t2)}
.sh-dot{width:7px;height:7px;border-radius:50%;background:var(--brand);flex:none}
.sh-lb{position:fixed;inset:0;background:rgba(0,0,0,.82);display:none;align-items:center;justify-content:center;padding:20px;z-index:50;cursor:zoom-out}
.sh-lb.open{display:flex}
.sh-lb img{max-width:96vw;max-height:92vh;border-radius:8px}
.sh-redact{display:inline-flex;align-items:center;padding:0 6px;margin:0 2px;border-radius:4px;border:1px solid var(--redact-bd);background:repeating-linear-gradient(-45deg,var(--redact-bg),var(--redact-bg) 4px,var(--redact-hatch) 4px,var(--redact-hatch) 6px);color:var(--redact-fg);font-size:11px;font-weight:500;line-height:18px;vertical-align:baseline}
.sh-redact-blk{margin:8px 0;padding:10px 14px;border-radius:8px;border:1px solid var(--redact-bd);background:repeating-linear-gradient(-45deg,var(--redact-bg),var(--redact-bg) 6px,var(--redact-hatch) 6px,var(--redact-hatch) 10px);color:var(--redact-fg);font-size:12px;font-weight:500;text-align:center}
@media(max-width:640px){.sh-shell{margin:10px auto;padding:0 10px}.sh-head,.sh-body{padding-left:16px;padding-right:16px}.sh-bubble{max-width:88%;padding:12px 15px}}
</style>
</head>
<body>
<div class="sh-shell">
<article class="sh-wrap">
  <header class="sh-head">
    <div>
      <h1>${title}</h1>
      <div class="sh-sub">
        ${subtitle ? `<span>${subtitle}</span>` : ''}
        ${created ? `<span>导出于 ${created}</span>` : ''}
        ${expires ? `<span>有效期至 ${expires}</span>` : ''}
      </div>
    </div>
    ${opts?.noScript ? '' : '<button type="button" class="sh-theme" id="sh-theme-btn">切换深浅色</button>'}
  </header>
  <main class="sh-body">${turnsHtml}</main>
</article>
<footer class="sh-foot">
  <span class="sh-foot-brand"><span class="sh-dot" aria-hidden="true"></span><b>Covey</b><span>· 工作台对话分享</span></span>
  <span>共 ${doc.turns.length} 条记录</span>
</footer>
</div>
<div class="sh-lb" id="sh-lb"><img alt="" id="sh-lb-img" /></div>
${opts?.noScript ? '' : `<script${nonceAttr}>
(function(){
  var btn=document.getElementById('sh-theme-btn');
  if(btn){btn.addEventListener('click',function(){var r=document.documentElement;r.setAttribute('data-theme',r.getAttribute('data-theme')==='dark'?'light':'dark');});}
  document.addEventListener('click',function(e){
    var t=e.target;
    if(t&&t.hasAttribute&&t.hasAttribute('data-copy')){
      var pre=t.closest('.sh-code')&&t.closest('.sh-code').querySelector('pre code');
      if(pre&&navigator.clipboard){navigator.clipboard.writeText(pre.textContent||'').then(function(){t.textContent='已复制';setTimeout(function(){t.textContent='复制';},1200);});}
    }
    if(t&&t.classList&&t.classList.contains('sh-img')){
      var lb=document.getElementById('sh-lb'),img=document.getElementById('sh-lb-img');
      if(lb&&img){img.src=t.src;lb.classList.add('open');}
    }
  });
  var lb=document.getElementById('sh-lb');
  if(lb){lb.addEventListener('click',function(){lb.classList.remove('open');});}
})();
</script>`}
</body>
</html>`;
}

/**
 * 飞书文档的成稿预览（分享弹窗右栏的沙箱 iframe 里显示，不对外）：照导入飞书以后的样子排，
 * 一级标题是分享标题、引用块是副标题、每条记录一个三级标题。Markdown 照样走 renderShareMarkdown，正文都先转义。
 */
export function renderDocPreview(markdown: string, theme: 'light' | 'dark' = 'light'): string {
  const dark = theme === 'dark';
  const v = dark
    ? '--bg:#1E1D1A;--paper:#262420;--line:#3A3833;--t1:#EFECE6;--t2:#B8B3A8;--t3:#A6A094;--brand:#68A2FF;--code-bg:#1E1D1A;--card:#2E2C27'
    : '--bg:#F3F1EB;--paper:#FFFFFF;--line:#E6E3DB;--t1:#1C1B18;--t2:#4A4740;--t3:#5B574E;--brand:#1F54C7;--code-bg:#F2EFE8;--card:#F0EDE6';
  return `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
:root{${v}}
*{box-sizing:border-box}
body{margin:0;padding:24px;background:var(--bg);color:var(--t1);font:15px/1.75 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Segoe UI","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
.doc{max-width:820px;margin:0 auto;padding:40px 56px 56px;background:var(--paper);border:1px solid var(--line);border-radius:10px;word-break:break-word}
.doc h1{margin:0 0 12px;font-size:28px;line-height:1.35;font-weight:700}
.doc h2{margin:22px 0 8px;font-size:20px;font-weight:600}
.doc h3{margin:24px 0 6px;font-size:16px;line-height:1.5;font-weight:600}
.doc h4{margin:14px 0 4px;font-size:15px;font-weight:600}
.doc p{margin:0 0 10px}
.doc ul,.doc ol{margin:0 0 10px;padding-left:22px}
.doc li{margin:3px 0}
.doc a{color:var(--brand);text-decoration:none}
.doc blockquote{margin:0 0 14px;padding:0 12px;border-left:3px solid var(--line);color:var(--t3)}
.doc blockquote p{margin:0}
.doc code{font:13px/1.5 ui-monospace,"SF Mono","JetBrains Mono",monospace;background:var(--code-bg);padding:1px 5px;border-radius:4px}
.sh-code{margin:10px 0;border:1px solid var(--line);border-radius:8px;background:var(--code-bg);overflow:hidden}
.sh-code-head{display:none}
.sh-code pre{margin:0;padding:12px;overflow:auto;font:12px/1.6 ui-monospace,"SF Mono","JetBrains Mono",monospace}
.sh-code pre code{background:transparent;padding:0}
.sh-tbl{margin:10px 0;overflow:auto}
.sh-tbl table{border-collapse:collapse;font-size:14px}
.sh-tbl th,.sh-tbl td{padding:6px 10px;border:1px solid var(--line);text-align:left;vertical-align:top}
.sh-tbl th{background:var(--card);font-weight:600}
.sh-call{margin:10px 0;padding:8px 12px;border-radius:8px;background:var(--card)}
.sh-call-h{font-size:13px;font-weight:600;color:var(--t2);margin-bottom:4px}
.sh-det{margin:10px 0}
.sh-det summary{color:var(--t2)}
.doc hr{border:0;border-top:1px solid var(--line);margin:16px 0}
.sh-chk{display:inline-flex;width:14px;height:14px;margin-right:6px;border:1px solid var(--line);border-radius:3px;font-size:10px;align-items:center;justify-content:center}
.sh-task{list-style:none;margin-left:-18px}
.sh-redact,.sh-redact-blk{color:var(--t3)}
@media(max-width:640px){body{padding:0}.doc{padding:20px 18px;border:0;border-radius:0}}
</style>
</head>
<body><article class="doc">${renderShareMarkdown(markdown)}</article></body>
</html>`;
}
