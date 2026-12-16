import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check, Code2, Copy, ExternalLink, Eye, FileText, Folder, FolderOpen, Maximize2, Minimize2, RefreshCw, ShieldCheck, X } from 'lucide-react';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { toast } from 'sonner';
import type { FilePreviewData, OutboxStatus } from '@shared/api.interface';
import { postOutbox } from '@client/src/api/workbench';
import { newOpId } from '@client/src/hooks/use-workbench';
import { errorText } from '@client/src/lib/workbench-format';
import { Md } from './Md';
import { MarqueeTitle } from './MarqueeTitle';
import {
  HTML_SANDBOX_ATTR,
  buildSandboxedHtml,
  closeFilePreview,
  decodeGzipBase64Text,
  isHtmlExt,
  openFilePreview,
  subscribeFilePreview,
  type FileTarget,
} from './filePreview';
import { splitHighlightedLines, useHighlight } from './highlight';
import { waitOutbox } from './sendOp';

interface CacheEntry {
  at: number;
  data: FilePreviewData;
}
const PREVIEW_CACHE = new Map<string, CacheEntry>();
const CACHE_TTL_MS = 120_000;
const CACHE_MAX = 20;
/** 超过此行数的纯文本/源码启用滑窗虚拟滚动与按视口切片高亮，避免 200KB 大文件阻塞主线程 */
const VIRTUAL_THRESHOLD = 260;
const EST_LINE_H = 22;
const VIRTUAL_OVERSCAN = 30;

function readPreviewCache(path: string): FilePreviewData | null {
  const hit = PREVIEW_CACHE.get(path);
  if (!hit) return null;
  if (Date.now() - hit.at >= CACHE_TTL_MS) {
    PREVIEW_CACHE.delete(path);
    return null;
  }
  // LRU 刷新访问顺序
  PREVIEW_CACHE.delete(path);
  PREVIEW_CACHE.set(path, hit);
  return hit.data;
}

function writePreviewCache(path: string, data: FilePreviewData): void {
  PREVIEW_CACHE.delete(path);
  PREVIEW_CACHE.set(path, { at: Date.now(), data });
  while (PREVIEW_CACHE.size > CACHE_MAX) {
    const oldest = PREVIEW_CACHE.keys().next().value;
    if (oldest !== undefined) PREVIEW_CACHE.delete(oldest);
    else break;
  }
}

function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

async function runBridgeOp(kind: 'file_preview' | 'file_open', payload: Record<string, unknown>, signal?: AbortSignal): Promise<OutboxStatus> {
  const opId: string = newOpId();
  const deadline: number = Date.now() + 35000;
  const first = await postOutbox({ op_id: opId, kind, payload }, { waitMs: 8000, signal });
  if (first.state === 'done' || first.state === 'failed') {
    return { op_id: first.op_id, kind, state: first.state, message: first.message ?? '', created_at: '' };
  }
  // 余下的时间用统一的长轮询等（sendOp 的 waitOutbox）
  const st: OutboxStatus | null = await waitOutbox(opId, { ms: Math.max(0, deadline - Date.now()), signal });
  if (signal?.aborted) throw new Error('aborted');
  if (st) return st;
  throw new Error('等待 Covey 响应超时，请确认 Covey Bridge 与远端执行端正在运行');
}

