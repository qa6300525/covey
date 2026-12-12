/**
 * 飞书直连笔记顶栏管理弹层：
 * - 已关联态：展示文档标题、类型与外链，支持刷新精读与评论、更换关联文档（doc_bind）及带确认提示的解除关联（doc_unbind，只解绑不删云文档）；
 * - 未登录用户态：提供一键复制 lark-cli 登录命令与重新检测；
 * - 未关联态：支持从顶栏快捷发起创建或关联。
 */
import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  Check,
  Cloud,
  CloudOff,
  Copy,
  ExternalLink,
  FilePlus2,
  Link2,
  RefreshCw,
  Unlink,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { NoteScope } from '@shared/api.interface';
import { copyText } from '@client/src/lib/clipboard';
import { shortTime } from './format';
import { usePaneFocused } from './PaneContext';
import { watchPopDismiss } from './popDismiss';
import { portalRoot } from './useFloatingPop';
import { validateFeishuDocUrl } from './noteModel';
import {
  bindFeishuNoteDoc,
  createFeishuNoteDoc,
  fetchFeishuDocComments,
  fetchFeishuDocView,
  fetchNote,
  unbindFeishuNoteDoc,
  useNoteTenantHost,
  type NoteEntryState,
} from './noteStore';

export const DEFAULT_FEISHU_LOGIN_CMD = 'lark-cli auth login --domain docs,drive,wiki';

export interface NoteFeishuMenuProps {
  scope: NoteScope;
  targetKey: string;
  entry: NoteEntryState;
  defaultTitle: string;
  readOnly?: boolean;
  mobile?: boolean;
  onRefreshed?: () => void;
}

type MenuTab = 'create' | 'bind';

