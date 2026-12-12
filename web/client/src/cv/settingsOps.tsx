import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { newOpId } from '@client/src/hooks/use-workbench';
import { opWords, plainReceipt } from './opWords';
import { sendOp, type OpResult } from './sendOp';

/* 设置页和「记忆」的「路径与设备」共用的发件与几个零件（T985 从 Settings.tsx 挪出来：设置页嵌着记忆，记忆的路径与设备也要发设置操作，
   放在这里两边都引，不互相引）。 */

/* ---------- 发件：每个动作一个 id，保存中 → 回执（Covey 回的话，回执前 Covey 已推新快照）→ 立刻重拉快照，2 秒后再拉一次保险 ---------- */
/** late：等满了 Covey 还没回音（不是失败：操作还在发件箱里，Covey 回来会照做；说法同 opWords，P1-C2） */
export interface Phase {
  phase: 'saving' | 'done' | 'failed' | 'late';
  message: string;
}
export interface Ops {
  st: Record<string, Phase>;
  run: (id: string, payload: Record<string, unknown>) => Promise<void>;
  clear?: (id: string) => void;
}

export function useSettingsOps(): Ops {
  const qc = useQueryClient();
  const [st, setSt] = useState<Record<string, Phase>>({});
  const alive = useRef<boolean>(true);
  // 同一格连点几次：只认最后一次的进度和回执，前一次晚到的回执不再改这一格（T970：点了不锁，可以接着改）
  const seq = useRef<Record<string, number>>({});
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const run = useCallback(
    async (id: string, payload: Record<string, unknown>): Promise<void> => {
      const mine: number = (seq.current[id] = (seq.current[id] ?? 0) + 1);
      const put = (p: Phase): void => {
        if (alive.current && seq.current[id] === mine) setSt((s: Record<string, Phase>) => ({ ...s, [id]: p }));
      };
      // 保存成功提示 2.5 秒后自动收起；失败提示保持常驻直到下次操作或手动收起，避免用户漏看报错
      const fadeDone = (message: string): void => {
        window.setTimeout(() => {
          if (alive.current) {
            setSt((s: Record<string, Phase>) => (s[id]?.phase === 'done' && s[id].message === message ? { ...s, [id]: { phase: 'done', message: '' } } : s));
          }
        }, 2500);
      };
      put({ phase: 'saving', message: '' });
      // Covey 回执前已经推了新快照：跟踪器问到回执就重取设置（opTrack.pullPlan），取回来了才算保存完（格子在这之前显示“保存中”）
      const r: OpResult = await sendOp({ op_id: newOpId(), kind: 'settings', payload }, qc);
      if (r.phase === 'unsent') {
        const message = opWords('unsent', r.message);
        put({ phase: 'failed', message });
        return;
      }
      if (r.phase === 'timeout') {
        put({ phase: 'late', message: opWords('timeout') });
        return;
      }
      await r.settled;
      const message = r.phase === 'done' ? (plainReceipt(r.message) || '已保存') : opWords('failed', r.message);
      put({ phase: r.phase, message });
      if (r.phase === 'done' && message) fadeDone(message);
    },
    [qc],
  );
  const clear = useCallback((id: string): void => {
    setSt((s: Record<string, Phase>) => {
      if (!(id in s)) return s;
      const next = { ...s };
      delete next[id];
      return next;
    });
  }, []);
  return { st, run, clear };
}

export const Receipt: React.FC<{ s?: Phase; cell?: boolean }> = ({ s, cell }) => {
  if (!s) return null;
  if (cell) {
    // 统一轻回执：保存成功浮 2.5 秒短确认（不撑高行高），失败常驻红框
    if (s.phase === 'failed') return <div className="st-pop" role="alert">{s.message}</div>;
    if (s.phase === 'late') return <div className="st-pop late" role="status">{s.message}</div>;
    if (s.phase === 'done' && s.message) return <div className="st-pop ok" role="status">{s.message}</div>;
    return null;
  }
  if (s.phase === 'saving') return <div className="st-rc">保存中…</div>;
  if (s.phase === 'failed') return <div className="st-rc bad" role="alert">{s.message}</div>;
  if (s.phase === 'late') return <div className="st-rc warn" role="status">{s.message}</div>;
  return s.message ? <div className="st-rc ok" role="status">{s.message}</div> : null;
};

/** 两步确认：先点危险动作，行内展开具体动作按钮与取消；文案写清后果 */
export const Confirm: React.FC<{ text: string; ok: string; tone?: 'danger' | 'pri'; busy?: boolean; onOk: () => void; onNo: () => void }> = ({ text, ok, tone = 'danger', busy, onOk, onNo }) => (
  <div className="st-edit st-ask">
    <span className="st-usev">{text}</span>
    <span className="st-ask-acts">
      <button type="button" className={`btn sm ${tone}`} disabled={busy} onClick={onOk}>{ok}</button>
      <button type="button" className="btn sm st-quiet" onClick={onNo}>取消</button>
    </span>
  </div>
);

export const Note: React.FC<{ text?: string }> = ({ text }) => (text ? <p className="st-note">{text}</p> : null);
