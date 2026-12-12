/**
 * 内置网页签页面（方案 A：桌面顶部双层定锚，手机 390 纯净全屏）：
 * - 桌面顶栏 36px（后退/前进/刷新、可编辑网址胶囊 + 连接微胶囊 + 交给当前话题菜单），
 *   仅在「它在操作 / 请你接手 / 你在操作」三态展开 38px 语义驾驶带，「你在看」态不占额外垂直空间；
 * - 双通道自适应：桌面先探测 http://127.0.0.1:<port>/hello，通则直连 ws://127.0.0.1:<port>/live?ticket=...
 *   二进制 JPEG 逐帧 ack；不通则退回「看进度」档并每 30 秒发 browser_op watch 续约与拉取鉴权缩略帧；
 * - 支持四态锁（agent 透明防误触层 + Esc 接管）、附言交还、交给当前话题放入草稿不自动发送、
 *   以及手机端 50px 页头、单指按帧换算点击、44px+ 底控条与 16px 整段中文输入抽屉。
 */
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  ArrowLeft,
  ArrowRight,
  Camera,
  Check,
  ChevronDown,
  Copy,
  FileText,
  Globe,
  Hand,
  Keyboard,
  Lock,
  RefreshCw,
  RotateCw,
  Send,
  TextSelect,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  BrowserControl,
  BrowserOpPayload,
  BrowserRequest,
  BrowserSession,
  SnapshotTopic,
} from '@shared/api.interface';
import { fetchBrowserFrameBlob, postOutbox } from '@client/src/api/workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import {
  BROWSER_KEY,
  clearBrowserLiveOverride,
  registerBrowserViewer,
  setBrowserLiveOverride,
  updateBrowserViewerTier,
  useBrowser,
} from '@client/src/hooks/use-browser';
import { usePaneActive, usePaneTier, type PaneTier } from '@client/src/lib/keepAlive';
import { Menu, MenuContent, MenuItem, MenuTrigger } from '@/components/ui/menu';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { TopicBadge } from './RoleAvatar';
import { topicIndex } from './look.gen';
import { addDraftFiles } from './attachments';
import { dispatchNoteComposerInsert } from './noteStore';
import { usePaneLocation, usePaneNavigate } from './PaneContext';
import { backStep } from './pageMotion';
import { sendOp } from './sendOp';
import { patchBrowserTabMeta } from './splitLayout';
import { isEditableElement, isInModalOverlay } from './workTabs';
import {
  connTierMeta,
  describeBrowserControl,
  formatBrowserHandoverText,
  liveReconnectDelayMs,
  mapClientPointToBrowserCss,
  mapKeyboardEventToBrowserInput,
  normalizeNavUrl,
  pickUsableTicket,
  resolveSshCommand,
  shouldEscTakeover,
  splitBrowserUrl,
  type BrowserConnTier,
  type BrowserPageSize,
  type ParsedLiveFrame,
} from './browserModel';
import {
  BrowserLiveConnection,
  probeLiveHello,
  type LiveStatePush,
} from './browserTransport';
import { Sheet } from './m/Sheet';

type BrowserInputEvent = NonNullable<BrowserOpPayload['events']>[number];

const WATCH_RENEW_MS = 28_000;
const LIVE_WHEEL_COALESCE_MS = 64;
const PROGRESS_WHEEL_COALESCE_MS = 300;
const WATCH_WHEEL_NUDGE_THROTTLE_MS = 2_400;
const RELEASE_LOCK_FALLBACK_MS = 6_000;
const GUIDE_DISMISSED_KEY = 'covey.browserGuideDismissed.v1';

function makeOpId(prefix: string): string {
  const c = typeof globalThis !== 'undefined'
    ? (globalThis as { crypto?: { randomUUID?: () => string } }).crypto
    : undefined;
  if (c?.randomUUID) return `${prefix}-${c.randomUUID()}`;
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function browserKeyFromPath(pathname: string): string {
  const m: RegExpMatchArray | null = /^\/browser\/([^/]+)$/u.exec(pathname);
  if (!m) return '';
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return '';
  }
}

async function drawBlobToCanvas(
  canvas: HTMLCanvasElement,
  blob: Blob,
): Promise<{ width: number; height: number } | null> {
  const ctx: CanvasRenderingContext2D | null = canvas.getContext('2d');
  if (!ctx) return null;
  if (typeof createImageBitmap === 'function') {
    const bm: ImageBitmap = await createImageBitmap(blob);
    try {
      if (canvas.width !== bm.width || canvas.height !== bm.height) {
        canvas.width = bm.width;
        canvas.height = bm.height;
      }
      ctx.drawImage(bm, 0, 0);
      return { width: bm.width, height: bm.height };
    } finally {
      bm.close();
    }
  }
  const url: string = URL.createObjectURL(blob);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error('画面解码失败'));
      el.src = url;
    });
    const w: number = img.naturalWidth || 1280;
    const h: number = img.naturalHeight || 800;
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    ctx.drawImage(img, 0, 0);
    return { width: w, height: h };
  } finally {
    URL.revokeObjectURL(url);
  }
}

function readGuideDismissed(): boolean {
  try {
    return typeof window !== 'undefined' && window.sessionStorage.getItem(GUIDE_DISMISSED_KEY) === '1';
  } catch {
    return false;
  }
}

function saveGuideDismissed(): void {
  try {
    if (typeof window !== 'undefined') window.sessionStorage.setItem(GUIDE_DISMISSED_KEY, '1');
  } catch {
    /* 隐私模式静默忽略 */
  }
}

