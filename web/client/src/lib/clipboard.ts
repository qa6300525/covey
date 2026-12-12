/** 复制到剪贴板（T1171 合并：答案页脚和富文本块原来各写一份）：先用剪贴板接口，没有就退回选中隐藏文本框再 execCommand('copy')。
 *  readonly：退回老办法时文本框设成只读（答案页脚原来就这样，手机上不弹键盘）；富文本块原来不设，照旧。 */
export async function copyText(text: string, o: { readonly?: boolean } = {}): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 落到下面的老办法
  }
  const sel: Selection | null = typeof window !== 'undefined' ? window.getSelection?.() ?? null : null;
  const savedRanges: Range[] = [];
  if (sel && sel.rangeCount > 0) {
    for (let i = 0; i < sel.rangeCount; i += 1) {
      savedRanges.push(sel.getRangeAt(i).cloneRange());
    }
  }
  let ok = false;
  let area: HTMLTextAreaElement | null = null;
  try {
    area = document.createElement('textarea');
    area.value = text;
    if (o.readonly) area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    ok = document.execCommand('copy');
    return ok;
  } catch {
    return false;
  } finally {
    area?.remove();
    if (!ok && sel && savedRanges.length > 0) {
      sel.removeAllRanges();
      for (const r of savedRanges) sel.addRange(r);
    }
  }
}
