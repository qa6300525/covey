/** 设置页的搜索框和搜索结果：修复点击跳转链接后未清空搜索词的卡死 Bug，补齐 compact 与 next 透传，手机端不显示键盘快捷键徽章。 */
import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Search, X } from 'lucide-react';
import type { SettingsConfigPage, SettingsProxyPage, SettingsRow } from '@shared/api.interface';
import { Confirm, Receipt, type Ops } from '../settingsOps';
import { AUTONOMY_ROW_KEYS } from '../autonomy';
import { sameWhen, whenLine, type SearchGroup, type SearchItem } from '../settingsSearch';
import {
  TOPIC_LAYOUT, MAIN_LAYOUT, BACKUP_LAYOUT, LEAD_LAYOUT, PROXY_LAYOUT, ASSIST_LAYOUT,
  Eff, Item, LineView, TimeRow, isModelRow, modelRowsOf, inPickerOf,
} from './parts';
import { ModelPicker } from './ModelPicker';
import { ContactRow, proxyMk, ProxyToggle } from './ProxyTab';
import { ExtensionCard } from './ExtensionCard';
import { GroupRow } from './LegacyTabs';

const LOOK_LAYOUT: Partial<Record<SearchGroup['look'], string[][]>> = {
  topic: TOPIC_LAYOUT, main: MAIN_LAYOUT, backup: BACKUP_LAYOUT, lead: LEAD_LAYOUT, assist: ASSIST_LAYOUT, proxy: PROXY_LAYOUT,
};

const rowsOf = (items: SearchItem[]): SettingsRow[] => items.flatMap((it: SearchItem) => (it.kind === 'row' ? [it.row] : []));

export interface SearchNextContext {
  configNext?: SettingsConfigPage['next'];
  proxyNext?: SettingsProxyPage['next'];
}

const nextForLook = (look: SearchGroup['look'], ctx?: SearchNextContext): Record<string, SettingsRow[]> | undefined => {
  if (!ctx) return undefined;
  if (look === 'topic') return modelRowsOf(ctx.configNext?.topic);
  if (look === 'main') return inPickerOf(ctx.configNext?.main);
  if (look === 'backup') return ctx.configNext?.backup;
  if (look === 'assist') return ctx.configNext?.assist;
  if (look === 'proxy') return ctx.proxyNext;
  return undefined;
};

const ProxySwitchSearchCard: React.FC<{ on: boolean; ops: Ops }> = ({ on, ops }) => {
  const [askDisable, setAskDisable] = useState<boolean>(false);
  const s = ops.st['proxy:toggle'];
  return (
    <div className="st-list st-card">
      <Item label="代答开关" desc={on ? '开着' : '关着'}>
        <ProxyToggle enabled={on} ops={ops} onAskDisable={() => setAskDisable(true)} />
      </Item>
      {askDisable && on ? (
        <div className="st-confirm-row">
          <Confirm
            text="关掉后新消息不再代答，白名单保留"
            ok="关闭代答"
            busy={s?.phase === 'saving'}
            onOk={() => {
              setAskDisable(false);
              void ops.run('proxy:toggle', { what: 'proxy', op: 'disable' });
            }}
            onNo={() => setAskDisable(false)}
          />
        </div>
      ) : null}
      <Receipt s={s} />
    </div>
  );
};

