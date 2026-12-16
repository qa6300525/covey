import { useEffect, useRef, useState } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import type { TurnLiveSseEvent, TurnsResponse } from '@shared/api.interface';
import { isPeerTopic } from '@client/src/api/peer';
import { turnsKey } from './use-workbench';
import {
  applyLiveEventToTurns,
  createSseBreaker,
  SSE_PROBE_TIMEOUT_MS,
  type StreamMode,
} from './turnStreamLogic';

const globalBreaker = createSseBreaker();

export interface TurnStreamState {
  mode: StreamMode;
  sseConnected: boolean;
  sseDegraded: boolean;
}

/**
 * v63 Wave 3：话题活跃轮次 EventSource 直连 Hook：
 * - 仅在话题处于活跃态/突发窗且非副节点话题时建立长连接，空闲话题 0 长连接；
 * - 建连后 3 秒内无首帧（典型网关缓冲/拦截）或 60s 内异常断连 ≥3 次，自动熔断 5 分钟降级 300ms `/turns?live_only=1`；
 * - 收到 `event: live` 直接零 RTT 写入 React Query `turnsKey(topicKey)` 缓存；收到 `done` 或 `resync` 拉取一次完整 `/turns`。
 */
export function useTurnStream(topicKey: string, active: boolean): TurnStreamState {
  const qc: QueryClient = useQueryClient();
  const [mode, setMode] = useState<StreamMode>(() => {
    if (!active || !topicKey || isPeerTopic(topicKey)) return 'idle';
    return globalBreaker.isDegraded() ? 'degraded' : 'connecting';
  });
  const lastIdRef = useRef<{ turnSeq: number; liveSeq: number } | null>(null);

  useEffect(() => {
    if (!active || !topicKey || isPeerTopic(topicKey)) {
      setMode('idle');
      return undefined;
    }
    if (typeof window === 'undefined' || typeof EventSource === 'undefined') {
      setMode('degraded');
      return undefined;
    }
    if (globalBreaker.isDegraded()) {
      setMode('degraded');
      return undefined;
    }

    let closed = false;
    let es: EventSource | null = null;
    let probeTimer: number | null = null;
    let reconnectTimer: number | null = null;

    const clearTimers = (): void => {
      if (probeTimer !== null) {
        window.clearTimeout(probeTimer);
        probeTimer = null;
      }
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
    };

    const connect = (): void => {
      if (closed) return;
      if (globalBreaker.isDegraded()) {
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
      const markAlive = (): void => {
        if (!receivedFirstFrame) {
          receivedFirstFrame = true;
          if (probeTimer !== null) {
            window.clearTimeout(probeTimer);
            probeTimer = null;
          }
          globalBreaker.noteConnected();
          setMode('sse');
        }
      };

      probeTimer = window.setTimeout(() => {
        probeTimer = null;
        if (closed || receivedFirstFrame) return;
        globalBreaker.noteProbeTimeout();
        es?.close();
        es = null;
        setMode('degraded');
      }, SSE_PROBE_TIMEOUT_MS);

      es.addEventListener('connected', () => {
        if (!closed) markAlive();
      });

      es.addEventListener('live', (raw: Event) => {
        if (closed) return;
        markAlive();
        const me = raw as MessageEvent;
        try {
          const ev = JSON.parse(String(me.data)) as TurnLiveSseEvent;
          lastIdRef.current = { turnSeq: ev.turn_seq, liveSeq: ev.live_seq };
          let needResync = false;
          qc.setQueryData<TurnsResponse>(turnsKey(topicKey), (prev) => {
            const out = applyLiveEventToTurns(prev, ev);
            needResync = out.needResync;
            return out.next;
          });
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
        void qc.invalidateQueries({ queryKey: turnsKey(topicKey) });
      });

      es.addEventListener('reconnect', () => {
        if (closed) return;
        clearTimers();
        es?.close();
        es = null;
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          connect();
        }, 120);
      });

      es.onerror = () => {
        if (closed) return;
        clearTimers();
        es?.close();
        es = null;
        const tripped = globalBreaker.noteError();
        if (tripped) {
          setMode('degraded');
          return;
        }
        setMode('connecting');
        reconnectTimer = window.setTimeout(() => {
          reconnectTimer = null;
          connect();
        }, 800);
      };
    };

    connect();
    return () => {
      closed = true;
      clearTimers();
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
