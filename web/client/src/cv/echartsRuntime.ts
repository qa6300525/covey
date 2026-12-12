/**
 * 按需注册 ECharts 6.1 核心模块（仅包含柱状、折线、散点、直角坐标系、提示框、图例、参考线与 Canvas 渲染器）。
 * 经由 NativeChartView 动态 import('./echartsRuntime') 加载，既支持 bundler 完整 tree-shaking，又拆入独立 vendor-echarts 异步分块不进入首屏。
 */
import * as echarts from 'echarts/core';
import { BarChart, LineChart, ScatterChart } from 'echarts/charts';
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';

echarts.use([
  BarChart,
  LineChart,
  ScatterChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  MarkLineComponent,
  CanvasRenderer,
]);

export { echarts };
export type EChartsInstance = ReturnType<typeof echarts.init>;