export const FilePreviewDrawer: React.FC = () => {
  // 文件是在跑 Covey 或 Mac 远端执行端的电脑上打开的：手机上叫“本机”会以为是手机，照实说（下面的 openWord）
  const desktop: boolean = useIsDesktop();
  const [target, setTarget] = useState<FileTarget | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [data, setData] = useState<FilePreviewData | null>(null);
  const [err, setErr] = useState<string>('');
  const [opening, setOpening] = useState<boolean>(false);
  const [copiedPath, setCopiedPath] = useState<boolean>(false);
  const [copiedBody, setCopiedBody] = useState<boolean>(false);
  const [sourceMode, setSourceMode] = useState<boolean>(false);
  const [wide, setWide] = useState<boolean>(false);
  const abortRef = useRef<AbortController | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => subscribeFilePreview((t) => setTarget(t)), []);

  const load = useCallback(async (t: FileTarget, bypassCache = false): Promise<void> => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setErr('');
    setSourceMode(!!t.lineStart);
    const cached = !bypassCache ? readPreviewCache(t.path) : null;
    if (cached) {
      setData(cached);
      setWide(cached.kind === 'html');
      setLoading(false);
      return;
    }
    setData(null);
    setLoading(true);
    try {
      const st = await runBridgeOp('file_preview', { path: t.path, accept_gzip: true }, ctrl.signal);
      if (ctrl.signal.aborted) return;
      if (st.state === 'failed') {
        setErr(st.message || '无法预览此文件');
      } else {
        let parsed = JSON.parse(st.message) as FilePreviewData;
        if (parsed.kind === 'html' && parsed.encoding === 'gzip+base64' && parsed.content_b64) {
          const decoded: string = await decodeGzipBase64Text(parsed.content_b64);
          if (ctrl.signal.aborted) return;
          parsed = {
            ...parsed,
            content: decoded,
            total_lines: decoded ? decoded.split('\n').length : 0,
            encoding: undefined,
            content_b64: undefined,
          };
        }
        writePreviewCache(t.path, parsed);
        setData(parsed);
        setWide(parsed.kind === 'html');
      }
    } catch (e: unknown) {
      if (ctrl.signal.aborted) return;
      setErr(e instanceof Error ? e.message : errorText(e));
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!target) {
      abortRef.current?.abort();
      setData(null);
      setErr('');
      setLoading(false);
      setWide(false);
      return;
    }
    void load(target);
  }, [target, load]);

  // Esc 关闭抽屉
  useEffect(() => {
    if (!target) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeFilePreview();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [target]);

  const isMd: boolean = data?.kind === 'text' && (data.ext === '.md' || data.ext === '.markdown' || data.ext === '.mdx');
  const isHtml: boolean = data?.kind === 'html' || (data?.kind === 'text' && isHtmlExt(data.ext) && !data.truncated && !data.render_blocked_reason);
  const canToggleSource: boolean = isMd || isHtml;
  const showingCode: boolean =
    (data?.kind === 'text' && (!canToggleSource || sourceMode)) ||
    (data?.kind === 'html' && sourceMode);

  const lines: string[] = useMemo(
    () => (showingCode && data?.content !== undefined ? data.content.split('\n') : []),
    [showingCode, data?.content],
  );
  const virtualized: boolean = showingCode && lines.length > VIRTUAL_THRESHOLD;
  const [winRange, setWinRange] = useState<{ start: number; end: number }>({ start: 0, end: 140 });
  const scrollRafRef = useRef<number>(0);

  const syncWindow = useCallback((): void => {
    if (!virtualized) return;
    const el = bodyRef.current;
    if (!el) return;
    const vh = el.clientHeight || 720;
    const top = Math.max(0, el.scrollTop - 48);
    const first = Math.max(0, Math.floor(top / EST_LINE_H) - VIRTUAL_OVERSCAN);
    const visibleCount = Math.ceil(vh / EST_LINE_H) + VIRTUAL_OVERSCAN * 2;
    const last = Math.min(lines.length, first + Math.max(100, visibleCount));
    setWinRange((prev) => (prev.start === first && prev.end === last ? prev : { start: first, end: last }));
  }, [virtualized, lines.length]);

  useEffect(() => {
    if (!virtualized) return undefined;
    if (target?.lineStart) {
      const idx = Math.max(0, Math.min(lines.length - 1, target.lineStart - 1));
      const start = Math.max(0, idx - VIRTUAL_OVERSCAN);
      const end = Math.min(lines.length, start + 120);
      setWinRange({ start, end });
    } else {
      setWinRange({ start: 0, end: Math.min(lines.length, 140) });
    }
    return () => {
      if (scrollRafRef.current) {
        window.cancelAnimationFrame(scrollRafRef.current);
        scrollRafRef.current = 0;
      }
    };
  }, [virtualized, lines.length, target?.path, target?.lineStart]);

  const onBodyScroll = useCallback((): void => {
    if (!virtualized) return;
    if (scrollRafRef.current) return;
    scrollRafRef.current = window.requestAnimationFrame(() => {
      scrollRafRef.current = 0;
      syncWindow();
    });
  }, [virtualized, syncWindow]);

  // 定位并高亮目标行号（大文件先滚到估算位置触发视口切片挂载，再精确定位）
  useEffect(() => {
    if (!target?.lineStart || !showingCode) return;
    const lineNum: number = target.lineStart;
    const bodyEl = bodyRef.current;
    if (virtualized && bodyEl) {
      const approxTop = Math.max(0, (lineNum - 1) * EST_LINE_H - (bodyEl.clientHeight || 600) / 2);
      bodyEl.scrollTop = approxTop;
    }
    window.requestAnimationFrame(() => {
      const el = bodyRef.current?.querySelector(`[data-fline="${lineNum}"]`);
      if (el instanceof HTMLElement) el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
  }, [target, data, showingCode, virtualized]);

  const sliceStart: number = virtualized ? Math.min(winRange.start, lines.length) : 0;
  const sliceEnd: number = virtualized ? Math.min(winRange.end, lines.length) : lines.length;
  const codeText: string = useMemo(() => {
    if (!showingCode || !lines.length) return '';
    return virtualized ? lines.slice(sliceStart, sliceEnd).join('\n') : (data?.content ?? '');
  }, [showingCode, virtualized, lines, sliceStart, sliceEnd, data?.content]);
  const codeLang: string = showingCode && data ? data.ext.replace(/^\./u, '').toLowerCase() : '';
  const hlHtml: string | null = useHighlight(codeText, codeLang);
  const hlLines: string[] | null = useMemo(() => (hlHtml === null ? null : splitHighlightedLines(hlHtml)), [hlHtml]);
  const sandboxedHtml: string = useMemo(
    () => (isHtml && !sourceMode && data?.content !== undefined ? buildSandboxedHtml(data.content) : ''),
    [isHtml, sourceMode, data?.content],
  );

  if (!target) return null;

  const displayName: string = data?.name || target.label || target.path.split('/').pop() || target.path;
  const fullPath: string = data?.path || target.path;
  const lineBadge: string = target.lineStart
    ? target.lineEnd && target.lineEnd > target.lineStart
      ? `L${target.lineStart}–L${target.lineEnd}`
      : `L${target.lineStart}`
    : '';

  const onCopyPath = (): void => {
    navigator.clipboard?.writeText(fullPath).then(() => {
      setCopiedPath(true);
      toast.message('已复制文件路径');
      window.setTimeout(() => setCopiedPath(false), 1600);
    }).catch(() => toast.error('复制失败'));
  };

  const onCopyBody = (): void => {
    if (!data?.content) return;
    navigator.clipboard?.writeText(data.content).then(() => {
      setCopiedBody(true);
      toast.message('已复制文件内容');
      window.setTimeout(() => setCopiedBody(false), 1600);
    }).catch(() => toast.error('复制失败'));
  };

  const openWord: string = desktop ? '在本机打开' : '在电脑上打开';
  const onOpenLocal = async (reveal = false): Promise<void> => {
    if (opening) return;
    setOpening(true);
    try {
      const st = await runBridgeOp('file_open', { path: fullPath, reveal });
      if (st.state === 'failed') toast.error(st.message || (desktop ? '本机打开失败' : '没能在电脑上打开'));
      else toast.message(st.message || `已${openWord} ${displayName}`);
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : errorText(e));
    } finally {
      setOpening(false);
    }
  };

  const visibleLines: string[] = virtualized ? lines.slice(sliceStart, sliceEnd) : lines;
  const topSpacerPx: number = virtualized ? sliceStart * EST_LINE_H : 0;
  const bottomSpacerPx: number = virtualized ? Math.max(0, (lines.length - sliceEnd) * EST_LINE_H) : 0;

  return (
    <div className="fp-backdrop" role="dialog" aria-modal="true" aria-label={`预览 ${displayName}`} onClick={closeFilePreview}>
      <div className={`fp-drawer${wide ? ' wide' : ''}`} onClick={(e: React.MouseEvent) => e.stopPropagation()}>
        <div className="fp-head">
          <div className="fp-titlebox">
            <div className="fp-titleline">
              {data?.kind === 'dir' ? <FolderOpen className="fp-ic" /> : <FileText className="fp-ic" />}
              <MarqueeTitle text={displayName} className="fp-name" />
              {lineBadge ? <span className="fp-ltag">{lineBadge}</span> : null}
              {data?.source_node ? <span className="fp-src-tag">远端 · {data.source_node}</span> : null}
              {data && data.kind !== 'dir' ? <span className="fp-meta">{fmtBytes(data.size)}</span> : null}
            </div>
            <MarqueeTitle text={fullPath} className="fp-path" />
          </div>
          <div className="fp-acts">
            {canToggleSource ? (
              <button
                type="button"
                className={`btn sm${sourceMode ? ' on' : ''}`}
                onClick={() => setSourceMode(!sourceMode)}
                title={sourceMode ? (isHtml ? '切换为隔离沙箱渲染视图' : '切换为 Markdown 渲染视图') : '查看带行号的源码'}
              >
                {sourceMode ? <Eye /> : <Code2 />}
                <span>{sourceMode ? '渲染' : '源码'}</span>
              </button>
            ) : null}
            {desktop && (isHtml || data?.kind === 'image') ? (
              <button
                type="button"
                className="fp-ib"
                onClick={() => setWide(!wide)}
                title={wide ? '恢复常规宽度' : '展开更宽预览'}
                aria-label={wide ? '恢复常规宽度' : '展开更宽预览'}
              >
                {wide ? <Minimize2 /> : <Maximize2 />}
              </button>
            ) : null}
            <button type="button" className="btn sm" onClick={() => void onOpenLocal(false)} disabled={opening} title={desktop ? '在 Mac 上用默认应用打开' : '在电脑上用默认应用打开，不是在这部手机上'}>
              <ExternalLink />
              <span>{openWord}</span>
            </button>
            <button type="button" className="btn sm" onClick={onCopyPath} title="复制绝对路径">
              {copiedPath ? <Check /> : <Copy />}
              <span>{copiedPath ? '已复制' : '复制路径'}</span>
            </button>
            <button type="button" className="fp-ib" onClick={() => void load(target, true)} disabled={loading} title="重新读取最新内容" aria-label="刷新">
              <RefreshCw className={loading ? 'spin' : undefined} />
            </button>
            <button type="button" className="fp-ib" onClick={closeFilePreview} title="关闭 (Esc)" aria-label="关闭">
              <X />
            </button>
          </div>
        </div>

        <div className={`fp-body${isHtml && !sourceMode ? ' fp-body-html' : ''}`} ref={bodyRef} onScroll={onBodyScroll}>
          {loading ? (
            <div className="fp-state">
              <RefreshCw className="spin" />
              <span>正在读取文件…</span>
            </div>
          ) : err ? (
            <div className="fp-state fp-err">
              <p>{err}</p>
              <div className="fp-state-acts">
                <button type="button" className="btn sm" onClick={() => void onOpenLocal(false)} disabled={opening}>
                  <ExternalLink /> 尝试{openWord}
                </button>
                <button type="button" className="btn sm" onClick={onCopyPath}>
                  <Copy /> 复制路径
                </button>
              </div>
            </div>
          ) : data?.kind === 'image' && data.data_url ? (
            <div className="fp-imgwrap">
              {data.compressed ? (
                <div className="fp-img-note">
                  原图 {fmtBytes(data.original_size ?? data.size)}
                  {data.width && data.height ? ` · 自适应压缩预览（${data.width}×${data.height} WebP）` : ' · 已自适应压缩预览'}
                  ，点击「{openWord}」查看无损原图
                </div>
              ) : null}
              <img src={data.data_url} alt={displayName} />
            </div>
          ) : data?.kind === 'dir' ? (
            <div className="fp-dir">
              <div className="fp-dir-h">共 {data.entries?.length ?? 0} 项（点击可继续预览）</div>
              <ul className="fp-dir-list">
                {(data.entries ?? []).map((entry) => {
                  const childPath = `${fullPath.replace(/\/+$/u, '')}/${entry.name}`;
                  return (
                    <li key={entry.name}>
                      <button
                        type="button"
                        className="fp-dir-row"
                        onClick={() => openFilePreview({ path: childPath, label: entry.name })}
                      >
                        {entry.is_dir ? <Folder /> : <FileText />}
                        <span className="fp-dir-nm">{entry.name}</span>
                        {!entry.is_dir ? <span className="fp-dir-sz">{fmtBytes(entry.size)}</span> : null}
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : data?.kind === 'binary' ? (
            <div className="fp-state">
              <FileText style={{ width: 28, height: 28, opacity: 0.6 }} />
              <p>该文件为二进制格式（{data.ext || '未知'} · {fmtBytes(data.size)}），不支持网页文本预览</p>
              <div className="fp-state-acts">
                <button type="button" className="btn sm pri" onClick={() => void onOpenLocal(false)} disabled={opening}>
                  <ExternalLink /> {openWord}
                </button>
                <button type="button" className="btn sm" onClick={() => void onOpenLocal(true)} disabled={opening}>
                  <FolderOpen /> 在访达显示
                </button>
              </div>
            </div>
          ) : isHtml && !sourceMode ? (
            <div className="fp-html-wrap">
              <div className="fp-html-bar">
                <span className="fp-html-hint">
                  <ShieldCheck />
                  <span>隔离沙箱渲染（已禁止同源凭据与外网访问）· 如需外链资源或全屏请点「{openWord}」</span>
                </span>
              </div>
              <iframe
                className="fp-html-frame"
                title={`HTML 预览：${displayName}`}
                sandbox={HTML_SANDBOX_ATTR}
                referrerPolicy="no-referrer"
                srcDoc={sandboxedHtml}
              />
            </div>
          ) : data?.kind === 'text' || data?.kind === 'html' ? (
            <>
              {data.render_blocked_reason ? (
                <div className="fp-trunc">{data.render_blocked_reason}</div>
              ) : data.truncated ? (
                <div className="fp-trunc">
                  文件较大（{fmtBytes(data.size)}），仅预览前 200 KB（约 {data.total_lines} 行）。可点击右上角「{openWord}」查看完整内容。
                </div>
              ) : null}
              {isMd && !sourceMode ? (
                <div className="fp-md">
                  <Md body={data.content ?? ''} />
                </div>
              ) : (
                <div className="fp-codewrap">
                  <div className="fp-codebar">
                    <span className="t3">{data.total_lines ?? lines.length} 行</span>
                    <button type="button" className="md-pre-copy" onClick={onCopyBody}>
                      {copiedBody ? <Check /> : <Copy />}
                      <span>{copiedBody ? '已复制内容' : '复制内容'}</span>
                    </button>
                  </div>
                  <div className="fp-lines" role="region" aria-label="文件内容">
                    {topSpacerPx > 0 ? <div aria-hidden="true" style={{ height: topSpacerPx }} /> : null}
                    {visibleLines.map((line: string, offset: number) => {
                      const idx: number = sliceStart + offset;
                      const n: number = idx + 1;
                      const hl: boolean = !!target.lineStart && n >= target.lineStart && n <= (target.lineEnd ?? target.lineStart);
                      return (
                        <div key={n} data-fline={n} className={`fp-line${hl ? ' hl' : ''}`}>
                          <span className="fp-ln">{n}</span>
                          {hlLines && hlLines[offset] !== undefined ? (
                            <span className="fp-tx hljs" dangerouslySetInnerHTML={{ __html: hlLines[offset] || ' ' }} />
                          ) : (
                            <span className="fp-tx">{line || ' '}</span>
                          )}
                        </div>
                      );
                    })}
                    {bottomSpacerPx > 0 ? <div aria-hidden="true" style={{ height: bottomSpacerPx }} /> : null}
                  </div>
                </div>
              )}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
};
