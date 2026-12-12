/**
 * 分享对话的选轮次（电脑上是弹窗左栏，窄窗口是右侧抽屉，手机是整屏一页；三个页签共用）：
 * 顶上大字写选了第几轮到第几轮和时间段，下面一行快捷范围、搜索和「只看我问过的」，列表按日期和时段分组。
 * 点一下勾一轮；Shift + 点另一轮整段勾上；悬停（手机上长按）行尾露「从这开始」「到这结束」。
 * 怎么算都在 shareFormat.ts 的纯函数里，这里只管画和接点击。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, LocateFixed, Search } from 'lucide-react';
import { TopicBadge } from './RoleAvatar';
import {
  groupByPart,
  pickSummary,
  quickRanges,
  roundDigest,
  segmentsOf,
  selectFrom,
  selectSpan,
  toggleKey,
  type RoundDigest,
  type ShareRound,
} from './shareFormat';

const LONG_PRESS_MS = 450;

interface Row {
  round: ShareRound;
  n: number;
  digest: RoundDigest;
  at: number | null;
}

const hm = (sec: number | null): string => {
  if (!sec) return '';
  const d = new Date(sec * 1000);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};

/** 一轮的“谁”：负责人、管家，话题是 T 号徽标加标题；单个话题自己的对话里不写（每轮都一样） */
const Who: React.FC<{ round: ShareRound }> = ({ round }) => {
  const sp = round.speaker;
  if (!sp || sp.sameInPicker) return null;
  if (sp.kind === 'topic') {
    return (
      <span className="shp-who">
        <TopicBadge number={sp.number} />
        <span className="shp-who-t">{sp.name}</span>
      </span>
    );
  }
  return <span className="shp-who">{sp.name}</span>;
};

interface RowActs {
  onRow: (key: string, shift: boolean) => void;
  onEdge: (key: string, edge: 'start' | 'end') => void;
  onPress: (key: string, down: boolean, e: React.PointerEvent) => void;
}

interface RowProps {
  row: Row;
  on: boolean;
  /** 选中的这一段的头、尾（一段只有一轮时都不标） */
  edge: 'start' | 'end' | '';
  mine: boolean;
  armed: boolean;
  touch: boolean;
  acts: RowActs;
}

/** 背景轮询换了轮次对象、这一行的内容和状态都没变时不重画（摘要是缓存过的同一个对象） */
const sameRow = (a: RowProps, b: RowProps): boolean => a.on === b.on && a.edge === b.edge && a.mine === b.mine
  && a.armed === b.armed && a.touch === b.touch && a.acts === b.acts && a.row.digest === b.row.digest
  && a.row.n === b.row.n && a.row.round.key === b.row.round.key && a.row.round.speaker?.number === b.row.round.speaker?.number;

const PickRow = React.memo(function PickRow({ row, on, edge, mine, armed, touch, acts }: RowProps) {
  const { round, n, digest } = row;
  const { onRow, onEdge, onPress } = acts;
  return (
    <div
      className={`shp-row${on ? ' on' : ''}${edge ? ` ${edge}` : ''}${armed ? ' armed' : ''}`}
      role="option"
      aria-selected={on}
      tabIndex={0}
      data-key={round.key}
      data-testid="share-pick-row"
      onClick={(e) => onRow(round.key, e.shiftKey)}
      onKeyDown={(e) => {
        if (e.key === ' ' || e.key === 'Enter') {
          e.preventDefault();
          onRow(round.key, e.shiftKey);
        }
      }}
      onPointerDown={(e) => onPress(round.key, true, e)}
      onPointerUp={(e) => onPress(round.key, false, e)}
      onPointerLeave={(e) => onPress(round.key, false, e)}
      onPointerCancel={(e) => onPress(round.key, false, e)}
      onContextMenu={(e) => {
        if (touch) e.preventDefault();
      }}
    >
      <span className="shp-ck" aria-hidden="true">{on ? <Check /> : null}</span>
      <div className="shp-main">
        <div className="shp-h">
          <span className="shp-n">{n}</span>
          {row.at ? <span className="shp-t">{hm(row.at)}</span> : null}
          <Who round={round} />
          {digest.auto ? <span className="shp-auto">· 自己醒来</span> : null}
          {mine ? <span className="shp-mine short">你点分享的这轮</span> : null}
          {edge ? <span className="shp-edge short">{edge === 'start' ? '起点' : '终点'}</span> : null}
        </div>
        {digest.ask ? (
          <>
            <div className="shp-l"><i>你</i><span>{digest.ask}</span></div>
            <div className="shp-l shp-a"><i>答</i><span>{digest.answer}</span></div>
          </>
        ) : (
          <div className="shp-l shp-a"><span>{digest.answer}</span></div>
        )}
      </div>
      <span className="shp-ends">
        <button type="button" className="short" onClick={(e) => { e.stopPropagation(); onEdge(round.key, 'start'); }}>从这开始</button>
        <button type="button" className="short" onClick={(e) => { e.stopPropagation(); onEdge(round.key, 'end'); }}>到这结束</button>
      </span>
    </div>
  );
}, sameRow);

