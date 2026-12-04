import React, { useEffect } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowRight, FileText, Sparkles } from 'lucide-react';
import type { SearchHit, SemanticSearchHit, SnapshotTopic } from '@shared/api.interface';
import { prefetchTurns, useSearch, useSemanticSearch, useSnapshot } from '@client/src/hooks/use-workbench';
import { errorText, shortTime } from '@client/src/lib/workbench-format';
import { Head } from './Head';
import { Dot } from './ui';
import { toneOf, toneWord, topicNumberOf } from './lib';
import { TopicBadge } from './RoleAvatar';

const Marked: React.FC<{ text: string; q: string }> = ({ text, q }) => {
  const i: number = q ? text.toLowerCase().indexOf(q.toLowerCase()) : -1;
  if (i < 0) return <>{text}</>;
  // 命中的字用品牌色淡底（橙色只说等你和可能卡住，docs/ui.md 2.2）
  return <>{text.slice(0, i)}<mark className="a-hit">{text.slice(i, i + q.length)}</mark>{text.slice(i + q.length)}</>;
};

const hitPath = (h: SearchHit): string => {
  const base: string = h.kind === 'butler' ? '/butler' : `/topics/${encodeURIComponent(h.topic_key)}`;
  return h.seq === null ? base : `${base}?seq=${h.seq}`;
};

const semanticPath = (h: SemanticSearchHit): string => {
  const base = `/topics/${encodeURIComponent(h.topic_key)}`;
  return h.seq === null ? base : `${base}?seq=${h.seq}`;
};

