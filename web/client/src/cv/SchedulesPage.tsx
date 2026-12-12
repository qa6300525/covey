import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronRight } from 'lucide-react';
import type { ScheduleItem, ScheduleLimits, ScheduleRule, ScheduleRun, SchedulesData } from '@shared/api.interface';
import { newOpId, useSchedules, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { Head } from './Shell';
import { useOutboxOp, type OpResult, type OutboxOp } from './sendOp';
import { Pill, useTick, Counter } from './ui';
import { canDo } from './webOps';
import {
  CHECK_HINT,
  CHECK_MINUTE_CHOICES,
  PROMPT_HINT,
  WHEN_WORDS,
  everyWords,
  canAdd,
  dataOf,
  draftOf,
  draftProblem,
  draftRule,
  itemLine,
  previewLine,
  removeAsk,
  runHref,
  runWords,
  savePayload,
  sortItems,
  type Draft,
} from './schedules';
import './memorycenter.css';
import './settings.css';
import './schedules.css';

/* 周期任务（数据约定 v48）：到点 Covey 自己发起一轮交给管家，由管家判断自己答、开新话题、交给已有话题还是专项负责人，
 * 所以表单不问交给谁。一条一行：标题、规则和下一次、开关；点「编辑」就地换成表单，「新建」的表单在列表上面。
 * 能不能建由 Covey 定，页面只照它的回执说。v63 多一种“条件满足时”：每隔几分钟跑一条检查命令，从不满足变成满足时发起。 */

const DAYS = [1, 2, 3, 4, 5, 6, 7];
const DAY_WORD = '一二三四五六日';
const chars = (s: string): number => Array.from(s.trim()).length;


/** 一个操作的那句话（发送中、等 Covey、回执原文、没办成：原因） */
const OpLine: React.FC<{ op: OutboxOp }> = ({ op }) => {
  if (!op.line) return null;
  const bad: boolean = op.phase === 'failed' || op.phase === 'unsent';
  return <div className={`st-rc${bad ? ' bad' : ''}`} role={bad ? 'alert' : 'status'}>{op.line}</div>;
};

/** 新建或改一条的表单；⌘/Ctrl+Enter 存，Esc 取消。存好了交给 onDone（回执原文），没办成留在表单里写原因 */
const Editor: React.FC<{ data: SchedulesData; item: ScheduleItem | null; now: number; onDone: (said: string) => void; onCancel: () => void }> = ({ data, item, now, onDone, onCancel }) => {
  const [d, setD] = useState<Draft>(() => draftOf(item));
  const [tried, setTried] = useState<boolean>(false);
  const op: OutboxOp = useOutboxOp();
  const lim: ScheduleLimits = data.limits;
  const set = (patch: Partial<Draft>): void => setD((prev: Draft) => ({ ...prev, ...patch }));
  const rule: ScheduleRule | string = draftRule(d, lim.hours_max);
  const preview = previewLine(rule, now);
  const problem: string = draftProblem(d, lim);
  const save = async (): Promise<void> => {
    setTried(true);
    if (problem || op.busy) return;
    const r: OpResult = await op.run({ op_id: newOpId(), kind: 'schedule_save', payload: savePayload(d, item?.id) });
    if (r.phase === 'done') onDone(r.message);
  };
  const keys = (e: React.KeyboardEvent): void => {
    if (e.key === 'Escape') onCancel();
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void save();
  };
  const toggleDay = (n: number): void => set({ days: d.days.includes(n) ? d.days.filter((x: number) => x !== n) : [...d.days, n].sort((a: number, b: number) => a - b) });
  return (
    <div className="mc-ed sc-ed" onKeyDown={keys} data-testid="schedule-editor">
      <div className="sc-row">
        <span className="sc-lab">标题</span>
        <label className="mc-field sc-grow">
          <input value={d.title} autoFocus={!item} maxLength={lim.title + 20} disabled={op.busy} placeholder="简短标题，如：晨会前检查 CI" aria-label="标题" onChange={(e: React.ChangeEvent<HTMLInputElement>) => set({ title: e.target.value })} />
          <Counter n={chars(d.title)} max={lim.title} />
        </label>
      </div>
      <div className="sc-row">
        <span className="sc-lab">执行时间</span>
        <div className="sc-when">
          <select className="mc-sel" value={d.every} disabled={op.busy} aria-label="多久一次" onChange={(e: React.ChangeEvent<HTMLSelectElement>) => set({ every: e.target.value as Draft['every'] })}>
            {everyWords(lim, item?.rule?.every).map((w) => <option key={w.value} value={w.value}>{w.label}</option>)}
          </select>
          {d.every === 'check' ? (
            <>
              <span className="sc-word">每</span>
              <select className="mc-sel" value={d.minutes} disabled={op.busy} aria-label="每隔几分钟查一次" onChange={(e: React.ChangeEvent<HTMLSelectElement>) => set({ minutes: Number(e.target.value) })}>
                {[...new Set([...CHECK_MINUTE_CHOICES, d.minutes])].sort((a: number, b: number) => a - b).map((n: number) => <option key={n} value={n}>{n}</option>)}
              </select>
              <span className="sc-word">分钟查一次</span>
            </>
          ) : (
            <input className="sc-time" type="time" step={60} value={d.at} disabled={op.busy} aria-label="几点" onChange={(e: React.ChangeEvent<HTMLInputElement>) => set({ at: e.target.value })} />
          )}
          {d.every === 'hours' ? (
            <>
              <span className="sc-word">起每</span>
              <select className="mc-sel" value={d.hours} disabled={op.busy} aria-label="每隔几小时" onChange={(e: React.ChangeEvent<HTMLSelectElement>) => set({ hours: Number(e.target.value) })}>
                {Array.from({ length: lim.hours_max }, (_: unknown, i: number) => i + 1).map((n: number) => <option key={n} value={n}>{n}</option>)}
              </select>
              <span className="sc-word">小时，到当天 24:00</span>
            </>
          ) : null}
        </div>
      </div>
      {d.every === 'week' ? (
        <div className="sc-row">
          <span className="sc-lab" />
          <div className="st-opts sc-days" role="group" aria-label="星期几">
            {DAYS.map((n: number) => (
              <button key={n} type="button" className={`st-opt${d.days.includes(n) ? ' on' : ''}`} aria-pressed={d.days.includes(n)} disabled={op.busy} onClick={() => toggleDay(n)}>
                周{DAY_WORD[n - 1]}
              </button>
            ))}
          </div>
        </div>
      ) : null}
      {d.every === 'check' ? (
        <div className="sc-row top">
          <span className="sc-lab">检查命令</span>
          <div className="sc-grow">
            <label className="mc-field">
              <input value={d.run} disabled={op.busy} placeholder="例如：gh pr checks 123" aria-label="检查命令" spellCheck={false} onChange={(e: React.ChangeEvent<HTMLInputElement>) => set({ run: e.target.value })} />
            </label>
            <div className="sc-when">
              <select className="mc-sel" value={d.when} disabled={op.busy} aria-label="怎么算满足" onChange={(e: React.ChangeEvent<HTMLSelectElement>) => set({ when: e.target.value as Draft['when'] })}>
                {WHEN_WORDS.map((w) => <option key={w.value} value={w.value}>{w.label}</option>)}
              </select>
            </div>
            <p className="sc-hint">{CHECK_HINT}</p>
          </div>
        </div>
      ) : null}
      <div className="sc-row">
        <span className="sc-lab" />
        <span className={`sc-pv${preview.bad ? ' bad' : ''}`} role="status" data-testid="schedule-preview">
          {preview.text}
          {preview.bad || d.every === 'check' ? null : <span className="sc-tz">按北京时间</span>}
        </span>
      </div>
      <div className="sc-row top">
        <span className="sc-lab">要做的事</span>
        <div className="sc-grow">
          <label className="mc-field area">
            <textarea value={d.prompt} rows={5} disabled={op.busy} placeholder="例如：检查昨晚 main 分支 CI，定位失败提交；能修的直接开话题修复，修不了的整理清单给我" aria-label="要做的事" onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => set({ prompt: e.target.value })} />
            <Counter n={chars(d.prompt)} max={lim.prompt} />
          </label>
          <p className="sc-hint">{PROMPT_HINT}</p>
        </div>
      </div>
      <div className="mc-ed-foot">
        <span className="mc-why">{tried || d.title || d.prompt ? problem : ''}</span>
        <button type="button" className="mc-btn" onClick={onCancel} disabled={op.busy}>取消</button>
        <button type="button" className="mc-btn pri" onClick={() => void save()} disabled={op.busy || (tried && !!problem)} data-testid="schedule-save">
          {op.busy ? '保存中…' : item ? '保存' : '创建'}
        </button>
      </div>
      <OpLine op={op} />
    </div>
  );
};

