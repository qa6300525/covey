import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, ChevronDown, ChevronRight, ChevronUp } from 'lucide-react';
import type { ReportResponse, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { usePaneNavigate } from './PaneContext';
import { metrics, type ProjectMetrics } from './projectData';
import { buildReport, ticks, type Lane, type ReportModel, type Round } from './reportData';
import { DONE_SHOWN, PLAN_EXPLAIN, PLAN_PREVIEW, TIMELINE_ID, WAIT_LABEL, defaultWindow, doneMarks, groupLanes, lastAt, laneTip, phoneDefault, phoneWindows, planDeltaText, planMins, planSummary, segments, selectPlanList, tickLabels, timelineFoldLabel, windows, type DoneMark, type Overrun, type PhoneWindows, type PlanFilter, type PlanSummary, type Seg, type Window } from './reportView';
import { dayKey, fmtDur, fmtTok, hhmm, shortWhen } from './format';
import { retroOf, waited, type Retro } from './briefOne';
import { selectTopicView } from './topicSelectors';
import { Sheet } from './m/Sheet';

const GREY = 'var(--bar-actual)';
const mins = (sec: number): string => `${Math.max(0, Math.round(sec / 60))} 分`;
/** 短时长：“47分”“4时06分”，放在时间轴右边一列 */
const short = (sec: number): string => {
  const m: number = Math.max(0, Math.round(sec / 60));
  return m < 60 ? `${m}分` : `${Math.floor(m / 60)}时${String(m % 60).padStart(2, '0')}分`;
};
/** 时间轴上的时刻：今天只写钟点，别的日子带日期（按上海算，和别处同一个写法） */
const when = (v: number, now: number): string => shortWhen(v, now);
/** 一段的结束：和开始同一天只写钟点，跨了天照 when 写 */
const until = (s: number, e: number, now: number): string => (dayKey(s) === dayKey(e) ? hhmm(e) : when(e, now));

/** 等你那段上面的“等你 N 小时”：一律收在这一行的轨道里，放不下的截成省略号。从左半边开始的贴着起点往右写，
 *  从右半边开始的（“还在等”的那段终点就是现在，总在最右）贴着终点往左写；以前一律从起点往右写、不换行，
 *  手机上轨道只有两三百像素，字画出卡片，把简报整页撑得能左右拖 */
const waitLabelBox = (a: number, b: number): React.CSSProperties =>
  a > 50 ? { right: `calc(${100 - b}% + 2px)`, maxWidth: `calc(${b}% - 2px)` } : { left: `calc(${a}% + 2px)`, maxWidth: `calc(${100 - a}% - 2px)` };

/** 一行：话题名 | 段、等你的细线、做完的勾 | 几轮 · 用时 · 等你 */
/** 手机上点了一行（轨道）弹出的小卡：写什么、贴在哪一行下面 */
type OnTip = (text: string, row: HTMLElement) => void;
/** 手机的轨道整条是一个按钮（一行 44px 高）：点哪里就看离那里最近的一处（一段轮次、等你的一段、做完、预计做完）的起止时刻，
 *  不靠悬停才出来的 title，也不用去点几像素宽的细条 */
const trackProps = (l: Lane, w: Window, now: number, onTip: OnTip | undefined, label: string) => (onTip ? {
  role: 'button' as const,
  tabIndex: 0,
  'aria-label': label,
  onClick: (e: React.MouseEvent<HTMLDivElement>) => {
    const r: DOMRect = e.currentTarget.getBoundingClientRect();
    onTip(laneTip(l, w, ((e.clientX - r.left) / Math.max(1, r.width)) * 100, now), e.currentTarget);
  },
  onKeyDown: (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault();
    onTip(laneTip(l, w, 100, now), e.currentTarget);
  },
} : {});

const LaneRow: React.FC<{ l: Lane; w: Window; now: number; desktop: boolean; onOpen: (key: string) => void; onTip?: OnTip }> = ({ l, w, now, desktop, onOpen, onTip }) => {
  const span: number = Math.max(w.w1 - w.w0, 60);
  const pct = (v: number): number => Math.min(100, Math.max(0, ((v - w.w0) / span) * 100));
  const segs: Seg[] = segments(l.rounds).filter((g: Seg) => g.e >= w.w0 && g.s <= w.w1);
  const waits = l.waits.filter((x) => x.e >= w.w0 && x.s <= w.w1);
  const longest = waits.reduce<(typeof waits)[number] | undefined>((a, x) => (!a || x.e - x.s > a.e - a.s ? x : a), undefined);
  const doneAt: number | null = selectTopicView({ tone: l.tone, state: l.state }).finished && l.rounds.length ? lastAt(l) : null;
  const wait: number = l.waits.reduce((s: number, x) => s + (x.e - x.s), 0);
  const work: number = l.rounds.reduce((s: number, r: Round) => s + r.seconds, 0);
  const name: string = l.title ? `${l.label} ${l.title}` : l.label;
  return (
    <div className="rtl-row">
      <a className="rtl-nm" role="button" title={`${name}（点开话题）`} onClick={() => onOpen(l.key)}>
        <span className="n">{l.label}</span>
        {desktop ? <span>{l.title}</span> : null}
      </a>
      <div className="rtl-tr" {...trackProps(l, w, now, desktop ? undefined : onTip, `${name}：${l.rounds.length} 轮，点一下看这一处的时间`)}>
        {segs.map((g: Seg, i: number) => {
          const a: number = pct(g.s);
          const b: number = pct(g.e);
          return (
            <i key={i} className={`rtl-bar${g.live ? ' live' : g.failed ? ' fail' : ''}`} style={{ left: `${a}%`, width: `${Math.max(b - a, 0.5)}%` }} title={desktop ? `${g.k} 轮 · ${when(g.s, now)}–${g.live ? '现在' : until(g.s, g.e, now)}${g.failed ? ' · 停住了' : ''}` : undefined}>
              {desktop && g.k >= 3 && b - a > 2.5 ? <span className="k">{g.k} 轮</span> : null}
            </i>
          );
        })}
        {waits.map((x, i: number) => {
          const a: number = pct(x.s);
          const b: number = pct(x.e);
          if (b - a < 0.3) return null;
          return (
            <React.Fragment key={`w${i}`}>
              <i className="rtl-wait" style={{ left: `${a}%`, width: `${b - a}%` }} title={desktop ? `${x.open ? '还在等你' : '等过你'} ${fmtDur(x.e - x.s, false)}（${when(x.s, now)} 起）` : undefined} />
              {x === longest && x.e - x.s >= WAIT_LABEL ? <span className="rtl-wt" style={waitLabelBox(a, b)}>等你 {fmtDur(x.e - x.s, false)}{x.open ? '（还在等）' : ''}</span> : null}
            </React.Fragment>
          );
        })}
        {/* 手机上做完的勾不画在每一行里：按时刻聚在「做完」那一行（DoneRow），同一刻做完的几个合成一个 ✓×N */}
        {desktop && doneAt && doneAt >= w.w0 && doneAt <= w.w1 ? <i className="rtl-ok" style={{ left: `${pct(doneAt)}%` }} title={`${when(doneAt, now)} 做完`}><Check size={9} strokeWidth={3} aria-hidden="true" /></i> : null}
        {l.due && l.due <= w.w1 + 3600 ? <i className="rtl-due" style={desktop ? { left: `${pct(Math.min(l.due, w.w1))}%` } : { left: edge(pct(Math.min(l.due, w.w1))) }} title={desktop ? `预计 ${shortWhen(l.due, now)} 做完` : undefined} /> : null}
      </div>
      {desktop ? (
        <div className="rtl-sm">
          {l.rounds.length} 轮 · {short(work)}
          {wait >= 1800 ? <span className="w"> · 等你 {short(wait)}</span> : null}
        </div>
      ) : null}
    </div>
  );
};

/** 手机上轨道两头的标记（做完的勾、预计做完）不伸出轨道：位置夹在离两头 7px（勾的半宽）以内 */
const edge = (pct: number): string => `clamp(7px, ${pct}%, calc(100% - 7px))`;

/** 手机「做完 N」那一行：这一组做完的勾按时刻聚在轨道上（同一刻的几个合成一个 ✓×N），点这一行看离点的位置最近的那一刻是谁做完的 */
const DoneRow: React.FC<{ lanes: Lane[]; label: string; w: Window; now: number; onTip: OnTip }> = ({ lanes, label, w, now, onTip }) => {
  const marks: DoneMark[] = doneMarks(lanes, w);
  const tipOf = (pct: number): string => {
    if (!marks.length) return `${label} · 这段时间里没有做完的`;
    const m: DoneMark = marks.reduce((a, b) => (Math.abs(b.pct - pct) < Math.abs(a.pct - pct) ? b : a));
    return `${shortWhen(m.at, now)} 做完：${m.lanes.map((l: Lane) => (l.title ? `${l.label} ${l.title}` : l.label)).join('、')}`;
  };
  return (
    <div className="rtl-row rtl-donerow">
      <span className="rtl-grp">{label}</span>
      <div
        className="rtl-tr"
        role="button"
        tabIndex={0}
        aria-label={`${label}：${marks.length ? marks.map((m: DoneMark) => `${shortWhen(m.at, now)} ${m.lanes.length} 个`).join('，') : '这段时间里没有做完的'}`}
        onClick={(e: React.MouseEvent<HTMLDivElement>) => {
          const r: DOMRect = e.currentTarget.getBoundingClientRect();
          onTip(tipOf(((e.clientX - r.left) / Math.max(1, r.width)) * 100), e.currentTarget);
        }}
        onKeyDown={(e: React.KeyboardEvent<HTMLDivElement>) => {
          if (e.key !== 'Enter' && e.key !== ' ') return;
          e.preventDefault();
          onTip(tipOf(100), e.currentTarget);
        }}
      >
        {marks.map((m: DoneMark) => (
          // 几个同一刻做完的画成「✓×N」小胶囊：在右半边往左长、左半边往右长，整个留在轨道里
          <i key={m.at} className={`rtl-ok${m.lanes.length > 1 ? ` n${m.pct > 50 ? ' r' : ''}` : ''}`} style={{ left: edge(m.pct) }}>
            <Check size={9} strokeWidth={3} aria-hidden="true" />
            {m.lanes.length > 1 ? <b>×{m.lanes.length}</b> : null}
          </i>
        ))}
      </div>
    </div>
  );
};

/** 手机的时间范围：「今天」「7 天」「全部」三个按钮，其余每一天收进「日期」底部面板（以前一天一项排成一长条，十几天的专项撑到近 1000px、右边硬切） */
const PhoneRange: React.FC<{ o: PhoneWindows; cur: string; lanes: Lane[]; onPick: (key: string) => void }> = ({ o, cur, lanes, onPick }) => {
  const [open, setOpen] = useState<boolean>(false);
  // 专项还不到一天：只有「今天」一个可选，不画这一排
  if (o.quick.length < 2 && !o.days.length) return null;
  const day: Window | undefined = o.days.find((d: Window) => d.key === cur);
  return (
    <div className="rtl-range" role="group" aria-label="时间范围">
      {o.quick.map((w: Window) => (
        <button key={w.key} type="button" className={w.key === cur ? 'on' : ''} aria-pressed={w.key === cur} onClick={() => onPick(w.key)}>{w.label}</button>
      ))}
      {o.days.length ? (
        <button type="button" className={`rtl-day${day ? ' on' : ''}`} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}>
          {day ? day.label : '日期'}<ChevronDown aria-hidden="true" />
        </button>
      ) : null}
      <Sheet open={open} onClose={() => setOpen(false)} title="看哪一天" className="rtl-days">
        {o.days.map((d: Window) => {
          const g = groupLanes(lanes, d);
          const n: number = g.live.length + g.done.length;
          const date = new Date(d.w0 * 1000);
          return (
            <button
              key={d.key}
              type="button"
              className={`rtl-dayrow${d.key === cur ? ' on' : ''}`}
              aria-current={d.key === cur ? 'date' : undefined}
              onClick={() => {
                onPick(d.key);
                setOpen(false);
              }}
            >
              <span>{date.getMonth() + 1} 月 {date.getDate()} 日 · 周{'日一二三四五六'[date.getDay()]}</span>
              <small>{n ? `${n} 个话题有动静` : '没有动静'}</small>
            </button>
          );
        })}
      </Sheet>
    </div>
  );
};