export interface SharePickerProps {
  rounds: ShareRound[];
  selected: string[];
  initialKey: string;
  onPick: (keys: string[]) => void;
  /** 手机上：长按出「从这开始」「到这结束」，底部提示换成长按的说法 */
  touch?: boolean;
}

export const SharePicker: React.FC<SharePickerProps> = ({ rounds, selected, initialKey, onPick, touch = false }) => {
  const [query, setQuery] = useState<string>('');
  const [onlyAsked, setOnlyAsked] = useState<boolean>(false);
  const [armed, setArmed] = useState<string>('');
  const listRef = useRef<HTMLDivElement | null>(null);
  const anchorRef = useRef<string>(initialKey);
  const pressRef = useRef<{ key: string; timer: number; fired: boolean } | null>(null);
  // 背景轮询每两三秒给一份新的轮次数组：摘要按“这一轮的正文没变”缓存，不每次把几百轮的 Markdown 重新去一遍
  const cacheRef = useRef<Map<string, RoundDigest>>(new Map());

  const order: string[] = useMemo(() => rounds.map((r) => r.key), [rounds]);
  const rows: Row[] = useMemo(() => {
    const prev = cacheRef.current;
    const next = new Map<string, RoundDigest>();
    const edge = (t: string): string => `${t.length}:${t.slice(0, 24)}:${t.slice(-24)}`;
    const out = rounds.map((round, i) => {
      const a = round.agent;
      const sig = [round.key, round.owner.map((o) => edge(o.display ?? o.body)).join(','), a?.status ?? '', a ? edge(a.body) : '',
        a?.auto ? 1 : 0, a?.ended_at ?? '', round.speaker?.name ?? ''].join('|');
      const digest = prev.get(sig) ?? roundDigest(round);
      next.set(sig, digest);
      return { round, n: i + 1, digest, at: digest.at };
    });
    // 只留这一批用到的：在回答的轮次每次轮询正文都变，旧的签名不留着占内存
    cacheRef.current = next;
    return out;
  }, [rounds]);
  const selectedSet = useMemo(() => new Set(selected), [selected]);
  const summary = useMemo(() => pickSummary(rounds, selected), [rounds, selected]);
  const quick = useMemo(() => quickRanges(rounds, initialKey, Math.floor(Date.now() / 1000)), [rounds, initialKey]);
  const edges = useMemo(() => {
    const out = new Map<string, 'start' | 'end'>();
    for (const s of segmentsOf(order, selected)) {
      if (s.from === s.to) continue;
      out.set(order[s.from], 'start');
      out.set(order[s.to], 'end');
    }
    return out;
  }, [order, selected]);
  const q: string = query.trim().toLowerCase();
  const shown: Row[] = useMemo(
    () => rows.filter((r) => (!onlyAsked || r.digest.ask) && (!q || r.digest.text.includes(q))),
    [rows, onlyAsked, q],
  );
  const groups = useMemo(() => groupByPart(shown), [shown]);
  // 搜索或「只看我问过的」时，Shift 连选和起点终点只连看得见的轮次，不把筛掉的悄悄带进分享
  const filtering: boolean = onlyAsked || q.length > 0;
  const spanOrder: string[] = useMemo(() => (filtering ? shown.map((r) => r.round.key) : order), [filtering, shown, order]);
  const sameKeys = (a: readonly string[], b: readonly string[]): boolean => a.length === b.length && a.every((k, i) => k === b[i]);

  const scrollTo = (key: string): void => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(key)}"]`);
    el?.scrollIntoView({ block: 'center' });
  };
  // 打开时把点分享的那一轮滚到中间
  useEffect(() => {
    scrollTo(initialKey);
  }, [initialKey]);

  const onRow = (key: string, shift: boolean): void => {
    if (pressRef.current?.fired) {
      pressRef.current = null;
      return;
    }
    setArmed('');
    if (shift && anchorRef.current && anchorRef.current !== key) onPick(selectSpan(spanOrder, selected, anchorRef.current, key));
    else onPick(toggleKey(selected, key));
    anchorRef.current = key;
  };
  const onEdge = (key: string, edge: 'start' | 'end'): void => {
    setArmed('');
    onPick(selectFrom(spanOrder, selected, key, edge));
    anchorRef.current = key;
  };
  const onPress = (key: string, down: boolean, e: React.PointerEvent): void => {
    if (e.pointerType !== 'touch') return;
    if (down) {
      const press = { key, timer: 0, fired: false };
      press.timer = window.setTimeout(() => {
        press.fired = true;
        setArmed(key);
      }, LONG_PRESS_MS);
      pressRef.current = press;
      return;
    }
    if (pressRef.current && !pressRef.current.fired) {
      window.clearTimeout(pressRef.current.timer);
      pressRef.current = null;
    }
  };
  useEffect(() => () => {
    if (pressRef.current) window.clearTimeout(pressRef.current.timer);
  }, []);
  // 行拿到的回调一直是同一个对象，里面转去调这一次渲染的版本
  const live = useRef<RowActs>({ onRow, onEdge, onPress });
  live.current = { onRow, onEdge, onPress };
  const acts: RowActs = useMemo(() => ({
    onRow: (key, shift) => live.current.onRow(key, shift),
    onEdge: (key, edge) => live.current.onEdge(key, edge),
    onPress: (key, down, e) => live.current.onPress(key, down, e),
  }), []);

  const firstSelected: string | undefined = order.find((k) => selectedSet.has(k));
  return (
    <div className={`shp${touch ? ' touch' : ''}`} data-testid="share-picker">
      <div className="shp-sum">
        <div className="shp-sum-top">
          <b className="shp-range" data-testid="share-pick-range">{summary.title}</b>
          {firstSelected ? (
            <button type="button" className="shp-locate short" onClick={() => scrollTo(firstSelected)}>
              <LocateFixed aria-hidden="true" /> 定位已选
            </button>
          ) : null}
        </div>
        <div className="shp-sum-line">{summary.line}</div>
        {summary.segments.length ? (
          <div className="shp-segs">
            <span>分 {summary.segments.length} 段：</span>
            {summary.segments.map((s) => (
              <button key={s.key} type="button" className="shp-seg short" onClick={() => scrollTo(s.key)}>{s.label}</button>
            ))}
          </div>
        ) : null}
      </div>
      {quick.length > 1 ? (
        <div className="shp-quick">
          {quick.map((r) => (
            <button
              key={r.id}
              type="button"
              className={`shp-chip short${sameKeys(r.keys, selected) ? ' on' : ''}`}
              aria-pressed={sameKeys(r.keys, selected)}
              onClick={() => {
                onPick(r.keys);
                anchorRef.current = r.keys[r.keys.length - 1] ?? initialKey;
                if (r.keys[0]) window.setTimeout(() => scrollTo(r.keys[0]), 0);
              }}
            >
              {r.label}
            </button>
          ))}
        </div>
      ) : null}
      <div className="shp-find">
        <label className="shp-search">
          <Search aria-hidden="true" />
          <input
            value={query}
            placeholder="搜索轮次里的字"
            aria-label="搜索轮次里的字"
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== 'Escape' || e.nativeEvent.isComposing || e.keyCode === 229) return;
              e.preventDefault();
              e.stopPropagation();
              if (query) setQuery('');
              else e.currentTarget.blur();
            }}
          />
        </label>
        <label className="shp-only short">
          <input type="checkbox" role="switch" checked={onlyAsked} onChange={(e) => setOnlyAsked(e.target.checked)} />
          <span className="shp-sw" aria-hidden="true" />
          只看我问过的
        </label>
      </div>
      <div className="shp-list" ref={listRef} role="listbox" aria-multiselectable="true" aria-label="对话轮次" data-sheet-no-drag>
        {groups.map((g) => (
          <section key={g.id} className="shp-group">
            <div className="shp-gh"><span>{g.label}</span><span>{g.rows.length} 轮</span></div>
            {g.rows.map((row) => (
              <PickRow
                key={row.round.key}
                row={row}
                on={selectedSet.has(row.round.key)}
                edge={edges.get(row.round.key) ?? ''}
                mine={row.round.key === initialKey}
                armed={armed === row.round.key}
                touch={touch}
                acts={acts}
              />
            ))}
          </section>
        ))}
        {!shown.length ? <p className="shp-empty">{q ? `没有轮次里有“${query.trim()}”` : '还没有你问过的轮次'}</p> : null}
      </div>
      <div className="shp-tip">
        {touch
          ? '点一下勾一轮 · 长按一轮设起点、终点'
          : <>点一下勾一轮 · <kbd>Shift</kbd> + 点另一轮连成一段 · 悬停行尾设起点、终点</>}
      </div>
    </div>
  );
};
