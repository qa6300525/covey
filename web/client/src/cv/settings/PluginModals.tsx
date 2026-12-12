/**
 * 插件中心统一弹窗组：
 * 1. PluginPreviewModal：安装或更新前先预检，确认时只写几句人话（能力、联网、新增权限、非官方风险要勾“我知道了”），哈希照校验不显示，进度只写在一行里；
 * 2. PluginAuthDialog：统一登录（扫码 + 12 倍 PNG 保存、六位数字验证码、设备授权链接二维码、外部校验），几份凭证按顺序一次走完，
 *    会话逻辑在 ../pluginAuth.ts（父页面重渲染不重新发起、15 秒没回应停下、关弹窗取消后端会话）；
 * 3. PluginSecretModal：写后不回显密钥弹窗（恒空输入 + 两步清除）。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Copy,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  Lock,
  RefreshCw,
  X,
} from 'lucide-react';
import type {
  PluginActiveOp,
  PluginAuthChallenge,
  PluginAuthField,
  PluginPreviewResult,
  PluginSecretMeta,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from '../m/Sheet';
import { toast } from 'sonner';
import {
  formatPluginPublisher,
  formatPluginVersion,
  plainPermissionLines,
  qrPngBytes,
  qrPngDataUrl,
  savePngFile,
  safeHttpsUrl,
} from '../plugins';
import { PluginAuthSession, type AuthProblem, type AuthSend, type AuthStep, type AuthView } from '../pluginAuth';
import { sendOp } from '../sendOp';

function formatCountdown(sec: number): string {
  const s: number = Math.max(0, Math.floor(sec));
  const m: number = Math.floor(s / 60);
  const r: number = s % 60;
  return `${m}:${String(r).padStart(2, '0')}`;
}


/* ==================== 1. 安装 / 升级两段式预检 + 6 步进度弹窗 ==================== */

