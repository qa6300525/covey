/** 记忆画布的分节节点（memSection）、文档和文字节点，以及从数据画出整篇文档（canvasBase.ts 讲总的结构）。 */
import { Node } from '@tiptap/core';
import type { Node as PMNode } from '@tiptap/pm/model';
import type { NodeView } from '@tiptap/pm/view';
import type { MemoryEntry } from '@shared/api.interface';
import * as V from './memoryCanvas';
import { type CanvasBus, type SecAttrs, secFrom, el, button, chevron } from './canvasBase';
import { itemJSON } from './canvasItem';

/* ---------- 一节 ---------- */
class SectionView implements NodeView {
  dom: HTMLElement;
  contentDOM: HTMLElement;
  private ghead: HTMLElement;
  private gbtn: HTMLButtonElement;
  private gchev: HTMLSpanElement;
  private gt: HTMLSpanElement;
  private gn: HTMLSpanElement;
  private shead: HTMLElement;
  private sbtn: HTMLButtonElement;
  private schev: HTMLSpanElement;
  private st: HTMLSpanElement;
  private hint: HTMLSpanElement;
  private foot: HTMLElement;
  private add: HTMLButtonElement;
  private shelf: HTMLElement;
  private shelfSig = '';
  constructor(private node: PMNode, private bus: { current: CanvasBus }) {
    this.dom = el('section', 'mcv-sec');
    this.dom.dataset.testid = 'memory-section';
    // 组名、节名、「＋ 记一条」都只建一次，之后只改字和属性：后台并快照时重画不会把正在点的按钮换掉（换掉了这一下就点空了）
    this.ghead = el('div', 'mcv-ghead');
    this.ghead.contentEditable = 'false';
    this.gbtn = button('mcv-gh', '', 'group');
    this.gchev = chevron(true);
    this.gt = el('span', 'mcv-gt');
    this.gn = el('span', 'mcv-gn');
    this.gbtn.append(this.gchev, this.gt, this.gn);
    this.shead = el('div', 'mcv-shead');
    this.shead.contentEditable = 'false';
    this.sbtn = button('mcv-sh', '', 'toggle');
    this.schev = chevron(true);
    this.st = el('span', 'mcv-st');
    this.hint = el('span', 'mcv-hint');
    this.sbtn.append(this.schev, this.st, this.hint);
    this.shead.append(this.sbtn);
    this.contentDOM = el('div', 'mcv-items');
    this.foot = el('div', 'mcv-foot');
    this.foot.contentEditable = 'false';
    this.add = button('mcv-add', '＋ 记一条', 'add');
    this.foot.append(this.add);
    this.shelf = el('div', 'mcv-shelfbox');
    this.shelf.contentEditable = 'false';
    this.dom.append(this.ghead, this.shead, this.contentDOM, this.foot, this.shelf);
    this.dom.addEventListener('click', this.click);
    this.dom.addEventListener('mousedown', this.keep);
    this.render();
  }
  private keep = (e: MouseEvent): void => {
    // 节名、组名和「＋ 记一条」不抢编辑器的焦点
    const t = (e.target as HTMLElement).closest?.('[data-act]');
    if (t && !this.contentDOM.contains(t) && t.tagName !== 'SUMMARY') e.preventDefault();
  };
  private render(): void {
    const a: SecAttrs = secFrom(this.node);
    let n = 0;
    if (this.node.childCount) this.node.forEach((c: PMNode) => void (V.clean(c.textContent) && (n += 1)));
    else n = (this.bus.current.parked.get(a.sid) ?? []).filter((i) => V.clean(i.text)).length;
    this.dom.dataset.sid = a.sid;
    this.dom.dataset.group = a.group;
    this.dom.classList.toggle('closed', !a.open);
    this.dom.classList.toggle('gclosed', !a.gopen);
    this.dom.classList.toggle('first', !!a.ghead);
    const text = (e: HTMLElement, t: string): void => {
      if (e.textContent !== t) e.textContent = t;
    };
    if (a.ghead) {
      const fold: boolean = a.gkind !== 'global';
      if (!this.ghead.firstChild) this.ghead.append(this.gbtn);
      this.ghead.id = `mcg-${a.group}`;
      this.gbtn.classList.toggle('static', !fold);
      this.gbtn.tabIndex = fold ? 0 : -1;
      this.gbtn.setAttribute('aria-expanded', String(a.gopen));
      if (!fold) this.gbtn.removeAttribute('aria-expanded');
      this.gchev.classList.toggle('open', a.gopen);
      this.gchev.hidden = !fold;
      text(this.gt, a.ghead);
      text(this.gn, `${this.bus.current.groupCount(a.group)} 条`);
    } else if (this.ghead.firstChild) {
      this.ghead.replaceChildren();
      this.ghead.removeAttribute('id');
    }
    this.sbtn.setAttribute('aria-expanded', String(a.open));
    this.schev.classList.toggle('open', a.open);
    text(this.st, V.sectionTitle(a, n));
    text(this.hint, a.hint);
    this.hint.hidden = !a.hint;
    text(this.add, '＋ 记一条');
    this.add.title = a.place === null ? '新增到上一条对应的话题' : '';
    const shelf: MemoryEntry[] = a.last ? this.bus.current.shelf(a.group) : [];
    const sig: string = JSON.stringify(shelf.map((e) => [e.key, e.rev]));
    if (sig === this.shelfSig) return;
    this.shelfSig = sig;
    if (shelf.length) {
      const d = el('details', 'mcv-shelf');
      d.dataset.testid = 'memory-shelf';
      const s = el('summary', '', `已收起 ${shelf.length} 条`);
      const ul = el('ul');
      for (const e of shelf) {
        const li = el('li');
        li.append(el('span', 'mcv-shelf-t', V.displayText(e)), el('span', 'mcv-tag short', e.status === 'void' ? '删掉的' : '收起的'));
        const r = button('mcv-mini', '放回', 'restore');
        r.dataset.key = e.key;
        li.append(r);
        ul.append(li);
      }
      d.append(s, ul);
      const was = this.shelf.querySelector('details');
      if (was?.open) d.open = true;
      this.shelf.replaceChildren(d);
    } else this.shelf.replaceChildren();
  }
  private click = (e: MouseEvent): void => {
    const t = (e.target as HTMLElement).closest<HTMLElement>('[data-act]');
    if (!t || !this.dom.contains(t) || this.contentDOM.contains(t)) return;
    e.preventDefault();
    const a: SecAttrs = secFrom(this.node);
    if (t.dataset.act === 'restore') this.bus.current.restore(t.dataset.key ?? '', t);
    else if (t.dataset.act === 'group' && a.gkind === 'global') return;
    else this.bus.current.section(a.sid, t.dataset.act as 'toggle' | 'add' | 'group', t);
  };
  update(node: PMNode): boolean {
    if (node.type !== this.node.type) return false;
    this.node = node;
    this.render();
    return true;
  }
  stopEvent(e: Event): boolean {
    const t = e.target as HTMLElement | null;
    return !!t && !this.contentDOM.contains(t) && t !== this.dom;
  }
  ignoreMutation(m: MutationRecord | { type: 'selection'; target: globalThis.Node }): boolean {
    if (m.type === 'selection') return false;
    return !this.contentDOM.contains(m.target as globalThis.Node);
  }
  destroy(): void {
    this.dom.removeEventListener('click', this.click);
    this.dom.removeEventListener('mousedown', this.keep);
  }
}

