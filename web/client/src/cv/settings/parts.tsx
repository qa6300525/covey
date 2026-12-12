/** 设置页的零件（从 Settings.tsx 搬出来，T1171）：标签、格子、一行一项的卡片行、下拉、模型行的挑法；各页签共用。 */
import React, { useEffect, useRef, useState } from 'react';
import { Clock } from 'lucide-react';
import type { SettingsRow, SettingsTone } from '@shared/api.interface';
import { pickKind } from '../launch';
import { formatModelRow } from '../modelName';
import { Receipt, type Ops, type Phase } from '../settingsOps';
import { timePlaceholder, validateTimeInput } from '../settingsNav';

export { timePlaceholder, validateTimeInput };

/* ---------- 零件 ---------- */
const TONE: Record<SettingsTone, string> = { green: 'result', orange: 'waiting', red: 'stopped', neutral: 'queued', blue: 'running' };

export const Tag: React.FC<{ tone: SettingsTone; text: string }> = ({ tone, text }) => <span className={`pill tone-${TONE[tone] ?? 'queued'}`}>{text}</span>;

/** 页头：一句概况，右边是这一页自己的主按钮（开启代答、刷新）；两样都没有就不占位 */
export const Top: React.FC<{ summary: string; extra?: React.ReactNode }> = ({ summary, extra }) =>
  summary || extra ? (
    <div className="st-top">
      <div className="st-sum">{summary}</div>
      {extra}
    </div>
  ) : null;

const Choice: React.FC<{ row: SettingsRow; busy: boolean; onPick: (v: string) => void; compact?: boolean }> = ({ row, busy, onPick, compact }) => {
  // 配置页的格子（compact）：一个选项是只读文字，其余一律下拉；别处照旧：多于 5 个下拉
  const kind: 'one' | 'sel' | 'seg' = compact ? pickKind(row.options) : row.options.length > 5 ? 'sel' : 'seg';
  if (kind === 'one') {
    return <span className="st-one" title={row.text}>{row.options[0]?.text ?? row.text}</span>;
  }
  if (kind === 'sel') {
    return (
      <select className="st-sel" title={row.text} value={row.current} disabled={busy} aria-label={row.label} onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onPick(e.target.value)}>
        {row.options.some((o) => o.value === row.current) ? null : <option value={row.current}>{row.text}</option>}
        {row.options.map((o) => <option key={o.value} value={o.value} title={o.text}>{o.text}</option>)}
      </select>
    );
  }
  return (
    <div className="st-opts" role="radiogroup" aria-label={row.label}>
      {row.options.map((o) => (
        <button key={o.value} title={o.text} type="button" role="radio" aria-checked={o.value === row.current} className={`st-opt${o.value === row.current ? ' on' : ''}`} disabled={busy} onClick={() => o.value !== row.current && onPick(o.value)}>
          {o.text}
        </button>
      ))}
    </div>
  );
};

/** 字长的项：手机上占整行 */
const WIDE: Set<string> = new Set(['t_model', 'model', 'r_model', 'l_model', 'a_model', 'b_model', 'p_model', 'e_model', 't_space', 'space', 'subagent', 'assist']);

const RowView: React.FC<{ row: SettingsRow; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; cell?: boolean; stale?: boolean; onPicked?: (row: SettingsRow, option: string) => void }> = ({ row, ops, mk, cell, stale, onPicked }) => {
  const s: Phase | undefined = ops.st[row.key];
  const busy: boolean = s?.phase === 'saving';
  // 乐观更新（T970）：点了马上照选的画，不转圈、不变灰、不锁（格子里的下拉）；这一格最后一次改动有了结果（新快照已取回）再以快照为准，
  // 没成功就回到快照的值并浮一条原因。联动的后几格要等 Covey 算，显示“更新中…”（linked）
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
  }, [row.current, s?.phase]);
  const displayRow: SettingsRow = role(row.key) === 'model' ? formatModelRow(row) : row;
  const shown: SettingsRow =
    want !== null
      ? { ...displayRow, current: want, text: displayRow.options.find((o) => o.value === want)?.text ?? displayRow.text }
      : displayRow;
  return (
    <div className={cell ? `st-cell${WIDE.has(row.key) ? ' wd' : ''}${row.key === 'subagent' ? ' x2' : ''}${busy ? ' saving' : ''}${stale ? ' upd' : ''}` : 'st-r'}>
      <div className="st-l" title={row.when ? `生效：${row.when}` : undefined}>{row.label}</div>
      <div className="st-c">
        {stale ? (
          <span className="st-one st-wait" aria-live="polite">更新中…</span>
        ) : row.editable ? (
          <Choice
            compact={cell}
            row={shown}
            busy={busy && !cell}
            onPick={(v: string) => {
              setWant(v);
              onPicked?.(row, v);
              void ops.run(row.key, mk ? mk(row, v) : { what: 'row', kind: row.kind, option: v });
            }}
          />
        ) : (
          <div className="st-ro"><span className="st-val" title={`${displayRow.text}（网页上只读）`}>{displayRow.text}</span></div>
        )}
        <Receipt s={s} cell={cell} />
      </div>
    </div>
  );
};

