# 用量战报 v2：数据接口与模板注册约定

这个目录是飞书 `/report` 出图和网页战报共用的一份：后端算好一期数据（下称“一期数据”，`view`），模板把它画成一张 600 × 820 的 SVG。Bridge 出图时把 `registry.js`、`motifs/*.js` 和一期数据放进同一页，用无头 Chromium 按 2 倍截成 1200 × 1640 的 PNG；网页用同样的脚本和数据，所以两边画出来是同一张。

| 文件 | 内容 |
| --- | --- |
| `motifs.json` | 32 套视觉母题的元数据：4 个系列各 8 套，每套的中文名、一句话说明、日报和周报的抽签权重、配色变体数 |
| `copy_bank.json` | 128 条精写文案（64 条图上短句、64 条发群配文）、14 天不重复、辅助模型短评的提示词和检查规则 |
| `registry.js` | 模板注册表 `CoveyReport` 和模板共用的小工具 `kit` |
| `motifs/mNN.js` | 每套母题一个文件；现在只有 `m01.js`（极简占位版），其余 31 套还没落地时都由 m01 代画 |

后端代码：数在 `covey/app/panels/report_data.py` 的 `figures`，一期数据由 `covey/app/panels/report_view.py` 的 `build` 合成，抽签在 `covey/core/report_motifs.py`，文案在 `covey/core/report_copy.py`，出图和 `/report` 在 `covey/app/panels/usage_report.py`。

## 一期数据从哪来

Bridge 每 15 分钟重算一次，写进 `<状态目录>/usage-report/latest.json`，网页工作台的 `usage_report` 设置条目原样推它（`GET /api/usage/report` 读）：

```text
{
  "v": 2,
  "generated_at": 1765590000,
  "views": {"daily": 一期数据, "daily_live": 一期数据, "weekly_7d": 一期数据},
  "periods": {...}            // v1 六期，只给还没换到 v2 的战报工坊；网页换完后后端删掉
}
```

- `daily`：日报的收版，即最近一个完整的、工时至少 1 小时的一天（往回最多看 7 天，周一早上看到的是上周五，不是没活的周日）。
- `daily_live`：今天到现在的实时日报；今天还不到 1 小时时就是收版，`fallback` 写着原因。
- `weekly_7d`：到现在为止的近 7 天；刚用不满 7 天的从第一天有记录的那天算起，抬头就写“近 3 天周报”。

## 一期数据的字段

```text
{
  "v": 2,
  "period": "daily" | "weekly_7d",
  "mode": "complete" | "live",        // live：最后一天还没过完
  "fallback": "",                     // 想看今天实时却退回收版时的一句说明
  "date_key": "2026-12-12",           // 抽签和缓存用的日期：日报是那一天，周报是最后一天
  "since": "2026-12-06", "until": "2026-12-12",
  "partial": false, "cutoff": "24:00",  // 没过完时 cutoff 是 HH:MM
  "label": "日报 · 2026.12.12",        // 抬头，周报如“近 7 天周报 · 12.06–12.12*”
  "footnote": "",                     // 没过完时如“* 12.12 截至 14:30”
  "generated_at": 1765590000,
  "owner": {"name": "张三", "seed": "3dc2bb2aaf76", "hidden": false,
            "seal": {"shape": "round" | "square" | "grid", "grid": ["01110", ...]}},
  "metrics": {...},                   // 见下
  "hidden": ["night_hours", ...],     // 降级藏起来、图上不提的几项
  "no_interrupt": true,               // 这一期有活、一张问题卡都没有：可以写“全程没打扰”
  "series": {"hourly": [24 个数], "days": [...], "matrix": [[24 个数], ...]},
  "draw": {"seed": 123456789, "nonce": 0, "motif": "m07", "name": "杂志封面特刊",
           "series": "print", "series_name": "经典平面与印刷海报", "variant": 1},
  "copy": {"poster": {"id": "p12", "title": "…", "sub": "…"} | null,
           "caption": {"id": "s34", "voice": "睡后收菜", "text": "…"} | null,
           "quip": {"text": "…", "at": 1765590000} | null}
}
```

`metrics` 只有大白话的数，没有钟上时长、并行倍率、Token 这类说法：

| 键 | 意思 |
| --- | --- |
| `hours`、`workdays` | AI 累计干活小时（几个同时跑的各算各的），折合工作日（8 小时一天），都留一位小数 |
| `peak`、`peak_at` | 最多同时开动几个；第一次到这个数的时刻，日报 `14:32`，周报 `周三 14:32` |
| `night_hours`、`night_days` | 0–7 点睡后加班的小时数；周报里有睡后加班的天数 |
| `created`、`done`、`stopped`、`settled`、`pass_rate` | 新开轮次、做完、停住了、做完加停住；一次跑通率 = 做完 ÷（做完 + 停住了），用户主动停的不算，没有可算的是 null |
| `questions`、`ask_every` | 问题卡张数；每几轮问 1 次（没问过是 null，看 `no_interrupt`） |
| `tools`、`top_tool` | 各工具（Claude Code、Codex、Antigravity、其他引擎）按工时的占比，多的在前；主力工具是工时最多的那家，最多的是“其他引擎”时不提 |
| `streak` | 到这一期最后一天为止连跑了几天 |
| `days`、`active_days` | 这一期几天、其中有活的几天 |
| `best_day` | `{date, weekday, hours}` 工时最多的一天 |
| `weekend_hours`、`hot_hour` | 周末的工时；最忙的钟点（0–23） |

