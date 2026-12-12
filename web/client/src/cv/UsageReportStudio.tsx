/**
 * 用量战报（「设置 › 用量」页首）：
 * - 打开即展示今天自动缓存版（凌晨今天无工时时自动落到最近一期有工时的战报），尚未同步数据时给出等待提示；
 * - 后台刷新失败保留当前画布并在原地给一行灰字提示，不卸掉画布也不导出默认空白图；
 * - 复用共享色盘、文案与徽章，严格按 when 条件填真实数据；
 * - 主打共享 poster.js 特刊印刷风，支持切换田野手账与值班指挥单、脱敏署名开关（默认匿名）、
 *   ZoomStage 手势查看大图，以及 WebKit 同步保活手势的 2 倍高清 PNG 保存/复制。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Check,
  ChevronRight,
  Copy,
  Dices,
  Download,
  Maximize2,
  Palette,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { toast } from 'sonner';
import type {
  UsageReportEdition,
  UsageReportPalette,
  UsageReportPeriod,
  UsageReportPeriodData,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useMe, useUsageReport } from '@client/src/hooks/use-workbench';
import { Button } from '@/components/ui/button';
import { Dialog, DialogFullscreenContent } from '@/components/ui/dialog';
import { Input, Switch } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { RouteCloseGuard } from '@/components/ui/portal';
import { Segmented } from '@/components/ui/tabs';
import { isDialogCoveredByHigherModal } from './avatarPicker';
import { Sheet } from './m/Sheet';
import { ZoomStage, type ZoomHandle } from './ZoomStage';
import rawPalettes from './usage-report/palettes.json';
import rawCopyBank from './usage-report/copy.json';
import {
  LAYOUT_OPTIONS,
  MAX_SIGNATURE_LEN,
  PERIOD_LABELS,
  PERIOD_ORDER,
  availablePeriodsHint,
  drawLuckyPick,
  eligibleByVoice,
  eligibleTemplates,
  groupPalettes,
  nextEligibleCopy,
  pickInitialPeriod,
  reportFilename,
  resolveEdition,
  sanitizeSignature,
  type UsageReportCopyBank,
  type UsageReportLayout,
  type UsageReportPaletteGroup,
} from './usageReportStyle';
import {
  canvasToPngBlob,
  copyCanvasToClipboard,
  isCanvasReady,
  renderUsageReport,
  type CopyImageStatus,
} from './usageReportCanvas';
import './usageReport.css';

const PALETTES = rawPalettes as readonly UsageReportPalette[];
const COPY_BANK = rawCopyBank as unknown as UsageReportCopyBank;
const PALETTE_GROUPS: readonly UsageReportPaletteGroup[] = groupPalettes(PALETTES);
const TOTAL_PALETTES: number = PALETTES.length;
const LIGHT_PALETTES: number = PALETTES.filter((p) => p.mode === 'light').length;
const DARK_PALETTES: number = PALETTES.filter((p) => p.mode === 'dark').length;
const GROUP_COUNT: number = PALETTE_GROUPS.length;

type ModeFilter = 'all' | 'light' | 'dark';

const MODE_ITEMS: readonly { value: ModeFilter; label: string }[] = [
  { value: 'all', label: `全部 ${TOTAL_PALETTES}` },
  { value: 'light', label: `浅纸 ${LIGHT_PALETTES}` },
  { value: 'dark', label: `深纸 ${DARK_PALETTES}` },
];

interface CopyNotice {
  tone: 'ok' | 'warn';
  text: string;
}

/** 色盘选择器内容（电脑 Popover 与手机 Sheet 共用） */
const PalettePickerBody: React.FC<{
  selectedId: string;
  onSelect: (id: string) => void;
}> = ({ selectedId, onSelect }) => {
  const [mode, setMode] = useState<ModeFilter>('all');
  const [groupFilter, setGroupFilter] = useState<string>('all');

  const visibleGroups = useMemo(() => {
    return PALETTE_GROUPS
      .filter((g) => groupFilter === 'all' || g.group === groupFilter)
      .map((g) => ({
        group: g.group,
        items: g.items.filter((p) => mode === 'all' || p.mode === mode),
      }))
      .filter((g) => g.items.length > 0);
  }, [mode, groupFilter]);

  return (
    <div className="ur-pal-pop">
      <div className="ur-pal-filters">
        <Segmented<ModeFilter>
          size="sm"
          label="按明暗筛选色盘"
          value={mode}
          onValueChange={setMode}
          items={MODE_ITEMS}
          className="ur-pal-seg"
        />
        <div className="ur-pal-groups" role="group" aria-label="按色系分组筛选">
          <button
            type="button"
            className="ur-pal-gbtn"
            aria-pressed={groupFilter === 'all'}
            onClick={() => setGroupFilter('all')}
          >
            全部分组
          </button>
          {PALETTE_GROUPS.map((g) => (
            <button
              key={g.group}
              type="button"
              className="ur-pal-gbtn"
              aria-pressed={groupFilter === g.group}
              onClick={() => setGroupFilter(g.group)}
            >
              {g.group}
            </button>
          ))}
        </div>
      </div>

      <div className="ur-pal-scroll">
        {visibleGroups.length > 0 ? visibleGroups.map((g) => (
          <div key={g.group} className="ur-pal-sec">
            <div className="ur-pal-sec-h">
              <span>{g.group}</span>
              <span>{g.items.length} 套</span>
            </div>
            <div className="ur-pal-grid">
              {g.items.map((p) => {
                const active: boolean = p.id === selectedId;
                return (
                  <button
                    key={p.id}
                    type="button"
                    className={`ur-pal-tile${active ? ' on' : ''}`}
                    aria-pressed={active}
                    onClick={() => onSelect(p.id)}
                  >
                    <span className="ur-swatch" style={{ backgroundColor: p.paper }} aria-hidden="true">
                      <i className="ur-swatch-accent" style={{ backgroundColor: p.accent }} />
                      <i className="ur-swatch-ink" style={{ backgroundColor: p.ink }} />
                      <i className="ur-swatch-tint" style={{ backgroundColor: p.tint }} />
                    </span>
                    <span className="ur-pal-name">{p.name}</span>
                    {active ? <Check className="ur-pal-ck" size={14} aria-hidden="true" /> : null}
                  </button>
                );
              })}
            </div>
          </div>
        )) : <p className="ur-pal-empty">当前筛选下没有色盘</p>}
      </div>
    </div>
  );
};