export const Rows: React.FC<{ rows: SettingsRow[]; ops: Ops; head?: React.ReactNode; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ rows, ops, head, mk }) => (
  <div className="st-list">
    {head}
    {rows.map((r: SettingsRow) => <RowView key={r.key} row={r} ops={ops} mk={mk} />)}
  </div>
);

/** 联动：Harness → 供应商 → 模型 → 思考预算。同一组里前面的项正在保存，后面的项在新快照到来前显示“更新中…”；辅助模型的 Harness 行 key 是 assist */
const LINK = /^(?:t_|r_|l_|a_|b_|p_|e_)?(harness|provider|model|effort)$/;

const LINK_ORDER: string[] = ['harness', 'provider', 'model', 'effort'];

export const role = (key: string): string => (key === 'assist' ? 'harness' : LINK.exec(key)?.[1] ?? '');

const linked = (g: SettingsRow[], i: number, ops: Ops): boolean => {
  const me: number = LINK_ORDER.indexOf(role(g[i].key));
  if (me < 1) return false;
  return g.some((r: SettingsRow) => {
    const at: number = LINK_ORDER.indexOf(role(r.key));
    return at >= 0 && at < me && ops.st[r.key]?.phase === 'saving';
  });
};

/** 配置页的紧凑排版：按 key 分行（每行一组格子），数据里没有的 key 跳过；不认识的 key 放到最后一行。start（直接开工）在下线，有就照旧一行显示 */
export const Grid: React.FC<{ rows: SettingsRow[]; layout: string[][]; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown>; bare?: boolean; ahead?: boolean; onPicked?: (row: SettingsRow, option: string) => void }> = ({ rows, layout, ops, mk, bare, ahead, onPicked }) => {
  const by: Record<string, SettingsRow> = {};
  rows.forEach((r: SettingsRow) => { by[r.key] = r; });
  const known: Set<string> = new Set(layout.flat());
  const groups: SettingsRow[][] = layout.map((g: string[]) => g.filter((k: string) => by[k]).map((k: string) => by[k])).filter((g: SettingsRow[]) => g.length);
  const rest: SettingsRow[] = rows.filter((r: SettingsRow) => !known.has(r.key));
  if (rest.length) groups.push(rest);
  if (!groups.length) return null;
  const body = groups.map((g: SettingsRow[]) => (
    <div key={g[0].key} className={`st-gr cfg n${Math.min(g.length, 4)}`}>
      {g.map((r: SettingsRow, i: number) => <RowView key={r.key} row={r} ops={ops} mk={mk} cell stale={!ahead && linked(g, i, ops)} onPicked={onPicked} />)}
    </div>
  ));
  return bare ? <>{body}</> : <div className="st-list">{body}</div>;
};

export const TOPIC_LAYOUT: string[][] = [['t_harness', 't_provider', 't_model', 't_effort'], ['t_space', 't_run_mode']];

/** 管家和负责人（T982 起同一套配置）：一组格子，压缩阈值接在思考预算后面（4 列放不下就换到下一行，不另起一组） */
export const MAIN_LAYOUT: string[][] = [['harness', 'provider', 'model', 'effort', 'compact', 'space'], ['mode']];

/** 管家和负责人的可选备用调度模型：默认关闭，撞限流或额度耗尽时自动切到这里 */
export const BACKUP_LAYOUT: string[][] = [['b_harness', 'b_provider', 'b_model', 'b_effort']];

// compat(v36 负责人自己的配置段，L5)：T982 之前的 Covey 推 lead 时照旧画；retire when 在用的 Covey 都是 T982 之后的版本（版本握手），再预告一个版本后删
/** v36 专项负责人自己的一段：T982 起新版不推，只给旧版 Covey 推来的用 */
export const LEAD_LAYOUT: string[][] = [['l_harness', 'l_provider', 'l_model', 'l_effort']];

/** 代答话题的模型（T970）：和配置页同一套格子，Harness → 供应商 → 模型 → 思考预算联动 */
export const PROXY_LAYOUT: string[][] = [['p_harness', 'p_provider', 'p_model', 'p_effort']];

