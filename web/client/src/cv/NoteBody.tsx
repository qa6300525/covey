/**
 * 飞书直连笔记通用内容体（GlobalNoteRail、独立文档签 DocTabPage 与手机 NoteSheet 共用）：
 * - 空态防误点：显式选择「创建飞书文档」或「关联已有文档」，绝不点开即静默创建；保留旧 note.md 只读预览与一键迁入，以及未绑定态暂存摘录自动带入；
 * - 双视图：飞书原生「编辑」（裸 iframe + Safari/超时降级提示）与暖石「精读」（doc_fetch_view 12 篇 LRU 缓存 + h1–h6 目录 + 划词「加为上下文 / 让 AI 改这段 / 复制」）；
 * - 评论叠层：盖在内容区上方并给底层容器挂 inert，滚动位置零丢失；
 * - 严格遵守已结束专项与已退群话题只读策略。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  BookOpen,
  Check,
  CloudOff,
  Copy,
  CornerDownLeft,
  ExternalLink,
  FileEdit,
  FilePlus2,
  Link2,
  ListTree,
  Maximize2,
  MessageSquareText,
  Minimize2,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  LaunchData,
  LaunchPayload,
  NoteScope,
  SnapshotProject,
  SnapshotTopic,
} from '@shared/api.interface';
import { copyText } from '@client/src/lib/clipboard';
import { newOpId, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { onDevice } from './launch';
import { launchPayload } from './launchRepos';
import { Md } from './Md';
import { NoteExcerptCtx } from './noteExcerptCtx';
import { usePaneFocused } from './PaneContext';
import { watchEscapeDismiss, watchPopDismiss } from './popDismiss';
import { scrollBehavior } from './scrollMotion';
import { sendOp } from './sendOp';
import { portalRoot } from './useFloatingPop';
import {
  resolveReadSelection,
  SelectionToolbar,
  type SelectionPopoverState,
  type SelectionToolbarAction,
} from './SelectionToolbar';
import {
  getCachedNoteDoc,
  markNoteDocViewStale,
  setCachedNoteDocScroll,
  useCachedNoteDoc,
} from './docCache';
import {
  buildAiEditPrompt,
  buildFeishuIframeAllow,
  buildNoteContextSnippet,
  buildSendTargetOptions,
  extractMarkdownHeadings,
  FEISHU_IFRAME_SANDBOX,
  isProjectNoteEnded,
  isSafariBrowser,
  resolveDefaultNoteView,
  validateFeishuDocUrl,
  type MarkdownHeading,
  type NoteSendTargetKind,
  type NoteSendTargetOption,
  type NoteViewMode,
} from './noteModel';
import {
  bindFeishuNoteDoc,
  clearStashedExcerpts,
  createFeishuNoteDoc,
  discardLegacyNoteDraft,
  dispatchNoteComposerInsert,
  fetchFeishuDocComments,
  fetchFeishuDocView,
  fetchNote,
  migrateLegacyNoteDraft,
  removeStashedExcerpt,
  retryStashedExcerpts,
  setNoteScopeForTopic,
  setNoteViewMode,
  useLegacyNoteDraft,
  useNoteEntry,
  useNoteScopeForTopic,
  useNoteTenantHost,
  useNoteViewMode,
  useStashedExcerpts,
  type StashedFeishuExcerpt,
} from './noteStore';
import { DEFAULT_FEISHU_LOGIN_CMD, NoteFeishuMenu } from './NoteFeishuMenu';
import { NoteCommentsOverlay } from './NoteCommentsOverlay';
import './notes.css';

export { buildSendTargetOptions, type NoteSendTargetKind, type NoteSendTargetOption };

const IFRAME_SLOW_MS = 6000;

export interface NoteBodyProps {
  topic?: SnapshotTopic;
  topicKey?: string;
  topicTitle?: string;
  project?: SnapshotProject;
  projectKey?: string;
  /** 固定锁定笔记作用域（专项页传 'project'，文档签传 route.scope，不跟随全局 scopeByTopic） */
  fixedScope?: NoteScope;
  /** 独立文档签模式（/docs/note/...） */
  standalone?: boolean;
  topicReadOnly?: boolean;
  noteReadOnly?: boolean;
  mobile?: boolean;
  expanded?: boolean;
  containerWidth?: number;
  headerControls?: React.ReactNode;
  onToggleExpand?: () => void;
  onClose?: () => void;
  onInsertComposer?: (markdown: string) => void;
  onNavigateTopic?: (topicKey: string) => void;
}

function looksLikeFeishuAuthErr(msg: string): boolean {
  return /401|登录|授权|token|auth|过期|未登录/iu.test(msg);
}

