/* 输入框里 @ 胶囊的环境（每位的样子、汇总方、胶囊菜单能做什么）和往输入框插胶囊的请求：
 * 按 paneId 分桶隔离，避免多窗格同屏时两个对话输入框互相覆写环境或广播串插 @；
 * 单屏与旧调用方省略 paneId 时默认使用 'main'，保持完全兼容。 */
import { useSyncExternalStore } from 'react';
import type { MentionInfo } from './collab';
import type { MentionAttrs } from './mention';
import { createSubscribers } from '@client/src/lib/subscribers';

/** 输入框外面告诉胶囊的：每位现在是什么样、谁是汇总方、点胶囊菜单能做什么 */
export interface Env {
  info: ReadonlyMap<string, MentionInfo>;
  /** 多人协作时当前的汇总方（带“汇总”角标）；没有就是 null */
  summarizer: string | null;
  /** 胶囊菜单里能不能“设为汇总方”（多人协作或管家归口时才有意义） */
  canSet: boolean;
  setIntegrator: (key: string) => void;
  remove: (key: string) => void;
}

const DEFAULT_PANE = 'main';
const NONE: Env = { info: new Map(), summarizer: null, canSet: false, setIntegrator: () => undefined, remove: () => undefined };
const envMap = new Map<string, Env>();
const { subscribe, emit } = createSubscribers();

const sameEnv = (a: Env, b: Env): boolean =>
  a.info === b.info && a.summarizer === b.summarizer && a.canSet === b.canSet
  && a.setIntegrator === b.setIntegrator && a.remove === b.remove;

export const getMentionEnv = (paneId: string = DEFAULT_PANE): Env => envMap.get(paneId) ?? NONE;

/** 换一份指定窗格的环境（只在有变化时通知，免得每次重画都重画所有胶囊） */
export function setMentionEnv(next: Env, paneId: string = DEFAULT_PANE): void {
  const cur: Env = envMap.get(paneId) ?? NONE;
  if (sameEnv(cur, next)) return;
  if (sameEnv(next, NONE)) envMap.delete(paneId);
  else envMap.set(paneId, next);
  emit();
}

export const clearMentionEnv = (paneId: string = DEFAULT_PANE): void => {
  if (!envMap.has(paneId)) return;
  envMap.delete(paneId);
  emit();
};

export const useEnv = (paneId: string = DEFAULT_PANE): Env =>
  useSyncExternalStore(subscribe, () => getMentionEnv(paneId), () => NONE);

/** 顶栏「成员」和别处要往本窗格输入框插胶囊时，按 paneId 定向递过去 */
type Request = (attrs: MentionAttrs) => void;
const requestMap = new Map<string, Set<Request>>();

export const onMentionRequest = (fn: Request, paneId: string = DEFAULT_PANE): (() => void) => {
  let bucket: Set<Request> | undefined = requestMap.get(paneId);
  if (!bucket) {
    bucket = new Set<Request>();
    requestMap.set(paneId, bucket);
  }
  bucket.add(fn);
  return () => {
    bucket?.delete(fn);
    if (bucket && bucket.size === 0) requestMap.delete(paneId);
  };
};

export const requestMention = (attrs: MentionAttrs, paneId: string = DEFAULT_PANE): void => {
  requestMap.get(paneId)?.forEach((f: Request) => f(attrs));
};

/** 触控点击或滚动 @ 候选列表期间的失焦保护窗（毫秒），避免移动端 WebView 先触发输入框 blur 把候选弹层卸载 */
const MENTION_LIST_GUARD_MS = 350;
let mentionListGuardUntil = 0;

export const markMentionListInteraction = (now: number = Date.now()): void => {
  mentionListGuardUntil = now + MENTION_LIST_GUARD_MS;
};
export const clearMentionListInteraction = (): void => {
  mentionListGuardUntil = 0;
};
export const isMentionListInteracting = (now: number = Date.now()): boolean => now < mentionListGuardUntil;
