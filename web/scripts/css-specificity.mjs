// 选择器优先级的粗算，给读样式表的几个静态检查用（phone-overflow.test.mjs、phone-rules.test.mjs）。
/** 选择器的优先级 [id, 类/属性/伪类, 元素]：:is()/:not()/:has() 取参数里最高的，:where() 算 0（够这里比较用） */
export function specificity(sel) {
  let s = sel;
  const extra = [0, 0, 0];
  const add = (v) => { for (let i = 0; i < 3; i += 1) extra[i] += v[i]; };
  // 先把带参数的伪类拿掉（从里往外）
  for (;;) {
    const m = /:(is|not|has|where|matches)\(([^()]*)\)/u.exec(s);
    if (!m) break;
    if (m[1] !== 'where') {
      const best = m[2].split(',').map((x) => specificity(x.trim())).sort((a, b) => cmp(b, a))[0] ?? [0, 0, 0];
      add(best);
    }
    s = s.slice(0, m.index) + ' ' + s.slice(m.index + m[0].length);
  }
  s = s.replace(/::?(before|after|placeholder|selection|marker|-webkit-[\w-]+)/gu, ' x ');
  const ids = (s.match(/#[\w-]+/gu) || []).length;
  const cls = (s.match(/\.[\w-]+|\[[^\]]*\]|:[\w-]+/gu) || []).length;
  const els = (s.replace(/[.#][\w-]+|\[[^\]]*\]|:[\w-]+/gu, ' ').match(/(^|[\s>+~])[a-z][\w-]*/giu) || []).length;
  return [ids + extra[0], cls + extra[1], els + extra[2]];
}
export const cmp = (a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
