import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowRight, History, Search as SearchIcon, X } from 'lucide-react';
import type { SearchArchiveHit, SearchGroup, SearchProjectHit, SearchTurnHit, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { SEARCH_GROUPS_MOST } from '@shared/api.interface';
import { searchTerms, type SearchTerm } from '@shared/search';
import { hoverPrefetch, useMemoryIndex, useSearchResult, useSettings, useSnapshot, useSnapshotLive } from '@client/src/hooks/use-workbench';
import { shortWhen } from './format';
import { Head } from './Shell';
import { Dot, useTick } from './ui';
import { TopicBadge } from './RoleAvatar';
import { Marked } from './Marked';
import { archivePath, convPath, daysAgo } from './quickSwitch';
import { codeHref, hrefIn, KIND_WORD, kindOf, type TitleHit } from './memoryCenter';
import { deviceHref, nodesOf, pathHref, reposOf, searchDevices, searchPaths, type DeviceHit, type PathHit } from './pathsDevices';
import { getSearchIndex, searchMemoryIndexed, snippetText } from './searchIndex';
import { isLeadTopic, openQuestionKeys, selectTopicView, type SelectedTopicView } from './topicSelectors';
import { isMacPlatform } from './workTabs';
import './search.css';
import './m/board-settings.css';

/** 一轮是谁说的：你、负责人或管家替你说的；Agent 的回答不写 */
const whoSaid = (h: SearchTurnHit): string => (h.role !== 'owner' ? '' : h.by === 'auto' ? '夜间自动推进' : h.by === 'lead' ? '负责人' : h.by === 'butler' ? '管家' : '你');

const FIELD_WORD: Record<string, string> = { number: '号', title: '标题', gist: '要点', project: '专项名', chat: '群名' };

/** 一个会话一张：头一行是谁、哪里中了、命中几处、最近一次；下面最新的几处，每处点了到那一轮 */
const GroupCard: React.FC<{ g: SearchGroup; terms: SearchTerm[]; view?: SelectedTopicView; project?: SnapshotProject; now: number }> = React.memo(function GroupCard({ g, terms, view, project, now }) {
  const qc = useQueryClient();
  const title: string = isLeadTopic(g) ? `${project?.title ?? '专项'} · 负责人对话` : g.kind === 'butler' ? '大厅 · 管家' : g.title;
  const where: string = g.fields.filter((f) => f !== 'number').map((f) => FIELD_WORD[f]).join('、');
  const more: number = g.count - g.hits.length;
  return (
    <section className="sr-g" data-testid="search-group">
      <Link to={convPath(g.kind, g.topic_key, g.project_key)} className="sr-gh" {...(g.kind === 'topic' ? hoverPrefetch(qc, g.topic_key) : {})}>
        {g.kind === 'topic' ? <TopicBadge number={g.number} /> : null}
        <b><Marked text={title} terms={terms} /></b>
        {g.kind === 'topic' && project ? <span className="sr-tag"><Marked text={project.title} terms={terms} /></span> : null}
        {view ? <span className="sr-st"><Dot tone={view.tone} />{view.word}</span> : null}
        <span className="sr-meta">
          {where ? `${where}命中` : ''}
          {where && g.count ? ' · ' : ''}
          {g.count ? `${g.count} 处` : ''}
          {g.at ? ` · ${shortWhen(g.at, now)}` : ''}
        </span>
      </Link>
      {g.hits.map((h: SearchTurnHit) => (
        <Link key={h.seq} to={convPath(g.kind, g.topic_key, g.project_key, h.seq)} className="sr-hit" data-testid="search-hit">
          <span className="sr-who">{whoSaid(h) || '回答'}<em>{shortWhen(h.at, now)}</em></span>
          <span className="sr-snip"><Marked text={snippetText(h.snippet)} terms={terms} /></span>
        </Link>
      ))}
      {more > 0 ? (
        <Link to={convPath(g.kind, g.topic_key, g.project_key, g.hits[g.hits.length - 1]?.seq ?? null)} className="sr-more">
          还有 {more} 处，打开对话往前翻
        </Link>
      ) : null}
    </section>
  );
});

/** 搜索：按会话聚合（数据约定 v68）。T 号直达；话题和负责人、管家的对话一个会话一张，写命中几处、最新几处能直接点到那一轮；
 *  专项名和目标、超过 30 天的话题（点了取回）、记忆、常用路径、设备各一组。每条都是真实链接，能新标签打开 */
const SearchPage: React.FC = () => {
  const [params, setParams] = useSearchParams();
  const term: string = (params.get('q') ?? '').trim();
  const [draft, setDraft] = useState<string>(term);
  const composing = useRef<boolean>(false);
  useEffect(() => setDraft(term), [term]);
  const terms: SearchTerm[] = useMemo(() => searchTerms(term), [term]);
  const { data, isFetching, isError } = useSearchResult(term);
  const { data: snap } = useSnapshot();
  const liveOnline: boolean = useSnapshotLive();
  const now: number = useTick(60000);
  const nav = useNavigate();
  const qc = useQueryClient();
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const searchIndex = useMemo(
    () => getSearchIndex(snap?.topics ?? [], snap?.projects ?? [], qKeys, now),
    [snap?.topics, snap?.projects, qKeys, now],
  );
  // 只有一个号、快照里有这个话题：O(1) 索引直达（回车打开）；只在历史目录里：直达写“取回并打开”
  const num: number | null = terms.length === 1 ? terms[0].number : null;
  const direct: SnapshotTopic | undefined = num === null ? undefined : searchIndex.byNumber.get(num)?.topic;
  const directView: SelectedTopicView | null = useMemo(
    () => (direct ? selectTopicView(direct, { qKeys, now, live: liveOnline }) : null),
    [direct, qKeys, now, liveOnline],
  );
  const oldDirect: SearchArchiveHit | undefined = num === null || direct ? undefined : data?.archived.find((r: SearchArchiveHit) => r.number === num);
  const groups: SearchGroup[] = useMemo(
    () => (data?.groups ?? []).filter((g: SearchGroup) => !(direct && g.topic_key === direct.key && !g.count)),
    [data?.groups, direct],
  );
  const archived: SearchArchiveHit[] = useMemo(
    () => (data?.archived ?? []).filter((r: SearchArchiveHit) => r !== oldDirect),
    [data?.archived, oldDirect],
  );
  const projectHits: SearchProjectHit[] = useMemo(() => data?.projects ?? [], [data?.projects]);
  // v43：记忆的标题表走预建小写索引（searchIndex.ts），草稿输入时不重算
  const memIdx = useMemoryIndex().data?.data;
  const memHits: TitleHit[] = useMemo(
    () => (memIdx?.on && term ? searchMemoryIndexed(memIdx.titles, term, 8, searchIndex.projectIds) : []),
    [memIdx, term, searchIndex.projectIds],
  );
  const settings = useSettings().data?.data;
  const pathHits: PathHit[] = useMemo(() => searchPaths(reposOf(settings), term, 8), [settings, term]);
  const deviceHits: DeviceHit[] = useMemo(() => searchDevices(nodesOf(settings), term, 8), [settings, term]);
  const groupViews: Map<string, SelectedTopicView> = useMemo(() => {
    const out = new Map<string, SelectedTopicView>();
    for (const g of groups) {
      const t: SnapshotTopic | undefined = searchIndex.allTopicsByKey.get(g.topic_key);
      if (t) out.set(g.topic_key, selectTopicView(t, { qKeys, now, live: liveOnline }));
    }
    return out;
  }, [groups, searchIndex.allTopicsByKey, qKeys, now, liveOnline]);
  const hits: number = groups.reduce((n: number, g: SearchGroup) => n + g.count, 0);
  const total: number = groups.length + projectHits.length + archived.length + memHits.length + pathHits.length + deviceHits.length + (direct || oldDirect ? 1 : 0);
  const directTo: string | null = direct ? `/topics/${encodeURIComponent(direct.key)}` : oldDirect ? archivePath(oldDirect.key) : null;
  // 页面上（不在输入框里）按回车：打开直达的那个话题
  useEffect(() => {
    if (!directTo) return undefined;
    const on = (e: KeyboardEvent): void => {
      const tag: string = (e.target as HTMLElement | null)?.tagName ?? '';
      if (e.key === 'Enter' && tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'A' && tag !== 'BUTTON') nav(directTo);
    };
    window.addEventListener('keydown', on);
    return () => window.removeEventListener('keydown', on);
  }, [directTo, nav]);
  const submit = (v: string): void => {
    const q: string = v.trim();
    setParams(q ? { q } : {}, { replace: true });
  };
  const sub: string | undefined = term
    ? `“${term}” · ${isFetching && !data ? '搜索中…' : `${groups.length}${data?.more ? '+' : ''} 个会话${hits ? `、${hits} 处` : ''}${projectHits.length ? ` · ${projectHits.length} 个专项` : ''}`}`
    : undefined;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="搜索" sub={sub} back="/lobby" />
      <div className="scroll">
        <div className="col sr" style={{ paddingTop: 12 }}>
          <label className="sr-in">
            <SearchIcon aria-hidden="true" />
            <input
              enterKeyHint="search"
              value={draft}
              autoFocus={!term}
              placeholder="搜话题、专项、T 号或对话里的话，空格分开几个词"
              aria-label="搜索"
              onCompositionStart={() => { composing.current = true; }}
              onCompositionEnd={() => { composing.current = false; }}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setDraft(e.target.value)}
              onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                if (e.key === 'Enter' && !e.nativeEvent.isComposing && !composing.current) submit(draft);
              }}
            />
            {draft ? (
              <button type="button" aria-label="清空" onClick={() => { setDraft(''); submit(''); }}>
                <X aria-hidden="true" />
              </button>
            ) : null}
          </label>
          {!term ? <p className="t3 sr-tip">按会话列出：话题、负责人和管家的对话里说过的话，专项名和目标，超过 30 天的话题，记忆、常用路径与设备。输入 T 号（如 T514）直达；几个词用空格分开，要都中。</p> : null}
          {direct && directView ? (
            <Link to={directTo ?? '/'} className="a-sdirect" {...hoverPrefetch(qc, direct.key)}>
              <span className="a-sdl">打开</span>
              <TopicBadge number={direct.number} />
              <b>{direct.title}</b>
              <span className="a-sst"><Dot tone={directView.tone} />{directView.word}</span>
              <ArrowRight />
              <span className="a-sdk">回车</span>
            </Link>
          ) : oldDirect ? (
            <Link to={directTo ?? '/'} className="a-sdirect" data-testid="search-archive-direct">
              <span className="a-sdl">取回并打开</span>
              <TopicBadge number={oldDirect.number} />
              <b>{oldDirect.title}</b>
              <span className="a-sst">{daysAgo(oldDirect.at, now)}</span>
              <ArrowRight />
              <span className="a-sdk">回车</span>
            </Link>
          ) : null}
          {isError && !data ? <p className="t3 sr-tip">对话正文没搜到：服务端这会儿没答上来。本地的话题和专项在 {isMacPlatform() ? '⌘K' : 'Ctrl+K'} 里照样能找，过一会儿再搜一次。</p> : null}
          {data && !total && !isFetching ? <p className="t3 sr-tip">没有找到。少写一个词，或换个说法再试。</p> : null}
          {groups.length ? <h3 className="a-ssec">会话<em>{groups.length}{data?.more ? '+' : ''}</em></h3> : null}
          {groups.map((g: SearchGroup) => (
            <GroupCard key={g.topic_key} g={g} terms={terms} view={groupViews.get(g.topic_key)} project={g.project_key ? searchIndex.projectMap.get(g.project_key) : undefined} now={now} />
          ))}
          {data?.more ? <p className="t3 sr-tip">只列了最近的 {SEARCH_GROUPS_MOST} 个会话，多写一个词能找得更准。</p> : null}
          {projectHits.length ? <h3 className="a-ssec">专项<em>{projectHits.length}</em></h3> : null}
          {projectHits.map((p: SearchProjectHit) => (
            <Link key={`p:${p.key}`} to={`/projects/${encodeURIComponent(p.key)}`} className="old a-shit" data-testid="search-project-hit">
              <div className="tl1">
                <span className="a-sst">{p.status}</span>
                <b><Marked text={p.title} terms={terms} /></b>
                <span>{shortWhen(p.at, now)}</span>
              </div>
              {p.goal ? <p><Marked text={p.goal} terms={terms} /></p> : null}
            </Link>
          ))}
          {archived.length ? <h3 className="a-ssec">超过 30 天的话题<em>{archived.length}</em></h3> : null}
          {archived.map((r: SearchArchiveHit) => (
            <Link key={`a:${r.key}`} to={archivePath(r.key)} className="old a-shit" data-testid="search-archive-hit">
              <div className="tl1">
                <TopicBadge number={r.number} />
                <b><Marked text={r.title} terms={terms} /></b>
                <span className="sr-fetch"><History aria-hidden="true" />取回</span>
                <span>{daysAgo(r.at, now)}</span>
              </div>
              {r.project || r.essence ? <p><Marked text={[r.project, r.essence].filter(Boolean).join(' · ')} terms={terms} /></p> : null}
            </Link>
          ))}
          {memHits.length ? <h3 className="a-ssec">记忆<em>{memHits.length}</em></h3> : null}
          {memHits.map((m: TitleHit) => (
            <Link key={`mem:${m.key}`} to={m.scope ? hrefIn(m.scope, m.code) : codeHref(m.code)} className="old a-shit" data-testid="search-memory-hit">
              <div className="tl1">
                <span className="a-sst">{KIND_WORD[kindOf(m)]}</span>
                <b><Marked text={m.title} terms={terms} /></b>
              </div>
            </Link>
          ))}
          {pathHits.length ? <h3 className="a-ssec">常用路径<em>{pathHits.length}</em></h3> : null}
          {pathHits.map((h: PathHit) => (
            <Link key={`path:${h.name}`} to={pathHref(h.name)} className="old a-shit" data-testid="search-path-hit">
              <div className="tl1">
                <span className="a-sst">路径</span>
                <b><Marked text={h.name} terms={terms} /></b>
              </div>
              <p>{h.line}</p>
            </Link>
          ))}
          {deviceHits.length ? <h3 className="a-ssec">设备<em>{deviceHits.length}</em></h3> : null}
          {deviceHits.map((h: DeviceHit) => (
            <Link key={`device:${h.alias}`} to={deviceHref(h.alias)} className="old a-shit" data-testid="search-device-hit">
              <div className="tl1">
                <span className="a-sst">设备</span>
                <b><Marked text={h.title} terms={terms} /></b>
              </div>
              {h.line ? <p>{h.line}</p> : null}
            </Link>
          ))}
        </div>
      </div>
    </div>
  );
};
export default SearchPage;
