import React, { useMemo, useRef, useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { MoreHorizontal, Search, Sparkles, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { hoverPrefetch, useSnapshot, useSnapshotLive, useTidy } from '@client/src/hooks/use-workbench';
import { VirtualRows, type RowProps } from '@client/src/lib/virtual';
import { openPhoneAction } from './actions';
import { Head } from './Shell';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { Dot, useTick } from './ui';
import { pref, setPref, topicNumberOf, type ToneKey } from './lib';
import { asks } from './projectData';
import { openQuestionKeys, selectRunningTopics, selectTopicView } from './topicSelectors';
import { sinceWords } from './statusGroups';
import { FILTERS, LAYOUTS, splitActRows, topicsView, type ListRow, type ListSection, type ListShape, type TopicFilter, type TopicsLayout } from './topicsList';
import { groupName } from './groups';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSideOrder, useSideTopicSort } from './sidePrefs';
import { HScroll } from './m/HScroll';
import './m/board-settings.css';

/** 行首状态点只画要你处理、告诉你一声和在做的（同侧栏话题行）：做完、空闲、排队、已停止的灰点不带信息 */
const LOUD: ReadonlySet<string> = new Set<string>(['waiting', 'stopped', 'stuck', 'result', 'running']);

/** 一行大约多高（虚拟列表先按它排，画出来再量真的） */
const ROW_H = 61;

/** 行尾的操作菜单（置顶、改名、归入专项这类共用动作接上以后传进来）：给了才占一格 */
type RowMenu = (r: ListRow) => React.ReactNode;

const TopicDeliveryTag: React.FC<{ r: ListRow }> = ({ r }) => (
  r.deliveryPhase ? (
    <span
      className={`tl-del-tag short tone-${r.deliveryPhaseTone ?? 'neutral'}${r.deliveryHeld ? ' is-held' : ''}${r.deliveryMeasured === false ? ' is-unmeasured' : ''}`}
      title={r.deliveryTip || undefined}
      aria-label={r.deliveryTip || r.deliveryPhase}
      data-testid="topics-delivery-tag"
      data-held={r.deliveryHeld ? '1' : undefined}
      data-measured={r.deliveryMeasured === false ? '0' : undefined}
    >
      {r.deliveryPhase}
    </span>
  ) : null
);

/** 手机上的一行：状态点单独一列排在最左（不再压在 T 号头像右下角盖住末位数字），行尾接共用操作槽位（div 外壳避免 a 内嵌 button） */
const PhoneRow: React.FC<{ r: ListRow; now: number; p: RowProps | null; menu?: RowMenu }> = React.memo(function PhoneRow({ r, now, p, menu }) {
  const tone = r.tone as ToneKey;
  const loud: boolean = r.kind === 'topic' || r.kind === 'group' ? LOUD.has(tone) : true;
  const moreNode: React.ReactNode = menu ? menu(r) : null;
  if (moreNode) {
    return (
      <div className={`tl-mrow-wrap${r.unseen ? ' unseen' : ''}`} {...(p ?? {})}>
        <Link to={r.to} className={`tl-row tl-mrow tl-mrow-link${r.unseen ? ' unseen' : ''}`}>
          <span className="tl-st" aria-hidden={!loud}>{loud ? <Dot tone={tone} /> : null}</span>
          {r.kind === 'group' ? (
            <span className="tl-av"><span className="g-av" aria-hidden="true">#</span></span>
          ) : r.kind === 'topic' ? (
            <span className="a-tlogo tl-logo"><TopicBadge number={r.number} /></span>
          ) : (
            <span className="tl-av">
              {r.kind === 'tidy' ? <Sparkles width={22} height={22} aria-hidden="true" /> : <RoleAvatar name={r.kind === 'butler' ? 'butler' : r.avatar} size={28} />}
            </span>
          )}
          <span className="tl-main">
            <span className="tl-t">{r.title}</span>
            <span className="tl-s-row">
              <TopicDeliveryTag r={r} />
              <span className="tl-s">{r.sub}</span>
            </span>
          </span>
          <span className="tl-m">
            {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
            {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
          </span>
        </Link>
        {moreNode}
      </div>
    );
  }
  return (
    <Link to={r.to} className={`tl-row tl-mrow${r.unseen ? ' unseen' : ''}`} {...(p ?? {})}>
      <span className="tl-st" aria-hidden={!loud}>{loud ? <Dot tone={tone} /> : null}</span>
      {r.kind === 'group' ? (
        <span className="tl-av"><span className="g-av" aria-hidden="true">#</span></span>
      ) : r.kind === 'topic' ? (
        <span className="a-tlogo tl-logo"><TopicBadge number={r.number} /></span>
      ) : (
        <span className="tl-av">
          {r.kind === 'tidy' ? <Sparkles width={22} height={22} aria-hidden="true" /> : <RoleAvatar name={r.kind === 'butler' ? 'butler' : r.avatar} size={28} />}
        </span>
      )}
      <span className="tl-main">
        <span className="tl-t">{r.title}</span>
        <span className="tl-s-row">
          <TopicDeliveryTag r={r} />
          <span className="tl-s">{r.sub}</span>
        </span>
      </span>
      <span className="tl-m">
        {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
        {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
      </span>
    </Link>
  );
});

/** 一行。p：虚拟列表要挂在行上的量高度 ref 和序号（组里行少时不虚拟化，是 null）。手机不预取（滑动列表时手指一按就发请求） */
const Row: React.FC<{ r: ListRow; now: number; p: RowProps | null }> = React.memo(function Row({ r, now, p }) {
  const qc = useQueryClient();
  const warm = r.kind === 'topic' ? hoverPrefetch(qc, r.key) : {};
  const tone = r.tone as ToneKey;
  return (
    <Link to={r.to} className={`tl-row${r.unseen ? ' unseen' : ''}`} {...warm} {...(p ?? {})}>
      {r.kind === 'group' ? (
        // v61：「群聊」一节的一个群：头像位置是“#”，状态点是群里最要紧的那件
        <span className="tl-av">
          <span className="tl-in">
            <span className="g-av" aria-hidden="true">#</span>
            {LOUD.has(tone) ? <Dot tone={tone} /> : null}
          </span>
        </span>
      ) : r.kind === 'topic' ? (
        <span className="a-tlogo tl-logo">
          <span className="tl-in">
            <TopicBadge number={r.number} />
            {LOUD.has(tone) ? <Dot tone={tone} /> : null}
          </span>
        </span>
      ) : (
        <span className="tl-av">
          <span className="tl-in">
            {r.kind === 'tidy' ? <Sparkles width={22} height={22} aria-hidden="true" /> : <RoleAvatar name={r.kind === 'butler' ? 'butler' : r.avatar} size={28} />}
            <Dot tone={tone} />
          </span>
        </span>
      )}
      <span className="tl-main">
        <span className="tl-t">{r.title}</span>
        <span className="tl-s-row">
          <TopicDeliveryTag r={r} />
          <span className="tl-s">{r.sub}</span>
        </span>
      </span>
      <span className="tl-m">
        {r.plan ?? (r.at ? sinceWords(Math.max(0, now - r.at)) : '')}
        {r.unseen ? <i className="a-blue" aria-label="做完还没看" /> : null}
      </span>
    </Link>
  );
});

/** 一组：组名一行，下面一行一个；行多时只画看得见的那一段（lib/virtual.tsx，整页同一个滚动区） */
const Section: React.FC<{ s: ListSection; now: number; root: React.RefObject<HTMLDivElement>; phone: boolean; menu?: RowMenu }> = ({ s, now, root, phone, menu }) => {
  const renderRows = (items: ListRow[]): React.ReactNode => (
    <VirtualRows
      className="tl-list"
      items={items}
      scroller={root}
      estimate={() => ROW_H}
      keyOf={(r: ListRow) => r.key}
      row={(r: ListRow, _i: number, p: RowProps | null) => (phone ? <PhoneRow r={r} now={now} p={p} menu={menu} /> : <Row r={r} now={now} p={p} />)}
    />
  );
  if (s.key === 'act' && s.rows.length > 0) {
    const { decide, error } = splitActRows(s.rows);
    return (
      <section className="tl-sec" aria-label={s.label}>
        {decide.length > 0 ? (
          <div className="tl-subsec tone-decide" data-testid="topics-act-decide">
            <div className="tl-h tl-subh tone-decide">
              <span className="tl-subh-dot" aria-hidden="true" />
              <span>待拍板</span>
              <b>{decide.length}</b>
            </div>
            {renderRows(decide)}
          </div>
        ) : null}
        {error.length > 0 ? (
          <div className="tl-subsec tone-error" data-testid="topics-act-error">
            <div className="tl-h tl-subh tone-error">
              <span className="tl-subh-dot" aria-hidden="true" />
              <span>报错停住</span>
              <b>{error.length}</b>
            </div>
            {renderRows(error)}
          </div>
        ) : null}
      </section>
    );
  }
  const layerTone: string = s.key === 'result_live'
    ? 'tone-live'
    : s.key === 'result_shipping'
      ? 'tone-shipping'
      : s.key === 'result_other'
        ? 'tone-other'
        : '';
  return (
    <section
      className={`tl-sec${layerTone ? ` ${layerTone}` : ''}`}
      aria-label={s.label}
      data-testid={layerTone ? `topics-${s.key}` : undefined}
    >
      <div className={`tl-h${layerTone ? ` tl-subh ${layerTone}` : ''}`}>
        {layerTone ? <span className="tl-subh-dot" aria-hidden="true" /> : null}
        <span>{s.label}</span>
        <b>{s.rows.length}</b>
        {s.heldCount && s.heldCount > 0 ? (
          <span className="tl-del-tag short tone-err is-held" data-testid="topics-held-cnt">
            {s.heldCount} 项停住
          </span>
        ) : null}
      </div>
      {s.rows.length ? renderRows(s.rows) : (
        <p className="tl-empty">{s.key === 'act' ? '没有要你处理的' : s.key === 'running' ? '现在没有在做的' : s.key === 'found' ? '标题和 T 号里没找到' : s.key === 'group' ? '这个群里还没有话题' : '还没有话题。在大厅跟管家说一句要做的事，或在飞书里发给 Covey'}</p>
      )}
    </section>
  );
};

/** 话题页（/topics，T1022）：手机底部标签「话题」的一整页。顶上搜索和筛选，下面按组列全部话题 */
const TopicsPage: React.FC = () => {
  const { data } = useSnapshot();
  const live: boolean = useSnapshotLive();
  const { data: tidy } = useTidy();
  const now: number = useTick(60000);
  const nav = useNavigate();
  const scroller = useRef<HTMLDivElement>(null);
  const [query, setQuery] = useState<string>('');
  const desktop: boolean = useIsDesktop();
  // 手机上其余话题按专项分组还是平铺（记在这台浏览器上），先后跟侧栏的「话题排序」和专项顺序（电脑上设的手机也认）
  const [layout, setLayoutState] = useState<TopicsLayout>(() => (pref('topics.layout', 'project') === 'flat' ? 'flat' : 'project'));
  const sort = useSideTopicSort();
  const order = useSideOrder();
  const setLayout = (l: TopicsLayout): void => {
    setPref('topics.layout', l);
    setLayoutState(l);
  };
  // v61：/topics?group=<群的 key> 只看这个群；旧 /topics?scope=butler 入口收拢回 /butler
  const [params, setParams] = useSearchParams();
  const group: string = params.get('group') ?? '';
  const scope: string = params.get('scope') ?? '';
  // 筛选写进链接（?f=，T1253）：刷新、分享、卡片直达都回到同一个筛选；链接里没写时用这台浏览器上次选的
  const [saved, setSaved] = useState<string>(() => pref('topics.filter', 'all'));
  const linked: string = params.get('f') ?? saved;
  const filter: TopicFilter = FILTERS.some((f) => f.key === linked) ? (linked as TopicFilter) : 'all';
  const setFilter = (f: TopicFilter): void => {
    setPref('topics.filter', f);
    setSaved(f);
    const next: URLSearchParams = new URLSearchParams(params);
    next.set('f', f);
    setParams(next, { replace: true });
    scroller.current?.scrollTo({ top: 0 });
  };
  const topicMap = useMemo(() => {
    const m = new Map<string, SnapshotTopic>();
    for (const t of data?.topics ?? []) m.set(t.key, t);
    return m;
  }, [data?.topics]);
  const projectMap = useMemo(() => {
    const m = new Map<string, SnapshotProject>();
    for (const p of data?.projects ?? []) m.set(p.key, p);
    return m;
  }, [data?.projects]);
  const phoneRowMenu: RowMenu | undefined = useMemo(() => {
    if (desktop) return undefined;
    return (r: ListRow): React.ReactNode => {
      if (r.kind === 'topic') {
        const topic = topicMap.get(r.key);
        if (!topic || topic.kind !== 'topic') return null;
        return (
          <button
            type="button"
            className="tl-more-btn"
            aria-label={`更多操作：${r.title}`}
            data-testid="topics-row-more"
            onClick={() => openPhoneAction({ kind: 'topic', topic })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        );
      }
      if (r.kind === 'project') {
        const project = projectMap.get(r.key);
        if (!project) return null;
        return (
          <button
            type="button"
            className="tl-more-btn"
            aria-label={`更多操作：${r.title}`}
            data-testid="topics-row-more"
            onClick={() => openPhoneAction({ kind: 'project', project })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        );
      }
      if (r.kind === 'butler') {
        return (
          <button
            type="button"
            className="tl-more-btn"
            aria-label="管家的更多操作"
            data-testid="topics-row-more"
            onClick={() => openPhoneAction({ kind: 'butler' })}
          >
            <MoreHorizontal aria-hidden="true" />
          </button>
        );
      }
      return null;
    };
  }, [desktop, topicMap, projectMap]);
  if (!group && scope === 'butler') return <Navigate to="/butler" replace />;
  if (!data) return null;
  const found = asks(data, now, tidy);
  const a = live ? found : { ...found, stuck: [] };
  const qKeys: Set<string> = openQuestionKeys(data);
  const running: SnapshotTopic[] = selectRunningTopics(data, { qKeys, now, live });
  const toneFor = (t: SnapshotTopic): ToneKey => selectTopicView(t, { qKeys, now, live }).tone;
  const wordFor = (t: SnapshotTopic): string => selectTopicView(t, { qKeys, now, live }).word;
  // 电脑上这一页照旧平铺、按最近（侧栏已经按专项分好了）
  const shape: ListShape = desktop ? {} : { layout, sort, projectOrder: order.projects };
  const view = topicsView(data, a, running, filter, query, toneFor, wordFor, group, shape);
  const chat = group ? data.topics.find((t: SnapshotTopic) => t.chat?.key === group)?.chat : undefined;
  const q: string = query.trim();
  const shaped: boolean = !desktop && !group && !q && filter === 'all';
  const submit = (e: React.FormEvent): void => {
    e.preventDefault();
    if (!q) return;
    const n: number | null = topicNumberOf(q);
    const t: SnapshotTopic | undefined = n === null ? undefined : data.topics.find((x: SnapshotTopic) => x.kind === 'topic' && x.number === n);
    nav(t ? `/topics/${encodeURIComponent(t.key)}` : `/search?q=${encodeURIComponent(q)}`);
  };
  // 页头右边：其余话题按专项分组还是平铺（只在筛选“全部”、没有搜索词时有用）
  const laySwitch: React.ReactNode = shaped ? (
    <span className="tl-lay" role="radiogroup" aria-label="其余话题怎么摆">
      {LAYOUTS.map((l) => (
        <button key={l.key} type="button" role="radio" aria-checked={layout === l.key} className={layout === l.key ? 'on' : ''} onClick={() => setLayout(l.key)}>{l.label}</button>
      ))}
    </span>
  ) : undefined;
  const filters: React.ReactNode = FILTERS.map((f) => (
    <button key={f.key} type="button" role="tab" aria-selected={filter === f.key} className={filter === f.key ? 'on' : ''} onClick={() => setFilter(f.key)}>
      {f.label}
      {f.key !== 'all' && view.counts[f.key] ? <em className={f.key === 'act' ? 'wait' : ''}>{view.counts[f.key]}</em> : null}
    </button>
  ));
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      {group ? (
        <Head
          title={`# ${groupName(chat)}`}
          sub={`${view.sections[0]?.rows.length ?? 0} 个话题${chat?.space === 'external' ? ' · 外部群' : chat?.space === 'personal' ? ' · 个人群' : ''}`}
          back={desktop ? undefined : '/lobby'}
          right={chat?.open_url ? <a className="btn sm" href={chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : undefined}
        />
      ) : (
        <Head title="话题" sub={`${view.counts.all} 个`} back={desktop ? undefined : '/lobby'} right={laySwitch} />
      )}
      <div className="tl-page" ref={scroller}>
        <div className="tl-top">
          <form className="tl-search" role="search" onSubmit={submit}>
            <Search aria-hidden="true" />
            <input
              type="search"
              enterKeyHint="search"
              value={query}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.target.value)}
              placeholder="搜索话题、对话或 T 号"
              aria-label="搜索话题"
            />
            {query ? (
              <button type="button" className="tl-clear" aria-label="清空" onClick={() => setQuery('')}>
                <X />
              </button>
            ) : null}
          </form>
          {q || group ? null : desktop ? (
            <div className="tl-filters" role="tablist" aria-label="筛选">{filters}</div>
          ) : (
            <HScroll className="tl-filters" label="筛选"><div className="tl-fl" role="tablist" aria-label="筛选">{filters}</div></HScroll>
          )}
        </div>
        {view.sections.map((s: ListSection) => <Section key={`${filter}-${s.key}-${s.group ?? ''}`} s={s} now={now} root={scroller} phone={!desktop} menu={phoneRowMenu} />)}
        {q ? (
          <Link className="tl-deep" to={`/search?q=${encodeURIComponent(q)}`}>
            <Search aria-hidden="true" />在对话里搜「{q}」
          </Link>
        ) : null}
      </div>
    </div>
  );
};
export default TopicsPage;