export const PluginPreviewModal: React.FC<{
  open: boolean;
  mode: 'install' | 'upgrade';
  pluginId: string;
  pluginName: string;
  currentVersion?: string;
  targetVersion?: string;
  marketId?: string;
  activeOp?: PluginActiveOp;
  onClose: () => void;
  onCommittedDone: (info: { pluginId: string; openAuth: boolean }) => void;
}> = ({
  open,
  mode,
  pluginId,
  pluginName,
  currentVersion,
  targetVersion,
  marketId,
  activeOp,
  onClose,
  onCommittedDone,
}) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [stage, setStage] = useState<'loading' | 'confirm' | 'progress' | 'error'>('loading');
  const [preview, setPreview] = useState<PluginPreviewResult | null>(null);
  const [err, setErr] = useState<string>('');
  const [riskChecked, setRiskChecked] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [opRunId, setOpRunId] = useState<string>('');
  const [nowSec, setNowSec] = useState<number>(() => Math.floor(Date.now() / 1000));
  const previewRef = useRef<PluginPreviewResult | null>(null);
  const handledRunRef = useRef<string>('');
  const previewSeqRef = useRef<number>(0);

  const runPreview = useCallback(async (): Promise<void> => {
    previewSeqRef.current += 1;
    const seq: number = previewSeqRef.current;
    setStage('loading');
    setErr('');
    setRiskChecked(false);
    setPreview(null);
    previewRef.current = null;
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'preview',
          plugin_id: pluginId,
          ...(marketId ? { market_id: marketId } : {}),
          ...(targetVersion ? { version: targetVersion } : {}),
        },
      },
      qc,
      undefined,
      undefined,
      30_000,
    );
    // 只认最后一次预检的回执：重新预检或关掉再开时，前一次晚到的结果不能覆盖当前画面
    if (seq !== previewSeqRef.current) return;
    if (res.phase !== 'done' || !res.data) {
      setErr(res.message || '预检没通过，请稍后再试');
      setStage('error');
      return;
    }
    const data = res.data as Partial<PluginPreviewResult>;
    if (!data.preview_id) {
      setErr('预检回执缺少有效信息，请重试');
      setStage('error');
      return;
    }
    const normalized: PluginPreviewResult = {
      ...(data as PluginPreviewResult),
      permissions: Array.isArray(data.permissions) ? data.permissions : [],
      added_permissions: Array.isArray(data.added_permissions) ? data.added_permissions : undefined,
      warnings: Array.isArray(data.warnings) ? data.warnings : undefined,
    };
    previewRef.current = normalized;
    setPreview(normalized);
    setNowSec(Math.floor(Date.now() / 1000));
    setStage('confirm');
  }, [pluginId, marketId, targetVersion, qc]);

  // 只在弹窗打开或目标插件、版本、来源变化时预检一次；父页轮询重渲染和点“确认安装”都不重跑
  useEffect(() => {
    if (!open) return;
    setOpRunId('');
    handledRunRef.current = '';
    void runPreview();
  }, [open, runPreview]);

  useEffect(() => {
    if (!open || stage !== 'confirm' || !preview?.expires_at) return undefined;
    const id: number = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [open, stage, preview?.expires_at]);

  // 监听正在进行的安装/升级操作，落定后收口并按 op.next === 'auth' 衔接登录
  const liveOp: PluginActiveOp | undefined = useMemo(() => {
    if (!activeOp) return undefined;
    if (opRunId && activeOp.op_run_id !== opRunId && activeOp.plugin_id !== pluginId) return undefined;
    return activeOp;
  }, [activeOp, opRunId, pluginId]);

  useEffect(() => {
    if (stage !== 'progress' || !liveOp) return;
    if (liveOp.state === 'succeeded' && handledRunRef.current !== liveOp.op_run_id) {
      handledRunRef.current = liveOp.op_run_id;
      toast.success(mode === 'upgrade' ? `已升级 ${pluginName}` : `已安装 ${pluginName}`);
      onCommittedDone({ pluginId, openAuth: liveOp.next === 'auth' });
    }
  }, [stage, liveOp, mode, pluginId, pluginName, onCommittedDone]);

  const cancelAndClose = (): void => {
    const prev: PluginPreviewResult | null = previewRef.current;
    if (stage === 'confirm' && prev?.preview_id) {
      void sendOp(
        {
          op_id: newOpId(),
          kind: 'plugin_op',
          payload: { action: 'preview_cancel', preview_id: prev.preview_id, plugin_id: pluginId },
        },
        qc,
      );
    }
    onClose();
  };

  const commitInstall = async (): Promise<void> => {
    if (!preview || submitting) return;
    setSubmitting(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: mode,
          plugin_id: pluginId,
          preview_id: preview.preview_id,
          permissions_digest: preview.permissions_digest,
          ...(preview.unofficial_risk ? { accept_unofficial_risk: riskChecked } : {}),
        },
      },
      qc,
      undefined,
      undefined,
      30_000,
    );
    setSubmitting(false);
    if (res.phase !== 'done') {
      setErr(res.message || '安装请求没受理，请重试');
      return;
    }
    const payload = res.data as { op_run_id?: string; next?: 'auth' } | undefined;
    setOpRunId(payload?.op_run_id ?? '');
    setStage('progress');
  };

  if (!open) return null;

  const leftSec: number = preview?.expires_at ? Math.max(0, preview.expires_at - nowSec) : 600;
  const expired: boolean = Boolean(preview?.expires_at && leftSec <= 0);
  const needsRiskAck: boolean = Boolean(preview?.unofficial_risk);
  const hasAddedPerms: boolean = Boolean(preview?.added_permissions?.length);
  const versionLine: string = mode === 'upgrade' && currentVersion && preview?.version
    ? `${formatPluginVersion(currentVersion)} → ${formatPluginVersion(preview.version)}`
    : preview?.version
      ? formatPluginVersion(preview.version)
      : targetVersion
        ? formatPluginVersion(targetVersion)
        : '';

  const fallbackSteps: PluginActiveOp['steps'] = [
    { key: 'download', state: 'running' },
    { key: 'verify', state: 'pending' },
    { key: 'unpack', state: 'pending' },
    { key: 'check', state: 'pending' },
    { key: 'install', state: 'pending' },
    { key: 'start', state: 'pending' },
  ];
  const progressSteps = liveOp?.steps?.length ? liveOp.steps : fallbackSteps;
  const doneCount: number = progressSteps.filter((s) => s.state === 'done' || s.state === 'skipped').length;
  const pct: number = Math.round((doneCount / Math.max(1, progressSteps.length)) * 100);

  const previewTitle: string = mode === 'upgrade' ? `更新${pluginName}` : `安装${pluginName}`;
  const previewSub: string = [preview?.publisher ? formatPluginPublisher(preview.publisher) : preview?.source_name, versionLine].filter(Boolean).join(' · ');
  const previewBody = (
    <div className="plg-modal-bd">
      {stage === 'loading' ? (
        <div className="plg-center-box" role="status">
          <Loader2 className="plg-spin" aria-hidden="true" />
          <span>正在准备…</span>
        </div>
      ) : stage === 'error' ? (
        <div className="plg-notice fail" role="alert">
          <AlertTriangle aria-hidden="true" />
          <span>{err}</span>
        </div>
      ) : stage === 'confirm' && preview ? (
        <>
          {preview.rename_from ? (
            <div className="plg-notice warn" data-testid="preview-rename-warn">
              <AlertTriangle aria-hidden="true" />
              <span>插件改了标识：<code className="mono">{preview.rename_from}</code> → <code className="mono">{pluginId}</code>，确认来源可信再装。</span>
            </div>
          ) : null}

          {hasAddedPerms ? (
            <div className="plg-warn-card" data-testid="preview-added-perms">
              <div className="plg-warn-card-h">新版本要多给这些权限</div>
              <ul className="plg-plain-list">
                {(preview.added_permissions ?? []).map((p) => <li key={p.key}>{p.title}：{p.detail}</li>)}
              </ul>
            </div>
          ) : null}

          {(() => {
            const plain = plainPermissionLines(preview.permissions);
            return (
              <div data-testid="preview-permissions">
                {plain.lines.length ? (
                  <ul className="plg-plain-list">{plain.lines.map((t: string) => <li key={t}>{t}</li>)}</ul>
                ) : (
                  <p className="plg-plain-note">{preview.manifest_summary || '不用额外的网络或系统权限'}</p>
                )}
                {plain.network ? <p className="plg-plain-note">联网：{plain.network}</p> : null}
              </div>
            );
          })()}

          {preview.unofficial_risk ? (
            <div className="plg-risk-card" data-testid="preview-unofficial-risk">
              <p>{preview.unofficial_risk}</p>
              <label className="plg-check-row">
                <input
                  type="checkbox"
                  checked={riskChecked}
                  onChange={(e: React.ChangeEvent<HTMLInputElement>) => setRiskChecked(e.target.checked)}
                />
                <span>我知道了</span>
              </label>
            </div>
          ) : null}

          {preview.warnings?.length ? <p className="plg-plain-note">{preview.warnings.join('；')}</p> : null}

          {expired ? (
            <div className="plg-notice neutral" role="status">
              <span>等得有点久，重新检查一下再装</span>
            </div>
          ) : null}

          {err ? (
            <div className="plg-notice fail" role="alert">
              <span>{err}</span>
            </div>
          ) : null}
        </>
      ) : (
        <div data-testid="plugin-install-progress" className="plg-op-line">
          {liveOp?.state === 'failed' ? (
            <span className="plg-op-fail">没装上：{progressSteps.find((st) => st.state === 'failed')?.error || '中途出错了'}。什么都没改，可以重试</span>
          ) : liveOp?.state === 'canceled' ? (
            <span>已取消</span>
          ) : (
            <>
              <Loader2 className="plg-spin" aria-hidden="true" />
              <span>{mode === 'upgrade' ? '更新中…' : '安装中…'}</span>
              <span className="plg-op-bar"><i style={{ width: `${pct}%` }} /></span>
            </>
          )}
        </div>
      )}
    </div>
  );
  const previewFooter = (
    <footer className="plg-modal-ft pri-first">
      {stage === 'error' ? (
        <>
          <button type="button" className="btn pri" onClick={() => void runPreview()}>重试</button>
          <button type="button" className="btn" onClick={onClose}>关闭</button>
        </>
      ) : stage === 'confirm' ? (
        <>
          {expired ? (
            <button type="button" className="btn pri" onClick={() => void runPreview()}>重新检查</button>
          ) : (
            <button
              type="button"
              className="btn pri"
              disabled={submitting || (needsRiskAck && !riskChecked)}
              data-testid="plugin-preview-confirm"
              onClick={() => void commitInstall()}
            >
              {submitting
                ? (mode === 'upgrade' ? '更新中…' : '安装中…')
                : mode === 'upgrade' && hasAddedPerms
                  ? '同意并更新'
                  : mode === 'upgrade'
                    ? '更新'
                    : '安装'}
            </button>
          )}
          <button type="button" className="btn" disabled={submitting} onClick={cancelAndClose}>取消</button>
        </>
      ) : stage === 'progress' ? (
        liveOp?.state === 'failed' ? (
          <>
            <button type="button" className="btn pri" onClick={() => void runPreview()}>重试</button>
            <button type="button" className="btn" onClick={onClose}>关闭</button>
          </>
        ) : (
          <button type="button" className="btn" onClick={onClose}>后台继续</button>
        )
      ) : (
        <button type="button" className="btn" onClick={onClose}>取消</button>
      )}
    </footer>
  );

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open={open} onClose={cancelAndClose} />
        <Dialog
          open={open}
          disablePointerDismissal={submitting}
          onOpenChange={(next: boolean) => {
            if (!next && !submitting) cancelAndClose();
          }}
        >
          <DialogContent
            hideHeader
            noPadding
            size="md"
            title={previewTitle}
            aria-label={mode === 'upgrade' ? `升级 ${pluginName}` : `安装 ${pluginName}`}
            data-testid="plugin-preview-modal"
            className="plg-modal"
          >
            <header className="plg-modal-hd">
              <div>
                <h3>{previewTitle}</h3>
                <p>{previewSub}</p>
              </div>
              <button type="button" className="plg-ico-close" aria-label="关闭" onClick={cancelAndClose}>
                <X aria-hidden="true" />
              </button>
            </header>
            {previewBody}
            {previewFooter}
          </DialogContent>
        </Dialog>
      </>
    );
  }

  return (
    <Sheet open={open} onClose={() => { if (!submitting) cancelAndClose(); }} closeOnEscape={!submitting} title={previewTitle} className="plg-sheet">
      <div className="plg-sheet-inner" data-testid="plugin-preview-modal">
        {previewSub ? <p className="plg-sheet-sub">{previewSub}</p> : null}
        {previewBody}
        {previewFooter}
      </div>
    </Sheet>
  );
};