`hidden` 里可能出现：`night_hours`（凌晨不到 2 小时）、`peak`（峰值不到 2）、`ask_every`（没有问题卡）、`pass_rate`（没有可算的）、`streak`（连跑不到 2 天）、`top_tool`（工时最多的是说不出名字的“其他引擎”）。模板遇到它们就不画那一行，不要写 0 凑数。

`series.days` 每天 `{date, weekday, hours, done, night, peak, weekend}`；`series.matrix` 是逐日逐钟点的工时（日报 1 行，周报最多 7 行），`hourly` 是各天同一钟点相加。

## 抽签和“换一张”

- 种子：`seed = FNV-1a32(owner_seed|period|date_key|nonce)`（UTF-8 字节），由它起一个 mulberry32 序列，依次取母题、配色变体、图上短句和发群配文。`kit.seed`、`kit.stream` 和后端逐位一样。
- 母题按 `motifs.json` 里这一期的权重加权，排开最近 10 次抽过的母题和眼前这张（换一张时）或上一次的系列；文案排开最近 14 天用过的，都用过了挑最久没用的，换一张、换一句时还有别的能挑就不挑回眼前这条。保底句（只有一条不到 1 小时工时门槛的那几条）只在没有别的句子能用时才出现。
- 文案只说这一期的数撑得住的话：做完 0 轮时不出带轮次数的句子；周报刚用不满 7 天时不出写“七”“一周”的句子，写“近 N 天”的按实际天数填。
- 记录在 `<状态目录>/usage-report/picks.json` 的 `draws`：同一期同一天沿用；换一张、换一句各追加一条、`nonce` 加一。后端是准的，网页不用自己再抽一遍。
- 后端已有的入口：飞书 `/report 换一张`、管家工具 `usage_report_send` 的 `reroll`，Python 里 `report_view.build(..., reroll="card" | "caption")`。
- `draw.motif`、`draw.name` 是抽中的那套；它还没有模板时图上画的是 m01。界面上要说母题名，用 `CoveyReport.resolve(view)` 出来的那套（后端跟管家说的也是实际画的那套，`report_motifs.painted`）。

## 辅助模型短评

`copy.quip` 是辅助模型现写的一句发群配文。只把脱敏的几样数交出去（`copy_bank.json` 的 `input_fields_only`），回来的一句要过字数、emoji、禁用词（含感叹号）和“数字都出自给的数”几道检查，不过就不用。后台每天给日报收版预热一条；数变了的旧短评不再放进数据。配文框建议有 `quip` 时显示它，没有时显示 `caption`。Python 入口：`report_view.quip(state_dir, view, topics, manual=True)`。

## 模板怎么写

```js
(function (root) {
  'use strict';
  const PALETTES = [{name: '…', paper: '#…', ink: '#…', muted: '#…'}, ...];  // 个数 = motifs.json 的 variants
  function render(view, opts) {
    const k = opts.kit, c = opts.palette;   // opts: {width: 600, height: 820, kit, palette, variant}
    return `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="820" viewBox="0 0 600 820" data-motif="m07">…</svg>`;
  }
  root.CoveyReport.register('m07', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
```

- 文件名 `motifs/mNN.js`，和 `register` 的 id 一样；放进这个目录就同时对飞书和网页生效，不用改 Python。
- 入口 `CoveyReport.renderMotif(view, opts)` 返回 SVG 字符串；`CoveyReport.resolve(view)` 告诉你实际用了哪套（没注册的按 m01）。
- 配色：每组至少有 `paper`（底色）、`ink`（主字），`ink`、`muted` 对 `paper` 和 `band_ink` 对 `band` 都要过 WCAG 4.5:1，单测会逐套核对。
- 文字一律经 `kit.text`（会转义、按估宽缩字号）或 `kit.esc`；署名可能是空的（隐藏姓名），私章用 `kit.seal(view.owner, x, y, size, color)`。
- 辅证几行用 `kit.facts(view)`：按周期排好序、降级的已经去掉，每行 `{key, label, value}`，各套写法一致。
- 不联网、不读文件、不用 `Math.random`（要“随机”的装饰从 `kit.stream(kit.seed(view.owner.seed, view.period, view.date_key, view.draw.motif))` 取：`draw.seed` 换一句时也会变，用它画装饰会让只换配文的图也变样），不用渐变、发光、斜体中文、emoji 和标题上方的全大写英文标签；中文和数字、英文之间留空格。

## 前端接手时要做的

1. 把这个目录同步进网页（v1 是 `web/scripts/sync-usage-report.mjs` 把 `poster.js` 等拷到 `web/client/src/cv/usage-report/`，v2 照样加一份，单测按字节核对）。
2. 网页战报页读 `views`，周期胶囊切 `daily` / `weekly_7d`，日报旁的“昨日收版 / 今日实时”切 `daily` / `daily_live`；“隐藏姓名”在前端把 `owner.name` 当空字符串再画。
3. “换一张”“换一句”“换一句鲜活点评”要从网页调后端，需要新增一种网页操作（数据约定加一版，`web/shared/api.interface.ts` 的 `OUTBOX_KINDS`、`covey/core/web_sync.py` 的同一张表、`covey/app/web/web_ops.py` 里接 `report_view.build(..., reroll=…)` 和 `report_view.quip(...)`）。这一步动网页数据约定，留给前端话题和它一起做。
4. 网页换到 v2 以后，删掉 `latest.json` 的 `periods`、`report_data.snapshot`、`core/report_style.py` 和 v1 的 `palettes.json`、`copy.json`、`poster.js`（代码里标了 `compat: web UsageReportStudio`）。
