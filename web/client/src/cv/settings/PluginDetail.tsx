/**
 * 插件详情页（样张 A：单列点进去）：
 * - 页头：类别图标、名字、一句话、启停开关、⋯（查看日志、重启只给有常驻进程的、卸载在菜单里原地二次确认）；
 * - 出问题时页头下一条提示：说影响和下一步，只给一个按钮（出错、版本不兼容、要登录、要配置、有新版本要多给权限）；
 * - 下面直接是这个插件的全部配置：一行账号、行内配置各成一组、插件设置页就地展开、清单字段、密钥；改一项存一项；
 * - 页脚一行：版本 · 发布方 · 权限与说明（点开几句人话）。回滚、自动升级开关、检查更新、插件 ID 和运行方式不上页面。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ChevronLeft,
  FileText,
  Info,
  MoreHorizontal,
  RefreshCw,
  Trash2,
  X,
} from 'lucide-react';
import type {
  ModelCatalogHarness,
  PluginActiveOp,
  PluginConfigFieldSchema,
  PluginConfigSchema,
  PluginDetailData,
  PluginDetailRow,
  PluginIndexItem,
  PluginSecretMeta,
  PluginSettingsPageEntry,
  SettingsConfigPage,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId, useSettings } from '@client/src/hooks/use-workbench';
import { usePluginDetail } from '@client/src/hooks/use-plugins';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { Switch } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Sheet } from '../m/Sheet';
import { toast } from 'sonner';
import { clearImChatCache } from '../imChat';
import { accountSummaryOf, type AuthStep } from '../pluginAuth';
import {
  PLUGINS_TO,
  cloneConfigValues,
  enumControlKind,
  formatPluginPublisher,
  formatPluginVersion,
  isConfigDirty,
  plainPermissionLines,
  pluginKindOf,
  pluginPageUnavailableNotice,
  readConfigPath,
  resolveOptimisticEnabled,
  safeHttpsUrl,
  schemaFieldAt,
  shouldClearOptimisticToggle,
  validateConfigSchema,
  writeConfigPath,
  type OptimisticToggleState,
  type PluginKind,
} from '../plugins';
import { sendOp } from '../sendOp';
import { PluginKindIcon } from './PluginKindIcon';
import { PluginLogsDrawer } from './PluginLogsDrawer';
import { ConfirmOffSwitch, PluginModelBindingPicker } from './PluginSettingsControls';
import { PluginSettingsPage } from './PluginSettingsPage';
import { PluginAuthDialog, PluginPreviewModal, PluginSecretModal } from './PluginModals';

/** 从现有设置页 config 提取本机可用模型选项（供 format: "model" 字段选择，不硬编码模型名） */
function extractModelOptions(cfg: SettingsConfigPage | undefined): Array<{ value: string; label: string }> {
  if (!cfg) return [];
  const seen = new Set<string>();
  const out: Array<{ value: string; label: string }> = [{ value: '', label: '跟随默认模型' }];
  const collect = (rows: ReadonlyArray<{ key: string; options?: ReadonlyArray<{ value: string; text: string }> }> | undefined): void => {
    for (const r of rows ?? []) {
      if (!/(?:^|_)model$/u.test(r.key)) continue;
      for (const opt of r.options ?? []) {
        if (!opt.value || seen.has(opt.value)) continue;
        seen.add(opt.value);
        out.push({ value: opt.value, label: opt.text || opt.value });
      }
    }
  };
  collect(cfg.topic?.rows);
  collect(cfg.main?.rows);
  collect(cfg.lead?.rows);
  return out;
}

const TagArrayInput: React.FC<{
  values: string[];
  placeholder?: string;
  disabled?: boolean;
  onChange: (next: string[]) => void;
}> = ({ values, placeholder, disabled, onChange }) => {
  const [input, setInput] = useState<string>('');
  const composingRef = useRef<boolean>(false);

  const commit = (): void => {
    const clean: string = input.trim();
    if (!clean) return;
    if (!values.includes(clean)) onChange([...values, clean]);
    setInput('');
  };

  return (
    <div className="plg-tags-wrap">
      <div className="plg-tags-list">
        {values.map((tag: string) => (
          <span key={tag} className="plg-tag-item short">
            <span>{tag}</span>
            {!disabled ? (
              <button
                type="button"
                className="plg-tag-rm"
                aria-label={`移除 ${tag}`}
                onClick={() => onChange(values.filter((x: string) => x !== tag))}
              >
                <X aria-hidden="true" />
              </button>
            ) : null}
          </span>
        ))}
      </div>
      <div className="plg-tags-add">
        <input
          type="text"
          className="plg-input"
          value={input}
          disabled={disabled}
          placeholder={placeholder || '输入后回车添加'}
          onCompositionStart={() => { composingRef.current = true; }}
          onCompositionEnd={() => { composingRef.current = false; }}
          onChange={(e: React.ChangeEvent<HTMLInputElement>) => setInput(e.target.value)}
          onKeyDown={(e: React.KeyboardEvent<HTMLInputElement>) => {
            if (e.key === 'Enter' && !composingRef.current) {
              e.preventDefault();
              commit();
            }
          }}
        />
        <button type="button" className="btn sm" disabled={disabled || !input.trim()} onClick={commit}>
          添加
        </button>
      </div>
    </div>
  );
};