export const BrowserTabPage: React.FC = () => {
  const loc = usePaneLocation();
  const nav = usePaneNavigate();
  const paneActive: boolean = usePaneActive();
  const paneTier: PaneTier = usePaneTier();
  const paneFocused: boolean = paneActive && paneTier === 'focused';
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const viewerId: string = useId();

  const topicKey: string = useMemo(() => browserKeyFromPath(loc.pathname), [loc.pathname]);
  const snapQuery = useSnapshot();
  const topic: SnapshotTopic | undefined = useMemo(
    () => snapQuery.data?.topics.find((t: SnapshotTopic) => t.key === topicKey),
    [snapQuery.data?.topics, topicKey],
  );
  const browserQuery = useBrowser(true);
  const browserData = browserQuery.data?.data ?? null;
  const liveInfo = browserData?.live ?? null;
  const session: BrowserSession | null = useMemo(
    () => browserData?.sessions.find((s: BrowserSession) => s.topic_key === topicKey) ?? null,
    [browserData?.sessions, topicKey],
  );

  // 连接状态与直连实时推送覆盖态（无活跃会话时保持 progress，避免按 probing 2 秒空拉）
  const [connTier, setConnTier] = useState<BrowserConnTier>('progress');
  const [liveRttMs, setLiveRttMs] = useState<number | null>(null);
  const [helloReachable, setHelloReachable] = useState<boolean | null>(null);
  const [probeSeq, setProbeSeq] = useState<number>(0);
  const [reconnectSeq, setReconnectSeq] = useState<number>(0);
  const [livePush, setLivePush] = useState<LiveStatePush | null>(null);
  const [hasFrame, setHasFrame] = useState<boolean>(false);

  // 交互 UI 状态
  const [editingUrl, setEditingUrl] = useState<boolean>(false);
  const [urlDraft, setUrlDraft] = useState<string>('');
  const [releaseNote, setReleaseNote] = useState<string>('');
  const [busyAction, setBusyAction] = useState<string>('');
  const [connPopOpen, setConnPopOpen] = useState<boolean>(false);
  const [handMenuOpen, setHandMenuOpen] = useState<boolean>(false);
  const [guideDismissed, setGuideDismissed] = useState<boolean>(() => readGuideDismissed());
  const [nudgeVisible, setNudgeVisible] = useState<boolean>(false);
  const [nudgeText, setNudgeText] = useState<string>('');
  const [tapRipple, setTapRipple] = useState<{ id: number; x: number; y: number } | null>(null);
  const [mobileInputOpen, setMobileInputOpen] = useState<boolean>(false);
  const [mobileText, setMobileText] = useState<string>('');
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);

  // DOM 与连接引用
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imeInputRef = useRef<HTMLInputElement | null>(null);
  const urlInputRef = useRef<HTMLInputElement | null>(null);
  const connRef = useRef<BrowserLiveConnection | null>(null);
  const pageSizeRef = useRef<BrowserPageSize>({ w: 1280, h: 800 });
  const consumedTicketsRef = useRef<Set<string>>(new Set());
  const renewedTicketRef = useRef<{ ticket: string; expiresAt: number } | null>(null);
  const lastFrameIdRef = useRef<string>('');
  const nudgeTimerRef = useRef<number>(0);
  const lastWatchWheelNudgeAtRef = useRef<number>(0);
  const rippleTimerRef = useRef<number>(0);
  const wsRetryTimerRef = useRef<number>(0);
  const wsRetryCountRef = useRef<number>(0);
  const wheelAccRef = useRef<{ dx: number; dy: number; x: number; y: number; timer: number }>({
    dx: 0,
    dy: 0,
    x: 0,
    y: 0,
    timer: 0,
  });
  const controlRef = useRef<BrowserControl>('watching');
  const actionLockRef = useRef<boolean>(false);
  const releaseLockFromRef = useRef<BrowserControl | null>(null);
  const releaseLockTimerRef = useRef<number>(0);
  const mobileSendLockRef = useRef<boolean>(false);
  const composingRef = useRef<boolean>(false);
  const pendingSelectionRef = useRef<((text: string) => void) | null>(null);
  const touchStartRef = useRef<{ x: number; y: number; at: number } | null>(null);
  const lastTouchActionAtRef = useRef<number>(0);

  const topicNumber: number | null = topic?.number ?? null;
  const topicLabel: string = topicNumber
    ? `T${topicNumber}`
    : (topic?.title?.trim().slice(0, 12) || '当前话题');
  const topicColorIdx: number = topicIndex(topicNumber);

  // 合并直连实时推送与同步快照
  const hasSession: boolean = Boolean(session);
  const control: BrowserControl = livePush?.control ?? session?.control ?? 'watching';
  controlRef.current = control;
  const currentUrl: string = (livePush?.url || session?.url || '').trim();
  const currentTitle: string = (livePush?.title || session?.title || '').trim();
  const activeRequests: BrowserRequest[] = livePush ? livePush.requests : (session?.requests ?? []);
  const activeRequest: BrowserRequest | null = livePush ? livePush.request : (session?.request ?? null);
  const warned: boolean = livePush ? livePush.warned : Boolean(session?.warned);
  const returnsIn: number | null = livePush ? livePush.returnsIn : (session?.returns_in ?? null);

  const urlParts = useMemo(() => splitBrowserUrl(currentUrl), [currentUrl]);
  const controlCopy = useMemo(
    () => describeBrowserControl(control, topicLabel, activeRequest, {
      title: currentTitle,
      warned,
      returnsIn,
    }),
    [control, topicLabel, activeRequest, currentTitle, warned, returnsIn],
  );
  const effectiveTier: BrowserConnTier = desktop ? connTier : 'progress';
  const connCopy = useMemo(() => connTierMeta(effectiveTier, liveRttMs), [effectiveTier, liveRttMs]);
  const sshCommand: string = useMemo(() => resolveSshCommand(liveInfo), [liveInfo]);

  const clearPendingWheel = useCallback(() => {
    const acc = wheelAccRef.current;
    if (acc.timer) {
      window.clearTimeout(acc.timer);
      acc.timer = 0;
    }
    acc.dx = 0;
    acc.dy = 0;
  }, []);

  const clearReleaseLock = useCallback(() => {
    if (releaseLockTimerRef.current) {
      window.clearTimeout(releaseLockTimerRef.current);
      releaseLockTimerRef.current = 0;
    }
    if (releaseLockFromRef.current !== null) {
      releaseLockFromRef.current = null;
      actionLockRef.current = false;
      setBusyAction((cur) => (cur === 'release-wait' ? '' : cur));
    }
  }, []);

  // 登记当前视图，按档位与会话就绪态控制全局 /api/browser 轮询频率
  useEffect(() => {
    if (!paneActive || !topicKey) return undefined;
    return registerBrowserViewer(viewerId, effectiveTier, hasSession);
  }, [paneActive, topicKey, viewerId, effectiveTier, hasSession]);

  useEffect(() => {
    if (!paneActive || !topicKey) return;
    updateBrowserViewerTier(viewerId, effectiveTier, hasSession);
  }, [paneActive, topicKey, viewerId, effectiveTier, hasSession]);

  // 交还后锁住按钮直到远端状态真的切离 human，避免二次空附言冲掉已提交附言
  useEffect(() => {
    if (releaseLockFromRef.current !== null && control !== releaseLockFromRef.current) {
      clearReleaseLock();
    }
  }, [control, clearReleaseLock]);

  // 离开操作态或窗格失活时清空尚未发出的滚轮合并缓存；进入操作态时立即收起提示胶囊
  useEffect(() => {
    if (!paneActive || control !== 'human') clearPendingWheel();
    if (control === 'human') setNudgeVisible(false);
  }, [paneActive, control, clearPendingWheel]);

  // 切话题时复位一次性状态
  useEffect(() => {
    setLivePush(null);
    setHasFrame(false);
    setReleaseNote('');
    setEditingUrl(false);
    setNudgeVisible(false);
    setNudgeText('');
    lastWatchWheelNudgeAtRef.current = 0;
    lastFrameIdRef.current = '';
    renewedTicketRef.current = null;
    consumedTicketsRef.current.clear();
    wsRetryCountRef.current = 0;
    mobileSendLockRef.current = false;
    actionLockRef.current = false;
    clearReleaseLock();
    clearPendingWheel();
    setBusyAction('');
  }, [topicKey, clearReleaseLock, clearPendingWheel]);

  // 把有效状态同步到全局细粒度 store（侧栏小地球与 PaneTabBar 标签头实时响应）
  useEffect(() => {
    if (!topicKey || !session) return;
    setBrowserLiveOverride(topicKey, {
      control,
      drive: livePush?.drive ?? session.drive,
      url: currentUrl,
      title: currentTitle,
      requests: activeRequests,
      request: activeRequest,
      warned,
      returnsIn,
      connTier: effectiveTier,
    });
    const tabTitle: string = currentTitle || (urlParts.empty ? '' : urlParts.host);
    patchBrowserTabMeta(topicKey, {
      ...(tabTitle ? { title: tabTitle } : {}),
      browser: {
        url: currentUrl,
        controlMode: control === 'agent' ? 'cua' : 'human',
        boundTopicKey: topicKey,
        control,
        connTier: effectiveTier === 'probing' ? 'progress' : effectiveTier,
      },
    });
  }, [topicKey, session, control, livePush?.drive, currentUrl, currentTitle, activeRequests, activeRequest, warned, returnsIn, effectiveTier, urlParts.empty, urlParts.host]);

  useEffect(() => () => {
    if (topicKey) clearBrowserLiveOverride(topicKey);
    if (nudgeTimerRef.current) window.clearTimeout(nudgeTimerRef.current);
    if (rippleTimerRef.current) window.clearTimeout(rippleTimerRef.current);
    if (releaseLockTimerRef.current) window.clearTimeout(releaseLockTimerRef.current);
    clearPendingWheel();
  }, [topicKey, clearPendingWheel]);

  // 1. 桌面端探测开发机回环 /hello（手机恒定走看进度档，不探测 127.0.0.1；无会话时不挂 probing）
  useEffect(() => {
    if (!desktop) {
      setHelloReachable(false);
      setConnTier('progress');
      return undefined;
    }
    if (!paneActive || !session) {
      setConnTier((prev) => (prev === 'probing' ? 'progress' : prev));
      return undefined;
    }
    const port: number = liveInfo?.on ? (liveInfo.port || 0) : 0;
    if (port <= 0) {
      setHelloReachable(false);
      setConnTier('unconfigured');
      return undefined;
    }
    let alive = true;
    const ctrl = new AbortController();
    setConnTier((prev) => (prev === 'live' ? prev : 'probing'));
    void probeLiveHello(port, { signal: ctrl.signal }).then((res) => {
      if (!alive) return;
      if (res.reachable) {
        setHelloReachable(true);
        setLiveRttMs(res.rttMs);
        setConnTier((prev) => (prev === 'live' ? 'live' : 'progress'));
      } else {
        setHelloReachable(false);
        setConnTier('unconfigured');
      }
    });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [desktop, paneActive, Boolean(session), liveInfo?.on, liveInfo?.port, probeSeq]);

  // 2a. 生命周期收口：切话题、窗格失活、端口变动或卸载时才关闭既有直连 WS，避免 /api/browser 轮换 ticket 时误断健康连接
  useEffect(() => {
    const closeActive = (): void => {
      if (wsRetryTimerRef.current) {
        window.clearTimeout(wsRetryTimerRef.current);
        wsRetryTimerRef.current = 0;
      }
      if (connRef.current) {
        connRef.current.close();
        connRef.current = null;
      }
    };
    if (!desktop || !paneActive || !session || helloReachable !== true || !liveInfo?.on || !liveInfo.port) {
      closeActive();
    }
    return closeActive;
  }, [desktop, paneActive, topicKey, Boolean(session), helloReachable, liveInfo?.on, liveInfo?.port]);

  // 2b. 空闲建连：仅在当前没有活跃 WS 且拿到未消费的新令牌时发起 ws://127.0.0.1:<port>/live?ticket=...
  useEffect(() => {
    if (!desktop || !paneActive || !session || helloReachable !== true || !liveInfo?.on || !liveInfo.port) {
      return;
    }
    if (connRef.current) return;

    const nowSec: number = Math.floor(Date.now() / 1000);
    const ticket: string | null = pickUsableTicket({
      renewedTicket: renewedTicketRef.current?.ticket,
      renewedExpiresAt: renewedTicketRef.current?.expiresAt,
      sessionTicket: session.ticket,
      sessionExpiresAt: session.ticket_expires_at,
      consumedTickets: consumedTicketsRef.current,
      nowSec,
    });
    if (!ticket) return;

    consumedTicketsRef.current.add(ticket);
    if (renewedTicketRef.current?.ticket === ticket) {
      renewedTicketRef.current = null;
    }

    const conn = new BrowserLiveConnection(liveInfo.port, ticket, {
      onOpen: (rttMs: number) => {
        wsRetryCountRef.current = 0;
        setConnTier('live');
        setLiveRttMs(rttMs);
      },
      onFrame: async (frame: ParsedLiveFrame) => {
        const canvas: HTMLCanvasElement | null = canvasRef.current;
        if (!canvas) return;
        const copy = new Uint8Array(frame.jpeg.byteLength);
        copy.set(frame.jpeg);
        const blob = new Blob([copy], { type: 'image/jpeg' });
        const drawn = await drawBlobToCanvas(canvas, blob);
        if (drawn) {
          pageSizeRef.current = { w: frame.w || drawn.width, h: frame.h || drawn.height };
          setHasFrame(true);
        }
      },
      onState: (st: LiveStatePush) => {
        setLivePush(st);
      },
      onTicket: (nextTicket: string, expiresAt: number) => {
        renewedTicketRef.current = { ticket: nextTicket, expiresAt };
      },
      onCopied: (text: string) => {
        if (pendingSelectionRef.current) {
          const resolve = pendingSelectionRef.current;
          pendingSelectionRef.current = null;
          resolve(text);
          return;
        }
        if (text && navigator.clipboard?.writeText) {
          void navigator.clipboard.writeText(text).then(
            () => toast.success('已复制到剪贴板'),
            () => undefined,
          );
        }
      },
      onCommandError: (message: string) => {
        toast.error(message);
      },
      onClose: () => {
        if (connRef.current === conn) {
          connRef.current = null;
        }
        setLivePush(null);
        setConnTier((prev) => (prev === 'unconfigured' ? 'unconfigured' : 'progress'));
        void qc.invalidateQueries({ queryKey: BROWSER_KEY });
        if (wsRetryTimerRef.current) window.clearTimeout(wsRetryTimerRef.current);
        const delayMs: number = liveReconnectDelayMs(wsRetryCountRef.current);
        wsRetryCountRef.current = Math.min(wsRetryCountRef.current + 1, 6);
        wsRetryTimerRef.current = window.setTimeout(() => {
          wsRetryTimerRef.current = 0;
          setReconnectSeq((n) => n + 1);
        }, delayMs);
      },
    });
    connRef.current = conn;
  }, [
    desktop,
    paneActive,
    topicKey,
    Boolean(session),
    helloReachable,
    liveInfo?.on,
    liveInfo?.port,
    session?.ticket,
    session?.ticket_expires_at,
    reconnectSeq,
    qc,
  ]);

  // 3. 看进度降级档：每 28 秒静默续约 watch，并按 frame.image_id 拉取鉴权缩略图绘制到画布
  useEffect(() => {
    if (!paneActive || !topicKey || !session || effectiveTier === 'live') return undefined;
    const sendWatch = (): void => {
      void postOutbox({
        op_id: makeOpId('bw'),
        kind: 'browser_op',
        topic_key: topicKey,
        payload: { action: 'watch' },
      }).catch(() => undefined);
    };
    sendWatch();
    const timer: number = window.setInterval(sendWatch, WATCH_RENEW_MS);
    return () => window.clearInterval(timer);
  }, [paneActive, topicKey, Boolean(session), effectiveTier]);

  useEffect(() => {
    if (!paneActive || effectiveTier === 'live') return undefined;
    const frame = session?.frame;
    if (!frame?.image_id || frame.image_id === lastFrameIdRef.current) return undefined;
    const ctrl = new AbortController();
    let alive = true;
    void fetchBrowserFrameBlob(frame.image_id, ctrl.signal).then(async (blob) => {
      if (!alive || !blob || !canvasRef.current) return;
      const drawn = await drawBlobToCanvas(canvasRef.current, blob);
      if (!alive || !drawn) return;
      lastFrameIdRef.current = frame.image_id;
      pageSizeRef.current = {
        w: frame.w > 0 ? frame.w : drawn.width,
        h: frame.h > 0 ? frame.h : drawn.height,
      };
      setHasFrame(true);
    }).catch(() => undefined);
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [paneActive, effectiveTier, session?.frame?.image_id, session?.frame?.w, session?.frame?.h]);

  // ---------- 统一动作派发（实时档走 WS，看进度档走 browser_op） ----------

  const showNudge = useCallback((customText?: string) => {
    setNudgeText(customText ?? '');
    setNudgeVisible(true);
    if (nudgeTimerRef.current) window.clearTimeout(nudgeTimerRef.current);
    nudgeTimerRef.current = window.setTimeout(() => setNudgeVisible(false), 1800);
  }, []);

  const flashRipple = useCallback((pctX: number, pctY: number) => {
    const id: number = Date.now();
    setTapRipple({ id, x: pctX, y: pctY });
    if (rippleTimerRef.current) window.clearTimeout(rippleTimerRef.current);
    rippleTimerRef.current = window.setTimeout(() => setTapRipple(null), 460);
  }, []);

  const dispatchInputEvents = useCallback(async (
    events: BrowserInputEvent[],
    opts: { takeoverIfWatching?: boolean; silent?: boolean } = {},
  ): Promise<boolean> => {
    if (!topicKey || !session || events.length === 0) return false;
    if (control === 'agent') {
      showNudge();
      return false;
    }
    if (control === 'need_human' && controlCopy.isConfirm) {
      showNudge('请先在上方选择「同意继续」「拒绝」或「我来接管」');
      return false;
    }
    const canAutoTakeover: boolean = control === 'watching' || (control === 'need_human' && !controlCopy.isConfirm);
    const needTakeover: boolean = Boolean(opts.takeoverIfWatching && canAutoTakeover);
    const conn: BrowserLiveConnection | null = connRef.current;
    if (conn?.isOpen) {
      const reply = await conn.sendCommand({
        t: 'input',
        events,
        ...(needTakeover ? { takeover: true } : {}),
      });
      if (!reply.ok && reply.error && !opts.silent) toast.error(reply.error);
      return reply.ok;
    }
    const res = await sendOp({
      op_id: makeOpId('bi'),
      kind: 'browser_op',
      topic_key: topicKey,
      payload: {
        action: 'input',
        events,
        ...(needTakeover ? { takeover: true } : {}),
      },
    }, qc);
    if (res.phase === 'timeout') {
      if (!opts.silent) toast.info(res.message || '操作已发出，正在等待开发机确认');
      return false;
    }
    if (res.phase !== 'done') {
      if (!opts.silent) toast.error(res.message || '网页操作未完成');
      return false;
    }
    return true;
  }, [topicKey, session, control, controlCopy.isConfirm, qc, showNudge]);

  const handleTakeover = useCallback(async () => {
    if (!topicKey || !session || actionLockRef.current || busyAction) return;
    actionLockRef.current = true;
    setBusyAction('takeover');
    try {
      const conn: BrowserLiveConnection | null = connRef.current;
      if (conn?.isOpen) {
        const reply = await conn.sendCommand({ t: 'takeover' });
        if (!reply.ok) toast.error(reply.error || '接管失败');
      } else {
        const res = await sendOp({
          op_id: makeOpId('bt'),
          kind: 'browser_op',
          topic_key: topicKey,
          payload: { action: 'takeover' },
        }, qc);
        if (res.phase === 'timeout') toast.info(res.message || '接管请求已发出，正在等待开发机确认');
        else if (res.phase !== 'done') toast.error(res.message || '接管失败');
      }
      if (desktop) {
        imeInputRef.current?.focus({ preventScroll: true });
      }
    } finally {
      actionLockRef.current = false;
      setBusyAction('');
    }
  }, [topicKey, session, busyAction, qc, desktop]);

  const handleRelease = useCallback(async (overrideNote?: string) => {
    if (!topicKey || !session || actionLockRef.current || releaseLockFromRef.current !== null || busyAction) return;
    const note: string = (overrideNote ?? releaseNote).trim().slice(0, 500);
    const fromControl: BrowserControl = control;
    actionLockRef.current = true;
    setBusyAction('release');
    let holdUntilControlFlip = false;
    try {
      const conn: BrowserLiveConnection | null = connRef.current;
      if (conn?.isOpen) {
        const reply = await conn.sendCommand({
          t: 'release',
          ...(note ? { note } : {}),
        });
        if (!reply.ok) {
          toast.error(reply.error || '交还失败');
          return;
        }
      } else {
        const res = await sendOp({
          op_id: makeOpId('br'),
          kind: 'browser_op',
          topic_key: topicKey,
          payload: { action: 'release', ...(note ? { note } : {}) },
        }, qc);
        if (res.phase === 'timeout') {
          toast.info(res.message || '交还请求已发出，正在等待开发机确认');
          return;
        }
        if (res.phase !== 'done') {
          toast.error(res.message || '交还失败');
          return;
        }
      }
      setReleaseNote('');
      toast.success(note ? '已带附言交还继续' : '已交还继续');
      // 锁住交还按钮直到状态推送切离 human，避免连点带空附言冲掉刚才那句附言
      if (controlRef.current === fromControl) {
        holdUntilControlFlip = true;
        releaseLockFromRef.current = fromControl;
        setBusyAction('release-wait');
        if (releaseLockTimerRef.current) window.clearTimeout(releaseLockTimerRef.current);
        releaseLockTimerRef.current = window.setTimeout(() => {
          clearReleaseLock();
        }, RELEASE_LOCK_FALLBACK_MS);
      }
    } finally {
      if (!holdUntilControlFlip) {
        actionLockRef.current = false;
        setBusyAction('');
      }
    }
  }, [topicKey, session, control, busyAction, releaseNote, qc, clearReleaseLock]);

  const handleAnswer = useCallback(async (decision: 'approve' | 'deny' | 'done') => {
    if (!topicKey || !session || !activeRequest || actionLockRef.current || busyAction) return;
    const note: string = releaseNote.trim().slice(0, 500);
    actionLockRef.current = true;
    setBusyAction(`answer:${decision}`);
    try {
      const conn: BrowserLiveConnection | null = connRef.current;
      if (conn?.isOpen) {
        const reply = await conn.sendCommand({
          t: 'answer',
          request: activeRequest.id,
          decision,
          ...(note ? { note } : {}),
        });
        if (!reply.ok) {
          toast.error(reply.error || '回应失败');
          return;
        }
      } else {
        const res = await sendOp({
          op_id: makeOpId('ba'),
          kind: 'browser_op',
          topic_key: topicKey,
          payload: {
            action: 'answer',
            request: activeRequest.id,
            decision,
            ...(note ? { note } : {}),
          },
        }, qc);
        if (res.phase === 'timeout') {
          toast.info(res.message || '回应已发出，正在等待开发机确认');
          return;
        }
        if (res.phase !== 'done') {
          toast.error(res.message || '回应失败');
          return;
        }
      }
      setReleaseNote('');
    } finally {
      actionLockRef.current = false;
      setBusyAction('');
    }
  }, [topicKey, session, activeRequest, busyAction, releaseNote, qc]);

  // 全局 Esc 接管（仅桌面真正聚焦的网页窗格响应，避开重复键、已被拦截事件、输入法 229、弹层与输入框）
  useEffect(() => {
    if (!desktop || !paneFocused || !session) return undefined;
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.repeat || e.defaultPrevented || e.keyCode === 229) return;
      const ok: boolean = shouldEscTakeover({
        control,
        paneFocused,
        hasOpenPopover: connPopOpen || handMenuOpen || editingUrl,
        editing: isEditableElement(e.target) || isEditableElement(document.activeElement),
        composing: e.isComposing || composingRef.current,
        inModal: isInModalOverlay(e.target, document),
      });
      if (!ok) return;
      e.preventDefault();
      e.stopPropagation();
      void handleTakeover();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [desktop, paneFocused, Boolean(session), control, connPopOpen, handMenuOpen, editingUrl, handleTakeover]);

  // ---------- 导航与网址胶囊编辑 ----------

  const handleNavCommand = useCallback((type: 'back' | 'forward' | 'reload') => {
    void dispatchInputEvents([{ type }], { takeoverIfWatching: true });
  }, [dispatchInputEvents]);

  const startEditUrl = useCallback(() => {
    if (control === 'agent') {
      showNudge();
      return;
    }
    setUrlDraft(currentUrl);
    setEditingUrl(true);
    window.requestAnimationFrame(() => {
      urlInputRef.current?.focus();
      urlInputRef.current?.select();
    });
  }, [control, currentUrl, showNudge]);

  const submitUrl = useCallback((e: React.FormEvent) => {
    e.preventDefault();
    const next: string | null = normalizeNavUrl(urlDraft);
    setEditingUrl(false);
    if (!next) {
      toast.error('请输入有效的 http 或 https 网址');
      return;
    }
    void dispatchInputEvents([{ type: 'go', url: next }], { takeoverIfWatching: true });
  }, [urlDraft, dispatchInputEvents]);

  // ---------- 画布鼠标、滚轮、触控与键盘 / 中文 IME ----------

  const mapPointer = useCallback((clientX: number, clientY: number) => {
    const canvas: HTMLCanvasElement | null = canvasRef.current;
    if (!canvas) return null;
    const rect: DOMRect = canvas.getBoundingClientRect();
    return mapClientPointToBrowserCss(clientX, clientY, rect, pageSizeRef.current);
  }, []);

  const handleCanvasClick = useCallback((e: React.MouseEvent<HTMLCanvasElement>) => {
    if (Date.now() - lastTouchActionAtRef.current < 500) return;
    if (control === 'agent') {
      showNudge();
      return;
    }
    const pt = mapPointer(e.clientX, e.clientY);
    if (!pt || !pt.inside) return;
    if (desktop) {
      imeInputRef.current?.focus({ preventScroll: true });
    }
    flashRipple(pt.pctX, pt.pctY);
    const button: 'left' | 'right' | 'middle' = e.button === 2 ? 'right' : e.button === 1 ? 'middle' : 'left';
    void dispatchInputEvents([{ type: 'click', x: pt.x, y: pt.y, button, count: e.detail >= 2 ? 2 : 1 }], {
      takeoverIfWatching: true,
    });
  }, [control, showNudge, mapPointer, desktop, flashRipple, dispatchInputEvents]);

  const handleCanvasContextMenu = useCallback((e: React.MouseEvent<HTMLCanvasElement>) => {
    e.preventDefault();
    if (control === 'agent') {
      showNudge();
      return;
    }
    const pt = mapPointer(e.clientX, e.clientY);
    if (!pt || !pt.inside) return;
    flashRipple(pt.pctX, pt.pctY);
    void dispatchInputEvents([{ type: 'click', x: pt.x, y: pt.y, button: 'right', count: 1 }], {
      takeoverIfWatching: true,
    });
  }, [control, showNudge, mapPointer, flashRipple, dispatchInputEvents]);

  const flushPendingWheel = useCallback(() => {
    const acc = wheelAccRef.current;
    acc.timer = 0;
    const dx: number = Math.round(acc.dx);
    const dy: number = Math.round(acc.dy);
    const x: number = acc.x;
    const y: number = acc.y;
    acc.dx = 0;
    acc.dy = 0;
    if ((dx === 0 && dy === 0) || controlRef.current !== 'human') return;
    void dispatchInputEvents([{ type: 'wheel', x, y, dx, dy }], { silent: true });
  }, [dispatchInputEvents]);

  // 滚轮仅在「你在操作」态发送（不自动接管），并按档位定时合并 dx/dy 避免触控板甩动刷爆队列或发件；
  // 「你在看」态滚动时节流弹轻提示，避免用户误以为滚不动
  const handleCanvasWheel = useCallback((e: React.WheelEvent<HTMLCanvasElement>) => {
    if (control === 'watching') {
      const now: number = Date.now();
      if (now - lastWatchWheelNudgeAtRef.current >= WATCH_WHEEL_NUDGE_THROTTLE_MS) {
        lastWatchWheelNudgeAtRef.current = now;
        showNudge('先接管再滚动');
      }
      return;
    }
    if (control !== 'human') return;
    const pt = mapPointer(e.clientX, e.clientY);
    if (!pt || !pt.inside) return;
    const acc = wheelAccRef.current;
    acc.dx += e.deltaX;
    acc.dy += e.deltaY;
    acc.x = pt.x;
    acc.y = pt.y;
    if (!acc.timer) {
      const delayMs: number = connRef.current?.isOpen ? LIVE_WHEEL_COALESCE_MS : PROGRESS_WHEEL_COALESCE_MS;
      acc.timer = window.setTimeout(flushPendingWheel, delayMs);
    }
  }, [control, mapPointer, flushPendingWheel, showNudge]);

  const handleTouchStart = useCallback((e: React.TouchEvent<HTMLCanvasElement>) => {
    if (e.touches.length !== 1) return;
    const t = e.touches[0];
    touchStartRef.current = { x: t.clientX, y: t.clientY, at: Date.now() };
  }, []);

  const handleTouchEnd = useCallback((e: React.TouchEvent<HTMLCanvasElement>) => {
    const start = touchStartRef.current;
    touchStartRef.current = null;
    if (!start || e.changedTouches.length !== 1) return;
    const t = e.changedTouches[0];
    const dx: number = start.x - t.clientX;
    const dy: number = start.y - t.clientY;
    const dist: number = Math.hypot(dx, dy);
    const pt = mapPointer(t.clientX, t.clientY);
    if (!pt || !pt.inside) return;
    if (control === 'agent') {
      lastTouchActionAtRef.current = Date.now();
      showNudge();
      return;
    }
    lastTouchActionAtRef.current = Date.now();
    if (dist > 18) {
      if (control === 'watching') {
        const now: number = Date.now();
        if (now - lastWatchWheelNudgeAtRef.current >= WATCH_WHEEL_NUDGE_THROTTLE_MS) {
          lastWatchWheelNudgeAtRef.current = now;
          showNudge('先接管再滚动');
        }
        return;
      }
      if (control !== 'human') return;
      void dispatchInputEvents([{ type: 'wheel', x: pt.x, y: pt.y, dx: Math.round(dx * 1.4), dy: Math.round(dy * 1.4) }], {
        silent: true,
      });
      return;
    }
    flashRipple(pt.pctX, pt.pctY);
    void dispatchInputEvents([{ type: 'click', x: pt.x, y: pt.y, button: 'left', count: 1 }], {
      takeoverIfWatching: true,
    });
  }, [control, mapPointer, showNudge, flashRipple, dispatchInputEvents]);

  const handleRemoteKeyDown = useCallback((e: React.KeyboardEvent<HTMLInputElement>) => {
    if (control === 'agent') {
      if (e.key === 'Escape' && !e.repeat && !e.defaultPrevented && e.keyCode !== 229) {
        e.preventDefault();
        void handleTakeover();
      }
      return;
    }
    const mapped = mapKeyboardEventToBrowserInput({
      key: e.key,
      ctrlKey: e.ctrlKey,
      metaKey: e.metaKey,
      altKey: e.altKey,
      shiftKey: e.shiftKey,
      isComposing: e.nativeEvent.isComposing || composingRef.current,
      keyCode: e.keyCode,
    });
    if (!mapped) return;
    e.preventDefault();
    if (mapped.kind === 'copy' || mapped.kind === 'cut') {
      if (control !== 'human') {
        toast.info('请先点「我来接管」进入操作态后再复制选中文字');
        return;
      }
      if (connRef.current?.isOpen) {
        void connRef.current.sendCommand({ t: 'input', events: [{ type: mapped.kind }] });
      } else {
        toast.info('复制网页选中文字需先连上直连实时档');
      }
      return;
    }
    if (mapped.kind === 'paste') {
      if (navigator.clipboard?.readText) {
        void navigator.clipboard.readText().then((text: string) => {
          if (text) void dispatchInputEvents([{ type: 'text', text }], { takeoverIfWatching: true });
        }).catch(() => toast.error('无法读取剪贴板内容'));
      }
      return;
    }
    if (mapped.kind === 'cmd') {
      void dispatchInputEvents([{ type: 'cmd', name: mapped.name }], { takeoverIfWatching: true });
      return;
    }
    void dispatchInputEvents([{ type: 'key', key: mapped.key }], { takeoverIfWatching: true });
  }, [control, handleTakeover, dispatchInputEvents]);

  const handleImeCompositionEnd = useCallback((e: React.CompositionEvent<HTMLInputElement>) => {
    composingRef.current = false;
    const committed: string = e.data || e.currentTarget.value;
    e.currentTarget.value = '';
    if (committed && control !== 'agent') {
      void dispatchInputEvents([{ type: 'text', text: committed }], { takeoverIfWatching: true });
    }
  }, [control, dispatchInputEvents]);

  // ---------- 交给当前话题（整页内容 / 选中文字 / 当前画面截图，只放进输入框不自动发送） ----------

  const handPageToTopic = useCallback(() => {
    if (!topicKey) return;
    const text: string = formatBrowserHandoverText({
      kind: 'page',
      title: currentTitle || urlParts.host,
      url: currentUrl,
    });
    dispatchNoteComposerInsert(topicKey, text);
    toast.success(`已将当前页面信息放进 ${topicLabel} 输入框`);
  }, [topicKey, currentTitle, urlParts.host, currentUrl, topicLabel]);

  const handSelectionToTopic = useCallback(async () => {
    if (!topicKey) return;
    if (control !== 'human') {
      toast.info('请先点「我来接管」进入操作态后再提取选中文字');
      return;
    }
    const conn: BrowserLiveConnection | null = connRef.current;
    if (!conn?.isOpen) {
      toast.info('提取选中文字需直连实时档，可先用「整页内容」或「当前画面截图」');
      return;
    }
    const text: string = await new Promise<string>((resolve) => {
      const timer = window.setTimeout(() => {
        if (pendingSelectionRef.current === finish) pendingSelectionRef.current = null;
        resolve('');
      }, 2500);
      const finish = (val: string): void => {
        window.clearTimeout(timer);
        resolve(val);
      };
      pendingSelectionRef.current = finish;
      void conn.sendCommand({ t: 'input', events: [{ type: 'copy' }] }).then((reply) => {
        if (typeof reply.copied === 'string') {
          if (pendingSelectionRef.current === finish) pendingSelectionRef.current = null;
          finish(reply.copied);
        }
      });
    });
    const formatted: string = formatBrowserHandoverText({
      kind: 'selection',
      title: currentTitle || urlParts.host,
      url: currentUrl,
      selection: text,
    });
    if (!formatted) {
      toast.info('当前网页没有选中文字');
      return;
    }
    dispatchNoteComposerInsert(topicKey, formatted);
    toast.success(`已将选中文字放进 ${topicLabel} 输入框`);
  }, [topicKey, control, currentTitle, urlParts.host, currentUrl, topicLabel]);

  const handScreenshotToTopic = useCallback(async () => {
    if (!topicKey) return;
    const canvas: HTMLCanvasElement | null = canvasRef.current;
    if (!canvas || !hasFrame) {
      toast.info('当前还没有可截取的网页画面');
      return;
    }
    const blob: Blob | null = await new Promise<Blob | null>((resolve) => {
      canvas.toBlob((b) => resolve(b), 'image/jpeg', 0.9);
    });
    if (!blob) {
      toast.error('截取当前画面失败');
      return;
    }
    const stamp: string = new Date().toISOString().replace(/[:.]/gu, '-').slice(0, 19);
    const file = new File([blob], `webpage-${stamp}.jpg`, { type: 'image/jpeg' });
    const note: string = addDraftFiles(topicKey, [file]);
    if (note) {
      toast.error(note);
      return;
    }
    toast.success(`已将当前画面截图放进 ${topicLabel} 输入框`);
  }, [topicKey, hasFrame, topicLabel]);

  // ---------- 手机整段中文发送与返回 ----------

  const handleMobileSendText = useCallback(async () => {
    const text: string = mobileText;
    if (!text.trim() || mobileSendLockRef.current || busyAction) return;
    mobileSendLockRef.current = true;
    setBusyAction('mobile-send');
    try {
      const ok: boolean = await dispatchInputEvents([{ type: 'text', text }], { takeoverIfWatching: true });
      if (ok) {
        setMobileText('');
        setMobileInputOpen(false);
        toast.success('已发送到网页');
      }
    } finally {
      mobileSendLockRef.current = false;
      setBusyAction('');
    }
  }, [mobileText, busyAction, dispatchInputEvents]);

  const handleMobileBack = useCallback(() => {
    const fallback: string = topicKey ? `/topics/${encodeURIComponent(topicKey)}` : '/';
    const idx: unknown = (window.history.state as { idx?: unknown } | null)?.idx;
    const step = backStep(idx, fallback);
    if ('delta' in step) {
      void nav(step.delta);
    } else {
      void nav(step.to, { replace: true });
    }
  }, [topicKey, nav]);

  const handleCopySsh = useCallback(() => {
    if (!navigator.clipboard?.writeText) {
      toast.info(sshCommand);
      return;
    }
    void navigator.clipboard.writeText(sshCommand).then(
      () => {
        setCopiedCmd(true);
        toast.success('已复制端口转发命令');
        window.setTimeout(() => setCopiedCmd(false), 1800);
      },
      () => toast.error('复制失败，请手动选中命令'),
    );
  }, [sshCommand]);

  const handleRetryLive = useCallback(() => {
    wsRetryCountRef.current = 0;
    setHelloReachable(null);
    setProbeSeq((n) => n + 1);
    setReconnectSeq((n) => n + 1);
    void qc.invalidateQueries({ queryKey: BROWSER_KEY });
  }, [qc]);

  const stageStateClass: string = control === 'agent'
    ? 'is-agent'
    : control === 'need_human'
      ? 'is-need-human'
      : control === 'human'
        ? 'is-human'
        : 'is-watching';

  const rootStyle = useMemo(() => ({
    '--bt-topic-bg': `var(--ui-tid-${topicColorIdx}-bg)`,
    '--bt-topic-fg': `var(--ui-tid-${topicColorIdx}-fg)`,
  } as React.CSSProperties), [topicColorIdx]);

  // 空态文案（常驻浏览器关闭 / 话题未打开网页 / 加载中）
  const emptyView = useMemo(() => {
    if (browserQuery.isLoading && !browserData) {
      return { title: '正在连接网页签…', desc: '正在获取当前话题的浏览器画面与状态。', canRetry: false };
    }
    if (browserData && !browserData.on) {
      return { title: '常驻浏览器未开启', desc: '目前开发机未运行常驻浏览器服务；话题开始使用网页工具后会自动拉起。', canRetry: true };
    }
    if (!session) {
      return {
        title: `${topicLabel} 暂未打开网页`,
        desc: '当该话题在后台打开网页，或你从对话里发起浏览操作时，画面会自动出现在这里。',
        canRetry: true,
      };
    }
    if (!hasFrame) {
      return {
        title: effectiveTier === 'live' ? '等待首帧画面…' : '正在同步页面画面…',
        desc: currentUrl ? `当前地址：${currentUrl}` : '页面就绪后会立即显示画面。',
        canRetry: false,
      };
    }
    return null;
  }, [browserQuery.isLoading, browserData, session, topicLabel, hasFrame, effectiveTier, currentUrl]);

  const connPopoverContent = (
    <PopoverContent side="bottom" align="end" className="bt-pop" data-testid="browser-conn-popover">
      <div className="bt-pop-head">
        <span className="bt-pop-title">
          <span className={`bt-conn-dot is-${connCopy.dot}`} aria-hidden="true" />
          <span>{connCopy.label}</span>
        </span>
        <span className="bt-pop-sub">{connCopy.shortLabel}</span>
      </div>
      <p className="bt-pop-desc">{connCopy.detail}</p>
      {desktop && effectiveTier !== 'live' ? (
        <>
          <p className="bt-pop-desc">
            {`办公 Mac：给 mac-tunnel 的 ssh 参数加一条 -L ${liveInfo?.port || 18766}:127.0.0.1:${liveInfo?.port || 18766}；其它电脑在本机终端运行：`}
          </p>
          <div className="bt-cmd-box">
            <code className="bt-cmd-code" title={sshCommand}>{sshCommand}</code>
            <button
              type="button"
              className="bt-icon-btn"
              aria-label="复制端口转发命令"
              onClick={handleCopySsh}
            >
              {copiedCmd ? <Check size={14} /> : <Copy size={14} />}
            </button>
          </div>
        </>
      ) : null}
      <div className="bt-pop-foot">
        <span className="bt-pop-sub">
          {liveInfo?.port ? `开发机端口 ${liveInfo.port}` : '按页面变化自动刷新'}
        </span>
        {desktop ? (
          <button type="button" className="bt-link-btn" onClick={handleRetryLive}>
            <RotateCw size={12} />
            <span>重试直连</span>
          </button>
        ) : null}
      </div>
    </PopoverContent>
  );

  const handToTopicMenu = (trigger: React.ReactElement) => (
    <Menu open={handMenuOpen} onOpenChange={setHandMenuOpen}>
      <MenuTrigger render={trigger} />
      <MenuContent align="end" data-testid="browser-hand-menu">
        <MenuItem onClick={handPageToTopic}>
          <FileText size={14} />
          <span>整页内容</span>
        </MenuItem>
        <MenuItem
          disabled={control !== 'human'}
          title={control !== 'human' ? '请先接管进入「你在操作」后再提取选中文字' : undefined}
          onClick={() => void handSelectionToTopic()}
        >
          <TextSelect size={14} />
          <span>{control === 'human' ? '选中文字' : '选中文字（需先接管）'}</span>
        </MenuItem>
        <MenuItem onClick={() => void handScreenshotToTopic()}>
          <Camera size={14} />
          <span>当前画面截图</span>
        </MenuItem>
      </MenuContent>
    </Menu>
  );

  if (!topicKey) {
    return (
      <div className="bt-root" data-testid="browser-tab-page">
        <div className="bt-empty">
          <span className="bt-empty-icon"><Globe size={20} /></span>
          <p className="bt-empty-title">未指定网页签话题</p>
          <p className="bt-empty-desc">请从侧栏话题的小地球图标或对话中的直达链接打开内置网页签。</p>
        </div>
      </div>
    );
  }

  return (
    <div
      className={`bt-root is-${control}`}
      style={rootStyle}
      data-testid="browser-tab-page"
      data-browser-control={control}
      data-browser-tier={effectiveTier}
      data-browser-topic={topicKey}
    >
      {desktop ? (
        <>
          {/* 桌面第 1 层：36px 地址与连接栏 */}
          <div className="bt-bar" data-testid="browser-address-bar">
            <div className="bt-nav-group">
              <button
                type="button"
                className="bt-icon-btn"
                title="后退"
                aria-label="后退"
                disabled={!session || control === 'agent'}
                onClick={() => handleNavCommand('back')}
              >
                <ArrowLeft size={14} />
              </button>
              <button
                type="button"
                className="bt-icon-btn"
                title="前进"
                aria-label="前进"
                disabled={!session || control === 'agent'}
                onClick={() => handleNavCommand('forward')}
              >
                <ArrowRight size={14} />
              </button>
              <button
                type="button"
                className="bt-icon-btn"
                title="刷新页面"
                aria-label="刷新页面"
                disabled={!session || control === 'agent'}
                onClick={() => handleNavCommand('reload')}
              >
                <RefreshCw size={13} />
              </button>
            </div>

            <div className="bt-url-capsule">
              {urlParts.secure ? (
                <Lock size={12} className="bt-url-lock" aria-hidden="true" />
              ) : (
                <Globe size={12} className="bt-url-lock" aria-hidden="true" />
              )}
              {editingUrl ? (
                <form className="bt-url-form" onSubmit={submitUrl}>
                  <input
                    ref={urlInputRef}
                    type="text"
                    className="bt-url-input"
                    value={urlDraft}
                    onChange={(e) => setUrlDraft(e.target.value)}
                    onBlur={() => setEditingUrl(false)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape') {
                        e.stopPropagation();
                        setEditingUrl(false);
                      }
                    }}
                    placeholder="输入网址后按回车访问"
                    aria-label="网页地址"
                  />
                </form>
              ) : (
                <button
                  type="button"
                  className="bt-url-btn"
                  onClick={startEditUrl}
                  title={currentUrl || '点击输入网址'}
                  data-testid="browser-url-display"
                >
                  {urlParts.empty ? (
                    <span className="bt-url-empty">{urlParts.host}</span>
                  ) : (
                    <>
                      <span className="bt-url-host">{urlParts.host}</span>
                      {urlParts.path ? <span className="bt-url-path">{urlParts.path}</span> : null}
                    </>
                  )}
                </button>
              )}

              <Popover open={connPopOpen} onOpenChange={setConnPopOpen}>
                <PopoverTrigger
                  render={(
                    <button
                      type="button"
                      className="bt-conn-btn"
                      data-testid="browser-conn-pill"
                      aria-expanded={connPopOpen}
                      aria-label={`连接状态：${connCopy.label}，查看连接档位与直连说明`}
                      title="查看连接档位与直连说明"
                    >
                      <span className={`bt-conn-pill is-${connCopy.dot}`}>
                        <span className={`bt-conn-dot is-${connCopy.dot}`} aria-hidden="true" />
                        <span className="bt-conn-label">{connCopy.label}</span>
                        <ChevronDown className="bt-conn-chev" size={12} aria-hidden="true" />
                      </span>
                    </button>
                  )}
                />
                {connPopoverContent}
              </Popover>
            </div>

            {handToTopicMenu(
              <button
                type="button"
                className="bt-send-btn"
                data-testid="browser-hand-trigger"
                title={`将当前网页内容放进 ${topicLabel} 输入框（不自动发送）`}
              >
                <Send size={12} />
                <span>交给 {topicLabel}</span>
                <ChevronDown size={12} />
              </button>,
            )}
          </div>

          {/* 未配直连单行轻提示条（可关闭） */}
          {session && effectiveTier === 'unconfigured' && !guideDismissed ? (
            <div className="bt-guide-strip" data-testid="browser-unconfigured-guide">
              <span className="bt-guide-text">
                未连上开发机直连，当前为看进度档（变化时刷新）；扫码、点击与输入仍可用。
              </span>
              <div className="bt-guide-acts">
                <button type="button" className="bt-link-btn" onClick={() => setConnPopOpen(true)}>
                  查看端口转发命令
                </button>
                <button type="button" className="bt-link-btn" onClick={handleRetryLive}>
                  重试直连
                </button>
                <button
                  type="button"
                  className="bt-icon-btn"
                  aria-label="关闭提示"
                  onClick={() => {
                    saveGuideDismissed();
                    setGuideDismissed(true);
                  }}
                >
                  <X size={13} />
                </button>
              </div>
            </div>
          ) : null}

          {/* 桌面第 2 层：38px 语义驾驶带（你在看态完全不渲染，不占高度） */}
          {session && controlCopy.showDriveStrip ? (
            <div
              className={`bt-drive-strip ${stageStateClass}`}
              data-testid="browser-drive-strip"
              role="status"
            >
              <div className="bt-drive-left">
                {control === 'agent' ? (
                  <span className="bt-drive-spinner" aria-hidden="true" />
                ) : (
                  <span className={`bt-drive-dot ${control === 'need_human' ? 'is-warn' : 'is-human'}`} aria-hidden="true" />
                )}
                {topicNumber ? <TopicBadge number={topicNumber} /> : null}
                <span className="bt-drive-title">
                  {control === 'agent' && topicNumber ? '正在操作' : controlCopy.title}
                </span>
                <span className={`bt-drive-detail${warned && control === 'human' ? ' is-warn' : ''}`}>
                  {controlCopy.detail}
                </span>
              </div>

              <div className="bt-drive-right">
                {control === 'agent' ? (
                  <>
                    <button
                      type="button"
                      className={`bt-act-btn${nudgeVisible ? ' is-nudge' : ''}`}
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleTakeover()}
                      data-testid="browser-takeover-btn"
                    >
                      <Hand size={13} />
                      <span>我来接管</span>
                    </button>
                    <kbd className="bt-kbd" aria-hidden="true">Esc</kbd>
                  </>
                ) : null}

                {control === 'need_human' && controlCopy.isConfirm ? (
                  <>
                    <button
                      type="button"
                      className="bt-act-btn is-warn"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleAnswer('approve')}
                      data-testid="browser-approve-btn"
                    >
                      同意继续
                    </button>
                    <button
                      type="button"
                      className="bt-act-btn"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleAnswer('deny')}
                      data-testid="browser-deny-btn"
                    >
                      拒绝
                    </button>
                    <button
                      type="button"
                      className="bt-act-btn"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleTakeover()}
                      data-testid="browser-takeover-btn"
                    >
                      我来接管
                    </button>
                  </>
                ) : null}

                {control === 'need_human' && !controlCopy.isConfirm ? (
                  <>
                    <button
                      type="button"
                      className="bt-act-btn is-warn"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleTakeover()}
                      data-testid="browser-takeover-btn"
                    >
                      <Hand size={13} />
                      <span>立即接管并处理</span>
                    </button>
                    <button
                      type="button"
                      className="bt-act-btn"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleAnswer('done')}
                      data-testid="browser-done-btn"
                    >
                      <Check size={13} />
                      <span>已处理，继续</span>
                    </button>
                  </>
                ) : null}

                {control === 'human' ? (
                  <>
                    <input
                      type="text"
                      className="bt-note-input"
                      value={releaseNote}
                      onChange={(e) => setReleaseNote(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                          e.preventDefault();
                          void handleRelease();
                        }
                      }}
                      placeholder="附言给它（可选，回车交还）"
                      aria-label="交还附言"
                      maxLength={500}
                      data-testid="browser-release-note"
                    />
                    <button
                      type="button"
                      className="bt-act-btn is-brand"
                      disabled={Boolean(busyAction)}
                      onClick={() => void handleRelease()}
                      data-testid="browser-release-btn"
                    >
                      还给它继续
                    </button>
                  </>
                ) : null}
              </div>
            </div>
          ) : null}
        </>
      ) : (
        /* 手机 390 纯净 50px 顶栏 */
        <header className="bt-m-head" data-testid="browser-mobile-head">
          <button
            type="button"
            className="bt-m-hit"
            aria-label="返回话题"
            onClick={handleMobileBack}
            data-testid="browser-mobile-back"
          >
            <ArrowLeft size={20} />
          </button>
          <div className="bt-m-title-wrap">
            {topicNumber ? <TopicBadge number={topicNumber} /> : null}
            <span className="bt-m-title">{currentTitle || urlParts.host}</span>
          </div>
          <Popover open={connPopOpen} onOpenChange={setConnPopOpen}>
            <PopoverTrigger
              render={(
                <button
                  type="button"
                  className="bt-conn-btn"
                  data-testid="browser-mobile-conn-pill"
                  aria-expanded={connPopOpen}
                  aria-label="连接状态：看进度，查看连接档位与直连说明"
                >
                  <span className="bt-conn-pill is-progress">
                    <span className="bt-conn-dot is-progress" aria-hidden="true" />
                    <span className="bt-conn-label">看进度</span>
                    <ChevronDown className="bt-conn-chev" size={12} aria-hidden="true" />
                  </span>
                </button>
              )}
            />
            {connPopoverContent}
          </Popover>
          {handToTopicMenu(
            <button
              type="button"
              className="bt-m-hit"
              aria-label={`交给 ${topicLabel}`}
              data-testid="browser-mobile-hand-trigger"
            >
              <Send size={18} />
            </button>,
          )}
        </header>
      )}

      {/* 主画布舞台（零遮挡、2px 四态语义内框、agent 锁屏保护层） */}
      <div className={`bt-stage ${stageStateClass}`} data-testid="browser-stage">
        <canvas
          ref={canvasRef}
          width={1280}
          height={800}
          className={`bt-canvas${control !== 'agent' ? ' is-interactive' : ''}`}
          onClick={handleCanvasClick}
          onContextMenu={handleCanvasContextMenu}
          onWheel={handleCanvasWheel}
          onTouchStart={handleTouchStart}
          onTouchEnd={handleTouchEnd}
          data-testid="browser-canvas"
        />

        {/* 桌面隐藏输入代理：承载远端键盘事件与中文输入法完整组字 */}
        {desktop ? (
          <input
            ref={imeInputRef}
            type="text"
            className="bt-ime-input"
            aria-label="网页键盘输入代理"
            tabIndex={-1}
            onKeyDown={handleRemoteKeyDown}
            onCompositionStart={() => { composingRef.current = true; }}
            onCompositionEnd={handleImeCompositionEnd}
            onChange={(e) => {
              if (!composingRef.current) e.currentTarget.value = '';
            }}
          />
        ) : null}

        {/* agent 态透明防误触层：点画布不透传输入，轻提示按 Esc 或点上方接管 */}
        {session && control === 'agent' ? (
          <div
            className="bt-scrim"
            data-testid="browser-agent-scrim"
            onClick={() => showNudge()}
            onContextMenu={(e) => {
              e.preventDefault();
              showNudge();
            }}
            aria-label={`${topicLabel} 正在操作，点击不会发送输入`}
          />
        ) : null}

        {nudgeVisible && (control === 'agent' || control === 'watching' || (control === 'need_human' && controlCopy.isConfirm)) ? (
          <div className="bt-nudge" role="status" data-testid="browser-lock-nudge">
            <span>
              {nudgeText || `${topicLabel} 正在操作 · ${desktop ? '按 Esc 或点「我来接管」' : '点下方「我来接管」'}`}
            </span>
          </div>
        ) : null}

        {tapRipple ? (
          <span
            key={tapRipple.id}
            className="bt-tap-ripple"
            style={{ left: `${tapRipple.x}%`, top: `${tapRipple.y}%` }}
            aria-hidden="true"
          />
        ) : null}

        {emptyView ? (
          <div className="bt-empty" data-testid="browser-empty">
            <span className="bt-empty-icon"><Globe size={20} /></span>
            <p className="bt-empty-title">{emptyView.title}</p>
            <p className="bt-empty-desc">{emptyView.desc}</p>
            {emptyView.canRetry ? (
              <button
                type="button"
                className="bt-act-btn"
                onClick={() => void qc.invalidateQueries({ queryKey: BROWSER_KEY })}
              >
                <RefreshCw size={13} />
                <span>重新检查</span>
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* 手机 390 底部主控条（按钮 >= 44px，紧贴安全区，无 58px TabBar） */}
      {!desktop && session ? (
        <div className={`bt-m-dock ${stageStateClass}`} data-testid="browser-mobile-dock">
          <div className="bt-m-status">
            {control === 'agent' ? (
              <span className="bt-drive-spinner" aria-hidden="true" />
            ) : (
              <span
                className={`bt-drive-dot ${control === 'need_human' ? 'is-warn' : control === 'human' ? 'is-human' : 'is-idle'}`}
                aria-hidden="true"
              />
            )}
            <span className="bt-m-status-text">
              {controlCopy.title} · {controlCopy.detail}
            </span>
          </div>

          <div className="bt-m-actions">
            {control === 'watching' ? (
              <>
                <button
                  type="button"
                  className="bt-m-btn"
                  onClick={() => setMobileInputOpen(true)}
                  data-testid="browser-mobile-input-btn"
                >
                  <Keyboard size={16} />
                  <span>输入文字</span>
                </button>
                <button
                  type="button"
                  className="bt-m-btn is-brand"
                  disabled={Boolean(busyAction)}
                  onClick={() => void handleTakeover()}
                  data-testid="browser-mobile-takeover-btn"
                >
                  <Hand size={16} />
                  <span>我来接管</span>
                </button>
              </>
            ) : null}

            {control === 'agent' ? (
              <button
                type="button"
                className="bt-m-btn"
                disabled={Boolean(busyAction)}
                onClick={() => void handleTakeover()}
                data-testid="browser-mobile-takeover-btn"
              >
                <Hand size={16} />
                <span>我来接管</span>
              </button>
            ) : null}

            {control === 'need_human' && controlCopy.isConfirm ? (
              <>
                <button
                  type="button"
                  className="bt-m-btn"
                  disabled={Boolean(busyAction)}
                  onClick={() => void handleAnswer('deny')}
                  data-testid="browser-mobile-deny-btn"
                >
                  拒绝
                </button>
                <button
                  type="button"
                  className="bt-m-btn is-warn"
                  disabled={Boolean(busyAction)}
                  onClick={() => void handleAnswer('approve')}
                  data-testid="browser-mobile-approve-btn"
                >
                  同意继续
                </button>
              </>
            ) : null}

            {control === 'need_human' && !controlCopy.isConfirm ? (
              <>
                <button
                  type="button"
                  className="bt-m-btn"
                  disabled={Boolean(busyAction)}
                  onClick={() => void handleAnswer('done')}
                  data-testid="browser-mobile-done-btn"
                >
                  已处理，继续
                </button>
                <button
                  type="button"
                  className="bt-m-btn is-warn"
                  disabled={Boolean(busyAction)}
                  onClick={() => void handleTakeover()}
                  data-testid="browser-mobile-takeover-btn"
                >
                  <Hand size={16} />
                  <span>立即接管</span>
                </button>
              </>
            ) : null}

            {control === 'human' ? (
              <>
                <button
                  type="button"
                  className="bt-m-btn"
                  onClick={() => setMobileInputOpen(true)}
                  data-testid="browser-mobile-input-btn"
                >
                  <Keyboard size={16} />
                  <span>输入文字</span>
                </button>
                <button
                  type="button"
                  className="bt-m-btn is-brand"
                  disabled={Boolean(busyAction)}
                  onClick={() => void handleRelease()}
                  data-testid="browser-mobile-release-btn"
                >
                  还给它继续
                </button>
              </>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* 手机 16px 贴底整段中文输入抽屉（防止 iOS 自动放大） */}
      {!desktop ? (
        <Sheet
          open={mobileInputOpen}
          onClose={() => setMobileInputOpen(false)}
          title="输入文字到网页"
          foot={{
            primary: {
              label: '整段发送',
              onClick: () => void handleMobileSendText(),
              disabled: !mobileText.trim() || Boolean(busyAction),
            },
            cancel: '取消',
          }}
        >
          <div className="bt-m-sheet-body" data-testid="browser-mobile-input-sheet">
            <textarea
              className="bt-m-textarea"
              value={mobileText}
              onChange={(e) => setMobileText(e.target.value)}
              placeholder="输入要发给网页的文字（支持整段中文、验证码或邮箱）"
              rows={4}
              data-testid="browser-mobile-textarea"
            />
            <p className="bt-m-sheet-hint">
              先在上方画布轻点网页里的输入框，再点击「整段发送」一次送入，避免拼音逐字抖动。
            </p>
          </div>
        </Sheet>
      ) : null}
    </div>
  );
};

export default BrowserTabPage;
