/**
 * 原生宽屏数据图视图（v90，基于仓库已安装的 ECharts 6.1 按需异步拆包）：
 * - 通过动态 import('echarts/core') 拆入独立 vendor-echarts 分块，不进入首屏包；
 * - 从 tokens.css 读取暖石深浅双主题图表色板，主题切换实时重绘不闪屏；
 * - 支持柱状/堆叠柱/折线/面积/散点、双 Y 轴、水平参考线与顶部实测 KPI，点选柱/点可联动外壳摘录与追问。
 */
import React, { useEffect, useRef, useState } from 'react';
import type {
  NativeChartKpi,
  NativeChartSpec,
  NativeChartView as ChartViewData,
  NativeKvItem,
} from '@shared/api.interface';
import type { NativeCanvasSelection } from './NativeFlowView';
import type { EChartsInstance } from './echartsRuntime';
import { capCanvasMeta, formatCanvasNumber } from './canvasDoc';
import { buildNativeChartOption, type ChartPalette } from './nativeChartOption';

export interface NativeChartViewProps {
  spec: NativeChartSpec;
  view: ChartViewData;
  theme: 'light' | 'dark';
  standalone: boolean;
  onSelect: (item: NativeCanvasSelection | null) => void;
  onReady?: () => void;
  onError?: () => void;
}

function readPalette(el: HTMLElement): ChartPalette {
  const cs = window.getComputedStyle(el);
  const read = (name: string): string => cs.getPropertyValue(name).trim();
  const c1 = read('--cv-chart-1');
  const c2 = read('--cv-chart-2');
  const c3 = read('--cv-chart-3');
  const c4 = read('--cv-chart-4');
  const c5 = read('--cv-chart-5');
  const c6 = read('--cv-chart-6');
  return {
    colors: [c1, c2, c3, c4, c5, c6],
    tone: {
      neutral: c6,
      blue: c1,
      ok: c2,
      warn: c3,
      red: c4,
    },
    grid: read('--cv-chart-grid'),
    axis: read('--cv-chart-axis'),
    text: read('--t1'),
    tipBg: read('--cv-chart-tip-bg'),
    tipLine: read('--cv-chart-tip-line'),
  };
}

let echartsLoader: Promise<typeof import('./echartsRuntime')> | null = null;

function loadECharts(): Promise<typeof import('./echartsRuntime')> {
  if (!echartsLoader) {
    echartsLoader = import('./echartsRuntime').catch((err: unknown) => {
      echartsLoader = null;
      console.error('[canvas] echarts chunk load failed', err);
      throw err;
    });
  }
  return echartsLoader;
}

