import React, { useEffect, useRef, useState } from 'react';
import { axiosForBackend } from './getAxiosForBackend';

type Phase = 'idle' | 'waiting' | 'denied' | 'expired' | 'error';

/** 把 `/pair` 重定向带回的错误码翻译成明确提示 */
function pairErrorText(reason: string, feishuEnabled: boolean): string {
  if (!reason) return '';
  if (reason === 'expired') {
    return feishuEnabled
      ? '这条一次性登录链接已过期，请重新生成链接，或直接用飞书确认登录。'
      : '这条一次性登录链接已过期，请在终端重新运行 covey web login-link，或点下方按钮获取 4 位对照码。';
  }
  if (reason === 'used') {
    return feishuEnabled
      ? '这条一次性登录链接已经用过了，请重新生成链接，或直接用飞书确认登录。'
      : '这条一次性登录链接已经用过了，请在终端重新运行 covey web login-link，或点下方按钮获取 4 位对照码。';
  }
  return feishuEnabled
    ? '一次性登录链接无效，请核对完整链接，或直接用飞书确认登录。'
    : '一次性登录链接无效，请核对完整链接，或点下方按钮获取 4 位对照码。';
}

/** 自托管网页登录：按服务端模式走飞书私聊确认卡或本机终端 `covey web approve <4位对照码>` 放行 */
const LoginPage: React.FC<{ onDone: () => void }> = ({ onDone }) => {
  const [phase, setPhase] = useState<Phase>('idle');
  const [feishuEnabled, setFeishuEnabled] = useState<boolean | null>(null);
  const [pairError, setPairError] = useState<string>('');
  const [code, setCode] = useState<string>('');
  const [msg, setMsg] = useState<string>('');
  const [copied, setCopied] = useState<boolean>(false);
  const timer = useRef<number | null>(null);
  const copyTimer = useRef<number | null>(null);

  const stop = (): void => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
  };
  useEffect(() => () => {
    stop();
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
  }, []);

  useEffect(() => {
    let live = true;
    const qs = new URLSearchParams(window.location.search);
    const reason: string = (qs.get('pair_error') || '').trim();
    if (reason) {
      setPairError(reason);
      qs.delete('pair_error');
      const rest: string = qs.toString();
      window.history.replaceState(null, '', `${window.location.pathname || '/'}${rest ? `?${rest}` : ''}${window.location.hash}`);
    }
    axiosForBackend
      .get<{ feishu_enabled?: boolean }>('/api/auth/mode')
      .then((res) => {
        if (live) setFeishuEnabled(res.data?.feishu_enabled !== false);
      })
      .catch(() => {
        if (live) setFeishuEnabled(true);
      });
    return () => {
      live = false;
    };
  }, []);

  const copyCommand = async (): Promise<void> => {
    if (!code) return;
    try {
      await navigator.clipboard.writeText(`covey web approve ${code}`);
      setCopied(true);
      if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      /* 剪贴板不可用时保留原文供手动复制 */
    }
  };

  const start = async (): Promise<void> => {
    stop();
    setMsg('');
    setPairError('');
    setCopied(false);
    try {
      const res = await axiosForBackend.post<{ id: string; code: string; expires_at: string }>('/api/auth/login-requests');
      setCode(res.data.code);
      setPhase('waiting');
      const id: string = res.data.id;
      // 过了有效期还没结果（比如绑定 cookie 已过期，轮询一直 404）就停下来让人重新点，不无限地问
      const giveUpAt: number = (Date.parse(res.data.expires_at) || Date.now() + 5 * 60 * 1000) + 10 * 1000;
      const poll = async (): Promise<void> => {
        if (Date.now() > giveUpAt) {
          stop();
          setPhase('expired');
          return;
        }
        try {
          const r = await axiosForBackend.get<{ state: string }>(`/api/auth/login-requests/${id}`);
          if (r.data.state === 'approved') {
            stop();
            onDone();
          } else if (r.data.state === 'denied' || r.data.state === 'expired' || r.data.state === 'used') {
            stop();
            setPhase(r.data.state === 'denied' ? 'denied' : 'expired');
          }
        } catch {
          /* 网络抖动，下一轮再问 */
        }
      };
      timer.current = window.setInterval(() => void poll(), 2000);
    } catch (e) {
      const status: number | undefined = (e as { response?: { status?: number; headers?: Record<string, string> } })?.response?.status;
      const wait: string | undefined = (e as { response?: { headers?: Record<string, string> } })?.response?.headers?.['retry-after'];
      setPhase('error');
      setMsg(status === 429 ? `发得太频繁了，请 ${wait ?? '30'} 秒后再试` : '发起登录失败，请稍后再试');
    }
  };

  const modeKnown: boolean = feishuEnabled !== null;
  const useFeishu: boolean = feishuEnabled !== false;
  const notice: string = msg || pairErrorText(pairError, useFeishu);

  return (
    <div className="sh-box sh-login">
      <h1>Covey</h1>
      {phase === 'idle' || phase === 'error' ? (
        <>
          <p className="sh-faint">
            {!modeKnown
              ? '正在读取登录方式…'
              : useFeishu
                ? '用飞书确认登录：Covey 会在私聊里给你发一张确认卡。'
                : '在终端确认登录：发起后页面会显示 4 位对照码，在本机终端运行命令放行。'}
          </p>
          {notice ? <p className="sh-warn" role="alert" data-testid="selfhost-login-warn">{notice}</p> : null}
          <button
            type="button"
            className="sh-btn sh-primary"
            disabled={!modeKnown}
            data-testid="selfhost-login-btn"
            onClick={() => void start()}
          >
            {useFeishu ? '用飞书登录' : '发起登录'}
          </button>
        </>
      ) : null}
      {phase === 'waiting' ? (
        <>
          <p className="sh-faint">对照码</p>
          <div className="sh-code" aria-label="对照码" data-testid="selfhost-login-code">{code}</div>
          {useFeishu ? (
            <p>去飞书私聊，核对卡片上的对照码一致后点“允许”。</p>
          ) : (
            <>
              <p>在本机终端运行以下命令确认登录：</p>
              <div className="sh-cmd-row">
                <code className="sh-cmd" data-testid="selfhost-approve-cmd">{`covey web approve ${code}`}</code>
                <button type="button" className="sh-btn sh-copy" onClick={() => void copyCommand()}>
                  {copied ? '已复制' : '复制'}
                </button>
              </div>
            </>
          )}
          <p className="sh-faint">等待确认中，5 分钟内有效…</p>
        </>
      ) : null}
      {phase === 'denied' ? (
        <>
          <p className="sh-warn">这次登录被拒绝了。</p>
          <button type="button" className="sh-btn" onClick={() => void start()}>重新登录</button>
        </>
      ) : null}
      {phase === 'expired' ? (
        <>
          <p className="sh-warn">这次登录已过期。</p>
          <button type="button" className="sh-btn" onClick={() => void start()}>重新登录</button>
        </>
      ) : null}
    </div>
  );
};
export default LoginPage;