const Fold: React.FC<{
  open: boolean;
  title: string;
  countText?: string;
  up?: boolean;
  testId?: string;
  onToggle: () => void;
}> = ({ open, title, countText, up, testId, onToggle }) => (
  <button
    type="button"
    className={`rtl-fold${open ? ' is-open' : ''}`}
    aria-expanded={open}
    data-testid={testId}
    onClick={onToggle}
  >
    {up && open ? (
      <ChevronUp className="rtl-fold-ic" aria-hidden="true" />
    ) : (
      <ChevronRight className={`rtl-fold-ic${open ? ' is-rot' : ''}`} aria-hidden="true" />
    )}
    <span className="lbl">{title}</span>
    {countText ? <span className="rtl-fold-n short">{countText}</span> : null}
  </button>
);

/** 时间轴（方案 A，精简泳道）：默认最近 24 小时；在做的排最上，做完的显示最近 DONE_SHOWN 个，其余、更早做完的、停掉的各折一行；
 * 连着的几轮合成一段，等你画细线，负责人一行只画刻度。
 * 手机（手机端重构第 3 批）：时间范围是「今天 / 7 天 / 全部」加「日期」面板；一行 44px，点轨道弹小卡写那一处的起止时刻（不靠悬停的 title）；
 * 做完的勾聚在「做完 N」那一行、同一刻的合成 ✓×N，勾和预计做完的标记都夹在轨道里、不伸出“现在”那条线 */
