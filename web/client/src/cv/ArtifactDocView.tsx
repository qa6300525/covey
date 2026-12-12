/**
 * 产物页内预览主容器（供 DocTabPage /docs/artifact/:topicKey/:jobId/:artifactKey 承载）：
 * - 统一管理按需拉取（canDo(ops, 'artifact_fetch')）、16 份模块级 LRU 缓存与 180ms 延迟骨架屏；
 * - 区分设置接口失败与旧 Bridge 不支持，离页立即中止轮询，强刷清切片，已有缓存刷新失败弹轻提示；
 * - 舞台外包局部 ErrorBoundary（resetKeys={[docKey, result]}），异常时仅降级当前签并提供「按纯文本查看」；
 * - 顶栏与渲染器间只计算一次 Markdown 目录/Log/JSON 解析结果并稳定化回调，防止快照轮询触发整表重建。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ErrorBoundary } from 'react-error-boundary';
import { Link, useNavigate } from 'react-router-dom';
import {
  ArrowLeft,
  Check,
  Columns2,
  Copy,
  ExternalLink,
  Filter,
  ListTree,
  RefreshCw,
  WrapText,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import type {
  ArtifactFetchFile,
  ArtifactFetchResult,
  ArtifactFetchText,
  ArtifactItem,
  SnapshotTopic,
  TurnView,
} from '@shared/api.interface';
import { copyText } from '@client/src/lib/clipboard';
import { useSettings, useSnapshot, useTurns, useWebOps } from '@client/src/hooks/use-workbench';
import { fileSize } from './artifactList';
import {
  classifyArtifactRenderer,
  extractArtifactMarkdownHeadings,
  parseLogLines,
  shouldDefaultMarkdownToRaw,
  tryParseJsonDocument,
  type ArtifactErrorKind,
  type ArtifactRendererKind,
  type ArtifactTocResult,
  type JsonParseOutcome,
  type ParsedLogLines,
} from './artifactModel';
import { ArtifactFileIcon } from './ArtifactIcon';
import {
  ArtifactBinaryView,
  ArtifactDiffView,
  ArtifactFallbackView,
  ArtifactImageView,
  ArtifactJsonView,
  ArtifactLogView,
  ArtifactMarkdownView,
  ArtifactSourceView,
  ArtifactTruncationBar,
  PlainNumberedLines,
} from './ArtifactRenderers';
import {
  fetchArtifact,
  openArtifactBesideTopic,
  openArtifactInSplit,
  openArtifactPreview,
  saveUploadedArtifact,
  setArtifactDownloading,
  useArtifactRuntime,
} from './artifactStore';
import {
  registerArtifactMeta,
  setCachedArtifactScroll,
  useArtifactMeta,
  useCachedArtifactDoc,
} from './docCache';
import { artifactDocKey, artifactRefKey, parseArtifactRef } from './docRoute';
import { shortWhen } from './format';
import { topicAllows } from './groups';
import { Head } from './Shell';
import { useSplitViewport } from './splitLayout';
import { canDo } from './webOps';
import { setWorkTabTitle, useWorkTabs } from './splitLayout';
import type { WorkTab } from './workTabs';
import './artifacts.css';

const SKELETON_DELAY_MS = 180;
const EMPTY_TOC: ArtifactTocResult = { headings: [], total: 0, truncated: false };
const EMPTY_LOG: ParsedLogLines = { lines: [], errorCount: 0, warnCount: 0, droppedLeadingPartial: false };

export interface ArtifactDocViewProps {
  topicKey: string;
  jobId: string;
  artifactKey: string;
  inSplit: boolean;
  desktop: boolean;
}

export const ArtifactDocView: React.FC<ArtifactDocViewProps> = ({
  topicKey,
  jobId,
  artifactKey,
  inSplit,
  desktop,
}) => {
  const qc = useQueryClient();
  const topNav = useNavigate();
  const { viewportWidth } = useSplitViewport();
  const { data: snap } = useSnapshot();
  const { data: turnsData } = useTurns(topicKey);
  const settingsQuery = useSettings();
  const ops: readonly string[] | undefined = useWebOps();
  const workTabs = useWorkTabs();

  const docKey: string = artifactDocKey(topicKey, jobId, artifactKey);
  const cached = useCachedArtifactDoc(topicKey, jobId, artifactKey);
  const meta = useArtifactMeta(docKey);
  const runtime = useArtifactRuntime(topicKey, jobId, artifactKey);

  const persistedTitle: string | undefined = useMemo(
    () => workTabs.find((tb: WorkTab) => tb.type === 'doc' && tb.key === docKey)?.title,
    [workTabs, docKey],
  );

  const topic: SnapshotTopic | undefined = useMemo(
    () => snap?.topics.find((t: SnapshotTopic) => t.key === topicKey),
    [snap?.topics, topicKey],
  );
  const topicReadOnly: boolean = Boolean(topic && !topicAllows(topic, 'say'));
  const backPath = `/topics/${encodeURIComponent(topicKey)}`;

  // 从本话题轮次里反查同轮产物列表（供同轮快切条与云空间原链兜底）
  const turn: TurnView | undefined = useMemo(() => {
    const list: TurnView[] = turnsData?.turns ?? [];
    return list.find((t: TurnView) => t.job_id !== null && String(t.job_id) === jobId && (t.artifacts?.length ?? 0) > 0);
  }, [turnsData?.turns, jobId]);

  const siblings: ArtifactItem[] = useMemo(
    () => (turn?.artifacts ?? []).filter((a: ArtifactItem) => Boolean(a?.name)),
    [turn?.artifacts],
  );

  const parsedRef = useMemo(() => parseArtifactRef(artifactKey), [artifactKey]);
  const currentItem: ArtifactItem | undefined = useMemo(() => {
    if (!siblings.length) return undefined;
    return siblings.find((a: ArtifactItem) => {
      if (artifactRefKey(a) === artifactKey) return true;
      if (parsedRef?.by === 'key' && a.key === parsedRef.key) return true;
      if (parsedRef?.by === 'name' && a.name === parsedRef.name) return true;
      return false;
    });
  }, [siblings, artifactKey, parsedRef]);

  const feishuLink: string | undefined = currentItem?.link || cached?.link || meta?.link;
  const feishuLinkRef = useRef<string | undefined>(feishuLink);
  feishuLinkRef.current = feishuLink;
  const displayName: string =
    cached?.result?.name
    || cached?.name
    || currentItem?.name
    || meta?.name
    || persistedTitle
    || (parsedRef?.by === 'name' ? parsedRef.name : `产物 ${artifactKey.slice(0, 8)}`);
  const displayExt: string = cached?.result?.ext || cached?.ext || '';
  const displaySize: number | undefined = cached?.result?.size ?? cached?.knownSize ?? currentItem?.size ?? meta?.size;

  // 冷刷新直达路由时，轮次到位即补登文件名与飞书链接，并固化持久化工作签标题
  useEffect(() => {
    if (!currentItem) return;
    registerArtifactMeta(topicKey, jobId, artifactKey, {
      name: currentItem.name,
      link: currentItem.link,
      size: currentItem.size,
    });
    setWorkTabTitle({ type: 'doc', key: docKey }, currentItem.name);
  }, [topicKey, jobId, artifactKey, docKey, currentItem]);

  const supportsFetch: boolean = canDo(ops, 'artifact_fetch');
  const settingsFailed: boolean = settingsQuery.isError && ops === undefined;
  const opsSettled: boolean = ops !== undefined || (!settingsQuery.isLoading && settingsQuery.fetchStatus === 'idle');
  const unsupportedBridge: boolean = opsSettled && !settingsFailed && !supportsFetch;

  // 触发按需拉取（命中 16 份 LRU 缓存零网络请求；离页或切产物时经 gone 立即停轮询，不因 feishuLink 异步补全而误中止）
  useEffect(() => {
    if (!supportsFetch || !topicKey || !jobId || !artifactKey) return undefined;
    let active = true;
    void fetchArtifact({
      topicKey,
      jobId,
      artifactKey,
      mode: 'preview',
      qc,
      link: feishuLinkRef.current,
      gone: () => !active,
    });
    return () => {
      active = false;
    };
  }, [supportsFetch, topicKey, jobId, artifactKey, qc]);

  // 加载骨架屏延迟 180ms，避免缓存命中或毫秒级响应闪烁
  const [showSkeleton, setShowSkeleton] = useState<boolean>(false);
  const waitingFirstLoad: boolean = !cached?.result && !runtime.errorKind && !unsupportedBridge && !settingsFailed && (runtime.loading || !opsSettled);
  useEffect(() => {
    if (!waitingFirstLoad) {
      setShowSkeleton(false);
      return undefined;
    }
    const timer: number = window.setTimeout(() => setShowSkeleton(true), SKELETON_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [waitingFirstLoad]);

  // 视图局部交互态（随切换产物重置，不影响缓存）
  const [tocOpen, setTocOpen] = useState<boolean>(() => desktop && !inSplit);
  const [mdForceRich, setMdForceRich] = useState<boolean>(false);
  const [diffMode, setDiffMode] = useState<'diff' | 'raw'>('diff');
  const [diffTreeOpen, setDiffTreeOpen] = useState<boolean>(() => desktop && !inSplit);
  const [logErrorOnly, setLogErrorOnly] = useState<boolean>(false);
  const [jsonMode, setJsonMode] = useState<'tree' | 'raw'>('tree');
  const [jsonExpandGen, setJsonExpandGen] = useState<{ mode: 'default' | 'all' | 'none'; seq: number }>({ mode: 'default', seq: 0 });
  const [wrap, setWrap] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);
  const [forcePlainText, setForcePlainText] = useState<boolean>(false);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const result: ArtifactFetchResult | undefined = cached?.result;
  const hasCachedResultRef = useRef<boolean>(false);
  hasCachedResultRef.current = Boolean(result);

  useEffect(() => {
    setDiffMode('diff');
    setMdForceRich(false);
    setLogErrorOnly(false);
    setJsonMode('tree');
    setJsonExpandGen({ mode: 'default', seq: 0 });
    setWrap(false);
    setCopied(false);
    setForcePlainText(false);
    setTocOpen(desktop && !inSplit);
    setDiffTreeOpen(desktop && !inSplit);
  }, [topicKey, jobId, artifactKey, desktop, inSplit]);

  // 刷新或切换切片后若拿到新结果，解除错误边界后的纯文本降级锁
  useEffect(() => {
    setForcePlainText(false);
  }, [result]);

  // 从 LRU 缓存恢复滚动位置
  useEffect(() => {
    const el: HTMLDivElement | null = scrollRef.current;
    if (!el || !result) return;
    if (typeof cached?.scrollTop === 'number' && cached.scrollTop > 0) {
      el.scrollTop = cached.scrollTop;
    }
  }, [topicKey, jobId, artifactKey, result?.kind]);

  const handleScrollPos = useCallback((top: number): void => {
    setCachedArtifactScroll(topicKey, jobId, artifactKey, top);
  }, [topicKey, jobId, artifactKey]);

  const rendererKind: ArtifactRendererKind | null = useMemo(() => {
    if (!result || result.kind !== 'text') return null;
    return classifyArtifactRenderer(result.name || displayName, result.ext || displayExt);
  }, [result, displayName, displayExt]);

  const largeMarkdown: boolean = useMemo(() => {
    if (rendererKind !== 'markdown' || result?.kind !== 'text') return false;
    return shouldDefaultMarkdownToRaw(result.text);
  }, [rendererKind, result]);

  const mdShowingRaw: boolean = largeMarkdown && !mdForceRich;

  // 目录大纲只在父组件线性解析一次后下传，避免重复解析与超大文档源码态无谓计算
  const mdToc: ArtifactTocResult = useMemo(() => {
    if (rendererKind !== 'markdown' || mdShowingRaw || result?.kind !== 'text') return EMPTY_TOC;
    return extractArtifactMarkdownHeadings(result.text);
  }, [rendererKind, mdShowingRaw, result]);

  // 日志只在父组件解析一次后下传，避免 7.5 万行日志父子重复切分
  const parsedLog: ParsedLogLines = useMemo(() => {
    if (rendererKind !== 'log' || result?.kind !== 'text') return EMPTY_LOG;
    return parseLogLines(result.text, { truncated: result.truncated, slice: result.slice });
  }, [rendererKind, result]);

  // JSON 只在父组件解析一次后下传
  const parsedJson: JsonParseOutcome | null = useMemo(() => {
    if (rendererKind !== 'json' || result?.kind !== 'text') return null;
    return tryParseJsonDocument(result.text, result.truncated, result.ext);
  }, [rendererKind, result]);

  const jsonTreeReady: boolean = Boolean(parsedJson?.ok);

  const handleCloseToc = useCallback((): void => setTocOpen(false), []);
  const handleShowAllLog = useCallback((): void => setLogErrorOnly(false), []);
  const handleSetMdRaw = useCallback((raw: boolean): void => setMdForceRich(!raw), []);

  const handleRetrySettings = useCallback((): void => {
    void settingsQuery.refetch();
  }, [settingsQuery]);

  const handleRefresh = useCallback((): void => {
    if (!supportsFetch) return;
    const hadResult: boolean = hasCachedResultRef.current;
    void fetchArtifact({ topicKey, jobId, artifactKey, mode: 'preview', qc, force: true, link: feishuLink }).then((out) => {
      if (!out.ok && !out.aborted && hadResult) {
        toast.error(out.message || '刷新失败，当前仍显示上次缓存内容');
      }
    });
  }, [supportsFetch, topicKey, jobId, artifactKey, qc, feishuLink]);

  const handleSelectSlice = useCallback((slice: 'head' | 'tail'): void => {
    if (!supportsFetch) return;
    void fetchArtifact({ topicKey, jobId, artifactKey, mode: slice, qc, link: feishuLink }).then((out) => {
      if (!out.ok && !out.aborted && out.message) toast.error(out.message);
    });
  }, [supportsFetch, topicKey, jobId, artifactKey, qc, feishuLink]);

  const handleDownloadFull = useCallback(async (): Promise<void> => {
    if (result?.kind === 'file') {
      setArtifactDownloading(topicKey, jobId, artifactKey, true);
      try {
        const saved = await saveUploadedArtifact(result);
        if (!saved.ok && saved.message) toast.error(saved.message);
      } finally {
        setArtifactDownloading(topicKey, jobId, artifactKey, false);
      }
      return;
    }
    if (!supportsFetch) return;
    const out = await fetchArtifact({ topicKey, jobId, artifactKey, mode: 'download', qc, link: feishuLink });
    if (!out.ok || !out.result) {
      if (!out.aborted) {
        toast.error(out.message || '未能准备完整下载，请去飞书云空间打开');
      }
      return;
    }
    if (out.result.kind === 'file') {
      setArtifactDownloading(topicKey, jobId, artifactKey, true);
      try {
        const saved = await saveUploadedArtifact(out.result as ArtifactFetchFile);
        if (!saved.ok && saved.message) toast.error(saved.message);
      } finally {
        setArtifactDownloading(topicKey, jobId, artifactKey, false);
      }
      return;
    }
    if (out.result.kind === 'fallback') {
      toast.error(out.result.message || '该文件不支持直接下载，请去飞书云空间打开');
    }
  }, [result, supportsFetch, topicKey, jobId, artifactKey, qc, feishuLink]);

  const handleDownloadFullClick = useCallback((): void => {
    void handleDownloadFull();
  }, [handleDownloadFull]);

  const handleCopyAll = useCallback((): void => {
    if (result?.kind !== 'text') return;
    void copyText(result.text, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('没复制上，请手动复制');
        return;
      }
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    });
  }, [result]);

  const handleSiblingClick = useCallback((e: React.MouseEvent<HTMLButtonElement>, item: ArtifactItem): void => {
    if (desktop && e.altKey && !e.ctrlKey && !e.shiftKey) {
      e.preventDefault();
      openArtifactInSplit({ topicKey, jobId, item, desktop, viewportWidth, navigate: topNav });
      return;
    }
    openArtifactPreview({ topicKey, jobId, item, desktop, viewportWidth, navigate: topNav });
  }, [desktop, topicKey, jobId, viewportWidth, topNav]);

  const showWrapControl: boolean = Boolean(
    result?.kind === 'text'
    && (
      forcePlainText
      || mdShowingRaw
      || rendererKind === 'log'
      || rendererKind === 'code'
      || rendererKind === 'text'
      || rendererKind === 'svg-source'
      || (rendererKind === 'json' && (jsonMode === 'raw' || !jsonTreeReady))
    ),
  );

  const busyFetching: boolean = runtime.loading || runtime.sliceLoading;
  const refreshTitle: string = cached?.fetchedAt
    ? `重新拉取最新内容（上次取于 ${shortWhen(cached.fetchedAt / 1000)}，15 秒内重复刷新会复用服务端结果）`
    : '重新拉取最新内容（15 秒内重复刷新会复用服务端结果）';

  let bodyNode: React.ReactNode = null;
  if (settingsFailed && !result) {
    bodyNode = (
      <ArtifactFallbackView
        kind="failed"
        message="暂时无法读取开发机能力配置，请检查连接后重试。"
        name={displayName}
        size={displaySize}
        link={feishuLink}
        loading={settingsQuery.isFetching}
        onRetry={handleRetrySettings}
      />
    );
  } else if (unsupportedBridge) {
    bodyNode = (
      <ArtifactFallbackView
        kind="unsupported"
        name={displayName}
        size={displaySize}
        link={feishuLink}
      />
    );
  } else if (runtime.errorKind && !result) {
    bodyNode = (
      <ArtifactFallbackView
        kind={runtime.errorKind}
        message={runtime.errorMessage}
        name={displayName}
        size={displaySize}
        link={feishuLink}
        loading={busyFetching}
        onRetry={handleRefresh}
      />
    );
  } else if (!result) {
    bodyNode = showSkeleton ? (
      <div className="ad-skeleton" data-testid="artifact-loading" aria-busy="true" aria-label="正在加载产物">
        <div className="ad-sk-line ad-sk-w40" />
        <div className="ad-sk-line ad-sk-w85" />
        <div className="ad-sk-line ad-sk-w70" />
        <div className="ad-sk-line ad-sk-w92" />
        <div className="ad-sk-line ad-sk-w60" />
      </div>
    ) : null;
  } else if (result.kind === 'fallback') {
    bodyNode = (
      <ArtifactFallbackView
        kind={result.reason as ArtifactErrorKind}
        message={result.message}
        name={result.name || displayName}
        size={result.size ?? displaySize}
        link={feishuLink}
        loading={busyFetching}
        onRetry={handleRefresh}
      />
    );
  } else if (result.kind === 'image') {
    bodyNode = <ArtifactImageView image={result} link={feishuLink} />;
  } else if (result.kind === 'file') {
    bodyNode = (
      <ArtifactBinaryView
        file={result}
        link={feishuLink}
        downloading={runtime.downloading}
        onDownload={handleDownloadFullClick}
      />
    );
  } else {
    const textRes: ArtifactFetchText = result;
    bodyNode = (
      <div className="ad-text-stage">
        <ArtifactTruncationBar
          result={textRes}
          sliceLoading={busyFetching}
          downloading={runtime.downloading}
          onSelectSlice={handleSelectSlice}
          onDownloadFull={handleDownloadFullClick}
        />
        {forcePlainText ? (
          <div className="ad-md-raw-wrap" data-testid="artifact-renderer-plaintext-fallback">
            <div className="ad-sub-note is-action">
              <span>当前已切换为纯文本安全视图展示原文。</span>
              <button type="button" className="btn sm" onClick={() => setForcePlainText(false)}>
                恢复默认视图
              </button>
            </div>
            <div
              ref={scrollRef}
              className="ad-code-scroll"
              onScroll={(e: React.UIEvent<HTMLDivElement>) => handleScrollPos(e.currentTarget.scrollTop)}
            >
              <PlainNumberedLines text={textRes.text} wrap={wrap} scrollRef={scrollRef} />
            </div>
          </div>
        ) : rendererKind === 'markdown' ? (
          <ArtifactMarkdownView
            text={textRes.text}
            name={displayName}
            link={feishuLink}
            topicKey={topicKey}
            topicReadOnly={topicReadOnly}
            toc={mdToc}
            tocOpen={tocOpen}
            onCloseToc={handleCloseToc}
            largeMarkdown={largeMarkdown}
            renderAsRaw={mdShowingRaw}
            wrap={wrap}
            onSetRenderAsRaw={handleSetMdRaw}
            scrollRef={scrollRef}
            onScrollPosition={handleScrollPos}
          />
        ) : rendererKind === 'diff' ? (
          <ArtifactDiffView
            text={textRes.text}
            mode={diffMode}
            treeOpen={diffTreeOpen}
            scrollRef={scrollRef}
            onScrollPosition={handleScrollPos}
          />
        ) : rendererKind === 'log' ? (
          <ArtifactLogView
            parsed={parsedLog}
            truncated={textRes.truncated}
            slice={textRes.slice}
            errorOnly={logErrorOnly}
            wrap={wrap}
            onShowAll={handleShowAllLog}
            scrollRef={scrollRef}
            onScrollPosition={handleScrollPos}
          />
        ) : rendererKind === 'json' && parsedJson ? (
          <ArtifactJsonView
            text={textRes.text}
            parsed={parsedJson}
            mode={jsonMode}
            wrap={wrap}
            expandGen={jsonExpandGen}
            scrollRef={scrollRef}
            onScrollPosition={handleScrollPos}
          />
        ) : (
          <ArtifactSourceView
            text={textRes.text}
            name={displayName}
            ext={textRes.ext || displayExt}
            isSvg={rendererKind === 'svg-source'}
            wrap={wrap}
            scrollRef={scrollRef}
            onScrollPosition={handleScrollPos}
          />
        )}
      </div>
    );
  }

  return (
    <div
      className={`doc-tab-page ad-page${inSplit ? ' is-split' : ''}`}
      data-testid="artifact-doc-page"
      data-artifact-kind={result?.kind ?? (runtime.errorKind || settingsFailed ? 'error' : 'loading')}
    >
      {!inSplit && !desktop ? (
        <Head
          title={displayName}
          back={backPath}
          right={feishuLink ? (
            <a className="btn sm" href={feishuLink} target="_blank" rel="noreferrer">
              <ExternalLink strokeWidth={1.6} aria-hidden="true" />
              <span>云空间</span>
            </a>
          ) : undefined}
        />
      ) : null}

      <div className="ad-head">
        <div className="ad-head-l">
          {desktop || inSplit ? (
            <>
              <ArtifactFileIcon name={displayName} ext={displayExt} className="ad-head-ic" />
              <span className="ad-head-name" title={displayName}>{displayName}</span>
            </>
          ) : null}
          {displaySize !== undefined ? (
            <span className="ad-head-sz short">{fileSize(displaySize)}</span>
          ) : null}
          {rendererKind === 'svg-source' ? (
            <span className="ad-meta-lbl short" data-testid="artifact-svg-pill">SVG 源码</span>
          ) : null}
          {!forcePlainText && rendererKind === 'markdown' && !mdShowingRaw && mdToc.headings.length > 0 ? (
            <button
              type="button"
              className={`ad-act-btn short${tocOpen ? ' is-on' : ''}`}
              aria-pressed={tocOpen}
              data-testid="artifact-toc-toggle"
              onClick={() => setTocOpen((v: boolean) => !v)}
            >
              <ListTree strokeWidth={1.6} aria-hidden="true" />
              <span>目录</span>
            </button>
          ) : null}
          {!forcePlainText && rendererKind === 'diff' && diffMode === 'diff' ? (
            <button
              type="button"
              className={`ad-act-btn short${diffTreeOpen ? ' is-on' : ''}`}
              aria-pressed={diffTreeOpen}
              data-testid="artifact-diff-tree-toggle"
              onClick={() => setDiffTreeOpen((v: boolean) => !v)}
            >
              <ListTree strokeWidth={1.6} aria-hidden="true" />
              <span>文件树</span>
            </button>
          ) : null}
        </div>

        <div className="ad-head-r">
          {!forcePlainText && rendererKind === 'diff' ? (
            <div className="ad-seg" role="tablist" aria-label="Diff 展示方式" data-testid="diff-mode-switch">
              <button
                type="button"
                role="tab"
                aria-selected={diffMode === 'diff'}
                className={`ad-seg-btn short${diffMode === 'diff' ? ' is-on' : ''}`}
                onClick={() => setDiffMode('diff')}
              >
                逐行 Diff
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={diffMode === 'raw'}
                className={`ad-seg-btn short${diffMode === 'raw' ? ' is-on' : ''}`}
                onClick={() => setDiffMode('raw')}
              >
                纯文本
              </button>
            </div>
          ) : null}

          {!forcePlainText && rendererKind === 'log' ? (
            <button
              type="button"
              className={`ad-act-btn short${logErrorOnly ? ' is-on' : ''}`}
              aria-pressed={logErrorOnly}
              data-testid="log-error-only"
              onClick={() => setLogErrorOnly((v: boolean) => !v)}
            >
              <Filter strokeWidth={1.6} aria-hidden="true" />
              <span>只看 ERROR{parsedLog.errorCount > 0 ? ` (${parsedLog.errorCount})` : ''}</span>
            </button>
          ) : null}

          {!forcePlainText && rendererKind === 'json' && jsonTreeReady ? (
            <>
              <div className="ad-seg" role="tablist" aria-label="JSON 展示方式" data-testid="json-view-switch">
                <button
                  type="button"
                  role="tab"
                  aria-selected={jsonMode === 'tree'}
                  className={`ad-seg-btn short${jsonMode === 'tree' ? ' is-on' : ''}`}
                  onClick={() => setJsonMode('tree')}
                >
                  结构树
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={jsonMode === 'raw'}
                  className={`ad-seg-btn short${jsonMode === 'raw' ? ' is-on' : ''}`}
                  onClick={() => setJsonMode('raw')}
                >
                  源码
                </button>
              </div>
              {jsonMode === 'tree' ? (
                <button
                  type="button"
                  className="ad-act-btn short"
                  onClick={() => setJsonExpandGen((g) => ({ mode: g.mode === 'all' ? 'none' : 'all', seq: g.seq + 1 }))}
                >
                  <span>{jsonExpandGen.mode === 'all' ? '全部折叠' : '全部展开'}</span>
                </button>
              ) : null}
            </>
          ) : null}

          {showWrapControl ? (
            <button
              type="button"
              className={`ad-act-btn short${wrap ? ' is-on' : ''}`}
              aria-pressed={wrap}
              title={wrap ? '切换为横向滚动' : '切换为自动换行'}
              onClick={() => setWrap((v: boolean) => !v)}
            >
              <WrapText strokeWidth={1.6} aria-hidden="true" />
              <span>{wrap ? '横滑' : '换行'}</span>
            </button>
          ) : null}

          {result?.kind === 'text' ? (
            <button
              type="button"
              className="ad-act-btn short"
              data-testid="artifact-copy-btn"
              onClick={handleCopyAll}
            >
              {copied ? <Check strokeWidth={1.6} aria-hidden="true" /> : <Copy strokeWidth={1.6} aria-hidden="true" />}
              <span>{copied ? '已复制' : '复制'}</span>
            </button>
          ) : null}

          {desktop && !inSplit ? (
            <>
              <button
                type="button"
                className="ad-act-btn short"
                title="与原话题左右分屏对照"
                data-testid="artifact-split-with-topic"
                onClick={() => openArtifactBesideTopic({ topicKey, jobId, artifactKey, title: displayName, viewportWidth, navigate: topNav })}
              >
                <Columns2 strokeWidth={1.6} aria-hidden="true" />
                <span>分屏对照</span>
              </button>
              <Link className="ad-act-btn short" to={backPath} title="返回原话题">
                <ArrowLeft strokeWidth={1.6} aria-hidden="true" />
                <span>{topic?.number ? `T${topic.number}` : '原话题'}</span>
              </Link>
            </>
          ) : null}

          {feishuLink && (desktop || inSplit) ? (
            <a
              className="ad-ic-btn"
              href={feishuLink}
              target="_blank"
              rel="noreferrer"
              aria-label="在飞书云空间打开"
              title="在飞书云空间打开"
              data-testid="artifact-head-feishu"
            >
              <ExternalLink strokeWidth={1.6} aria-hidden="true" />
            </a>
          ) : null}

          {supportsFetch ? (
            <button
              type="button"
              className="ad-ic-btn"
              aria-label="重新拉取产物"
              title={refreshTitle}
              disabled={runtime.loading || runtime.sliceLoading}
              data-testid="artifact-refresh-btn"
              onClick={handleRefresh}
            >
              <RefreshCw className={busyFetching ? 'spin' : undefined} strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      {siblings.length > 1 ? (
        <div
          className="ad-siblings"
          role="navigation"
          aria-label="同轮产物快速切换"
          data-testid="artifact-sibling-strip"
          data-preview-stay="1"
        >
          <span className="ad-sib-lbl short">同轮 {siblings.length} 个产物</span>
          <div className="ad-sib-list" data-hscroll="1">
            {siblings.map((item: ArtifactItem, i: number) => {
              const refK: string = artifactRefKey(item);
              const active: boolean = refK === artifactKey || (parsedRef?.by === 'name' && item.name === parsedRef.name);
              return (
                <button
                  key={`${refK || item.name}-${i}`}
                  type="button"
                  className={`ad-sib-chip short${active ? ' is-on' : ''}`}
                  aria-current={active ? 'page' : undefined}
                  title={`${item.name}${desktop ? '（Alt + 点击右侧分屏）' : ''}`}
                  onClick={(e: React.MouseEvent<HTMLButtonElement>) => handleSiblingClick(e, item)}
                >
                  <ArtifactFileIcon name={item.name} className="ad-sib-ic" />
                  <span className="ad-sib-n">{item.name}</span>
                </button>
              );
            })}
          </div>
        </div>
      ) : null}

      <ErrorBoundary
        resetKeys={[docKey, result]}
        fallbackRender={({ resetErrorBoundary }) => (
          <div className="ad-stage" data-testid="artifact-error-boundary">
            <ArtifactFallbackView
              kind="failed"
              title="渲染这份产物时出错"
              message="这份产物内容触发了渲染异常，仅影响当前签。可切换按纯文本查看，或去飞书云空间打开。"
              name={displayName}
              size={displaySize}
              link={feishuLink}
              onRetry={() => {
                setForcePlainText(false);
                resetErrorBoundary();
                handleRefresh();
              }}
              onViewPlainText={result?.kind === 'text' ? () => {
                setForcePlainText(true);
                resetErrorBoundary();
              } : undefined}
            />
          </div>
        )}
      >
        <div className="ad-stage">
          {bodyNode}
        </div>
      </ErrorBoundary>
    </div>
  );
};