/** 开关：开着到点照常发起，关了不再发起（记录和最近几次都留着） */
const Switch: React.FC<{ on: boolean; busy: boolean; onFlip: () => void }> = ({ on, busy, onFlip }) => (
  <button
    type="button"
    role="switch"
    aria-checked={on}
    aria-label={on ? '已启用，点击停用' : '已停用，点击启用'}
    title={on ? '点击停用' : '点击启用'}
    className={`sc-sw${on ? ' on' : ''}`}
    disabled={busy}
    onClick={onFlip}
  >
    <i />
  </button>
);

const RunRow: React.FC<{ r: ScheduleRun; now: number; butlerKey: string | null }> = ({ r, now, butlerKey }) => {
  const w = runWords(r, now);
  const href: string | null = runHref(r, butlerKey);
  return (
    <li>
      <span className="w">{w.when}</span>
      <span className={`s ${w.tone}`}>{w.text}</span>
      {href ? <Link to={href} className="mc-link">{href === '/butler' ? '去大厅' : '打开话题'}</Link> : null}
    </li>
  );
};

const Item: React.FC<{ item: ScheduleItem; now: number; butlerKey: string | null; onEdit: () => void }> = ({ item, now, butlerKey, onEdit }) => {
  const op: OutboxOp = useOutboxOp(`schedule:${item.id}`);
  const [open, setOpen] = useState<boolean>(false);
  const [asking, setAsking] = useState<boolean>(false);
  const flip = (): void => void op.run({ op_id: newOpId(), kind: 'schedule_save', payload: { id: item.id, enabled: !item.enabled } });
  const remove = (): void => {
    setAsking(false);
    void op.run({ op_id: newOpId(), kind: 'schedule_remove', payload: { id: item.id } });
  };
  const prompt: string = item.prompt.replace(/\s+/gu, ' ').trim();
  return (
    <div className={`sc-item${item.enabled ? '' : ' off'}`} data-testid="schedule-item">
      <div className="sc-head">
        <div className="sc-main">
          <div className="sc-l1">
            <b className="sc-t" title={item.title}>{item.title}</b>
            {item.running ? <span title="上一轮仍在运行，下次到点如未完成将跳过"><Pill tone="running" text="在做" /></span> : null}
          </div>
          <div className="sc-l2">
            <span>{itemLine(item, now)}</span>
          </div>
          {item.check ? <div className="sc-l3 sc-cmd" title={item.check.run_text}><code>{item.check.run_text}</code></div> : null}
          {prompt ? <div className="sc-l3" title={item.prompt}>{prompt}</div> : null}
        </div>
        <Switch on={item.enabled} busy={op.busy} onFlip={flip} />
      </div>
      <div className="sc-acts">
        <button type="button" className="mc-link" disabled={op.busy} onClick={onEdit}>编辑</button>
        {item.runs.length ? (
          <button type="button" className="mc-link" aria-expanded={open} onClick={() => setOpen(!open)}>
            <ChevronRight className={open ? 'rot' : undefined} aria-hidden="true" />最近 {Math.min(item.runs.length, 10)} 次
          </button>
        ) : <span className="sc-none">尚未运行</span>}
        <span className="sc-gap" />
        <button type="button" className="mc-link sc-del" disabled={op.busy} onClick={() => setAsking(true)}>删除</button>
      </div>
      {asking ? (
        <div className="sc-ask" role="alertdialog" aria-label="确认删除">
          <span>{removeAsk(item)}</span>
          <button type="button" className="mc-btn" onClick={() => setAsking(false)}>取消</button>
          <button type="button" className="mc-btn sc-danger" onClick={remove}>删除</button>
        </div>
      ) : null}
      <OpLine op={op} />
      {open ? (
        <ul className="sc-runs">
          {item.runs.slice(0, 10).map((r: ScheduleRun, i: number) => <RunRow key={`${r.at}:${i}`} r={r} now={now} butlerKey={butlerKey} />)}
        </ul>
      ) : null}
    </div>
  );
};