const Timeline: React.FC<{ model: ReportModel; lead: Lane | undefined; now: number; desktop: boolean }> = ({ model, lead, now, desktop }) => {
  const nav = usePaneNavigate();
  const opts: Window[] = useMemo(() => windows(model.t0, now), [model.t0, now]);
  const popts: PhoneWindows = useMemo(() => phoneWindows(model.t0, now), [model.t0, now]);
  const [key, setKey] = useState<string>(() => (desktop ? defaultWindow(model.lanes, opts) : phoneDefault(model.lanes, popts)));
  const [open, setOpen] = useState<Record<string, boolean>>({});
  // 手机：点一行弹的小卡（贴在那一行下面），点别处、换时间范围收起
  const [tip, setTip] = useState<{ text: string; top: number } | null>(null);
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!tip) return undefined;
    const away = (e: PointerEvent): void => {
      if (!(e.target as Element | null)?.closest?.('.rtl-tr, .rtl-tip')) setTip(null);
    };
    document.addEventListener('pointerdown', away, true);
    return () => document.removeEventListener('pointerdown', away, true);
  }, [tip]);
  const onTip: OnTip = (text: string, row: HTMLElement): void => {
    const b: DOMRect | undefined = body.current?.getBoundingClientRect();
    const r: DOMRect = row.getBoundingClientRect();
    setTip({ text, top: b ? r.bottom - b.top + 2 : 0 });
  };
  const phoneAll: Window[] = [...popts.quick, ...popts.days];
  const w: Window = desktop ? (opts.find((o: Window) => o.key === key) ?? opts[0]) : (phoneAll.find((o: Window) => o.key === key) ?? popts.quick[0]);
  const g = groupLanes(model.lanes, w);
  const shownDone: Lane[] = open.done ? g.done : g.done.slice(0, DONE_SHOWN);
  const moreDone: Lane[] = g.done.slice(DONE_SHOWN);
  const span: number = Math.max(w.w1 - w.w0, 60);
  const pct = (v: number): number => Math.min(100, Math.max(0, ((v - w.w0) / span) * 100));
  const leadRounds: Round[] = lead ? lead.rounds.filter((r: Round) => r.e >= w.w0 && r.s <= w.w1) : [];
  const onOpen = (k: string): void => {
    void nav(`/topics/${encodeURIComponent(k)}`);
  };
  const toggle = (k: string): void => setOpen((o) => ({ ...o, [k]: !o[k] }));
  const nowIn: boolean = now >= w.w0 && now <= w.w1 + 60;
  // 手机端宽度较窄，限制刻度数防止日期标签重叠
  const axis: number[] = ticks(w.w0, w.w1, desktop ? 6 : 4);
  const axisText: string[] = tickLabels(axis, now);
  const row = (l: Lane) => <LaneRow key={l.key} l={l} w={w} now={now} desktop={desktop} onOpen={onOpen} onTip={onTip} />;
  const hasMainTracks: boolean = Boolean(lead || g.live.length || g.done.length);
  const hasFolds: boolean = Boolean(moreDone.length || g.older.length || g.idle.length);
  const doneFold = timelineFoldLabel('done', moreDone.length, w.key, !!open.done);
  const olderFold = timelineFoldLabel('older', g.older.length, w.key, !!open.older);
  const idleFold = timelineFoldLabel('idle', g.idle.length, w.key, !!open.idle);
  return (
    <div className="rtl">
      <div className="rtl-head">
        <span className="rlg">
          <span><i className="sw" style={{ background: 'var(--run)' }} />在做</span>
          <span><i className="sw" style={{ background: GREY }} />已做轮次</span>
          <span><i className="sw" style={{ background: 'var(--fail)' }} />停住了</span>
          <span><i className="sw" style={{ background: 'var(--wait)', height: 2 }} />等你</span>
          <span><span style={{ color: 'var(--done)' }}>●</span>&nbsp;话题做完</span>
        </span>
        {desktop ? (
          <span className="rtl-seg">
            {opts.map((o: Window) => (
              <a key={o.key} role="button" className={o.key === w.key ? 'on' : ''} onClick={() => setKey(o.key)}>{o.label}</a>
            ))}
          </span>
        ) : <PhoneRange o={popts} cur={w.key} lanes={model.lanes} onPick={(k: string) => { setKey(k); setTip(null); }} />}
      </div>
      <div className="rtl-body" ref={body}>
        <div className="rtl-ax">
          {axis.map((v: number, i: number) => (
            <span key={v} style={{ left: `${pct(v)}%`, transform: pct(v) > 85 ? 'translateX(-100%)' : undefined }}>{axisText[i]}</span>
          ))}
          {nowIn ? <span className="nowt" style={{ left: `${pct(now)}%`, transform: pct(now) > 85 ? 'translateX(-100%)' : undefined }}>现在 {hhmm(now)}</span> : null}
        </div>
        {hasMainTracks ? (
          <div className="rtl-tracks" data-testid="timeline-tracks">
            {lead ? (
              <div className="rtl-row lead">
                <span className="rtl-nm" style={{ color: 'var(--accent-t)' }}><span>负责人</span></span>
                <div className="rtl-tr" {...trackProps(lead, w, now, desktop ? undefined : onTip, `负责人：${leadRounds.length} 轮，点一下看这一处的时间`)}>
                  {leadRounds.map((r: Round) => (
                    <i key={r.turn.seq} className={`rtl-tick${r.live ? ' live' : ''}`} style={{ left: `${pct(r.e)}%` }} title={desktop ? `负责人第 ${r.n} 轮 · ${when(r.e, now)}` : undefined} />
                  ))}
                </div>
                {desktop ? <div className="rtl-sm">运行 {leadRounds.length} 轮</div> : null}
              </div>
            ) : null}
            {g.live.length ? <div className="rtl-grp">在做 {g.live.length}</div> : null}
            {g.live.map(row)}
            {g.done.length ? (desktop
              ? <div className="rtl-grp">做完 {g.done.length}{moreDone.length && !open.done ? `（显示最近 ${DONE_SHOWN} 个）` : ''}</div>
              : <DoneRow lanes={g.done} label={`做完 ${g.done.length}`} w={w} now={now} onTip={onTip} />) : null}
            {shownDone.map(row)}
            {nowIn ? <div className="rtl-nowbox" data-testid="timeline-nowline"><i style={{ left: `min(${pct(now)}%, calc(100% - 1px))` }} /></div> : null}
          </div>
        ) : null}
        {hasFolds ? (
          <div className="rtl-folds" data-testid="timeline-folds">
            {moreDone.length ? (
              <div className="rtl-fold-grp">
                <Fold open={!!open.done} title={doneFold.title} countText={doneFold.countText} up testId="timeline-fold-done" onToggle={() => toggle('done')} />
              </div>
            ) : null}
            {g.older.length ? (
              <div className="rtl-fold-grp">
                <Fold open={!!open.older} title={olderFold.title} countText={olderFold.countText} testId="timeline-fold-older" onToggle={() => toggle('older')} />
                {open.older ? <div className="rtl-fold-rows" data-testid="timeline-rows-older">{g.older.map(row)}</div> : null}
              </div>
            ) : null}
            {g.idle.length ? (
              <div className="rtl-fold-grp">
                <Fold open={!!open.idle} title={idleFold.title} countText={idleFold.countText} testId="timeline-fold-idle" onToggle={() => toggle('idle')} />
                {open.idle ? <div className="rtl-fold-rows" data-testid="timeline-rows-idle">{g.idle.map(row)}</div> : null}
              </div>
            ) : null}
          </div>
        ) : null}
        {tip ? <div className="rtl-tip" role="status" style={{ top: tip.top }}>{tip.text}</div> : null}
      </div>
    </div>
  );
};

