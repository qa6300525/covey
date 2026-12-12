/**
 * 插件登录弹窗背后的那一次登录（纯逻辑，不依赖 React，单测直接驱动）：
 * - 弹窗打开期间只建一个 PluginAuthSession；父页面重渲染只经 setListener 换回调，不会重新发起登录；
 * - 每次发起登录带一个本地序号，回来的结果序号对不上就丢掉，旧请求的结果不会写进新一轮界面；
 * - 任何一步 15 秒拿不到回应就停下转圈，给出重试和看日志；
 * - 底层要好几份凭证时按顺序一步接一步走完；插件能直接沿用本机已有登录的那一步会立刻返回成功，弹窗自己往下走；
 * - 关弹窗时把没走完的那一步在后端取消（auth_cancel），不让会话挂到过期。
 */
import type { PluginAuthChallenge, PluginAuthErrorKind } from '@shared/api.interface';
import { PLUGIN_AUTH_ERROR_KINDS } from '@shared/api.interface';

export const AUTH_STALL_MS = 15_000;
const POLL_MIN_MS = 1500;
const START_TIMEOUT_MS = 25_000;
const POLL_TIMEOUT_MS = 15_000;
const SUBMIT_TIMEOUT_MS = 20_000;
const TERMINAL_STATUSES: ReadonlySet<string> = new Set(['expired', 'failed', 'blocked']);

export interface AuthOpResult {
  phase: string;
  data?: unknown;
  message?: string;
}

/** 发一条 plugin_op 并等回执；aborted() 为真时调用方已不关心结果 */
export type AuthSend = (payload: Record<string, unknown>, timeoutMs: number, aborted: () => boolean) => Promise<AuthOpResult>;

/** 要走的一步：对应插件声明的一份凭证（trackId 为空时是插件唯一的那份） */
export interface AuthStep {
  trackId?: string;
  label?: string;
}

export type AuthProblemKind = PluginAuthErrorKind | 'stalled' | 'locked' | 'unknown';

export interface AuthProblem {
  kind: AuthProblemKind;
  /** 一句话原因（中文） */
  title: string;
  /** 下一步怎么办 */
  hint: string;
  /** 原始错误，收进「查看详情」 */
  detail: string;
  retryLabel: string;
  showLogs: boolean;
  actionUrl?: string;
}

export type AuthPhase = 'preparing' | 'active' | 'submitting' | 'confirmed' | 'failed';

export interface AuthView {
  phase: AuthPhase;
  stepIndex: number;
  stepCount: number;
  step: AuthStep;
  challenge: PluginAuthChallenge | null;
  problem: AuthProblem | null;
  /** 提交验证码或表单没过时的一句话，留在当前这一步 */
  inlineError: string;
  /** 轮询网络抖动、正在自动重试 */
  jitter: boolean;
}

export interface AuthListener {
  onChange: (view: AuthView) => void;
  onDone: (account: string) => void;
}

const PROBLEM_WORDS: Record<AuthProblemKind, { title: string; hint: string; retry: string; logs: boolean }> = {
  network: { title: '本机连不上登录服务', hint: '检查网络后再试一次。', retry: '重试', logs: false },
  unavailable: { title: '登录服务暂时没回应', hint: '稍等再试；一直这样就看看插件日志。', retry: '重试', logs: true },
  tool_missing: { title: '登录要用的辅助工具没装好', hint: '插件日志里写了缺什么。', retry: '重试', logs: true },
  cancelled: { title: '你在手机上取消了登录', hint: '', retry: '重新开始', logs: false },
  expired: { title: '二维码或授权链接过期了', hint: '', retry: '重新获取', logs: false },
  policy_blocked: { title: '被安全策略拦下了', hint: '先按提示完成设备授权，再回来重试。', retry: '重试', logs: false },
  not_authorized: { title: '还没有授权', hint: '', retry: '去授权', logs: false },
  stalled: { title: '登录服务 15 秒没有回应', hint: '可能还在启动，过一会儿重试；一直这样就看看插件日志。', retry: '重试', logs: true },
  locked: { title: '验证码连续输错，已被锁定', hint: '稍等一会儿再重新开始。', retry: '重新开始', logs: false },
  unknown: { title: '登录没成功', hint: '', retry: '重试', logs: true },
};