/** 延迟显现加载提示，命中缓存时不闪屏 */
function useDelayedPending(active: boolean, ms = 180): boolean {
  const [shown, setShown] = useState<boolean>(false);
  useEffect(() => {
    if (!active) {
      setShown(false);
      return undefined;
    }
    const id = window.setTimeout(() => setShown(true), ms);
    return () => window.clearTimeout(id);
  }, [active, ms]);
  return shown;
}

export const UsageReportStudio: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const reportQ = useUsageReport();
  const meQ = useMe();
  const showLoading: boolean = useDelayedPending(reportQ.isLoading);

  const [period, setPeriod] = useState<UsageReportPeriod>('today');
  const [layout, setLayout] = useState<UsageReportLayout>('editorial');
  const [paletteOverride, setPaletteOverride] = useState<string | null>(null);
  const [voiceOverride, setVoiceOverride] = useState<string | null>(null);
  const [copyOverride, setCopyOverride] = useState<string | null>(null);
  const [luckyRoll, setLuckyRoll] = useState<number>(0);

  // 脱敏署名开关：默认关闭（匿名）；输入署名防抖后再重绘 2 倍大图，避免手机敲字卡顿
  const [signed, setSigned] = useState<boolean>(false);
  const [customSig, setCustomSig] = useState<string | null>(null);
  const [debouncedSig, setDebouncedSig] = useState<string>('');

  const [paletteOpen, setPaletteOpen] = useState<boolean>(false);
  const [zoomOpen, setZoomOpen] = useState<boolean>(false);
  const [zoomed, setZoomed] = useState<boolean>(false);
  const [zoomUrl, setZoomUrl] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState<'save' | 'copy' | null>(null);
  const [notice, setNotice] = useState<CopyNotice | null>(null);
  const [canvasEl, setCanvasEl] = useState<HTMLCanvasElement | null>(null);
  const [renderTick, setRenderTick] = useState<number>(0);

  const userPickedPeriodRef = useRef<boolean>(false);
  const initialPeriodSetRef = useRef<boolean>(false);
  const readyBlobRef = useRef<Blob | null>(null);
  const zoomUrlRef = useRef<string | null>(null);
  const zoomDlgRef = useRef<HTMLDivElement>(null);
  const zoomRef = useRef<ZoomHandle>(null);
  const noticeTimerRef = useRef<number | null>(null);

  const closePalette = useCallback(() => setPaletteOpen(false), []);
  const closeZoom = useCallback(() => setZoomOpen(false), []);

  const flashNotice = useCallback((next: CopyNotice) => {
    setNotice(next);
    if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
    noticeTimerRef.current = window.setTimeout(() => setNotice(null), 5000);
  }, []);

  useEffect(() => () => {
    if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
  }, []);

  const report = reportQ.data ?? null;

  // 首次拿到战报数据时，若今天还没工时（如凌晨刚过零点），自动落到第一个有战报的周期
  useEffect(() => {
    if (!report || initialPeriodSetRef.current || userPickedPeriodRef.current) return;
    initialPeriodSetRef.current = true;
    const picked: UsageReportPeriod = pickInitialPeriod(report, PALETTES, COPY_BANK);
    if (picked !== 'today') setPeriod(picked);
  }, [report]);

  const periodData: UsageReportPeriodData | null = report?.periods?.[period] ?? null;
  const snap = periodData?.snap ?? null;

  const edition: UsageReportEdition | null = useMemo(
    () => resolveEdition(periodData, { paletteId: paletteOverride, voice: voiceOverride, copyId: copyOverride }, PALETTES, COPY_BANK),
    [periodData, paletteOverride, voiceOverride, copyOverride],
  );

  const voiceGroups = useMemo(
    () => (snap ? eligibleByVoice(snap.facts, COPY_BANK) : []),
    [snap],
  );

  const eligibleCount = useMemo(
    () => (snap ? eligibleTemplates(snap.facts, COPY_BANK).length : 0),
    [snap],
  );

  const activePoolCount: number = useMemo(() => {
    if (!snap) return 0;
    if (!voiceOverride) return eligibleCount;
    const found = voiceGroups.find((g) => g.voice.id === voiceOverride);
    return found && found.templates.length > 0 ? found.templates.length : eligibleCount;
  }, [snap, voiceOverride, voiceGroups, eligibleCount]);

  const emptyHint: string = useMemo(
    () => availablePeriodsHint(report, period, PALETTES, COPY_BANK),
    [report, period],
  );

  const defaultSig: string = useMemo(() => sanitizeSignature(meQ.data?.name ?? ''), [meQ.data?.name]);
  const rawSigInput: string = customSig !== null ? customSig : defaultSig;
  const effectiveSignature: string = signed ? sanitizeSignature(rawSigInput) : '';

  useEffect(() => {
    if (!signed || !effectiveSignature) {
      setDebouncedSig('');
      return undefined;
    }
    const id = window.setTimeout(() => setDebouncedSig(effectiveSignature), 180);
    return () => window.clearTimeout(id);
  }, [signed, effectiveSignature]);

  const fallbackPalette: UsageReportPalette = useMemo(
    () => PALETTES.find((p) => p.id === paletteOverride) ?? PALETTES[0],
    [paletteOverride],
  );
  const activePalette: UsageReportPalette = edition?.palette ?? fallbackPalette;
  const activeVoice: string = edition?.voice ?? '';
  const isCustomized: boolean = Boolean(
    paletteOverride || voiceOverride || copyOverride || layout !== 'editorial' || signed,
  );
  const activeLayoutMeta = useMemo(
    () => LAYOUT_OPTIONS.find((x) => x.id === layout) ?? LAYOUT_OPTIONS[0],
    [layout],
  );

  // 画布挂载或数据/版式/色盘/文案/署名变动时重绘 2 倍高清画布，并后台预编码 PNG Blob 保活 WebKit 复制手势
  useEffect(() => {
    if (!canvasEl || !snap) return undefined;
    let alive = true;
    readyBlobRef.current = null;
    try {
      renderUsageReport(canvasEl, snap, edition, layout, fallbackPalette, debouncedSig, emptyHint);
      setRenderTick((n) => n + 1);
      if (edition && isCanvasReady(canvasEl, layout)) {
        void canvasToPngBlob(canvasEl).then((blob) => {
          if (alive) readyBlobRef.current = blob;
        });
      }
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : '绘制用量战报失败');
    }
    return () => { alive = false; };
  }, [canvasEl, snap, edition, layout, fallbackPalette, debouncedSig, emptyHint]);

  // 全屏大图灯箱（ZoomStage）：按当前画布准备无损原图 URL，关灯箱或离开页面时必回收
  useEffect(() => {
    if (!zoomOpen || !canvasEl || !isCanvasReady(canvasEl, layout)) {
      if (zoomUrlRef.current) {
        URL.revokeObjectURL(zoomUrlRef.current);
        zoomUrlRef.current = null;
      }
      setZoomUrl(null);
      setZoomed(false);
      return undefined;
    }
    let alive = true;
    const source: Promise<Blob | null> = readyBlobRef.current
      ? Promise.resolve(readyBlobRef.current)
      : canvasToPngBlob(canvasEl);
    void source.then((blob) => {
      if (!alive || !blob) return;
      const url = URL.createObjectURL(blob);
      if (zoomUrlRef.current) URL.revokeObjectURL(zoomUrlRef.current);
      zoomUrlRef.current = url;
      setZoomUrl(url);
    });
    return () => {
      alive = false;
      if (zoomUrlRef.current) {
        URL.revokeObjectURL(zoomUrlRef.current);
        zoomUrlRef.current = null;
      }
    };
  }, [zoomOpen, canvasEl, layout, renderTick]);

  // 灯箱键盘缩放快捷键（与 DraftLightbox 保持一致）
  useEffect(() => {
    if (!zoomOpen) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.defaultPrevented || isDialogCoveredByHigherModal(zoomDlgRef.current)) return;
      if ((e.key === '+' || e.key === '=') && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoomRef.current?.zoomBy(1.5);
      } else if (e.key === '-' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoomRef.current?.zoomBy(1 / 1.5);
      } else if (e.key === '0' && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        zoomRef.current?.reset();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [zoomOpen]);

  const reportOutcome = useCallback((tone: 'ok' | 'warn', text: string, fromLightbox: boolean) => {
    if (fromLightbox) {
      if (tone === 'ok') toast.success(text);
      else toast.warning(text);
      return;
    }
    flashNotice({ tone, text });
  }, [flashNotice]);

  const ensureDrawn = useCallback((): HTMLCanvasElement | null => {
    if (!canvasEl || !snap || !edition) return null;
    if (!isCanvasReady(canvasEl, layout)) {
      renderUsageReport(canvasEl, snap, edition, layout, fallbackPalette, effectiveSignature, emptyHint);
      readyBlobRef.current = null;
    }
    return isCanvasReady(canvasEl, layout) ? canvasEl : null;
  }, [canvasEl, snap, edition, layout, fallbackPalette, effectiveSignature, emptyHint]);

  const handleSelectPeriod = (next: UsageReportPeriod): void => {
    userPickedPeriodRef.current = true;
    setPeriod(next);
    // 切换周期时清掉单句锁定，保证严格按新周期的 when 条件选稿；保留用户主动选定的色盘和口吻偏好
    setCopyOverride(null);
    setNotice(null);
  };

  const handleLuckyDraw = (): void => {
    if (!snap || !edition) return;
    const drawn = drawLuckyPick(
      snap,
      activePalette.id,
      edition.copy,
      luckyRoll,
      PALETTES,
      COPY_BANK,
    );
    if (!drawn) return;
    setLuckyRoll(drawn.nextRoll);
    setPaletteOverride(drawn.paletteId);
    setVoiceOverride(null);
    setCopyOverride(drawn.copyId);
    setNotice(null);
  };

  const handlePickVoice = (voiceId: string): void => {
    if (!snap || !edition) return;
    const group = voiceGroups.find((g) => g.voice.id === voiceId);
    if (!group || group.templates.length === 0) return;
    if (activeVoice === voiceId) {
      const next = nextEligibleCopy(snap, edition.copy, voiceId, COPY_BANK);
      if (next) {
        setVoiceOverride(voiceId);
        setCopyOverride(next.id);
      }
      return;
    }
    setVoiceOverride(voiceId);
    setCopyOverride(null);
  };

  const handleNextCopy = (): void => {
    if (!snap || !edition) return;
    const next = nextEligibleCopy(snap, edition.copy, voiceOverride, COPY_BANK);
    if (!next) return;
    setCopyOverride(next.id);
  };

  const handleResetDefault = (): void => {
    setLayout('editorial');
    setPaletteOverride(null);
    setVoiceOverride(null);
    setCopyOverride(null);
    setSigned(false);
    setNotice(null);
  };

  const handleSavePng = async (fromLightbox = false): Promise<void> => {
    if (!snap || !edition || exportBusy) return;
    const target = ensureDrawn();
    if (!target) {
      reportOutcome('warn', '战报还没画完，请稍后再试', fromLightbox);
      return;
    }
    // 若用户刚敲完署名还未过防抖窗口，导出瞬间先按最新署名同步重绘
    let blob: Blob | null = readyBlobRef.current;
    if (effectiveSignature !== debouncedSig) {
      renderUsageReport(target, snap, edition, layout, fallbackPalette, effectiveSignature, emptyHint);
      blob = null;
    }
    setExportBusy('save');
    try {
      blob = blob ?? (await canvasToPngBlob(target));
      if (!blob) {
        reportOutcome('warn', '生成高清 PNG 失败，请稍后重试', fromLightbox);
        return;
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = reportFilename(period, snap, layout);
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 5000);
      reportOutcome('ok', `已开始下载 2 倍高清图（${target.width} × ${target.height}）`, fromLightbox);
    } finally {
      setExportBusy(null);
    }
  };

  const handleCopyPng = async (fromLightbox = false): Promise<void> => {
    if (!snap || !edition || exportBusy) return;
    const target = ensureDrawn();
    if (!target) {
      reportOutcome('warn', '战报还没画完，请稍后再试', fromLightbox);
      return;
    }
    let prepared: Blob | null = readyBlobRef.current;
    if (effectiveSignature !== debouncedSig) {
      renderUsageReport(target, snap, edition, layout, fallbackPalette, effectiveSignature, emptyHint);
      prepared = null;
    }
    setExportBusy('copy');
    try {
      // 同步进入 clipboard.write，不在 write 前 await，保活 Safari / iOS / 飞书 iOS 用户手势
      const status: CopyImageStatus = await copyCanvasToClipboard(target, prepared);
      if (status === 'copied') {
        reportOutcome('ok', '已复制 2 倍高清图，可直接粘贴发送', fromLightbox);
      } else if (status === 'denied') {
        reportOutcome('warn', '剪贴板写入未获授权，请点「保存高清图」下载 PNG', fromLightbox);
      } else if (status === 'unsupported') {
        reportOutcome('warn', '当前浏览器不支持直接复制图片，请点「保存高清图」下载 PNG', fromLightbox);
      } else {
        reportOutcome('warn', '复制图片失败，请重试或改用「保存高清图」', fromLightbox);
      }
    } finally {
      setExportBusy(null);
    }
  };

  // 仅在没有任何缓存数据时才展示整块报错态；后台刷新失败保留当前画布
  if (reportQ.isError && !report) {
    return (
      <section className="ur-wrap" aria-label="用量战报">
        <div className="ur-head">
          <div className="ur-head-t">
            <h3>用量战报</h3>
            <span className="ur-meta">可分享高清战报</span>
          </div>
        </div>
        <div className="ur-empty">
          <p className="ur-empty-title">读取用量战报失败</p>
          <p className="ur-empty-desc">暂时没拿到服务端缓存的战报数据，下方用量明细仍可照常查看。</p>
          <Button variant="secondary" size="sm" onClick={() => void reportQ.refetch()}>
            <RefreshCw size={14} aria-hidden="true" />
            重新加载
          </Button>
        </div>
      </section>
    );
  }

  // 加载态（延迟 180ms 才露，命中缓存时不闪屏）
  if (reportQ.isLoading && !report) {
    return (
      <section className="ur-wrap" aria-label="用量战报" aria-busy="true">
        {showLoading ? (
          <div className="ur-skel">
            <div className="ur-skel-poster" />
            <div className="ur-skel-desk">
              <div className="ur-skel-line short" />
              <div className="ur-skel-line" />
              <div className="ur-skel-line" />
              <div className="ur-skel-line" />
            </div>
          </div>
        ) : <div className="ur-skel-hold" />}
      </section>
    );
  }

  // 尚未收到缓存数据（刚升级 Covey 或首次 15 分钟周期未跑完）
  if (!report || !snap) {
    return (
      <section className="ur-wrap" aria-label="用量战报">
        <div className="ur-head">
          <div className="ur-head-t">
            <h3>用量战报</h3>
            <span className="ur-meta">每 15 分钟自动汇总 · 不含话题名与路径</span>
          </div>
        </div>
        <div className="ur-empty">
          <p className="ur-empty-title">战报还在准备中</p>
          <p className="ur-empty-desc">
            Covey 每 15 分钟自动汇总六期战报。首次同步完成后这里会自动显示。
          </p>
          <Button variant="secondary" size="sm" onClick={() => void reportQ.refetch()}>
            <RefreshCw size={14} aria-hidden="true" />
            检查同步
          </Button>
        </div>
      </section>
    );
  }

  const hasHours: boolean = snap.hours > 0;
  const hasEdition: boolean = Boolean(edition);
  const hoursWord: string = snap.words?.hours ?? snap.hours.toFixed(1);
  const metaLine: string = snap.partial
    ? `截至 ${snap.until.slice(5).replace('-', '/')} ${snap.cutoff} · 不含话题名与路径`
    : `${snap.since.slice(5).replace('-', '/')} – ${snap.until.slice(5).replace('-', '/')} · 不含话题名与路径`;

  const paletteTrigger = (
    <button
      type="button"
      className="ur-pal-trigger"
      aria-expanded={paletteOpen}
      onClick={!desktop ? () => setPaletteOpen(!paletteOpen) : undefined}
    >
      <span className="ur-swatch sm" style={{ backgroundColor: activePalette.paper }} aria-hidden="true">
        <i className="ur-swatch-accent" style={{ backgroundColor: activePalette.accent }} />
        <i className="ur-swatch-ink" style={{ backgroundColor: activePalette.ink }} />
      </span>
      <span className="ur-pal-trigger-txt">
        <b>{activePalette.name}</b>
        <em>{activePalette.group} · {activePalette.mode === 'dark' ? '深纸' : '浅纸'}</em>
      </span>
      <span className="ur-pal-trigger-go">
        {TOTAL_PALETTES} 套
        <ChevronRight size={14} aria-hidden="true" />
      </span>
    </button>
  );

  const exportBar = (
    <div className="ur-actions">
      <div className="ur-actions-row">
        <Button
          variant="brand"
          size="md"
          disabled={!hasEdition || exportBusy !== null}
          onClick={() => void handleSavePng(false)}
          className="ur-act-primary"
        >
          <Download size={15} aria-hidden="true" />
          {exportBusy === 'save' ? '正在导出…' : '保存高清图'}
        </Button>
        <Button
          variant="secondary"
          size="md"
          disabled={!hasEdition || exportBusy !== null}
          onClick={() => void handleCopyPng(false)}
          className="ur-act-secondary"
        >
          <Copy size={15} aria-hidden="true" />
          {exportBusy === 'copy' ? '正在复制…' : '复制图片'}
        </Button>
      </div>
      {notice ? (
        <p className={`ur-notice ${notice.tone}`} role="status" aria-live="polite">
          {notice.text}
        </p>
      ) : null}
    </div>
  );

  const periodPicker = (
    <div className="ur-field">
      <div className="ur-field-h">
        <span className="ur-field-l">统计周期</span>
        <span className="ur-field-sub">
          {hasHours ? `${hoursWord} 小时 · ${snap.tasks.done} 轮做完` : '还没有工时记录'}
        </span>
      </div>
      <div className="ur-periods" role="group" aria-label="选择战报统计周期">
        {PERIOD_ORDER.map((key) => {
          const item = report.periods[key];
          const dim = !resolveEdition(item, {}, PALETTES, COPY_BANK);
          return (
            <button
              key={key}
              type="button"
              className={`ur-period-btn${dim ? ' dim' : ''}`}
              aria-pressed={period === key}
              onClick={() => handleSelectPeriod(key)}
            >
              {PERIOD_LABELS[key]}
            </button>
          );
        })}
      </div>
    </div>
  );

  const controlsDesk = (
    <div className="ur-desk">
      {desktop ? periodPicker : null}

      <div className="ur-field">
        <div className="ur-field-h">
          <span className="ur-field-l">版式</span>
          <span className="ur-field-sub">{activeLayoutMeta.note}</span>
        </div>
        <div className="ur-layouts" role="group" aria-label="切换战报版式">
          {LAYOUT_OPTIONS.map((opt) => (
            <button
              key={opt.id}
              type="button"
              className="ur-layout-btn"
              aria-pressed={layout === opt.id}
              onClick={() => setLayout(opt.id)}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      <div className="ur-field">
        <div className="ur-field-h">
          <span className="ur-field-l">文案口吻</span>
          {hasEdition ? (
            <button
              type="button"
              className="ur-inline-btn"
              disabled={activePoolCount <= 1}
              onClick={handleNextCopy}
            >
              换一句（{activePoolCount} 句可选）
            </button>
          ) : (
            <span className="ur-field-sub">没有匹配文案</span>
          )}
        </div>
        <div className="ur-voices" role="group" aria-label="选择文案口吻">
          {voiceGroups.map(({ voice, templates }) => {
            const disabled = templates.length === 0 || !hasEdition;
            const selected = !disabled && activeVoice === voice.id;
            return (
              <button
                key={voice.id}
                type="button"
                className="ur-voice-btn"
                disabled={disabled}
                aria-pressed={selected}
                title={disabled ? '这一期的数据不满足该口吻条件' : `${voice.note}（本期 ${templates.length} 句可选）`}
                onClick={() => handlePickVoice(voice.id)}
              >
                <span>{voice.id}</span>
                <em className="ur-voice-n">{templates.length}</em>
              </button>
            );
          })}
        </div>
        {edition ? (
          <p className="ur-copy-preview">
            当前文案：「{edition.title}」{edition.badge ? ` · 徽章「${edition.badge.name}」` : ''}
          </p>
        ) : hasHours ? (
          <p className="ur-copy-preview dim">
            这一期的数还不够出图（已记 {hoursWord} 小时）。{emptyHint ? `${emptyHint}。` : ''}
          </p>
        ) : (
          <p className="ur-copy-preview dim">
            {snap.partial ? '这一期还没有工时记录。' : '这一期没有工时记录。'}{emptyHint ? `${emptyHint}。` : ''}
          </p>
        )}
      </div>

      <div className="ur-field">
        <div className="ur-field-h">
          <span className="ur-field-l">
            <Palette size={13} aria-hidden="true" />
            纸墨色盘
          </span>
          <span className="ur-field-sub">{GROUP_COUNT} 组纸墨配色</span>
        </div>
        <RouteCloseGuard open={paletteOpen} onClose={closePalette} />
        {desktop ? (
          <Popover open={paletteOpen} onOpenChange={setPaletteOpen}>
            <PopoverTrigger render={paletteTrigger} />
            <PopoverContent side="top" align="end" sideOffset={8} className="ur-pal-card p-3" aria-label="选择战报色盘">
              <PalettePickerBody
                selectedId={activePalette.id}
                onSelect={(id) => {
                  setPaletteOverride(id);
                  setPaletteOpen(false);
                }}
              />
            </PopoverContent>
          </Popover>
        ) : (
          <>
            {paletteTrigger}
            {paletteOpen ? (
              <Sheet open onClose={closePalette} title={`选择纸墨色盘（${TOTAL_PALETTES} 套）`} className="ur-pal-sheet">
                <PalettePickerBody
                  selectedId={activePalette.id}
                  onSelect={(id) => {
                    setPaletteOverride(id);
                    setPaletteOpen(false);
                  }}
                />
              </Sheet>
            ) : null}
          </>
        )}
      </div>

      <div className="ur-field ur-sig-field">
        <div className="ur-sig-row">
          <div className="ur-sig-txt">
            <span className="ur-field-l">
              <ShieldCheck size={13} aria-hidden="true" />
              导出附署名
            </span>
            <span className="ur-sig-desc">
              {signed
                ? (effectiveSignature ? `将在页脚印上「${effectiveSignature}」，不含话题与路径` : '输入署名后会印在页脚')
                : '默认匿名，不含话题名、仓库路径与人名'}
            </span>
          </div>
          <Switch
            checked={signed}
            onCheckedChange={(checked) => setSigned(Boolean(checked))}
            aria-label="导出附署名"
          />
        </div>
        {signed ? (
          <div className="ur-sig-input">
            <Input
              value={rawSigInput}
              onValueChange={(val) => setCustomSig(val)}
              placeholder={`输入署名（最多 ${MAX_SIGNATURE_LEN} 字）`}
              maxLength={MAX_SIGNATURE_LEN}
              aria-label="战报署名"
            />
          </div>
        ) : null}
      </div>

      {desktop ? exportBar : null}
    </div>
  );

  return (
    <section className="ur-wrap" aria-label="用量战报">
      <div className="ur-head">
        <div className="ur-head-t">
          <h3>用量战报</h3>
          <span className="ur-meta">{metaLine}</span>
        </div>
        <div className="ur-head-acts">
          {isCustomized ? (
            <Button variant="quiet" size="sm" onClick={handleResetDefault}>
              <RotateCcw size={13} aria-hidden="true" />
              恢复默认
            </Button>
          ) : null}
          <Button variant="secondary" size="sm" disabled={!hasEdition} onClick={handleLuckyDraw}>
            <Dices size={14} aria-hidden="true" />
            手气抽签
          </Button>
        </div>
      </div>

      {reportQ.isRefetchError ? (
        <p className="ur-refetch-err" role="status">
          刚没连上服务，先看上次同步的数，连上后会自动更新。
        </p>
      ) : null}

      {!desktop ? <div className="ur-phone-periods">{periodPicker}</div> : null}

      <div className="ur-studio">
        <div className="ur-stage-col">
          <div className="ur-stage">
            <button
              type="button"
              className="ur-canvas-btn"
              onClick={() => setZoomOpen(true)}
              aria-label="查看战报大图"
            >
              <canvas
                ref={setCanvasEl}
                className="ur-canvas"
                style={{ aspectRatio: `${activeLayoutMeta.canvasWidth} / ${activeLayoutMeta.canvasHeight}` }}
              />
            </button>
          </div>
          <div className="ur-stage-foot">
            <span>{activeLayoutMeta.canvasWidth * 2} × {activeLayoutMeta.canvasHeight * 2} · 2× 高清 PNG</span>
            <button type="button" className="ur-inline-btn" onClick={() => setZoomOpen(true)}>
              <Maximize2 size={12} aria-hidden="true" />
              查看大图
            </button>
          </div>
        </div>

        {!desktop ? exportBar : null}
        {controlsDesk}
      </div>

      <RouteCloseGuard open={zoomOpen} onClose={closeZoom} />
      <Dialog
        open={zoomOpen}
        onOpenChange={(next, details) => {
          if (next) return;
          if (details.reason === 'escape-key' && isDialogCoveredByHigherModal(zoomDlgRef.current)) {
            details.cancel();
            return;
          }
          setZoomOpen(false);
        }}
      >
        <DialogFullscreenContent
          ref={zoomDlgRef}
          initialFocus={zoomDlgRef}
          title="查看大图"
          zLayer="viewer"
          className="lbx"
          aria-label="查看大图"
          data-testid="usage-report-lightbox"
          onClick={() => { if (!zoomed) setZoomOpen(false); }}
        >
          <div className="lbx-top" onClick={(e: React.MouseEvent) => e.stopPropagation()}>
            <span className="lbx-note">
              {PERIOD_LABELS[period]} · {activeLayoutMeta.label} · {activePalette.name}
            </span>
            {zoomUrl ? (
              <button
                type="button"
                className="lbx-btn"
                onClick={() => zoomRef.current?.toggle()}
                title={zoomed ? '回原样（双击图片也行）' : '放大（双指捏合、双击图片也行）'}
                aria-label={zoomed ? '回原样' : '放大'}
              >
                {zoomed ? <ZoomOut /> : <ZoomIn />}
              </button>
            ) : null}
            <button
              type="button"
              className="lbx-btn"
              disabled={!hasEdition || exportBusy !== null}
              onClick={() => void handleSavePng(true)}
              title="保存高清图"
              aria-label="保存高清图"
            >
              <Download />
            </button>
            <button
              type="button"
              className="lbx-btn"
              disabled={!hasEdition || exportBusy !== null}
              onClick={() => void handleCopyPng(true)}
              title="复制图片"
              aria-label="复制图片"
            >
              <Copy />
            </button>
            <button
              type="button"
              className="lbx-btn"
              onClick={closeZoom}
              title="关闭（Esc）"
              aria-label="关闭预览"
            >
              <X />
            </button>
          </div>
          {zoomUrl ? (
            <ZoomStage
              ref={zoomRef}
              src={zoomUrl}
              alt="用量战报大图"
              resetKey={`${period}-${layout}-${activePalette.id}-${edition?.copy ?? ''}-${debouncedSig}`}
              onBackdrop={closeZoom}
              onZoomed={setZoomed}
            />
          ) : (
            <div className="lbx-stage">
              <span className="lbx-gone">正在准备大图…</span>
            </div>
          )}
        </DialogFullscreenContent>
      </Dialog>
    </section>
  );
};