const NumberFieldInput: React.FC<{
  value: unknown;
  integer: boolean;
  min?: number;
  max?: number;
  disabled?: boolean;
  hasErr?: boolean;
  onChange: (next: number | undefined) => void;
}> = ({ value, integer, min, max, disabled, hasErr, onChange }) => {
  const [buf, setBuf] = useState<string>(() => (typeof value === 'number' && Number.isFinite(value) ? String(value) : ''));

  useEffect(() => {
    const curParsed: number = Number(buf);
    if (typeof value === 'number' && Number.isFinite(value)) {
      if (buf === '' || curParsed !== value) setBuf(String(value));
    } else if (value === undefined || value === null) {
      if (buf !== '' && buf !== '-') setBuf('');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  return (
    <div className="plg-num-wrap">
      <input
        type="text"
        inputMode={integer ? 'numeric' : 'decimal'}
        className={`plg-input num${hasErr ? ' err' : ''}`}
        disabled={disabled}
        value={buf}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => {
          const raw: string = e.target.value;
          setBuf(raw);
          const trimmed: string = raw.trim();
          if (!trimmed) {
            onChange(undefined);
            return;
          }
          if (trimmed === '-' || trimmed === '.' || trimmed === '-.') return;
          const n: number = Number(trimmed);
          if (Number.isFinite(n)) onChange(n);
        }}
      />
      {min !== undefined || max !== undefined ? (
        <span className="plg-num-hint">
          {[min !== undefined ? `最小 ${min}` : '', max !== undefined ? `最大 ${max}` : ''].filter(Boolean).join('，')}
        </span>
      ) : null}
    </div>
  );
};

const SchemaFieldRow: React.FC<{
  path: string;
  field: PluginConfigFieldSchema;
  value: unknown;
  error?: string;
  modelOptions: ReadonlyArray<{ value: string; label: string }>;
  modelCatalog: readonly ModelCatalogHarness[];
  disabled: boolean;
  onChange: (next: unknown) => void;
}> = ({ path, field, value, error, modelOptions, modelCatalog, disabled, onChange }) => {
  const locked: boolean = disabled || field.readonly === true;
  const effectiveVal: unknown = value !== undefined ? value : field.default;

  if (field.type === 'boolean') {
    const on: boolean = Boolean(effectiveVal);
    if (field.confirm_off) {
      return (
        <ConfirmOffSwitch
          label={field.title || path}
          description={field.description}
          checked={on}
          confirmOff={field.confirm_off}
          disabled={locked}
          error={error}
          testId={`plugin-field-${path}`}
          onChange={(next: boolean) => onChange(next)}
        />
      );
    }
    return (
      <div className="st-item plg-item-inline" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
          {error ? <div className="plg-field-err">{error}</div> : null}
        </div>
        <Switch
          checked={on}
          aria-label={field.title}
          disabled={locked}
          onCheckedChange={(next: boolean) => onChange(next)}
        />
      </div>
    );
  }

  let control: React.ReactNode = null;
  if (field.format === 'model_binding') {
    control = (
      <PluginModelBindingPicker
        title={field.title || path}
        value={effectiveVal}
        outputType={field.type === 'string' ? 'string' : 'object'}
        catalog={modelCatalog}
        fallbackOptions={modelOptions}
        disabled={locked}
        hasErr={Boolean(error)}
        testId={`plugin-field-mb-${path}`}
        onChange={(next) => onChange(next)}
      />
    );
  } else if (field.type === 'string' && field.format === 'model') {
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    const hasCur: boolean = !cur || modelOptions.some((m) => m.value === cur);
    control = (
      <select
        className={`plg-select${error ? ' err' : ''}`}
        value={cur}
        disabled={locked}
        aria-label={field.title}
        onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
      >
        {modelOptions.map((m) => (
          <option key={m.value || '__default__'} value={m.value}>{m.label}</option>
        ))}
        {!hasCur ? <option value={cur}>{cur}</option> : null}
      </select>
    );
  } else if (field.type === 'string' && (field.enum?.length || field.oneOf?.length)) {
    const opts: Array<{ value: string; label: string }> = field.oneOf?.length
      ? field.oneOf.map((o) => ({ value: o.const, label: o.title || o.const }))
      : (field.enum ?? []).map((v: string) => ({ value: v, label: v }));
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    if (enumControlKind(opts.map((o) => o.label)) === 'seg') {
      control = (
        <div className="st-seg" role="group" aria-label={field.title}>
          {opts.map((o) => (
            <button
              key={o.value}
              type="button"
              className={cur === o.value ? 'on' : ''}
              disabled={locked}
              onClick={() => onChange(o.value)}
            >
              {o.label}
            </button>
          ))}
        </div>
      );
    } else {
      control = (
        <select
          className={`plg-select${error ? ' err' : ''}`}
          value={cur}
          disabled={locked}
          aria-label={field.title}
          onChange={(e: React.ChangeEvent<HTMLSelectElement>) => onChange(e.target.value)}
        >
          {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      );
    }
  } else if (field.type === 'string' && field.multiline) {
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    return (
      <div className="st-item plg-item-stack" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
        </div>
        <textarea
          className={`plg-textarea${error ? ' err' : ''}`}
          rows={3}
          disabled={locked}
          maxLength={field.max_length}
          placeholder={field.placeholder}
          value={cur}
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => onChange(e.target.value)}
        />
        <div className="plg-textarea-foot">
          {error ? <span className="plg-field-err">{error}</span> : <span />}
          {field.max_length ? <span className="mono plg-char-cnt">{cur.length}/{field.max_length}</span> : null}
        </div>
      </div>
    );
  } else if (field.type === 'string') {
    const cur: string = typeof effectiveVal === 'string' ? effectiveVal : '';
    const mono: boolean = field.format === 'uri' || field.format === 'email';
    control = (
      <input
        type={field.format === 'email' ? 'email' : field.format === 'uri' ? 'url' : 'text'}
        className={`plg-input${mono ? ' mono' : ''}${error ? ' err' : ''}`}
        disabled={locked}
        placeholder={field.placeholder}
        aria-label={field.title}
        value={cur}
        onChange={(e: React.ChangeEvent<HTMLInputElement>) => onChange(e.target.value)}
      />
    );
  } else if (field.type === 'number' || field.type === 'integer') {
    control = (
      <NumberFieldInput
        value={effectiveVal}
        integer={field.type === 'integer'}
        min={field.minimum}
        max={field.maximum}
        disabled={locked}
        hasErr={Boolean(error)}
        onChange={onChange}
      />
    );
  } else if (field.type === 'array' && field.items?.enum?.length) {
    const picked: string[] = Array.isArray(effectiveVal) ? effectiveVal.map(String) : [];
    const labels: Record<string, string> = field.items.enum_labels ?? {};
    return (
      <div className="st-item plg-item-stack" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
        </div>
        <div className="plg-choice-group" role="group" aria-label={field.title}>
          {field.items.enum.map((opt: string) => {
            const on: boolean = picked.includes(opt);
            return (
              <button
                key={opt}
                type="button"
                className={`plg-choice${on ? ' on' : ''}`}
                aria-pressed={on}
                disabled={locked}
                onClick={() => onChange(on ? picked.filter((x: string) => x !== opt) : [...picked, opt])}
              >
                {labels[opt] ?? opt}
              </button>
            );
          })}
        </div>
        {error ? <div className="plg-field-err">{error}</div> : null}
      </div>
    );
  } else if (field.type === 'array') {
    const picked: string[] = Array.isArray(effectiveVal) ? effectiveVal.map(String) : [];
    return (
      <div className="st-item plg-item-stack" data-field-path={path}>
        <div className="st-item-t">
          <div className="st-item-l">{field.title}</div>
          {field.description ? <div className="st-item-d">{field.description}</div> : null}
        </div>
        <TagArrayInput
          values={picked}
          placeholder={field.placeholder}
          disabled={locked}
          onChange={onChange}
        />
        {error ? <div className="plg-field-err">{error}</div> : null}
      </div>
    );
  }

  return (
    <div className="st-item plg-item-ctrl" data-field-path={path}>
      <div className="st-item-t">
        <div className="st-item-l">{field.title}</div>
        {field.description ? <div className="st-item-d">{field.description}</div> : null}
        {error ? <div className="plg-field-err">{error}</div> : null}
      </div>
      <div className="plg-ctrl-slot">{control}</div>
    </div>
  );
};

/** 文本、数字、标签输入改完停一会儿再存；开关、选项、模型一改就存 */
const SAVE_DEBOUNCE_MS = 800;
function savesLater(field: PluginConfigFieldSchema | undefined): boolean {
  if (!field) return false;
  if (field.format === 'model' || field.format === 'model_binding') return false;
  if (field.type === 'string') return !(field.enum?.length || field.oneOf?.length);
  return field.type === 'number' || field.type === 'integer' || (field.type === 'array' && !field.items?.enum?.length);
}

/** 权限与说明：几句人话、联网、本机目录、插件 ID 和说明主页；从页脚点开 */
const PluginPermsDialog: React.FC<{ detail: PluginDetailData; name: string; onClose: () => void }> = ({ detail, name, onClose }) => {
  const desktop: boolean = useIsDesktop();
  const plain = plainPermissionLines(detail.meta.permissions);
  const home: string | null = safeHttpsUrl(detail.meta.homepage);
  const risk: string = detail.meta.unofficial_protocol && detail.meta.risk_summary ? detail.meta.risk_summary : '';
  const metaLine: string = [name, formatPluginVersion(detail.meta.version), formatPluginPublisher(detail.meta.publisher, detail.meta.source)].filter(Boolean).join(' · ');
  const body = (
    <>
      {plain.lines.length ? <ul className="plg-plain-list">{plain.lines.map((t: string) => <li key={t}>{t}</li>)}</ul> : null}
      {risk ? <div className="plg-risk-card"><p>{risk}</p></div> : null}
      {plain.network ? <p className="plg-plain-note">联网：{plain.network}</p> : null}
      {plain.dirs.map((d: string) => <p key={d} className="plg-plain-note">用到本机目录：{d}</p>)}
      <p className="plg-plain-note">
        插件 ID：<span className="mono">{detail.id}</span>
        {home ? <> · <a className="st-inline-link" href={home} target="_blank" rel="noopener noreferrer">说明主页</a></> : null}
      </p>
    </>
  );

  if (desktop) {
    return (
      <>
        <RouteCloseGuard open onClose={onClose} />
        <Dialog open onOpenChange={(next: boolean) => { if (!next) onClose(); }}>
          <DialogContent
            hideHeader
            noPadding
            size="sm"
            title="权限与说明"
            aria-label="权限与说明"
            data-testid="plugin-perms-dialog"
            className="plg-modal sm"
          >
            <header className="plg-modal-hd">
              <div>
                <h3>权限与说明</h3>
                <p>{metaLine}</p>
              </div>
              <button type="button" className="plg-ico-close" aria-label="关闭" onClick={onClose}>
                <X aria-hidden="true" />
              </button>
            </header>
            <div className="plg-modal-bd">{body}</div>
          </DialogContent>
        </Dialog>
      </>
    );
  }

  return (
    <Sheet open onClose={onClose} title="权限与说明" className="plg-sheet">
      <div className="plg-modal-bd" data-testid="plugin-perms-dialog">
        {metaLine ? <p className="plg-plain-note" style={{ marginTop: 0, marginBottom: 8 }}>{metaLine}</p> : null}
        {body}
      </div>
    </Sheet>
  );
};

export const PluginDetail: React.FC<{
  pluginId: string;
  pageId?: string;
  summaryItem?: PluginIndexItem;
  activeOp?: PluginActiveOp;
  offline: boolean;
  autoOpenAuth?: boolean;
  /** 深链 ?action=login&track=<id>：只走登录的这一步 */
  autoAuthTrack?: string;
  autoOpenLogs?: boolean;
  onConsumeAutoAuth?: () => void;
}> = ({
  pluginId,
  pageId,
  summaryItem,
  activeOp,
  offline,
  autoOpenAuth = false,
  autoAuthTrack = '',
  autoOpenLogs = false,
  onConsumeAutoAuth,
}) => {
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const settingsQ = useSettings();
  const detailQ = usePluginDetail(pluginId, true);
  const detail: PluginDetailData | null = detailQ.data?.data ?? null;

  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string>('');
  const [saving, setSaving] = useState<boolean>(false);
  const [toggleBusy, setToggleBusy] = useState<boolean>(false);
  const [optimisticToggle, setOptimisticToggle] = useState<OptimisticToggleState | null>(null);
  const toggleBusyRef = useRef<boolean>(false);
  const detailRevRef = useRef<string>('');
  detailRevRef.current = detail?.rev ?? '';
  const [menuOpen, setMenuOpen] = useState<boolean>(false);
  const [askUninstall, setAskUninstall] = useState<boolean>(false);
  const [uninstallBusy, setUninstallBusy] = useState<boolean>(false);
  const [permsOpen, setPermsOpen] = useState<boolean>(false);
  const [logsOpen, setLogsOpen] = useState<boolean>(autoOpenLogs);
  const [authSteps, setAuthSteps] = useState<AuthStep[] | null>(null);
  const [editingSecret, setEditingSecret] = useState<PluginSecretMeta | null>(null);
  const [upgradeModalOpen, setUpgradeModalOpen] = useState<boolean>(false);

  // 服务端配置换了版本、而本页没有正在等着存的改动时，才用服务端的值刷新
  const savedConfigRef = useRef<Record<string, unknown>>({});
  const draftRef = useRef<Record<string, unknown>>({});
  const loadedPluginRef = useRef<string>('');
  const saveTimerRef = useRef<number>(0);
  draftRef.current = draft;

  useEffect(() => {
    if (!detail) return;
    if (loadedPluginRef.current !== detail.id || !isConfigDirty(savedConfigRef.current, draftRef.current)) {
      loadedPluginRef.current = detail.id;
      const cloned = cloneConfigValues(detail.config_values ?? {});
      savedConfigRef.current = cloned;
      setDraft(cloneConfigValues(cloned));
      setFieldErrors({});
      setSaveError('');
    }
  }, [detail?.id, detail?.rev]);

  useEffect(() => () => {
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
  }, []);

  useEffect(() => {
    setOptimisticToggle(null);
  }, [pluginId]);

  useEffect(() => {
    if (!detail) return;
    if (shouldClearOptimisticToggle(detail.enabled, optimisticToggle, detail.rev)) {
      setOptimisticToggle(null);
    }
  }, [detail, optimisticToggle]);

  // 深链 ?action=login 或安装完 op.next === 'auth' 时自动拉起登录弹窗（只触发一次）
  const authAutoTriggeredRef = useRef<boolean>(false);
  useEffect(() => {
    if (!autoOpenAuth || authAutoTriggeredRef.current || !detail) return;
    authAutoTriggeredRef.current = true;
    const tracks = detail.auth_tracks ?? [];
    const picked = autoAuthTrack ? tracks.find((t) => t.track_id === autoAuthTrack) : undefined;
    const planned: AuthStep[] = accountSummaryOf(tracks).steps;
    setAuthSteps(picked ? [{ trackId: picked.track_id, label: picked.label }] : (planned.length ? planned : [{}]));
    onConsumeAutoAuth?.();
  }, [autoOpenAuth, autoAuthTrack, detail, onConsumeAutoAuth]);

  // 旧链接 /settings/plugins/<id>/pages/<页> 落到本页时，滚到那一组设置
  useEffect(() => {
    if (!pageId || !detail) return;
    window.requestAnimationFrame(() => {
      document.querySelector(`[data-plugin-page="${CSS.escape(pageId)}"]`)?.scrollIntoView({ block: 'start' });
    });
  }, [pageId, detail?.id]);

  const closeMenu = useCallback(() => {
    if (uninstallBusy) return;
    setMenuOpen(false);
    setAskUninstall(false);
  }, [uninstallBusy]);

  const rawCfg = settingsQ.data?.data?.config;
  const settingsCfg: SettingsConfigPage | undefined = rawCfg && !('error' in rawCfg) ? rawCfg : undefined;
  const modelOptions = useMemo(() => extractModelOptions(settingsCfg), [settingsCfg]);
  const modelCatalog: readonly ModelCatalogHarness[] = settingsCfg?.model_catalog ?? [];

  const pluginName: string = detail?.name || summaryItem?.name || pluginId;
  const pluginSummary: string = detail?.summary || summaryItem?.summary || '';

  const saveNow = useCallback(async (): Promise<void> => {
    if (!detail || offline) return;
    const values: Record<string, unknown> = draftRef.current;
    if (!isConfigDirty(savedConfigRef.current, values)) return;
    const localErrors = validateConfigSchema(detail.config_schema, values);
    setFieldErrors(localErrors);
    if (Object.keys(localErrors).length) return;
    setSaving(true);
    setSaveError('');
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'config_save', plugin_id: pluginId, config: values, check: true } },
      qc,
      undefined,
      undefined,
      25_000,
    );
    setSaving(false);
    const body = res.data as { ok?: boolean; field_errors?: Record<string, string>; check_error?: string; check_warning?: string; cleared_secrets?: string[] } | undefined;
    if (res.phase !== 'done' || body?.ok === false) {
      if (body?.field_errors) setFieldErrors(body.field_errors);
      setSaveError(`没存上：${body?.check_error || res.message || '插件没通过检查'}。改动还留在页面上，改好会再存`);
      return;
    }
    savedConfigRef.current = cloneConfigValues(values);
    if (body?.check_warning) {
      // 检查过了但插件有话要说（比如版本旧了缺功能）：存上了，提醒照样给人看。
      toast.warning(`已保存，检查有提醒：${body.check_warning}`);
      return;
    }
    toast.success(body?.cleared_secrets?.length ? `已保存；地址换了，旧密钥已清掉：${body.cleared_secrets.join('、')}` : '已保存');
  }, [detail, offline, pluginId, qc]);

  const onField = (path: string, field: PluginConfigFieldSchema | undefined, nextVal: unknown): void => {
    setDraft((prev) => writeConfigPath(prev, path, nextVal));
    draftRef.current = writeConfigPath(draftRef.current, path, nextVal);
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
    saveTimerRef.current = window.setTimeout(() => void saveNow(), savesLater(field) ? SAVE_DEBOUNCE_MS : 0);
  };

  const setEnabled = async (next: boolean): Promise<void> => {
    if (toggleBusyRef.current || offline) return;
    toggleBusyRef.current = true;
    setToggleBusy(true);
    setOptimisticToggle({ target: next, baseRev: detailRevRef.current, pending: true });
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'toggle', plugin_id: pluginId, enabled: next } },
      qc,
    );
    toggleBusyRef.current = false;
    setToggleBusy(false);
    if (res.phase !== 'done') {
      setOptimisticToggle(null);
      toast.error(`没办成：${res.message || '开关没切过去'}`);
      return;
    }
    setOptimisticToggle((cur: OptimisticToggleState | null) => (cur ? { ...cur, pending: false } : null));
    void detailQ.refetch();
    if (next) toast.success(`已开启${pluginName}`);
    else toast.success(`已停用${pluginName}`, { action: { label: '撤销', onClick: () => void setEnabled(true) } });
  };

  const onRestart = async (): Promise<void> => {
    setMenuOpen(false);
    if (offline) return;
    const res = await sendOp({ op_id: newOpId(), kind: 'plugin_op', payload: { action: 'restart', plugin_id: pluginId } }, qc);
    if (res.phase !== 'done') {
      toast.error(`没办成：${res.message || '重启没成功'}`);
      return;
    }
    toast.success(`${pluginName}重启好了`);
  };

  const onUninstall = async (): Promise<void> => {
    if (uninstallBusy || offline) return;
    setUninstallBusy(true);
    const res = await sendOp(
      { op_id: newOpId(), kind: 'plugin_op', payload: { action: 'uninstall', plugin_id: pluginId, keep_data: true } },
      qc,
    );
    setUninstallBusy(false);
    if (res.phase !== 'done') {
      toast.error(`没办成：${res.message || '卸载没成功'}`);
      return;
    }
    setMenuOpen(false);
    toast.success(`已卸载${pluginName}`);
    void navigate(PLUGINS_TO);
  };

  // 一个账号一次退出：不带 track_id，宿主把这个插件的每份凭证都清掉，并清空该插件的本地聊天缓存
  const onLogout = async (): Promise<void> => {
    if (offline) return;
    const res = await sendOp({ op_id: newOpId(), kind: 'plugin_op', payload: { action: 'auth_logout', plugin_id: pluginId } }, qc);
    if (res.phase !== 'done') {
      toast.error(`没办成：${res.message || '退出没成功'}`);
      return;
    }
    void clearImChatCache({ pluginId });
    toast.success('已退出登录');
  };

  // 登录弹窗的回调用 useCallback 定住：弹窗自己也不依赖它们，这里再稳一层
  const closeAuth = useCallback((): void => setAuthSteps(null), []);
  const refetchDetail = detailQ.refetch;
  const authDone = useCallback((): void => {
    setAuthSteps(null);
    void refetchDetail();
  }, [refetchDetail]);
  const authToLogs = useCallback((): void => {
    setAuthSteps(null);
    setLogsOpen(true);
  }, []);

  // 配置分组：行内配置（detail_rows）各成一组，剩下的顶层字段一组，1 层 object 各成一组
  const schemaSections = useMemo(() => {
    const schema: PluginConfigSchema | undefined = detail?.config_schema;
    if (!schema?.properties) return { flat: [] as Array<[string, PluginConfigFieldSchema]>, groups: [] as Array<[string, PluginConfigFieldSchema]> };
    const inRows: Set<string> = new Set((detail?.detail_rows ?? []).flatMap((r: PluginDetailRow) => r.fields));
    const flat: Array<[string, PluginConfigFieldSchema]> = [];
    const groups: Array<[string, PluginConfigFieldSchema]> = [];
    for (const [k, f] of Object.entries(schema.properties)) {
      if (f.type === 'object' && f.format !== 'model_binding' && f.properties) {
        const rest = Object.entries(f.properties).filter(([sk]) => !inRows.has(`${k}.${sk}`));
        if (rest.length) groups.push([k, { ...f, properties: Object.fromEntries(rest) }]);
      } else if (!inRows.has(k)) {
        flat.push([k, f]);
      }
    }
    return { flat, groups };
  }, [detail?.config_schema, detail?.detail_rows]);

  if (detailQ.isLoading && !detail) {
    return (
      <div className="plg-root plg-det" aria-busy="true">
        <div className="st-skel">
          <div className="st-skel-bar short" />
          <div className="st-skel-card">
            <div className="st-skel-row" />
            <div className="st-skel-row" />
          </div>
        </div>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="plg-root plg-det">
        <div className="st-empty">
          <p>没找到这个插件，可能刚卸载，或者还没同步过来。</p>
          <button type="button" className="btn sm" onClick={() => void detailQ.refetch()}>再读一次</button>
          <button type="button" className="btn sm" onClick={() => void navigate(PLUGINS_TO)}>回插件列表</button>
        </div>
      </div>
    );
  }

  const isBuiltin: boolean = detail.meta.runtime_kind === 'builtin';
  const hasProcess: boolean = detail.meta.runtime_kind === 'process';
  const pluginKind: PluginKind = pluginKindOf(detail.meta);
  const settingsPages: readonly PluginSettingsPageEntry[] = detail.settings_pages ?? summaryItem?.settings_pages ?? [];
  // 登录不管底下要几份凭证，对外都只是一行账号：一句状态、一个登录或重新登录、一个退出
  const authTracks = detail.auth_tracks ?? [];
  const account = accountSummaryOf(authTracks);
  const accountTitle: string = detail.auth_title || '账号';
  const status = detail.status;
  const effectiveEnabled: boolean = resolveOptimisticEnabled(detail.enabled, optimisticToggle);
  const feishuEnabled: boolean | undefined = settingsQ.data?.data?.feishu_enabled;
  const needsLogin: boolean = effectiveEnabled && authTracks.length > 0 && account.canLogin && account.tone !== 'done';
  const upgradeAsk: boolean = Boolean(detail.updates.available_version && detail.updates.upgrade_state === 'needs_permission');

  // 出问题时页头下一条提示：说影响和下一步，只给一个按钮
  let banner: React.ReactNode = null;
  if (effectiveEnabled && (status === 'error' || status === 'error_paused')) {
    banner = (
      <div className="plg-banner fail" role="alert" data-testid="plugin-banner">
        <AlertTriangle aria-hidden="true" />
        <span>{detail.error || detail.status_note || '出错了，先停着'}</span>
        {hasProcess ? <button type="button" className="btn sm" disabled={offline} onClick={() => void onRestart()}>重新启动</button>
          : !isBuiltin ? <button type="button" className="btn sm" onClick={() => setLogsOpen(true)}>查看日志</button> : null}
      </div>
    );
  } else if (status === 'incompatible') {
    banner = (
      <div className="plg-banner fail" role="alert" data-testid="plugin-banner">
        <AlertTriangle aria-hidden="true" />
        <span>{detail.status_note || '这个版本和现在的 Covey 对不上，先更新 Covey'}</span>
      </div>
    );
  } else if (needsLogin) {
    banner = (
      <div className="plg-banner wait" role="status" data-testid="plugin-banner">
        <Info aria-hidden="true" />
        <span>{account.hint || '还没登录，登录后才能用'}</span>
        <button type="button" className="btn sm pri" disabled={offline} data-testid="plugin-login-btn" onClick={() => setAuthSteps(account.steps)}>
          {account.loginLabel}
        </button>
      </div>
    );
  } else if (effectiveEnabled && status === 'needs_setup') {
    banner = (
      <div className="plg-banner wait" role="status" data-testid="plugin-banner">
        <Info aria-hidden="true" />
        <span>{detail.status_note || '还差一项设置，填好就能用'}</span>
      </div>
    );
  } else if (upgradeAsk) {
    banner = (
      <div className="plg-banner" role="status" data-testid="plugin-banner">
        <Info aria-hidden="true" />
        <span>有新版本 {formatPluginVersion(detail.updates.available_version ?? '')}，要多给它一些权限</span>
        <button type="button" className="btn sm" disabled={offline} onClick={() => setUpgradeModalOpen(true)}>看看</button>
      </div>
    );
  }

  const fieldRow = (path: string, field: PluginConfigFieldSchema): React.ReactNode => (
    <SchemaFieldRow
      key={path}
      path={path}
      field={field}
      value={readConfigPath(draft, path)}
      error={fieldErrors[path]}
      modelOptions={modelOptions}
      modelCatalog={modelCatalog}
      disabled={offline}
      onChange={(nextVal: unknown) => onField(path, field, nextVal)}
    />
  );

  const blocks: React.ReactNode[] = [];
  if (authTracks.length) {
    blocks.push(
      <div key="account" className="plg-cfg" data-testid="plugin-account">
        <div className="plg-fr">
          <div className="plg-fl"><div className="plg-fl-l">{accountTitle}</div></div>
          <div className="plg-fv">
            <span className={`plg-dot ${account.tone}`} aria-hidden="true" />
            <span data-testid="plugin-account-state">{account.account || account.state}</span>
            {account.canLogout && !needsLogin ? (
              <button type="button" className="btn sm ghost" disabled={offline} data-testid="plugin-logout-btn" onClick={() => void onLogout()}>退出</button>
            ) : null}
          </div>
        </div>
      </div>,
    );
  }
  for (const row of detail.detail_rows ?? []) {
    const fields = row.fields
      .map((path: string) => [path, schemaFieldAt(detail.config_schema, path)] as const)
      .filter((pair): pair is readonly [string, PluginConfigFieldSchema] => Boolean(pair[1]));
    if (!fields.length) continue;
    blocks.push(
      <div key={`row:${row.id}`} data-testid="plugin-detail-rows">
        <h3 className="plg-sec-t">{row.title}</h3>
        <div className="plg-cfg" data-testid={`plugin-detail-row-${row.id}`}>{fields.map(([path, f]) => fieldRow(path, f))}</div>
      </div>,
    );
  }
  if (effectiveEnabled) {
    for (const pg of settingsPages) {
      blocks.push(
        <div key={`page:${pg.id}`} data-plugin-page={pg.id}>
          <PluginSettingsPage
            inline
            pluginId={pluginId}
            pluginName={pluginName}
            page={pg}
            modelCatalog={modelCatalog}
            fallbackModelOptions={modelOptions}
            offline={offline}
            unavailableNotice={pluginPageUnavailableNotice(pg, feishuEnabled)}
          />
        </div>,
      );
    }
  }
  if (schemaSections.flat.length) {
    blocks.push(<div key="flat" className="plg-cfg">{schemaSections.flat.map(([key, f]) => fieldRow(key, f))}</div>);
  }
  for (const [gKey, group] of schemaSections.groups) {
    blocks.push(
      <div key={`grp:${gKey}`}>
        <h3 className="plg-sec-t">{group.title}</h3>
        <div className="plg-cfg">{Object.entries(group.properties ?? {}).map(([sk, sf]) => fieldRow(`${gKey}.${sk}`, sf))}</div>
      </div>,
    );
  }
  if (detail.secrets.length) {
    blocks.push(
      <div key="secrets" className="plg-cfg">
        {detail.secrets.map((sec: PluginSecretMeta) => (
          <div key={sec.name} className="plg-fr" data-testid={`plugin-secret-row-${sec.name}`}>
            <div className="plg-fl">
              <div className="plg-fl-l">{sec.title}</div>
              {sec.description ? <div className="plg-fl-h">{sec.description}</div> : null}
            </div>
            <div className="plg-fv">
              <span className={`plg-dot ${sec.set ? 'done' : 'wait'}`} aria-hidden="true" />
              <span>{sec.set ? `已填${sec.hint ? ` · 末 4 位 ${sec.hint}` : ''}` : '没填'}</span>
              <button
                type="button"
                className={`btn sm${sec.set ? ' ghost' : ' pri'}`}
                disabled={offline}
                data-testid={`plugin-secret-edit-${sec.name}`}
                onClick={() => setEditingSecret(sec)}
              >
                {sec.set ? '更换' : '填写'}
              </button>
            </div>
          </div>
        ))}
      </div>,
    );
  }

  const menuItems: React.ReactNode = askUninstall ? (
    <div className="plg-menu-ask">
      <p>卸载{pluginName}？登录和密钥会一起删掉，以后要用再装。</p>
      <div className="plg-menu-ask-bar">
        <button type="button" className="btn sm danger" disabled={uninstallBusy} data-testid="plugin-uninstall-confirm" onClick={() => void onUninstall()}>
          {uninstallBusy ? '卸载中…' : '确认卸载'}
        </button>
        <button type="button" className="btn sm" disabled={uninstallBusy} onClick={() => setAskUninstall(false)}>取消</button>
      </div>
    </div>
  ) : (
    <>
      {!isBuiltin ? (
        <button type="button" className="plg-mi" data-testid="plugin-open-logs" onClick={() => { setMenuOpen(false); setLogsOpen(true); }}>
          <FileText aria-hidden="true" />查看日志
        </button>
      ) : null}
      {hasProcess && detail.enabled ? (
        <button type="button" className="plg-mi" data-testid="plugin-restart-btn" onClick={() => void onRestart()}>
          <RefreshCw aria-hidden="true" />重启
        </button>
      ) : null}
      {detail.danger.can_uninstall ? (
        <button type="button" className="plg-mi danger" data-testid="plugin-uninstall-btn" onClick={() => setAskUninstall(true)}>
          <Trash2 aria-hidden="true" />卸载
        </button>
      ) : null}
    </>
  );
  const hasMenu: boolean = !isBuiltin || detail.danger.can_uninstall;

  return (
    <div className="plg-root plg-det" data-testid="plugin-detail">
      <button type="button" className="plg-back-btn" data-testid="plugin-back-btn" onClick={() => void navigate(PLUGINS_TO)}>
        <ChevronLeft aria-hidden="true" />
        <span>插件</span>
      </button>

      <header className="plg-dh">
        <PluginKindIcon kind={pluginKind} />
        <div className="plg-dh-t">
          <h2>{pluginName}</h2>
          {pluginSummary ? <p>{pluginSummary}</p> : null}
        </div>
        <div className="plg-dh-acts">
          {detail.can_toggle ? (
            <Switch
              checked={effectiveEnabled}
              aria-label={effectiveEnabled ? `停用${pluginName}` : `开启${pluginName}`}
              disabled={offline || toggleBusy}
              data-testid="plugin-enable-switch"
              onCheckedChange={(next: boolean) => void setEnabled(next)}
            />
          ) : null}
          {hasMenu ? (
            desktop ? (
              <div className="plg-menu-wrap">
                <RouteCloseGuard open={menuOpen} onClose={closeMenu} />
                <Popover
                  open={menuOpen}
                  onOpenChange={(next: boolean) => {
                    if (!next && uninstallBusy) return;
                    setMenuOpen(next);
                    if (!next) setAskUninstall(false);
                  }}
                >
                  <PopoverTrigger
                    render={
                      <button type="button" className="plg-more-btn" aria-label="更多" data-testid="plugin-more-btn">
                        <MoreHorizontal aria-hidden="true" />
                      </button>
                    }
                  />
                  <PopoverContent
                    side="bottom"
                    align="end"
                    sideOffset={4}
                    role="menu"
                    data-testid="plugin-more-menu"
                    className="plg-menu plg-menu-base"
                  >
                    {menuItems}
                  </PopoverContent>
                </Popover>
              </div>
            ) : (
              <div className="plg-menu-wrap">
                <button
                  type="button"
                  className="plg-more-btn"
                  aria-label="更多"
                  aria-expanded={menuOpen}
                  data-testid="plugin-more-btn"
                  onClick={() => { setMenuOpen(true); setAskUninstall(false); }}
                >
                  <MoreHorizontal aria-hidden="true" />
                </button>
                <Sheet open={menuOpen} onClose={closeMenu} closeOnEscape={!uninstallBusy} title="更多操作" className="plg-menu-sheet">
                  <div role="menu" data-testid="plugin-more-menu">{menuItems}</div>
                </Sheet>
              </div>
            )
          ) : null}
        </div>
      </header>

      {banner}

      {blocks.length ? blocks : (
        <div className="plg-cfg"><div className="plg-fr"><div className="plg-fl"><div className="plg-fl-h">不用设置，开着就能用</div></div></div></div>
      )}

      {saving ? <p className="plg-save-line" role="status">保存中…</p> : null}
      {saveError ? <div className="plg-banner fail" role="alert">{saveError}</div> : null}

      <footer className="plg-foot">
        <span>{formatPluginVersion(detail.meta.version)}</span>
        {formatPluginPublisher(detail.meta.publisher, detail.meta.source) ? (
          <><span aria-hidden="true">·</span><span>{formatPluginPublisher(detail.meta.publisher, detail.meta.source)}</span></>
        ) : null}
        <span aria-hidden="true">·</span>
        <button type="button" className="plg-foot-link" data-testid="plugin-perms-link" onClick={() => setPermsOpen(true)}>权限与说明</button>
      </footer>

      {permsOpen ? <PluginPermsDialog detail={detail} name={pluginName} onClose={() => setPermsOpen(false)} /> : null}

      <PluginLogsDrawer
        open={logsOpen}
        pluginId={pluginId}
        pluginName={pluginName}
        onClose={() => setLogsOpen(false)}
      />

      <PluginAuthDialog
        open={authSteps !== null}
        pluginId={pluginId}
        pluginName={pluginName}
        steps={authSteps ?? []}
        supportsPin={(detail.auth_steps ?? []).includes('pin')}
        onClose={closeAuth}
        onSuccess={authDone}
        onOpenLogs={isBuiltin ? undefined : authToLogs}
      />

      <PluginSecretModal
        open={editingSecret !== null}
        pluginId={pluginId}
        secret={editingSecret}
        onClose={() => setEditingSecret(null)}
      />

      <PluginPreviewModal
        open={upgradeModalOpen}
        mode="upgrade"
        pluginId={pluginId}
        pluginName={pluginName}
        currentVersion={detail.meta.version}
        targetVersion={detail.updates.available_version}
        marketId={summaryItem?.market_id}
        activeOp={activeOp}
        onClose={() => setUpgradeModalOpen(false)}
        onCommittedDone={({ openAuth }) => {
          setUpgradeModalOpen(false);
          void detailQ.refetch();
          if (openAuth) setAuthSteps(account.steps.length ? account.steps : [{}]);
        }}
      />
    </div>
  );
};
