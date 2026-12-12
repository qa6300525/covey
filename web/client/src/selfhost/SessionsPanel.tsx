import React, { useCallback, useEffect, useState } from 'react';
import { clearImChatCache } from '@client/src/cv/imChat';
import { clearNoteDraftScope } from '@client/src/cv/noteStore';
import { clearStored, dropBoot } from '@client/src/data/snapCache';
import { Confirm } from '@client/src/cv/settingsOps';
import { useSettings } from '@client/src/hooks/use-workbench';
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

type ConfirmKind = 'current' | 'all' | null;

const when = (iso: string): string => new Date(iso).toLocaleString('zh-CN', { hour12: false });

/** 设置页「通用」里的“账号安全”（仅自托管构建 __SELFHOST__） */
const SessionsPanel: React.FC = () => {
  const settingsQ = useSettings();
  const reloginHint: string = settingsQ.data?.data?.feishu_enabled === false ? '需重新在终端确认登录' : '需重新用飞书登录';
  const [rows, setRows] = useState<Row[] | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [asking, setAsking] = useState<ConfirmKind>(null);
  const [err, setErr] = useState<string>('');

  const load = useCallback(async (): Promise<void> => {
    setErr('');
    try {
      const res = await axiosForBackend.get<{ sessions: Row[] }>('/api/auth/sessions');
      setRows(res.data.sessions);
    } catch {
      setErr('读取已登录设备失败，请重试');
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const logoutCurrent = async (): Promise<void> => {
    setBusy(true);
    setErr('');
    try {
      await axiosForBackend.post('/api/auth/logout');
      dropBoot();
      clearStored();
      await clearNoteDraftScope();
      await clearImChatCache({ all: true });
      window.location.assign('/');
    } catch {
      setErr('退出当前设备失败，请稍后重试');
      setBusy(false);
    }
  };

  const logoutAll = async (): Promise<void> => {
    setBusy(true);
    setErr('');
    try {
      await axiosForBackend.post('/api/auth/logout-all');
      dropBoot();
      clearStored();
      await clearNoteDraftScope();
      await clearImChatCache({ all: true });
      window.location.assign('/');
    } catch {
      setErr('全部登出失败，请稍后重试');
      setBusy(false);
    }
  };

  return (
    <>
      <h3 className="st-h">账号安全</h3>
      <p className="st-lead">登录 30 天有效；可只退出当前设备，怀疑设备异常时可全部登出。</p>
      <div className="st-list st-card">
        {rows === null ? (
          <div className="st-item">
            <div className="st-item-t">
              <span className={err ? 'st-bad' : 'st-faint'}>{err || '读取中…'}</span>
            </div>
            {err ? <button type="button" className="btn sm" onClick={() => void load()}>重试</button> : null}
          </div>
        ) : rows.length === 0 ? (
          <div className="st-item">
            <span className="st-faint">当前没有其他已登录设备</span>
          </div>
        ) : rows.map((r) => (
          <div className="st-item" key={r.id}>
            <div className="st-item-t">
              <div className="st-item-l">{r.browser} · {r.os}{r.current ? '（当前）' : ''}</div>
              <div className="st-item-d">来源 {r.ip || '未知'} · 登录于 {when(r.created_at)} · 最近使用 {when(r.last_used_at)}</div>
            </div>
          </div>
        ))}
        <div className="st-item">
          <div className="st-item-t">
            <div className="st-item-l">退出当前设备</div>
            <div className="st-item-d">只退出这台浏览器，其他已登录设备不受影响</div>
          </div>
          {asking !== 'current' ? (
            <div className="st-item-c">
              <button type="button" className="btn sm" disabled={busy} onClick={() => setAsking('current')} data-testid="logout-current-btn">退出当前设备</button>
            </div>
          ) : null}
        </div>
        {asking === 'current' ? (
          <div className="st-confirm-row">
            <Confirm
              text={`退出当前设备的登录态（${reloginHint}）？`}
              ok="确认退出当前设备"
              busy={busy}
              onOk={() => void logoutCurrent()}
              onNo={() => setAsking(null)}
            />
          </div>
        ) : null}
        <div className="st-item">
          <div className="st-item-t">
            <div className="st-item-l">全部登出</div>
            <div className="st-item-d">清除所有浏览器登录态，{reloginHint}</div>
          </div>
          {asking !== 'all' ? (
            <div className="st-item-c">
              <button type="button" className="btn sm danger" disabled={busy} onClick={() => setAsking('all')}>全部登出</button>
            </div>
          ) : null}
        </div>
        {asking === 'all' ? (
          <div className="st-confirm-row">
            <Confirm
              text="登出所有已登录浏览器（包括当前设备）？"
              ok="确认全部登出"
              busy={busy}
              onOk={() => void logoutAll()}
              onNo={() => setAsking(null)}
            />
          </div>
        ) : null}
      </div>
      {err && rows !== null ? (
        <p className="st-bad" role="alert">
          {err}
          {' '}
          <button type="button" className="st-link" onClick={() => void load()}>重试</button>
        </p>
      ) : null}
    </>
  );
};
export default SessionsPanel;