/** 把插件给的失败（或操作本身没成的消息）说成一句中文原因和下一步；原文只放进 detail */
export function authProblemOf(challenge: PluginAuthChallenge | null, opMessage = ''): AuthProblem {
  const raw: string = challenge?.error_kind ?? '';
  let kind: AuthProblemKind = (PLUGIN_AUTH_ERROR_KINDS as readonly string[]).includes(raw) ? (raw as PluginAuthErrorKind) : 'unknown';
  if (kind === 'unknown' && challenge?.status === 'expired') kind = 'expired';
  if (kind === 'unknown' && (challenge?.status === 'blocked' || challenge?.error_code === 'verify_code_blocked')) kind = 'locked';
  const words = PROBLEM_WORDS[kind];
  const pluginWords: string = String(challenge?.message ?? '').trim();
  const out: AuthProblem = {
    kind,
    title: words.title,
    hint: pluginWords || words.hint,
    detail: String(challenge?.error || opMessage || '').trim(),
    retryLabel: words.retry,
    showLogs: words.logs,
  };
  if (kind === 'policy_blocked' && challenge?.verify_url) out.actionUrl = challenge.verify_url;
  return out;
}

export function stalledProblem(): AuthProblem {
  const words = PROBLEM_WORDS.stalled;
  return { kind: 'stalled', title: words.title, hint: words.hint, detail: '', retryLabel: words.retry, showLogs: true };
}

export class PluginAuthSession {
  private seq = 0;
  private stepIndex = 0;
  private sessionId = '';
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private stallTimer: ReturnType<typeof setTimeout> | null = null;
  private closed = false;
  private view: AuthView;
  private readonly pluginId: string;
  private readonly steps: readonly AuthStep[];
  private readonly send: AuthSend;
  private listener: AuthListener;

  constructor(pluginId: string, steps: readonly AuthStep[], send: AuthSend, listener: AuthListener) {
    this.pluginId = pluginId;
    this.steps = steps;
    this.send = send;
    this.listener = listener;
    this.view = {
      phase: 'preparing',
      stepIndex: 0,
      stepCount: Math.max(1, steps.length),
      step: steps[0] ?? {},
      challenge: null,
      problem: null,
      inlineError: '',
      jitter: false,
    };
  }

  /** 父页面重渲染时换上新的回调；不重新发起登录 */
  setListener(listener: AuthListener): void {
    this.listener = listener;
  }

  get current(): AuthView {
    return this.view;
  }

  /** 从当前这一步重新开始（首次打开、重试、刷新二维码都走这里） */
  start(): void {
    if (this.closed) return;
    this.seq += 1;
    const seq: number = this.seq;
    this.clearTimers();
    this.sessionId = '';
    const step: AuthStep = this.steps[this.stepIndex] ?? {};
    this.emit({ phase: 'preparing', step, stepIndex: this.stepIndex, challenge: null, problem: null, inlineError: '', jitter: false });
    this.armStall(seq);
    void this.send(this.payload('auth_start'), START_TIMEOUT_MS, () => this.stale(seq)).then((res: AuthOpResult) => {
      if (this.stale(seq)) return;
      if (res.phase !== 'done' || !res.data) {
        this.fail(authProblemOf(null, res.message || '拉起登录流程没成功'));
        return;
      }
      this.accept(seq, res.data as PluginAuthChallenge);
    });
  }

