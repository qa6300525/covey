/** 扩展设置卡片（如任意会话 /agent）：文本项显式保存/取消，模型项复用标准 ModelPicker，视觉与核心设置完全统一。 */
import React, { useEffect, useMemo, useState } from 'react';
import type { SettingsExtensionRow, SettingsExtensionSection, SettingsRow } from '@shared/api.interface';
import { Receipt, type Ops, type Phase } from '../settingsOps';
import { formatModelOptions } from '../modelName';
import { EXT_LAYOUT, Item } from './parts';
import { ModelPicker } from './ModelPicker';

const MODEL_IDS = new Set(['harness', 'provider', 'model', 'effort']);

/** 文本类扩展项（如触发词）：改了字后出现显式保存与取消按钮，不再靠失焦静默提交 */
const ExtTextItem: React.FC<{ section: string; row: SettingsExtensionRow; ops: Ops }> = ({ section, row, ops }) => {
  const id = `extension:${section}:${row.id}`;
  const phase = ops.st[id]?.phase;
  const busy = phase === 'saving';
  const [draft, setDraft] = useState<string>(row.value);
  useEffect(() => {
    if (phase === undefined || phase === 'done') setDraft(row.value);
  }, [row.value, phase]);
  const dirty = draft.trim() !== row.value;
  const save = (): void => {
    const val = draft.trim();
    if (!val) return;
    if (val === row.value) {
      setDraft(row.value);
      return;
    }
    void ops.run(id, { what: 'extension', section, row: row.id, value: val });
  };
  return (
    <Item label={row.label} desc={row.hint}>
      <div className={dirty ? 'st-selc st-selc-wide' : 'st-selc'}>
        <div className="st-custom">
          <input
            className="st-in-t"
            value={draft}
            maxLength={100}
            disabled={busy}
            aria-label={row.label}
            onChange={(e: React.ChangeEvent<HTMLInputElement>) => setDraft(e.target.value)}
            onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) save();
              if (e.key === 'Escape') setDraft(row.value);
            }}
          />
          {dirty ? (
            <>
              <button type="button" className="btn sm pri" disabled={busy || !draft.trim()} onClick={save}>保存</button>
              <button type="button" className="btn sm txt" disabled={busy} onClick={() => setDraft(row.value)}>取消</button>
            </>
          ) : null}
        </div>
        <Receipt s={ops.st[id]} cell />
      </div>
    </Item>
  );
};

/** 下拉类扩展项（旧后端未发 model_rows 或普通枚举项时使用） */
const ExtSelectItem: React.FC<{ section: string; row: SettingsExtensionRow; ops: Ops }> = ({ section, row, ops }) => {
  const id = `extension:${section}:${row.id}`;
  const busy = ops.st[id]?.phase === 'saving';
  const [want, setWant] = useState<string | null>(null);
  useEffect(() => {
    if (ops.st[id]?.phase !== 'saving') setWant(null);
  }, [row.value, ops.st, id]);
  const val = want ?? row.value;
  const selectOptions = row.id === 'model'
    ? formatModelOptions((row.options ?? []).map((o) => ({ value: o.value, text: o.label })))
    : (row.options ?? []).map((o) => ({ value: o.value, text: o.label }));
  return (
    <Item label={row.label} desc={row.hint}>
      <div className="st-selc">
        <select
          className="st-sel"
          value={val}
          disabled={busy}
          aria-label={row.label}
          onChange={(e: React.ChangeEvent<HTMLSelectElement>) => {
            const next = e.target.value;
            setWant(next);
            void ops.run(id, { what: 'extension', section, row: row.id, value: next });
          }}
        >
          {selectOptions.map((o) => (
            <option key={o.value} value={o.value}>{o.text}</option>
          ))}
        </select>
        <Receipt s={ops.st[id]} cell />
      </div>
    </Item>
  );
};

export const ExtensionCard: React.FC<{ s: SettingsExtensionSection; ops: Ops }> = ({ s, ops }) => {
  const hasModelPicker = Array.isArray(s.model_rows) && s.model_rows.length > 0;
  const shownRows = hasModelPicker ? s.rows.filter((r) => !MODEL_IDS.has(r.id)) : s.rows;
  // 按扩展 key 隔离 ops 状态键，避免多扩展共用 e_harness/e_model 时串态
  const extOps: Ops = useMemo(() => {
    const prefix = `extension:${s.key}:`;
    const scopedSt: Record<string, Phase> = {};
    for (const [k, v] of Object.entries(ops.st)) {
      if (k.startsWith(prefix)) scopedSt[k.slice(prefix.length)] = v;
    }
    return {
      st: scopedSt,
      run: (id: string, payload: Record<string, unknown>) => ops.run(`${prefix}${id}`, payload),
      clear: ops.clear ? (id: string) => ops.clear?.(`${prefix}${id}`) : undefined,
    };
  }, [ops, s.key]);
  const extMk = (row: SettingsRow, option: string): Record<string, unknown> => ({
    what: 'extension',
    section: s.key,
    row: row.kind,
    value: option,
  });
  return (
    <section className="st-sec" data-testid={`settings-ext-${s.key}`}>
      <h3 className="st-h">{s.title}</h3>
      {s.note ? <p className="st-lead">{s.note}</p> : null}
      <div className="st-list st-card">
        {shownRows.map((r) => (
          r.kind === 'select'
            ? <ExtSelectItem key={r.id} section={s.key} row={r} ops={ops} />
            : <ExtTextItem key={r.id} section={s.key} row={r} ops={ops} />
        ))}
        {hasModelPicker && s.model_rows ? (
          <Item label="默认模型" desc="从这个入口新建话题时用的模型">
            <ModelPicker
              title={`${s.title}的模型`}
              rows={s.model_rows}
              layout={EXT_LAYOUT}
              ops={extOps}
              eff={s.model_when}
              next={s.model_next}
              mk={extMk}
            />
          </Item>
        ) : null}
      </div>
    </section>
  );
};
