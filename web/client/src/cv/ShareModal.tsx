/**
 * 网页工作台的分享对话：左边选轮次，右边看成品（长图、飞书文档、网页三个页签共用左边选的轮次）。
 * - 长图：纯前端 2x 高清 Canvas，深浅色、电脑宽图 / 手机竖图，点预览里的段落涂红；装不下时预览下面直说画到第几轮、给两个出路
 * - 飞书文档：右边是成稿预览，share_doc 生成飞书云文档，也能复制 Markdown
 * - 网页：右边是 renderShareDocument 的真预览，一键生成只读在线链接（/share/:token，有效期、随时撤销），也能下载离线网页
 * 三种分享走同一套隐私脱敏（自动脱敏、单条还原、手动涂红）。
 * 电脑宽屏（≥1024）左选右看；768–1023 左栏收成一条范围条、点开右侧抽屉；手机是底部弹层，范围条点开整屏选轮次页，默认手机竖图。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  ExternalLink,
  EyeOff,
  FileText,
  Globe,
  Image as ImageIcon,
  Link2,
  RotateCcw,
  ShieldCheck,
  ShieldOff,
  Trash2,
  X,
} from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import { renderDocPreview, renderShareDocument, type ShareMeta } from '@shared/shareHtml';
import { createShare, deleteShare, fetchShares } from '@client/src/api/workbench';
import { newOpId } from '@client/src/hooks/use-workbench';
import { copyText } from '@client/src/lib/clipboard';
import { Dialog, DialogContent, DialogFullscreenContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { sendOp } from './sendOp';
import { renderLongImageWithLayout } from './longImage';
import {
  applyShareRedaction,
  extractShareBlocks,
  hitLongImageBlock,
  imageBlockId,
  toggleRedactedBlock,
  toggleRestoredHit,
  type LongImageBlockRect,
  type SensitiveHitItem,
} from './shareRedact';
import {
  MAX_FEISHU_DOC_BYTES,
  MAX_SHARE_TURNS,
  avatarKey,
  composeShareMarkdown,
  collectAvatarNames,
  collectRoundImageIds,
  cutNotice,
  defaultShareTitle,
  pickSummary,
  readableRedaction,
  roundSelectionSignature,
  roundsToShareTurns,
  shareDocMarkdown,
  shareSubtitle,
  shareTurnsOf,
  turnsToBodyMarkdown,
  utf8ByteLength,
  validateFeishuDoc,
  validateFeishuDocPrepared,
  validateWebShare,
  validateWebSharePrepared,
  type ShareRound,
} from './shareFormat';
import { LongImagePreview, idsKey, idsOf, longImageKey } from './sharePreview';
import { SharePicker } from './SharePicker';
import { pictureUrl } from './RoleAvatar';
import './share.css';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { Sheet } from './m/Sheet';

/** 妙搭下 CLIENT_BASE_PATH 为 /app/<appId>，自托管下为 /；拼分享链接时保留应用基准路径 */
const CLIENT_BASE = (process.env.CLIENT_BASE_PATH || '').replace(/\/+$/u, '');
const resolveShareUrl = (path: string): string => {
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  return new URL(`${CLIENT_BASE}${cleanPath}`, window.location.origin).toString();
};

const TITLE_DEBOUNCE_MS = 280;
const FETCH_IMAGE_CONCURRENCY = 4;
/** 头像缩成这么大（回答头画 22px，2 倍图） */
const AVATAR_PX = 44;
const NON_TEXT_INPUT_TYPES = new Set(['checkbox', 'radio', 'button', 'submit', 'reset', 'range', 'color', 'file']);

/** 判断当前事件目标或焦点是否在文本输入控件内，按 Esc 时先清空/失焦而非直接关闭整个弹窗 */
function isEditableTarget(el: unknown): el is { blur?: () => void } {
  if (!el || typeof el !== 'object') return false;
  const node = el as { tagName?: unknown; type?: unknown; isContentEditable?: unknown };
  if (node.isContentEditable === true) return true;
  const tag: string = typeof node.tagName === 'string' ? node.tagName.toUpperCase() : '';
  if (tag === 'TEXTAREA') return true;
  if (tag === 'INPUT') {
    const type: string = typeof node.type === 'string' ? node.type.toLowerCase() : 'text';
    return !NON_TEXT_INPUT_TYPES.has(type);
  }
  return false;
}

export interface ShareModalProps {
  topicKey?: string;
  topicTitle?: string;
  /** 没选出时间段和轮号时（旧数据没有时刻）退回来用的副标题 */
  subtitle?: string;
  allRounds: ShareRound[];
  initialRoundKey: string;
  onClose: () => void;
}

type ShareTab = 'image' | 'doc' | 'web';

/** 长图画到了哪：画的是哪几轮（keys）、每条记录属于第几个（roundOf）、整条画完和动了笔的记录数 */
interface PicCut {
  truncated: boolean;
  done: number;
  started: number;
  keys: string[];
  roundOf: number[];
}

/** 预览区里的一张长图：blob 地址和画它时的区块坐标（点按涂红按它算） */
interface PreviewPic {
  url: string;
  width: number;
  height: number;
  blocks: LongImageBlockRect[];
  cut: PicCut;
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(reader.error ?? new Error('图片读取失败'));
    reader.readAsDataURL(blob);
  });
}

/**
 * 头像图缩成 AVATAR_PX 见方的 PNG（data:image）：网页分享每条回答都带着它，原图十几 KB 太占地方。
 * 托管版的静态资源在 CDN 上、和页面不同源：带 crossOrigin 去拿，CDN 不给跨域头时图加载失败或画布取不出图，
 * 都退回 null（回答头画名字首字），不让拉图卡住长图和导出。
 */
function avatarDataUrl(src: string): Promise<string | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      const canvas = document.createElement('canvas');
      try {
        canvas.width = AVATAR_PX;
        canvas.height = AVATAR_PX;
        const ctx = canvas.getContext('2d');
        if (!ctx) {
          resolve(null);
          return;
        }
        const side = Math.min(img.naturalWidth, img.naturalHeight);
        ctx.drawImage(img, (img.naturalWidth - side) / 2, (img.naturalHeight - side) / 2, side, side, 0, 0, AVATAR_PX, AVATAR_PX);
        const url = canvas.toDataURL('image/png');
        resolve(url.startsWith('data:image/png') ? url : null);
      } catch {
        // 画布取不出跨域图：退回画首字
        resolve(null);
      } finally {
        canvas.width = 0;
        canvas.height = 0;
      }
    };
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