const Body: React.FC<{ data: SchedulesData; now: number; butlerKey: string | null; editing: string | null; setEditing: (v: string | null) => void }> = ({ data, now, butlerKey, editing, setEditing }) => {
  const [said, setSaid] = useState<string>('');
  const done = (text: string): void => {
    setSaid(text);
    setEditing(null);
  };
  const items: ScheduleItem[] = sortItems(data.items);
  return (
    <>
      {said ? <div className="st-rc sc-said" role="status">{said}</div> : null}
      {editing === 'new' ? <Editor data={data} item={null} now={now} onDone={done} onCancel={() => setEditing(null)} /> : null}
      {items.length ? (
        <div className="sc-list">
          {items.map((x: ScheduleItem) => (editing === x.id ? (
            <Editor key={x.id} data={data} item={x} now={now} onDone={done} onCancel={() => setEditing(null)} />
          ) : (
            <Item key={x.id} item={x} now={now} butlerKey={butlerKey} onEdit={() => { setSaid(''); setEditing(x.id); }} />
          )))}
        </div>
      ) : editing === 'new' ? null : (
        // 空状态照 docs/ui.md 第 7 节：说真的，说下一步做什么
        <div className="nb-empty">
          <b>还没有周期任务</b>
          <span>点「新建」加一条，比如“工作日 09:00 汇总昨天的待办”。</span>
          <span>也可以在飞书里直接跟管家说，到点我会起一轮、把结果发给你。</span>
        </div>
      )}
      {items.length >= data.limits.count ? <p className="st-note">已达上限（{data.limits.count} 条），请先删除不需要的任务。</p> : null}
    </>
  );
};