  /** 提交数字验证码或表单 */
  async submit(values: { pin?: string; fields?: Record<string, string> }): Promise<void> {
    if (this.closed || !this.sessionId || this.view.phase === 'submitting') return;
    const seq: number = this.seq;
    this.clearPoll();
    this.emit({ phase: 'submitting', inlineError: '' });
    this.armStall(seq);
    const res: AuthOpResult = await this.send(
      { ...this.payload('auth_submit'), session_id: this.sessionId, ...values },
      SUBMIT_TIMEOUT_MS,
      () => this.stale(seq),
    );
    if (this.stale(seq)) return;
    if (res.phase !== 'done' || !res.data) {
      this.clearStall();
      this.emit({ phase: 'active', inlineError: res.message || '提交没通过，请检查填写内容' });
      return;
    }
    const next = res.data as PluginAuthChallenge;
    this.accept(seq, next);
    if (next.error && this.view.phase === 'active') this.emit({ inlineError: next.error });
  }

  /** 外部校验做完后立刻查一次，不等下一轮轮询 */
  checkNow(): void {
    if (this.closed || !this.sessionId) return;
    this.clearPoll();
    this.schedulePoll(this.seq, 0);
  }

  /** 关弹窗：停掉一切，没走完的那一步在后端取消 */
  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.seq += 1;
    this.clearTimers();
    const ch: PluginAuthChallenge | null = this.view.challenge;
    const finished: boolean = this.view.phase === 'confirmed' || Boolean(ch && TERMINAL_STATUSES.has(ch.status) && this.view.phase === 'failed');
    if (finished) return;
    const target: Record<string, unknown> = this.sessionId
      ? { ...this.payload('auth_cancel'), session_id: this.sessionId }
      : this.payload('auth_cancel');
    void this.send(target, 5000, () => false);
  }

  private payload(action: string): Record<string, unknown> {
    const trackId: string | undefined = this.steps[this.stepIndex]?.trackId;
    return { action, plugin_id: this.pluginId, ...(trackId ? { track_id: trackId } : {}) };
  }

  private stale(seq: number): boolean {
    return this.closed || seq !== this.seq;
  }

  private accept(seq: number, next: PluginAuthChallenge): void {
    this.clearStall();
    if (next.session_id) this.sessionId = next.session_id;
    if (next.done || next.status === 'confirmed') {
      this.stepDone(next.account ?? '');
      return;
    }
    if (TERMINAL_STATUSES.has(next.status)) {
      this.clearPoll();
      this.emit({ phase: 'failed', challenge: next, problem: authProblemOf(next), jitter: false });
      return;
    }
    this.emit({ phase: 'active', challenge: next, problem: null, jitter: false });
    const waitsOnInput: boolean = next.kind === 'fields';
    if (!waitsOnInput) this.schedulePoll(seq, next.interval_ms ?? 2000);
  }

  private stepDone(account: string): void {
    this.clearTimers();
    if (this.stepIndex + 1 < this.steps.length) {
      this.stepIndex += 1;
      this.start();
      return;
    }
    this.emit({ phase: 'confirmed', problem: null, jitter: false });
    this.listener.onDone(account);
  }

  private schedulePoll(seq: number, intervalMs: number): void {
    this.clearPoll();
    const waitMs: number = intervalMs <= 0 ? 0 : Math.max(POLL_MIN_MS, Math.round(intervalMs));
    this.pollTimer = setTimeout(() => {
      this.pollTimer = null;
      if (this.stale(seq)) return;
      this.armStall(seq);
      void this.send({ ...this.payload('auth_poll'), session_id: this.sessionId }, POLL_TIMEOUT_MS, () => this.stale(seq))
        .then((res: AuthOpResult) => {
          if (this.stale(seq) || this.view.phase === 'failed') return;
          if (res.phase !== 'done' || !res.data) {
            this.emit({ jitter: true });
            this.schedulePoll(seq, intervalMs || 2000);
            return;
          }
          this.accept(seq, res.data as PluginAuthChallenge);
        });
    }, waitMs);
  }

  /** 从这一刻起 15 秒还没有任何回应就停下来；已经在计时就不重计 */
  private armStall(seq: number): void {
    if (this.stallTimer) return;
    this.stallTimer = setTimeout(() => {
      this.stallTimer = null;
      if (this.stale(seq)) return;
      this.clearPoll();
      this.fail(stalledProblem());
    }, AUTH_STALL_MS);
  }

  private fail(problem: AuthProblem): void {
    this.clearTimers();
    this.emit({ phase: 'failed', problem, jitter: false });
  }

  private clearPoll(): void {
    if (this.pollTimer) clearTimeout(this.pollTimer);
    this.pollTimer = null;
  }

  private clearStall(): void {
    if (this.stallTimer) clearTimeout(this.stallTimer);
    this.stallTimer = null;
  }

  private clearTimers(): void {
    this.clearPoll();
    this.clearStall();
  }

  private emit(patch: Partial<AuthView>): void {
    this.view = { ...this.view, ...patch, stepCount: Math.max(1, this.steps.length) };
    this.listener.onChange(this.view);
  }
}

