/**
 * 插件独立设置子页（路由 /settings/plugins/:pluginId/pages/:pageId）：
 * 通过标准 workbench_view / workbench_action RPC 拉取与提交声明式区块（零 HTML / 零 iframe），
 * 支持 notice 提示条、fields 设置卡（boolean + confirm_off、4 级 model_binding、select、text、status）、
 * remote_list 远程搜索白名单列表与 managed_list 受管条目列表（添加表单 + 状态/外链展示 + 行内编辑/移除）。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ArrowLeft, Check, Copy, ExternalLink, Info, LogIn, RefreshCw } from 'lucide-react';
import { toast } from 'sonner';
import { copyText } from '@client/src/lib/clipboard';
import type {
  ModelCatalogHarness,
  PluginManagedListAction,
  PluginManagedListField,
  PluginManagedListItem,
  PluginRemoteListCandidate,
  PluginRemoteListItem,
  PluginSettingsFieldItem,
  PluginSettingsPageEntry,
  PluginSettingsSection,
  PluginSettingsViewData,
} from '@shared/api.interface';
import { SETTINGS_KEY, newOpId } from '@client/src/hooks/use-workbench';
import { PLUGINS_INDEX_KEY, pluginDetailKey } from '@client/src/hooks/use-plugins';
import {
  PLUGINS_TO,
  enumControlKind,
  managedListInitialValues,
  managedListToneClass,
  statusCopySpec,
  statusLinkHref,
  validateManagedListValues,
} from '../plugins';
import { sendOp } from '../sendOp';
import { Confirm } from '../settingsOps';
import { ConfirmOffSwitch, PluginModelBindingPicker, PluginRemoteList } from './PluginSettingsControls';

const TONE_CLASS: Record<string, string> = {
  ok: 'done',
  done: 'done',
  run: 'run',
  wait: 'wait',
  warn: 'wait',
  fail: 'fail',
  stop: 'stop',
};

export interface ManagedListActionOutcome {
  ok: boolean;
  data?: Record<string, unknown>;
  error?: string;
}

const ManagedListFields: React.FC<{
  idPrefix: string;
  fields: readonly PluginManagedListField[];
  values: Readonly<Record<string, string>>;
  disabled: boolean;
  onChange: (name: string, nextVal: string) => void;
  onSubmit: () => void;
}> = ({ idPrefix, fields, values, disabled, onChange, onSubmit }) => (
  <div className="plg-ml-grid">
    {fields.map((field: PluginManagedListField, idx: number) => {
      const inputId = `${idPrefix}-${field.name}`;
      const wide: boolean = idx === 0 && (field.type ?? 'text') === 'text' && fields.length % 2 === 1;
      const cur: string = values[field.name] ?? '';
      return (
        <div key={field.name} className={`plg-ml-field${wide ? ' wide' : ''}`}>
          <label className="plg-ml-lbl" htmlFor={inputId}>
            <span>{field.label}</span>
            {field.required ? <span className="plg-ml-req" aria-hidden="true">*</span> : null}
          </label>
          {field.type === 'select' ? (
            <select
              id={inputId}
              className="plg-select plg-ml-ctrl"
              value={cur}
              disabled={disabled}
              data-testid={`ml-field-${idPrefix}-${field.name}`}
              onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onChange(field.name, e.target.value)}
            >
              {(field.options ?? []).map((opt) => (
                <option key={opt.value} value={opt.value}>{opt.label}</option>
              ))}
            </select>
          ) : (
            <input
              id={inputId}
              type="text"
              className="plg-input plg-ml-ctrl"
              value={cur}
              disabled={disabled}
              placeholder={field.placeholder}
              data-testid={`ml-field-${idPrefix}-${field.name}`}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) => onChange(field.name, e.target.value)}
              onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
                if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  onSubmit();
                }
              }}
            />
          )}
        </div>
      );
    })}
  </div>
);

export const ManagedListSection: React.FC<{
  section: PluginSettingsSection;
  disabled?: boolean;
  onAction: (actionId: string, payload: Record<string, unknown>, busyKey: string) => Promise<ManagedListActionOutcome>;
  onChanged: (data?: Record<string, unknown>) => Promise<void>;
}> = ({ section, disabled = false, onAction, onChanged }) => {
  const addSpec = section.add;
  const items: readonly PluginManagedListItem[] = section.items ?? [];
  const pageHost: string = typeof window !== 'undefined' ? window.location.hostname : '';

  const [addValues, setAddValues] = useState<Record<string, string>>(() =>
    managedListInitialValues(addSpec?.fields ?? []),
  );
  const [addBusy, setAddBusy] = useState<boolean>(false);
  const [addErr, setAddErr] = useState<string>('');

  const [editing, setEditing] = useState<{ itemId: string; actionId: string } | null>(null);
  const [editValues, setEditValues] = useState<Record<string, string>>({});
  const [editErr, setEditErr] = useState<string>('');
  const [confirming, setConfirming] = useState<{ itemId: string; actionId: string } | null>(null);
  const [rowBusy, setRowBusy] = useState<string>('');
  const [rowErr, setRowErr] = useState<{ itemId: string; text: string } | null>(null);

  const submitAdd = async (): Promise<void> => {
    if (!addSpec || disabled || addBusy) return;
    const checked = validateManagedListValues(addSpec.fields, addValues);
    if ('error' in checked) {
      setAddErr(checked.error);
      return;
    }
    setAddBusy(true);
    setAddErr('');
    try {
      const outcome = await onAction(
        addSpec.action_id,
        { section_id: section.id, ...checked.payload },
        `ml:add:${section.id}`,
      );
      if (!outcome.ok) {
        setAddErr(outcome.error || '添加没成功，请检查输入后重试');
        return;
      }
      setAddValues(managedListInitialValues(addSpec.fields));
      setAddErr('');
      await onChanged(outcome.data);
    } finally {
      setAddBusy(false);
    }
  };

  const openEdit = (item: PluginManagedListItem, act: PluginManagedListAction): void => {
    if (editing?.itemId === item.id && editing.actionId === act.action_id) {
      setEditing(null);
      setEditErr('');
      return;
    }
    setConfirming(null);
    setRowErr(null);
    setEditErr('');
    setEditing({ itemId: item.id, actionId: act.action_id });
    setEditValues(managedListInitialValues(act.fields ?? []));
  };

  const submitEdit = async (item: PluginManagedListItem, act: PluginManagedListAction): Promise<void> => {
    if (disabled || rowBusy) return;
    const fields = act.fields ?? [];
    const checked = validateManagedListValues(fields, editValues);
    if ('error' in checked) {
      setEditErr(checked.error);
      return;
    }
    const key = `ml:row:${item.id}:${act.action_id}`;
    setRowBusy(key);
    setEditErr('');
    try {
      const outcome = await onAction(
        act.action_id,
        { section_id: section.id, id: item.id, ...checked.payload },
        key,
      );
      if (!outcome.ok) {
        setEditErr(outcome.error || '保存没成功，请检查输入后重试');
        return;
      }
      setEditing(null);
      setEditErr('');
      await onChanged(outcome.data);
    } finally {
      setRowBusy('');
    }
  };

  const runRowAction = async (item: PluginManagedListItem, act: PluginManagedListAction): Promise<void> => {
    if (disabled || rowBusy) return;
    const key = `ml:row:${item.id}:${act.action_id}`;
    setRowBusy(key);
    setRowErr(null);
    try {
      const outcome = await onAction(
        act.action_id,
        { section_id: section.id, id: item.id },
        key,
      );
      if (!outcome.ok) {
        setRowErr({ itemId: item.id, text: outcome.error || `${act.label}没成功，请稍后再试` });
        return;
      }
      setConfirming(null);
      setRowErr(null);
      await onChanged(outcome.data);
    } finally {
      setRowBusy('');
    }
  };

  return (
    <section className="st-sec" data-testid={`plugin-managed-list-${section.id}`}>
      {section.title ? <h3 className="st-h">{section.title}</h3> : null}
      {section.description ? <p className="st-lead">{section.description}</p> : null}

      <div className="st-list st-card plg-block-gap">
        {addSpec && addSpec.fields.length ? (
          <div className="st-item plg-item-stack plg-ml-add" data-testid={`managed-list-add-${section.id}`}>
            <ManagedListFields
              idPrefix={`add-${section.id}`}
              fields={addSpec.fields}
              values={addValues}
              disabled={disabled || addBusy}
              onChange={(name, nextVal) => {
                setAddValues((prev) => ({ ...prev, [name]: nextVal }));
                if (addErr) setAddErr('');
              }}
              onSubmit={() => void submitAdd()}
            />
            {addErr ? (
              <div className="plg-notice fail plg-ml-err" role="alert" data-testid={`managed-list-add-err-${section.id}`}>
                <AlertTriangle aria-hidden="true" />
                <span>{addErr}</span>
              </div>
            ) : null}
            <div className="plg-ml-form-foot">
              <button
                type="button"
                className="btn sm pri"
                disabled={disabled || addBusy}
                data-testid={`managed-list-add-submit-${section.id}`}
                onClick={() => void submitAdd()}
              >
                {addBusy ? '提交中…' : (addSpec.submit_label || '添加')}
              </button>
            </div>
          </div>
        ) : null}

        {items.length ? (
          items.map((item: PluginManagedListItem) => {
            const tone = managedListToneClass(item.tone);
            const linkHref: string = statusLinkHref(item.link_url, pageHost);
            const actions: readonly PluginManagedListAction[] = item.actions ?? [];
            const activeEditAct: PluginManagedListAction | undefined = editing?.itemId === item.id
              ? actions.find((a) => a.action_id === editing.actionId && (a.fields?.length ?? 0) > 0)
              : undefined;
            const activeConfirmAct: PluginManagedListAction | undefined = confirming?.itemId === item.id
              ? actions.find((a) => a.action_id === confirming.actionId)
              : undefined;
            const itemErr: string = rowErr?.itemId === item.id ? rowErr.text : '';

            return (
              <div
                key={item.id}
                className="st-item plg-item-ctrl plg-ml-row"
                data-testid={`managed-list-item-${item.id}`}
              >
                <div className="st-item-t plg-ml-main">
                  <div className="st-item-l plg-title-inline">
                    <span className="plg-ml-title">{item.title}</span>
                    {item.badge ? (
                      <span className={`plg-pill short ${tone}`}>{item.badge}</span>
                    ) : null}
                    {linkHref ? (
                      <a
                        className="plg-ml-link"
                        href={linkHref}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid={`managed-list-link-${item.id}`}
                      >
                        <span>{item.link_label || '查看页面'}</span>
                        <ExternalLink aria-hidden="true" />
                      </a>
                    ) : null}
                  </div>
                  {item.subtitle ? <div className="st-item-d plg-ml-sub">{item.subtitle}</div> : null}
                  {!linkHref && item.link_url ? (
                    <div className="st-item-d plg-ml-sub">在这台机器上打开：{item.link_url}</div>
                  ) : null}

                  {itemErr ? (
                    <div className="plg-notice fail plg-ml-err" role="alert" data-testid={`managed-list-row-err-${item.id}`}>
                      <AlertTriangle aria-hidden="true" />
                      <span>{itemErr}</span>
                    </div>
                  ) : null}

                  {activeEditAct ? (
                    <div className="plg-ml-edit-box" data-testid={`managed-list-edit-${item.id}`}>
                      <ManagedListFields
                        idPrefix={`edit-${section.id}-${item.id}`}
                        fields={activeEditAct.fields ?? []}
                        values={editValues}
                        disabled={disabled || Boolean(rowBusy)}
                        onChange={(name, nextVal) => {
                          setEditValues((prev) => ({ ...prev, [name]: nextVal }));
                          if (editErr) setEditErr('');
                        }}
                        onSubmit={() => void submitEdit(item, activeEditAct)}
                      />
                      {editErr ? (
                        <div className="plg-notice fail plg-ml-err" role="alert" data-testid={`managed-list-edit-err-${item.id}`}>
                          <AlertTriangle aria-hidden="true" />
                          <span>{editErr}</span>
                        </div>
                      ) : null}
                      <div className="plg-ml-edit-foot">
                        <button
                          type="button"
                          className="btn sm pri"
                          disabled={disabled || Boolean(rowBusy)}
                          data-testid={`managed-list-edit-save-${item.id}`}
                          onClick={() => void submitEdit(item, activeEditAct)}
                        >
                          {rowBusy === `ml:row:${item.id}:${activeEditAct.action_id}` ? '保存中…' : (activeEditAct.submit_label || '保存')}
                        </button>
                        <button
                          type="button"
                          className="btn sm ghost"
                          disabled={Boolean(rowBusy)}
                          onClick={() => {
                            setEditing(null);
                            setEditErr('');
                          }}
                        >
                          取消
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {activeConfirmAct ? (
                    <div className="plg-confirm-wrap" data-testid={`managed-list-confirm-${item.id}`}>
                      <Confirm
                        text={activeConfirmAct.confirm_text || `确定要${activeConfirmAct.label}「${item.title}」吗？`}
                        ok={`确认${activeConfirmAct.label}`}
                        busy={rowBusy === `ml:row:${item.id}:${activeConfirmAct.action_id}`}
                        onOk={() => void runRowAction(item, activeConfirmAct)}
                        onNo={() => setConfirming(null)}
                      />
                    </div>
                  ) : null}
                </div>

                {actions.length ? (
                  <div className="plg-ctrl-slot plg-ml-actions">
                    {actions.map((act: PluginManagedListAction) => {
                      const isEditingThis: boolean = editing?.itemId === item.id && editing.actionId === act.action_id;
                      const busyThis: boolean = rowBusy === `ml:row:${item.id}:${act.action_id}`;
                      const btnCls = act.danger ? 'btn sm ghost plg-btn-danger-ghost' : 'btn sm ghost';
                      return (
                        <button
                          key={act.action_id}
                          type="button"
                          className={btnCls}
                          disabled={disabled || Boolean(rowBusy)}
                          data-testid={`managed-list-act-${item.id}-${act.action_id}`}
                          onClick={() => {
                            if (act.fields?.length) {
                              openEdit(item, act);
                            } else if (act.danger) {
                              setEditing(null);
                              setEditErr('');
                              setRowErr(null);
                              setConfirming((prev) =>
                                prev?.itemId === item.id && prev.actionId === act.action_id
                                  ? null
                                  : { itemId: item.id, actionId: act.action_id },
                              );
                            } else {
                              void runRowAction(item, act);
                            }
                          }}
                        >
                          {busyThis ? '处理中…' : isEditingThis ? '收起' : act.label}
                        </button>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            );
          })
        ) : (
          <div className="st-item" data-testid={`managed-list-empty-${section.id}`}>
            <div className="st-item-t">
              <div className="st-item-d">{section.empty_text || '还没有添加条目，在上方表单填写后点击添加'}</div>
            </div>
          </div>
        )}

        {section.truncated && section.omitted_count ? (
          <div className="st-item">
            <div className="st-item-t">
              <div className="st-item-d">已展示前 {items.length} 条，另有 {section.omitted_count} 条未展开</div>
            </div>
          </div>
        ) : null}
      </div>
    </section>
  );
};

const TextActionRow: React.FC<{
  field: PluginSettingsFieldItem;
  disabled: boolean;
  busy: boolean;
  onSave: (val: string) => Promise<void>;
}> = ({ field, disabled, busy, onSave }) => {
  const initial: string = typeof field.value === 'string' ? field.value : '';
  const [val, setVal] = useState<string>(initial);
  useEffect(() => {
    setVal(initial);
  }, [initial]);
  const changed: boolean = val !== initial;
  return (
    <div className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
      <div className="st-item-t">
        <div className="st-item-l">{field.label}</div>
        {field.description ? <div className="st-item-d">{field.description}</div> : null}
      </div>
      <div className="plg-ctrl-slot">
        <input
          type="text"
          className="plg-input"
          value={val}
          disabled={disabled || busy || field.disabled}
          placeholder={field.placeholder}
          aria-label={field.label}
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setVal(e.target.value)}
        />
        {changed ? (
          <button
            type="button"
            className="btn sm pri"
            disabled={disabled || busy}
            onClick={() => void onSave(val)}
          >
            {busy ? '保存中…' : '保存'}
          </button>
        ) : null}
      </div>
    </div>
  );
};

const StatusCopyBox: React.FC<{
  fieldKey: string;
  text: string;
  label: string;
}> = ({ fieldKey, text, label }) => {
  const [copied, setCopied] = useState<boolean>(false);
  const timerRef = useRef<number | null>(null);

  const clearTimer = useCallback((): void => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  useEffect(() => clearTimer, [clearTimer]);

  useEffect(() => {
    clearTimer();
    setCopied(false);
  }, [text, clearTimer]);

  const handleCopy = async (): Promise<void> => {
    const ok: boolean = await copyText(text, { readonly: true });
    if (!ok) {
      clearTimer();
      setCopied(false);
      toast.error('复制失败，请手动选中命令复制');
      return;
    }
    setCopied(true);
    clearTimer();
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      setCopied(false);
    }, 2000);
  };

  return (
    <div className="plg-copy-box" data-testid={`plugin-page-copy-${fieldKey}`}>
      <pre className="plg-copy-cmd" data-testid={`plugin-page-copy-text-${fieldKey}`}>{text}</pre>
      <button
        type="button"
        className={`btn sm plg-copy-btn${copied ? ' copied' : ''}`}
        data-testid={`plugin-page-copy-btn-${fieldKey}`}
        onClick={() => void handleCopy()}
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        <span>{copied ? '已复制' : label}</span>
      </button>
    </div>
  );
};

export const PluginSettingsPage: React.FC<{
  pluginId: string;
  pluginName: string;
  page: PluginSettingsPageEntry;
  modelCatalog: readonly ModelCatalogHarness[];
  fallbackModelOptions: ReadonlyArray<{ value: string; label: string }>;
  offline: boolean;
  /** 在插件详情页里就地展开：不画返回键、标题栏和刷新键，只留一行小标题 */
  inline?: boolean;
  /** 当前运行模式暂不支持该子页时的柔和说明（不发起注定报错的 RPC、不展示红框） */
  unavailableNotice?: string | null;
}> = ({
  pluginId,
  pluginName,
  page,
  modelCatalog,
  fallbackModelOptions,
  offline,
  inline = false,
  unavailableNotice = null,
}) => {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [loading, setLoading] = useState<boolean>(!unavailableNotice);
  const [view, setView] = useState<PluginSettingsViewData | null>(null);
  const [errMsg, setErrMsg] = useState<string>('');
  const [errCode, setErrCode] = useState<string>('');
  const [busyKey, setBusyKey] = useState<string>('');
  const catalogTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (catalogTimerRef.current !== null) {
      window.clearTimeout(catalogTimerRef.current);
      catalogTimerRef.current = null;
    }
  }, []);

  const refreshModelCatalog = useCallback((data?: Record<string, unknown>): void => {
    void qc.invalidateQueries({ queryKey: SETTINGS_KEY });
    if (data?.refresh_plugin === true) {
      void qc.invalidateQueries({ queryKey: PLUGINS_INDEX_KEY });
      void qc.invalidateQueries({ queryKey: pluginDetailKey(pluginId) });
    }
    if (catalogTimerRef.current !== null) window.clearTimeout(catalogTimerRef.current);
    catalogTimerRef.current = window.setTimeout(() => {
      catalogTimerRef.current = null;
      void qc.invalidateQueries({ queryKey: SETTINGS_KEY });
    }, 1500);
  }, [pluginId, qc]);

  const loadView = useCallback(async (silent = false): Promise<void> => {
    if (!silent) setLoading(true);
    setErrMsg('');
    setErrCode('');
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'workbench_view',
          plugin_id: pluginId,
          entry_id: page.id,
          route: page.route || page.id,
        },
      },
      qc,
    );
    setLoading(false);
    if (res.phase !== 'done') {
      setErrMsg(res.message || '设置页没读出来，稍后再试');
      return;
    }
    const data = (res.data ?? {}) as PluginSettingsViewData;
    if (data.ok === false || data.error_code) {
      setErrCode(data.error_code || 'rpc_error');
      setErrMsg(data.error_text || data.reauth_hint || '插件暂时无法提供设置数据');
      return;
    }
    setView(data);
  }, [pluginId, page.id, page.route, qc]);

  useEffect(() => {
    if (unavailableNotice) {
      setLoading(false);
      setErrMsg('');
      setErrCode('');
      return;
    }
    void loadView(false);
  }, [loadView, unavailableNotice]);

  const runActionOutcome = useCallback(async (
    actionId: string,
    payload: Record<string, unknown>,
    keyForBusy: string,
  ): Promise<ManagedListActionOutcome> => {
    if (offline) {
      return { ok: false, error: '当前已离线，暂时不能修改' };
    }
    setBusyKey(keyForBusy);
    const res = await sendOp(
      {
        op_id: newOpId(),
        kind: 'plugin_op',
        payload: {
          action: 'workbench_action',
          plugin_id: pluginId,
          entry_id: page.id,
          action_id: actionId,
          client_action_id: newOpId().slice(0, 40),
          payload,
        },
      },
      qc,
    );
    setBusyKey('');
    if (res.phase !== 'done') {
      return { ok: false, error: res.message || '操作没成功' };
    }
    const data = (res.data ?? {}) as Record<string, unknown>;
    if (data.ok === false || typeof data.error_code === 'string') {
      return { ok: false, error: String(data.error_text || data.reauth_hint || '操作未通过') };
    }
    if (typeof data.toast === 'string' && data.toast) {
      toast.success(data.toast);
    }
    return { ok: true, data };
  }, [offline, pluginId, page.id, qc]);

  const runAction = useCallback(async (
    actionId: string,
    payload: Record<string, unknown>,
    keyForBusy: string,
  ): Promise<Record<string, unknown> | null> => {
    const out = await runActionOutcome(actionId, payload, keyForBusy);
    if (!out.ok) {
      toast.error(out.error || '操作没成功');
      return null;
    }
    if (out.data?.refresh_gateways === true || out.data?.refresh_plugin === true) {
      refreshModelCatalog(out.data);
    }
    return out.data ?? {};
  }, [refreshModelCatalog, runActionOutcome]);

  const pageTitle: string = view?.title || page.title;
  const backUrl = `${PLUGINS_TO}/${encodeURIComponent(pluginId)}`;

  return (
    <div className={inline ? 'plg-page-inline' : 'plg-root'} data-testid={`plugin-settings-page-${page.id}`}>
      {inline ? <h3 className="plg-sec-t">{pageTitle}</h3> : (<>
      <div className="plg-det-nav">
        <button
          type="button"
          className="plg-back-btn"
          data-testid="plugin-page-back"
          onClick={() => void navigate(backUrl)}
        >
          <ArrowLeft aria-hidden="true" />
          <span>返回 {pluginName}</span>
        </button>
      </div>

      <div className="plg-page-hd">
        <div>
          <h2 className="st-ph">{pageTitle}</h2>
          {view?.summary || page.description ? (
            <p className="st-lead">{view?.summary || page.description}</p>
          ) : null}
        </div>
        <button
          type="button"
          className="btn sm"
          disabled={loading || offline}
          data-testid="plugin-page-refresh"
          onClick={() => void loadView(false)}
        >
          <RefreshCw aria-hidden="true" />
          <span>刷新</span>
        </button>
      </div>
      </>)}

      {unavailableNotice ? (
        <div className="plg-notice neutral plg-block-gap" role="status" data-testid="plugin-page-unavailable">
          <Info aria-hidden="true" />
          <span>{unavailableNotice}</span>
        </div>
      ) : loading && !view ? (
        <div className="st-list st-card plg-block-gap" aria-busy="true">
          <div className="st-item"><div className="st-item-d">正在读…</div></div>
        </div>
      ) : errMsg ? (
        <div className="plg-notice fail plg-block-gap" role="alert" data-testid="plugin-page-error">
          <AlertTriangle aria-hidden="true" />
          <div className="plg-page-err-body">
            <span>{errMsg}</span>
            {errCode === 'auth_expired' || errCode === 'permission_denied' ? (
              <button
                type="button"
                className="btn sm pri"
                onClick={() => void navigate(`${backUrl}?action=login`)}
              >
                <LogIn aria-hidden="true" />
                <span>去登录</span>
              </button>
            ) : (
              <button type="button" className="btn sm" onClick={() => void loadView(false)}>重试</button>
            )}
          </div>
        </div>
      ) : (
        (view?.sections ?? []).map((sec: PluginSettingsSection) => {
          if (sec.kind === 'notice' && sec.text) {
            const cls = sec.tone === 'fail' ? 'fail' : sec.tone === 'warn' ? 'warn' : 'info';
            return (
              <div key={sec.id} className={`plg-notice ${cls} plg-block-gap`}>
                {sec.tone === 'info' ? <Info aria-hidden="true" /> : <AlertTriangle aria-hidden="true" />}
                <span>{sec.text}</span>
              </div>
            );
          }

          if (sec.kind === 'fields') {
            return (
              <section key={sec.id} className="st-sec" data-testid={`plugin-page-sec-${sec.id}`}>
                {sec.title ? <h3 className="st-h">{sec.title}</h3> : null}
                {sec.description ? <p className="st-lead">{sec.description}</p> : null}
                <div className="st-list st-card plg-block-gap">
                  {(sec.fields ?? []).map((field: PluginSettingsFieldItem) => {
                    const actionId = field.action_id || `set_${field.key}`;
                    const isBusy = busyKey === `field:${field.key}`;

                    if (field.type === 'boolean') {
                      return (
                        <ConfirmOffSwitch
                          key={field.key}
                          label={field.label}
                          description={field.description}
                          checked={Boolean(field.value)}
                          confirmOff={field.confirm_off}
                          disabled={offline || field.disabled}
                          busy={isBusy}
                          testId={`plugin-page-field-${field.key}`}
                          onChange={async (next: boolean) => {
                            const out = await runAction(actionId, { key: field.key, value: next }, `field:${field.key}`);
                            if (out) await loadView(true);
                          }}
                        />
                      );
                    }

                    if (field.type === 'model_binding') {
                      return (
                        <div key={field.key} className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
                          <div className="st-item-t">
                            <div className="st-item-l">{field.label}</div>
                            {field.description ? <div className="st-item-d">{field.description}</div> : null}
                          </div>
                          <div className="plg-ctrl-slot">
                            <PluginModelBindingPicker
                              title={field.label}
                              value={field.value}
                              outputType="object"
                              catalog={modelCatalog}
                              fallbackOptions={fallbackModelOptions}
                              disabled={offline || isBusy || field.disabled}
                              testId={`plugin-page-mb-${field.key}`}
                              onChange={(nextVal) => {
                                void runAction(actionId, { key: field.key, value: nextVal }, `field:${field.key}`)
                                  .then((out) => {
                                    if (out) void loadView(true);
                                  });
                              }}
                            />
                          </div>
                        </div>
                      );
                    }

                    if (field.type === 'select') {
                      const opts = field.options ?? [];
                      const cur = typeof field.value === 'string' ? field.value : '';
                      return (
                        <div key={field.key} className="st-item plg-item-ctrl" data-testid={`plugin-page-field-${field.key}`}>
                          <div className="st-item-t">
                            <div className="st-item-l">{field.label}</div>
                            {field.description ? <div className="st-item-d">{field.description}</div> : null}
                          </div>
                          <div className="plg-ctrl-slot">
                            {enumControlKind(opts.map((o) => o.label)) === 'seg' ? (
                              <div className="st-seg" role="group" aria-label={field.label}>
                                {opts.map((o) => (
                                  <button
                                    key={o.value}
                                    type="button"
                                    className={cur === o.value ? 'on' : ''}
                                    disabled={offline || isBusy || field.disabled}
                                    onClick={() => {
                                      if (o.value === cur) return;
                                      void runAction(actionId, { key: field.key, value: o.value }, `field:${field.key}`)
                                        .then((out) => { if (out) void loadView(true); });
                                    }}
                                  >
                                    {o.label}
                                  </button>
                                ))}
                              </div>
                            ) : (
                              <select
                                className="plg-select"
                                value={cur}
                                disabled={offline || isBusy || field.disabled}
                                aria-label={field.label}
                                onChange={(e: React.ChangeEvent<HTMLSelectElement>) => {
                                  void runAction(actionId, { key: field.key, value: e.target.value }, `field:${field.key}`)
                                    .then((out) => { if (out) void loadView(true); });
                                }}
                              >
                                {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                              </select>
                            )}
                          </div>
                        </div>
                      );
                    }

                    if (field.type === 'text') {
                      return (
                        <TextActionRow
                          key={field.key}
                          field={field}
                          disabled={offline}
                          busy={isBusy}
                          onSave={async (nextText: string) => {
                            const out = await runAction(actionId, { key: field.key, value: nextText }, `field:${field.key}`);
                            if (out) await loadView(true);
                          }}
                        />
                      );
                    }

                    // status 只读状态行；带 link_url 时能点的给链接，点不了的（本机地址、网页不在本机打开）只写地址；
                    // 带 copy_text 时在下方渲染等宽自动折行命令盒与一键复制按钮
                    const tone = TONE_CLASS[field.tone || 'stop'] || 'stop';
                    const linkHref: string = statusLinkHref(field.link_url, window.location.hostname);
                    const copySpec = statusCopySpec(field);
                    return (
                      <div
                        key={field.key}
                        className={`st-item plg-item-ctrl${copySpec ? ' plg-item-copy' : ''}`}
                        data-testid={`plugin-page-field-${field.key}`}
                      >
                        <div className="st-item-t">
                          <div className="st-item-l plg-title-inline">
                            <span>{field.label}</span>
                            {field.status_text ? (
                              <span className={`plg-pill short ${tone}`}>{field.status_text}</span>
                            ) : null}
                          </div>
                          {field.description ? <div className="st-item-d">{field.description}</div> : null}
                          {linkHref ? (
                            <div className="st-item-d">
                              <a href={linkHref} target="_blank" rel="noopener noreferrer" data-testid={`plugin-page-link-${field.key}`}>
                                {field.link_url}
                              </a>
                            </div>
                          ) : field.link_url ? (
                            <div className="st-item-d">在这台机器上打开：{field.link_url}</div>
                          ) : null}
                        </div>
                        {copySpec ? (
                          <StatusCopyBox fieldKey={field.key} text={copySpec.text} label={copySpec.label} />
                        ) : null}
                        {field.button_label && field.button_action_id ? (
                          <div className="plg-ctrl-slot">
                            <button
                              type="button"
                              className="btn sm"
                              disabled={offline || isBusy || field.disabled}
                              onClick={() => {
                                void runAction(field.button_action_id!, { key: field.key }, `field:${field.key}`)
                                  .then((out) => { if (out) void loadView(true); });
                              }}
                            >
                              {field.button_label}
                            </button>
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          }

          if (sec.kind === 'remote_list') {
            return (
              <PluginRemoteList
                key={sec.id}
                sectionId={sec.id}
                title={sec.title}
                description={sec.description}
                searchPlaceholder={sec.search_placeholder}
                emptyText={sec.empty_text}
                addOptions={sec.add_options}
                items={sec.items ?? []}
                disabled={offline}
                onSearch={async (query, opts) => {
                  const actId = sec.search_action_id || 'search';
                  const res = await sendOp(
                    {
                      op_id: newOpId(),
                      kind: 'plugin_op',
                      payload: {
                        action: 'workbench_view',
                        plugin_id: pluginId,
                        entry_id: page.id,
                        route: `${page.route || page.id}:${actId}`,
                        params: { section_id: sec.id, query, options: opts },
                      },
                    },
                    qc,
                  );
                  if (res.phase !== 'done') {
                    throw new Error(res.message || '查找失败');
                  }
                  const data = (res.data ?? {}) as Record<string, unknown>;
                  if (data.ok === false || typeof data.error_code === 'string') {
                    throw new Error(String(data.error_text || '查找失败'));
                  }
                  return Array.isArray(data.candidates) ? (data.candidates as PluginRemoteListCandidate[]) : [];
                }}
                onAdd={async (cand, opts) => {
                  const out = await runAction(
                    sec.add_action_id || 'add',
                    { section_id: sec.id, id: cand.id, candidate: cand, options: opts },
                    `rl:add:${cand.id}`,
                  );
                  if (out) {
                    await loadView(true);
                    return true;
                  }
                  return false;
                }}
                onTogglePause={async (item: PluginRemoteListItem, pause: boolean) => {
                  const actId = pause ? (sec.pause_action_id || 'pause') : (sec.resume_action_id || 'resume');
                  const out = await runAction(actId, { section_id: sec.id, id: item.id, paused: pause }, `rl:pause:${item.id}`);
                  if (out) await loadView(true);
                }}
                onRemove={async (item: PluginRemoteListItem) => {
                  const out = await runAction(sec.remove_action_id || 'remove', { section_id: sec.id, id: item.id }, `rl:rm:${item.id}`);
                  if (out) await loadView(true);
                }}
              />
            );
          }

          if (sec.kind === 'managed_list') {
            return (
              <ManagedListSection
                key={sec.id}
                section={sec}
                disabled={offline}
                onAction={runActionOutcome}
                onChanged={async (data) => {
                  await loadView(true);
                  refreshModelCatalog(data);
                }}
              />
            );
          }

          return null;
        })
      )}
    </div>
  );
};
