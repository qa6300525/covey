/** 记忆画布的条目节点（memItem，一条）和它的画法（canvasBase.ts 讲总的结构）。 */
import { Node } from '@tiptap/core';
import { Fragment, type Node as PMNode, type Schema } from '@tiptap/pm/model';
import { NodeSelection } from '@tiptap/pm/state';
import type { EditorView, NodeView } from '@tiptap/pm/view';
import * as V from './memoryCanvas';
import { type CanvasBus, type ItemMeta, type SecAttrs, metaOf, itemFrom, secFrom, el, button } from './canvasBase';

/* ---------- 一条 ---------- */
class ItemView implements NodeView {
  dom: HTMLElement;
  contentDOM: HTMLElement;
  private tags: HTMLElement;
  private count: HTMLElement;
  private hov: HTMLElement;
  private meta: HTMLElement;
  private sig = '';
  constructor(private node: PMNode, private view: EditorView, private getPos: () => number | undefined, private bus: { current: CanvasBus }) {
    this.dom = el('div', 'mcv-item');
    this.dom.dataset.testid = 'memory-item';
    const grip = el('span', 'mcv-grip');
    grip.draggable = true;
    grip.contentEditable = 'false';
    grip.dataset.drag = '1';
    grip.setAttribute('aria-hidden', 'true');
    grip.title = '拖到别的节，或点「挪到…」';
    const body = el('div', 'mcv-body');
    this.contentDOM = el('div', 'mcv-text');
    this.tags = el('span', 'mcv-tags');
    this.tags.contentEditable = 'false';
    this.count = el('span', 'mcv-count short');
    this.count.contentEditable = 'false';
    body.append(this.contentDOM, this.tags, this.count);
    this.hov = el('span', 'mcv-hov');
    this.hov.contentEditable = 'false';
    this.meta = el('div', 'mcv-meta');
    this.meta.contentEditable = 'false';
    this.dom.append(grip, body, this.hov, this.meta);
    this.dom.addEventListener('click', this.click);
    this.dom.addEventListener('mousedown', this.keep);
    this.dom.addEventListener('dragstart', this.drag);
    this.render();
  }
  /** 点操作按钮不把焦点从编辑器挪走（不然操作行一收起，这一下就点空了） */
  private keep = (e: MouseEvent): void => {
    if ((e.target as HTMLElement).closest?.('[data-act]')) e.preventDefault();
  };
  private section(): SecAttrs | null {
    const pos: number | undefined = this.getPos();
    if (typeof pos !== 'number' || pos < 0 || pos > this.view.state.doc.content.size) return null;
    const parent: PMNode = this.view.state.doc.resolve(pos).parent;
    return parent.type.name === 'memSection' ? secFrom(parent) : null;
  }
  private render(): void {
    const it: V.CanvasItem = itemFrom(this.node);
    const meta = this.node.attrs.it as ItemMeta | null;
    if (!meta) return;
    const sec: SecAttrs | null = this.section();
    const n: number = V.chars(V.clean(it.text));
    const limit: number = this.bus.current.limit;
    const tags: string[] = V.tagsOf(it, sec ?? undefined);
    const near: boolean = n >= Math.floor(limit * 0.9);
    const sig: string = JSON.stringify([tags, near ? n : -1, limit, meta.conflict ?? '', meta.theirs ?? '', meta.code, meta.originNumber, meta.at, meta.why, meta.quote, meta.said, meta.confirm, meta.key ? 1 : 0, sec?.said, meta.place.scope]);
    this.dom.dataset.id = meta.id;
    if (meta.code) this.dom.dataset.code = meta.code;
    else delete this.dom.dataset.code;
    this.contentDOM.dataset.ph = meta.key ? '（已清空，保存时将删除）' : sec?.place === null ? '输入新条目（归属上一条对应话题）…' : '输入新条目…';
    this.dom.classList.toggle('has-conflict', !!meta.conflict);
    this.dom.classList.toggle('is-other', meta.said !== 'owner');
    if (sig === this.sig) return;
    this.sig = sig;
    this.tags.replaceChildren(...tags.map((t: string) => el('span', 'mcv-tag short', t)));
    this.count.textContent = near ? `${n}/${limit}` : '';
    this.count.classList.toggle('show', near);
    this.count.classList.toggle('over', n > limit);
    const from: string = V.fromLine(it);
    const link = (cls: string): HTMLElement | null => {
      if (!from) return null;
      if (!it.originTopic) return el('span', cls, from);
      const a = el('a', cls, from);
      a.href = `/topics/${encodeURIComponent(it.originTopic)}`;
      a.dataset.act = 'topic';
      a.contentEditable = 'false';
      return a;
    };
    // 悬停时行尾的微操作（电脑）：出处、挪到…、删
    const hl = link('mcv-from');
    this.hov.replaceChildren(...[hl, button('mcv-mini', '挪到…', 'move'), button('mcv-mini danger', '删', 'del', '删掉这一条')].filter((x): x is HTMLElement => !!x));
    // 光标在这一条时下面一行（手机也是）：为什么、原话、出处、操作；撞了时写清楚、让你选
    const parts: HTMLElement[] = [];
    if (meta.conflict === 'changed') {
      parts.push(el('span', 'mcv-warn', `别处刚改过这一条，现在是「${meta.theirs ?? ''}」`), button('mcv-mini', '用我的', 'mine'), button('mcv-mini', '用那边的', 'theirs'));
    } else if (meta.conflict === 'gone') {
      parts.push(el('span', 'mcv-warn', '这一条已经在别处删掉或挪走了'), button('mcv-mini', '另存成新的一条', 'keepnew'), button('mcv-mini', '丢掉我的改动', 'drop'));
    } else {
      const ml = link('mcv-from');
      if (ml) parts.push(ml);
      if (it.why) parts.push(el('span', 'mcv-why', `为什么：${it.why}`));
      const q: string = V.quoteShown(it);
      if (q) parts.push(el('span', 'mcv-why', `你的原话：“${q}”`));
      parts.push(button('mcv-mini', '挪到…', 'move'));
      if (meta.said !== 'owner' && meta.key && !meta.confirm) parts.push(button('mcv-mini', '确认是你定的', 'confirm'));
      parts.push(button('mcv-mini danger', '删', 'del', '删掉这一条'));
    }
    this.meta.replaceChildren(...parts);
  }
  private click = (e: MouseEvent): void => {
    const t = (e.target as HTMLElement).closest<HTMLElement>('[data-act]');
    if (!t || !this.dom.contains(t)) return;
    e.preventDefault();
    e.stopPropagation();
    const meta = this.node.attrs.it as ItemMeta | null;
    if (!meta) return;
    if (t.dataset.act === 'topic') this.bus.current.navigate(t.getAttribute('href') ?? '/');
    else this.bus.current.act(meta.id, t.dataset.act ?? '', t);
  };
  private drag = (e: DragEvent): void => {
    if (!(e.target as HTMLElement).closest?.('[data-drag]')) return;
    const pos: number | undefined = this.getPos();
    if (typeof pos !== 'number') return;
    // 先选中这一整条，ProseMirror 拖的就是这一条（不是里面选中的几个字）
    this.view.dispatch(this.view.state.tr.setSelection(NodeSelection.create(this.view.state.doc, pos)));
    e.dataTransfer?.setDragImage(this.dom, 16, 12);
  };
  update(node: PMNode): boolean {
    if (node.type !== this.node.type) return false;
    this.node = node;
    this.render();
    return true;
  }
  stopEvent(e: Event): boolean {
    const t = e.target as HTMLElement | null;
    if (!t || t === this.dom) return false;
    if (t.closest?.('[data-drag]')) return e.type === 'mousedown' || e.type === 'click';
    return !!t.closest?.('.mcv-meta, .mcv-hov, .mcv-tags, .mcv-count');
  }
  ignoreMutation(m: MutationRecord | { type: 'selection'; target: globalThis.Node }): boolean {
    if (m.type === 'selection') return false;
    return !this.contentDOM.contains(m.target as globalThis.Node);
  }
  destroy(): void {
    this.dom.removeEventListener('click', this.click);
    this.dom.removeEventListener('mousedown', this.keep);
    this.dom.removeEventListener('dragstart', this.drag);
  }
}

export const MemItem = Node.create<{ bus: { current: CanvasBus } | null }>({
  name: 'memItem',
  content: 'text*',
  marks: '',
  defining: true,
  draggable: true,
  selectable: false,
  addOptions() {
    return { bus: null };
  },
  addAttributes() {
    return { it: { default: null, rendered: false } };
  },
  parseHTML() {
    return [{ tag: 'div[data-mcv-item]' }];
  },
  renderHTML() {
    return ['div', { 'data-mcv-item': '' }, 0];
  },
  addNodeView() {
    const bus = this.options.bus;
    return ({ node, view, getPos }) => new ItemView(node, view, getPos as () => number | undefined, bus as { current: CanvasBus });
  },
});

export const itemJSON = (it: V.CanvasItem): unknown => ({ type: 'memItem', attrs: { it: metaOf(it) }, ...(it.text ? { content: [{ type: 'text', text: it.text }] } : {}) });

export const itemNode = (schema: Schema, it: V.CanvasItem): PMNode =>
  schema.nodes.memItem.create({ it: metaOf(it) }, it.text ? schema.text(it.text) : Fragment.empty);