/* ==================== 2. 统一登录弹窗：扫码 / 数字验证码 / 设备授权 / 外部校验，几份凭证一次走完 ==================== */

const AUTH_PROBLEM_TESTID = 'auth-problem';

export const PluginAuthDialog: React.FC<{
  open: boolean;
  pluginId: string;
  pluginName: string;
  /** 按顺序要走的几步（插件声明的几份凭证）；空数组时走插件唯一的那份 */
  steps: readonly AuthStep[];
  /** 清单声明了数字验证码步骤时，扫码页上画“扫码 › 验证码”两步条 */
  supportsPin?: boolean;
  onClose: () => void;
  onSuccess: (account?: string) => void;
  onOpenLogs?: () => void;
}> = ({ open, pluginId, pluginName, steps, supportsPin = false, onClose, onSuccess, onOpenLogs }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [view, setView] = useState<AuthView | null>(null);
  const [pinDigits, setPinDigits] = useState<string[]>(['', '', '', '', '', '']);
  const [fieldVals, setFieldVals] = useState<Record<string, string>>({});
  const [nowSec, setNowSec] = useState<number>(() => Math.floor(Date.now() / 1000));
  const pinRefs = useRef<Array<HTMLInputElement | null>>([]);
  const sessionRef = useRef<PluginAuthSession | null>(null);

  // 父页面每次渲染都会传新的回调：只放进 ref，effect 不依赖它们，否则一刷新就作废手上的登录重新发起
  const latest = useRef({ onClose, onSuccess, pluginName, qc, steps });
  latest.current = { onClose, onSuccess, pluginName, qc, steps };
  const stepsKey: string = steps.map((st: AuthStep) => st.trackId ?? '').join(',');

  useEffect(() => {
    if (!open) return undefined;
    const send: AuthSend = (payload, timeoutMs, aborted) => sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload },
      latest.current.qc,
      undefined,
      aborted,
      timeoutMs,
    );
    const session = new PluginAuthSession(pluginId, latest.current.steps.length ? latest.current.steps : [{}], send, {
      onChange: setView,
      onDone: (account: string) => {
        toast.success(account ? `已登录：${account}` : `${latest.current.pluginName} 已登录`);
        latest.current.onSuccess(account || undefined);
      },
    });
    sessionRef.current = session;
    setPinDigits(['', '', '', '', '', '']);
    setFieldVals({});
    session.start();
    return () => {
      session.close();
      sessionRef.current = null;
      setView(null);
    };
  }, [open, pluginId, stepsKey]);

  const challenge: PluginAuthChallenge | null = view?.challenge ?? null;

  useEffect(() => {
    if (!open || !challenge?.expires_at) return undefined;
    const id: number = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [open, challenge?.expires_at]);

  const isPinStep: boolean = Boolean(
    challenge && (challenge.status === 'need_verifycode' || (challenge.kind === 'fields' && challenge.mode === 'pin')),
  );

  useEffect(() => {
    if (isPinStep) {
      window.setTimeout(() => pinRefs.current[0]?.focus(), 40);
    }
  }, [isPinStep]);

  const restart = (): void => {
    setPinDigits(['', '', '', '', '', '']);
    setFieldVals({});
    sessionRef.current?.start();
  };

  const handlePinChange = (index: number, raw: string): void => {
    const digits: string = raw.replace(/\D/gu, '');
    if (!digits) {
      setPinDigits((prev: string[]) => prev.map((d: string, i: number) => (i === index ? '' : d)));
      return;
    }
    if (digits.length > 1) {
      const next: string[] = [...pinDigits];
      for (let i = 0; i < digits.length && index + i < 6; i += 1) {
        next[index + i] = digits[i];
      }
      setPinDigits(next);
      const focusIdx: number = Math.min(5, index + digits.length);
      pinRefs.current[focusIdx]?.focus();
      return;
    }
    const next: string[] = pinDigits.map((d: string, i: number) => (i === index ? digits : d));
    setPinDigits(next);
    if (index < 5) pinRefs.current[index + 1]?.focus();
  };

  const handlePinKeyDown = (index: number, e: React.KeyboardEvent<HTMLInputElement>): void => {
    if (e.key === 'Backspace' && !pinDigits[index] && index > 0) {
      pinRefs.current[index - 1]?.focus();
    } else if (e.key === 'ArrowLeft' && index > 0) {
      pinRefs.current[index - 1]?.focus();
    } else if (e.key === 'ArrowRight' && index < 5) {
      pinRefs.current[index + 1]?.focus();
    }
  };

  const saveQrPng = (): void => {
    if (!challenge?.qr?.rows?.length) return;
    void savePngFile(qrPngBytes(challenge.qr.rows, 12, 2), `${pluginName}-登录二维码.png`, desktop).then((outcome) => {
      if (outcome === 'downloaded') toast.success('二维码图片已下载');
      else if (outcome === 'manual') toast('长按上方二维码即可保存图片或直接识别');
    });
  };

  const copyText = (text: string, done: string): void => {
    void navigator.clipboard.writeText(text).then(
      () => toast.success(done),
      () => toast.error('复制没成功'),
    );
  };

  const qrSrc: string | null = useMemo(() => (challenge?.qr?.rows?.length ? qrPngDataUrl(challenge.qr.rows, 12, 2) : null), [challenge?.qr?.rows]);

  if (!open) return null;

  const phase = view?.phase ?? 'preparing';
  const problem: AuthProblem | null = view?.problem ?? null;
  const submitting: boolean = phase === 'submitting';
  const pinCode: string = pinDigits.join('');
  const leftSec: number = challenge?.expires_at ? Math.max(0, challenge.expires_at - nowSec) : 0;
  const deviceHref: string | null = safeHttpsUrl(challenge?.device_code?.verify_url);
  const verifyHref: string | null = safeHttpsUrl(challenge?.verify_url);
  const problemHref: string | null = safeHttpsUrl(problem?.actionUrl);
  const isErr14: boolean = phase === 'failed' && challenge?.error_code === '-14';
  const isQr: boolean = Boolean(challenge && challenge.kind === 'qr' && !isPinStep && phase !== 'failed');
  const showPinStepper: boolean = supportsPin && (isQr || isPinStep) && phase !== 'failed';
  const stepCount: number = view?.stepCount ?? Math.max(1, steps.length);
  const stepIndex: number = view?.stepIndex ?? 0;
  const stepTitle: string = challenge?.title || view?.step.label || '';
  const subtitle: string = stepCount > 1
    ? `第 ${stepIndex + 1} 步，共 ${stepCount} 步${stepTitle ? ` · ${stepTitle}` : ''}`
    : (challenge?.title || (challenge?.kind === 'device_code' ? '在浏览器里点一下授权' : '用手机扫码或按步骤登录'));
  const countdown: React.ReactNode = challenge?.expires_at ? (
    <div className="plg-auth-hint">
      有效期剩余 {formatCountdown(leftSec)}
    </div>
  ) : null;

  let body: React.ReactNode;
  if (phase === 'preparing') {
    body = (
      <div className="plg-center-box" role="status">
        <Loader2 className="plg-spin" aria-hidden="true" />
        <span>{stepCount > 1 && stepIndex > 0 ? '上一步好了，正在接着准备下一步…' : '正在准备登录…'}</span>
      </div>
    );
  } else if (isErr14) {
    body = (
      <div className="plg-notice warn" role="alert" data-testid="auth-session-replaced">
        <AlertTriangle aria-hidden="true" />
        <span>
          登录被别的设备顶掉了，或在手机上取消了授权。设置都还在，重新扫码就好。
        </span>
      </div>
    );
  } else if (phase === 'failed' && problem) {
    body = (
      <div className="plg-auth-problem-wrap">
        <div className={`plg-notice ${problem.kind === 'locked' ? 'fail' : 'warn'}`} role="alert" data-testid={AUTH_PROBLEM_TESTID} data-kind={problem.kind}>
          {problem.kind === 'locked' ? <Lock aria-hidden="true" /> : <AlertTriangle aria-hidden="true" />}
          <div className="plg-auth-problem">
            <strong>{problem.title}</strong>
            {problem.hint ? <span>{problem.hint}</span> : null}
          </div>
        </div>
        {problem.detail ? (
          <details className="plg-auth-detail" data-testid="auth-problem-detail">
            <summary>查看详情</summary>
            <pre className="mono">{problem.detail}</pre>
          </details>
        ) : null}
      </div>
    );
  } else if (isPinStep) {
    body = (
      <div className="plg-pin-box" data-testid="auth-pin-step">
        <p className="plg-auth-desc">
          {challenge?.message || '请输入手机上显示的 6 位数字验证码'}
        </p>
        <div className="plg-pin-row" role="group" aria-label="6 位数字验证码">
          {pinDigits.map((digit: string, idx: number) => (
            <input
              key={idx}
              ref={(el: HTMLInputElement | null) => { pinRefs.current[idx] = el; }}
              type="text"
              inputMode="numeric"
              autoComplete={idx === 0 ? 'one-time-code' : 'off'}
              maxLength={6}
              className="plg-pin-cell"
              aria-label={`验证码第 ${idx + 1} 位`}
              data-testid={`auth-pin-cell-${idx}`}
              value={digit}
              disabled={submitting}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => handlePinChange(idx, e.target.value)}
              onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => handlePinKeyDown(idx, e)}
            />
          ))}
        </div>
        {typeof challenge?.remaining_attempts === 'number' ? (
          <p className="plg-auth-hint">还可尝试 {challenge.remaining_attempts} 次</p>
        ) : null}
        {view?.inlineError ? <div className="plg-notice fail" role="alert"><span>{view.inlineError}</span></div> : null}
      </div>
    );
  } else if ((isQr || challenge?.kind === 'device_code') && qrSrc) {
    const isDevice: boolean = challenge?.kind === 'device_code';
    body = (
      <div className="plg-qr-wrap" data-testid={isDevice ? 'auth-device-step' : 'auth-qr-step'}>
        <div className="plg-qr-box">
          {/* 真 PNG 图片：手机上长按能存进相册或直接识别二维码 */}
          <img src={qrSrc} alt={isDevice ? '授权链接二维码' : '登录二维码'} data-testid="auth-qr-img" />
        </div>
        {isDevice ? (
          <>
            <p className="plg-auth-status">
              {challenge?.external_hint || challenge?.message || '用手机扫码，或在这台电脑的浏览器里打开授权页，点一下同意'}
            </p>
            {challenge?.device_code?.user_code ? (
              <div className="plg-device-code">
                <span>授权码</span>
                <code className="mono">{challenge.device_code.user_code}</code>
                <button type="button" className="btn sm" onClick={() => copyText(challenge.device_code?.user_code ?? '', '已复制授权码')}>
                  <Copy aria-hidden="true" />
                  <span>复制</span>
                </button>
              </div>
            ) : null}
            {countdown}
            <div className="plg-qr-actions">
              {deviceHref ? (
                <a href={deviceHref} target="_blank" rel="noopener noreferrer" className="btn sm pri" data-testid="auth-device-open">
                  <ExternalLink aria-hidden="true" />
                  <span>在浏览器打开</span>
                </a>
              ) : null}
              {deviceHref ? (
                <button type="button" className="btn sm" onClick={() => copyText(deviceHref, '已复制授权链接')}>
                  <Copy aria-hidden="true" />
                  <span>复制链接</span>
                </button>
              ) : null}
            </div>
          </>
        ) : (
          <>
            <div className={`plg-auth-status${challenge?.status === 'scanned' ? ' ok' : ''}`}>
              {challenge?.status === 'scanned' ? (
                <>
                  <CheckCircle2 aria-hidden="true" />
                  <span>手机已扫码，请在手机上点确认</span>
                </>
              ) : (
                <span>{challenge?.message || '请用手机扫描上方二维码'}</span>
              )}
            </div>
            {countdown}
            <div className="plg-qr-actions">
              <button type="button" className="btn sm" data-testid="auth-save-png" onClick={saveQrPng}>
                <Download aria-hidden="true" />
                <span>保存二维码</span>
              </button>
              <button type="button" className="btn sm" onClick={restart}>
                <RefreshCw aria-hidden="true" />
                <span>刷新</span>
              </button>
            </div>
          </>
        )}
      </div>
    );
  } else if (challenge?.kind === 'external_verify') {
    body = (
      <div className="plg-device-box">
        <p className="plg-auth-desc">{challenge.external_hint || challenge.message || '请在个人设备上完成安全校验后点下方按钮继续'}</p>
        {verifyHref ? (
          <a href={verifyHref} target="_blank" rel="noopener noreferrer" className="btn">
            <span>打开校验页面</span>
            <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
      </div>
    );
  } else if (challenge?.kind === 'fields') {
    body = (
      <form
        id="plg-auth-fields-form"
        className="plg-fields-form"
        onSubmit={(e: React.FormEvent) => {
          e.preventDefault();
          void sessionRef.current?.submit({ fields: fieldVals });
        }}
      >
        {challenge.message ? <p className="plg-auth-desc">{challenge.message}</p> : null}
        {(challenge.fields ?? []).map((f: PluginAuthField) => (
          <label key={f.name} className="plg-field-lbl">
            <span>{f.label}</span>
            <input
              type={f.kind === 'password' ? 'password' : 'text'}
              className="plg-input full"
              placeholder={f.placeholder}
              required={f.required}
              value={fieldVals[f.name] ?? ''}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) =>
                setFieldVals((prev) => ({ ...prev, [f.name]: e.target.value }))
              }
            />
          </label>
        ))}
        {view?.inlineError ? <div className="plg-notice fail" role="alert"><span>{view.inlineError}</span></div> : null}
      </form>
    );
  } else {
    body = (
      <div className="plg-notice neutral">
        <span>{challenge?.message || '等待手机端确认…'}</span>
      </div>
    );
  }

  let footer: React.ReactNode;
  if (phase === 'failed') {
    footer = (
      <>
        <button type="button" className="btn" onClick={onClose}>关闭</button>
        {problem?.showLogs && onOpenLogs ? (
          <button type="button" className="btn" data-testid="auth-open-logs" onClick={onOpenLogs}>查看日志</button>
        ) : null}
        {problemHref ? (
          <a href={problemHref} target="_blank" rel="noopener noreferrer" className="btn">
            <span>打开授权页</span>
            <ExternalLink aria-hidden="true" />
          </a>
        ) : null}
        <button type="button" className="btn pri" data-testid="auth-retry" onClick={restart}>
          {isErr14 ? '重新扫码' : (problem?.retryLabel || '重试')}
        </button>
      </>
    );
  } else if (isPinStep) {
    footer = (
      <>
        <button type="button" className="btn" disabled={submitting} onClick={restart}>
          重新扫码
        </button>
        <button
          type="button"
          className="btn pri"
          disabled={submitting || pinCode.length < 6}
          data-testid="auth-pin-submit"
          onClick={() => void sessionRef.current?.submit({ pin: pinCode })}
        >
          {submitting ? '核验中…' : '提交验证码'}
        </button>
      </>
    );
  } else if (challenge?.kind === 'fields') {
    footer = (
      <>
        <button type="button" className="btn" onClick={onClose}>取消</button>
        <button type="submit" form="plg-auth-fields-form" className="btn pri" disabled={submitting}>
          {submitting ? '提交中…' : '提交登录'}
        </button>
      </>
    );
  } else if (challenge?.kind === 'external_verify') {
    footer = (
      <>
        <button type="button" className="btn" onClick={onClose}>取消</button>
        <button type="button" className="btn pri" onClick={() => sessionRef.current?.checkNow()}>
          我已做完校验
        </button>
      </>
    );
  } else {
    footer = <button type="button" className="btn" onClick={onClose}>取消</button>;
  }

  const authContent = (
    <>
      <div className="plg-modal-bd">
        {showPinStepper ? (
          <div className="plg-stepper" aria-label="登录步骤">
            <span className={`plg-step-pill short${isPinStep ? ' done' : ' active'}`}>
              {isPinStep ? <Check aria-hidden="true" /> : <span>1</span>}
              <span>扫码授权</span>
            </span>
            <span className="plg-step-sep" aria-hidden="true">›</span>
            <span className={`plg-step-pill short${isPinStep ? ' active' : ''}`}>
              <span>2</span>
              <span>安全确认</span>
            </span>
          </div>
        ) : null}
        {body}
        {view?.jitter && phase === 'active' ? <p className="plg-jitter-note" role="status">网络波动，正在自动重试…</p> : null}
      </div>
      <footer className="plg-modal-ft">{footer}</footer>
    </>
  );

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open={open} onClose={onClose} />
        <Dialog open={open} onOpenChange={(next: boolean) => { if (!next) onClose(); }}>
          <DialogContent
            hideHeader
            noPadding
            size="sm"
            title={`${pluginName} · 登录`}
            aria-label={`${pluginName} 登录`}
            data-testid="plugin-auth-dialog"
            data-phase={phase}
            className="plg-modal sm"
          >
            <header className="plg-modal-hd">
              <div>
                <h3>{`${pluginName} · 登录`}</h3>
                <p data-testid="auth-subtitle">{subtitle}</p>
              </div>
              <button type="button" className="plg-ico-close" aria-label="关闭登录弹窗" onClick={onClose}>
                <X aria-hidden="true" />
              </button>
            </header>
            {authContent}
          </DialogContent>
        </Dialog>
      </>
    );
  }

  return (
    <Sheet open={open} onClose={onClose} title={`${pluginName} · 登录`} className="plg-sheet">
      <div className="plg-sheet-inner" data-testid="plugin-auth-dialog" data-phase={phase}>
        <p className="plg-sheet-sub" data-testid="auth-subtitle">{subtitle}</p>
        {authContent}
      </div>
    </Sheet>
  );
};

