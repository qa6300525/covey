# 交互界面（ui 块）：怎么写、怎么放进回答

## 什么时候用

- 用：要对比几组数、调一个参数看结果怎么变（batch size 和算术强度、预算和工期）、几组数据放一张图里看。用户点选项、拖滑块，界面上的数字和图当场重算，不用再问你。
- 不用：一句话、一张普通表格就能说清的；单个数字；纯代码。要画示意图（格子、流程、框图）用 `covey figure`。
- 一条回答最多一个。结论照样写在正文，界面只帮着看和调；正文不说“我放了一个界面”。

## 写法

一个 JSON 对象：`title`（必填，80 字内）、`summary`（一句话，可选）、`constants`（常量，可选）、`root`（组件树）。

```json
{"title": "Decode batch size 和算术强度",
 "summary": "128 还是访存受限，512 越过拐点变成算力受限",
 "constants": {"N": 4096, "ridge": 295},
 "root": {"type": "stack", "children": [
   {"type": "segmented", "id": "b", "label": "Batch size", "options": [1, 32, 128, 512], "default": 128},
   {"type": "grid", "columns": 2, "children": [
     {"type": "metric", "label": "浮点运算量", "expr": "fixed(2 * b * N * N / 1e9, 3)", "suffix": " GFLOP"},
     {"type": "metric", "label": "瓶颈", "expr": "b < ridge ? '访存受限' : '算力受限'", "tone_expr": "b < ridge ? 'info' : 'warning'"}]},
   {"type": "chart", "kind": "bar", "labels": ["1", "32", "128", "512"], "series": [{"name": "算术强度", "values": [1, 32, 128, 512]}]}]}}
```

组件：

- 布局：`stack`（从上往下）、`grid`（`columns` 1–4，手机上最多两列）、`card`（可带 `title`）；都用 `children`。
- 内容：`heading`、`text`、`markdown`（`text` 字段）；`metric`（`label`、`expr` 或 `value`、`prefix`、`suffix`、`tone`/`tone_expr`：info、success、warning、neutral）；`key_value`（`items`：`[{label, expr 或 value}]`）；`table`（`columns`、`rows`，格子里可写 `{{ 表达式 }}`）；`progress`（`label`、`expr` 或 `value`、`max`）；`callout`（`text`）；`chart`（`kind` 是 bar、line、pie，`labels`，`series`：`[{name, values}]`，values 是数字或表达式字符串，最多 6 组、每组 100 个点，饼图 12 片）；`button`（只有 `action: "open"` 和 https 的 `url`）。
- 输入（都要英文 `id`，表达式里用 id 读它的值）：`segmented`、`select`（`options`：数字、文字或 `{label, value}`，`default`）、`slider`（`min`、`max`、`step`、`default`；飞书上按 step 变成最多 20 档）、`switch`（`default` true/false）。
- 任何组件都能加 `visible_if`（表达式为真才显示）；`label`、`text`、`title`、`prefix`、`suffix` 里可写 `{{ 表达式 }}`。

表达式：数字（可写 1e9）、'文字'、true/false、输入的 id 和 constants 的名字；`?:`、`|| &&`、`== != < <= > >=`、`+ - * / %`、一元 `- !`、括号；函数 round、floor、ceil、abs、min、max、clamp、fixed(x, 位数)、pow、sqrt、log、log2、log10。算不出来（除以 0、名字不存在）显示“—”。

上限：整段 24 KB、组件 120 个、嵌套 8 层、输入 20 个。数字要用公式算出来，或者是实测的，前提写进 `summary` 或一条 `text`。

## 检查和放进回答

把 JSON 写进一个文件，先检查：

```bash
covey ui check <界面.json>
```

报错就按提示改；过了会打印一段 ```` ```ui ```` 块，并列出按默认值算出来的指标，核对一下数对不对，再把这段块原样放进回答里要它出现的位置。飞书卡片上点选项会当场重算，网页工作台上也一样。
