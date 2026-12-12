/**
 * 分享长图预览什么时候重画，画好的图什么时候放掉。
 *
 * 弹窗开着时背景每两三秒拉一次快照，父组件每次都给 ShareModal 一份新的 allRounds 数组，由它推出来的 Set、
 * 数组也跟着换成新对象。要是按这些对象重画，内容一点没变长图也会每隔几秒整张重画一次，预览区跟着闪。
 * 所以重画只认这里拼出来的字符串指纹：选中轮次的正文、标题、主题、版宽、脱敏开关、涂红和单条还原都没变，
 * 指纹就不变，长图就不重画。
 *
 * 真要重画（换浅深色、换版宽、点了涂红）时旧图先留在屏幕上：新图在它后面加载、解码好再换上，换上以后才释放旧的
 * blob 地址，中间不会白一下。
 */

/** 一组 id 的稳定写法：按字典序排好，和是不是同一个集合对象无关；给了 valid 就只留在 valid 里的 */
export function idsKey(ids: ReadonlySet<string>, valid?: ReadonlySet<string>): string {
  const kept: string[] = [];
  ids.forEach((id) => {
    if (!valid || valid.has(id)) kept.push(id);
  });
  return JSON.stringify(kept.sort());
}

/** idsKey 的反面：同一个写法在 useMemo 里只建一次集合，下游拿到的集合对象也跟着稳定 */
export function idsOf(key: string): Set<string> {
  return new Set(JSON.parse(key) as string[]);
}

export interface LongImageKeyParts {
  /** roundSelectionSignature 算出的选中轮次指纹 */
  rounds: string;
  title: string;
  subtitle: string;
  theme: 'light' | 'dark';
  width: number;
  autoRedact: boolean;
  /** idsKey 写法的手动涂红区块 */
  redacted: string;
  /** idsKey 写法的单条还原 */
  restored: string;
}

/** 长图内容的指纹：只有它变了才重画 */
export function longImageKey(parts: LongImageKeyParts): string {
  const { rounds, title, subtitle, theme, width, autoRedact, redacted, restored } = parts;
  return JSON.stringify([rounds, title, subtitle, theme, width, autoRedact, redacted, restored]);
}

/**
 * 一个弹窗里长图预览的账：要的是哪个指纹、这是第几次画、屏幕上的是哪张图、哪些旧图等着放掉。
 * 不碰 React，ShareModal 整个弹窗期间拿着同一个。
 */
export class LongImagePreview {
  private asked = '';
  private seq = 0;
  /** 最近交给页面的那张：可能还在后面加载，还没换上 */
  private latestUrl = '';
  private retired: string[] = [];

  /** 要不要为这个指纹画一次：和上次要的一样（已经画好或正在画）返回 0；否则返回这次的序号 */
  ask(key: string): number {
    if (key === this.asked) return 0;
    this.asked = key;
    this.seq += 1;
    return this.seq;
  }

  /** 这次画的是不是最新要的那次：晚到的旧结果直接丢 */
  latest(seq: number): boolean {
    return seq === this.seq;
  }

  /** 这次没画成：同一个指纹下次还能再要 */
  failed(seq: number): void {
    if (seq === this.seq) this.asked = '';
  }

  /** 新图地址交给页面：旧图这时还在屏幕上，先记着，等新图换上再放 */
  stage(url: string): void {
    if (this.latestUrl) this.retired.push(this.latestUrl);
    this.latestUrl = url;
  }

  /** 页面上看得到的已经是 url 这张（新图加载解码好、旧图撤下以后）：之前的地址都放掉 */
  showing(url: string): void {
    if (url !== this.latestUrl || !this.retired.length) return;
    this.retired.forEach((old) => URL.revokeObjectURL(old));
    this.retired = [];
  }

  /** 弹窗关了：所有地址都放掉，还在画的那次作废 */
  close(): void {
    this.seq += 1;
    this.asked = '';
    if (this.latestUrl) this.retired.push(this.latestUrl);
    this.retired.forEach((old) => URL.revokeObjectURL(old));
    this.retired = [];
    this.latestUrl = '';
  }
}
