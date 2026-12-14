import React, { useCallback, useEffect, useState } from 'react';
import { axiosForBackend } from './getAxiosForBackend';

interface Row {
  id: string;
  browser: string;
  os: string;
  ip: string;
  created_at: string;
  last_used_at: string;
  current: boolean;
}

const when = (iso: string): string => new Date(iso).toLocaleString('zh-CN', { hour12: false });

/** 设置页的“已登录的浏览器”：只在自托管构建里出现（收纳于运行诊断页） */
const SessionsPanel: React.FC = () => {
  const [rows, setRows] = useState<Row[] | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [asking, setAsking] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');

  const load = useCallback(async (): Promise<void> => {
    try {
      const res = await axiosForBackend.get<{ sessions: Row[] }>('/api/auth/sessions');
      setRows(res.data.sessions);
      setErr('');
    } catch {
      setErr('读取失败');
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const logoutAll = async (): Promise<void> => {
    setBusy(true);
    try {
      await axiosForBackend.post('/api/auth/logout-all');
      window.location.reload();
    } catch {
      setErr('登出失败');
      setBusy(false);
    }
  };

  return (
    <section className="st-sec" id="st-sec-sessions" data-testid="settings-sessions-panel">
      <div className="st-sec-hd">
        <h3 className="st-h">已登录的浏览器</h3>
        <span className="st-mode-badge">自托管会话</span>
      </div>
      <div className="st-list">
        {rows === null ? (
          <div className="st-r st-tr"><span className="st-faint">{err || '读取中…'}</span></div>
        ) : rows.length ? (
          rows.map((r) => (
            <div className="st-ws" key={r.id}>
              <div className="st-wh">
                <b className="st-wn">{r.browser} · {r.os}</b>
                {r.current ? <span className="st-tag">当前</span> : null}
              </div>
              <div className="st-usev">
                来源 {r.ip || '未知'} · 登录于 {when(r.created_at)} · 最近使用 {when(r.last_used_at)}
              </div>
            </div>
          ))
        ) : (
          <div className="st-r st-tr"><span className="st-faint">暂无已登录会话</span></div>
        )}
        <div className="st-bar">
          {asking ? (
            <>
              <span className="st-why">登出所有浏览器（包括当前这个）？</span>
              <button type="button" className="btn sm danger" disabled={busy} onClick={() => void logoutAll()}>
                {busy ? '登出中…' : '确定登出'}
              </button>
              <button type="button" className="btn sm st-quiet" disabled={busy} onClick={() => setAsking(false)}>取消</button>
            </>
          ) : (
            <>
              <span className="st-why">登录 30 天有效；换设备或怀疑异常登录时可全部登出。</span>
              <button type="button" className="btn sm" disabled={busy} onClick={() => setAsking(true)}>全部登出</button>
            </>
          )}
        </div>
      </div>
      {err && rows !== null ? <p className="st-note">{err}</p> : null}
    </section>
  );
};
export default SessionsPanel;
