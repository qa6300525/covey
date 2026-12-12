# components/ui：网页工作台的基础组件

新写的界面只用这里的件，不再手写弹层、菜单、下拉、对话框、抽屉、按钮和开关。组件都基于官方无头组件库 Base UI
（`@base-ui/react`，MIT），样子按 coss ui 和 beautifului 的配方（都是 MIT）自己写，颜色、圆角、阴影、动效全读
`cv/tokens.css` 的方案 A v2 令牌（`--ui-*`），深浅色跟着 `.cv` / `.cv.light` 自动换。

## 有哪些

| 文件 | 组件 | 用在哪 |
| --- | --- | --- |
| `button.tsx` | `Button`、`IconButton` | 变体 `brand`（一屏最多一个主钮）、`solid`、`secondary`、`ghost`、`quiet`（工具栏、行尾）、`danger`；尺寸 `sm`/`md`/`lg`。图标钮必须给 `label` |
| `popover.tsx` | `Popover`、`PopoverTrigger`、`PopoverContent`、`PopoverClose` | 点一下浮出的一块（筛选、说明） |
| `menu.tsx` | `Menu`、`MenuTrigger`、`MenuContent`、`MenuItem`、`MenuCheckboxItem`、`MenuRadioGroup`、`MenuRadioItem`、`MenuLabel`、`MenuSeparator` | “⋯”和收进去的次要操作；`tone="danger"` 标撤不回的操作 |
| `select.tsx` | `Select`、`SelectTrigger`、`SelectContent`、`SelectItem` | 替代原生 `<select>` |
| `dialog.tsx` | `Dialog`、`DialogContent`、`DialogFooter`、`DialogTrigger`、`DialogClose` | 要用户停下来确认的事；标题写具体动作和对象 |
| `drawer.tsx` | `Drawer`（`side="right"` 侧面板 / `"bottom"` 底部抽屉）、`DrawerContent`、`Sheet` | 电脑右侧辅助栏、手机底部抽屉，可跟手拖着关 |
| `tabs.tsx` | `Tabs`、`TabsList`、`Tab`、`TabsPanel`、`Segmented` | 页签（各有面板）与分段选择（同一份内容换看法） |
| `input.tsx` | `Input`（`variant="search"` 带放大镜）、`Switch` | 输入框、开关 |
| `badge.tsx` | `Badge`、`StatusBadge`、`TopicTag` | 淡底状态胶囊、22px 状态圆徽标、轻彩 T 号 |
| `tooltip.tsx` | `Tooltip`、`TooltipProvider` | 替代原生 `title` 的悬停提示 |
| `collapsible.tsx` | `Collapsible`、`CollapsibleTrigger`、`CollapsiblePanel` | 收起、展开一块内容 |
| `motion.tsx` | `GlideMenu`、`Fold`、`Stagger`、`useAutoFold`、`SlideSwap`、`Odometer`、`switchTheme` | 规格书第三节的五项动效 |
| `skeleton.tsx`、`sonner.tsx` | `Skeleton`、`Toaster` | 骨架屏、通知条（原有） |

## 几条规矩（组件已经替你做了，别绕开）

- **弹层挂在 `.cv` 里**：Popover、Menu、Select、Tooltip、Dialog、Drawer 的 Portal 都挂到工作台根 `.cv`（`portal.ts` 的
  `cvContainer`），弹层读得到令牌、跟着切深浅色。不要自己 `createPortal(…, document.body)`。
- **所在页失活就关**：保活池把一页藏起来（切走路由、换窗格）时，这一页开着的弹层用 Base UI 自己的 `close()` 关上、播完退场
  卸掉遮罩，调用方的 `onOpenChange(false)` 照常被调到，受控的借此复位（`portal.ts` 的 `usePaneClose`）。`open`、`defaultOpen`、
  `onOpenChange`、`actionsRef` 都原样传给 Base UI，受控、非受控照 Base UI 的用法写。
- **Esc、焦点、键盘**：Esc 关、点外面关、对话框和抽屉打开时焦点关在里面、关了回到触发钮、菜单和下拉用方向键选，都由
  Base UI 管，不要再加自己的 keydown 监听。
- **热区和焦点环**：手机（粗指针）上按钮、菜单项、下拉项、页签都补到 44px；图标钮看上去不变，手指能点的范围用
  `ui-hit` 撑到 44×44。键盘焦点环只给键盘（`:focus-visible`），统一是 2px 焦点蓝。
- **颜色只说状态**：计数、摘要、进度保持灰；状态只放在圆点、圆徽标、淡底胶囊上。`Badge` 的 `count` 是 0 时自动变灰。
- **className 只收字符串**，用 `cn`（`cn.ts`，认得 `bg-surface`、`shadow-card` 这些令牌类）合并，调用方传的工具类压得过组件自带的。
- **样式层**：组件样子写成 Tailwind 工具类（`utilities` 层，排在旧样式表和 `ui`/`desktop`/`phone` 之后，只低于
  `state`）；工具类写不顺的放 `ui.css` 的 `@layer ui`。不写裸色值，只用令牌类（`bg-surface`、`text-ink-2`、`border-line`、
  `bg-ok-tint`、`shadow-card`、`rounded-ctl`…，映射在 `tailwind-theme.css`）。

## 五项动效

1. **滑移悬停底块** `GlideMenu`：行上标 `data-glide-row`，一块柔灰底随悬停和键盘焦点在行间滑（220ms）。用在侧栏导航、提问卡选项。
2. **平滑折叠** `Fold`（`rail` 画左侧竖线）+ `Stagger`（步骤逐条错开 100ms 上浮）+ `useAutoFold(running)`：在跑时展开，
   跑完约 2.6 秒自动收成一行，用户手动点过就只听用户的。
3. **翻题竖滑与里程表数字** `SlideSwap index={i}`、`Odometer value={`${i + 1}/${n}`}`：题干竖着滑、卡片高度平滑过渡，页码一位一位滚。
4. **状态圆徽标轻弹出** `StatusBadge status=…`：状态一变弹出一次（0.95→1，300ms，不回弹）；`onRetry` 给了，出错徽标就是重试钮，按下转圈。
5. **切深浅色一帧重绘** `switchTheme(() => setLight(v))`：换主题那一下所有过渡停一帧。

规矩：一个区域同时最多一个动效；报告状态的动效不回弹、行高不跳；不做滚动淡入、循环演示和斜条纹。系统开了“减弱动效”时
全部直接到位（`ui.css` 的降级，`logic.ts` 的 `prefersReducedMotion`）。

## 改颜色、刻度

不改 `cv/tokens.css`（它是生成的）。改 `covey/core/tokens.py`，再：

```bash
python3 -B scripts/export_look.py --out web/client/src/cv/look.json   # 在 covey 仓库根目录
node web/scripts/gen-look.mjs                                          # 生成 tokens.css、look.gen.*
```

新加的 `--ui-*` 颜色要在 `tailwind-theme.css` 的 `@theme inline` 里接一个类名，并登记进 `cn.ts`。
`tests/test_look.py` 的 `TokensTest` 核对每对字色和底色的对比度不低于 4.5:1。
