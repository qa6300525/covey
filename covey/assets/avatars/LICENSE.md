# 头像的来源

私聊卡片的头像行用这里的图片（`covey/core/avatars.py` 管分配，`covey/feishu/avatars.py` 管上传）。运行时不访问外网。话题没有图片头像：它的 T 号就是头像（`covey/cards/ui.py` 的 `topic_badge`）。

| 文件 | 用在 | 来源和许可 |
| --- | --- | --- |
| `butler.png` | 管家 | 自绘原创，随本仓库的许可：靛色渐变圆底上一只系领结的白色鹌鹑（480 px 透明圆底）。由同目录的 `butler.svg` 渲成，两个都由 `scripts/brand_icons.py` 画（换图改那个脚本再跑 `--png`；换了内容飞书那边会重新上传） |
| `bot-*.png` | 专项负责人（8 个） | 自绘原创，随本仓库的许可：高饱和现代几何 AI 同事图标（480 px 透明圆底） |
| `G-*.png` | 专项负责人（4 个） | 基于 DiceBear「Moods」高饱和保留款高清矢量重绘（480 px 透明圆底），CC0 |
| `sea-*.png` | 专项负责人（3 个） | 自绘原创高饱和海洋系列高清矢量重绘（480 px 透明圆底），随本仓库的许可 |
| `meme-*.png` | 专项负责人（64 个） | 基于网络流行热梗文化与常见表情包意象绘制的风格化矢量二创 / 致敬表情包（480 px 透明圆底，全部由矢量代码绘制、不含第三方摄影原图），随本仓库的许可 |

网页复用同一套图片（`web/scripts/sync-avatars.mjs` 把这个目录拷进 `web/client/src/cv/avatars/`，那份不入库）；专项使用同步条目里的 `avatar` 名称，不在浏览器重新分配。

网页的品牌标志（奶油底两只叠着的鹌鹑，最早是 Gemini 生成的 logo、当过管家头像）现在也由 `scripts/brand_icons.py` 用 SVG 重画：`web/client/src/cv/brand/covey.svg`，浏览器标签页和手机主屏幕的图标（`web/client/public/` 的 `favicon.*`、`apple-touch-icon.png`、`icon-*.png`）同一组，自绘原创，随本仓库的许可。
