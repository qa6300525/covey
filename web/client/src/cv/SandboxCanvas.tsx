/**
 * 统一宽屏画布外壳组件（v89/v90）：
 * - 原生车道（kind === 'native'）：在同一外壳内直接渲染交互流程图、ECharts 宽屏数据图与可排序筛选排查对比表，零 iframe、零模型代码；
 * - 沙箱车道（kind === 'sandbox' 或 v89）：在严格隔离的 iframe sandbox="allow-scripts" 中渲染经过校验的图解 HTML/SVG，按随机 token 独立追踪加载计数，脚本或导航异常自动退回静态 PNG；
 * - 两类车道共享顶栏多档切换、深浅色无闪同步、分屏展开、选中检验条与宿主独占的摘录/追问写动作。
 */
import React, { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { BookmarkPlus, Check, Columns2, Image as ImageIcon, MessageSquarePlus, X } from 'lucide-react';
import type { NativeKvItem, TurnCanvas, TurnCanvasState } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import {
  buildCanvasSrcDoc,
  canPushCanvasTheme,
  CANVAS_DEFAULT_HEIGHT,
  CANVAS_MAX_INLINE_HEIGHT,
  CANVAS_MIN_HEIGHT,
  CANVAS_MSG_TAG,
  createCanvasLoadTracker,
  createCanvasToken,
  formatCanvasAskPrompt,
  formatCanvasExcerptText,
  parseCanvasMessage,
  type CanvasLoadTracker,
} from './canvasDoc';
import { openCanvasInSplit } from './canvasStore';
import { NativeChartView } from './NativeChartView';
import { NativeFlowView, type NativeCanvasSelection } from './NativeFlowView';
import { NativeTableView } from './NativeTableView';
import { NoteExcerptCtx } from './noteExcerptCtx';
import { dispatchNoteComposerInsert } from './noteStore';
import { useUi } from './store';
import { FigureImages, Lightbox, type DrawnImage } from './TurnImages';
import './canvas.css';

interface SelectedCanvasItem {
  kind: 'node' | 'selection';
  id?: string;
  label: string;
  detail: string;
  meta?: NativeKvItem[];
}

export interface SandboxCanvasProps {
  canvas: TurnCanvas;
  caption: string;
  states: readonly [string, string][];
  pick: number;
  topicKey?: string;
  turnKey?: string;
  seq?: number;
  origSeq?: number;
  canvasIdx?: number;
  standalone?: boolean;
  readOnly?: boolean;
}

/** 量到过的画布高度按“哪个话题哪一轮第几个画布”记在内存里：重挂时按它占位，不先按 300px 画再撑开（最多记 HEIGHT_KEPT 个，旧的先丢） */
const HEIGHT_KEPT = 200;
const measuredHeights = new Map<string, number>();
const rememberHeight = (key: string, h: number): void => {
  measuredHeights.delete(key);
  measuredHeights.set(key, h);
  while (measuredHeights.size > HEIGHT_KEPT) {
    const oldest: string | undefined = measuredHeights.keys().next().value;
    if (oldest === undefined) break;
    measuredHeights.delete(oldest);
  }
};

export const SandboxCanvas: React.FC<SandboxCanvasProps> = ({
  canvas,
  caption,
  states,
  pick,
  topicKey,
  turnKey,
  seq,
  origSeq,
  canvasIdx = 0,
  standalone = false,
  readOnly = false,
}) => {
  const ui = useUi();
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const excerptCtx = useContext(NoteExcerptCtx);

  const isNative: boolean = canvas.kind === 'native' && Boolean(canvas.spec);
  const nativeSpec = isNative ? canvas.spec : undefined;

  const theme: 'light' | 'dark' = ui.light ? 'light' : 'dark';
  const initialThemeRef = useRef<'light' | 'dark'>(theme);
  const themeRef = useRef<'light' | 'dark'>(theme);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const readyTimerRef = useRef<number | null>(null);
  const trackerRef = useRef<CanvasLoadTracker>(createCanvasLoadTracker());

  const canvasStates: TurnCanvasState[] = useMemo(() => {
    if (nativeSpec) {
      return nativeSpec.views.length > 1
        ? nativeSpec.views.map((v, idx: number) => ({ label: v.label || `视图 ${idx + 1}`, value: v.label || String(idx) }))
        : [];
    }
    if (canvas.states?.length) return canvas.states;
    if (states.length > 1) return states.map(([label]) => ({ label, value: label }));
    return [];
  }, [nativeSpec, canvas.states, states]);

  const initialIdx: number = useMemo(() => {
    const raw = standalone ? pick : (canvas.pick ?? pick ?? 0);
    return canvasStates.length ? Math.max(0, Math.min(raw, canvasStates.length - 1)) : 0;
  }, [standalone, canvas.pick, pick, canvasStates.length]);

  const [stateIdx, setStateIdx] = useState<number>(initialIdx);
  const heightKey: string = turnKey ? `${standalone ? 's' : 'i'}|${topicKey ?? ''}|${turnKey}|${canvasIdx}` : '';
  const [height, setHeight] = useState<number>(() => (heightKey ? measuredHeights.get(heightKey) : undefined) ?? CANVAS_DEFAULT_HEIGHT);
  const heightKeyRef = useRef<string>(heightKey);
  heightKeyRef.current = heightKey;
  const [selected, setSelected] = useState<SelectedCanvasItem | null>(null);
  const [scriptError, setScriptError] = useState<boolean>(false);
  const [navBlocked, setNavBlocked] = useState<boolean>(false);
  const [nativeError, setNativeError] = useState<boolean>(false);
  const [excerptDone, setExcerptDone] = useState<boolean>(false);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);

  // 仅当切换独立画布实例或外部指定 pick 变化时重置档位，避免轮询刷新抖动
  const prevInstanceRef = useRef<string>(`${canvas.id}:${standalone ? pick : ''}`);
  useEffect(() => {
    const nextKey = `${canvas.id}:${standalone ? pick : ''}`;
    if (prevInstanceRef.current !== nextKey) {
      prevInstanceRef.current = nextKey;
      setStateIdx(initialIdx);
      setSelected(null);
      setNativeError(false);
    }
  }, [canvas.id, standalone, pick, initialIdx]);

  const safeIdx: number = canvasStates.length ? Math.max(0, Math.min(stateIdx, canvasStates.length - 1)) : 0;
  const activeState: TurnCanvasState | undefined = canvasStates[safeIdx];
  const displayCaption: string = caption.trim() || canvas.caption || nativeSpec?.caption || '图解';

  const fallbackImages: DrawnImage[] = useMemo(() => {
    const out: DrawnImage[] = [];
    for (const [label, pic] of states) {
      if (pic.startsWith('img:')) {
        out.push({ id: pic.slice(4), note: label ? `${label} · ${displayCaption}` : displayCaption });
      }
    }
    return out;
  }, [states, displayCaption]);

  useEffect(() => {
    if (!excerptDone) return undefined;
    const t: number = window.setTimeout(() => setExcerptDone(false), 1800);
    return () => window.clearTimeout(t);
  }, [excerptDone]);

  // 仅沙箱车道构造 srcDoc 与 128 位随机 token；每次内容或档位变化轮换 token 并重建 iframe
  const { token, srcDoc, bakedTheme } = useMemo(() => {
    if (isNative || !canvas.html) {
      return { token: '', srcDoc: '', bakedTheme: initialThemeRef.current };
    }
    const nextToken: string = createCanvasToken();
    const nextTheme: 'light' | 'dark' = initialThemeRef.current;
    return {
      token: nextToken,
      bakedTheme: nextTheme,
      srcDoc: buildCanvasSrcDoc({
        html: canvas.html,
        theme: nextTheme,
        varyName: canvas.vary_name,
        stateValue: activeState?.value,
        token: nextToken,
        mode: standalone ? 'split' : 'inline',
      }),
    };
  }, [isNative, canvas.html, canvas.vary_name, activeState?.value, standalone]);

  // 在渲染期即时激活本 token 的加载计数槽位，杜绝新 iframe onLoad 抢在 useEffect 前引发闪烁或误判
  if (token) {
    trackerRef.current.setActive(token, bakedTheme);
  }

  useEffect(() => {
    if (!token) return undefined;
    trackerRef.current.setActive(token, bakedTheme);
    if (readyTimerRef.current) {
      window.clearTimeout(readyTimerRef.current);
      readyTimerRef.current = null;
    }
    setNavBlocked(false);
    setScriptError(false);
    setSelected(null);
    return () => {
      if (readyTimerRef.current) {
        window.clearTimeout(readyTimerRef.current);
        readyTimerRef.current = null;
      }
    };
  }, [token, bakedTheme]);

  const pushTheme = useCallback(
    (nextTheme: 'light' | 'dark'): void => {
      if (!token) return;
      try {
        frameRef.current?.contentWindow?.postMessage(
          { [CANVAS_MSG_TAG]: 1, token, type: 'theme', theme: nextTheme },
          '*',
        );
        trackerRef.current.get(token, bakedTheme).syncedTheme = nextTheme;
      } catch {
        /* 沙箱尚未就绪时由首载握手同步 */
      }
    },
    [token, bakedTheme],
  );

  useEffect(() => {
    themeRef.current = theme;
    initialThemeRef.current = theme;
    if (!token) return;
    const st = trackerRef.current.get(token, bakedTheme);
    if (canPushCanvasTheme(st.loads, st.navBlocked, st.ready) && theme !== st.syncedTheme) {
      pushTheme(theme);
    }
  }, [theme, token, bakedTheme, pushTheme]);

  const handleFrameLoad = useCallback(
    (forToken: string): void => {
      const next = trackerRef.current.onLoad(forToken, bakedTheme);
      if (!next) return;
      if (next.navBlocked) {
        setNavBlocked(true);
        return;
      }
      if (next.allowTheme) {
        const st = trackerRef.current.get(forToken, bakedTheme);
        if (st.ready) {
          if (themeRef.current !== st.syncedTheme) {
            pushTheme(themeRef.current);
          }
        } else {
          if (readyTimerRef.current) window.clearTimeout(readyTimerRef.current);
          readyTimerRef.current = window.setTimeout(() => {
            if (!trackerRef.current.isActive(forToken)) return;
            const cur = trackerRef.current.get(forToken, bakedTheme);
            if (!cur.ready && !cur.navBlocked && !cur.scriptError) {
              cur.navBlocked = true;
              setNavBlocked(true);
            }
          }, 180);
        }
      }
    },
    [bakedTheme, pushTheme],
  );

  const doExcerpt = useCallback(
    (text: string, heading?: string): void => {
      if (!excerptCtx || !text.trim()) return;
      excerptCtx.onExcerpt({
        text: text.trim(),
        heading: heading || displayCaption,
        ...(seq ? { seq } : {}),
        ...(origSeq ? { origSeq } : {}),
        ...(topicKey ? { topicKey } : {}),
        kind: 'paragraph',
      });
      setExcerptDone(true);
    },
    [excerptCtx, displayCaption, seq, origSeq, topicKey],
  );

  const doAsk = useCallback(
    (prompt: string): void => {
      if (!topicKey || !prompt.trim()) return;
      dispatchNoteComposerInsert(topicKey, prompt);
    },
    [topicKey],
  );

  useEffect(() => {
    if (!token) return undefined;
    const onMessage = (ev: MessageEvent): void => {
      if (!trackerRef.current.isActive(token)) return;
      const st = trackerRef.current.get(token, bakedTheme);
      // 已触发脚本异常回退静态图后，卸载 iframe 会引发 pagehide/nav，不再改判为异常跳转
      if (st.navBlocked || st.scriptError) return;
      const msg = parseCanvasMessage(ev.data, token);
      if (!msg) return;
      // 文档卸载跳转（pagehide）送达父页面时 ev.source 可能已断开为 null，只要随机令牌匹配即立即阻断
      if (msg.type === 'nav') {
        st.navBlocked = true;
        setNavBlocked(true);
        return;
      }
      if (!frameRef.current || ev.source !== frameRef.current.contentWindow) return;
      switch (msg.type) {
        case 'ready': {
          st.ready = true;
          if (readyTimerRef.current) {
            window.clearTimeout(readyTimerRef.current);
            readyTimerRef.current = null;
          }
          if (themeRef.current !== st.syncedTheme && canPushCanvasTheme(st.loads, st.navBlocked, true)) {
            pushTheme(themeRef.current);
          }
          break;
        }
        case 'resize': {
          const maxH: number = standalone ? 2400 : CANVAS_MAX_INLINE_HEIGHT;
          const h: number = Math.max(CANVAS_MIN_HEIGHT, Math.min(maxH, msg.height));
          setHeight(h);
          if (heightKeyRef.current) rememberHeight(heightKeyRef.current, h);
          break;
        }
        case 'select': {
          if (!msg.label && !msg.detail) setSelected(null);
          else setSelected({ kind: 'node', label: msg.label || '选中节点', detail: msg.detail });
          break;
        }
        case 'selection': {
          setSelected({ kind: 'selection', label: '选中文字', detail: msg.text });
          break;
        }
        case 'error': {
          st.scriptError = true;
          if (readyTimerRef.current) {
            window.clearTimeout(readyTimerRef.current);
            readyTimerRef.current = null;
          }
          setScriptError(true);
          break;
        }
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [token, bakedTheme, standalone, pushTheme]);

  const clearSelection = (): void => {
    setSelected(null);
    if (!token) return;
    const st = trackerRef.current.get(token, bakedTheme);
    if (!canPushCanvasTheme(st.loads, st.navBlocked, st.ready)) return;
    try {
      frameRef.current?.contentWindow?.postMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'clear-selection' }, '*');
    } catch {
      /* ignore */
    }
  };

  const handleNativeSelect = useCallback((item: NativeCanvasSelection | null): void => {
    if (!item) {
      setSelected(null);
      return;
    }
    setSelected({
      kind: 'node',
      id: item.id,
      label: item.label,
      detail: item.detail,
      meta: item.meta,
    });
  }, []);

  const handleNativeReady = useCallback((): void => {
    setNativeError(false);
  }, []);

  const handleNativeError = useCallback((): void => {
    setNativeError(true);
  }, []);

  if (!isNative && navBlocked && fallbackImages.length > 0) {
    return (
      <FigureImages
        caption={displayCaption}
        states={states}
        pick={safeIdx}
        fallbackNotice="检测到图解内异常跳转，已自动切回静态图"
      />
    );
  }

  if (!isNative && scriptError && fallbackImages.length > 0) {
    return (
      <FigureImages
        caption={displayCaption}
        states={states}
        pick={safeIdx}
        fallbackNotice="图解脚本异常，已自动切回静态图"
      />
    );
  }

  if (isNative && nativeError && fallbackImages.length > 0) {
    return (
      <div>
        <FigureImages
          caption={displayCaption}
          states={states}
          pick={safeIdx}
          fallbackNotice="图表引擎未能加载，已自动切回静态图"
        />
        <div className="cv-canvas-retry-row">
          <button
            type="button"
            className="cv-canvas-btn"
            data-testid="canvas-retry-native-btn"
            onClick={() => setNativeError(false)}
          >
            重试加载交互图表
          </button>
        </div>
      </div>
    );
  }

  const canSplit: boolean = !standalone && Boolean(topicKey && turnKey);
  const activeNativeView = nativeSpec ? nativeSpec.views[Math.min(safeIdx, nativeSpec.views.length - 1)] : undefined;
  const nativeFootNote: string = activeNativeView?.note || nativeSpec?.note || '';

  return (
    <figure
      className={`cv-canvas${isNative ? ' is-native' : ' is-sandbox'}`}
      data-testid={isNative ? 'native-canvas' : 'sandbox-canvas'}
      data-canvas-id={canvas.id}
      data-canvas-kind={isNative ? nativeSpec?.kind : 'sandbox'}
    >
      <div className="cv-canvas-hd">
        <div className="cv-canvas-hd-top">
          <figcaption className="cv-canvas-title" title={displayCaption}>
            {displayCaption}
          </figcaption>
          <div className="cv-canvas-acts">
            {canvasStates.length > 1 ? (
              <div className="cv-canvas-seg" role="tablist" aria-label="切换图解档位">
                {canvasStates.map((st: TurnCanvasState, i: number) => (
                  <button
                    key={`${st.label}-${i}`}
                    type="button"
                    role="tab"
                    aria-selected={i === safeIdx}
                    className={`cv-canvas-seg-btn${i === safeIdx ? ' on' : ''}`}
                    onClick={() => {
                      setStateIdx(i);
                      setSelected(null);
                    }}
                  >
                    {st.label || `档位 ${i + 1}`}
                  </button>
                ))}
              </div>
            ) : null}
            {excerptCtx ? (
              <button
                type="button"
                className={`cv-canvas-btn${excerptDone ? ' is-done' : ''}`}
                data-testid="canvas-excerpt-btn"
                title="将图解要点摘录进笔记"
                onClick={() =>
                  doExcerpt(
                    formatCanvasExcerptText(displayCaption, selected?.label, selected?.detail),
                    displayCaption,
                  )
                }
              >
                {excerptDone ? <Check aria-hidden="true" /> : <BookmarkPlus aria-hidden="true" />}
                <span>{excerptDone ? '已摘录' : '摘录'}</span>
              </button>
            ) : null}
            {topicKey && !readOnly ? (
              <button
                type="button"
                className="cv-canvas-btn"
                data-testid="canvas-ask-btn"
                title="引用此图解追问"
                onClick={() =>
                  doAsk(formatCanvasAskPrompt(displayCaption, selected?.label, selected?.detail))
                }
              >
                <MessageSquarePlus aria-hidden="true" />
                <span>追问</span>
              </button>
            ) : null}
            {canSplit ? (
              <button
                type="button"
                className="cv-canvas-btn"
                data-testid="canvas-split-btn"
                title={desktop ? '在右侧分屏展开此图解' : '全屏查看此图解'}
                onClick={() => {
                  if (!topicKey || !turnKey) return;
                  openCanvasInSplit({
                    topicKey,
                    turnKey,
                    canvasIdx,
                    caption: displayCaption,
                    canvas,
                    states,
                    pick: safeIdx,
                    seq,
                    origSeq,
                    desktop,
                    navigate,
                  });
                }}
              >
                <Columns2 aria-hidden="true" />
                <span>{desktop ? '分屏展开' : '全屏'}</span>
              </button>
            ) : null}
            {fallbackImages.length > 0 ? (
              <button
                type="button"
                className="cv-canvas-btn"
                data-testid="canvas-static-btn"
                title="查看静态图（同步版 PNG）"
                onClick={() => setLightboxOpen(true)}
              >
                <ImageIcon aria-hidden="true" />
                <span>静态图</span>
              </button>
            ) : null}
          </div>
        </div>
        {isNative ? (
          nativeSpec?.subtitle ? (
            <div className="cv-canvas-sub">{nativeSpec.subtitle}</div>
          ) : null
        ) : (
          <div className="cv-canvas-warn" data-testid="canvas-trust-hint">
            图解内容由模型生成，不要在里面输入账号密码
          </div>
        )}
      </div>

      <div className="cv-canvas-stage">
        {isNative && nativeSpec ? (
          nativeSpec.kind === 'flow' ? (
            <NativeFlowView
              view={nativeSpec.views[Math.min(safeIdx, nativeSpec.views.length - 1)]}
              selectedId={selected?.id ?? null}
              onSelect={handleNativeSelect}
            />
          ) : nativeSpec.kind === 'chart' ? (
            <NativeChartView
              spec={nativeSpec}
              view={nativeSpec.views[Math.min(safeIdx, nativeSpec.views.length - 1)]}
              theme={theme}
              standalone={standalone}
              onSelect={handleNativeSelect}
              onReady={handleNativeReady}
              onError={handleNativeError}
            />
          ) : (
            <NativeTableView
              view={nativeSpec.views[Math.min(safeIdx, nativeSpec.views.length - 1)]}
              selectedId={selected?.id ?? null}
              onSelect={handleNativeSelect}
            />
          )
        ) : navBlocked ? (
          <div className="cv-canvas-note" data-testid="canvas-nav-blocked">
            检测到图解内异常跳转，已停止加载该视图。
          </div>
        ) : (
          <iframe
            key={token}
            ref={frameRef}
            className="cv-canvas-frame"
            title={displayCaption}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            srcDoc={srcDoc}
            style={{ height: `${height}px` }}
            onLoad={() => handleFrameLoad(token)}
          />
        )}
      </div>

      {selected ? (
        <div className="cv-canvas-sel" data-testid="canvas-selection-bar">
          <div className="cv-canvas-sel-main">
            <span className="cv-canvas-sel-tx" title={selected.detail || selected.label}>
              <strong>{selected.label}</strong>
              {selected.detail && selected.detail !== selected.label ? selected.detail : ''}
            </span>
            <div className="cv-canvas-sel-acts">
              {excerptCtx ? (
                <button
                  type="button"
                  className="cv-canvas-btn"
                  data-testid="canvas-sel-excerpt"
                  onClick={() =>
                    doExcerpt(
                      formatCanvasExcerptText(displayCaption, selected.label, selected.detail),
                      selected.label,
                    )
                  }
                >
                  <BookmarkPlus aria-hidden="true" />
                  <span>摘录此项</span>
                </button>
              ) : null}
              {topicKey && !readOnly ? (
                <button
                  type="button"
                  className="cv-canvas-btn"
                  data-testid="canvas-sel-ask"
                  onClick={() =>
                    doAsk(formatCanvasAskPrompt(displayCaption, selected.label, selected.detail))
                  }
                >
                  <MessageSquarePlus aria-hidden="true" />
                  <span>追问此项</span>
                </button>
              ) : null}
              <button
                type="button"
                className="cv-canvas-btn"
                aria-label="取消选中"
                title="取消选中"
                onClick={clearSelection}
              >
                <X aria-hidden="true" />
              </button>
            </div>
          </div>
          {selected.meta?.length ? (
            <dl className="cv-canvas-sel-meta">
              {selected.meta.map((m: NativeKvItem, idx: number) => (
                <div key={`${m.k}-${idx}`} className="cv-canvas-sel-kv">
                  <dt>{m.k}</dt>
                  <dd>{m.v}</dd>
                </div>
              ))}
            </dl>
          ) : null}
        </div>
      ) : null}

      {isNative && nativeFootNote ? (
        <div className="cv-canvas-note">{nativeFootNote}</div>
      ) : null}

      {!isNative && scriptError ? (
        <div className="cv-canvas-note">图解脚本执行异常，部分交互可能不可用。</div>
      ) : null}

      {lightboxOpen && fallbackImages.length > 0 ? (
        <Lightbox
          images={fallbackImages}
          at={Math.min(safeIdx, fallbackImages.length - 1)}
          onAt={(i: number) => setStateIdx(i)}
          onClose={() => setLightboxOpen(false)}
        />
      ) : null}
    </figure>
  );
};