/** 搜索：T 号直达；产物、话题、对话字面秒出，同时并发跑小模型语义匹配 */
const SearchPage: React.FC = () => {
  const [params] = useSearchParams();
  const loc = useLocation();
  const term: string = (params.get('q') ?? '').trim();
  const fromTyping: boolean = Boolean((loc.state as { fromTyping?: boolean } | null)?.fromTyping);
  const { data, isFetching, isPlaceholderData, isError, error, refetch } = useSearch(term);
  const sem = useSemanticSearch(term, { enabled: !fromTyping });
  // 换了词、新结果还没回来：下面还是上一个词的结果，标出来并变淡，不当成这个词的
  const old: boolean = isPlaceholderData && isFetching;
  const failed: boolean = isError && !isFetching;
  const { data: snap } = useSnapshot();
  const nav = useNavigate();
  const qc = useQueryClient();
  const num: number | null = topicNumberOf(term);
  const directs: SnapshotTopic[] = num === null ? [] : (snap?.topics ?? []).filter((t: SnapshotTopic) => t.kind === 'topic' && t.number === num);
  const direct: SnapshotTopic | undefined = directs.length === 1 ? directs[0] : undefined;
  const directKeys = new Set<string>(directs.map((t: SnapshotTopic) => t.key));
  const byKey = new Map<string, SnapshotTopic>((snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t]));
  const hits: SearchHit[] = (data ?? []).filter((h: SearchHit) => !(h.seq === null && directKeys.has(h.topic_key)));
  const artifactHits: SearchHit[] = hits.filter((h: SearchHit) => h.source === 'artifact');
  const topicHits: SearchHit[] = hits.filter((h: SearchHit) => h.source === 'topic' || h.source === 'gist' || (h.source === undefined && h.seq === null));
  const msgHits: SearchHit[] = hits.filter((h: SearchHit) => h.source === 'message' || (h.source === undefined && h.seq !== null));
  const semanticEnabled: boolean = term.length >= 2 && num === null;
  const semanticActive: boolean = semanticEnabled && !fromTyping;
  const semanticHits: SemanticSearchHit[] = semanticActive ? (sem.data?.hits ?? []) : [];
  const semanticLoading: boolean = semanticActive && sem.isFetching;
  const semanticDegraded: string = semanticActive ? (sem.isError ? errorText(sem.error) : (sem.data?.degraded ?? '')) : '';
  const literalTotal: number = hits.length + directs.length;
  const total: number = literalTotal + semanticHits.length;

  // 页面上（不在输入框里）按回车：打开直达的那个话题
  useEffect(() => {
    if (!direct) return undefined;
    const on = (e: KeyboardEvent): void => {
      const tag: string = (e.target as HTMLElement | null)?.tagName ?? '';
      if (e.key === 'Enter' && tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'A' && tag !== 'BUTTON') nav(`/topics/${encodeURIComponent(direct.key)}`);
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [direct, nav]);

  const state = (key: string): React.ReactNode => {
    const t: SnapshotTopic | undefined = byKey.get(key);
    if (!t) return null;
    const tn = toneOf(t);
    return <span className="a-sst"><Dot tone={tn} />{toneWord(tn)}</span>;
  };

  const subText: string | undefined = term
    ? `“${term}” · ${failed ? '没搜成' : old || (isFetching && !data) ? '搜索中…' : `${total} 条${semanticLoading ? ' · 语义检索中…' : ''}`}`
    : undefined;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="搜索" sub={subText} back={undefined} />
      <div className="scroll">
        <div className="col" style={{ paddingTop: 12, opacity: old ? 0.45 : undefined, transition: 'opacity .15s' }} aria-busy={old || undefined}>
          {failed ? (
            <div style={{ padding: 24, textAlign: 'center' }}>
              <p className="t3" role="alert" style={{ margin: '0 0 10px' }}>没搜成：{errorText(error)}</p>
              <button type="button" className="btn sm" onClick={() => void refetch()}>重试</button>
            </div>
          ) : null}
          {!term ? <p className="t3" style={{ padding: 24, textAlign: 'center' }}>输入文件名、路径、链接或直接描述你想找的事（自动并发语义搜索）；输入 T 号（如 T165）回车直达。</p> : null}
          {directs.map((d: SnapshotTopic) => (
            <Link
              key={d.key}
              to={`/topics/${encodeURIComponent(d.key)}`}
              className="a-sdirect"
              onMouseEnter={() => prefetchTurns(qc, d.key)}
              onTouchStart={() => prefetchTurns(qc, d.key)}
            >
              <span className="a-sdl">打开</span>
              <TopicBadge number={d.number} />
              <b>{d.title}</b>
              {directs.length > 1 && d.workspace ? <span className="a-sst">{d.workspace}</span> : null}
              {state(d.key)}
              <ArrowRight />
              {direct ? <span className="a-sdk">回车</span> : null}
            </Link>
          ))}

          {artifactHits.length ? <h3 className="a-ssec">产物命中<em>{artifactHits.length}</em></h3> : null}
          {artifactHits.map((h: SearchHit, i: number) => (
            <Link key={`a:${h.topic_key}:${h.seq}:${i}`} to={hitPath(h)} className="old a-shit" onMouseEnter={() => prefetchTurns(qc, h.topic_key)} onTouchStart={() => prefetchTurns(qc, h.topic_key)}>
              <div className="tl1">
                {h.number ? <TopicBadge number={h.number} /> : null}
                <b>{h.title}</b>
                {state(h.topic_key)}
                <span>{shortTime(h.at)}</span>
              </div>
              <p className="a-sart-row">
                <span className="a-sart"><FileText />{h.artifact_name || h.snippet}</span>
                {h.artifact_path || h.artifact_link ? <span className="a-sart-path"><Marked text={h.artifact_path || h.artifact_link || ''} q={term} /></span> : null}
              </p>
            </Link>
          ))}

          {semanticEnabled ? (
            <>
              <h3 className="a-ssec">
                <Sparkles className="a-ssem-ico" />语义匹配
                {semanticHits.length ? <em>{semanticHits.length}</em> : null}
                {!semanticActive ? <span className="a-ssem-note">按回车启动语义匹配</span> : null}
                {semanticLoading ? <span className="a-ssem-note">正在语义召回…</span> : null}
                {semanticActive && !semanticLoading && semanticDegraded ? (
                  <span className="a-ssem-note">
                    {semanticDegraded}
                    <button type="button" className="btn sm" style={{ marginLeft: 8 }} onClick={() => void sem.refetch()}>重试</button>
                  </span>
                ) : null}
              </h3>
              {semanticHits.map((h: SemanticSearchHit, i: number) => (
                <Link key={`s:${h.topic_key}:${i}`} to={semanticPath(h)} className="old a-shit" onMouseEnter={() => prefetchTurns(qc, h.topic_key)} onTouchStart={() => prefetchTurns(qc, h.topic_key)}>
                  <div className="tl1">
                    {h.number ? <TopicBadge number={h.number} /> : null}
                    <b>{h.title}</b>
                    {state(h.topic_key)}
                    <span>{shortTime(h.at)}</span>
                  </div>
                  <p className="a-sreason">{h.reason}</p>
                  {h.artifacts?.length ? (
                    <div className="a-sart-list">
                      {h.artifacts.map((name: string) => (
                        <span key={name} className="a-sart"><FileText />{name}</span>
                      ))}
                    </div>
                  ) : null}
                </Link>
              ))}
            </>
          ) : null}

          {data && !total && !isFetching && !semanticLoading && !failed ? <p className="t3" style={{ padding: 24, textAlign: 'center' }}>没有找到。</p> : null}

          {topicHits.length ? <h3 className="a-ssec">话题<em>{topicHits.length}</em></h3> : null}
          {topicHits.map((h: SearchHit, i: number) => (
            <Link key={`t:${h.topic_key}:${i}`} to={hitPath(h)} className="old a-shit" onMouseEnter={() => prefetchTurns(qc, h.topic_key)} onTouchStart={() => prefetchTurns(qc, h.topic_key)}>
              <div className="tl1">
                {h.number ? <TopicBadge number={h.number} /> : null}
                <b><Marked text={h.title} q={term} /></b>
                {state(h.topic_key)}
                <span>{shortTime(h.at)}</span>
              </div>
              {h.source === 'gist' && h.snippet ? <p>要点：<Marked text={h.snippet} q={term} /></p> : null}
            </Link>
          ))}
          {msgHits.length && (topicHits.length || artifactHits.length || semanticHits.length || directs.length) ? <h3 className="a-ssec">对话里提到<em>{msgHits.length}</em></h3> : null}
          {msgHits.map((h: SearchHit, i: number) => (
            <Link key={`m:${h.topic_key}:${h.seq}:${i}`} to={hitPath(h)} className="old a-shit" onMouseEnter={() => prefetchTurns(qc, h.topic_key)} onTouchStart={() => prefetchTurns(qc, h.topic_key)}>
              <div className="tl1">
                {h.number ? <TopicBadge number={h.number} /> : null}
                <b>{h.title}</b>
                <span>{shortTime(h.at)}</span>
              </div>
              <p>{h.role === 'owner' ? (h.by === 'lead' ? '负责人：' : h.by === 'butler' ? '管家：' : '你：') : ''}<Marked text={h.snippet.replace(/[*`#>]+/gu, '')} q={term} /></p>
            </Link>
          ))}
        </div>
      </div>
    </div>
  );
};
export default SearchPage;
