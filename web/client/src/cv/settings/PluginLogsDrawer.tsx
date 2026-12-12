/**
 * 插件脱敏日志抽屉：
 * - 桌面端从右侧滑出 560px（可一键扩宽），手机端转为贴底面板；
 * - 顶部常驻脱敏说明，支持来源筛选、300ms 防抖关键词过滤、手动刷新与受限 3 秒自动刷新（切后台/降级暂停，满 3 分钟自动停）；
 * - 距底 24px 内自动跟随新行，翻看历史不抢滚；纯浏览器端复制与 .log 导出。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Copy, Download, Maximize2, Minimize2, Pause, Play, RefreshCw, ShieldAlert, X } from 'lucide-react';
import type { PluginLogLine, PluginLogsResult } from '@shared/api.interface';
import { getServerDegraded } from '@client/src/api/workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { Drawer, DrawerContent, DrawerTitle } from '@/components/ui/drawer';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from '../m/Sheet';
import { toast } from 'sonner';
import { formatLogClock, splitRedactedText } from '../plugins';
import { sendOp } from '../sendOp';

const AUTO_REFRESH_MS = 3000;
const AUTO_REFRESH_MAX_MS = 3 * 60 * 1000;
const MAX_KEPT_LINES = 2000;

export const PluginLogsDrawer: React.FC<{
  open: boolean;
  pluginId: string;
  pluginName: string;
  onClose: () => void;
}> = ({ open, pluginId, pluginName, onClose }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [wide, setWide] = useState<boolean>(false);
  const [src, setSrc] = useState<'all' | 'program' | 'hub'>('all');
  const [queryInput, setQueryInput] = useState<string>('');
  const [query, setQuery] = useState<string>('');
  const [lines, setLines] = useState<PluginLogLine[]>([]);
  const [kept, setKept] = useState<number>(0);
  const [truncated, setTruncated] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');
  const [autoOn, setAutoOn] = useState<boolean>(false);
  const [autoPausedNote, setAutoPausedNote] = useState<string>('');

  const nextSeqRef = useRef<number>(0);
  const autoStartRef = useRef<number>(0);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const stickBottomRef = useRef<boolean>(true);
  const fetchingRef = useRef<boolean>(false);

  // 关键词输入 300ms 防抖
  useEffect(() => {
    const id: number = window.setTimeout(() => setQuery(queryInput.trim()), 300);
    return () => window.clearTimeout(id);
  }, [queryInput]);

  const fetchLogs = useCallback(async (incremental: boolean): Promise<void> => {
    if (fetchingRef.current) return;
    fetchingRef.current = true;
    if (!incremental) setLoading(true);
    setErr('');
    const sinceSeq: number = incremental ? nextSeqRef.current : 0;
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'logs_fetch',
          plugin_id: pluginId,
          ...(sinceSeq > 0 ? { since_seq: sinceSeq } : {}),
          limit: 200,
          src,
          ...(query ? { q: query } : {}),
        },
      },
      qc,
      undefined,
      undefined,
      20_000,
    );
    fetchingRef.current = false;
    setLoading(false);
    if (res.phase !== 'done') {
      setErr(res.message || '日志暂时没拉到，稍后再试');
      return;
    }
    const data = res.data as PluginLogsResult | undefined;
    const incoming: PluginLogLine[] = Array.isArray(data?.lines) ? data.lines : [];
    if (typeof data?.next_seq === 'number') nextSeqRef.current = data.next_seq;
    if (typeof data?.kept === 'number') setKept(data.kept);
    setTruncated(Boolean(data?.truncated));
    if (incremental && sinceSeq > 0) {
      if (incoming.length) {
        setLines((prev: PluginLogLine[]) => {
          const seen = new Set<number>(prev.map((l: PluginLogLine) => l.seq));
          const merged: PluginLogLine[] = [...prev, ...incoming.filter((l: PluginLogLine) => !seen.has(l.seq))];
          return merged.length > MAX_KEPT_LINES ? merged.slice(-MAX_KEPT_LINES) : merged;
        });
      }
    } else {
      setLines(incoming);
    }
  }, [pluginId, src, query, qc]);

  // 打开抽屉或切换筛选条件时重拉全量最近 200 行
  useEffect(() => {
    if (!open) return;
    nextSeqRef.current = 0;
    stickBottomRef.current = true;
    void fetchLogs(false);
  }, [open, pluginId, src, query, fetchLogs]);

  // 关闭时停止自动刷新
  useEffect(() => {
    if (!open) {
      setAutoOn(false);
      setAutoPausedNote('');
    }
  }, [open]);

  // 受限串行 setTimeout 自动刷新：后台标签页或容器降级时暂停，连续 3 分钟后自动停止
  useEffect(() => {
    if (!open || !autoOn) return undefined;
    let alive = true;
    let timer = 0;
    const tick = async (): Promise<void> => {
      if (!alive) return;
      if (Date.now() - autoStartRef.current >= AUTO_REFRESH_MAX_MS) {
        setAutoOn(false);
        setAutoPausedNote('自动刷新已满 3 分钟并自动停止，需要继续看再点一次开启');
        return;
      }
      if (document.visibilityState === 'hidden') {
        setAutoPausedNote('标签页在后台，自动刷新已暂停');
        timer = window.setTimeout(() => void tick(), AUTO_REFRESH_MS);
        return;
      }
      if (getServerDegraded() !== 'ok') {
        setAutoPausedNote('服务端负载偏高，已暂停自动刷新，可手动点刷新');
        setAutoOn(false);
        return;
      }
      setAutoPausedNote('');
      await fetchLogs(true);
      if (alive) timer = window.setTimeout(() => void tick(), AUTO_REFRESH_MS);
    };
    timer = window.setTimeout(() => void tick(), AUTO_REFRESH_MS);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [open, autoOn, fetchLogs]);

  // 智能贴底：仅当用户停在底部 24px 以内时跟随新行
  useEffect(() => {
    const el: HTMLDivElement | null = boxRef.current;
    if (!el || !stickBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [lines]);

  const onScroll = (): void => {
    const el: HTMLDivElement | null = boxRef.current;
    if (!el) return;
    stickBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
  };

  const toggleAuto = (): void => {
    if (autoOn) {
      setAutoOn(false);
      setAutoPausedNote('');
      return;
    }
    autoStartRef.current = Date.now();
    setAutoPausedNote('');
    setAutoOn(true);
  };

  const visibleLines: PluginLogLine[] = useMemo(() => {
    const kw: string = query.toLowerCase();
    return lines.filter((l: PluginLogLine) => {
      if (src !== 'all' && l.src !== src) return false;
      if (kw && !l.text.toLowerCase().includes(kw)) return false;
      return true;
    });
  }, [lines, src, query]);

  const plainLogText = (): string =>
    visibleLines.map((l: PluginLogLine) => `${formatLogClock(l.at)} [${l.src === 'hub' ? '宿主' : '插件'}] ${l.text}`).join('\n');

  const copyLogs = async (): Promise<void> => {
    const txt: string = plainLogText();
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      toast.success(`已复制 ${visibleLines.length} 行日志`);
    } catch {
      toast.error('浏览器未允许复制，请手动拖选');
    }
  };

  const exportLogs = (): void => {
    const txt: string = plainLogText();
    if (!txt) return;
    const blob = new Blob([txt], { type: 'text/plain;charset=utf-8' });
    const url: string = URL.createObjectURL(blob);
    const a: HTMLAnchorElement = document.createElement('a');
    a.href = url;
    a.download = `${pluginId}-logs.log`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  if (!open) return null;

  const subText = `${kept > 0 ? `当前内存留存 ${kept} 行` : '按需从本机 Bridge 拉取'}${truncated ? ' · 更早日志已轮转' : ''}`;
  const drawerBody = (
    <div className="plg-drawer-bd">
      <div className="plg-notice neutral" data-testid="logs-redaction-banner">
        <ShieldAlert aria-hidden="true" />
        <span>最多保留近 2000 行（重启清空），敏感凭据入环前已脱敏为 ***</span>
      </div>
      <div className="plg-log-tools">
        <div className="st-seg" role="group" aria-label="日志来源筛选">
          {([
            ['all', '全部'],
            ['program', '插件进程'],
            ['hub', '宿主事件'],
          ] as const).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={src === k ? 'on' : ''}
              aria-pressed={src === k}
              onClick={() => setSrc(k)}
            >
              {label}
            </button>
          ))}
        </div>
        <input
          type="search"
          className="plg-input plg-log-search"
          value={queryInput}
          placeholder="过滤关键词…"
          aria-label="过滤日志关键词"
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQueryInput(e.target.value)}
        />
      </div>
      <div className="plg-log-actions">
        <button type="button" className="btn sm" disabled={loading} onClick={() => void fetchLogs(false)}>
          <RefreshCw className={loading ? 'plg-spin' : undefined} aria-hidden="true" />
          <span>刷新</span>
        </button>
        <button
          type="button"
          className={`btn sm${autoOn ? ' pri' : ''}`}
          aria-pressed={autoOn}
          onClick={toggleAuto}
        >
          {autoOn ? <Pause aria-hidden="true" /> : <Play aria-hidden="true" />}
          <span>{autoOn ? '停止自动刷新' : '自动刷新（3 秒）'}</span>
        </button>
        <span className="plg-flex-spacer" />
        <button type="button" className="btn sm" disabled={!visibleLines.length} onClick={() => void copyLogs()}>
          <Copy aria-hidden="true" />
          <span>复制当前日志</span>
        </button>
        <button type="button" className="btn sm" disabled={!visibleLines.length} onClick={exportLogs}>
          <Download aria-hidden="true" />
          <span>导出 .log</span>
        </button>
      </div>
      {autoPausedNote ? <p className="plg-log-note">{autoPausedNote}</p> : null}
      {err ? (
        <div className="plg-notice fail" role="alert">
          <span>{err}</span>
        </div>
      ) : null}
      <div ref={boxRef} className="plg-log-box" onScroll={onScroll} data-testid="plugin-logs-viewport">
        {loading && !visibleLines.length ? (
          <div className="plg-log-empty">正在读取脱敏日志…</div>
        ) : !visibleLines.length ? (
          <div className="plg-log-empty">还没有匹配的日志记录</div>
        ) : (
          visibleLines.map((line: PluginLogLine) => (
            <div key={line.seq} className="plg-log-line">
              <span className="plg-log-ts">{formatLogClock(line.at)}</span>
              <span className={`plg-log-src short ${line.src}`}>{line.src === 'hub' ? '宿主' : '插件'}</span>
              <span className="plg-log-txt">
                {splitRedactedText(line.text).map((seg, i: number) =>
                  seg.redacted
                    ? <mark key={i} className="plg-log-redacted">{seg.text}</mark>
                    : <React.Fragment key={i}>{seg.text}</React.Fragment>,
                )}
              </span>
            </div>
          ))
        )}
      </div>
    </div>
  );

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open={open} onClose={onClose} />
        <Drawer open={open} onOpenChange={(next: boolean) => { if (!next) onClose(); }} side="right">
          <DrawerContent
            closable={false}
            noPadding
            aria-label={`${pluginName} 脱敏日志`}
            data-testid="plugin-logs-drawer"
            className={`plg-drawer plg-drawer-base${wide ? ' plg-drawer-wide' : ''}`}
          >
            <DrawerTitle className="sr-only">{pluginName} · 脱敏日志</DrawerTitle>
            <header className="plg-drawer-hd">
              <div className="plg-drawer-hdt">
                <h3>{pluginName} · 脱敏日志</h3>
                <span className="plg-drawer-sub">{subText}</span>
              </div>
              <div className="plg-drawer-acts">
                <button
                  type="button"
                  className="plg-ico-close"
                  aria-label={wide ? '恢复默认宽度' : '扩宽查看'}
                  title={wide ? '恢复默认宽度' : '扩宽查看'}
                  onClick={() => setWide((v: boolean) => !v)}
                >
                  {wide ? <Minimize2 aria-hidden="true" /> : <Maximize2 aria-hidden="true" />}
                </button>
                <button type="button" className="plg-ico-close" aria-label="关闭日志抽屉" onClick={onClose}>
                  <X aria-hidden="true" />
                </button>
              </div>
            </header>
            {drawerBody}
          </DrawerContent>
        </Drawer>
      </>
    );
  }

  return (
    <Sheet open={open} onClose={onClose} title={`${pluginName} · 脱敏日志`} className="plg-sheet">
      <div className="plg-sheet-inner" data-testid="plugin-logs-drawer">
        <p className="plg-sheet-sub">{subText}</p>
        {drawerBody}
      </div>
    </Sheet>
  );
};
