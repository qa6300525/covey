/** 过程卡里步骤逐条错开上浮（ui-stagger，每条按下标多等 --ui-stagger）的下标：只给过程卡第一次画出来时就在的那批步骤。
 *  之后一条条到的新步骤给 0，不再按它在列表里排第几等 0.1 秒 × 下标才出来；已有的行记住第一次的下标，列表挪动时延迟不变，
 *  不会因为延迟变长倒回动画开头（透明）。纯函数，单测在 scripts/switch-perf.test.mjs。 */
export interface FirstStagger {
  at: (key: string, idx: number) => number;
  /** 第一批画完了（挂上以后调一次）：之后新来的都给 0 */
  seal: () => void;
}

export function firstStagger(): FirstStagger {
  const first = new Map<string, number>();
  let sealed = false;
  return {
    at: (key: string, idx: number): number => {
      const was: number | undefined = first.get(key);
      if (was !== undefined) return was;
      if (sealed) return 0;
      first.set(key, idx);
      return idx;
    },
    seal: (): void => {
      sealed = true;
    },
  };
}