/** 详情页那一行账号的样子：几份凭证合成一句状态，加上登录弹窗该按顺序走哪几步 */
export interface AccountSummary {
  tone: 'done' | 'wait' | 'fail' | 'stop';
  state: string;
  hint: string;
  account: string;
  loginLabel: string;
  canLogin: boolean;
  canLogout: boolean;
  /** 点登录时依次要走的步骤 */
  steps: AuthStep[];
}

interface TrackLike {
  track_id: string;
  label: string;
  state: string;
  optional?: boolean;
  account?: string;
  hint?: string;
  login_label?: string;
  can_login: boolean;
  can_logout: boolean;
}

export function accountSummaryOf(tracks: readonly TrackLike[]): AccountSummary {
  const needed: readonly TrackLike[] = tracks.filter((t) => !t.optional).length ? tracks.filter((t) => !t.optional) : tracks;
  const account: string = tracks.find((t) => t.account)?.account ?? '';
  const broken: TrackLike | undefined = tracks.find((t) => t.state === 'expired' || t.state === 'error');
  const missing: TrackLike[] = needed.filter((t) => t.state !== 'signed_in');
  const loginable: TrackLike[] = tracks.filter((t) => t.can_login);
  const allIn: boolean = missing.length === 0 && !broken;
  const toStep = (t: TrackLike): AuthStep => ({ trackId: t.track_id, label: t.label });
  // 没登全时只走缺的那几步；都在时「重新登录」把能登录的每一步走一遍（能沿用本机登录的插件会自己秒过）
  const steps: AuthStep[] = allIn
    ? loginable.map(toStep)
    : loginable.filter((t) => t.state !== 'signed_in').map(toStep);
  const single: TrackLike | undefined = tracks.length === 1 ? tracks[0] : undefined;
  const loginLabel: string = allIn ? '重新登录' : (single?.login_label || '登录');
  const canLogout: boolean = tracks.some((t) => t.can_logout && t.state === 'signed_in');
  if (broken) {
    return {
      tone: 'wait',
      state: broken.state === 'expired' ? '登录已过期' : '登录出错',
      hint: broken.hint || '重新登录一下就好',
      account, loginLabel: '重新登录', canLogin: steps.length > 0, canLogout, steps,
    };
  }
  if (allIn) {
    return {
      tone: 'done',
      state: account ? `已登录 · ${account}` : '已登录',
      hint: '',
      account, loginLabel, canLogin: steps.length > 0, canLogout, steps,
    };
  }
  const anyIn: boolean = tracks.some((t) => t.state === 'signed_in');
  const firstMissing: TrackLike = missing[0];
  return {
    tone: anyIn ? 'wait' : 'stop',
    state: anyIn ? '登录还差一步' : '未登录',
    hint: anyIn ? (firstMissing.hint || '点登录补齐') : (single?.hint || ''),
    account, loginLabel, canLogin: steps.length > 0, canLogout, steps,
  };
}
