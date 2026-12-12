/**
 * 原生宽屏数据图（ECharts）的纯 option 构造器（零 React / 零 DOM，供 NativeChartView 与 Node ECharts SSR 单测共用）：
 * - 参考线挂在独立不进图例的隐藏系列上，并把参考线值作为透明锚点交给 ECharts 原生轴范围算法计算：
 *   同时解决参考线高于/低于数据时不画、右轴仅参考线无数据时出空 0~1 刻度、图例藏系列丢线，以及上下双参考线时轴端刻度叠字；
 * - markLine 显式设 precision: -1，避免 ECharts 默认 2 位小数取整导致 0.002/0.005/0.125 等小数参考线错位或消失。
 */
import type {
  NativeCanvasTone,
  NativeChartRefLine,
  NativeChartSeries,
  NativeChartSpec,
  NativeChartView as ChartViewData,
} from '@shared/api.interface';

export interface ChartPalette {
  colors: string[];
  tone: Record<NativeCanvasTone, string>;
  grid: string;
  axis: string;
  text: string;
  tipBg: string;
  tipLine: string;
}

/** 网页宽屏数据图紧凑坐标轴刻度（1 万起缩写为 K/M/B/T，飞书 320px 静态图因窄边距自 1000 起缩写；不影响 tooltip 精确值） */
export function fmtAxisTick(val: number): string {
  if (!Number.isFinite(val)) return '';
  if (Object.is(val, -0) || val === 0) return '0';
  const sign = val < 0 ? '-' : '';
  const abs = Math.abs(val);
  const compact = (div: number, suffix: string): string => {
    const scaled = abs / div;
    const txt = scaled >= 100 ? String(Math.round(scaled)) : scaled.toFixed(1).replace(/\.0$/, '');
    return `${sign}${txt}${suffix}`;
  };
  if (abs >= 1e12) return compact(1e12, 'T');
  if (abs >= 1e9) return compact(1e9, 'B');
  if (abs >= 1e6) return compact(1e6, 'M');
  if (abs >= 1e4) return compact(1e3, 'K');
  if (Number.isInteger(val)) return String(val);
  return Number(val.toPrecision(4)).toString();
}