const FoundGroup: React.FC<{
  g: SearchGroup;
  ops: Ops;
  moreNote: string;
  nextCtx?: SearchNextContext;
  onNavigate?: () => void;
}> = ({ g, ops, moreNote, nextCtx, onNavigate }) => {
  const rows: SettingsRow[] = rowsOf(g.items);
  const layout: string[][] | undefined = LOOK_LAYOUT[g.look];
  let body: React.ReactNode = null;
  if (layout) {
    const inPicker = (r: SettingsRow): boolean => (g.look === 'main' ? isModelRow(r) || r.key === 'compact' : isModelRow(r));
    const model: SettingsRow[] = rows.filter(inPicker);
    const eff: string = whenLine(model);
    body = (
      <div className="st-list st-card">
        {model.length ? (
          <Item label={g.title}>
            <ModelPicker
              title={`${g.title}的模型`}
              rows={model}
              layout={layout}
              ops={ops}
              eff={eff}
              next={nextForLook(g.look, nextCtx)}
              mk={g.look === 'proxy' ? proxyMk : undefined}
            />
          </Item>
        ) : null}
        {rows.filter((r: SettingsRow) => !inPicker(r)).map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} />)}
      </div>
    );
  } else if (g.look === 'ext') {
    const exts = g.items.flatMap((it: SearchItem) => (it.kind === 'ext' ? [it.section] : []));
    return (
      <>
        {exts.map((sec) => <ExtensionCard key={sec.key} s={sec} ops={ops} />)}
      </>
    );
  } else if (g.look === 'line') {
    const rowHint: string = g.id === 'config:more' ? moreNote : g.note;
    const mk = g.tab === 'proxy' ? proxyMk : undefined;
    body = <div className="st-list st-card">{rows.map((r: SettingsRow) => <LineView key={r.key} row={r} ops={ops} hint={rowHint} mk={mk} />)}</div>;
  } else if (g.look === 'time') {
    body = (
      <div className="st-list st-card">
        {rows.map((r: SettingsRow) => (
          AUTONOMY_ROW_KEYS.has(r.key)
            ? <LineView key={r.key} row={r} ops={ops} hint={g.note} />
            : <TimeRow key={r.key} row={r} ops={ops} hint={g.note} />
        ))}
      </div>
    );
  } else if (g.look === 'groups') {
    const groups = g.items.flatMap((it: SearchItem) => (it.kind === 'group' ? [it.group] : []));
    body = (
      <>
        <div className="st-list st-card">{groups.map((x) => <GroupRow key={x.key} g={x} ops={ops} />)}</div>
        <Eff text={sameWhen(groups)} />
      </>
    );
  } else if (g.look === 'contacts') {
    body = <div className="st-list st-card">{g.items.flatMap((it: SearchItem) => (it.kind === 'contact' ? [<ContactRow key={it.key} c={it.contact} ops={ops} />] : []))}</div>;
  } else if (g.look === 'links') {
    body = (
      <div className="st-list st-card">
        {g.items.flatMap((it: SearchItem) => (it.kind === 'link' ? [
          <Item key={it.key} label={it.label} desc={it.value}>
            {g.tab === 'workspace'
              ? <Link className="st-link" to={it.to} onClick={onNavigate} data-testid="settings-workspace-hit">{g.go ?? `去${g.tabLabel}`}</Link>
              : <Link className="st-link" to={it.to} onClick={onNavigate} data-testid={`settings-${g.tab}-hit`}>{g.go ?? `去${g.tabLabel}`}</Link>}
          </Item>,
        ] : []))}
      </div>
    );
  } else if (g.look === 'proxy-switch') {
    const on: boolean = g.items.some((it: SearchItem) => it.kind === 'switch' && it.on);
    body = <ProxySwitchSearchCard on={on} ops={ops} />;
  }
  return (
    <section className="st-sec">
      <h3 className="st-h"><span className="st-crumb">{g.tabLabel} ·</span> {g.title}</h3>
      {body}
    </section>
  );
};

export const SearchResults: React.FC<{
  found: SearchGroup[];
  q: string;
  ops: Ops;
  moreNote: string;
  nextCtx?: SearchNextContext;
  onNavigate?: () => void;
}> = ({ found, q, ops, moreNote, nextCtx, onNavigate }) => {
  const n: number = found.reduce((a: number, g: SearchGroup) => a + g.items.length, 0);
  if (!n) {
    return (
      <div className="st-empty">
        <p>没有找到“{q.trim()}”</p>
        <p className="st-faint">试试搜设置名、模型名或关键词</p>
      </div>
    );
  }
  const hasEditable: boolean = found.some((g: SearchGroup) => g.look !== 'links');
  return (
    <>
      <p className="st-found">{hasEditable ? `找到 ${n} 项，改完自动保存` : `找到 ${n} 项，点一下直达`}</p>
      {found.map((g: SearchGroup) => <FoundGroup key={g.id} g={g} ops={ops} moreNote={moreNote} nextCtx={nextCtx} onNavigate={onNavigate} />)}
    </>
  );
};

/** 设置搜索框：电脑端支持 / 聚焦与 Esc 清空；手机端不渲染键盘快捷键徽章 */
export const SearchBox: React.FC<{ q: string; onChange: (v: string) => void; showShortcut?: boolean }> = ({ q, onChange, showShortcut = true }) => {
  const box = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      const t = e.target as HTMLElement | null;
      const typing: boolean = !!t && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName));
      if (e.key === '/' && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        box.current?.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  return (
    <label className="st-search">
      <Search aria-hidden="true" />
      <input
        ref={box}
        type="search"
        value={q}
        placeholder="搜索设置"
        aria-label="搜索设置：名字、说明、当前值或生效时机"
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Escape') {
            onChange('');
            (e.target as HTMLInputElement).blur();
          }
        }}
      />
      {q ? <button type="button" className="st-clear" aria-label="清空搜索" onClick={() => onChange('')}><X aria-hidden="true" /></button>
        : showShortcut ? <kbd>/</kbd> : null}
    </label>
  );
};
