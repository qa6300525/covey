import { useEffect, useRef, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { TurnLiveSseEvent, TurnsResponse } from '@shared/api.interface';
import { isPeerTopic } from '@client/src/api/peer';
import { turnsKey } from './use-workbench';
import {
  applyLiveEventToTurns,
  createSseBreaker,
  SSE_PROBE_TIMEOUT_MS,
  type SseBreaker,
  type StreamMode,
} from './turnStreamLogic';

// 按话题独立熔断退避：单话题偶发超时或断连不拖垮其他所有话题
const topicBreakers = new Map<string, SseBreaker>();
const connectedTopics = new Set<string>();

function breakerForTopic(topicKey: string): SseBreaker {
  let b = topicBreakers.get(topicKey);
  if (!b) {
    if (topicBreakers.size > 64) {
      const first = topicBreakers.keys().next().value;
      if (first !== undefined) topicBreakers.delete(first);
    }
    b = createSseBreaker();
    topicBreakers.set(topicKey, b);
  }
  return b;
}

/** 供 use-workbench 轮询唤醒器查询该话题是否已处于 SSE 直连态，避免无谓的全量重拉 */
export function isTopicSseConnected(topicKey: string): boolean {
  return connectedTopics.has(topicKey);
}

export interface TurnStreamState {
  mode: StreamMode;
  sseConnected: boolean;
  sseDegraded: boolean;
}

/**
 * v63 Wave 3：话题活跃轮次 EventSource 直连 Hook：
 * - 仅在话题处于活跃态/突发窗且非副节点话题时建立长连接，空闲话题 0 长连接；
 * - 建连后 3 秒内无首帧（典型网关缓冲/拦截）或 60s 内异常断连 ≥3 次，按话题独立熔断降级 300ms `/turns?live_only=1`；
 * - 切回前台（visibilitychange）或网络恢复（online）时自动复位熔断并重连；
 * - 收到 `event: live` 直接零 RTT 写入 React Query `turnsKey(topicKey)` 缓存；收到 `done` 或 `resync` 拉取一次完整 `/turns`。
 */
export function useTurnStream(topicKey: string, active: boolean): TurnStreamState {
  const qc: QueryClient = useQueryClient();
  const [mode, setMode] = useState<StreamMode>(() => {
    if (!active || !topicKey || isPeerTopic(topicKey)) return 'idle';
    return breakerForTopic(topicKey).isDegraded() ? 'degraded' : 'connecting';
  });
  const lastIdRef = useRef<{ turnSeq: number; liveSeq: number } | null>(null);
  const lastTopicRef = useRef<string>(topicKey);
  if (lastTopicRef.current !== topicKey) {
    lastTopicRef.current = topicKey;
    lastIdRef.current = null;
  }

  useEffect(() => {
    if (!active || !topicKey || isPeerTopic(topicKey)) {
      connectedTopics.delete(topicKey);
      setMode('idle');
      return undefined;
    }
    if (typeof window === 'undefined' || typeof EventSource === 'undefined') {
      connectedTopics.delete(topicKey);
      setMode('degraded');
      return undefined;
    }

    const breaker = breakerForTopic(topicKey);
    let closed = false;
    let es: EventSource | null = null;
    let probeTimer: number | null = null;
    let reconnectTimer: number | null = null;
    let reconcileAfterReconnectTimer: number | null = null;

    const clearTimers = (): void => {
      if (probeTimer !== null) {
        window.clearTimeout(probeTimer);
        probeTimer = null;
      }
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (reconcileAfterReconnectTimer !== null) {
        window.clearTimeout(reconcileAfterReconnectTimer);
        reconcileAfterReconnectTimer = null;
      }
    };

    const connect = (fromReconnect = false): void => {
      if (closed) return;
      if (breaker.isDegraded()) {
        connectedTopics.delete(topicKey);
        setMode('degraded');
        return;
      }
      setMode('connecting');
      const params = new URLSearchParams();
      if (lastIdRef.current) {
        params.set('turn_seq', String(lastIdRef.current.turnSeq));
        params.set('last_live_seq', String(lastIdRef.current.liveSeq));
      }
      const qs = params.toString();
      const url = `/api/topics/${encodeURIComponent(topicKey)}/stream${qs ? `?${qs}` : ''}`;
      es = new EventSource(url, { withCredentials: true });

      let receivedFirstFrame = false;
      let receivedLiveAfterConnect = false;
      const markAlive = (): void => {
        if (!receivedFirstFrame) {
          receivedFirstFrame = true;
          if (probeTimer !== null) {
            window.clearTimeout(probeTimer);
            probeTimer = null;
          }
          breaker.noteConnected();
          connectedTopics.add(topicKey);
          setMode('sse');
        }
      };

      probeTimer = window.setTimeout(() => {
        probeTimer = null;
        if (closed || receivedFirstFrame) return;
        breaker.noteProbeTimeout();
        connectedTopics.delete(topicKey);
        es?.close();
        es = null;
        setMode('degraded');
      }, SSE_PROBE_TIMEOUT_MS);

      es.addEventListener('connected', () => {
        if (closed) return;
        markAlive();
        // 平滑重连空窗期（120ms）若任务恰好结束导致无热缓存下发，500ms 后轻校对一次防卡在 running 15 秒
        if (fromReconnect && reconcileAfterReconnectTimer === null) {
          reconcileAfterReconnectTimer = window.setTimeout(() => {
            reconcileAfterReconnectTimer = null;
            if (!closed && !receivedLiveAfterConnect) {
              void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
            }
          }, 500);
        }
      });

      es.addEventListener('live', (raw: Event) => {
        if (closed) return;
        markAlive();
        receivedLiveAfterConnect = true;
        if (reconcileAfterReconnectTimer !== null) {
          window.clearTimeout(reconcileAfterReconnectTimer);
          reconcileAfterReconnectTimer = null;
        }
        const me = raw as MessageEvent;
        try {
          const ev = JSON.parse(String(me.data)) as TurnLiveSseEvent;
          let applied = false;
          let needResync = false;
          qc.setQueryData<TurnsResponse>(turnsKey(topicKey), (prev) => {
            if (!prev) return prev;
            const out = applyLiveEventToTurns(prev, ev);
            applied = out.next !== prev;
            needResync = out.needResync;
            return out.next;
          });
          // 仅在缓存已加载且帧生效时推进 lastIdRef，避免首屏加载前误推进游标导致重连跳过首帧快照
          if (applied) {
            lastIdRef.current = { turnSeq: ev.turn_seq, liveSeq: ev.live_seq };
          }
          if (needResync) {
            void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
          }
        } catch {
          // 忽略格式异常帧
        }
      });

      es.addEventListener('done', () => {
        if (closed) return;
        markAlive();
        lastIdRef.current = null;
        void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
      });

      es.addEventListener('reconnect', () => {
        if (closed) return;
        clearTimers();
        es?.close();
        es = null;
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          connect(true);
        }, 120);
      });

      es.onerror = () => {
        if (closed) return;
        clearTimers();
        connectedTopics.delete(topicKey);
        es?.close();
        es = null;
        const tripped = breaker.noteError();
        if (tripped) {
          setMode('degraded');
          return;
        }
        setMode('connecting');
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          connect(true);
        }, 800);
      };
    };

    const onResume = (): void => {
      if (closed) return;
      if (typeof document !== 'undefined' && document.hidden) return;
      if (es && es.readyState === EventSource.OPEN) return;
      breaker.reset();
      clearTimers();
      es?.close();
      es = null;
      connect(true);
    };

    if (breaker.isDegraded()) {
      connectedTopics.delete(topicKey);
      setMode('degraded');
    } else {
      connect(false);
    }

    document.addEventListener('visibilitychange', onResume);
    window.addEventListener('online', onResume);
    return () => {
      closed = true;
      connectedTopics.delete(topicKey);
      clearTimers();
      document.removeEventListener('visibilitychange', onResume);
      window.removeEventListener('online', onResume);
      es?.close();
      es = null;
    };
  }, [topicKey, active, qc]);

  return {
    mode,
    sseConnected: mode === 'sse',
    sseDegraded: mode === 'degraded',
  };
}
