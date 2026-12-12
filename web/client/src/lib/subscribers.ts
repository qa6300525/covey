/** 带订阅的小仓库共用的一组订阅者（T1171 收口：界面状态 cv/store.ts、@ 胶囊环境 cv/mentionEnv.ts、构建时刻 data/webBuild.ts、
 *  刚发出的话和本地图 lib/conv-store.ts 原来各写一份 Set）：subscribe 返回退订，emit 按订阅先后逐个通知（同 Set.forEach）。
 *  各仓库的状态和什么时候通知还在各自文件里；给 useSyncExternalStore 用 */
export function createSubscribers(): { subscribe: (cb: () => void) => () => void; emit: () => void } {
  const set = new Set<() => void>();
  return {
    subscribe: (cb: () => void): (() => void) => {
      set.add(cb);
      return () => set.delete(cb);
    },
    emit: (): void => set.forEach((l: () => void) => l()),
  };
}