/* ---------- 结构 ---------- */
export const MemDoc = Node.create({ name: 'doc', topNode: true, content: 'memSection+' });

export const MemText = Node.create({ name: 'text', group: 'inline' });

export const MemSection = Node.create<{ bus: { current: CanvasBus } | null }>({
  name: 'memSection',
  content: 'memItem*',
  isolating: true,
  defining: true,
  selectable: false,
  addOptions() {
    return { bus: null };
  },
  addAttributes() {
    const a = (d: unknown) => ({ default: d, rendered: false });
    return { sid: a(''), group: a(''), gkind: a('global'), kind: a('rule'), place: a(null), said: a(''), title: a(''), hint: a(''), open: a(true), gopen: a(true), ghead: a(''), last: a(false), sig: a('') };
  },
  parseHTML() {
    return [{ tag: 'section[data-mcv-sec]' }];
  },
  renderHTML() {
    return ['section', { 'data-mcv-sec': '' }, 0];
  },
  addNodeView() {
    const bus = this.options.bus;
    return ({ node }) => new SectionView(node, bus as { current: CanvasBus });
  },
});

/** Covey 数据画成的文档（JSON）：收着的节、组里没有条目（条目在 parked 里） */
export function docJSON(groups: V.CanvasGroup[], open: (g: V.CanvasGroup, s: V.CanvasSection) => { g: boolean; s: boolean }, sigOf: (g: string) => string): { type: 'doc'; content: unknown[] } {
  const content: unknown[] = [];
  for (const g of groups) {
    g.sections.forEach((s: V.CanvasSection, i: number) => {
      const o = open(g, s);
      const attrs: SecAttrs = { sid: s.id, group: g.key, gkind: g.kind, kind: s.kind, place: s.place, said: s.said, title: s.title, hint: s.hint, open: o.s, gopen: o.g,
        ghead: i === 0 ? g.title : '', last: i === g.sections.length - 1, sig: sigOf(g.key) };
      content.push({ type: 'memSection', attrs, content: o.g && o.s ? s.items.map(itemJSON) : [] });
    });
  }
  return { type: 'doc', content };
}
