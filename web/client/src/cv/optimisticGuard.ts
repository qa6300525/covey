/**
 * v63 S4：/api/snapshot 304 缓存踩踏 putOptimistic 防护模块（纯函数，可在 Node 单测直接验证）。
 * 背景：用户触发 stop/answer/recover/say 等乐观更新写入 React Query SNAPSHOT_KEY 后，
 * 若 Bridge 尚未完成 upsert，1s 轮询收到 304 Not Modified 直接返回旧缓存快照会覆盖乐观态并导致回跳。
 * 做法：按 topicKey 记录受保护的乐观快照补丁与写入时的 ETag 基线；在收到 304 或同 ETag 快照时自动重新叠加，
 * 直到收到新的不同 ETag、显式释放或超过保护 TTL（20s）后自动放行。
 */
import type { QuestionView, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import type { Optimistic } from './opTrack';

export const OPTIMISTIC_GUARD_TTL_MS = 20_000;

export interface GuardEntry {
  mark: Optimistic;
  baseEtag: string;
  at: number;
}

export class OptimisticGuardStore {
  private readonly guards = new Map<string, GuardEntry>();
  private readonly now: () => number;

  constructor(now: () => number = () => Date.now()) {
    this.now = now;
  }

  register(mark: Optimistic, baseEtag = ''): void {
    if (!mark?.key) return;
    this.guards.set(mark.key, { mark, baseEtag, at: this.now() });
  }

  release(markOrKey: Optimistic | string): void {
    const key = typeof markOrKey === 'string' ? markOrKey : markOrKey?.key;
    if (!key) return;
    const hit = this.guards.get(key);
    if (!hit) return;
    if (typeof markOrKey === 'string' || hit.mark === markOrKey) {
      this.guards.delete(key);
    }
  }

  clear(): void {
    this.guards.clear();
  }

  size(): number {
    return this.guards.size;
  }

  /** 将所有仍在有效期且尚未被新 ETag 覆盖的乐观补丁叠加到快照上 */
  apply(snap: SnapshotResponse, incomingEtag: string, isNotModified: boolean): SnapshotResponse {
    if (this.guards.size === 0) return snap;
    const t = this.now();
    const active: GuardEntry[] = [];
    for (const [k, entry] of this.guards) {
      if (t - entry.at > OPTIMISTIC_GUARD_TTL_MS) {
        this.guards.delete(k);
        continue;
      }
      // 仅当收到明确的新 ETag（且不是 304）时，说明服务端快照已推进，释放该条护栏
      if (!isNotModified && incomingEtag && entry.baseEtag && incomingEtag !== entry.baseEtag) {
        this.guards.delete(k);
        continue;
      }
      active.push(entry);
    }
    if (!active.length) return snap;

    let topics: SnapshotTopic[] = snap.topics;
    let questions: QuestionView[] = snap.questions;
    let topicsCopied = false;
    let changed = false;

    for (const { mark } of active) {
      if (mark.placed) {
        const idx = topics.findIndex((item: SnapshotTopic) => item.key === mark.key);
        if (idx >= 0 && topics[idx] !== mark.placed) {
          if (!topicsCopied) {
            topics = topics.slice();
            topicsCopied = true;
          }
          topics[idx] = mark.placed;
          changed = true;
        }
      }
      if (mark.removedQuestions?.length) {
        const dropTokens = new Set<string>(mark.removedQuestions.map((q: QuestionView) => q.token));
        const nextQ = questions.filter((q: QuestionView) => !dropTokens.has(q.token));
        if (nextQ.length !== questions.length) {
          questions = nextQ;
          changed = true;
        }
      }
    }

    return changed ? { ...snap, topics, questions } : snap;
  }
}

export const snapshotOptimisticGuard = new OptimisticGuardStore();