export function buildNativeChartOption(
  spec: NativeChartSpec,
  view: ChartViewData,
  pal: ChartPalette,
  boxW: number,
): Record<string, unknown> {
  const compact: boolean = boxW < 440;
  // 按容器实际宽度与系列名估算图例折行数，动态预留 grid.bottom 防止窄屏图例压住 X 轴刻度
  const legendEstW: number = view.series.reduce(
    (acc: number, s: NativeChartSeries) => acc + 28 + Math.min(20, s.name.length) * 11 + (compact ? 10 : 14),
    0,
  );
  const legendRows: number = Math.max(1, Math.min(4, Math.ceil(legendEstW / Math.max(200, boxW - 24))));
  const gridBottom: number = 28 + legendRows * 22;

  const refLinesByAxis0 = (view.lines || []).filter((ln: NativeChartRefLine) => ln.y_axis !== 1);
  const refLinesByAxis1 = (view.lines || []).filter((ln: NativeChartRefLine) => ln.y_axis === 1);
  const hasLeft: boolean =
    view.series.some((s: NativeChartSeries) => s.y_axis !== 1) || refLinesByAxis0.length > 0;
  const hasSecondAxis: boolean =
    view.series.some((s: NativeChartSeries) => s.y_axis === 1) || refLinesByAxis1.length > 0;

  const buildMarkLine = (lines: NativeChartRefLine[]) => ({
    // 禁用 ECharts 默认的 2 位小数取整，防止 0.002/0.005/0.125 等小数参考线画错位置或被取整出界
    precision: -1,
    symbol: ['none', 'none'],
    silent: true,
    label: {
      position: 'insideEndTop' as const,
      color: pal.axis,
      fontSize: 11,
      formatter: (p: { name?: string }) => p.name || '',
    },
    data: lines.map((ln: NativeChartRefLine) => ({
      name: ln.label,
      yAxis: ln.value,
      lineStyle: {
        color: pal.tone[ln.tone] || pal.axis,
        width: 1.5,
        type: ln.dashed ? ('dashed' as const) : ('solid' as const),
      },
    })),
  });

  const buildRefHostSeries = (axisIndex: 0 | 1, lines: NativeChartRefLine[]): Record<string, unknown> => {
    // 透明二维锚点 [0, value] 不增加 X 类目，只让 ECharts 原生纵轴算法把参考线纳入统一整洁刻度；
    // 正值最高参考线附带 5% 轻留白锚点，防止参考线紧贴顶边挡住 insideEndTop 标签
    const anchors: [number, number][] = lines.map((ln: NativeChartRefLine) => [0, ln.value]);
    const maxRef = Math.max(...lines.map((ln: NativeChartRefLine) => ln.value));
    if (maxRef > 0) anchors.push([0, maxRef * 1.05]);
    return {
      type: 'line',
      yAxisIndex: axisIndex,
      data: anchors,
      showSymbol: false,
      symbol: 'none',
      lineStyle: { opacity: 0, width: 0 },
      itemStyle: { opacity: 0 },
      emphasis: { disabled: true },
      silent: true,
      tooltip: { show: false },
      legendHoverLink: false,
      animation: false,
      markLine: buildMarkLine(lines),
    };
  };

  const ecSeries: Record<string, unknown>[] = view.series.map((s: NativeChartSeries, idx: number) => {
    const color = s.tone && s.tone !== 'neutral' ? pal.tone[s.tone] : pal.colors[idx % pal.colors.length];
    const axisIndex = s.y_axis === 1 ? 1 : 0;

    if (s.type === 'bar') {
      return {
        name: s.name,
        type: 'bar',
        yAxisIndex: axisIndex,
        data: s.data,
        ...(s.stack ? { stack: s.stack } : {}),
        barMaxWidth: 28,
        itemStyle: {
          color,
          borderRadius: s.stack ? [0, 0, 0, 0] : [3, 3, 0, 0],
          opacity: 0.88,
        },
        emphasis: { focus: 'series' as const },
      };
    }
    if (s.type === 'scatter') {
      return {
        name: s.name,
        type: 'scatter',
        yAxisIndex: axisIndex,
        data: s.data,
        symbolSize: 8,
        itemStyle: { color },
      };
    }
    return {
      name: s.name,
      type: 'line',
      yAxisIndex: axisIndex,
      data: s.data,
      smooth: Boolean(s.smooth),
      showSymbol: view.x.length <= 16,
      symbolSize: 6,
      lineStyle: {
        color,
        width: 2,
        type: s.dashed ? ('dashed' as const) : ('solid' as const),
      },
      itemStyle: { color },
      ...(s.type === 'area' ? { areaStyle: { color, opacity: 0.14 } } : {}),
    };
  });

  // 参考线挂在独立的无图例透明锚点系列上，切换图例显隐或无右轴数据系列时均按 ECharts 整齐刻度完整绘出
  if (refLinesByAxis0.length) {
    ecSeries.push(buildRefHostSeries(0, refLinesByAxis0));
  }
  if (refLinesByAxis1.length) {
    ecSeries.push(buildRefHostSeries(1, refLinesByAxis1));
  }

  const yAxisList: Record<string, unknown>[] = [
    {
      type: 'value',
      show: hasLeft,
      name: hasLeft ? (spec.y_label || spec.y_unit || '') : '',
      nameTextStyle: { color: pal.axis, fontSize: 11, padding: [0, 0, 0, 4] },
      axisLabel: { color: pal.axis, fontSize: 11, formatter: fmtAxisTick },
      splitLine: { show: hasLeft, lineStyle: { color: pal.grid } },
    },
    ...(hasSecondAxis
      ? [
          {
            type: 'value',
            name: spec.y2_label || spec.y2_unit || '',
            nameTextStyle: { color: pal.axis, fontSize: 11 },
            axisLabel: { color: pal.axis, fontSize: 11, formatter: fmtAxisTick },
            splitLine: { show: !hasLeft, lineStyle: { color: pal.grid } },
          },
        ]
      : []),
  ];

  return {
    animationDuration: 240,
    color: pal.colors,
    tooltip: {
      trigger: 'axis',
      confine: true,
      backgroundColor: pal.tipBg,
      borderColor: pal.tipLine,
      borderWidth: 1,
      textStyle: { color: pal.text, fontSize: 12 },
      axisPointer: {
        type: view.series.some((s: NativeChartSeries) => s.type === 'bar') ? 'shadow' : 'line',
      },
    },
    legend: {
      data: view.series.map((s: NativeChartSeries) => s.name),
      bottom: 2,
      left: 'center',
      itemWidth: 10,
      itemHeight: 8,
      itemGap: compact ? 10 : 14,
      padding: [2, 4, 2, 4],
      textStyle: { color: pal.axis, fontSize: 11 },
    },
    grid: {
      top: spec.y_label || spec.y_unit || spec.y2_label || spec.y2_unit ? 30 : 16,
      left: hasLeft ? (compact ? 42 : 52) : 16,
      right: hasSecondAxis ? (compact ? 42 : 52) : 16,
      bottom: gridBottom,
    },
    xAxis: {
      type: 'category',
      data: view.x,
      axisLine: { lineStyle: { color: pal.grid } },
      axisTick: { show: false },
      axisLabel: {
        color: pal.axis,
        fontSize: 11,
        hideOverlap: true,
      },
    },
    yAxis: yAxisList,
    series: ecSeries,
  };
}