/** 辅助模型（T884）：分流、整理专项、记忆自己长这些后台活都用这一个；T924 起和上面几段一样，选了 Harness 再选供应商、模型、思考预算；管家关着也能改 */
export const ASSIST_LAYOUT: string[][] = [['assist', 'a_provider', 'a_model', 'a_effort']];

/** 扩展模型配置（如任意会话 /agent）：同模型选择器联动格子 */
export const EXT_LAYOUT: string[][] = [['e_harness', 'e_provider', 'e_model', 'e_effort']];

/** 生效时机（T970）：一组设置下面一行灰字，前面一个小钟；Covey 推了 when 才有（settingsSearch.whenLine 拼这一句） */
export const Eff: React.FC<{ text: string }> = ({ text }) => (text ? <p className="st-eff"><Clock aria-hidden="true" />{text}</p> : null);

/* ---------- A 版（T970，用户在三版样张里选的：像 Linear、ChatGPT、Open WebUI）：段名在卡片外，卡片里一行一项，
 * 名字、说明、生效时机在左，控件在右；“谁用哪个模型”一行一颗按钮，点开弹层里是原来的联动格子 ---------- */

/** 卡片里的一行（T1001，借 Magpie）：名字在左、控件在右；说明不挂在行上，放进名字的悬停提示（hint）；生效时机只在保存后的回执
 * 和弹层底部说一次。desc 只给名字看不出管什么的那几行写一短句（辅助模型：分流、整理专项、记忆自己长），状态行写当前状况。
 * top：右边控件不止一行（扩展的一节）时，名字和第一行对齐，不竖着居中在整块中间 */
export const Item: React.FC<{ label: string; hint?: string; desc?: React.ReactNode; tone?: string; extra?: React.ReactNode; top?: boolean; children?: React.ReactNode }> = ({ label, hint, desc, tone, extra, top, children }) => (
  <div className={top ? 'st-item top' : 'st-item'}>
    <div className="st-item-t">
      <div className="st-item-l" title={hint || undefined}>{label}</div>
      {desc ? <div className={`st-item-d${tone ? ` ${tone}` : ''}`}>{desc}</div> : null}
      {extra}
    </div>
    {children ? <div className="st-item-c">{children}</div> : null}
  </div>
);

/** 一行一个下拉：点了马上照选的画（乐观更新），有了结果以快照为准，没成功回到快照的值并浮一条原因 */
export const SelectControl: React.FC<{ row: SettingsRow; ops: Ops; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ row, ops, mk }) => {
  const s: Phase | undefined = ops.st[row.key];
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
  }, [row.current, s?.phase]);
  const displayRow: SettingsRow = role(row.key) === 'model' ? formatModelRow(row) : row;
  const shown: SettingsRow = want !== null ? { ...displayRow, current: want, text: displayRow.options.find((o) => o.value === want)?.text ?? displayRow.text } : displayRow;
  return (
    <div className="st-selc">
      {row.editable ? (
        <Choice compact row={shown} busy={false} onPick={(v: string) => { setWant(v); void ops.run(row.key, mk ? mk(row, v) : { what: 'row', kind: row.kind, option: v }); }} />
      ) : <span className="st-one" title={`${displayRow.text}（网页上只读）`}>{displayRow.text}</span>}
      <Receipt s={s} cell />
    </div>
  );
};

/** 行上显示的名字比 Covey 推的短的几项：子 Agent 只在用 Claude Code 时才有（T1001），不用再写 Claude Code */
const SHORT_LABEL: Record<string, string> = { subagent: '子 Agent' };

/** 一行设置（子 Agent、长回答等单独一项）：简短说明常驻在标题下（不靠悬停） */
export const LineView: React.FC<{ row: SettingsRow; ops: Ops; hint?: string; desc?: React.ReactNode; mk?: (row: SettingsRow, option: string) => Record<string, unknown> }> = ({ row, ops, hint, desc, mk }) => (
  <Item
    label={SHORT_LABEL[row.key] ?? row.label}
    hint={[hint, row.when ? `生效：${row.when}` : ''].filter(Boolean).join('；')}
    desc={desc ?? (hint && hint.length <= 28 ? hint : undefined)}
  >
    <SelectControl row={row} ops={ops} mk={mk} />
  </Item>
);

const CUSTOM_SENTINEL = '__custom__';

