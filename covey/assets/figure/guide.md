# 图解：怎么写、怎么出图、怎么放进回答

## 什么时候画、怎么选方式

- **画**：讲流程或架构、对比多组趋势或容量数据、拆解多行耗时或排查对比，或者讲复杂机制看图比读字快时才画。
- **不画**：一句话、一张简单 Markdown 表、一段代码能说清的；只是为了好看；数字是编的。
- **两条写法怎么选**：
  1. **常规流程、数据图表、排查对比表 → 优先写结构化 JSON**（`flow` / `chart` / `table`）：不用手写 HTML/CSS/SVG，网页端自动用原生暖石组件和 ECharts 宽屏渲染，支持分屏、点选追问、划词摘录，飞书卡片和分享长图自动生成清晰静态图。
  2. **特殊机制图、自定义内存/槽位仿真、异形示意图 → 写 HTML 片段**：网页端在隔离沙箱里响应式渲染，飞书卡片与分享长图截静态 PNG。
- 一条回答一般最多一张。结论照样写在正文里，图只帮着看清楚，正文不说“我画了一张图”。

---

## 方式一（首选）：结构化 JSON 原生宽屏视图

把一份 `.json` 文件写进本轮产物目录，然后直接运行 `covey figure render <文件.json>`。多档切换写在 JSON 的 `views` 里（最多 6 档，每档 `label` 最多 8 个字、不含 `|`）；只有一档时可直接省略 `views`。语义色 `tone` 支持 `neutral`、`blue`、`ok`、`warn`、`red`。

### 1. 交互流程图（`kind: "flow"`）

桌面按阶段横排、窄屏和手机自动纵排；点任意节点可在下方展开详情并直接摘录或追问：

```json
{
  "kind": "flow",
  "caption": "发布流水线：旧单在分流口漏掉合并检查",
  "subtitle": "点击节点查看原因与代码位置",
  "note": "修法：两路入库前先汇合到同一个合并校验入口",
  "views": [
    {
      "label": "整体流程",
      "stages": [
        {
          "title": "1. 入口",
          "nodes": [
            {
              "id": "in",
              "title": "收集任务清单",
              "sub": "读取提交与依赖关系",
              "tone": "blue",
              "tag": "起点",
              "detail": "汇总待发布提交并识别受影响模块。",
              "meta": [{"k": "代码", "v": "pipeline/intake.py"}]
            }
          ]
        },
        {
          "title": "2. 校验与合入",
          "nodes": [
            {
              "id": "merge",
              "title": "合并检查",
              "sub": "旧单曾跳过此步导致冲突",
              "tone": "red",
              "tag": "瓶颈",
              "items": [{"k": "新单", "v": "先合并再校验"}, {"k": "旧单", "v": "直出未校验"}],
              "detail": "旧单走独立分支跳过了统一合并校验。",
              "meta": [{"k": "影响", "v": "线上冲突回滚"}, {"k": "修法", "v": "统一走校验入口"}]
            }
          ]
        }
      ]
    }
  ]
}
```

### 2. 宽屏数据图（`kind: "chart"`，网页用 ECharts 渲染）

支持柱状图 `bar`（可设 `stack` 堆叠）、折线 `line`（可设 `dashed`/`smooth`）、面积 `area`、散点 `scatter`，可选顶部 `kpis` 指标格、水平参考线 `lines` 与第二 Y 轴（`y_axis: 1`）：

```json
{
  "kind": "chart",
  "caption": "24 小时并发峰值 vs 供给方案：稳健档余量 +292 槽",
  "y_unit": "槽",
  "x": ["00:00", "06:00", "12:00", "14:00", "18:00", "22:00"],
  "views": [
    {
      "label": "稳健推荐",
      "kpis": [
        {"label": "白天底盘", "value": "2,800", "unit": "槽", "tone": "blue"},
        {"label": "14 点峰余量", "value": "+292", "unit": "槽", "tone": "ok"}
      ],
      "series": [
        {"name": "常驻供给", "type": "bar", "stack": "cap", "tone": "blue", "data": [1600, 1600, 1600, 1600, 1600, 1600]},
        {"name": "Spot 供给", "type": "bar", "stack": "cap", "tone": "ok", "data": [1200, 1200, 1200, 1200, 1200, 1200]},
        {"name": "7 天峰值", "type": "line", "tone": "red", "data": [1120, 940, 2180, 2508, 2240, 1580]}
      ],
      "lines": [{"label": "底盘 2800", "value": 2800, "tone": "blue", "dashed": true}]
    }
  ]
}
```

### 3. 可排序筛选排查对比表（`kind: "table"`）

