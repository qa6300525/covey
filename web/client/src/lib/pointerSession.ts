/* 一次指针拖拽从按下到收尾：顶部工作标签换位、标签拖进分屏、窗格头拖动、分屏分隔条共用。
 * 只在 window 上等 pointerup 不够：松手落在跨站 iframe 上（右侧飞书笔记、文档预览、工作台应用），或者拖到一半切走窗口，
 * window 都收不到 pointerup，旧的监听一直挂着——不按键移动鼠标，标签还跟着走、停靠浮层还跟着鼠标，
 * 下一次点击被当成拖拽收尾吞掉，还可能顺手把标签停靠进分屏。
 * 这里保证每次按下恰好收尾一次：正常松手算 up；pointercancel、窗口失焦、页面切到后台、移动时发现主键已经松开
 * （松手发生在收不到的地方）、又来了一次按下，都算取消，调用方取消时不提交停靠。 */

export type PointerEndReason = 'up' | 'cancel' | 'blur' | 'hidden' | 'released' | 'repress';

export interface PointerStepEvent {
  type: string;
  pointerId?: number;
  buttons?: number;
}

/** 拖拽期间收到的一个事件怎么算：move 照常跟手；ignore 是别的指针；其余是收尾原因 */
export function pointerStep(ev: PointerStepEvent, pointerId: number): 'move' | 'ignore' | PointerEndReason {
  switch (ev.type) {
    case 'pointermove':
      if (ev.pointerId !== pointerId) return 'ignore';
      // 主键已经不在按着：松手发生在 iframe 上或窗口外，window 没收到那次 pointerup
      return ((ev.buttons ?? 0) & 1) === 0 ? 'released' : 'move';
    case 'pointerup':
      return ev.pointerId === pointerId ? 'up' : 'ignore';
    case 'pointercancel':
      return ev.pointerId === pointerId ? 'cancel' : 'ignore';
    case 'pointerdown':
      return 'repress';
    case 'blur':
      return 'blur';
    case 'visibilitychange':
      return typeof document !== 'undefined' && document.visibilityState === 'hidden' ? 'hidden' : 'ignore';
    default:
      return 'ignore';
  }
}

export interface PointerSessionHandlers {
  move: (ev: PointerEvent) => void;
  /** 只调一次；reason 不是 up 时调用方按取消处理（不提交停靠、不算点击） */
  end: (reason: PointerEndReason, ev: PointerEvent | null) => void;
}

export interface PointerSession {
  /** 把这次指针抓到 el 上：拖过 iframe 时事件照样回到这页，松手不会丢 */
  capture: (el: Element | null) => void;
  /** 调用方自己提前结束（不再回调 end） */
  stop: () => void;
}

const WINDOW_EVENTS = ['pointermove', 'pointerup', 'pointercancel', 'blur'] as const;

/** 从一次 pointerdown 开始跟踪，直到收尾 */
export function followPointer(down: { pointerId: number }, on: PointerSessionHandlers): PointerSession {
  const pointerId: number = down.pointerId;
  let done = false;
  let captured: Element | null = null;

  const stop = (): void => {
    if (done) return;
    done = true;
    for (const type of WINDOW_EVENTS) window.removeEventListener(type, onEvent);
    // 按下这次的事件已经过了 window 的捕获阶段，这里挂捕获监听只会收到之后的新按下
    window.removeEventListener('pointerdown', onEvent, true);
    document.removeEventListener('visibilitychange', onEvent);
    if (captured?.hasPointerCapture?.(pointerId)) captured.releasePointerCapture(pointerId);
    captured = null;
  };

  function onEvent(ev: Event): void {
    if (done) return;
    const step = pointerStep(ev as PointerStepEvent, pointerId);
    if (step === 'ignore') return;
    if (step === 'move') {
      on.move(ev as PointerEvent);
      return;
    }
    stop();
    on.end(step, ev.type.startsWith('pointer') ? (ev as PointerEvent) : null);
  }

  for (const type of WINDOW_EVENTS) window.addEventListener(type, onEvent);
  window.addEventListener('pointerdown', onEvent, true);
  document.addEventListener('visibilitychange', onEvent);

  return {
    capture: (el: Element | null): void => {
      if (done || !el || captured === el || typeof el.setPointerCapture !== 'function') return;
      try {
        el.setPointerCapture(pointerId);
        captured = el;
      } catch {
        // 只会是 InvalidStateError：指针刚好已经松开，这次拖拽下一个事件就会按“主键已松开”收尾，不抓也行
      }
    },
    stop,
  };
}