export const NoteFeishuMenu: React.FC<NoteFeishuMenuProps> = ({
  scope,
  targetKey,
  entry,
  defaultTitle,
  readOnly = false,
  mobile = false,
  onRefreshed,
}) => {
  const qc = useQueryClient();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<boolean>(false);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const [tab, setTab] = useState<MenuTab>('create');
  // 同 NoteBody：改过的标题记在所属笔记目标名下，换目标当帧回到新目标的默认标题
  const titleOwner: string = `${scope}:${targetKey}`;
  const [titleEdit, setTitleEdit] = useState<{ owner: string; text: string } | null>(null);
  const titleInput: string = titleEdit?.owner === titleOwner ? titleEdit.text : defaultTitle;
  const [parentToken, setParentToken] = useState<string>('');
  const [showParent, setShowParent] = useState<boolean>(false);
  const [docUrlInput, setDocUrlInput] = useState<string>('');
  const [urlError, setUrlError] = useState<string>('');
  const [rebindMode, setRebindMode] = useState<boolean>(false);
  const [confirmUnbind, setConfirmUnbind] = useState<boolean>(false);
  const [copiedCmd, setCopiedCmd] = useState<boolean>(false);
  const [refreshing, setRefreshing] = useState<boolean>(false);

  const feishu = entry.meta?.feishu ?? null;
  const tenantHost: string | null = useNoteTenantHost();
  const safeFeishuUrl: string | undefined = feishu?.doc_url
    ? (() => {
        const res = validateFeishuDocUrl(feishu.doc_url, { tenantHost });
        return res.ok ? res.url : undefined;
      })()
    : undefined;
  const actionsLocked: boolean = entry.feishuBusy || readOnly || !entry.loaded;

  useEffect(() => {
    setRebindMode(false);
    setConfirmUnbind(false);
    setUrlError('');
    setDocUrlInput('');
  }, [targetKey, scope]);

  const computePos = (): { top: number; left: number } => {
    const r = triggerRef.current?.getBoundingClientRect();
    const panelW = mobile ? Math.min(344, window.innerWidth - 24) : 332;
    if (!r) {
      return { top: 64, left: Math.max(12, window.innerWidth - panelW - 16) };
    }
    const left = Math.max(12, Math.min(r.right - panelW, window.innerWidth - panelW - 12));
    const top = Math.min(r.bottom + 8, Math.max(48, window.innerHeight - 360));
    return { top, left };
  };

  const openAtTrigger = (): void => {
    setPos(computePos());
    setOpen(true);
  };

  const paneFocused: boolean = usePaneFocused();
  const paneFocusedRef = useRef<boolean>(paneFocused);
  paneFocusedRef.current = paneFocused;

  useEffect(() => {
    if (!open) return undefined;
    const offDismiss = watchPopDismiss({
      triggerRef,
      popRef: panelRef,
      paneFocused: true,
      isActive: () => paneFocusedRef.current,
      onClose: () => {
        setOpen(false);
        setConfirmUnbind(false);
      },
      stopPropagation: true,
    });
    const onResize = (): void => setPos(computePos());
    window.addEventListener('resize', onResize);
    return () => {
      offDismiss();
      window.removeEventListener('resize', onResize);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, mobile]);

  const statusTone: 'linked' | 'off' | 'idle' = feishu
    ? 'linked'
    : entry.feishuReady === false
      ? 'off'
      : 'idle';

  const capsuleText: string = entry.feishuBusy
    ? '处理中…'
    : feishu
      ? '飞书文档'
      : entry.feishuReady === false
        ? '未登录'
        : '关联飞书';

  const loginCmd: string = entry.feishuHint || DEFAULT_FEISHU_LOGIN_CMD;

  const handleCopyCmd = (): void => {
    void copyText(loginCmd, { readonly: true }).then((ok: boolean) => {
      if (!ok) {
        toast.error('未能复制命令，请手动选中复制');
        return;
      }
      setCopiedCmd(true);
      toast.success('已复制登录命令');
      window.setTimeout(() => setCopiedCmd(false), 1800);
    });
  };

  const handleRecheck = async (): Promise<void> => {
    const next = await fetchNote(scope, targetKey, qc, { force: true });
    if (next.feishuReady) {
      toast.success('已检测到本机飞书用户态，可直接创建或关联文档');
    } else {
      toast.message('仍未检测到飞书用户态登录，请先在终端完成授权');
    }
  };

  const handleCreate = async (): Promise<void> => {
    const res = await createFeishuNoteDoc(scope, targetKey, qc, {
      title: titleInput.trim() || defaultTitle,
      parentToken: parentToken.trim() || undefined,
    });
    if (res.ok) {
      if ((res.stashedFailed ?? 0) > 0 || (res.stashedUncertain ?? 0) > 0) {
        toast.message(res.message);
      } else {
        toast.success(res.message);
      }
      setRebindMode(false);
      setOpen(false);
    } else if (res.timeout) {
      toast.message(res.message);
    } else {
      toast.error(res.message);
    }
  };

  const handleBind = async (): Promise<void> => {
    const check = validateFeishuDocUrl(docUrlInput, { tenantHost });
    if (check.ok === false) {
      setUrlError(check.error);
      return;
    }
    setUrlError('');
    const res = await bindFeishuNoteDoc(scope, targetKey, check.url, qc);
    if (res.ok) {
      if ((res.stashedFailed ?? 0) > 0 || (res.stashedUncertain ?? 0) > 0) {
        toast.message(res.message);
      } else {
        toast.success(res.message);
      }
      setDocUrlInput('');
      setRebindMode(false);
      setOpen(false);
    } else if (res.timeout) {
      toast.message(res.message);
      setUrlError(res.message);
    } else {
      setUrlError(res.message);
    }
  };

  const handleUnbind = async (): Promise<void> => {
    const res = await unbindFeishuNoteDoc(scope, targetKey, qc);
    if (res.ok) {
      toast.success(res.message);
      setConfirmUnbind(false);
      setOpen(false);
    } else if (res.timeout) {
      toast.message(res.message);
    } else {
      toast.error(res.message);
    }
  };

  const handleRefreshAll = async (): Promise<void> => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      const next = await fetchNote(scope, targetKey, qc, { force: true });
      const tok: string | undefined = next.meta?.feishu?.doc_token ?? feishu?.doc_token;
      if (tok) {
        await Promise.all([
          fetchFeishuDocView(scope, targetKey, qc, { force: true, docToken: tok }),
          fetchFeishuDocComments(scope, targetKey, qc, { force: true, docToken: tok }),
        ]);
      }
      onRefreshed?.();
      toast.success('已刷新文档状态与精读内容');
    } finally {
      setRefreshing(false);
    }
  };

  const renderBindForm = (): React.ReactNode => (
    <div className="nf-form" data-testid="note-feishu-bind-form">
      <label className="nf-lbl" htmlFor={`nf-url-${scope}-${targetKey}`}>
        飞书文档或知识库链接
      </label>
      <input
        id={`nf-url-${scope}-${targetKey}`}
        type="url"
        className="nf-input"
        data-testid="note-feishu-url-input"
        placeholder="https://example.feishu.cn/docx/..."
        value={docUrlInput}
        disabled={actionsLocked}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
          setDocUrlInput(e.target.value);
          if (urlError) setUrlError('');
        }}
        onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void handleBind();
          }
        }}
      />
      {urlError ? <div className="nf-err" role="alert">{urlError}</div> : null}
      <div className="nf-hint">只校验链接并关联，不会改动原文档内容。</div>
      <div className="nf-row-end">
        {rebindMode ? (
          <button type="button" className="btn sm" onClick={() => setRebindMode(false)}>
            取消
          </button>
        ) : null}
        <button
          type="button"
          className="btn sm pri"
          data-testid="note-feishu-bind-submit"
          disabled={actionsLocked || !docUrlInput.trim()}
          onClick={() => void handleBind()}
        >
          <Link2 strokeWidth={1.6} aria-hidden="true" />
          <span>{entry.feishuBusy ? '校验中…' : '校验并关联'}</span>
        </button>
      </div>
    </div>
  );

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={`nr-feishu-btn short is-${statusTone}`}
        data-testid="note-feishu-trigger"
        aria-haspopup="dialog"
        aria-expanded={open}
        title={
          feishu
            ? `已关联飞书文档：${feishu.doc_title || feishu.doc_token}`
            : '管理飞书云文档关联'
        }
        onClick={() => {
          if (open) {
            setOpen(false);
            setConfirmUnbind(false);
          } else {
            openAtTrigger();
          }
        }}
      >
        {entry.feishuReady === false && !feishu ? (
          <CloudOff strokeWidth={1.6} aria-hidden="true" />
        ) : (
          <Cloud strokeWidth={1.6} aria-hidden="true" />
        )}
        <span>{capsuleText}</span>
      </button>

      {open && pos
        ? createPortal(
            <div
              ref={panelRef}
              className={`nf-pop${mobile ? ' is-mobile' : ''}`}
              role="dialog"
              aria-label="飞书云文档管理"
              data-testid="note-feishu-panel"
              data-note-ui="1"
              style={{ top: pos.top, left: pos.left }}
            >
              <div className="nf-head">
                <span className="nf-title">飞书文档设置</span>
                <button
                  type="button"
                  className="nf-close"
                  aria-label="关闭飞书面板"
                  onClick={() => {
                    setOpen(false);
                    setConfirmUnbind(false);
                  }}
                >
                  <X strokeWidth={1.6} aria-hidden="true" />
                </button>
              </div>

              {feishu && !rebindMode ? (
                <div className="nf-linked" data-testid="note-feishu-linked">
                  <div className="nf-doc-row">
                    <div className="nf-doc-info">
                      <div className="nf-doc-name" title={feishu.doc_title || feishu.doc_token}>
                        {feishu.doc_title || '飞书云文档'}
                      </div>
                      <div className="nf-doc-meta">
                        <span>{feishu.doc_type === 'wiki' ? '知识库文档' : '云文档'}</span>
                        {feishu.synced_at ? <span>更新于 {shortTime(feishu.synced_at)}</span> : null}
                        {feishu.last_revision_id !== undefined ? <span>v{feishu.last_revision_id}</span> : null}
                      </div>
                    </div>
                    {safeFeishuUrl ? (
                      <a
                        className="nf-open-link"
                        href={safeFeishuUrl}
                        target="_blank"
                        rel="noreferrer"
                        aria-label="在飞书打开文档"
                        title="在飞书打开文档"
                        data-testid="note-feishu-open-external"
                      >
                        <ExternalLink strokeWidth={1.6} aria-hidden="true" />
                      </a>
                    ) : null}
                  </div>

                  {entry.feishuError ? (
                    <div className="nf-err" role="alert">{entry.feishuError}</div>
                  ) : null}

                  {confirmUnbind ? (
                    <div className="nf-guard" data-testid="note-feishu-unbind-guard" role="alert">
                      <p className="nf-guard-msg">
                        仅解除当前绑定关系，飞书云空间里的原文档和评论都会完整保留，后续可随时重新关联。
                      </p>
                      <div className="nf-row-end">
                        <button
                          type="button"
                          className="btn sm"
                          onClick={() => setConfirmUnbind(false)}
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          className="btn sm nf-danger-btn"
                          data-testid="note-feishu-unbind-confirm"
                          disabled={actionsLocked}
                          onClick={() => void handleUnbind()}
                        >
                          {entry.feishuBusy ? '解除中…' : '确认解除关联'}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="nf-sync-acts">
                      <button
                        type="button"
                        className="btn sm"
                        data-testid="note-feishu-refresh-btn"
                        disabled={refreshing || entry.feishuBusy}
                        onClick={() => void handleRefreshAll()}
                      >
                        <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                        <span>{refreshing ? '刷新中…' : '刷新精读正文与评论'}</span>
                      </button>
                      {!readOnly ? (
                        <div className="nf-sub-acts">
                          <button
                            type="button"
                            className="btn sm"
                            data-testid="note-feishu-rebind-btn"
                            disabled={actionsLocked}
                            onClick={() => setRebindMode(true)}
                          >
                            <Link2 strokeWidth={1.6} aria-hidden="true" />
                            <span>更换文档</span>
                          </button>
                          <button
                            type="button"
                            className="btn sm"
                            data-testid="note-feishu-unbind-btn"
                            disabled={actionsLocked}
                            onClick={() => setConfirmUnbind(true)}
                          >
                            <Unlink strokeWidth={1.6} aria-hidden="true" />
                            <span>解除关联</span>
                          </button>
                        </div>
                      ) : (
                        <div className="nf-hint">当前为只读状态，支持查阅、刷新与去飞书打开。</div>
                      )}
                    </div>
                  )}
                </div>
              ) : feishu && rebindMode ? (
                renderBindForm()
              ) : entry.feishuReady === false ? (
                <div className="nf-unauth" data-testid="note-feishu-unauth">
                  <p className="nf-unauth-tx">
                    本机尚未完成飞书用户态授权，请先在终端运行下方命令登录，再回来创建或关联文档。
                  </p>
                  <div className="nf-cmd-box">
                    <code className="nf-cmd">{loginCmd}</code>
                    <button
                      type="button"
                      className="nf-copy-btn"
                      data-testid="note-feishu-copy-cmd"
                      onClick={handleCopyCmd}
                      aria-label="复制登录命令"
                    >
                      {copiedCmd ? <Check strokeWidth={1.7} aria-hidden="true" /> : <Copy strokeWidth={1.6} aria-hidden="true" />}
                      <span>{copiedCmd ? '已复制' : '复制'}</span>
                    </button>
                  </div>
                  <div className="nf-row-end">
                    <button
                      type="button"
                      className="btn sm pri"
                      data-testid="note-feishu-recheck"
                      disabled={entry.loading}
                      onClick={() => void handleRecheck()}
                    >
                      <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                      <span>重新检测</span>
                    </button>
                  </div>
                  {entry.feishuError ? <div className="nf-err" role="alert">{entry.feishuError}</div> : null}
                </div>
              ) : (
                <div className="nf-setup" data-testid="note-feishu-setup">
                  <div className="nf-tabs" role="tablist" aria-label="飞书文档连接方式">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={tab === 'create'}
                      className={`nf-tab short${tab === 'create' ? ' is-on' : ''}`}
                      data-testid="note-feishu-tab-create"
                      onClick={() => setTab('create')}
                    >
                      创建飞书文档
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={tab === 'bind'}
                      className={`nf-tab short${tab === 'bind' ? ' is-on' : ''}`}
                      data-testid="note-feishu-tab-bind"
                      onClick={() => setTab('bind')}
                    >
                      关联已有文档
                    </button>
                  </div>

                  {tab === 'create' ? (
                    <div className="nf-form" data-testid="note-feishu-create-form">
                      <label className="nf-lbl" htmlFor={`nf-ttl-${scope}-${targetKey}`}>
                        文档标题
                      </label>
                      <input
                        id={`nf-ttl-${scope}-${targetKey}`}
                        type="text"
                        className="nf-input"
                        data-testid="note-feishu-title-input"
                        maxLength={100}
                        value={titleInput}
                        disabled={actionsLocked}
                        onChange={(e: React.ChangeEvent<HTMLInputElement>) => setTitleEdit({ owner: titleOwner, text: e.target.value })}
                      />
                      <button
                        type="button"
                        className="nf-opt-toggle"
                        onClick={() => setShowParent((v: boolean) => !v)}
                      >
                        {showParent ? '收起目标目录选项' : '指定文件夹或知识库节点（可选）'}
                      </button>
                      {showParent ? (
                        <input
                          type="text"
                          className="nf-input"
                          placeholder="留空默认创建在「我的空间」"
                          value={parentToken}
                          disabled={actionsLocked}
                          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setParentToken(e.target.value)}
                        />
                      ) : null}
                      {entry.feishuError ? <div className="nf-err" role="alert">{entry.feishuError}</div> : null}
                      <div className="nf-row-end">
                        <button
                          type="button"
                          className="btn sm pri"
                          data-testid="note-feishu-create-submit"
                          disabled={actionsLocked}
                          onClick={() => void handleCreate()}
                        >
                          <FilePlus2 strokeWidth={1.6} aria-hidden="true" />
                          <span>{entry.feishuBusy ? '创建中…' : '创建并关联'}</span>
                        </button>
                      </div>
                    </div>
                  ) : (
                    renderBindForm()
                  )}
                </div>
              )}
            </div>,
            portalRoot(),
          )
        : null}
    </>
  );
};
