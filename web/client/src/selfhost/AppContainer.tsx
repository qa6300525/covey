/**
 * 替代 @lark-apaas/client-toolkit/components/AppContainer：只留页面用到的 Provider（请求缓存），
 * 外加自托管的登录门：先问 /api/me，401 就画登录页，登录后刷新。没有任何平台监控、埋点或水印脚本。
 */
import React, { useEffect, useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { axiosForBackend, UNAUTHORIZED_EVENT } from './getAxiosForBackend';
import { clearImChatCache } from '@client/src/cv/imChat';
import { clearNoteDraftScope } from '@client/src/cv/noteStore';
import { clearStored, dropBoot, hasBoot } from '@client/src/data/snapCache';
import LoginPage from './LoginPage';
import './selfhost.css';

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false }, mutations: { retry: 1 } },
});

type Gate = 'checking' | 'in' | 'out' | 'error';

/** 登录通过后若停在 `/pair` 路径或携带 `?pair_error=`，须跳转回首页避免原地刷新白屏 */
export function shouldReplaceToRoot(pathname: string, search: string): boolean {
  if (/^\/pair(?:\/|$)/iu.test(pathname)) return true;
  return new URLSearchParams(search).has('pair_error');
}

/** 入口页那份骨架（index.html 的 .boot-ph）接着画：页面已经开了 200ms 以上就直接显示，不再等一次 200ms（不然会闪没了再出） */
const BootSkeleton: React.FC = () => {
  let light = false;
  try { light = window.localStorage.getItem('covey.theme') === 'light'; } catch { /* 读不到就按深色 */ }
  const now: boolean = typeof performance !== 'undefined' && performance.now() > 200;
  return (
    <div className={`boot-ph${light ? ' light' : ''}`} style={now ? { animation: 'none', opacity: 1 } : undefined} aria-busy="true" aria-label="正在打开工作台">
      <i /><i /><i /><i />
    </div>
  );
};

const Gated: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  // 非 /pair 路径直接进入渲染并并行校验 /api/me，避免冷启动串行白等；/api/me 或后续任意接口回 401 立即切回登录页并清掉缓存
  const [gate, setGate] = useState<Gate>(() => (shouldReplaceToRoot(window.location.pathname, window.location.search) ? 'checking' : 'in'));
  useEffect(() => {
    let live = true;
    const out = (): void => {
      dropBoot();
      clearStored();
      void clearNoteDraftScope();
      void clearImChatCache({ all: true });
    };
    axiosForBackend
      .get('/api/me')
      .then((res) => {
        if (!live) return;
        queryClient.setQueryData(['me'], res.data);
        if (/^\/pair(?:\/|$)/iu.test(window.location.pathname)) {
          window.location.replace('/');
          return;
        }
        const qs = new URLSearchParams(window.location.search);
        if (qs.has('pair_error')) {
          qs.delete('pair_error');
          const rest: string = qs.toString();
          window.history.replaceState(null, '', `${window.location.pathname || '/'}${rest ? `?${rest}` : ''}${window.location.hash}`);
        }
        setGate('in');
      })
      .catch((e: unknown) => {
        const unauthorized: boolean = (e as { response?: { status?: number } })?.response?.status === 401;
        if (unauthorized) out();
        // 连不上但本地有快照：留在快照上，页面里各处的取数自己会报错重试
        if (live && (unauthorized || !hasBoot())) setGate(unauthorized ? 'out' : 'error');
      });
    const onOut = (): void => {
      out();
      setGate('out');
    };
    window.addEventListener(UNAUTHORIZED_EVENT, onOut);
    return () => {
      live = false;
      window.removeEventListener(UNAUTHORIZED_EVENT, onOut);
    };
  }, []);
  // 还在问登录状态：画和入口页同一个骨架（T1253），不是一行“读取中…”
  if (gate === 'checking') return <BootSkeleton />;
  if (gate === 'error') {
    return (
      <div className="sh-page">
        <div className="sh-box">
          <h2>连不上网页服务</h2>
          <p className="sh-faint">网页进程没有回应，可能正在重启或升级；飞书里的话题照常，不受影响。等几秒点“重试”；一直连不上，检查一下本机网页服务是否在运行，或稍后刷新重试。</p>
          <button type="button" className="sh-btn" onClick={() => window.location.reload()}>重试</button>
        </div>
      </div>
    );
  }
  if (gate === 'out') {
    const onDone = (): void => {
      if (shouldReplaceToRoot(window.location.pathname, window.location.search)) {
        window.location.replace('/');
        return;
      }
      window.location.reload();
    };
    return <div className="sh-page"><LoginPage onDone={onDone} /></div>;
  }
  return <>{children}</>;
};

export const AppContainer: React.FC<{ children?: React.ReactNode; defaultTheme?: string; disableToaster?: boolean }> = ({ children }) => (
  <QueryClientProvider client={queryClient}>
    <Gated>{children}</Gated>
  </QueryClientProvider>
);
export default AppContainer;
