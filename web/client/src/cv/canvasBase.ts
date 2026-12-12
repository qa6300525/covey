/**
 * 记忆画布（T1000）的编辑器零件：TipTap / ProseMirror 的结构（doc → memSection 分节 → memItem 一条，一条里只有字），两种节点的
 * 画法（不用 React 的 NodeView：打字时只动这一行），和键位：回车在这一节新起一条（行首回车在上面插一条空的），空行退格删掉回到上一条
 * 末尾，跨几条选中后退格 / Delete / 剪切一次删掉（不跨条合并、不删分节），粘贴多行拆成几条，拖行首把手换一节，⌘Z / ⌘⇧Z 撤销重做
 * （UndoRedo）。分节由 Covey 的数据定，用户的编辑不能增删分节（filterTransaction），条目放进哪一节就跟着那一节的类别和去处
 * （appendTransaction，memoryCanvas.settleIn）。页面那边的事（存、并快照、菜单）经 CanvasBus 交给 MemoryCanvas.tsx。
 * 按节点类型分在四个文件里（T1171 从 canvasNodes.ts 拆开）：公共的类型和画 DOM 的小工具 canvasBase.ts，条目节点 canvasItem.ts，
 * 分节节点 canvasSection.ts，键位、粘贴、拖动和不许增删分节的插件 canvasKeys.ts。
 */
import type { Node as PMNode } from '@tiptap/pm/model';
import type { MemoryEntry } from '@shared/api.interface';
import * as V from './memoryCanvas';
import type { Place } from './memoryShared';
import type { Editor } from '@tiptap/core';
import type { Transaction } from '@tiptap/pm/state';

/** 页面交给编辑器的：基线、收着的节里的条目、已收起、点了什么 */
export interface CanvasBus {
  limit: number;
  baseline: Map<string, V.CanvasItem>;
  parked: Map<string, V.CanvasItem[]>;
  shelf: (group: string) => MemoryEntry[];
  groupCount: (group: string) => number;
  act: (id: string, act: string, el: HTMLElement) => void;
  section: (sid: string, act: 'toggle' | 'add' | 'group', el?: HTMLElement) => void;
  restore: (key: string, el: HTMLElement) => void;
  navigate: (to: string) => void;
}

/** 编辑器自己（并快照、开合、存出去打标记）发的改动：不进 ⌘Z，不受分节保护 */
export const SYS = 'mcv-sys';

export const REFRESH = 'mcv-refresh';

/** 一条的属性（CanvasItem 去掉字） */
export type ItemMeta = Omit<V.CanvasItem, 'text'>;

export interface SecAttrs {
  sid: string;
  group: string;
  gkind: V.CanvasGroup['kind'];
  kind: V.CanvasKind;
  place: Place | null;
  said: V.CanvasSection['said'];
  title: string;
  hint: string;
  open: boolean;
  gopen: boolean;
  /** 一组第一节画组名 */
  ghead: string;
  /** 一组最后一节画已收起 */
  last: boolean;
  /** 已收起、组里条数这些页面数据变了时换一下，让这一节重画 */
  sig: string;
}

export const metaOf = (it: V.CanvasItem): ItemMeta => {
  const { text: _t, ...meta } = it;
  return meta;
};

export const itemFrom = (node: PMNode): V.CanvasItem => ({ ...(node.attrs.it as ItemMeta), text: node.textContent });

export const secFrom = (node: PMNode): SecAttrs => node.attrs as SecAttrs;

/* ---------- DOM 小零件 ---------- */
export const el = <K extends keyof HTMLElementTagNameMap>(tag: K, cls = '', text = ''): HTMLElementTagNameMap[K] => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
};

export const button = (cls: string, text: string, act: string, label = ''): HTMLButtonElement => {
  const b = el('button', cls, text);
  b.type = 'button';
  b.dataset.act = act;
  if (label) b.setAttribute('aria-label', label);
  b.contentEditable = 'false';
  return b;
};

export const chevron = (open: boolean): HTMLSpanElement => {
  const s = el('span', `mcv-chev${open ? ' open' : ''}`);
  s.setAttribute('aria-hidden', 'true');
  return s;
};

/** 改属性（存出去的标记、冲突、开合）的那种改动：不进 ⌘Z，编辑器的 onUpdate 也不当成你改的 */
export const sys = (ed: Editor): Transaction => ed.state.tr.setMeta(SYS, true).setMeta('addToHistory', false);