/** 预设下拉 + 内联自定义输入的时间类设置行（早晚汇总、夜间免打扰、定时自动升级） */
export const TimeRow: React.FC<{ row: SettingsRow; ops: Ops; hint?: string; desc?: React.ReactNode; placeholder?: string }> = ({ row, ops, hint, desc, placeholder }) => {
  const s: Phase | undefined = ops.st[row.key];
  const busy: boolean = s?.phase === 'saving';
  const [editing, setEditing] = useState<boolean>(false);
  const [draft, setDraft] = useState<string>('');
  const [bad, setBad] = useState<string>('');
  const [want, setWant] = useState<string | null>(null);
  const prevPhaseRef = useRef<Phase['phase'] | undefined>(s?.phase);
  useEffect(() => {
    if (s?.phase !== 'saving') setWant(null);
    if (prevPhaseRef.current === 'saving' && s?.phase === 'done') {
      setEditing(false);
      setBad('');
    }
    prevPhaseRef.current = s?.phase;
  }, [row.current, s?.phase]);
  const cancelCustom = (): void => {
    setEditing(false);
    setBad('');
    ops.clear?.(row.key);
  };
  const saveCustom = (): void => {
    const val = draft.trim();
    const err = validateTimeInput(row.key, val);
    if (err) {
      setBad(err);
      return;
    }
    setBad('');
    if (val === row.current) {
      setEditing(false);
      return;
    }
    setWant(val);
    void ops.run(row.key, { what: 'row', kind: row.kind, option: val });
  };
  const currentVal = want !== null ? want : row.current;
  const shownText = row.options.find((o) => o.value === currentVal)?.text ?? (currentVal || row.text);
  const fullHint = [hint, row.when ? `生效：${row.when}` : ''].filter(Boolean).join('；');
  return (
    <Item label={row.label} hint={fullHint || undefined} desc={desc}>
      <div className={editing ? 'st-selc st-selc-wide' : 'st-selc'}>
        {!row.editable ? (
          <span className="st-one" title={row.text}>{row.text}</span>
        ) : editing ? (
          <div className="st-custom-wrap">
            <div className="st-custom">
              <input
                className="st-in-t"
                value={draft}
                maxLength={80}
                disabled={busy}
                autoFocus
                placeholder={placeholder ?? timePlaceholder(row.key)}
                aria-label={`自定义${row.label}`}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => { setDraft(e.target.value); if (bad) setBad(''); }}
                onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing) saveCustom();
                  if (e.key === 'Escape') cancelCustom();
                }}
              />
              <button type="button" className="btn sm pri" disabled={busy} onClick={saveCustom}>保存</button>
              <button type="button" className="btn sm txt" disabled={busy} onClick={cancelCustom}>取消</button>
            </div>
            {bad ? <div className="st-bad" role="alert">{bad}</div> : null}
          </div>
        ) : (
          <select
            className="st-sel"
            title={shownText}
            value={currentVal}
            disabled={busy}
            aria-label={row.label}
            onChange={(e: React.ChangeEvent<HTMLSelectElement>) => {
              const v = e.target.value;
              if (v === CUSTOM_SENTINEL) {
                setDraft(row.current === 'off' ? '' : row.current);
                setBad('');
                setEditing(true);
                return;
              }
              setWant(v);
              void ops.run(row.key, { what: 'row', kind: row.kind, option: v });
            }}
          >
            {row.options.some((o) => o.value === currentVal) ? null : <option value={currentVal}>{shownText}</option>}
            {row.options.map((o) => <option key={o.value} value={o.value} title={o.text}>{o.text}</option>)}
            <option value={CUSTOM_SENTINEL}>自定义…</option>
          </select>
        )}
        <Receipt s={s} cell />
      </div>
    </Item>
  );
};

/** 模型那几行（Harness、供应商、模型、思考预算）和别的行分开 */
export const isModelRow = (r: SettingsRow): boolean => role(r.key) !== '';

/** next（T1001）里每个 Harness 的行只留弹层里画的那几行：新话题只要模型那几行，管家和负责人连压缩阈值 */
const pickRows = (next: Record<string, SettingsRow[]> | undefined, keep: (r: SettingsRow) => boolean): Record<string, SettingsRow[]> | undefined =>
  next ? Object.fromEntries(Object.entries(next).map(([k, rows]: [string, SettingsRow[]]) => [k, rows.filter(keep)])) : undefined;

export const modelRowsOf = (next: Record<string, SettingsRow[]> | undefined): Record<string, SettingsRow[]> | undefined => pickRows(next, isModelRow);

export const inPickerOf = (next: Record<string, SettingsRow[]> | undefined): Record<string, SettingsRow[]> | undefined =>
  pickRows(next, (r: SettingsRow) => isModelRow(r) || r.key === 'compact');
