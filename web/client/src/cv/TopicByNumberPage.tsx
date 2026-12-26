import React, { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import type { TopicByNumberResponse } from '@shared/api.interface';
import { fetchTopicByNumber } from '@client/src/api/workbench';
import { useTopicKeyByNumber } from '@client/src/hooks/use-workbench';
import { Head } from './Head';
import { parseTopicNumberParam, resolvedTopicPath } from './topicRef';
import './topic-chip.css';

type LookupState =
  | { kind: 'loading' }
  | { kind: 'invalid'; raw: string }
  | { kind: 'missing'; number: number }
  | { kind: 'error'; number: number; message: string };

const SPINNER_DELAY_MS = 180;

const TopicByNumberPage: React.FC = () => {
  const { number: rawParam = '' } = useParams();
  const parsed: number | null = parseTopicNumberParam(rawParam);
  const byNumber = useTopicKeyByNumber();
  const nav = useNavigate();
  const [attempt, setAttempt] = useState<number>(0);
  const [showLoading, setShowLoading] = useState<boolean>(false);
  const [state, setState] = useState<LookupState>(() =>
    parsed ? { kind: 'loading' } : { kind: 'invalid', raw: rawParam },
  );

  const cachedKey: string | undefined = parsed ? byNumber.get(parsed) : undefined;

  useEffect(() => {
    if (!parsed) {
      setState({ kind: 'invalid', raw: rawParam });
      return undefined;
    }
    if (cachedKey) {
      nav(`/topics/${encodeURIComponent(cachedKey)}`, { replace: true });
      return undefined;
    }
    const ctrl = new AbortController();
    setState({ kind: 'loading' });
    setShowLoading(false);
    const timer = window.setTimeout(() => setShowLoading(true), SPINNER_DELAY_MS);
    void fetchTopicByNumber(parsed, ctrl.signal)
      .then((res: TopicByNumberResponse) => {
        if (ctrl.signal.aborted) return;
        if (res.found) {
          nav(resolvedTopicPath(res), { replace: true });
        } else {
          setState({ kind: 'missing', number: parsed });
        }
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        const msg = err instanceof Error && err.message ? err.message : '暂时连不上服务端';
        setState({ kind: 'error', number: parsed, message: msg });
      });
    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
    };
  }, [parsed, cachedKey, rawParam, attempt, nav]);

  const title = parsed ? `定位话题 T${parsed}` : '无效话题号';

  return (
    <>
      <Head title={title} back="/board" />
      <div className="tnum-page" data-testid="topic-by-number-page">
        {state.kind === 'loading' ? (
          showLoading ? (
            <section className="tnum-card" role="status">
              <h2 className="tnum-title">正在查找 T{parsed}…</h2>
              <p className="tnum-desc">正在按话题号检索对应会话，请稍候。</p>
            </section>
          ) : null
        ) : state.kind === 'invalid' ? (
          <section className="tnum-card" role="alert">
            <h2 className="tnum-title">话题号格式无效</h2>
            <p className="tnum-desc">「{state.raw || '空'}」不是合法的话题号（应为 1–999999 的正整数）。</p>
            <div className="tnum-acts">
              <Link className="btn pri" to="/board">返回看板</Link>
              <Link className="btn" to="/search">去搜索</Link>
            </div>
          </section>
        ) : state.kind === 'error' ? (
          <section className="tnum-card" role="alert">
            <h2 className="tnum-title">暂时查不到 T{state.number}</h2>
            <p className="tnum-desc">{state.message}</p>
            <div className="tnum-acts">
              <button type="button" className="btn pri" onClick={() => setAttempt((x) => x + 1)}>重试</button>
              <Link className="btn" to={`/search?q=${encodeURIComponent(`T${state.number}`)}`}>去搜索 T{state.number}</Link>
              <Link className="btn" to="/board">返回看板</Link>
            </div>
          </section>
        ) : (
          <section className="tnum-card" role="status">
            <h2 className="tnum-title">未找到话题 T{state.number}</h2>
            <p className="tnum-desc">该话题可能已清理、尚未同步到当前节点，或编号不存在。</p>
            <div className="tnum-acts">
              <Link className="btn pri" to={`/search?q=${encodeURIComponent(`T${state.number}`)}`}>去搜索 T{state.number}</Link>
              <Link className="btn" to="/board">返回看板</Link>
            </div>
          </section>
        )}
      </div>
    </>
  );
};

export default TopicByNumberPage;