/* ==================== 3. Write-Only 密钥弹窗（写后永不回显） ==================== */

export const PluginSecretModal: React.FC<{
  open: boolean;
  pluginId: string;
  secret: PluginSecretMeta | null;
  onClose: () => void;
}> = ({ open, pluginId, secret, onClose }) => {
  const desktop: boolean = useIsDesktop();
  const qc = useQueryClient();
  const [val, setVal] = useState<string>('');
  const [show, setShow] = useState<boolean>(false);
  const [confirmClear, setConfirmClear] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const [err, setErr] = useState<string>('');

  // 打开或换一个密钥时清空输入；保存中和父页重渲染都不清
  useEffect(() => {
    if (!open) return;
    setVal('');
    setShow(false);
    setConfirmClear(false);
    setErr('');
  }, [open, secret?.name]);

  if (!open || !secret) return null;

  const saveSecret = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    const trimmed: string = val.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'secret_set', plugin_id: pluginId, name: secret.name, value: trimmed },
      },
      qc,
    );
    setBusy(false);
    if (res.phase !== 'done') {
      setErr(res.message || '密钥没存上，请重试');
      return;
    }
    setVal('');
    toast.success(`已保存密钥：${secret.title}`);
    onClose();
  };

  const clearSecret = async (): Promise<void> => {
    if (!confirmClear) {
      setConfirmClear(true);
      return;
    }
    setBusy(true);
    setErr('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: { action: 'secret_clear', plugin_id: pluginId, name: secret.name },
      },
      qc,
    );
    setBusy(false);
    if (res.phase !== 'done') {
      setErr(res.message || '清除密钥没成功，请重试');
      return;
    }
    setVal('');
    toast.success(`已清除密钥：${secret.title}`);
    onClose();
  };

  const secretTitle: string = secret.set ? `修改密钥 · ${secret.title}` : `设置密钥 · ${secret.title}`;
  const secretSub: string = secret.description || '密钥写入本机 0600 加密存储，保存后不再回显原文';
  const secretForm = (
    <form onSubmit={(e) => void saveSecret(e)}>
      <div className="plg-modal-bd">
        <div className="plg-notice neutral">
          <KeyRound aria-hidden="true" />
          <span>
            {secret.set
              ? `当前已设置${secret.hint ? `（末 4 位 ${secret.hint}）` : ''}。留空点取消会保持原密钥不变。`
              : '当前未设置，填写后以加密方式写入本机，网页与云端不保留明文。'}
          </span>
        </div>
        <label className="plg-field-lbl">
          <span>新密钥</span>
          <div className="plg-secret-inw">
            <input
              type={show ? 'text' : 'password'}
              className="plg-input full mono"
              autoComplete="new-password"
              placeholder="输入新的密钥值…"
              data-testid="plugin-secret-input"
              value={val}
              disabled={busy}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => setVal(e.target.value)}
            />
            <button
              type="button"
              className="plg-secret-eye"
              aria-label={show ? '隐藏密钥' : '显示密钥'}
              onClick={() => setShow((v: boolean) => !v)}
            >
              {show ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
            </button>
          </div>
        </label>
        {err ? <div className="plg-notice fail" role="alert"><span>{err}</span></div> : null}
      </div>

      <footer className="plg-modal-ft between">
        <div>
          {secret.set ? (
            <button
              type="button"
              className={confirmClear ? 'btn plg-btn-danger' : 'btn plg-btn-danger-ghost'}
              disabled={busy}
              data-testid="plugin-secret-clear"
              onClick={() => void clearSecret()}
            >
              {confirmClear ? '确认彻底清除' : '清除密钥'}
            </button>
          ) : null}
        </div>
        <div className="plg-modal-ft-r">
          <button type="button" className="btn" disabled={busy} onClick={onClose}>取消</button>
          <button
            type="submit"
            className="btn pri"
            disabled={busy || !val.trim()}
            data-testid="plugin-secret-save"
          >
            {busy ? '保存中…' : '保存密钥'}
          </button>
        </div>
      </footer>
    </form>
  );

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open={open} onClose={() => { if (!busy) onClose(); }} />
        <Dialog
          open={open}
          disablePointerDismissal={busy}
          onOpenChange={(next: boolean) => {
            if (!next && !busy) onClose();
          }}
        >
          <DialogContent
            hideHeader
            noPadding
            size="sm"
            title={secretTitle}
            aria-label={`设置密钥 ${secret.title}`}
            data-testid="plugin-secret-modal"
            className="plg-modal sm"
          >
            <header className="plg-modal-hd">
              <div>
                <h3>{secretTitle}</h3>
                <p>{secretSub}</p>
              </div>
              <button type="button" className="plg-ico-close" aria-label="关闭密钥弹窗" onClick={onClose}>
                <X aria-hidden="true" />
              </button>
            </header>
            {secretForm}
          </DialogContent>
        </Dialog>
      </>
    );
  }

  return (
    <Sheet open={open} onClose={() => { if (!busy) onClose(); }} closeOnEscape={!busy} title={secretTitle} className="plg-sheet">
      <div className="plg-sheet-inner" data-testid="plugin-secret-modal">
        <p className="plg-sheet-sub">{secretSub}</p>
        {secretForm}
      </div>
    </Sheet>
  );
};