export const NativeChartView: React.FC<NativeChartViewProps> = ({
  spec,
  view,
  theme,
  standalone,
  onSelect,
  onReady,
  onError,
}) => {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasBoxRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<EChartsInstance | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const viewRef = useRef(view);
  viewRef.current = view;
  const specRef = useRef(spec);
  specRef.current = spec;

  const [ready, setReady] = useState<boolean>(false);
  const [failed, setFailed] = useState<boolean>(false);
  const [failCount, setFailCount] = useState<number>(0);
  const [retrySeq, setRetrySeq] = useState<number>(0);

  // 初始化 ECharts 实例并挂接容器尺寸自适应与点选事件
  useEffect(() => {
    let alive = true;
    const box = canvasBoxRef.current;
    if (!box) return undefined;
    let ro: ResizeObserver | null = null;

    void loadECharts()
      .then(({ echarts }) => {
        if (!alive || !canvasBoxRef.current) return;
        const inst = echarts.init(canvasBoxRef.current, undefined, { renderer: 'canvas' });
        chartRef.current = inst;
        inst.on('click', (params: { dataIndex?: number }) => {
          const idx = typeof params.dataIndex === 'number' ? params.dataIndex : -1;
          const curView = viewRef.current;
          const curSpec = specRef.current;
          if (idx < 0 || idx >= curView.x.length) return;
          const xLabel = curView.x[idx] || `#${idx + 1}`;
          const meta: NativeKvItem[] = [];
          const parts: string[] = [];
          for (const s of curView.series) {
            const val = s.data[idx] ?? null;
            const unit = s.y_axis === 1 ? (curSpec.y2_unit || '') : (curSpec.y_unit || '');
            const shown = `${formatCanvasNumber(val)}${unit ? ` ${unit}` : ''}`;
            meta.push({ k: s.name, v: shown });
            parts.push(`${s.name} ${shown}`);
          }
          onSelectRef.current({
            id: `pt-${idx}`,
            label: `${curSpec.x_label ? `${curSpec.x_label} ` : ''}${xLabel}`,
            detail: parts.join(' · '),
            meta: capCanvasMeta(meta),
          });
        });
        if (typeof ResizeObserver !== 'undefined') {
          ro = new ResizeObserver(() => {
            chartRef.current?.resize();
          });
          ro.observe(canvasBoxRef.current);
        }
        setFailed(false);
        setFailCount(0);
        setReady(true);
        onReady?.();
      })
      .catch((err: unknown) => {
        console.error('[canvas] echarts init failed', err);
        if (!alive) return;
        setFailed(true);
        setFailCount((n: number) => n + 1);
        onError?.();
      });

    return () => {
      alive = false;
      ro?.disconnect();
      if (chartRef.current) {
        chartRef.current.dispose();
        chartRef.current = null;
      }
      setReady(false);
    };
  }, [onReady, onError, retrySeq]);

  // 数据、档位或深浅主题变化时就地刷新 ECharts option，避免闪烁和重建
  useEffect(() => {
    const inst = chartRef.current;
    const host = hostRef.current;
    if (!ready || !inst || !host) return;
    const pal = readPalette(host);
    const boxW: number = canvasBoxRef.current?.clientWidth || 640;
    inst.setOption(buildNativeChartOption(spec, view, pal, boxW), true);
    inst.resize();
  }, [ready, spec, view, theme]);

  if (failed) {
    return (
      <div className="cv-chart-empty" data-testid="native-chart-error">
        <span>
          {failCount >= 2
            ? '图表引擎多次加载失败（可能页面版本已更新），请刷新页面后重试。'
            : '图表引擎加载失败，请检查网络后重试。'}
        </span>
        <button
          type="button"
          className="cv-canvas-btn"
          data-testid="native-chart-retry"
          onClick={() => {
            setFailed(false);
            setRetrySeq((n: number) => n + 1);
          }}
        >
          重试加载
        </button>
      </div>
    );
  }

  return (
    <div
      ref={hostRef}
      className={`cv-chart${standalone ? ' is-standalone' : ''}`}
      data-testid="native-chart-view"
      data-theme={theme}
    >
      {view.kpis?.length ? (
        <dl className="cv-chart-kpis" data-n={Math.min(4, view.kpis.length)}>
          {view.kpis.map((kpi: NativeChartKpi, idx: number) => (
            <div key={`${kpi.label}-${idx}`} className="cv-chart-kpi">
              <dt>{kpi.label}</dt>
              <dd className={`cv-chart-kpi-v tone-${kpi.tone}`}>
                <span>{kpi.value}</span>
                {kpi.unit ? <span className="cv-chart-kpi-u">{kpi.unit}</span> : null}
              </dd>
              {kpi.delta ? <dd className="cv-chart-kpi-d">{kpi.delta}</dd> : null}
            </div>
          ))}
        </dl>
      ) : null}
      <div
        ref={canvasBoxRef}
        className="cv-chart-canvas"
        aria-label={spec.caption}
        role="img"
      />
      <div className="cv-chart-hint">点击任意数据柱或折线点，可在下方摘录或带数据追问</div>
    </div>
  );
};