export const NoteBody: React.FC<NoteBodyProps> = ({
  topic,
  topicKey = '',
  topicTitle = '',
  project,
  projectKey = '',
  fixedScope,
  standalone = false,
  topicReadOnly = false,
  noteReadOnly = false,
  mobile = false,
  expanded = false,
  containerWidth,
  headerControls,
  onToggleExpand,
  onClose,
  onInsertComposer,
  onNavigateTopic,
}) => {
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const { data: settings } = useSettings();

  const resolvedProjectKey: string = project?.key || projectKey;
  const hasProject: boolean = Boolean(resolvedProjectKey);
  const topicScope: NoteScope = useNoteScopeForTopic(topicKey, hasProject && !fixedScope);
  const scope: NoteScope = fixedScope ?? topicScope;
  const activeKey: string = scope === 'project' ? resolvedProjectKey : topicKey;

  const projectEnded: boolean = isProjectNoteEnded(project);
  const activeReadOnly: boolean = scope === 'project'
    ? (projectEnded || noteReadOnly)
    : Boolean(noteReadOnly);
  const effectiveTopicReadOnly: boolean = scope === 'project'
    ? (projectEnded || topicReadOnly)
    : topicReadOnly;

  const entry = useNoteEntry(scope, activeKey);
  const feishu = entry.meta?.feishu ?? null;
  const docToken: string = feishu?.doc_token ?? '';
  const tenantHost: string | null = useNoteTenantHost();
  const validFeishuDoc = useMemo(
    () => (feishu?.doc_url ? validateFeishuDocUrl(feishu.doc_url, { tenantHost }) : null),
    [feishu?.doc_url, tenantHost],
  );
  const safeDocUrl: string | undefined = validFeishuDoc?.ok ? validFeishuDoc.url : undefined;
  const cachedDoc = useCachedNoteDoc(scope, activeKey, docToken);
  const stashed: readonly StashedFeishuExcerpt[] = useStashedExcerpts(scope, activeKey);
  const legacyDraft = useLegacyNoteDraft(scope, activeKey);
  const paneFocused: boolean = usePaneFocused();
  const paneFocusedRef = useRef<boolean>(paneFocused);
  paneFocusedRef.current = paneFocused;

  const storedView: NoteViewMode | undefined = useNoteViewMode(scope, activeKey);
  const safariNow: boolean = useMemo(() => isSafariBrowser(), []);
  const defaultView: NoteViewMode = useMemo(
    () => resolveDefaultNoteView({ mobile, containerWidth }),
    [mobile, containerWidth],
  );
  const viewMode: NoteViewMode = storedView ?? defaultView;

  const defaultDocTitle: string = scope === 'project'
    ? `专项「${project?.title || activeKey}」· 精读总记`
    : `${topic?.number ? `T${topic.number} ` : ''}${topicTitle || topic?.title || '话题'} · 精读笔记`;

  const docDisplayTitle: string = feishu?.doc_title || cachedDoc?.view?.title || defaultDocTitle;

  // 改过的标题记在它所属的笔记目标名下：换了目标当帧就显示新目标的默认标题，不等 effect 下一帧再刷（不然会先闪一下上一个目标的标题）
  const titleOwner: string = `${scope}:${activeKey}`;
  const [titleEdit, setTitleEdit] = useState<{ owner: string; text: string } | null>(null);
  const emptyTitle: string = titleEdit?.owner === titleOwner ? titleEdit.text : defaultDocTitle;
  const [emptyParentToken, setEmptyParentToken] = useState<string>('');
  const [showParentOpt, setShowParentOpt] = useState<boolean>(false);
  const [emptyUrl, setEmptyUrl] = useState<string>('');
  const [emptyUrlErr, setEmptyUrlErr] = useState<string>('');
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);

  const [iframeLoaded, setIframeLoaded] = useState<boolean>(false);
  const [iframeSlow, setIframeSlow] = useState<boolean>(false);
  // 飞书文档是长流式页面，onLoad 常在正文画出来很久以后才到；提示条给个关闭钮，关过的这篇文档不再弹
  const [fallbackClosedUrl, setFallbackClosedUrl] = useState<string>('');
  const [commentsOpen, setCommentsOpen] = useState<boolean>(false);
  const [tocOpen, setTocOpen] = useState<boolean>(false);

  const [readSel, setReadSel] = useState<SelectionPopoverState | null>(null);
  const [aiEditText, setAiEditText] = useState<string>('');
  const [aiEditInst, setAiEditInst] = useState<string>('');
  const [aiEditTargetKind, setAiEditTargetKind] = useState<NoteSendTargetKind>('current_topic');
  const [aiEditSending, setAiEditSending] = useState<boolean>(false);
  const [migratingDraft, setMigratingDraft] = useState<boolean>(false);
  const [retryingStash, setRetryingStash] = useState<boolean>(false);

  const underlyingRef = useRef<HTMLDivElement>(null);
  const readScrollRef = useRef<HTMLDivElement>(null);
  const tocBtnRef = useRef<HTMLButtonElement>(null);
  const tocPopRef = useRef<HTMLDivElement>(null);
  const aiInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setCommentsOpen(false);
    setTocOpen(false);
    setReadSel(null);
    setAiEditText('');
    setAiEditInst('');
    setEmptyUrl('');
    setEmptyUrlErr('');
  }, [scope, activeKey]);

  // 载入权威笔记元信息与飞书登录态
  useEffect(() => {
    if (!activeKey) return;
    void fetchNote(scope, activeKey, qc);
  }, [scope, activeKey, qc]);

  // 精读视图按需拉取（命中 12 篇 LRU 缓存时零重复网络请求）
  useEffect(() => {
    if (!activeKey || !docToken || viewMode !== 'read') return;
    void fetchFeishuDocView(scope, activeKey, qc, { docToken });
  }, [scope, activeKey, docToken, viewMode, qc]);

  // 评论叠层打开时按需拉取评论
  useEffect(() => {
    if (!activeKey || !docToken || !commentsOpen) return;
    void fetchFeishuDocComments(scope, activeKey, qc, { docToken });
  }, [scope, activeKey, docToken, commentsOpen, qc]);

  // 评论叠层开启时给底层容器设 inert，保持滚动位置同时阻断穿透聚焦
  useEffect(() => {
    const el = underlyingRef.current as (HTMLDivElement & { inert: boolean }) | null;
    if (!el) return;
    el.inert = commentsOpen;
  }, [commentsOpen]);

  // iframe 加载超时检测（6 秒无 onLoad 给温和降级条，不阻断渲染）
  useEffect(() => {
    if (!safeDocUrl || viewMode !== 'edit') {
      setIframeLoaded(false);
      setIframeSlow(false);
      return undefined;
    }
    setIframeLoaded(false);
    setIframeSlow(false);
    const timer: number = window.setTimeout(() => {
      setIframeSlow(true);
    }, IFRAME_SLOW_MS);
    return () => window.clearTimeout(timer);
  }, [safeDocUrl, viewMode]);

  // 精读视图恢复与持久化滚动位置（绑定到 LRU 缓存）
  useEffect(() => {
    const el = readScrollRef.current;
    if (!el || !docToken || viewMode !== 'read') return undefined;
    const saved = getCachedNoteDoc(scope, activeKey, docToken)?.scrollTop;
    if (typeof saved === 'number' && saved > 0) {
      el.scrollTop = saved;
    }
    return () => {
      setCachedNoteDocScroll(scope, activeKey, docToken, el.scrollTop);
    };
  }, [scope, activeKey, docToken, viewMode, cachedDoc?.view?.markdown]);

  // 目录弹层关闭（经 popDismiss 共享栈：点外部或按 Esc 逐层收起，不吞后开浮层）
  useEffect(() => {
    if (!tocOpen) return undefined;
    return watchPopDismiss({
      triggerRef: tocBtnRef,
      popRef: tocPopRef,
      paneFocused: true,
      isActive: () => paneFocusedRef.current,
      onClose: () => setTocOpen(false),
      stopPropagation: true,
    });
  }, [tocOpen]);

  // 「让 AI 改这段」弹层 Esc 经 popDismiss 共享栈逐层关闭
  const hasAiEdit: boolean = Boolean(aiEditText);
  useEffect(() => {
    if (!hasAiEdit) return undefined;
    const raf: number = window.requestAnimationFrame(() => aiInputRef.current?.focus());
    const offEsc = watchEscapeDismiss({
      isActive: () => paneFocusedRef.current,
      onClose: () => {
        setAiEditText('');
        setAiEditInst('');
      },
      stopPropagation: true,
    });
    return () => {
      window.cancelAnimationFrame(raf);
      offEsc();
    };
  }, [hasAiEdit]);

  // 精读视图划词监听：在容器滚动、缩放、拖分屏、目录跳转或选区失焦时先隐藏，稳定后按真实选区重算，选区滚出视口时不显示
  useEffect(() => {
    if (viewMode !== 'read' || commentsOpen || tocOpen || hasAiEdit || !cachedDoc?.view?.markdown) {
      setReadSel(null);
      return undefined;
    }
    const root: HTMLDivElement | null = readScrollRef.current;

    let settleTimer: number | null = null;
    let rafId: number | null = null;
    let selBarPressed = false;
    let selBarPressTimer: number | null = null;
    const clearSelBarPressTimer = (): void => {
      if (selBarPressTimer !== null) {
        window.clearTimeout(selBarPressTimer);
        selBarPressTimer = null;
      }
    };
    const markSelBarPressed = (): void => {
      selBarPressed = true;
      clearSelBarPressTimer();
      selBarPressTimer = window.setTimeout(() => {
        selBarPressed = false;
        selBarPressTimer = null;
      }, 400);
    };
    const releaseSelBarPressed = (): void => {
      if (!selBarPressed) return;
      clearSelBarPressTimer();
      selBarPressTimer = window.setTimeout(() => {
        selBarPressed = false;
        selBarPressTimer = null;
      }, 0);
    };
    const cancelPending = (): void => {
      if (settleTimer !== null) {
        window.clearTimeout(settleTimer);
        settleTimer = null;
      }
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId);
        rafId = null;
      }
    };

    const updateSel = (): void => {
      const curRoot: HTMLDivElement | null = readScrollRef.current;
      if (!curRoot) {
        setReadSel(null);
        return;
      }
      const next: SelectionPopoverState | null = resolveReadSelection(
        window.getSelection(),
        curRoot,
        { width: window.innerWidth, height: window.innerHeight, top: readScrollRef.current?.getBoundingClientRect().top ?? 0 },
        280,
      );
      setReadSel(next);
    };

    const scheduleUpdate = (delayMs: number): void => {
      cancelPending();
      settleTimer = window.setTimeout(() => {
        settleTimer = null;
        rafId = window.requestAnimationFrame(() => {
          rafId = null;
          updateSel();
        });
      }, delayMs);
    };

    const onViewportShift = (): void => {
      setReadSel(null);
      scheduleUpdate(140);
    };

    const onWindowScroll = (e: Event): void => {
      const curRoot: HTMLDivElement | null = readScrollRef.current;
      if (!curRoot) return;
      const scrollTarget: EventTarget | null = e.target;
      // 只响应阅读容器自身、其祖先容器或页面级滚动，避免分屏另一侧对话流自动跟底收掉划词条
      if (
        scrollTarget !== document
        && scrollTarget !== window
        && scrollTarget !== curRoot
        && !(scrollTarget instanceof Node && scrollTarget.contains(curRoot))
      ) {
        return;
      }
      onViewportShift();
    };

    const onPointerEnd = (e: Event): void => {
      if (e.type === 'keyup' && (e as KeyboardEvent).key === 'Escape') return;
      const target = e.target as Element | null;
      if (target?.closest?.('[data-testid="note-read-selbar"]')) return;
      const curRoot: HTMLDivElement | null = readScrollRef.current;
      const inReadRoot: boolean = Boolean(curRoot && target && curRoot.contains(target as Node));
      // 只拦截明确交互控件与阅读区外链接，不误杀外层笔记弹层 [role="dialog"] 及正文内 <a> 链接
      if (
        target?.closest?.('[data-testid="note-toc-popover"], [data-testid="note-ai-edit-dialog"], button, input, textarea, [role="menu"], [role="menuitem"]')
        || (!inReadRoot && target?.closest?.('a'))
      ) {
        cancelPending();
        setReadSel(null);
        return;
      }
      cancelPending();
      updateSel();
    };

    const onPointerDown = (e: PointerEvent): void => {
      const target = e.target as Element | null;
      if (target?.closest?.('[data-testid="note-read-selbar"]')) {
        markSelBarPressed();
        return;
      }
      cancelPending();
      setReadSel(null);
    };

    const onSelectionChange = (): void => {
      if (selBarPressed) return;
      const curRoot: HTMLDivElement | null = readScrollRef.current;
      const sel: Selection | null = window.getSelection();
      if (!curRoot || !sel || sel.isCollapsed || sel.rangeCount === 0) {
        cancelPending();
        setReadSel(null);
        return;
      }
      if (!curRoot.contains(sel.getRangeAt(0).commonAncestorContainer)) {
        cancelPending();
        setReadSel(null);
        return;
      }
      scheduleUpdate(100);
    };

    const onBlur = (): void => {
      cancelPending();
      setReadSel(null);
    };

    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape') return;
      cancelPending();
      setReadSel(null);
    };

    let roReady = false;
    const ro: ResizeObserver | null = root && typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(() => {
          if (!roReady) {
            roReady = true;
            return;
          }
          onViewportShift();
        })
      : null;
    if (root) {
      ro?.observe(root);
      const wsBody: Element | null = root.closest?.('.ws-body') ?? null;
      if (wsBody && wsBody !== root) ro?.observe(wsBody);
      root.addEventListener?.('scroll', onViewportShift, { passive: true });
    }

    const vv: VisualViewport | null | undefined = window.visualViewport;
    window.addEventListener('scroll', onWindowScroll, { passive: true, capture: true });
    window.addEventListener('resize', onViewportShift);
    vv?.addEventListener('resize', onViewportShift);
    vv?.addEventListener('scroll', onViewportShift);
    window.addEventListener('blur', onBlur);
    document.addEventListener('mouseup', onPointerEnd);
    document.addEventListener('touchend', onPointerEnd, { passive: true });
    document.addEventListener('keyup', onPointerEnd);
    document.addEventListener('selectionchange', onSelectionChange);
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('pointerup', releaseSelBarPressed, true);
    document.addEventListener('pointercancel', releaseSelBarPressed, true);
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      cancelPending();
      clearSelBarPressTimer();
      ro?.disconnect();
      root?.removeEventListener?.('scroll', onViewportShift);
      window.removeEventListener('scroll', onWindowScroll, true);
      window.removeEventListener('resize', onViewportShift);
      vv?.removeEventListener('resize', onViewportShift);
      vv?.removeEventListener('scroll', onViewportShift);
      window.removeEventListener('blur', onBlur);
      document.removeEventListener('mouseup', onPointerEnd);
      document.removeEventListener('touchend', onPointerEnd);
      document.removeEventListener('keyup', onPointerEnd);
      document.removeEventListener('selectionchange', onSelectionChange);
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('pointerup', releaseSelBarPressed, true);
      document.removeEventListener('pointercancel', releaseSelBarPressed, true);
      document.removeEventListener('keydown', onKeyDown, true);
    };
  }, [viewMode, commentsOpen, tocOpen, hasAiEdit, cachedDoc?.view?.markdown]);

  const headings: MarkdownHeading[] = useMemo(
    () => extractMarkdownHeadings(cachedDoc?.view?.markdown ?? ''),
    [cachedDoc?.view?.markdown],
  );

  const launchData: LaunchData | undefined = settings?.data?.launch;
  const effectiveTopicKeyForTarget: string = scope === 'project'
    ? (project?.lead_topic_key || '')
    : topicKey;
  const targetOptions: NoteSendTargetOption[] = useMemo(
    () => buildSendTargetOptions({
      topic,
      topicKey: effectiveTopicKeyForTarget,
      topicReadOnly: effectiveTopicReadOnly,
      project,
      projectReadOnly: projectEnded,
      snap,
      launchData,
    }),
    [topic, effectiveTopicKeyForTarget, effectiveTopicReadOnly, project, projectEnded, snap, launchData],
  );

  const activeAiTarget: NoteSendTargetOption | undefined = useMemo(
    () => targetOptions.find((o: NoteSendTargetOption) => o.kind === aiEditTargetKind) ?? targetOptions[0],
    [targetOptions, aiEditTargetKind],
  );

  const composerTargetKey: string = scope === 'project'
    ? (project?.lead_topic_key || '')
    : topicKey;
  const canInsertComposer: boolean = Boolean(
    !effectiveTopicReadOnly && (onInsertComposer || composerTargetKey),
  );

  const insertIntoComposer = useCallback((markdown: string): void => {
    if (!markdown.trim()) return;
    if (onInsertComposer) {
      onInsertComposer(markdown);
      return;
    }
    if (composerTargetKey) {
      dispatchNoteComposerInsert(composerTargetKey, markdown);
    }
  }, [onInsertComposer, composerTargetKey]);

  const handleSwitchView = (next: NoteViewMode): void => {
    const prev: NoteViewMode = viewMode;
    setNoteViewMode(scope, activeKey, next);
    setTocOpen(false);
    setReadSel(null);
    if (next === 'read' && docToken && prev === 'edit') {
      void fetchFeishuDocView(scope, activeKey, qc, { force: true, docToken });
    }
  };

  const handleJumpHeading = (h: MarkdownHeading): void => {
    const root: HTMLDivElement | null = readScrollRef.current;
    setTocOpen(false);
    setReadSel(null);
    window.getSelection()?.removeAllRanges();
    if (!root) return;
    const nodes: NodeListOf<HTMLElement> = root.querySelectorAll<HTMLElement>('h1, h2, h3, h4, h5, h6');
    const el: HTMLElement | undefined = nodes[h.index];
    if (!el) return;
    el.scrollIntoView({ behavior: scrollBehavior(), block: 'start' });
  };

  const handleCopyLoginCmd = (): void => {
    const cmd: string = entry.feishuHint || DEFAULT_FEISHU_LOGIN_CMD;
    void copyText(cmd, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('未能复制命令，请手动复制');
        return;
      }
      setCopiedCmd(true);
      toast.success('已复制登录命令');
      window.setTimeout(() => setCopiedCmd(false), 1800);
    });
  };

  const handleEmptyCreate = async (): Promise<void> => {
    const res = await createFeishuNoteDoc(scope, activeKey, qc, {
      title: emptyTitle.trim() || defaultDocTitle,
      parentToken: emptyParentToken.trim() || undefined,
    });
    if (res.ok) {
      if ((res.stashedFailed ?? 0) > 0 || (res.stashedUncertain ?? 0) > 0) {
        toast.message(res.message);
      } else {
        toast.success(res.message);
      }
    } else if (res.timeout) {
      toast.message(res.message);
    } else {
      toast.error(res.message);
    }
  };

  const handleEmptyBind = async (): Promise<void> => {
    const check = validateFeishuDocUrl(emptyUrl, { tenantHost });
    if (check.ok === false) {
      setEmptyUrlErr(check.error);
      return;
    }
    setEmptyUrlErr('');
    const res = await bindFeishuNoteDoc(scope, activeKey, check.url, qc);
    if (res.ok) {
      if ((res.stashedFailed ?? 0) > 0 || (res.stashedUncertain ?? 0) > 0) {
        toast.message(res.message);
      } else {
        toast.success(res.message);
      }
      setEmptyUrl('');
    } else if (res.timeout) {
      toast.message(res.message);
      setEmptyUrlErr(res.message);
    } else {
      setEmptyUrlErr(res.message);
    }
  };

  const handleCopyLegacyDraft = (): void => {
    if (!legacyDraft) return;
    void copyText(legacyDraft.markdown, { readonly: true }).then((ok: boolean) => {
      if (ok) toast.success('已复制本机未同步草稿');
      else toast.error('复制失败，请手动选中复制');
    });
  };

  const handleMigrateLegacyDraft = async (): Promise<void> => {
    if (!legacyDraft || migratingDraft) return;
    setMigratingDraft(true);
    try {
      const res = await migrateLegacyNoteDraft(scope, activeKey, qc, {
        title: emptyTitle.trim() || defaultDocTitle,
        parentToken: emptyParentToken.trim() || undefined,
      });
      if (res.ok) {
        if ((res.stashedFailed ?? 0) > 0 || (res.stashedUncertain ?? 0) > 0) {
          toast.message(res.message);
        } else {
          toast.success(res.message);
        }
      } else if (res.timeout) {
        toast.message(res.message);
      } else {
        toast.error(res.message);
      }
    } finally {
      setMigratingDraft(false);
    }
  };

  const handleDiscardLegacyDraft = async (): Promise<void> => {
    await discardLegacyNoteDraft(scope, activeKey);
    toast.success('已清理本机未同步草稿');
  };

  const handleRetryStashed = async (excerptId?: string, includeUncertain = false): Promise<void> => {
    if (retryingStash) return;
    setRetryingStash(true);
    try {
      const res = await retryStashedExcerpts(scope, activeKey, qc, {
        ...(excerptId ? { excerptId } : {}),
        ...(includeUncertain ? { includeUncertain: true } : {}),
      });
      if (res.ok && res.sent > 0) {
        toast.success(res.message);
      } else if (res.uncertain > 0 || res.sent > 0) {
        toast.message(res.message);
      } else {
        toast.error(res.message);
      }
    } finally {
      setRetryingStash(false);
    }
  };

  const handleReadAddCtx = (): void => {
    if (!readSel || !canInsertComposer) return;
    const snippet: string = buildNoteContextSnippet({
      docTitle: docDisplayTitle,
      docUrl: safeDocUrl,
      text: readSel.text,
    });
    if (!snippet) return;
    insertIntoComposer(snippet);
    window.getSelection()?.removeAllRanges();
    setReadSel(null);
    toast.success('已加为上下文填入输入框');
  };

  const handleReadOpenAiEdit = (): void => {
    if (!readSel) return;
    setAiEditText(readSel.text);
    setAiEditInst('');
    window.getSelection()?.removeAllRanges();
    setReadSel(null);
  };

  const handleReadCopy = (): void => {
    if (!readSel) return;
    void copyText(readSel.text, { readonly: true }).then((ok: boolean) => {
      if (ok) toast.success('已复制选中文字');
      else toast.error('复制失败，请使用键盘复制');
    });
    window.getSelection()?.removeAllRanges();
    setReadSel(null);
  };

  const handleSubmitAiEdit = async (): Promise<void> => {
    if (aiEditSending || !activeAiTarget || !aiEditText.trim() || !aiEditInst.trim()) return;
    const text: string = buildAiEditPrompt({
      docTitle: docDisplayTitle,
      docUrl: safeDocUrl,
      docToken: feishu?.doc_token,
      selectedText: aiEditText,
      instruction: aiEditInst,
    });
    setAiEditSending(true);
    try {
      let phase: 'done' | 'timeout' | 'failed' | 'unsent' = 'failed';
      let errMsg = '';
      if (activeAiTarget.kind === 'new_topic') {
        if (!launchData) {
          toast.error('当前无法读取新建话题配置，请稍后重试');
          return;
        }
        const targetProj: string | undefined = project?.key && launchData.supports_project ? project.key : undefined;
        const payload: LaunchPayload = launchPayload(launchData, launchData.preselect, text, [], onDevice(launchData, launchData.preselect), targetProj);
        const res = await sendOp({ op_id: newOpId(), kind: 'launch', payload: { ...payload } }, qc, undefined, undefined, 90_000);
        phase = res.phase;
        errMsg = res.message;
        if (phase === 'done') {
          const num: number = Number(/T(\d+)/u.exec(res.message)?.[1] ?? 0);
          const created = num ? snap?.topics.find((x: SnapshotTopic) => x.number === num) : undefined;
          toast.success(res.message || '已新开话题修改文档片段', created && onNavigateTopic ? {
            action: { label: '去查看', onClick: () => onNavigateTopic(created.key) },
          } : undefined);
        }
      } else if (activeAiTarget.targetTopicKey) {
        const payload: Record<string, unknown> = activeAiTarget.kind === 'butler'
          ? { text, room: true }
          : { text };
        const res = await sendOp(
          { op_id: newOpId(), kind: 'say', topic_key: activeAiTarget.targetTopicKey, payload },
          qc,
        );
        phase = res.phase;
        errMsg = res.message;
        if (phase === 'done') {
          toast.success(`已发给 ${activeAiTarget.shortLabel} 修改这段内容，改完点刷新即可查看`);
        }
      }

      if (phase === 'timeout') {
        toast.message(`已提交待确认：请去 ${activeAiTarget.shortLabel} 确认是否已发出`);
        return;
      }
      if (phase !== 'done') {
        toast.error(errMsg || '发送修改指令失败，请稍后重试');
        return;
      }
      if (docToken) markNoteDocViewStale(scope, activeKey, docToken);
      setAiEditText('');
      setAiEditInst('');
    } finally {
      setAiEditSending(false);
    }
  };

  const hasLegacyMarkdown: boolean = Boolean(entry.legacyMarkdown.trim());
  const unresolvedCount: number = cachedDoc?.comments?.unresolved.length ?? 0;
  const loginCmd: string = entry.feishuHint || DEFAULT_FEISHU_LOGIN_CMD;

  return (
    <div
      className={`nr-body${mobile ? ' is-mobile' : ''}${standalone ? ' is-standalone' : ''}`}
      data-testid="note-body"
      data-note-scope={scope}
      data-note-view={feishu ? viewMode : 'empty'}
    >
      <div className="nr-head">
        <div className="nr-head-l">
          {fixedScope === 'project' ? (
            <span className="nr-head-ttl" data-testid="note-head-project-label">
              {standalone && project?.title ? `${project.title} · 专项总记` : '专项总记'}
            </span>
          ) : fixedScope === 'topic' ? (
            <span className="nr-head-ttl" data-testid="note-head-topic-label">
              {standalone ? docDisplayTitle : '精读笔记'}
            </span>
          ) : hasProject ? (
            <div className="nr-seg" role="tablist" aria-label="笔记归属范围">
              <button
                type="button"
                role="tab"
                aria-selected={scope === 'topic'}
                className={`nr-seg-btn short${scope === 'topic' ? ' is-on' : ''}`}
                data-testid="note-scope-topic"
                onClick={() => setNoteScopeForTopic(topicKey, 'topic')}
              >
                本话题
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={scope === 'project'}
                className={`nr-seg-btn short${scope === 'project' ? ' is-on' : ''}`}
                data-testid="note-scope-project"
                onClick={() => setNoteScopeForTopic(topicKey, 'project')}
              >
                专项总记
              </button>
            </div>
          ) : (
            <span className="nr-head-ttl">
              {standalone ? docDisplayTitle : '精读笔记'}
            </span>
          )}

          {feishu ? (
            <div className="nr-seg" role="tablist" aria-label="笔记视图模式">
              <button
                type="button"
                role="tab"
                aria-selected={viewMode === 'edit'}
                className={`nr-seg-btn short${viewMode === 'edit' ? ' is-on' : ''}`}
                data-testid="note-view-edit"
                onClick={() => handleSwitchView('edit')}
              >
                <FileEdit strokeWidth={1.6} aria-hidden="true" />
                <span>编辑</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={viewMode === 'read'}
                className={`nr-seg-btn short${viewMode === 'read' ? ' is-on' : ''}`}
                data-testid="note-view-read"
                onClick={() => handleSwitchView('read')}
              >
                <BookOpen strokeWidth={1.6} aria-hidden="true" />
                <span>精读</span>
              </button>
            </div>
          ) : null}
        </div>

        <div className="nr-head-r">
          {feishu ? (
            <button
              type="button"
              className={`nr-ic-btn${commentsOpen ? ' is-on' : ''}`}
              data-testid="note-comments-toggle"
              aria-pressed={commentsOpen}
              aria-label={unresolvedCount > 0 ? `飞书评论（${unresolvedCount} 条未解决）` : '飞书评论'}
              title="查看飞书评论"
              onClick={() => setCommentsOpen((v: boolean) => !v)}
            >
              <MessageSquareText strokeWidth={1.6} aria-hidden="true" />
              {unresolvedCount > 0 ? <span className="nr-cmt-dot short">{unresolvedCount}</span> : null}
            </button>
          ) : null}

          <NoteFeishuMenu
            scope={scope}
            targetKey={activeKey}
            entry={entry}
            defaultTitle={defaultDocTitle}
            readOnly={activeReadOnly}
            mobile={mobile}
          />

          {headerControls}

          {mobile && onToggleExpand ? (
            <button
              type="button"
              className="nr-ic-btn"
              data-testid="note-sheet-expand"
              aria-label={expanded ? '恢复半屏高度' : '展开全屏高度'}
              title={expanded ? '恢复半屏' : '展开全屏'}
              onClick={onToggleExpand}
            >
              {expanded ? <Minimize2 strokeWidth={1.6} aria-hidden="true" /> : <Maximize2 strokeWidth={1.6} aria-hidden="true" />}
            </button>
          ) : null}

          {!mobile && onClose ? (
            <button
              type="button"
              className="nr-ic-btn"
              data-testid="note-rail-close"
              aria-label="关闭笔记栏"
              title="关闭笔记"
              onClick={onClose}
            >
              <X strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      {activeReadOnly ? (
        <div className="nr-notice" role="note" data-testid="note-readonly-notice">
          {scope === 'project'
            ? '本专项已结束，专项总记当前为只读状态，支持继续查阅与复制。'
            : '机器人已不在该群，当前话题笔记仅支持查阅与复制。'}
        </div>
      ) : null}

      <div className="nr-stage">
        <div
          ref={underlyingRef}
          className="nr-under"
          aria-hidden={commentsOpen || undefined}
        >
          {!entry.loaded && entry.loading ? (
            <div className="nr-empty-wrap" data-testid="note-loading">
              <div className="nr-state-card" role="status">正在载入笔记关联状态…</div>
            </div>
          ) : !entry.loaded && entry.loadError ? (
            <div className="nr-empty-wrap" data-testid="note-load-error">
              <div className="nr-state-card is-err" role="alert">
                <p className="nr-state-tx">{entry.loadError || '读取笔记状态失败，请稍后重试'}</p>
                <div className="nr-state-acts">
                  <button
                    type="button"
                    className="btn sm pri"
                    onClick={() => void fetchNote(scope, activeKey, qc, { force: true })}
                  >
                    <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                    <span>重新加载</span>
                  </button>
                </div>
              </div>
            </div>
          ) : !feishu ? (
            <div className="nr-empty-wrap" data-testid="note-empty-setup">
              {entry.feishuReady === false ? (
                <div className="nr-setup-card" data-testid="note-empty-unauth">
                  <div className="nr-setup-head">
                    <CloudOff strokeWidth={1.6} aria-hidden="true" />
                    <span>先在本机登录飞书用户态</span>
                  </div>
                  <p className="nr-setup-desc">
                    笔记直接保存在你的飞书云文档中，支持在 Covey 内嵌编辑与暖石精读。请在终端运行下方命令完成授权后点击重新检测。
                  </p>
                  <div className="nf-cmd-box">
                    <code className="nf-cmd">{loginCmd}</code>
                    <button
                      type="button"
                      className="nf-copy-btn"
                      data-testid="note-empty-copy-cmd"
                      onClick={handleCopyLoginCmd}
                    >
                      {copiedCmd ? <Check strokeWidth={1.7} aria-hidden="true" /> : <Copy strokeWidth={1.6} aria-hidden="true" />}
                      <span>{copiedCmd ? '已复制' : '复制'}</span>
                    </button>
                  </div>
                  <div className="nr-state-acts">
                    <button
                      type="button"
                      className="btn sm pri"
                      data-testid="note-empty-recheck"
                      disabled={entry.loading}
                      onClick={() => void fetchNote(scope, activeKey, qc, { force: true })}
                    >
                      <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                      <span>重新检测</span>
                    </button>
                  </div>
                </div>
              ) : activeReadOnly ? (
                <div className="nr-setup-card" data-testid="note-empty-readonly">
                  <p className="nr-setup-desc">
                    {scope === 'project'
                      ? '本专项尚未关联飞书总记文档，当前已结束且为只读状态。'
                      : '该话题尚未关联飞书笔记文档，当前为只读状态。'}
                  </p>
                </div>
              ) : (
                <div className="nr-setup-grid">
                  <div className="nr-setup-card">
                    <div className="nr-setup-head">
                      <FilePlus2 strokeWidth={1.6} aria-hidden="true" />
                      <span>{hasLegacyMarkdown ? '一键迁入并创建飞书文档' : '创建飞书文档'}</span>
                    </div>
                    <p className="nr-setup-desc">
                      {hasLegacyMarkdown
                        ? '检测到旧版本地笔记，创建后会自动将原有内容迁入新飞书文档，不丢历史。'
                        : '确认后才会在你的飞书云空间新建空白笔记文档，不会自动静默创建。'}
                    </p>
                    <div className="nf-form">
                      <label className="nf-lbl" htmlFor={`nr-create-ttl-${scope}-${activeKey}`}>文档标题</label>
                      <input
                        id={`nr-create-ttl-${scope}-${activeKey}`}
                        type="text"
                        className="nf-input"
                        data-testid="note-empty-title-input"
                        maxLength={100}
                        value={emptyTitle}
                        disabled={entry.feishuBusy}
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTitleEdit({ owner: titleOwner, text: e.target.value })}
                      />
                      <button
                        type="button"
                        className="nf-opt-toggle"
                        onClick={() => setShowParentOpt((v: boolean) => !v)}
                      >
                        {showParentOpt ? '收起目标目录选项' : '指定文件夹或知识库节点（可选）'}
                      </button>
                      {showParentOpt ? (
                        <input
                          type="text"
                          className="nf-input"
                          placeholder="留空默认创建在「我的空间」"
                          value={emptyParentToken}
                          disabled={entry.feishuBusy}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setEmptyParentToken(e.target.value)}
                        />
                      ) : null}
                      <div className="nf-row-end">
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-empty-create-btn"
                          disabled={entry.feishuBusy}
                          onClick={() => void handleEmptyCreate()}
                        >
                          <FilePlus2 strokeWidth={1.6} aria-hidden="true" />
                          <span>
                            {entry.feishuBusy
                              ? '创建中…'
                              : hasLegacyMarkdown
                                ? '一键迁入并创建飞书文档'
                                : '创建飞书文档'}
                          </span>
                        </button>
                      </div>
                    </div>
                  </div>

                  <div className="nr-setup-card">
                    <div className="nr-setup-head">
                      <Link2 strokeWidth={1.6} aria-hidden="true" />
                      <span>关联已有飞书文档</span>
                    </div>
                    <p className="nr-setup-desc">粘贴已有 /docx/ 或 /wiki/ 链接，只做校验绑定，不改动原文档。</p>
                    <div className="nf-form">
                      <input
                        type="url"
                        className="nf-input"
                        data-testid="note-empty-url-input"
                        placeholder="https://example.feishu.cn/docx/..."
                        value={emptyUrl}
                        disabled={entry.feishuBusy}
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
                          setEmptyUrl(e.target.value);
                          if (emptyUrlErr) setEmptyUrlErr('');
                        }}
                        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                            e.preventDefault();
                            void handleEmptyBind();
                          }
                        }}
                      />
                      {emptyUrlErr ? <div className="nf-err" role="alert">{emptyUrlErr}</div> : null}
                      <div className="nf-row-end">
                        <button
                          type="button"
                          className="btn sm"
                          data-testid="note-empty-bind-btn"
                          disabled={entry.feishuBusy || !emptyUrl.trim()}
                          onClick={() => void handleEmptyBind()}
                        >
                          <Link2 strokeWidth={1.6} aria-hidden="true" />
                          <span>{entry.feishuBusy ? '关联中…' : '关联已有文档'}</span>
                        </button>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {entry.feishuError ? (
                <div className="nf-err" role="alert">{entry.feishuError}</div>
              ) : null}

              {stashed.length > 0 ? (
                <div className="nr-stash-box" data-testid="note-stashed-list">
                  <div className="nr-stash-head">
                    <span>已暂存 {stashed.length} 条摘录（创建或关联文档后自动带入）</span>
                  </div>
                  <ul className="nr-stash-ul">
                    {stashed.map((item: StashedFeishuExcerpt) => (
                      <li key={item.id} className="nr-stash-item" data-stash-status={item.status ?? 'pending'}>
                        <span className="nr-stash-tx">{item.heading ? `${item.heading} · ` : ''}{item.excerpt}</span>
                        {item.status === 'failed' || item.status === 'uncertain' ? (
                          <span className={`nr-stash-st short is-${item.status}`}>
                            {item.status === 'uncertain' ? '待确认' : '未带入'}
                          </span>
                        ) : null}
                        <button
                          type="button"
                          className="nr-ic-btn"
                          aria-label="移除这条暂存摘录"
                          onClick={() => removeStashedExcerpt(scope, activeKey, item.id)}
                        >
                          <Trash2 strokeWidth={1.6} aria-hidden="true" />
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {legacyDraft ? (
                <div className="nr-legacy-box nr-legacy-draft-box" data-testid="note-legacy-draft">
                  <div className="nr-legacy-head-row">
                    <span className="nr-legacy-head">本机未同步草稿</span>
                    <div className="nr-legacy-acts">
                      <button
                        type="button"
                        className="btn sm"
                        data-testid="note-legacy-draft-copy"
                        onClick={handleCopyLegacyDraft}
                      >
                        <Copy strokeWidth={1.6} aria-hidden="true" />
                        <span>复制</span>
                      </button>
                      {!activeReadOnly && entry.feishuReady !== false ? (
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-legacy-draft-migrate"
                          disabled={entry.feishuBusy || migratingDraft}
                          onClick={() => void handleMigrateLegacyDraft()}
                        >
                          <FilePlus2 strokeWidth={1.6} aria-hidden="true" />
                          <span>{migratingDraft ? '迁入中…' : '一键迁入'}</span>
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className="btn sm"
                        data-testid="note-legacy-draft-discard"
                        disabled={migratingDraft}
                        onClick={() => void handleDiscardLegacyDraft()}
                      >
                        <Trash2 strokeWidth={1.6} aria-hidden="true" />
                        <span>丢弃</span>
                      </button>
                    </div>
                  </div>
                  <p className="nf-hint">
                    检测到升级前尚未同步到服务端的旧本地草稿，可先复制、一键迁入新飞书文档或丢弃清理。
                  </p>
                  <div className="nr-legacy-md">
                    <NoteExcerptCtx.Provider value={null}>
                      <Md body={legacyDraft.markdown} />
                    </NoteExcerptCtx.Provider>
                  </div>
                </div>
              ) : null}

              {hasLegacyMarkdown ? (
                <div className="nr-legacy-box" data-testid="note-legacy-preview">
                  <div className="nr-legacy-head">旧版本地笔记（只读预览）</div>
                  <div className="nr-legacy-md">
                    <NoteExcerptCtx.Provider value={null}>
                      <Md body={entry.legacyMarkdown} />
                    </NoteExcerptCtx.Provider>
                  </div>
                </div>
              ) : null}
            </div>
          ) : (
            <>
              {stashed.length > 0 ? (() => {
                const uncertainCount: number = stashed.filter((x: StashedFeishuExcerpt) => x.status === 'uncertain').length;
                const retryableCount: number = stashed.length - uncertainCount;
                return (
                  <div className="nr-bound-stash" data-testid="note-bound-stashed-bar" role="region" aria-label="未带入的暂存摘录">
                    <div className="nr-bound-stash-head">
                      <span className="nr-bound-stash-ttl">
                        {stashed.length} 条暂存未带入
                        {uncertainCount > 0 ? `（含 ${uncertainCount} 条待确认）` : ''}
                      </span>
                      <div className="nr-stash-acts">
                        {retryableCount > 0 && !activeReadOnly ? (
                          <button
                            type="button"
                            className="btn sm pri"
                            data-testid="note-stash-retry-all"
                            disabled={retryingStash || entry.feishuBusy}
                            onClick={() => void handleRetryStashed()}
                          >
                            <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                            <span>{retryingStash ? '重试中…' : '重试未带入'}</span>
                          </button>
                        ) : null}
                        <button
                          type="button"
                          className="btn sm"
                          data-testid="note-stash-discard-all"
                          disabled={retryingStash}
                          onClick={() => clearStashedExcerpts(scope, activeKey)}
                        >
                          <span>全部丢弃</span>
                        </button>
                      </div>
                    </div>
                    <ul className="nr-stash-ul">
                      {stashed.map((item: StashedFeishuExcerpt) => {
                        const st = item.status ?? 'pending';
                        const isUncertain: boolean = st === 'uncertain';
                        return (
                          <li key={item.id} className="nr-stash-item is-bound" data-testid="note-bound-stash-item" data-stash-status={st}>
                            <div className="nr-stash-meta">
                              <div className="nr-stash-line">
                                <span className={`nr-stash-st short is-${st}`}>
                                  {isUncertain ? '待确认' : st === 'failed' ? '未带入' : '待带入'}
                                </span>
                                <span className="nr-stash-tx">{item.heading ? `${item.heading} · ` : ''}{item.excerpt}</span>
                              </div>
                              {isUncertain ? (
                                <span className="nf-hint">等待超时可能已写入，请先去飞书核对再决定重试或丢弃</span>
                              ) : item.lastError ? (
                                <span className="nf-hint">{item.lastError}</span>
                              ) : null}
                            </div>
                            <div className="nr-stash-acts">
                              {!activeReadOnly ? (
                                <button
                                  type="button"
                                  className="btn sm"
                                  data-testid={isUncertain ? 'note-stash-item-retry-uncertain' : 'note-stash-item-retry'}
                                  disabled={retryingStash || entry.feishuBusy}
                                  onClick={() => void handleRetryStashed(item.id, isUncertain)}
                                >
                                  <span>{isUncertain ? '仍要重试' : '重试'}</span>
                                </button>
                              ) : null}
                              <button
                                type="button"
                                className="nr-ic-btn"
                                data-testid="note-stash-item-discard"
                                aria-label="丢弃这条暂存摘录"
                                title="丢弃"
                                disabled={retryingStash}
                                onClick={() => removeStashedExcerpt(scope, activeKey, item.id)}
                              >
                                <Trash2 strokeWidth={1.6} aria-hidden="true" />
                              </button>
                            </div>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                );
              })() : null}

              {viewMode === 'edit' ? (
                <div className="nr-edit-wrap" data-testid="note-edit-view">
                  <div className="nr-subbar">
                    <span className="nr-subbar-ttl" title={docDisplayTitle}>{docDisplayTitle}</span>
                    <div className="nr-subbar-r">
                      {safeDocUrl ? (
                        <a
                          className="nr-subbar-link short"
                          href={safeDocUrl}
                          target="_blank"
                          rel="noreferrer"
                          data-testid="note-edit-open-external"
                        >
                          <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                          <span>去飞书打开</span>
                        </a>
                      ) : null}
                    </div>
                  </div>
                  {validFeishuDoc?.ok ? (
                    <>
                      {fallbackClosedUrl !== validFeishuDoc.url && (safariNow || (iframeSlow && !iframeLoaded)) ? (
                        <div className="nr-fallback-bar" role="note" data-testid="note-iframe-fallback">
                          <span>
                            {safariNow
                              ? 'Safari 可能拦截内嵌飞书登录态，建议切至精读视图或去飞书新标签编辑。'
                              : '飞书文档加载较慢或受浏览器 Cookie 限制，可切至精读视图或去飞书打开。'}
                          </span>
                          <div className="nr-fallback-acts">
                            <button
                              type="button"
                              className="btn sm pri"
                              data-testid="note-switch-to-read"
                              onClick={() => handleSwitchView('read')}
                            >
                              切至精读视图
                            </button>
                            <a className="btn sm" href={validFeishuDoc.url} target="_blank" rel="noreferrer">
                              去飞书打开
                            </a>
                            <button
                              type="button"
                              className="nr-ic-btn"
                              aria-label="关闭提示"
                              title="关闭提示"
                              data-testid="note-iframe-fallback-close"
                              onClick={() => setFallbackClosedUrl(validFeishuDoc.url)}
                            >
                              <X strokeWidth={1.6} aria-hidden="true" />
                            </button>
                          </div>
                        </div>
                      ) : null}
                      <iframe
                        key={validFeishuDoc.url}
                        src={validFeishuDoc.url}
                        title={docDisplayTitle}
                        className="nr-iframe"
                        data-testid="note-feishu-iframe"
                        sandbox={FEISHU_IFRAME_SANDBOX}
                        referrerPolicy="no-referrer"
                        allow={buildFeishuIframeAllow(validFeishuDoc.origin)}
                        onLoad={() => {
                          setIframeLoaded(true);
                          setIframeSlow(false);
                        }}
                      />
                    </>
                  ) : (
                    <div className="nr-empty-wrap" data-testid="note-iframe-blocked">
                      <div className="nr-state-card is-err" role="alert">
                        <p className="nr-state-tx">
                          {validFeishuDoc && validFeishuDoc.ok === false
                            ? `已拦截内嵌展示：${validFeishuDoc.error}`
                            : '当前关联的飞书文档地址无效，已拦截内嵌展示。'}
                        </p>
                        <div className="nr-state-acts">
                          <button
                            type="button"
                            className="btn sm pri"
                            onClick={() => handleSwitchView('read')}
                          >
                            切至精读视图
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <div className="nr-read-wrap" data-testid="note-read-view">
                  <div className="nr-subbar" data-testid="note-read-toolbar">
                    <div className="nr-subbar-l">
                      {headings.length > 0 ? (
                        <div className="nr-toc-wrap">
                          <button
                            ref={tocBtnRef}
                            type="button"
                            className={`nr-subbar-btn short${tocOpen ? ' is-on' : ''}`}
                            data-testid="note-toc-toggle"
                            aria-expanded={tocOpen}
                            aria-haspopup="menu"
                            onClick={() => setTocOpen((v: boolean) => !v)}
                          >
                            <ListTree strokeWidth={1.6} aria-hidden="true" />
                            <span>目录 ({headings.length})</span>
                          </button>
                          {tocOpen ? (
                            <div
                              ref={tocPopRef}
                              className="nr-toc-pop"
                              role="menu"
                              aria-label="文档目录"
                              data-testid="note-toc-popover"
                            >
                              {headings.map((h: MarkdownHeading) => (
                                <button
                                  key={`${h.index}:${h.text}`}
                                  type="button"
                                  role="menuitem"
                                  className={`nr-toc-item lv-${h.level}`}
                                  data-testid="note-toc-item"
                                  onClick={() => handleJumpHeading(h)}
                                >
                                  {h.text}
                                </button>
                              ))}
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                      <span className="nr-subbar-meta">
                        {cachedDoc?.view?.fetched_at
                          ? `读取于 ${shortTime(cachedDoc.view.fetched_at)}`
                          : cachedDoc?.view?.revision_id !== undefined
                            ? `v${cachedDoc.view.revision_id}`
                            : docDisplayTitle}
                      </span>
                    </div>
                    <div className="nr-subbar-r">
                      <button
                        type="button"
                        className="nr-subbar-btn short"
                        data-testid="note-read-refresh"
                        disabled={entry.viewLoading}
                        onClick={() => void fetchFeishuDocView(scope, activeKey, qc, { force: true, docToken })}
                      >
                        <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                        <span>{entry.viewLoading ? '刷新中…' : '刷新'}</span>
                      </button>
                      {safeDocUrl ? (
                        <a
                          className="nr-subbar-link short"
                          href={safeDocUrl}
                          target="_blank"
                          rel="noreferrer"
                          data-testid="note-read-open-external"
                        >
                          <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                          <span>飞书打开</span>
                        </a>
                      ) : null}
                    </div>
                  </div>

                  {cachedDoc?.view?.truncated ? (
                    <div className="nr-notice" role="note" data-testid="note-read-truncated">
                      文档内容较长，精读视图展示前段内容；查看全文请切至「编辑」或去飞书打开。
                    </div>
                  ) : null}

                  {aiEditText ? (
                    <div className="nr-aiedit-bar" role="dialog" aria-label="让 AI 修改选中片段" data-testid="note-ai-edit-dialog" data-note-ui="1">
                      <div className="nr-aiedit-head">
                        <Sparkles strokeWidth={1.6} aria-hidden="true" />
                        <span>让 AI 改这段</span>
                        <button
                          type="button"
                          className="nr-ic-btn"
                          aria-label="取消改写"
                          onClick={() => {
                            setAiEditText('');
                            setAiEditInst('');
                          }}
                        >
                          <X strokeWidth={1.6} aria-hidden="true" />
                        </button>
                      </div>
                      <blockquote className="nr-aiedit-quote">{aiEditText}</blockquote>
                      <div className="nr-aiedit-row">
                        <input
                          ref={aiInputRef}
                          type="text"
                          className="nf-input"
                          data-testid="note-ai-edit-input"
                          placeholder="输入修改要求，例如：精简成三条结论…"
                          value={aiEditInst}
                          disabled={aiEditSending}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setAiEditInst(e.target.value)}
                          onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                            if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                              e.preventDefault();
                              void handleSubmitAiEdit();
                            }
                          }}
                        />
                        {targetOptions.length > 1 && activeAiTarget ? (
                          <select
                            className="nr-target-sel"
                            aria-label="选择执行修改的对象"
                            data-testid="note-ai-edit-target"
                            value={activeAiTarget.kind}
                            onChange={(e: React.ChangeEvent<HTMLSelectElement>) => setAiEditTargetKind(e.target.value as NoteSendTargetKind)}
                          >
                            {targetOptions.map((opt: NoteSendTargetOption) => (
                              <option key={opt.kind} value={opt.kind}>{opt.shortLabel}</option>
                            ))}
                          </select>
                        ) : null}
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-ai-edit-submit"
                          disabled={aiEditSending || !aiEditInst.trim() || !activeAiTarget}
                          onClick={() => void handleSubmitAiEdit()}
                        >
                          <Send strokeWidth={1.6} aria-hidden="true" />
                          <span>{aiEditSending ? '发送中…' : '发送'}</span>
                        </button>
                      </div>
                    </div>
                  ) : null}

                  <div
                    ref={readScrollRef}
                    className="nr-read-scroll"
                    data-testid="note-read-body"
                  >
                    {entry.viewLoading && !cachedDoc?.view ? (
                      <div className="nr-state-card" role="status">正在拉取飞书精读正文…</div>
                    ) : entry.viewError && !cachedDoc?.view ? (
                      <div className="nr-state-card is-err" role="alert" data-testid="note-read-error">
                        <p className="nr-state-tx">{entry.viewError}</p>
                        {looksLikeFeishuAuthErr(entry.viewError) ? (
                          <div className="nf-cmd-box">
                            <code className="nf-cmd">{loginCmd}</code>
                            <button type="button" className="nf-copy-btn" onClick={handleCopyLoginCmd}>
                              {copiedCmd ? <Check strokeWidth={1.7} aria-hidden="true" /> : <Copy strokeWidth={1.6} aria-hidden="true" />}
                              <span>{copiedCmd ? '已复制' : '复制'}</span>
                            </button>
                          </div>
                        ) : null}
                        <div className="nr-state-acts">
                          <button
                            type="button"
                            className="btn sm pri"
                            onClick={() => void fetchFeishuDocView(scope, activeKey, qc, { force: true, docToken })}
                          >
                            重新读取
                          </button>
                          {safeDocUrl ? (
                            <a className="btn sm" href={safeDocUrl} target="_blank" rel="noreferrer">
                              去飞书打开
                            </a>
                          ) : null}
                        </div>
                      </div>
                    ) : cachedDoc?.view ? (
                      <article className="nr-read-article">
                        <NoteExcerptCtx.Provider value={null}>
                          <Md body={cachedDoc.view.markdown} />
                        </NoteExcerptCtx.Provider>
                      </article>
                    ) : (
                      <div className="nr-state-card">文档正文为空，可切至「编辑」视图开始记录。</div>
                    )}
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        {feishu ? (
          <NoteCommentsOverlay
            open={commentsOpen}
            onClose={() => setCommentsOpen(false)}
            docTitle={docDisplayTitle}
            docUrl={safeDocUrl}
            comments={cachedDoc?.comments}
            loading={entry.commentsLoading}
            error={entry.commentsError}
            loginHint={entry.feishuHint}
            composerReadOnly={!canInsertComposer}
            targetOptions={targetOptions}
            project={project}
            launchData={launchData}
            onRefresh={() => void fetchFeishuDocComments(scope, activeKey, qc, { force: true, docToken })}
            onInsertComposer={canInsertComposer ? insertIntoComposer : undefined}
            onNavigateTopic={onNavigateTopic}
          />
        ) : null}
      </div>

      {readSel && viewMode === 'read' && !commentsOpen
        ? createPortal(
            <SelectionToolbar
              selection={readSel}
              className="nr-read-selbar"
              ariaLabel="精读划词操作"
              testId="note-read-selbar"
              actions={([
                ...(canInsertComposer
                  ? [{
                      id: 'add-ctx',
                      label: '加为上下文',
                      icon: <CornerDownLeft strokeWidth={1.6} aria-hidden="true" />,
                      onClick: handleReadAddCtx,
                      primary: true,
                      testId: 'note-read-add-ctx',
                    }]
                  : []),
                ...(!activeReadOnly && targetOptions.length > 0
                  ? [{
                      id: 'ai-edit',
                      label: '让 AI 改这段',
                      icon: <Sparkles strokeWidth={1.6} aria-hidden="true" />,
                      onClick: handleReadOpenAiEdit,
                      testId: 'note-read-ai-edit',
                    }]
                  : []),
                {
                  id: 'copy',
                  label: '复制',
                  icon: <Copy strokeWidth={1.6} aria-hidden="true" />,
                  onClick: handleReadCopy,
                  testId: 'note-read-copy',
                },
              ] satisfies SelectionToolbarAction[])}
            />,
            portalRoot(),
          )
        : null}
    </div>
  );
};