/** 拉一组轮次要用的图：正文里的附图（按 id）和回答头的头像（按 avatarKey），拉过的留在 cache 里 */
async function fetchShareImages(rounds: ShareRound[], cache: Map<string, string>): Promise<Map<string, string>> {
  const ids = collectRoundImageIds(rounds, 9);
  const missing = ids.filter((id) => !cache.has(id));
  let cursor = 0;
  const worker = async (): Promise<void> => {
    while (cursor < missing.length) {
      const id = missing[cursor];
      cursor += 1;
      try {
        const res = await axiosForBackend({
          url: `/api/images/${encodeURIComponent(id)}`,
          params: { v: 'full' },
          method: 'GET',
          responseType: 'blob',
        });
        const dataUrl = await blobToDataUrl(res.data as Blob);
        if (dataUrl.startsWith('data:image/')) cache.set(id, dataUrl);
      } catch {
        // 单张图拉取失败时不阻断整份分享
      }
    }
  };
  if (missing.length) {
    await Promise.all(Array.from({ length: Math.min(FETCH_IMAGE_CONCURRENCY, missing.length) }, () => worker()));
  }
  const names = collectAvatarNames(rounds);
  for (const name of names) {
    const key = avatarKey(name);
    const src = pictureUrl(name);
    if (cache.has(key) || !src) continue;
    const url = await avatarDataUrl(src);
    if (url) cache.set(key, url);
  }
  const map = new Map<string, string>();
  for (const key of [...ids, ...names.map(avatarKey)]) {
    const hit = cache.get(key);
    if (hit) map.set(key, hit);
  }
  return map;
}