网页自动提供搜索过滤、按列排序、阈值高亮、多段构成条与点行展开根因；列类型支持 `text`、`number`（可配 `unit`/`warn_above`/`red_above`）、`badge`、`bar`（可配 `hide_mobile: true` 保证手机端主列清晰）：

```json
{
  "kind": "table",
  "caption": "读写耗时拆解：冷会话翻页排队达 6.2 秒",
  "default_sort": {"col": "p90", "dir": "desc"},
  "filter_col": "kind",
  "columns": [
    {"key": "op", "label": "操作"},
    {"key": "kind", "label": "类别", "type": "badge"},
    {"key": "p50", "label": "P50", "type": "number", "unit": "ms"},
    {"key": "p90", "label": "P90", "type": "number", "unit": "ms", "warn_above": 2000, "red_above": 5000},
    {"key": "parts", "label": "耗时构成", "type": "bar", "hide_mobile": true}
  ],
  "bar_legend": [
    {"label": "同步往返", "tone": "blue"},
    {"label": "排队等待", "tone": "red"},
    {"label": "处理执行", "tone": "warn"}
  ],
  "rows": [
    {
      "id": "cold",
      "cells": {
        "op": "冷会话翻页 (n=42)",
        "kind": "读",
        "p50": 1820,
        "p90": 7450,
        "parts": [
          {"label": "同步往返", "value": 420, "tone": "blue"},
          {"label": "排队等待", "value": 6210, "tone": "red"},
          {"label": "处理执行", "value": 820, "tone": "warn"}
        ]
      },
      "tone": "red",
      "detail": "全量同步期间持锁超过 5 秒，阻塞冷读请求。",
      "meta": [{"k": "主瓶颈", "v": "排队等待 6,210 ms"}, {"k": "改法", "v": "拆离冷读路径"}]
    }
  ]
}
```

---

## 方式二（长尾机制与仿真）：HTML 片段

只有遇到上述三类原生视图表达不了的特殊机制或交互仿真（例如位掩码、槽位状态矩阵、自定义动画回放）时，再写 HTML 片段（只写 `<div class="fig">…</div>` 和 `<script>`，不写 `<html>`、`<head>`、`<body>`）：

```html
<div class="fig">
  <div class="cap">按内置字节频率表，挑出最罕见的两个字节</div>
  <div class="cells" id="w"></div>
  <div class="lane"><span class="name">起点 +3 是 U</span><div class="bits" id="u"></div></div>
  <div class="result">只对剩下的 1 个起点做完整比较</div>
</div>
<script>
  document.getElementById('w').innerHTML = [...'getUserId'].map((c, k) =>
    `<div class="cell${k === 3 || k === 7 ? ' hl' : ''}"><b class="mono">${c}</b><span class="sub">${k}</span></div>`).join('');
  document.getElementById('u').innerHTML = Array.from({length: 32}, (_, p) => `<i class="${[4, 15, 25].includes(p) ? 'on' : ''}"></i>`).join('');
</script>
```

- **响应式与主题**：不要把容器写死在 `320px` 或固定大宽度，只用内置变量（`--fg`、`--muted`、`--surface`、`--cell`、`--line`、`--hl`/`--hl-soft`、`--ok`/`--ok-soft`、`--blue`/`--blue-soft`、`--red`/`--red-soft`）与类（`.fig`、`.cap`、`.note`、`.row`、`.grid-2`、`.grid-3`、`.flow`、`.cells`/`.cell`、`.lane`/`.bits`、`.seg`、`.stats`/`.stat`、`.meter`、`.box`、`.arrow`、`.result`、`.mono`、`.tabular`）。
- **节点互动**：给关键 `.box` 加 `data-node="节点名"` 和 `data-detail="简短说明"`，网页读者点击后即可由宿主按钮摘录或追问。
- 页面断网且禁读本机文件，外部库与外链均不可用；文字不小于 11px。

---

## 出图与放进回答

```bash
# 结构化 JSON（推荐，caption 已写在 JSON 里，可用 --default 指定默认档位）
covey figure render spec.json
covey figure render spec.json --default 稳健推荐

# HTML 片段（长尾机制/仿真）
covey figure render sim.html --caption "一句话说明这张图在说什么" --vary b=1,32,128 --default 128
```

- 每档生成一张 320px 静态 PNG 供飞书卡片与分享长图使用，同时写入校验标记供网页端按原生组件或隔离沙箱渲染。
- 出完一定先看一眼生成的 PNG（用读图片的工具打开），确认无重叠、截断或空白，再把命令打印的 ```` ```figure ```` 块原样放到正文顶层或折叠块里（不要放进提示框、列表或别的代码块）。