/** 明细块标题行右边的切换：电脑是那排小字（rtl-seg），手机是 44px 高的两颗按钮 */
const Switch: React.FC<{ desktop: boolean; items: [string, string][]; cur: string; onPick: (k: string) => void }> = ({ desktop, items, cur, onPick }) => (desktop ? (
  <span className="rtl-seg">
    {items.map(([k, label]) => <a key={k} role="button" className={cur === k ? 'on' : ''} onClick={() => onPick(k)}>{label}</a>)}
  </span>
) : (
  <span className="rpt-sw" role="group">
    {items.map(([k, label]) => <button key={k} type="button" className={cur === k ? 'on' : ''} aria-pressed={cur === k} onClick={() => onPick(k)}>{label}</button>)}
  </span>
));

interface TokenGroup {
  lane: Lane;
  rounds: Round[];
  tokens: number;
  input: number;
  output: number;
  cache: number;
  seconds: number;
  live: boolean;
  failed: boolean;
}

const FIRST = 6;
const roundTok = (r: Round): number => r.turn.usage?.total ?? 0;

/** token 花在哪：先一句结论（前 3 个话题占多少、多少是缓存读），表里默认一个话题一行、只列前 FIRST 个；点开一行看各轮的输入、输出 */
const TokenTable: React.FC<{ model: ReportModel; desktop: boolean; overs: Set<string> }> = ({ model, desktop, overs }) => {
  const [open, setOpen] = useState<Set<string>>(() => new Set<string>());
  const [all_, setAll] = useState<boolean>(false);
  const [by, setBy] = useState<'tok' | 'time'>('tok');
  // 网页只给最近几轮推了用量：没有 token 也没有用时的轮次不算进话题，合成表尾一句
  const counted = (r: Round): boolean => r.live || r.hold || roundTok(r) > 0 || r.seconds > 0;
  const all: Round[] = model.lanes.flatMap((l: Lane) => l.rounds);
  const groups: TokenGroup[] = model.lanes
    .map((lane: Lane): TokenGroup => {
      const rounds: Round[] = lane.rounds.filter(counted);
      const sum = (f: (r: Round) => number): number => rounds.reduce((s: number, r: Round) => s + f(r), 0);
      return {
        lane,
        rounds,
        tokens: sum(roundTok),
        input: sum((r: Round) => r.turn.usage?.input ?? 0),
        output: sum((r: Round) => r.turn.usage?.output ?? 0),
        cache: sum((r: Round) => r.turn.usage?.cache_read ?? 0),
        seconds: sum((r: Round) => r.seconds),
        live: rounds.some((r: Round) => r.live),
        failed: rounds.some((r: Round) => r.failed),
      };
    })
    .filter((g: TokenGroup) => g.rounds.length)
    .sort((a: TokenGroup, b: TokenGroup) => (by === 'tok' ? b.tokens - a.tokens || b.seconds - a.seconds : b.seconds - a.seconds || b.tokens - a.tokens));
  const total: number = groups.reduce((s: number, g: TokenGroup) => s + g.tokens, 0);
  const byTok: TokenGroup[] = [...groups].sort((a, b) => b.tokens - a.tokens);
  const top3: TokenGroup[] = byTok.slice(0, 3).filter((g: TokenGroup) => g.tokens > 0);
  const share: number = total ? Math.round((top3.reduce((s: number, g: TokenGroup) => s + g.tokens, 0) / total) * 100) : 0;
  const input: number = groups.reduce((s: number, g: TokenGroup) => s + g.input, 0);
  const cache: number = groups.reduce((s: number, g: TokenGroup) => s + g.cache, 0);
  const output: number = groups.reduce((s: number, g: TokenGroup) => s + g.output, 0);
  const cachePct: number | null = input > 0 ? Math.round((cache / input) * 100) : null;
  const bare: number = all.length - groups.reduce((s: number, g: TokenGroup) => s + g.rounds.length, 0);
  const max: number = Math.max(1, ...groups.map((g: TokenGroup) => g.tokens));
  const shown: TokenGroup[] = all_ ? groups : groups.slice(0, FIRST);
  const rest: TokenGroup[] = groups.slice(FIRST);
  const work: number = groups.filter((g: TokenGroup) => !g.lane.lead).reduce((s: number, g: TokenGroup) => s + g.seconds, 0);
  const toggle = (key: string): void =>
    setOpen((prev: Set<string>) => {
      const next = new Set<string>(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  const colour = (lane: Lane, live: boolean, failed: boolean): string => (live ? 'var(--run)' : failed ? 'var(--fail)' : lane.lead ? 'var(--a1)' : GREY);
  const nameOf = (l: Lane): string => (l.lead ? '负责人' : l.title ? `${l.label} ${l.title}` : l.label);
  const cols: number = desktop ? 6 : 4;
  return (
    <div className="card rt-card rpt-tok" style={{ minWidth: 0 }}>
      <div className="rpt-h">
        <b>token 花在哪</b>
        <Switch desktop={desktop} items={[['tok', '按 token'], ['time', '按用时']]} cur={by} onPick={(k: string) => setBy(k === 'time' ? 'time' : 'tok')} />
      </div>
      {total ? (
        <p className="rpt-big">
          {groups.length > 2 ? (
            <>
              共 {fmtTok(total)}，<b>前 {top3.length} 个话题占 {share}%</b>：{top3.map((g: TokenGroup) => `${nameOf(g.lane)}（${g.rounds.length} 轮）`).join('、')}。
            </>
          ) : (
            <>共 {fmtTok(total)}。</>
          )}
          {cachePct !== null ? <span className="t3">其中 {cachePct}% 是缓存读（按缓存价算），新读入 {fmtTok(Math.max(0, input - cache))}、输出 {fmtTok(output)}。</span> : null}
        </p>
      ) : null}
      {desktop ? null : (
        // 手机：一个话题两行，上一行是完整的名字和 token，下一行是通栏的条和几轮、用时（不再是 96px 一列把名字切成四个字）
        <div className="rpt-ls">
          {shown.map((g: TokenGroup) => {
            const unfolded: boolean = open.has(g.lane.key);
            const c: string = colour(g.lane, g.live, g.failed && !g.live);
            return (
              <div key={g.lane.key} className={`rpt-li${unfolded ? ' open' : ''}`}>
                <button type="button" className="rpt-lh" aria-expanded={unfolded} onClick={() => toggle(g.lane.key)}>
                  <span className="rpt-l1">
                    <i className="dot" style={{ background: c }} aria-hidden="true" />
                    <span className="tt">{nameOf(g.lane)}</span>
                    <span className="v mono">{g.tokens ? fmtTok(g.tokens) : '—'}</span>
                  </span>
                  <span className="rpt-l2">
                    <span className="rpt-bar"><i style={{ width: `${(g.tokens / max) * 100}%`, background: c }} /></span>
                    <span className="m">{g.rounds.length} 轮 · {g.seconds ? mins(g.seconds) : g.live ? '在跑' : '—'}{overs.has(g.lane.key) ? <span className="rpt-flag">超时</span> : null}</span>
                  </span>
                </button>
                {unfolded ? g.rounds.map((r: Round) => (
                  <div key={`${g.lane.key}:${r.turn.seq}`} className="rpt-lsub">
                    <span>第 {r.n} 轮 · {shortWhen(r.s)}</span>
                    <span>输入 {r.turn.usage?.input ? fmtTok(r.turn.usage.input) : '—'} · 输出 {r.turn.usage?.output ? fmtTok(r.turn.usage.output) : '—'}</span>
                    <span className="mono">{roundTok(r) ? fmtTok(roundTok(r)) : r.seconds ? mins(r.seconds) : '—'}</span>
                  </div>
                )) : null}
              </div>
            );
          })}
          {rest.length ? (
            <button type="button" className="rtl-fold rpt-lmore" onClick={() => setAll(!all_)}>
              {all_ ? '收起' : `其余 ${rest.length} 个 · 共 ${fmtTok(rest.reduce((n: number, g: TokenGroup) => n + g.tokens, 0))} · 展开`}
            </button>
          ) : null}
        </div>
      )}
      {desktop ? <div style={{ overflowX: 'auto' }}>
        <table className="rpt-tb">
          <thead>
            <tr>
              <th>话题</th>
              <th className="r">用时</th>
              <th className="r">token</th>
              {desktop ? <th className="r">占比</th> : null}
              {desktop ? <th /> : null}
              <th />
            </tr>
          </thead>
          <tbody>
            {shown.map((g: TokenGroup) => {
              const { lane } = g;
              const unfolded: boolean = open.has(lane.key);
              const c: string = colour(lane, g.live, g.failed && !g.live);
              const Chev = unfolded ? ChevronDown : ChevronRight;
              return (
                <React.Fragment key={lane.key}>
                  <tr className="grp" onClick={() => toggle(lane.key)} title={unfolded ? '收起各轮' : '点开看各轮的输入、输出'}>
                    <td>
                      <div className="nm">
                        <Chev />
                        <i className="dot" style={{ background: c }} />
                        <span className="tt">{nameOf(lane)}</span>
                        {desktop ? <span className="t3" style={{ flex: 'none' }}>{g.rounds.length} 轮</span> : null}
                        {desktop && overs.has(lane.key) ? <span className="rpt-flag">超时</span> : null}
                      </div>
                      {/* 手机：轮数和“超时”挪到第二行，话题名不再被挤成“T538 …” */}
                      {desktop ? null : (
                        <div className="nm2">
                          <span>{g.rounds.length} 轮</span>
                          {overs.has(lane.key) ? <span className="rpt-flag">超时</span> : null}
                        </div>
                      )}
                    </td>
                    <td className="r mono t2">{g.seconds ? mins(g.seconds) : g.live ? '在跑' : '—'}</td>
                    <td className="r mono">{g.tokens ? fmtTok(g.tokens) : '—'}</td>
                    {desktop ? <td className="r mono t3">{total ? `${Math.round((g.tokens / total) * 100)}%` : ''}</td> : null}
                    {desktop ? <td style={{ width: '28%' }}><div className="rpt-bar"><i style={{ width: `${(g.tokens / max) * 100}%`, background: c }} /></div></td> : null}
                    <td />
                  </tr>
                  {unfolded
                    ? g.rounds.map((r: Round) => {
                        const u = r.turn.usage;
                        return (
                          <tr key={`${lane.key}:${r.turn.seq}`} className="sub">
                            <td><div className="nm"><span className="t3">第 {r.n} 轮 · {shortWhen(r.s)}</span><span className="t3 io">输入 {u?.input ? fmtTok(u.input) : '—'} · 输出 {u?.output ? fmtTok(u.output) : '—'}</span></div></td>
                            <td className="r mono t2">{r.seconds ? mins(r.seconds) : r.live ? '在跑' : '—'}</td>
                            <td className="r mono">{roundTok(r) ? fmtTok(roundTok(r)) : '—'}</td>
                            {desktop ? <td /> : null}
                            {desktop ? <td /> : null}
                            <td />
                          </tr>
                        );
                      })
                    : null}
                </React.Fragment>
              );
            })}
            {rest.length ? (
              <tr className="more-row" onClick={() => setAll(!all_)}>
                <td colSpan={cols} className="t3">{all_ ? '收起' : `其余 ${rest.length} 个 · 共 ${fmtTok(rest.reduce((s: number, g: TokenGroup) => s + g.tokens, 0))} · 展开`}</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div> : null}
      <p className="rpt-note">合计 {fmtTok(total)} · 话题共 {mins(work)}{bare ? ` · 另有 ${bare} 轮没有用量记录` : ''}</p>
    </div>
  );
};

/** 预计 vs 实际用时：通纸无框可点击排行，顶部一行统计摘要加预估来源白话说明，默认展示前 6 条，其余与无预估话题按需折叠展开 */
const PlanVsActual: React.FC<{ model: ReportModel; sum: PlanSummary; desktop: boolean }> = ({ model, sum, desktop }) => {
  const [filter, setFilter] = useState<PlanFilter | undefined>(undefined);
  const [expanded, setExpanded] = useState<boolean>(false);
  const [neverOpen, setNeverOpen] = useState<boolean>(false);
  const view = useMemo(
    () => selectPlanList(sum, { filter, expanded, preview: PLAN_PREVIEW }),
    [sum, filter, expanded],
  );
  if (!sum.rows.length && !sum.never.length && !sum.inProgress.length) return null;

  const summaryParts: React.ReactNode[] = [];
  if (sum.over.length) {
    summaryParts.push(
      <React.Fragment key="over">
        <b className="is-over">{sum.over.length} 个超出预计</b>（多花 {fmtDur(sum.overSec, false)}）
      </React.Fragment>,
    );
  }
  if (sum.within.length) {
    summaryParts.push(<b key="within">{sum.within.length} 个在预计内</b>);
  }
  if (sum.under.length) {
    summaryParts.push(
      <React.Fragment key="under">
        <b className="is-under">{sum.under.length} 个提前</b>（省 {fmtDur(sum.underSec, false)}）
      </React.Fragment>,
    );
  }

  const head: React.ReactNode = !sum.rows.length ? (
    sum.inProgress.length > 0 && !sum.never.length ? (
      <>{sum.inProgress.length} 个话题还在跑或等你，结束后再对比预计用时。</>
    ) : sum.inProgress.length > 0 ? (
      <>当前 {sum.inProgress.length} 个话题还在跑或等你（暂不比较），另有 {sum.never.length} 个已结束话题无耗时预估。</>
    ) : (
      <>这 {sum.never.length || model.plans.length} 个话题还没有耗时预估。</>
    )
  ) : (
    <>
      共预估 {sum.rows.length} 个话题：
      {summaryParts.map((part: React.ReactNode, idx: number) => (
        <React.Fragment key={idx}>
          {idx > 0 ? '、' : null}
          {part}
        </React.Fragment>
      ))}
      {sum.inProgress.length ? `，${sum.inProgress.length} 个还在跑或等你暂不比较` : ''}
      {sum.never.length ? `，另有 ${sum.never.length} 个无预估` : ''}。
    </>
  );

  const rowTitle = (r: Overrun): string => {
    const base = `${r.lane.label} ${r.lane.title || '未命名话题'}：预计 ${planMins(r.plan.plan)} → 实际 ${planMins(r.plan.act)}（${planDeltaText(r.d)}）`;
    if (!r.over || !r.worst) return base;
    return `${base}；第 ${r.worst.n} 轮超得最多${r.why ? `：${r.why}` : ''}`;
  };

  return (
    <div className="card rpt-pva" data-testid="plan-vs-actual" style={{ minWidth: 0 }}>
      <div className="rpt-h">
        <b>预计 vs 实际用时</b>
        {view.filters.length > 1 ? (
          <Switch
            desktop={desktop}
            items={view.filters.map((f): [string, string] => [f.key, f.label])}
            cur={view.activeFilter}
            onPick={(k: string) => {
              setFilter(k as PlanFilter);
              setExpanded(false);
            }}
          />
        ) : null}
      </div>
      <p className="pva-sum" data-testid="pva-summary">{head}</p>
      <p className="pva-explain" data-testid="pva-explain">{PLAN_EXPLAIN}</p>
      {view.rows.length ? (
        <>
          <div className="pva-lg" aria-hidden="true">
            <span><i className="pva-lg-p" />预计</span>
            <span><i className="pva-lg-o" />超出</span>
            <span><i className="pva-lg-u" />提前</span>
            <span><i className="pva-lg-w" />在预计内</span>
          </div>
          <div className="pva-list" data-testid="pva-list">
            {view.shown.map((r: Overrun) => (
              <Link
                key={r.lane.key}
                to={`/topics/${encodeURIComponent(r.lane.key)}`}
                className="pva-row"
                data-testid="pva-row"
                data-topic-key={r.lane.key}
                title={rowTitle(r)}
              >
                <div className="pva-r1">
                  <span className="pva-tno">{r.lane.label}</span>
                  <span className="pva-ttl">{r.lane.title || '未命名话题'}</span>
                  <span className={`pva-delta short${r.over ? ' is-over' : r.under ? ' is-under' : ''}`}>
                    {planDeltaText(r.d)}
                  </span>
                </div>
                <div className="pva-r2">
                  <span className="pva-tr" aria-hidden="true">
                    <i className="p" style={{ width: `${(r.plan.plan / view.scale) * 100}%` }} />
                    <i
                      className={`a${r.over ? ' o' : r.under ? ' u' : ''}`}
                      style={{ width: `${Math.max((r.plan.act / view.scale) * 100, 1)}%` }}
                    />
                  </span>
                  <span className="pva-dur short">
                    预计 {planMins(r.plan.plan)} → 实际 {planMins(r.plan.act)}
                  </span>
                </div>
              </Link>
            ))}
          </div>
        </>
      ) : null}
      {view.restCount > 0 || sum.never.length > 0 ? (
        <div className="pva-folds">
          {view.restCount > 0 ? (
            <Fold
              open={expanded}
              title={expanded ? `收起其余 ${view.restCount} 个` : view.foldTitle}
              countText={expanded ? '' : `${view.restCount} 个`}
              up
              testId="pva-fold-more"
              onToggle={() => setExpanded((v: boolean) => !v)}
            />
          ) : null}
          {sum.never.length > 0 ? (
            <div className="pva-never-grp">
              <Fold
                open={neverOpen}
                title="无预估话题"
                countText={`${sum.never.length} 个`}
                testId="pva-fold-never"
                onToggle={() => setNeverOpen((v: boolean) => !v)}
              />
              {neverOpen ? (
                <div className="pva-never-list" data-testid="pva-never-list">
                  {sum.never.map((l: Lane) => {
                    const work: number = l.rounds.reduce((s: number, r: Round) => s + r.seconds, 0);
                    return (
                      <Link
                        key={l.key}
                        to={`/topics/${encodeURIComponent(l.key)}`}
                        className="pva-never-row"
                        data-testid="pva-never-row"
                        data-topic-key={l.key}
                      >
                        <span className="pva-tno">{l.label}</span>
                        <span className="pva-ttl">{l.title || '未命名话题'}</span>
                        <span className="pva-never-meta short">
                          {l.rounds.length} 轮{work ? ` · ${planMins(work)}` : ''}
                        </span>
                      </Link>
                    );
                  })}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};

/** 简报里的「进展报告与时间轴」：
 * - 默认收成一行真实统计摘要（历时、话题数、token、找你次数、返工与最长等待），不把首屏拉长；
 * - 点开原地展示平铺暖石风时间轴及「token 花在哪」「预计 vs 实际用时」两块明细；
 * - 从旧 /report 链接（/brief#bo-timeline）进入时自动展开。 */
export { TIMELINE_ID };

export const ProjectTimeline: React.FC<{
  p: SnapshotProject;
  topics: SnapshotTopic[];
  lead: SnapshotTopic | undefined;
  rep: ReportResponse | undefined;
  now: number;
  defaultOpen?: boolean;
}> = ({ p, topics, lead, rep, now, defaultOpen }) => {
  const desktop: boolean = useIsDesktop();
  const model: ReportModel = useMemo(() => buildReport(rep, topics, lead, now, p.started_at), [rep, topics, lead, now, p.started_at]);
  const [open, setOpen] = useState<boolean>(Boolean(defaultOpen));
  const [top, setTop] = useState<boolean>(false);
  useEffect(() => {
    if (defaultOpen) setOpen(true);
  }, [defaultOpen]);
  const m: ProjectMetrics = useMemo(() => metrics(rep, p, topics), [rep, p, topics]);
  const start: number | null = m.startedAt ?? (model.rounds.length ? model.t0 : null);
  const retro: Retro | null = rep ? retroOf(model) : null;
  const totalTok: number = useMemo(
    () => model.rounds.reduce((s: number, r: Round) => s + (r.turn.usage?.total ?? 0), 0),
    [model.rounds],
  );
  const noTopics: boolean = !topics.length;
  const leadLane: Lane | undefined = model.lanes.find((l: Lane) => l.lead);
  const sum: PlanSummary = planSummary(model);
  const overs = new Set<string>(sum.over.map((r: Overrun) => r.lane.key));
  return (
    <section className="bo-tl" id={TIMELINE_ID} aria-label="进展报告与时间轴">
      <div className="rpt-sum bo-tl-head">
        <span className="rpt-sum-t bo-tl-title short">进展报告与时间轴</span>
        <span className="bo-tl-stats">
          {start ? <span>历时 <b>{waited(Math.max(60, now - start))}</b></span> : null}
          <span>{topics.length} 个话题</span>
          {totalTok > 0 ? <span>共 <b>{fmtTok(totalTok)}</b> token</span> : null}
          {retro ? (
            <>
              <span>找你 <b>{retro.asked}</b> 次{retro.byLead ? `（代答 ${retro.byLead}）` : ''}</span>
              {retro.rework ? <span>返工 <b>{retro.rework}</b></span> : null}
              {retro.longest[0] ? <span>最长等你 <b>{waited(retro.longest[0].sec)}</b>（{retro.longest[0].who}）</span> : null}
            </>
          ) : null}
        </span>
        <button
          type="button"
          className="bo-tl-toggle short"
          aria-expanded={open}
          data-testid="brief-retro-toggle"
          onClick={() => setOpen((v: boolean) => !v)}
        >
          {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
          <span>{open ? '收起明细' : '展开时间轴与明细'}</span>
        </button>
      </div>
      {open ? (
        <div className="bo-tl-body" data-testid="brief-retro-body">
          {retro?.longest.length ? (
            <div className="bo-tl-top">
              <button type="button" className="bo-more" onClick={() => setTop(!top)}>
                {top ? '收起最长等待' : '等你最久的几次 ›'}
              </button>
              {top ? (
                <div className="bo-top3">
                  {retro.longest.map((x, i: number) => (
                    <span key={i}>第 {i + 1} 长：{x.who} 等你 {waited(x.sec)}</span>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}
          {!rep ? (
            <p className="bo-muted bo-tl-empty">加载中…</p>
          ) : noTopics ? (
            <p className="bo-muted bo-tl-empty">还没有话题。话题开始做以后，时间轴会画在这里。</p>
          ) : (
            <div className="bo-tl-pane rt-card">
              <div className="rpt-h">
                <b>时间轴</b>
              </div>
              {model.lanes.length ? <Timeline model={model} lead={leadLane} now={now} desktop={desktop} /> : null}
            </div>
          )}
          {rep && model.rounds.length ? (
            <div className="rgrid bo-tl-more">
              <TokenTable model={model} desktop={desktop} overs={overs} />
              {noTopics ? null : <PlanVsActual model={model} sum={sum} desktop={desktop} />}
            </div>
          ) : null}
          {p.status_reason ? <p className="t3 bo-tl-reason">{p.status_reason}</p> : null}
        </div>
      ) : null}
    </section>
  );
};