const SchedulesPage: React.FC = () => {
  const settings = useSettings();
  const ops: readonly string[] | undefined = settings.data?.data?.ops;
  const allowed: boolean = canDo(ops, 'schedule_save');
  const q = useSchedules(allowed);
  const now: number = useTick(30000);
  const snap = useSnapshot().data;
  const butlerKey: string | null = snap?.butler_key ?? null;
  const [editing, setEditing] = useState<string | null>(null);
  // 一条都没有时 Covey 不推 schedules：取到的是 null，照空列表画；没取到（出错）才说
  const d: SchedulesData | undefined = q.data || !q.isError ? dataOf(q.data) : undefined;
  const addable: boolean = !!d?.on && canAdd(d) && editing !== 'new';
  const right = addable ? (
    <button type="button" className="btn pri sm" onClick={() => setEditing('new')} data-testid="schedule-new">新建</button>
  ) : undefined;
  let body: React.ReactNode;
  if (settings.isLoading || (allowed && q.isLoading)) body = <p className="st-faint">读取中…</p>;
  else if (!allowed) body = <div className="st-empty"><p>周期任务的数据还没同步过来：Covey 刚启动时稍等几秒再刷新；一直没有，说明这台 Covey 的版本还没有周期任务，在设置「更新」里升级。</p></div>;
  else if (!d) body = <p className="st-faint">加载周期任务失败，30 秒后自动重试</p>;
  else if (!d.on) body = <div className="st-empty"><p>当前服务未开启周期任务</p></div>;
  else body = <Body data={d} now={now} butlerKey={butlerKey} editing={editing} setEditing={setEditing} />;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title="周期任务" sub="到点自动触发，由管家按需回复或分派" right={right} back="/settings" />
      <div className="st-wrap">
        <div className="st-in sc">{body}</div>
      </div>
    </div>
  );
};
export default SchedulesPage;
