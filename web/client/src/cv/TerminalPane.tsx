/**
 * 内嵌直连 Web Terminal 主面板（按需懒加载，独立拆入 vendor-xterm 分块，首屏零开销）。
 * 控制面经 web-inbox 申请 30s 一次性 ticket；数据面走浏览器 <-> 本机直连 wss://，击键与密码零过妙搭。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import { WebLinksAddon } from '@xterm/addon-web-links';
import '@xterm/xterm/css/xterm.css';
import {
  ArrowLeft,
  ChevronDown,
  Eraser,
  Keyboard,
  Maximize2,
  Minimize2,
  Power,
  RefreshCw,
  ShieldCheck,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { TerminalCapability } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { Sheet } from './Sheet';
import { sendOp } from './sendOp';
import {
  HEARTBEAT_INTERVAL_MS,
  RECONNECT_DELAYS_MS,
  SPECIAL_KEY_SEQ,
  beginConnectAttempt,
  clampDrawerHeight,
  createConnectGuard,
  ctrlCombo,
  diagnoseTerminalError,
  isCurrentAttempt,
  normalizeCwd,
  parseTerminalTicket,
  planTerminateAction,
  resolveTerminateClose,
  shortCwdName,
  shouldSwitchWorkspaceOnCwdChange,
  type ConnectGuard,
  type SpecialKeyName,
  type TerminalConnState,
} from './terminalLogic';
import {
  hideTerminal,
  setTerminalCwd,
  setTerminalHeight,
  setTerminalMaximized,
  updateTerminalRuntime,
  useTerminalUi,
} from './terminalStore';
import './terminal.css';

interface ServerMsg {
  type?: string;
  data?: string;
  session_id?: string;
  cwd?: string;
  reattached?: boolean;
  buffer?: string;
  code?: string | number;
  message?: string;
  seconds?: number;
  reason?: string;
}

const QUICK_SNIPPETS: readonly { label: string; send: string }[] = [
  { label: 'kinit', send: 'kinit\r' },
  { label: 'klist -f', send: 'klist -f\r' },
  { label: 'git status', send: 'git status -sb\r' },
  { label: '/', send: '/' },
  { label: '|', send: '|' },
  { label: '~', send: '~' },
  { label: '-', send: '-' },
];

const CONN_LABELS: Readonly<Record<TerminalConnState, string>> = {
  idle: '未连接',
  ticket: '申请票据中…',
  connecting: '直连握手中…',
  connected: '已直连',
  reconnecting: '重连中…',
  disconnected: '已断开',
};

const TerminalPane: React.FC<{ capability: TerminalCapability }> = ({ capability }) => {
  const desktop: boolean = useIsDesktop();
  const ui = useTerminalUi();
  const hostRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const hbRef = useRef<number | null>(null);
  const reconnectTimerRef = useRef<number | null>(null);
  const reconnectAttemptRef = useRef<number>(0);
  const manualClosedRef = useRef<boolean>(false);
  const terminatingRef = useRef<boolean>(false);
  const sessionIdRef = useRef<string>(ui.sessionId);
  const sessionCwdRef = useRef<string>(ui.sessionCwd || ui.cwd);
  const connectGuardRef = useRef<ConnectGuard>(createConnectGuard(ui.sessionCwd || ui.cwd));
  const connectSeqRef = useRef<number>(0);
  const targetCwdRef = useRef<string>(normalizeCwd(ui.sessionCwd || ui.cwd));
  const stickyCtrlRef = useRef<boolean>(false);
  const mountedRef = useRef<boolean>(true);

  const [conn, setConn] = useState<TerminalConnState>('idle');
  const [terminating, setTerminating] = useState<boolean>(false);
  const [banner, setBanner] = useState<{ tone: 'info' | 'warn' | 'err'; text: string } | null>(null);
  const [stickyCtrl, setStickyCtrl] = useState<boolean>(false);
  const [showSnippets, setShowSnippets] = useState<boolean>(false);
  const [pasteOpen, setPasteOpen] = useState<boolean>(false);
  const [pasteText, setPasteText] = useState<string>('');
  const [cwdSheetOpen, setCwdSheetOpen] = useState<boolean>(false);
  const [kbActive, setKbActive] = useState<boolean>(false);

  const activeCwd: string = ui.cwd || capability.default_cwd || '';

  const workspaces = useMemo(() => {
    const list = capability.workspaces ? [...capability.workspaces] : [];
    if (activeCwd && !list.some((w) => w.path === activeCwd)) {
      list.unshift({ name: shortCwdName(activeCwd), path: activeCwd });
    }
    return list;
  }, [capability.workspaces, activeCwd]);

  const setConnSync = useCallback((next: TerminalConnState) => {
    setConn(next);
    updateTerminalRuntime({ connState: next });
  }, []);

  const clearTimers = useCallback(() => {
    if (hbRef.current !== null) {
      window.clearInterval(hbRef.current);
      hbRef.current = null;
    }
    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
  }, []);

  const sendPacket = useCallback((pkt: Record<string, unknown>): boolean => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    try {
      ws.send(JSON.stringify(pkt));
      return true;
    } catch {
      return false;
    }
  }, []);

  const sendInput = useCallback((data: string) => {
    if (!data) return;
    sendPacket({ type: 'input', data });
  }, [sendPacket]);

  const syncResize = useCallback(() => {
    const fit = fitRef.current;
    const term = termRef.current;
    if (!fit || !term) return;
    try {
      fit.fit();
      sendPacket({ type: 'resize', cols: term.cols, rows: term.rows });
    } catch {
      // Ignore layout transient while hidden
    }
  }, [sendPacket]);

  const closeSocketQuietly = useCallback((ws: WebSocket | null, reason: string) => {
    if (!ws) return;
    try {
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      ws.close(1000, reason);
    } catch {
      // Ignore close errors
    }
  }, []);

  const connect = useCallback(async (opts?: { cwd?: string; attachId?: string; isRetry?: boolean }) => {
    clearTimers();
    manualClosedRef.current = false;
    terminatingRef.current = false;
    setTerminating(false);
    if (wsRef.current) {
      closeSocketQuietly(wsRef.current, 'superseded');
      wsRef.current = null;
    }

    const reqCwd = opts?.cwd !== undefined ? opts.cwd : activeCwd;
    const rawAttach = opts?.attachId !== undefined ? opts.attachId : sessionIdRef.current;
    const reqAttach = (
      reqCwd
      && sessionCwdRef.current
      && normalizeCwd(reqCwd) !== normalizeCwd(sessionCwdRef.current)
    ) ? '' : rawAttach;
    if (!reqAttach) {
      sessionIdRef.current = '';
      sessionCwdRef.current = '';
    }
    const seq = beginConnectAttempt(connectGuardRef.current, reqCwd, !reqAttach);
    connectSeqRef.current = seq;
    targetCwdRef.current = connectGuardRef.current.targetCwd;
    const isStale = (): boolean => (
      !mountedRef.current
      || connectSeqRef.current !== seq
      || !isCurrentAttempt(connectGuardRef.current, seq)
    );

    setConnSync(opts?.isRetry ? 'reconnecting' : 'ticket');
    setBanner({
      tone: 'info',
      text: opts?.isRetry
        ? `正在重新申请一次性票据并恢复会话（第 ${reconnectAttemptRef.current + 1}/${RECONNECT_DELAYS_MS.length} 次）…`
        : '正经 web-inbox 向本机申请 30s 一次性 ticket（击键与输出不经过妙搭）…',
    });

    const payload: Record<string, unknown> = {};
    if (reqCwd) payload.cwd = reqCwd;
    if (reqAttach) payload.attach_id = reqAttach;

    const opRes = await sendOp(
      {
        op_id: newOpId(),
        kind: 'terminal_ticket',
        ...(ui.topicKey ? { topic_key: ui.topicKey } : {}),
        payload,
      },
      undefined,
      isStale,
      10000,
    );
    if (isStale()) return;

    if (opRes.phase !== 'done') {
      setConnSync('disconnected');
      setBanner({
        tone: 'err',
        text: opRes.message || '申请终端票据失败，请确认本机 Bridge 在线并已开启 COVEY_TERMINAL_LISTEN。',
      });
      return;
    }

    const ticket = parseTerminalTicket(opRes.message);
    if (!ticket) {
      setConnSync('disconnected');
      setBanner({ tone: 'err', text: '本机返回的终端票据格式无效，请点击「重连」重试。' });
      return;
    }
    if (isStale()) return;

    setConnSync('connecting');
    let ws: WebSocket;
    try {
      ws = new WebSocket(ticket.ws_url);
    } catch {
      if (isStale()) return;
      setConnSync('disconnected');
      setBanner({ tone: 'err', text: diagnoseTerminalError(0) });
      return;
    }
    wsRef.current = ws;

    let serverErrCode: string | undefined;
    let serverErrMsg: string | undefined;

    ws.onopen = () => {
      if (isStale() || wsRef.current !== ws) {
        closeSocketQuietly(ws, 'stale_open');
        return;
      }
      const cols = termRef.current?.cols ?? 80;
      const rows = termRef.current?.rows ?? 24;
      ws.send(JSON.stringify({
        type: 'auth',
        ticket: ticket.ticket,
        cols,
        rows,
        attach_id: reqAttach || '',
      }));
    };

    ws.onerror = () => {
      if (isStale() || wsRef.current !== ws) {
        closeSocketQuietly(ws, 'stale_error');
      }
    };

    ws.onmessage = (ev: MessageEvent<string>) => {
      if (isStale() || wsRef.current !== ws) {
        closeSocketQuietly(ws, 'stale_message');
        return;
      }
      let msg: ServerMsg;
      try {
        msg = JSON.parse(String(ev.data)) as ServerMsg;
      } catch {
        return;
      }
      if (msg.type === 'ready') {
        reconnectAttemptRef.current = 0;
        terminatingRef.current = false;
        setTerminating(false);
        const sid = typeof msg.session_id === 'string' ? msg.session_id : '';
        const readyCwd = typeof msg.cwd === 'string' && msg.cwd ? msg.cwd : reqCwd;
        const normReady = normalizeCwd(readyCwd);
        sessionIdRef.current = sid;
        sessionCwdRef.current = normReady;
        targetCwdRef.current = normReady;
        connectGuardRef.current.sessionCwd = normReady;
        connectGuardRef.current.targetCwd = normReady;
        updateTerminalRuntime({
          sessionId: sid,
          sessionCwd: normReady,
          connState: 'connected',
          ...(normReady ? { cwd: normReady } : {}),
        });
        setConn('connected');
        setBanner(null);
        if (msg.reattached && typeof msg.buffer === 'string' && msg.buffer) {
          termRef.current?.reset();
          termRef.current?.write(msg.buffer);
        }
        window.requestAnimationFrame(() => syncResize());
        hbRef.current = window.setInterval(() => {
          sendPacket({ type: 'ping', ts: Date.now() });
        }, HEARTBEAT_INTERVAL_MS);
        return;
      }
      if (msg.type === 'data' && typeof msg.data === 'string') {
        termRef.current?.write(msg.data);
        return;
      }
      if (msg.type === 'idle_warning') {
        const secs = typeof msg.seconds === 'number' ? msg.seconds : 60;
        setBanner({ tone: 'warn', text: `终端已长时间空闲，约 ${secs} 秒后将自动断开并回收进程组；任意输入可继续保活。` });
        return;
      }
      if (msg.type === 'error') {
        serverErrCode = typeof msg.code === 'string' ? msg.code : undefined;
        serverErrMsg = typeof msg.message === 'string' ? msg.message : undefined;
        setBanner({ tone: 'err', text: diagnoseTerminalError(4001, serverErrCode, serverErrMsg) });
        return;
      }
      if (msg.type === 'exit' || msg.type === 'closed') {
        const wasTerminating = terminatingRef.current;
        terminatingRef.current = false;
        setTerminating(false);
        manualClosedRef.current = true;
        sessionIdRef.current = '';
        sessionCwdRef.current = '';
        connectGuardRef.current.sessionCwd = '';
        updateTerminalRuntime({ sessionId: '', sessionCwd: '', connState: 'disconnected' });
        setConn('disconnected');
        if (wasTerminating) {
          setBanner({ tone: 'warn', text: '已结束终端会话并回收本机进程组。' });
          toast.message('已结束终端会话');
        } else {
          setBanner({ tone: 'warn', text: 'Shell 会话已结束，点击「重连」可开启新会话。' });
        }
      }
    };

    ws.onclose = (ev: CloseEvent) => {
      if (isStale() || wsRef.current !== ws) return;
      clearTimers();
      wsRef.current = null;
      if (terminatingRef.current) {
        terminatingRef.current = false;
        setTerminating(false);
        const res = resolveTerminateClose(ev.code, sessionIdRef.current);
        sessionIdRef.current = res.nextSessionId;
        if (res.confirmed) {
          sessionCwdRef.current = '';
          connectGuardRef.current.sessionCwd = '';
          updateTerminalRuntime({ sessionId: '', sessionCwd: '', connState: 'disconnected' });
          setConn('disconnected');
          setBanner({ tone: res.bannerTone, text: res.bannerText });
          toast.message('已结束终端会话');
        } else {
          manualClosedRef.current = false;
          updateTerminalRuntime({ sessionId: res.nextSessionId, connState: 'disconnected' });
          setConn('disconnected');
          setBanner({ tone: res.bannerTone, text: res.bannerText });
        }
        return;
      }
      if (manualClosedRef.current) {
        setConnSync('disconnected');
        return;
      }
      const attempt = reconnectAttemptRef.current;
      const canRetry = Boolean(sessionIdRef.current) && ev.code !== 4003 && ev.code !== 4002 && attempt < RECONNECT_DELAYS_MS.length;
      if (canRetry) {
        const delay = RECONNECT_DELAYS_MS[attempt];
        reconnectAttemptRef.current = attempt + 1;
        setConnSync('reconnecting');
        setBanner({
          tone: 'warn',
          text: `连接已断开，本机 PTY 在保活期内，${Math.round(delay / 1000)} 秒后自动重连（${attempt + 1}/${RECONNECT_DELAYS_MS.length}）…`,
        });
        reconnectTimerRef.current = window.setTimeout(() => {
          if (!isStale() && !manualClosedRef.current) {
            void connect({ attachId: sessionIdRef.current, isRetry: true });
          }
        }, delay);
      } else {
        setConnSync('disconnected');
        setBanner({ tone: 'err', text: diagnoseTerminalError(ev.code, serverErrCode, serverErrMsg) });
      }
    };
  }, [activeCwd, clearTimers, closeSocketQuietly, sendPacket, setConnSync, syncResize, ui.topicKey]);

  // 初始化 xterm 实例并绑定直连输入
  useEffect(() => {
    mountedRef.current = true;
    const el = hostRef.current;
    if (!el) return undefined;

    const term = new Terminal({
      cursorBlink: true,
      fontSize: desktop ? 13 : 12,
      lineHeight: 1.35,
      fontFamily: 'ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace',
      scrollback: 5000,
      theme: {
        background: '#0e121a',
        foreground: '#e6edf7',
        cursor: '#60a5fa',
        selectionBackground: 'rgba(96, 165, 250, 0.32)',
        black: '#1e293b',
        red: '#f87171',
        green: '#4ade80',
        yellow: '#fbbf24',
        blue: '#60a5fa',
        magenta: '#c084fc',
        cyan: '#22d3ee',
        white: '#e2e8f0',
      },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.loadAddon(new WebLinksAddon());
    term.open(el);
    termRef.current = term;
    fitRef.current = fit;

    const dataSub = term.onData((raw: string) => {
      if (stickyCtrlRef.current && raw.length === 1) {
        const mapped = ctrlCombo(raw);
        stickyCtrlRef.current = false;
        setStickyCtrl(false);
        if (mapped) {
          sendInput(mapped);
          return;
        }
      }
      sendInput(raw);
    });

    const ro = typeof ResizeObserver === 'function'
      ? new ResizeObserver(() => {
        window.requestAnimationFrame(() => syncResize());
      })
      : null;
    ro?.observe(el);

    void connect();

    return () => {
      mountedRef.current = false;
      connectSeqRef.current = beginConnectAttempt(connectGuardRef.current, '', true);
      clearTimers();
      dataSub.dispose();
      ro?.disconnect();
      if (wsRef.current) {
        closeSocketQuietly(wsRef.current, 'panel_hidden');
        wsRef.current = null;
      }
      term.dispose();
      termRef.current = null;
      fitRef.current = null;
    };
    // 仅在面板挂载周期初始化一次 xterm
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 监听手机 visualViewport 软键盘弹起/收起（120ms 防抖重新 fit 并同步 resize）
  useEffect(() => {
    let timer: number | null = null;
    const onViewport = (): void => {
      const vv = window.visualViewport;
      if (!desktop && vv) {
        setKbActive(window.innerHeight - vv.height > 120);
      }
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(() => syncResize(), 120);
    };
    window.addEventListener('resize', onViewport);
    window.visualViewport?.addEventListener('resize', onViewport);
    return () => {
      if (timer !== null) window.clearTimeout(timer);
      window.removeEventListener('resize', onViewport);
      window.visualViewport?.removeEventListener('resize', onViewport);
    };
  }, [desktop, syncResize]);

  // 切回前台或恢复网络时：若会话在 detach 宽限期内自动静默重连
  useEffect(() => {
    const onWake = (): void => {
      if (document.hidden || manualClosedRef.current) return;
      if (!wsRef.current && sessionIdRef.current) {
        reconnectAttemptRef.current = 0;
        void connect({ attachId: sessionIdRef.current, isRetry: true });
      }
    };
    document.addEventListener('visibilitychange', onWake);
    window.addEventListener('online', onWake);
    return () => {
      document.removeEventListener('visibilitychange', onWake);
      window.removeEventListener('online', onWake);
    };
  }, [connect]);

  // 桌面端顶部拖拽调高度
  const onDragStart = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (!desktop || ui.maximized) return;
    e.preventDefault();
    const startY = e.clientY;
    const startH = ui.height;
    const onMove = (mv: PointerEvent): void => {
      setTerminalHeight(clampDrawerHeight(startH + (startY - mv.clientY), window.innerHeight));
    };
    const onUp = (): void => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      syncResize();
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  };

  // 面板保持打开时（含票据等待中/握手中/已连接），若从另一工作区话题切入，立即作废旧代际并按新目录新建会话
  useEffect(() => {
    if (!shouldSwitchWorkspaceOnCwdChange(connectGuardRef.current, ui.cwd, ui.sessionId)) return;
    sessionIdRef.current = '';
    sessionCwdRef.current = '';
    targetCwdRef.current = normalizeCwd(ui.cwd);
    if (wsRef.current) {
      closeSocketQuietly(wsRef.current, 'workspace_switch');
      wsRef.current = null;
    }
    termRef.current?.reset();
    void connect({ cwd: ui.cwd, attachId: '' });
  }, [closeSocketQuietly, connect, ui.cwd, ui.sessionId]);

  const handleTerminate = (): void => {
    if (terminatingRef.current) return;
    const sent = sendPacket({ type: 'terminate' });
    const plan = planTerminateAction(sent, sessionIdRef.current);
    if (!plan.ok) {
      setBanner({ tone: plan.bannerTone, text: plan.bannerText });
      toast.error('未连接，请先重连后再结束终端会话');
      return;
    }
    terminatingRef.current = true;
    setTerminating(true);
    manualClosedRef.current = true;
    clearTimers();
    setBanner({ tone: plan.bannerTone, text: plan.bannerText });
  };

  const handleReconnect = (): void => {
    reconnectAttemptRef.current = 0;
    void connect({ attachId: sessionIdRef.current });
  };

  const handleSwitchCwd = (path: string): void => {
    setCwdSheetOpen(false);
    if (normalizeCwd(path) === normalizeCwd(activeCwd) && conn === 'connected') return;
    sessionIdRef.current = '';
    sessionCwdRef.current = '';
    setTerminalCwd(path);
    termRef.current?.reset();
    void connect({ cwd: path, attachId: '' });
  };

  const toggleStickyCtrl = (): void => {
    const next = !stickyCtrlRef.current;
    stickyCtrlRef.current = next;
    setStickyCtrl(next);
    termRef.current?.focus();
  };

  const sendSpecial = (key: SpecialKeyName): void => {
    sendInput(SPECIAL_KEY_SEQ[key]);
    termRef.current?.focus();
  };

  const handlePaste = async (): Promise<void> => {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        const text = await navigator.clipboard.readText();
        if (text) {
          sendInput(text);
          termRef.current?.focus();
          return;
        }
      }
    } catch {
      // Fall back to inline paste bar on iOS Safari / restricted clipboard
    }
    setPasteOpen(true);
  };

  const submitFallbackPaste = (e: React.FormEvent): void => {
    e.preventDefault();
    if (pasteText) {
      sendInput(pasteText);
      setPasteText('');
    }
    setPasteOpen(false);
    termRef.current?.focus();
  };

  const hideSoftKeyboard = (): void => {
    const active = document.activeElement;
    if (active instanceof HTMLElement) active.blur();
  };

  const drawerStyle: React.CSSProperties | undefined = desktop && !ui.maximized
    ? { height: clampDrawerHeight(ui.height, typeof window !== 'undefined' ? window.innerHeight : 800) }
    : undefined;

  return (
    <section
      className={`cv-term-pane${desktop ? '' : ' is-mobile'}${desktop && ui.maximized ? ' is-max' : ''}${kbActive ? ' kb-active' : ''}`}
      style={drawerStyle}
      aria-label="Covey 内嵌直连终端"
      data-testid="web-terminal-pane"
    >
      {desktop && !ui.maximized ? (
        <div
          className="cv-term-drag"
          onPointerDown={onDragStart}
          title="上下拖拽调整终端高度"
          role="separator"
          aria-orientation="horizontal"
        >
          <span />
        </div>
      ) : null}

      <header className="cv-term-head">
        {desktop ? (
          <>
            <div className="cv-term-group">
              <button
                type="button"
                className="cv-term-cwd"
                onClick={() => setCwdSheetOpen(true)}
                title={activeCwd}
                data-testid="terminal-cwd-btn"
              >
                <span>目录: {shortCwdName(activeCwd)}</span>
                <ChevronDown size={13} />
              </button>
              <span className="cv-term-shield" data-testid="terminal-direct-shield">
                <ShieldCheck size={13} />
                直连加密 · 零过妙搭
              </span>
            </div>
            <div className="cv-term-group">
              <span className={`cv-term-status ${conn}`} data-testid="terminal-status">
                <span className="cv-term-dot" />
                {CONN_LABELS[conn]}
              </span>
              <button type="button" className="cv-term-btn" onClick={handleReconnect}>
                <RefreshCw /> 重连
              </button>
              <button type="button" className="cv-term-btn" onClick={() => termRef.current?.clear()}>
                <Eraser /> 清屏
              </button>
              <button
                type="button"
                className="cv-term-btn"
                onClick={() => {
                  setTerminalMaximized(!ui.maximized);
                  window.requestAnimationFrame(() => syncResize());
                }}
              >
                {ui.maximized ? <Minimize2 /> : <Maximize2 />}
                {ui.maximized ? '恢复' : '最大化'}
              </button>
              <button type="button" className="cv-term-btn danger" onClick={handleTerminate} disabled={terminating}>
                <Power /> {terminating ? '结束中…' : '结束会话'}
              </button>
              <button type="button" className="cv-term-btn" onClick={hideTerminal} aria-label="收起终端">
                <X />
              </button>
            </div>
          </>
        ) : (
          <>
            <button type="button" className="cv-term-btn" onClick={hideTerminal} data-testid="terminal-mobile-back">
              <ArrowLeft /> 返回
            </button>
            <span className={`cv-term-status ${conn}`} data-testid="terminal-status">
              <span className="cv-term-dot" />
              {CONN_LABELS[conn]}
            </span>
            <button type="button" className="cv-term-btn danger" onClick={handleTerminate} disabled={terminating}>
              <Power /> {terminating ? '结束中…' : '结束'}
            </button>
          </>
        )}
      </header>

      {!desktop ? (
        <div className="cv-term-sub">
          <button
            type="button"
            className="cv-term-cwd"
            onClick={() => setCwdSheetOpen(true)}
            data-testid="terminal-cwd-btn"
          >
            <span>主节点 · {shortCwdName(activeCwd)}</span>
            <ChevronDown size={12} />
          </button>
          <span className="cv-term-shield" data-testid="terminal-direct-shield">
            <ShieldCheck size={12} />
            直连 · 零过妙搭
          </span>
        </div>
      ) : null}

      {banner ? (
        <div className={`cv-term-banner ${banner.tone}`} role="status" data-testid="terminal-banner">
          <span>{banner.text}</span>
          {conn !== 'connected' ? (
            <button type="button" className="cv-term-btn" onClick={handleReconnect}>
              重试
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="cv-term-stage">
        <div className="cv-term-canvas" ref={hostRef} />
      </div>

      {pasteOpen ? (
        <form className="cv-term-paste-bar" onSubmit={submitFallbackPaste}>
          <input
            type="text"
            value={pasteText}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setPasteText(e.target.value)}
            placeholder="在此粘贴后点发送（直连本机，不经妙搭）"
            autoFocus
          />
          <button type="submit" className="cv-term-btn">发送</button>
          <button type="button" className="cv-term-btn" onClick={() => setPasteOpen(false)}>取消</button>
        </form>
      ) : null}

      {!desktop ? (
        <div className="cv-term-aux" data-testid="terminal-aux-bar" aria-label="手机终端辅助键栏">
          {showSnippets ? (
            <div className="cv-term-snips">
              {QUICK_SNIPPETS.map((item) => (
                <button
                  key={item.label}
                  type="button"
                  className="cv-term-key snip"
                  onClick={() => {
                    sendInput(item.send);
                    termRef.current?.focus();
                  }}
                >
                  {item.label}
                </button>
              ))}
            </div>
          ) : null}
          <div className="cv-term-aux-row">
            <button
              type="button"
              className={`cv-term-key${stickyCtrl ? ' is-sticky' : ''}`}
              aria-pressed={stickyCtrl}
              onClick={toggleStickyCtrl}
            >
              Ctrl
            </button>
            <button
              type="button"
              className="cv-term-key danger"
              onClick={() => {
                sendInput('\x03');
                termRef.current?.focus();
              }}
            >
              ^C
            </button>
            <button type="button" className="cv-term-key" onClick={() => sendSpecial('TAB')}>Tab</button>
            <button type="button" className="cv-term-key" onClick={() => sendSpecial('ESC')}>Esc</button>
            <button type="button" className="cv-term-key" aria-label="上方向键" onClick={() => sendSpecial('UP')}>↑</button>
            <button type="button" className="cv-term-key" aria-label="下方向键" onClick={() => sendSpecial('DOWN')}>↓</button>
            <button type="button" className="cv-term-key" aria-label="左方向键" onClick={() => sendSpecial('LEFT')}>←</button>
            <button type="button" className="cv-term-key" aria-label="右方向键" onClick={() => sendSpecial('RIGHT')}>→</button>
            <button type="button" className="cv-term-key" onClick={() => void handlePaste()}>粘贴</button>
            <button
              type="button"
              className="cv-term-key"
              aria-pressed={showSnippets}
              onClick={() => setShowSnippets((v: boolean) => !v)}
            >
              常用
            </button>
            <button type="button" className="cv-term-key" aria-label="收起键盘" onClick={hideSoftKeyboard}>
              <Keyboard size={16} />
            </button>
          </div>
        </div>
      ) : null}

      {cwdSheetOpen ? (
        <Sheet title="切换工作目录" onClose={() => setCwdSheetOpen(false)}>
          <div className="cv-term-sheet-list">
            {workspaces.map((ws) => (
              <button
                key={ws.path}
                type="button"
                className={`cv-term-sheet-item${ws.path === activeCwd ? ' is-selected' : ''}`}
                onClick={() => handleSwitchCwd(ws.path)}
              >
                <span style={{ minWidth: 0 }}>
                  <strong>{ws.name}</strong>
                  <div className="cv-term-sheet-path">{ws.path}</div>
                </span>
                {ws.path === activeCwd ? <span style={{ color: 'var(--a1)', fontWeight: 600 }}>当前</span> : null}
              </button>
            ))}
          </div>
        </Sheet>
      ) : null}
    </section>
  );
};

export default TerminalPane;
