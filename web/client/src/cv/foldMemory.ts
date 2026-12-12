/**
 * 对话区里你手动点开、收起的东西（动态组、单条动态、执行过程、产物和交付明细、长回答全文）按“哪一页 + 哪一轮”记在内存里。
 *
 * 这些块会被重挂：轮询来了新动态、末屏窗口挪了起点、单条动作行和动态组互相转换、回底裁剪后再往上翻，手机上进二级页再回来
 * 也是整页重挂。展开态放在组件自己的 state 里就跟着丢，看着就是“闪一下自己折起来”。记在这里，重挂后照记下的画。
 *
 * 只记你动过的（没动过的照各自的默认），每页最多记 FOLD_MAX 条、最多记 FOLD_PAGES 页，旧的先丢；整页刷新就清空。
 * 不在对话区里（没有 FoldContext）时 useFold 就是普通的组件 state。
 */
import React, { useCallback, useContext, useState, useSyncExternalStore } from 'react';

export const FOLD_MAX = 400;
export const FOLD_PAGES = 24;

type Listener = () => void;

export class FoldScope {
  private readonly vals = new Map<string, boolean>();
  private readonly subs = new Map<string, Set<Listener>>();

  get(id: string): boolean | undefined {
    return this.vals.get(id);
  }

  /** 几条里有一条记成开就是开；都记成收是收；一条都没记过是 undefined（照默认） */
  any(ids: readonly string[]): boolean | undefined {
    let seen = false;
    for (const id of ids) {
      const v: boolean | undefined = this.vals.get(id);
      if (v) return true;
      if (v === false) seen = true;
    }
    return seen ? false : undefined;
  }

  set(ids: string | readonly string[], v: boolean): void {
    const list: readonly string[] = typeof ids === 'string' ? [ids] : ids;
    const changed: string[] = [];
    for (const id of list) {
      if (this.vals.get(id) === v) continue;
      // 先删再写，Map 按写入先后排，最旧的在最前面，超了从前面丢
      this.vals.delete(id);
      this.vals.set(id, v);
      changed.push(id);
    }
    while (this.vals.size > FOLD_MAX) {
      const oldest: string | undefined = this.vals.keys().next().value;
      if (oldest === undefined) break;
      this.vals.delete(oldest);
    }
    for (const id of changed) {
      for (const l of [...(this.subs.get(id) ?? [])]) l();
    }
  }

  subscribe(ids: readonly string[], l: Listener): () => void {
    for (const id of ids) {
      let set: Set<Listener> | undefined = this.subs.get(id);
      if (!set) {
        set = new Set<Listener>();
        this.subs.set(id, set);
      }
      set.add(l);
    }
    return () => {
      for (const id of ids) {
        const set: Set<Listener> | undefined = this.subs.get(id);
        if (!set) continue;
        set.delete(l);
        if (!set.size) this.subs.delete(id);
      }
    };
  }
}

const pages = new Map<string, FoldScope>();

/** 一页的展开记忆（页按对话区的会话 key 分：话题、负责人、管家、全部动态各一份） */
export function foldScope(page: string): FoldScope {
  const had: FoldScope | undefined = pages.get(page);
  if (had) {
    pages.delete(page);
    pages.set(page, had);
    return had;
  }
  const made = new FoldScope();
  pages.set(page, made);
  while (pages.size > FOLD_PAGES) {
    const oldest: string | undefined = pages.keys().next().value;
    if (oldest === undefined) break;
    pages.delete(oldest);
  }
  return made;
}

export const FoldContext = React.createContext<FoldScope | null>(null);

export function useFoldScope(): FoldScope | null {
  return useContext(FoldContext);
}

const NO_UNSUB = (): void => undefined;

/** 记在本页的一个展开态：没记过用 dflt */
export function useFold(id: string, dflt: boolean): [boolean, (v: boolean) => void] {
  const scope: FoldScope | null = useContext(FoldContext);
  const [local, setLocal] = useState<boolean | undefined>(undefined);
  const subscribe = useCallback((cb: Listener) => (scope ? scope.subscribe([id], cb) : NO_UNSUB), [scope, id]);
  const read = (): boolean | undefined => scope?.get(id);
  const stored: boolean | undefined = useSyncExternalStore(subscribe, read, read);
  const set = useCallback((v: boolean): void => {
    if (scope) scope.set(id, v);
    else setLocal(v);
  }, [scope, id]);
  return [(scope ? stored : local) ?? dflt, set];
}

/** 记在本页的一组展开态（动态组按组里每一条记：组的第一条被挤出窗口、拆组并组以后，剩下那几条还认得出这是你开过的组） */
export function useFoldAny(ids: readonly string[]): [boolean | undefined, (v: boolean) => void] {
  const scope: FoldScope | null = useContext(FoldContext);
  const [local, setLocal] = useState<boolean | undefined>(undefined);
  const sig: string = ids.join('\n');
  const subscribe = useCallback((cb: Listener) => (scope ? scope.subscribe(sig.split('\n'), cb) : NO_UNSUB), [scope, sig]);
  const read = (): boolean | undefined => scope?.any(ids);
  const stored: boolean | undefined = useSyncExternalStore(subscribe, read, read);
  const set = useCallback((v: boolean): void => {
    if (scope) scope.set(sig.split('\n'), v);
    else setLocal(v);
  }, [scope, sig]);
  return [scope ? stored : local, set];
}