export const ShareModal: React.FC<ShareModalProps> = ({
  topicKey,
  topicTitle,
  subtitle = '',
  allRounds,
  initialRoundKey,
  onClose,
}) => {
  const qc = useQueryClient();
  // 手机上是统一的底部弹层（m/Sheet.tsx）：不再整屏 100vh 盖住，键盘开着也不落到键盘后面
  const desktop: boolean = useIsDesktop();
  const wide: boolean = useIsWide();

  const [tab, setTab] = useState<ShareTab>('image');
  const [selectedKeys, setSelectedKeys] = useState<string[]>(() => [initialRoundKey]);
  // 窄窗口的右侧抽屉、手机的整屏选轮次页开着没有
  const [pickingRounds, setPickingRounds] = useState<boolean>(false);
  // 网页预览里的“导出于”用打开弹窗的时刻：每次重算都换时刻的话，预览每次轮询都要整页重载
  const [openedAt] = useState<number>(() => Math.floor(Date.now() / 1000));

  const selectedRounds = useMemo(() => {
    const set = new Set(selectedKeys);
    const list = allRounds.filter((r) => set.has(r.key));
    return list.length ? list : allRounds.filter((r) => r.key === initialRoundKey);
  }, [allRounds, selectedKeys, initialRoundKey]);
  const pickedKeys: string[] = useMemo(() => selectedRounds.map((r) => r.key), [selectedRounds]);

  const selectedSig = useMemo(() => roundSelectionSignature(selectedRounds), [selectedRounds]);
  // 预览、体积和涂红编号按选中轮次的指纹取一份：还在回答的那一轮正文每次轮询都变长，指纹里只记它在回答（和长图一样），
  // 飞书文档、网页两个预览就不会每两三秒整页重载、滚回顶上；点导出按钮时用最新的 selectedRounds
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const shownRounds: ShareRound[] = useMemo(() => selectedRounds, [selectedSig]);
  // 分享出去的副标题：时间段和第几轮到第几轮（字符串，内容没变时下游的依赖也不动）
  const shareSub: string = useMemo(() => shareSubtitle(allRounds, pickedKeys) || subtitle, [allRounds, pickedKeys, subtitle]);
  const summary = useMemo(() => pickSummary(allRounds, pickedKeys), [allRounds, pickedKeys]);

  const [title, setTitle] = useState<string>(() => defaultShareTitle(topicTitle, selectedRounds));
  const [debouncedTitle, setDebouncedTitle] = useState<string>(title);
  const composingRef = useRef<boolean>(false);
  const debounceTimerRef = useRef<number | undefined>(undefined);

  const scheduleTitleSync = useCallback((next: string): void => {
    if (debounceTimerRef.current !== undefined) window.clearTimeout(debounceTimerRef.current);
    debounceTimerRef.current = window.setTimeout(() => {
      debounceTimerRef.current = undefined;
      if (!composingRef.current) setDebouncedTitle(next);
    }, TITLE_DEBOUNCE_MS);
  }, []);

  useEffect(() => () => {
    if (debounceTimerRef.current !== undefined) window.clearTimeout(debounceTimerRef.current);
  }, []);

  const [theme, setTheme] = useState<'light' | 'dark'>(() =>
    typeof document !== 'undefined' && document.querySelector('.cv')?.classList.contains('light') ? 'light' : 'dark',
  );
  // 手机上默认手机竖图：电脑宽图在手机上要缩到四成多，字几乎看不清
  const [imgWidth, setImgWidth] = useState<number>(() => (desktop ? 740 : 420));
  const [imgBlob, setImgBlob] = useState<Blob | null>(null);
  // 屏幕上的那张和画好了、还在后面加载的下一张：下一张加载解码好才换上，换图前后预览区一直有一张完整的图
  const [shownPic, setShownPic] = useState<PreviewPic | null>(null);
  const [nextPic, setNextPic] = useState<PreviewPic | null>(null);
  const [imgBusy, setImgBusy] = useState<boolean>(false);
  const [autoRedact, setAutoRedact] = useState<boolean>(true);
  const [redactedBlocks, setRedactedBlocks] = useState<Set<string>>(() => new Set());
  const [restoredHits, setRestoredHits] = useState<Set<string>>(() => new Set());
  const [pickingHits, setPickingHits] = useState<boolean>(false);
  const [pickingRedactBlocks, setPickingRedactBlocks] = useState<boolean>(false);

  const imageCacheRef = useRef<Map<string, string>>(new Map());
  const mountedRef = useRef<boolean>(true);
  const [preview] = useState<LongImagePreview>(() => new LongImagePreview());

  const [docBusy, setDocBusy] = useState<boolean>(false);
  const [docResult, setDocResult] = useState<{ url: string; title: string } | null>(null);

  const [expiresDays, setExpiresDays] = useState<number>(7);
  const [webBusy, setWebBusy] = useState<boolean>(false);
  const [webResult, setWebResult] = useState<{ url: string; token: string } | null>(null);
  const [webPayloadError, setWebPayloadError] = useState<string>('');
  const [historyOpen, setHistoryOpen] = useState<boolean>(false);
  const [history, setHistory] = useState<ShareMeta[] | null>(null);
  const [historyFailed, setHistoryFailed] = useState<boolean>(false);
  // 网页预览带上附图和头像：按选中轮次的指纹拉一次
  const [webPics, setWebPics] = useState<{ sig: string; urls: Map<string, string> } | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      preview.close();
    };
  }, [preview]);

  // 窗口拉宽到有左栏了，抽屉就收起，不留一个看不见的开着状态
  useEffect(() => {
    if (wide && desktop) setPickingRounds(false);
  }, [wide, desktop]);

  const shownTurns = useMemo(() => shareTurnsOf(shownRounds), [shownRounds]);
  const shareTurns = shownTurns.turns;
  const shareBlocks = useMemo(() => extractShareBlocks(shareTurns), [shareTurns]);
  // 能涂红的编号：正文各块，加上每条记录的附图（按稳定轮次键生成，附图只在长图里拉，这里按记录本身带几张图给编号）
  const validBlockIds = useMemo(() => {
    const ids = new Set(shareBlocks.map((b) => b.id));
    shownTurns.imageCounts.forEach((n, ti) => {
      const turn = shareTurns[ti];
      for (let ii = 0; ii < n; ii += 1) ids.add(imageBlockId(turn ?? ti, ii, ti));
    });
    return ids;
  }, [shareBlocks, shownTurns, shareTurns]);
  // 背景轮询每次都给新的 allRounds，上面几个都会换新对象；涂红和还原先折成字符串，内容没变时集合对象也不换
  const redactedKey = useMemo(() => idsKey(redactedBlocks, validBlockIds), [redactedBlocks, validBlockIds]);
  const activeRedactedBlocks = useMemo(() => idsOf(redactedKey), [redactedKey]);
  const redactedTurnsRes = useMemo(
    () => applyShareRedaction(
      { title: '', subtitle: shareSub, turns: shareTurns, theme },
      { autoRedact, redactedBlockIds: activeRedactedBlocks, restoredHitIds: restoredHits },
    ),
    [shareSub, shareTurns, theme, autoRedact, activeRedactedBlocks, restoredHits],
  );
  const titleRedactRes = useMemo(
    () => applyShareRedaction(
      { title: debouncedTitle, turns: [] },
      { autoRedact, redactedBlockIds: new Set<string>(), restoredHitIds: restoredHits },
    ),
    [debouncedTitle, autoRedact, restoredHits],
  );
  const sensitiveHits: SensitiveHitItem[] = useMemo(
    () => [...titleRedactRes.hits, ...redactedTurnsRes.hits],
    [titleRedactRes.hits, redactedTurnsRes.hits],
  );
  const restoredKey = useMemo(
    () => idsKey(restoredHits, new Set(sensitiveHits.map((h) => h.id))),
    [restoredHits, sensitiveHits],
  );
  const activeRestoredHits = useMemo(() => idsOf(restoredKey), [restoredKey]);
  const redactOpts = useMemo(
    () => ({ autoRedact, redactedBlockIds: activeRedactedBlocks, restoredHitIds: activeRestoredHits }),
    [autoRedact, activeRedactedBlocks, activeRestoredHits],
  );
  const autoHitCount = sensitiveHits.length;
  const restoredHitCount = activeRestoredHits.size;
  const activeAutoHitCount = autoRedact ? Math.max(0, autoHitCount - restoredHitCount) : 0;
  const manualBlockCount = redactedTurnsRes.manualBlockCount;
  const shareTurnsJsonBytes = useMemo(
    () => utf8ByteLength(JSON.stringify(redactedTurnsRes.doc.turns)),
    [redactedTurnsRes.doc.turns],
  );
  // 飞书文档也走脱敏：正文从脱敏过的记录拼（按选中轮次和脱敏设置缓存），脱敏记号换成“【已脱敏】”；
  // 打字改标题只重算标题那一行的字节数，不把整份正文重拼一遍
  const docSub: string = readableRedaction(redactedTurnsRes.doc.subtitle ?? shareSub);
  const docTitle: string = readableRedaction(titleRedactRes.doc.title);
  const docBody: string = useMemo(() => turnsToBodyMarkdown(redactedTurnsRes.doc.turns), [redactedTurnsRes.doc.turns]);
  const docBodyBytes: number = useMemo(() => utf8ByteLength(docBody), [docBody]);
  const docCheck = useMemo(
    () => validateFeishuDocPrepared(docTitle, docSub, docBodyBytes, docBody.length > 0),
    [docTitle, docSub, docBodyBytes, docBody.length],
  );
  const expiresAt: number | null = expiresDays > 0 ? openedAt + expiresDays * 86400 : null;
  const webPreCheck = useMemo(
    () => validateWebSharePrepared({
      title: debouncedTitle,
      subtitle: shareSub,
      turnsCount: redactedTurnsRes.doc.turns.length,
      turnsJsonBytes: shareTurnsJsonBytes,
      theme,
      expiresAt,
    }),
    [debouncedTitle, shareSub, redactedTurnsRes.doc.turns.length, shareTurnsJsonBytes, theme, expiresAt],
  );

  useEffect(() => {
    setWebPayloadError('');
  }, [selectedSig, debouncedTitle, theme, expiresDays, autoRedact, redactedKey, restoredKey]);

  // 长图只按内容指纹重画（sharePreview.ts）：指纹里已经有下面用到的轮次、标题、主题、版宽和脱敏设置，
  // 所以依赖只写它；背景轮询换了对象、内容没变时指纹不变，长图一次都不重画。按序号丢弃晚到的旧结果，复用已拉取的内嵌图片
  const imageKey: string = longImageKey({
    rounds: selectedSig,
    title: debouncedTitle,
    subtitle: shareSub,
    theme,
    width: imgWidth,
    autoRedact,
    redacted: redactedKey,
    restored: restoredKey,
  });
  useEffect(() => {
    if (tab !== 'image') return;
    const seq: number = preview.ask(imageKey);
    if (!seq) return;
    const rounds: ShareRound[] = selectedRounds;
    const redact = { auto: autoRedact, redactedBlocks: activeRedactedBlocks, restoredHitIds: activeRestoredHits };
    setImgBusy(true);
    void (async (): Promise<void> => {
      try {
        const dataUrls = await fetchShareImages(rounds, imageCacheRef.current);
        if (!preview.latest(seq)) return;
        const built = shareTurnsOf(rounds, dataUrls);
        const rendered = await renderLongImageWithLayout(
          { title: debouncedTitle, subtitle: shareSub, turns: built.turns, theme },
          { width: imgWidth, theme, redact },
        );
        if (!preview.latest(seq)) return;
        const nextUrl: string = URL.createObjectURL(rendered.blob);
        preview.stage(nextUrl);
        setImgBlob(rendered.blob);
        setNextPic({
          url: nextUrl,
          width: rendered.width,
          height: rendered.height,
          blocks: rendered.blocks,
          cut: {
            truncated: Boolean(rendered.truncated),
            done: rendered.turnsDone ?? built.turns.length,
            started: rendered.turnsStarted ?? built.turns.length,
            keys: rounds.map((r) => r.key),
            roundOf: built.roundOf,
          },
        });
      } catch (e: unknown) {
        preview.failed(seq);
        if (preview.latest(seq)) toast.error(e instanceof Error ? e.message : '长图生成失败');
      } finally {
        if (preview.latest(seq)) setImgBusy(false);
      }
    })();
  }, [tab, imageKey, preview]);

  // 下一张加载、解码好了才换上；换上以后（下面的 effect，页面已经不再显示旧图）才放掉之前几张的地址
  const promote = (pic: PreviewPic): void => {
    setShownPic(pic);
    setNextPic((cur) => (cur === pic ? null : cur));
  };
  useEffect(() => {
    if (shownPic) preview.showing(shownPic.url);
  }, [shownPic, preview]);
  // 预览区的图：第一张是屏幕上看得到的，第二张是叠在它后面、还看不见的下一张
  const pics: PreviewPic[] = [shownPic, nextPic].filter((pic): pic is PreviewPic => pic !== null);
  const visiblePic: PreviewPic | null = pics[0] ?? null;
  // 长图装不下：画满时直说画到第几轮、哪几轮会被截掉（渲染器说画到了哪一条，不在这里另外估）
  const cut = useMemo(() => {
    const c: PicCut | undefined = visiblePic?.cut;
    if (!c?.truncated) return null;
    const number = new Map(allRounds.map((r, i) => [r.key, i + 1]));
    return cutNotice(c.keys, c.roundOf, c.done, c.started, (k) => number.get(k) ?? 0);
  }, [visiblePic, allRounds]);

  const loadShareHistory = useCallback(async (): Promise<void> => {
    try {
      const rows = await fetchShares();
      if (mountedRef.current) {
        setHistory(rows);
        setHistoryFailed(false);
      }
    } catch {
      // 页底写“没读到已生成的在线分享”，给重试
      if (mountedRef.current) setHistoryFailed(true);
    }
  }, []);

  // 网页页签：拉一次已生成的在线分享（页底写有几条），选中的轮次变了再拉一次附图和头像给预览用
  useEffect(() => {
    if (tab === 'web' && history === null && !historyFailed) void loadShareHistory();
  }, [tab, history, historyFailed, loadShareHistory]);
  useEffect(() => {
    if (tab !== 'web' || webPics?.sig === selectedSig) return;
    let alive = true;
    const sig: string = selectedSig;
    void fetchShareImages(shownRounds, imageCacheRef.current).then((urls) => {
      if (alive && mountedRef.current) setWebPics({ sig, urls });
    });
    return () => {
      alive = false;
    };
  }, [tab, selectedSig]);
  const webPreviewHtml: string = useMemo(() => {
    if (tab !== 'web') return '';
    const turns = roundsToShareTurns(shownRounds, webPics?.sig === selectedSig ? webPics.urls : undefined);
    const doc = applyShareRedaction({ title: debouncedTitle, subtitle: shareSub, turns, theme }, redactOpts).doc;
    return renderShareDocument({ ...doc, createdAt: openedAt, expiresAt, theme }, { noScript: true });
  }, [tab, shownRounds, webPics, selectedSig, debouncedTitle, shareSub, theme, redactOpts, openedAt, expiresAt]);
  const docPreviewHtml: string = useMemo(
    () => (tab === 'doc' ? renderDocPreview(composeShareMarkdown(docTitle, docSub, docBody), theme) : ''),
    [tab, docTitle, docSub, docBody, theme],
  );

  const copyLongImage = async (): Promise<void> => {
    if (!imgBlob) return;
    try {
      const CItem = (window as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem;
      if (navigator.clipboard?.write && CItem) {
        await navigator.clipboard.write([new CItem({ 'image/png': imgBlob })]);
        toast.success('长图已复制到剪贴板，可直接粘贴到飞书');
        return;
      }
      toast.message('当前浏览器不支持直接复制图片，已为你改为下载 PNG');
      downloadLongImage();
    } catch {
      toast.message('剪贴板写入受限，已改为下载 PNG');
      downloadLongImage();
    }
  };

  const downloadLongImage = (): void => {
    if (!imgBlob) return;
    const url = URL.createObjectURL(imgBlob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(title || 'covey-share').replace(/[^\w\u4e00-\u9fa5-]+/gu, '_').slice(0, 40)}.png`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 5000);
  };

  /** 点按钮那一刻的飞书文档：用输入框里的标题（不等防抖），照样脱敏 */
  const liveDoc = (): { title: string; markdown: string } => {
    const doc = applyShareRedaction({ title, subtitle: shareSub, turns: roundsToShareTurns(selectedRounds) }, redactOpts).doc;
    return { title: doc.title, markdown: shareDocMarkdown(doc) };
  };

  const exportFeishuDoc = async (): Promise<void> => {
    if (docBusy) return;
    const live = liveDoc();
    const liveDocCheck = validateFeishuDoc(live.markdown);
    if (!liveDocCheck.ok) {
      toast.error(liveDocCheck.error);
      return;
    }
    setDocBusy(true);
    try {
      const res = await sendOp(
        { op_id: newOpId(), kind: 'share_doc', ...(topicKey ? { topic_key: topicKey } : {}), payload: { title: readableRedaction(live.title), markdown: live.markdown } },
        qc,
        undefined,
        undefined,
        90_000,
      );
      if (res.phase === 'done' && res.data && 'url' in res.data) {
        setDocResult({ url: res.data.url, title: res.data.title || live.title });
        toast.success('飞书文档已生成');
      } else {
        toast.error(res.message || '导出飞书文档失败，可先复制 Markdown');
      }
    } finally {
      if (mountedRef.current) setDocBusy(false);
    }
  };

  const buildOnlineWebShare = async (): Promise<void> => {
    if (webBusy) return;
    const liveExpires: number | null = expiresDays > 0 ? Math.floor(Date.now() / 1000) + expiresDays * 86400 : null;
    const livePreCheck = validateWebSharePrepared({
      title,
      subtitle: shareSub,
      turnsCount: redactedTurnsRes.doc.turns.length,
      turnsJsonBytes: shareTurnsJsonBytes,
      theme,
      expiresAt: liveExpires,
    });
    if (!livePreCheck.ok) {
      toast.error(livePreCheck.error);
      return;
    }
    setWebBusy(true);
    setWebPayloadError('');
    try {
      const dataUrls = await fetchShareImages(selectedRounds, imageCacheRef.current);
      const rawTurns = roundsToShareTurns(selectedRounds, dataUrls);
      const redactedDoc = applyShareRedaction({ title, subtitle: shareSub, turns: rawTurns, theme }, redactOpts).doc;
      const fullCheck = validateWebShare({
        title: redactedDoc.title,
        subtitle: redactedDoc.subtitle,
        turns: redactedDoc.turns,
        theme,
        expiresAt: liveExpires,
      });
      if (!fullCheck.ok) {
        setWebPayloadError(fullCheck.error);
        toast.error(fullCheck.error);
        return;
      }
      const created = await createShare({
        title: redactedDoc.title,
        subtitle: redactedDoc.subtitle,
        turns: redactedDoc.turns,
        expires_days: expiresDays,
        theme,
      });
      const fullUrl = resolveShareUrl(created.url);
      if (mountedRef.current) setWebResult({ url: fullUrl, token: created.token });
      toast.success('网页分享链接已生成');
      void loadShareHistory();
    } catch (e: unknown) {
      toast.error(e instanceof Error ? e.message : '生成网页分享链接失败');
    } finally {
      if (mountedRef.current) setWebBusy(false);
    }
  };

  const downloadOfflineHtml = async (previewOnly = false): Promise<void> => {
    const dataUrls = await fetchShareImages(selectedRounds, imageCacheRef.current);
    const rawTurns = roundsToShareTurns(selectedRounds, dataUrls);
    const redactedDoc = applyShareRedaction({ title, subtitle: shareSub, turns: rawTurns, theme }, redactOpts).doc;
    const html = renderShareDocument({
      title: redactedDoc.title,
      subtitle: redactedDoc.subtitle,
      turns: redactedDoc.turns,
      createdAt: Math.floor(Date.now() / 1000),
      theme,
    });
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    if (previewOnly) {
      window.open(url, '_blank', 'noopener');
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      return;
    }
    const a = document.createElement('a');
    a.href = url;
    a.download = `${(title || 'covey-share').replace(/[^\w\u4e00-\u9fa5-]+/gu, '_').slice(0, 40)}.html`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 5000);
    toast.success('离线网页（.html）已下载，发给同事双击即可打开');
  };

  const onToggleBlockRedact = (blockId: string): void => {
    setRedactedBlocks((prev) => toggleRedactedBlock(prev, blockId));
  };

  const onToggleHitRestore = (hitId: string): void => {
    setRestoredHits((prev) => toggleRestoredHit(prev, hitId));
  };

  const onPreviewStageClick = (e: React.MouseEvent<HTMLDivElement>): void => {
    if (!visiblePic || (e.target as HTMLElement).closest('button')) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const lx = ((e.clientX - rect.left) / rect.width) * visiblePic.width;
    const ly = ((e.clientY - rect.top) / rect.height) * visiblePic.height;
    const hit = hitLongImageBlock(visiblePic.blocks, lx, ly);
    if (hit) onToggleBlockRedact(hit.id);
  };

  const removeShare = async (token: string): Promise<void> => {
    try {
      await deleteShare(token);
      setHistory((prev) => (prev ?? []).filter((x) => x.token !== token));
      if (webResult?.token === token) setWebResult(null);
      toast.success('已撤销该网页分享链接');
    } catch {
      toast.error('撤销失败，请稍后重试');
    }
  };

  const webError = !webPreCheck.ok ? webPreCheck.error : webPayloadError;
  const docKb: number = Math.max(1, Math.round(docCheck.bytes / 1024));
  const webCount: number = redactedTurnsRes.doc.turns.length;
  const historyCount: number = history?.length ?? 0;

  const tabs = (
    <div className="shm-tabs" role="tablist">
      <button type="button" role="tab" aria-selected={tab === 'image'} className={`shm-tab${tab === 'image' ? ' on' : ''}`} onClick={() => setTab('image')}>
        <ImageIcon /> 长图
      </button>
      <button type="button" role="tab" aria-selected={tab === 'doc'} className={`shm-tab${tab === 'doc' ? ' on' : ''}`} onClick={() => setTab('doc')}>
        <FileText /> 飞书文档
      </button>
      <button type="button" role="tab" aria-selected={tab === 'web'} className={`shm-tab${tab === 'web' ? ' on' : ''}`} onClick={() => setTab('web')}>
        <Globe /> 网页
      </button>
    </div>
  );
  const titleInput = (
    <input
      id="shm-title"
      className="shm-in shm-title-in"
      value={title}
      maxLength={100}
      aria-label="分享标题"
      onCompositionStart={() => {
        composingRef.current = true;
      }}
      onCompositionEnd={(e) => {
        composingRef.current = false;
        scheduleTitleSync(e.currentTarget.value);
      }}
      onChange={(e) => {
        const v = e.target.value;
        setTitle(v);
        if (!composingRef.current) scheduleTitleSync(v);
      }}
      onKeyDown={(e) => {
        if (e.key !== 'Escape' || composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        e.stopPropagation();
        e.currentTarget.blur();
      }}
    />
  );
  const picker = (
    <SharePicker rounds={allRounds} selected={pickedKeys} initialKey={initialRoundKey} onPick={setSelectedKeys} touch={!desktop} />
  );
  /** 左栏收起来时的一条范围条：“第 105–114 轮 · 19:09 → 20:23 · 10 轮 · 你问了 2 次 · 改 ›” */
  const rangeBar = (
    <button type="button" className="shm-range" data-testid="share-range-bar" onClick={() => setPickingRounds(true)}>
      <span className="shm-range-main">
        <b>{summary.title}</b>
        <span>{summary.line}</span>
      </span>
      <span className="shm-range-go short">改 <ChevronRight aria-hidden="true" /></span>
    </button>
  );

  const seg = <T extends string | number>(label: string, items: { value: T; text: string }[], value: T, set: (v: T) => void): React.ReactNode => (
    <div className="shm-seg" role="group" aria-label={label}>
      {items.map((it) => (
        <button key={String(it.value)} type="button" className={`short${value === it.value ? ' on' : ''}`} aria-pressed={value === it.value} onClick={() => set(it.value)}>
          {it.text}
        </button>
      ))}
    </div>
  );

  const privacy = (
    <div className={`shm-privacy${!autoRedact && autoHitCount > 0 ? ' is-raw' : ''}`} data-testid="share-privacy-bar">
      <span className="shm-privacy-info">
        {autoRedact ? <ShieldCheck aria-hidden="true" /> : <ShieldOff aria-hidden="true" />}
        <span>
          {autoRedact
            ? (autoHitCount > 0
                ? (restoredHitCount > 0
                    ? `已自动脱敏 ${activeAutoHitCount} 处（已还原 ${restoredHitCount} 处）`
                    : `已自动脱敏 ${autoHitCount} 处敏感信息`)
                : '已开启隐私脱敏，没检出敏感信息')
            : (autoHitCount > 0 ? `已还原原文（含 ${autoHitCount} 处敏感信息）` : '已关闭自动脱敏')}
          {manualBlockCount > 0 ? ` · 手动涂红 ${manualBlockCount} 块` : ''}
        </span>
      </span>
      {autoRedact && autoHitCount > 0 ? (
        <button type="button" className="shm-link-btn short" data-testid="share-redact-hits-toggle" onClick={() => setPickingHits((v) => !v)}>
          {pickingHits ? '收起明细' : '单条核对'}
        </button>
      ) : null}
      <button type="button" className="shm-link-btn short" data-testid="share-redact-toggle" onClick={() => setAutoRedact((v) => !v)}>
        {autoRedact ? <><RotateCcw aria-hidden="true" /> 还原原文</> : <><ShieldCheck aria-hidden="true" /> 重新脱敏</>}
      </button>
      {tab !== 'image' && shareBlocks.length > 0 ? (
        <button type="button" className="shm-link-btn short" data-testid="share-web-redact-toggle" onClick={() => setPickingRedactBlocks((v) => !v)}>
          <EyeOff aria-hidden="true" /> {pickingRedactBlocks ? '收起逐块涂红' : '逐块涂红'}
        </button>
      ) : null}
      {manualBlockCount > 0 ? (
        <button type="button" className="shm-link-btn short" data-testid="share-redact-clear" onClick={() => setRedactedBlocks(new Set())}>
          清除涂红
        </button>
      ) : null}
    </div>
  );

  const hitsPanel = autoRedact && autoHitCount > 0 && pickingHits ? (
    <div className="shm-hits" data-testid="share-redact-hits-list">
      <div className="shm-hits-head">
        <span className="shm-note">误伤条目可单条放行还原，其余继续保持脱敏</span>
        {restoredHitCount > 0 ? (
          <button type="button" className="shm-link-btn short" data-testid="share-redact-hits-reset" onClick={() => setRestoredHits(new Set())}>
            全部重新脱敏
          </button>
        ) : null}
      </div>
      <div className="shm-list">
        {sensitiveHits.map((h) => (
          <div key={h.id} className={`shm-row shm-hit-row${h.restored ? ' is-restored' : ''}`}>
            <div className="shm-row-main">
              <div className="shm-row-title">
                <span>{h.ruleLabel}</span>
                <span className="shm-hit-where">{h.where}</span>
              </div>
              <div className="shm-row-sub shm-hit-raw">{h.preview}</div>
            </div>
            <button
              type="button"
              className={`short shm-opt shm-hit-act${h.restored ? ' on' : ''}`}
              data-testid="share-redact-hit-item"
              aria-pressed={h.restored}
              onClick={() => onToggleHitRestore(h.id)}
            >
              {h.restored ? '恢复脱敏' : '还原此条'}
            </button>
          </div>
        ))}
      </div>
    </div>
  ) : null;

  const blocksPanel = tab !== 'image' && pickingRedactBlocks && shareBlocks.length > 0 ? (
    <div className="shm-hits" data-testid="share-web-redact-list">
      <div className="shm-hits-head"><span className="shm-note">点一块涂红，再点复原；长图里涂的这里也算</span></div>
      <div className="shm-list">
        {shareBlocks.map((b) => {
          const on = activeRedactedBlocks.has(b.id);
          return (
            <button
              key={b.id}
              type="button"
              className={`shm-row shm-blk-row${on ? ' is-redacted' : ''}`}
              data-testid="share-web-redact-block"
              aria-pressed={on}
              onClick={() => onToggleBlockRedact(b.id)}
            >
              <div className="shm-row-main">
                <div className="shm-row-title">{b.label}</div>
                <div className="shm-row-sub">{b.preview}</div>
              </div>
              <span className={`short shm-blk-state${on ? ' on' : ''}`}>
                <EyeOff aria-hidden="true" />
                {on ? '已涂红' : '涂红'}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  ) : null;

  const meter = (used: number, max: number, text: string): React.ReactNode => (
    <span className={`shm-cap${used > max ? ' over' : ''}`}>
      <span>{text}</span>
      <span className="shm-meter" aria-hidden="true"><i style={{ width: `${Math.min(100, (used / max) * 100)}%` }} /></span>
    </span>
  );

  /** 右栏顶上的细栏：长图一行（脱敏状态在左、深浅色和版宽在右），飞书文档、网页两行（先是这一页签的设置，再是脱敏状态） */
  const toolbar = tab === 'image' ? (
    <div className="shm-bar">
      {privacy}
      <span className="shm-grow" />
      {seg<'light' | 'dark'>('深浅色', [{ value: 'light', text: '浅色' }, { value: 'dark', text: '深色' }], theme, setTheme)}
      {seg<number>('版宽', [{ value: 740, text: '电脑宽图' }, { value: 420, text: '手机竖图' }], imgWidth, setImgWidth)}
    </div>
  ) : tab === 'doc' ? (
    <>
      <div className="shm-bar">
        <span className="shm-bar-t">飞书文档预览</span>
        <span className="shm-note shm-bar-sub">导入你云空间的「Covey 分享文档」目录</span>
        <span className="shm-grow" />
        {meter(docCheck.bytes, MAX_FEISHU_DOC_BYTES, `约 ${docKb} KB / 上限 200 KB`)}
      </div>
      <div className="shm-bar shm-bar-2">{privacy}</div>
    </>
  ) : (
    <>
      <div className="shm-bar">
        <span className="shm-bar-t">网页预览</span>
        <span className="shm-note">有效期</span>
        {seg<number>('有效期', [{ value: 7, text: '7 天' }, { value: 30, text: '30 天' }, { value: 0, text: '长期' }], expiresDays, setExpiresDays)}
        {seg<'light' | 'dark'>('默认深浅色', [{ value: 'light', text: '默认浅色' }, { value: 'dark', text: '默认深色' }], theme, setTheme)}
        <span className="shm-grow" />
        {meter(webCount, MAX_SHARE_TURNS, `${webCount} / ${MAX_SHARE_TURNS} 条记录`)}
      </div>
      <div className="shm-bar shm-bar-2">{privacy}</div>
    </>
  );

  const imageStage = (
    <div className="shm-pv shm-pv-image">
      <div className="shm-pv-scroll" aria-busy={imgBusy}>
        {visiblePic ? (
          <>
            <div className="shm-pv-tip">点预览里的段落即可涂红，再点复原 · {visiblePic.width} 宽{desktop ? ' 1:1' : ''}</div>
            {/* 重画时旧图一直留着，只在角上标一句“正在更新”：预览区不换成占位文字，高度和滚动位置都不动 */}
            <div className="shm-stage" style={{ width: visiblePic.width }} onClick={onPreviewStageClick} data-testid="share-image-stage">
              {/* 按地址做 key：换上新图时它那个 img 原样留下、不重新加载，旧的直接撤掉 */}
              {pics.map((pic, i) => (
                <img
                  key={pic.url}
                  src={pic.url}
                  alt={i === 0 ? '对话长图预览' : ''}
                  aria-hidden={i > 0 ? true : undefined}
                  className={i > 0 ? 'shm-img-next' : undefined}
                  onLoad={pic === nextPic ? (e) => {
                    // 解码失败也换上，让破图露出来，不卡在旧图上
                    void e.currentTarget.decode().catch(() => undefined).then(() => promote(pic));
                  } : undefined}
                  onError={pic === nextPic ? () => promote(pic) : undefined}
                />
              ))}
              {visiblePic.blocks.map((b) => (
                <button
                  key={b.id}
                  type="button"
                  className={`shm-hit${b.redacted ? ' on' : ''}`}
                  data-testid="share-redact-hit"
                  data-block-id={b.id}
                  aria-pressed={b.redacted}
                  aria-label={b.redacted ? `取消涂红${b.label}` : `涂红${b.label}`}
                  title={b.redacted ? `点按取消涂红（${b.label}）` : `点按手动涂红（${b.label}）`}
                  style={{
                    left: `${(b.x / visiblePic.width) * 100}%`,
                    top: `${(b.y / visiblePic.height) * 100}%`,
                    width: `${(b.w / visiblePic.width) * 100}%`,
                    height: `${(b.h / visiblePic.height) * 100}%`,
                  }}
                  onClick={() => onToggleBlockRedact(b.id)}
                />
              ))}
            </div>
          </>
        ) : imgBusy ? (
          <p className="shm-note shm-preview-wait">正在渲染高清长图…</p>
        ) : null}
      </div>
      {imgBusy && visiblePic ? <span className="shm-preview-busy" role="status">正在更新长图…</span> : null}
    </div>
  );
  // 提示说的是屏幕上那张图；换了轮次、新图还在画时「只留装得下的」先停用，免得按旧图留轮次
  const cutBar = tab === 'image' && cut ? (
    <div className="shm-cut" role="status" data-testid="share-cut-notice">
      <AlertTriangle aria-hidden="true" />
      <span>{cut.text}。</span>
      {cut.keep.length ? (
        <button type="button" className="shm-link-btn short" disabled={imgBusy || nextPic !== null} onClick={() => setSelectedKeys(cut.keep)}>只留装得下的 {cut.keep.length} 轮</button>
      ) : null}
      <button type="button" className="shm-link-btn short" onClick={() => setTab('doc')}>改用飞书文档</button>
    </div>
  ) : null;

  const docStage = (
    <div className="shm-pv shm-pv-doc">
      {!docCheck.ok ? <div className="shm-warn" role="alert">{docCheck.error}</div> : null}
      {docResult ? (
        <div className="shm-res">
          <span className="shm-res-t">{docResult.title}</span>
          <span className="shm-url">{docResult.url}</span>
          <a className="shm-btn pri" href={docResult.url} target="_blank" rel="noopener noreferrer"><ExternalLink /> 打开飞书文档</a>
          <button type="button" className="shm-btn" onClick={() => void copyText(docResult.url, { readonly: true }).then((ok) => ok && toast.success('链接已复制'))}>
            <Copy /> 复制链接
          </button>
        </div>
      ) : null}
      <iframe className="shm-frame shm-frame-doc" title="飞书文档预览" sandbox="" srcDoc={docPreviewHtml} />
    </div>
  );

  const webStage = (
    <div className="shm-pv shm-pv-web">
      {webError ? <div className="shm-warn" role="alert">{webError}</div> : null}
      {webResult ? (
        <div className="shm-res">
          <span className="shm-url">{webResult.url}</span>
          <button type="button" className="shm-btn pri" onClick={() => void copyText(webResult.url, { readonly: true }).then((ok) => ok && toast.success('网页分享链接已复制'))}>
            <Copy /> 复制链接
          </button>
          <a className="shm-btn" href={webResult.url} target="_blank" rel="noopener noreferrer"><ExternalLink /> 打开预览</a>
          <button type="button" className="shm-btn" onClick={() => void removeShare(webResult.token)}><Trash2 /> 撤销链接</button>
        </div>
      ) : null}
      <div className="shm-webframe">
        <div className="shm-webframe-bar"><Link2 aria-hidden="true" /> /share/······ · 只含勾选的 {selectedRounds.length} 轮</div>
        <iframe className="shm-frame" title="网页分享预览" sandbox="" srcDoc={webPreviewHtml} />
      </div>
    </div>
  );
  const historyBar = tab === 'web' ? (
    <div className="shm-history">
      <div className="shm-history-head">
        <span className="shm-note">
          {historyFailed
            ? '没读到已生成的在线分享'
            : history === null ? '正在查已生成的在线分享…' : historyCount ? `已生成的在线分享 ${historyCount} 条，可随时撤销` : '还没有在用的在线分享链接'}
        </span>
        {historyFailed ? (
          <button type="button" className="shm-link-btn short" onClick={() => void loadShareHistory()}>重试</button>
        ) : historyCount ? (
          <button type="button" className="shm-link-btn short" onClick={() => setHistoryOpen((v) => !v)}>
            {historyOpen ? '收起' : '查看或撤销'} <ChevronRight aria-hidden="true" />
          </button>
        ) : null}
      </div>
      {historyOpen && history?.length ? (
        <div className="shm-list">
          {history.map((item) => {
            const full = resolveShareUrl(item.url);
            return (
              <div key={item.token} className="shm-row shm-row-static">
                <div className="shm-row-main">
                  <div className="shm-row-title">{item.title}</div>
                  <div className="shm-row-sub">{item.turns_count} 条记录 · {item.expires_at ? '定时过期' : '长期有效'}</div>
                </div>
                <button type="button" className="shm-btn" aria-label="复制链接" onClick={() => void copyText(full, { readonly: true }).then((ok) => ok && toast.success('链接已复制'))}>
                  <Copy />
                </button>
                <button type="button" className="shm-btn" onClick={() => void removeShare(item.token)} aria-label="撤销">
                  <Trash2 />
                </button>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  ) : null;

  /** 这一页签的几个按钮：最后一个是主按钮。电脑上主按钮在右下；手机上倒过来，主按钮贴左（右下角可能有平台浮标） */
  const acts: { key: string; node: React.ReactNode }[] = tab === 'image' ? [
    { key: 'png', node: <button type="button" className="shm-btn" disabled={!imgBlob || imgBusy} onClick={downloadLongImage}><Download /> 下载 PNG</button> },
    { key: 'copy', node: <button type="button" className="shm-btn pri" disabled={!imgBlob || imgBusy} onClick={() => void copyLongImage()}><Copy /> 复制长图</button> },
  ] : tab === 'doc' ? [
    { key: 'md', node: <button type="button" className="shm-btn" onClick={() => void copyText(liveDoc().markdown, { readonly: true }).then((ok) => ok && toast.success('Markdown 已复制'))}><Copy /> 复制 Markdown</button> },
    { key: 'doc', node: <button type="button" className="shm-btn pri" disabled={docBusy || !docCheck.ok} onClick={() => void exportFeishuDoc()}><FileText /> {docBusy ? '生成中…' : docResult ? '重新生成飞书文档' : '生成飞书文档'}</button> },
  ] : [
    { key: 'see', node: <button type="button" className="shm-btn" onClick={() => void downloadOfflineHtml(true)}><ExternalLink /> 预览网页</button> },
    { key: 'html', node: <button type="button" className="shm-btn" onClick={() => void downloadOfflineHtml(false)}><Download /> 下载离线网页 (.html)</button> },
    { key: 'web', node: <button type="button" className="shm-btn pri" disabled={webBusy || !webPreCheck.ok} onClick={() => void buildOnlineWebShare()}><Globe /> {webBusy ? '生成中…' : '生成在线分享链接'}</button> },
  ];

  const pane = (
    <>
      <div className="shm-tools">
        {toolbar}
        {hitsPanel}
        {blocksPanel}
      </div>
      {tab === 'image' ? imageStage : tab === 'doc' ? docStage : webStage}
      {cutBar}
      {historyBar}
    </>
  );

  if (!desktop) {
    return (
      <>
        <Sheet open onClose={onClose} title="分享对话" className="shm-sheet">
          {tabs}
          {rangeBar}
          <label className="shm-mtitle">
            <span>标题</span>
            {titleInput}
          </label>
          <div className="shm-mpane">{pane}</div>
          <div className="shm-mfoot">{[...acts].reverse().map((a) => <React.Fragment key={a.key}>{a.node}</React.Fragment>)}</div>
        </Sheet>
        <Dialog open={pickingRounds} onOpenChange={(next) => { if (!next) setPickingRounds(false); }}>
          <DialogFullscreenContent
            title="选轮次"
            zLayer="modal"
            className="shm-mpick"
            role="dialog"
            aria-label="选轮次"
          >
            <div className="shm-mpick-head">
              <button type="button" aria-label="返回" onClick={() => setPickingRounds(false)}><ChevronLeft /></button>
              <b>选轮次</b>
              <button type="button" className="shm-mpick-done" onClick={() => setPickingRounds(false)}>确定</button>
            </div>
            {picker}
          </DialogFullscreenContent>
        </Dialog>
      </>
    );
  }
  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog
        open
        onOpenChange={(next, details) => {
          if (next) return;
          if (details.reason === 'escape-key') {
            if (composingRef.current) {
              details.cancel();
              return;
            }
            const active = typeof document !== 'undefined' ? document.activeElement : null;
            if (isEditableTarget(active)) {
              details.cancel();
              active.blur?.();
              return;
            }
            if (pickingRounds) {
              details.cancel();
              setPickingRounds(false);
              return;
            }
          }
          onClose();
        }}
      >
        <DialogContent
          title="分享对话"
          hideHeader
          noPadding
          size="xl"
          className="shm-card shm-wide"
          aria-label="分享对话"
        >
          <div className="shm-head">
            <h3>分享对话</h3>
            {tabs}
            <label className="shm-tl">
              <span>标题</span>
              {titleInput}
            </label>
            <button type="button" className="shm-x" onClick={onClose} aria-label="关闭">
              <X />
            </button>
          </div>
          <div className="shm-cols">
            {wide ? <aside className="shm-side" aria-label="选轮次">{picker}</aside> : null}
            <section className="shm-pane">
              {wide ? null : rangeBar}
              {pane}
              <div className="shm-foot">{acts.map((a) => <React.Fragment key={a.key}>{a.node}</React.Fragment>)}</div>
            </section>
            {!wide && pickingRounds ? (
              <div className="shm-drawer-mask" onClick={(e) => { if (e.target === e.currentTarget) setPickingRounds(false); }}>
                <aside className="shm-drawer" aria-label="选轮次">
                  <div className="shm-drawer-head">
                    <b>选轮次</b>
                    <button type="button" className="shm-btn pri" onClick={() => setPickingRounds(false)}>确定</button>
                  </div>
                  {picker}
                </aside>
              </div>
            ) : null}
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
};
