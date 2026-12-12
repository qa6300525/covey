"""The web workbench's design tokens: every colour, scale and motion value of its stylesheets, in one table (docs/ui.md 样式分层与设计令牌).

web/client/src/cv/tokens.css is generated from here and never edited by hand: ``sheet()`` goes out with ``look.export()``
(scripts/export_look.py writes it to web/client/src/cv/look.json) and web/scripts/gen-look.mjs prints it as tokens.css.
core/look.py reads the web page's state colours, its brand and the topics' colours here, so the cards, the web page and
its two themes say one thing.

The parts, in the order tokens.css has them:

- ``SCALES`` and ``UI_SCALES`` (``:root``): spacing, radii, layers, touch sizes, type and motion, the same in both themes.
- ``SHADCN_DARK`` / ``SHADCN_LIGHT``: the base colours html, body and the platform's components read, under shadcn's names
  (the Tailwind classes ``bg-primary``, ``bg-accent``… read them through web/client/src/tailwind-theme.css).
- ``LEGACY_DARK`` / ``LEGACY_DARK_ONLY`` / ``LEGACY_LIGHT``: the colours the workbench's pages of today read (暖石纸感). They
  go, group by group, as the pages move onto the components of web/client/src/components/ui.
- ``UI``: the colours of 方案 A v2, the ones those components read, each a (light, dark) pair; the topics' soft tints
  (``topic_tints``) are worked out from ``TOPIC_COLORS`` and added to them.
- ``KEYBOARD`` (``@layer state``): what the open soft keyboard changes.
"""
from __future__ import annotations

# A topic's own colour (docs/ui.md 4 话题头像): the ground of the badge that carries its T number where a picture was,
# white words on it. Twelve deep tones round the colour wheel, each at least 4.9:1 against white (WCAG AA) in light
# and dark mode alike, so the number reads at any length, one digit or five. A colour says which topic, never its state:
# the states are tags, a light ground under coloured words. core/look.py ``topic_color``: the colour of a T number.
TOPIC_COLORS = ("#BE185D", "#C2410C", "#A16207", "#4D7C0F", "#15803D", "#0F766E",
                "#0369A1", "#1D4ED8", "#4F46E5", "#6D28D9", "#A21CAF", "#475569")
# Consecutive numbers TOPIC_STEP apart on the wheel (coprime with its 12): neighbours never share a colour, and twelve in
# a row never repeat one.
TOPIC_STEP = 5

# The lowest contrast any words of ``UI`` have against the ground they sit on (WCAG AA for body text); ``topic_tints`` aims
# a little above it so rounding never lands under.
AA = 4.5
TINT_AIM = 4.6

# Scales on :root, the same in both themes: the 4px grid, radii, layers, touch sizes, the type scale and its weights, the
# safe area (the one place env(safe-area-inset-*) is read), fonts and the shared ease.
SCALES = (
    ("4px 栅格间距刻度", {
        "--sp-1": "4px",
        "--sp-2": "8px",
        "--sp-3": "12px",
        "--sp-4": "16px",
        "--sp-5": "20px",
        "--sp-6": "24px",
        "--sp-8": "32px",
    }),
    ("圆角刻度（--r-xs 保留为 --r-sm 别名兼容旧引用；--r-sheet 为桌面大通纸，--r-composer 为桌面悬浮输入卡）", {
        "--r-xs": "6px",
        "--r-sm": "6px",
        "--r-md": "8px",
        "--r-lg": "12px",
        "--r-sheet": "12px",
        "--r-composer": "20px",
        "--r-pill": "999px",
    }),
    ("全站统一层级刻度：内容 < 吸顶 < 浮钮 < 遮罩 < 底部抽屉 < 模态弹层 < 看图/大表 < 命令面板 < 图片标注 < 通知条", {
        "--z-content": "0",
        "--z-sticky": "10",
        "--z-float": "25",
        "--z-mask": "49",
        "--z-sheet": "50",
        "--z-modal": "60",
        "--z-viewer": "70",
        "--z-command": "75",
        "--z-annotator": "80",
        "--z-toast": "90",
    }),
    ("触控热区下限：手机可点击目标至少 44px，相邻热区间距至少 8px", {
        "--hit": "44px",
        "--hit-gap": "8px",
        "--tabbar-h": "58px",
    }),
    ("5 档字号刻度（12 / 14 / 16 / 20 / 28，另 11px 仅用于极小数字角标）；手机输入框恒 16px 防 iOS 自动缩放", {
        "--fs-badge": "11px",
        "--fs-xs": "12px",
        "--fs-sm": "14px",
        "--fs-md": "16px",
        "--fs-lg": "20px",
        "--fs-xl": "28px",
    }),
    ("语义字阶（全部收束到上述 5 档刻度）", {
        "--fs-note": "var(--fs-xs)",
        "--lh-note": "18px",
        "--fs-sub": "var(--fs-xs)",
        "--lh-sub": "18px",
        "--fs-ui": "var(--fs-sm)",
        "--lh-ui": "20px",
        "--fs-body": "var(--fs-md)",
        "--lh-body": "24px",
        "--fs-title": "var(--fs-lg)",
        "--lh-title": "28px",
        "--fs-num": "var(--fs-lg)",
        "--lh-num": "28px",
        "--fs-input": "var(--fs-md)",
    }),
    ("中文字重只用 400 / 500 / 600", {
        "--fw-normal": "400",
        "--fw-medium": "500",
        "--fw-semibold": "600",
    }),
    ("安全区：全站仅在此读取 env(safe-area-inset-*)，其余样式统一引用变量", {
        "--sa-t": "env(safe-area-inset-top, 0px)",
        "--sa-b": "env(safe-area-inset-bottom, 0px)",
        "--sa-l": "env(safe-area-inset-left, 0px)",
        "--sa-r": "env(safe-area-inset-right, 0px)",
    }),
    ("公共遮罩色与字体族", {
        "--overlay-scrim": "rgba(15, 18, 24, 0.48)",
        "--font": "\"Covey Quote\", -apple-system, BlinkMacSystemFont, \"Segoe UI Variable Text\", \"Segoe UI\", \"Inter\", \"PingFang SC\", \"Hiragino Sans GB\", \"Microsoft YaHei UI\", \"Microsoft YaHei\", \"Noto Sans SC\", \"Noto Sans CJK SC\", \"Source Han Sans SC\", sans-serif, \"Apple Color Emoji\", \"Segoe UI Emoji\"",
        "--mono": "ui-monospace, \"SF Mono\", SFMono-Regular, \"JetBrains Mono\", \"Cascadia Mono\", Menlo, Consolas, \"PingFang SC\", \"Microsoft YaHei UI\", \"Noto Sans SC\", \"Noto Sans CJK SC\", \"DejaVu Sans Mono\", monospace",
        "--ease": "cubic-bezier(0.22, 1, 0.36, 1)",
    }),
)

# What 方案 A v2's components measure with, beside the scales above: their radii, the heights of their controls on a
# computer (a phone takes --hit, 44px), body text's line height, the layers their pop-ups float on, and motion. Two
# durations carry most of it (150ms for colour, 250ms for size, as kaze and Impeccable have it); the named ones are the five
# motions of the spec (滑移悬停底块 220ms, 折叠 360ms, 翻题竖滑 360ms, 徽标轻弹 300ms, 逐条错开 100ms). Motion that reports a
# state (a switch, a panel's height, a badge) never overshoots: one ease-out curve, no spring.
UI_SCALES = (
    ("方案 A v2 组件刻度：圆角（芯片、控件、卡片、胶囊）、电脑上控件的三档高度（手机一律 --hit）、正文行高", {
        "--ui-r-chip": "6px",
        "--ui-r-ctl": "10px",
        "--ui-r-card": "14px",
        "--ui-r-capsule": "18px",
        "--ui-r-pill": "999px",
        "--ui-ctl-sm": "28px",
        "--ui-ctl-md": "32px",
        "--ui-ctl-lg": "36px",
        "--wm-clear": "118px",
        "--wm-clear-y": "48px",
        "--ui-lh-body": "1.64",
    }),
    ("组件弹层的层级：浮层（弹出框、菜单、下拉）在模态之上、命令面板之下，提示在最上面、通知条之下", {
        "--z-popover": "65",
        "--z-tooltip": "85",
    }),
    ("动效：颜色 150ms、尺寸 250ms 两档为主，五项动效各有名字；一条不回弹的减速曲线，翻题用更柔的一条", {
        "--ui-ease": "cubic-bezier(0.23, 1, 0.32, 1)",
        "--ui-ease-slide": "cubic-bezier(0.22, 1, 0.36, 1)",
        "--ui-dur-color": "150ms",
        "--ui-dur-size": "250ms",
        "--ui-dur-glide": "220ms",
        "--ui-dur-pop": "300ms",
        "--ui-dur-fold": "360ms",
        "--ui-dur-slide": "360ms",
        "--ui-stagger": "100ms",
    }),
)

# The base colours under shadcn's names on :root (dark): html and body, the platform toolkit's components and the few
# Tailwind classes of shadcn's (bg-primary, bg-accent…) read them. --accent stays a neutral grey (the skeleton reads it).
SHADCN_DARK = (
    ("", {
        "--opaque-button-border-intensity": "-8",
    }),
    ("方案 A v2 深色根底色（同步给 html / body 与 shadcn / antd 基础组件）", {
        "--background": "#17181A",
        "--foreground": "#F3F4F6",
        "--card": "#232428",
        "--card-foreground": "#F3F4F6",
        "--popover": "#232428",
        "--popover-foreground": "#F3F4F6",
        "--primary": "#146EE6",
        "--primary-foreground": "#FFFFFF",
        "--secondary": "#1E1F23",
        "--secondary-foreground": "#F3F4F6",
        "--muted": "#1E1F23",
        "--muted-foreground": "#9CA1AC",
        "--accent": "#292B30",
        "--accent-foreground": "#F3F4F6",
        "--info": "#6CAEFF",
        "--info-foreground": "#17181A",
        "--destructive": "#CC292E",
        "--destructive-foreground": "#FFFFFF",
        "--success": "#2EB86B",
        "--success-foreground": "#17181A",
        "--warning": "#F09C2E",
        "--warning-foreground": "#17181A",
        "--border": "#2E3035",
        "--input": "#3C3F46",
        "--ring": "#6CAEFF",
        "--chart-1": "#6CAEFF",
        "--chart-2": "#2EB86B",
        "--chart-3": "#F09C2E",
        "--chart-4": "#EA595E",
        "--chart-5": "#9CA1AC",
        "--sidebar": "#17181A",
        "--sidebar-foreground": "#F3F4F6",
        "--sidebar-primary": "#146EE6",
        "--sidebar-primary-foreground": "#FFFFFF",
        "--sidebar-accent": "rgba(20, 110, 230, 0.18)",
        "--sidebar-accent-foreground": "#6CAEFF",
        "--sidebar-border": "#2E3035",
        "--sidebar-ring": "#6CAEFF",
        "--button-outline": "rgba(255, 255, 255, 0.10)",
        "--badge-outline": "rgba(255, 255, 255, 0.08)",
        "--elevate-1": "rgba(255, 255, 255, 0.04)",
        "--elevate-2": "rgba(255, 255, 255, 0.08)",
    }),
    ("", {
        "--primary-border": "hsl(from hsl(221 83% 53%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--secondary-border": "hsl(from hsl(40 12% 16%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--destructive-border": "hsl(from hsl(2 84% 62%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--accent-border": "hsl(from hsl(40 12% 18%) h s calc(l + var(--opaque-button-border-intensity)))",
        "--muted-border": "hsl(from hsl(40 12% 16%) h s calc(l + var(--opaque-button-border-intensity)))",
    }),
)

# The same in light, on html[data-theme="light"] and .cv.light.
SHADCN_LIGHT = (
    ("", {
        "--background": "#FAFAFB",
        "--foreground": "#1F2124",
        "--card": "#FFFFFF",
        "--card-foreground": "#1F2124",
        "--popover": "#FFFFFF",
        "--popover-foreground": "#1F2124",
        "--primary": "#0C6EF2",
        "--primary-foreground": "#FFFFFF",
        "--secondary": "#F3F4F6",
        "--secondary-foreground": "#1F2124",
        "--muted": "#F3F4F6",
        "--muted-foreground": "#646973",
        "--accent": "#EAECEF",
        "--accent-foreground": "#1F2124",
        "--info": "#0A5ED2",
        "--info-foreground": "#FFFFFF",
        "--destructive": "#C62828",
        "--destructive-foreground": "#FFFFFF",
        "--success": "#117A42",
        "--success-foreground": "#FFFFFF",
        "--warning": "#9A4D06",
        "--warning-foreground": "#FFFFFF",
        "--border": "#ECEEEF",
        "--input": "#DFE2E7",
        "--ring": "#0C6EF2",
        "--chart-1": "#0C6EF2",
        "--chart-2": "#17A35B",
        "--chart-3": "#E38612",
        "--chart-4": "#DF4247",
        "--chart-5": "#646973",
        "--sidebar": "#FAFAFB",
        "--sidebar-foreground": "#1F2124",
        "--sidebar-primary": "#0C6EF2",
        "--sidebar-primary-foreground": "#FFFFFF",
        "--sidebar-accent": "#EDF4FF",
        "--sidebar-accent-foreground": "#0A5ED2",
        "--sidebar-border": "#ECEEEF",
        "--sidebar-ring": "#0C6EF2",
        "--button-outline": "#DFE2E7",
        "--badge-outline": "#ECEEEF",
        "--elevate-1": "rgba(17, 19, 24, 0.03)",
        "--elevate-2": "rgba(17, 19, 24, 0.06)",
    }),
)

# The workbench's compatibility tokens on .cv (dark, the default), aligned to 方案 A v2 neutral graphite.
LEGACY_DARK = (
    ("表面：丝绒石墨托盘、无框侧栏、抬升浮卡与凹槽", {
        "--bg": "#1B1C1F",
        "--bg-canvas": "#1B1C1F",
        "--surface": "#232428",
        "--side": "#17181A",
        "--side-bg": "#17181A",
        "--bg-rail": "#17181A",
        "--bg-subtle": "#1E1F23",
        "--bg-hover": "#292B30",
        "--bg-tabbar": "#17181A",
        "--code-bg": "#1E1F23",
        "--s1": "#1B1C1F",
        "--s2": "#232428",
        "--s3": "#2C2D32",
        "--s4": "#32343A",
        "--hover": "#292B30",
        "--sel": "#32343A",
    }),
    ("线：冷灰实色发丝线与加强线", {
        "--hairline": "#2E3035",
        "--hairline-strong": "#3C3F46",
        "--line": "#2E3035",
        "--line2": "#3C3F46",
    }),
    ("字：主字、次字、说明、最淡与正文阅读色", {
        "--ink": "#F3F4F6",
        "--ink-2": "#BCC0C8",
        "--ink-3": "#9CA1AC",
        "--t1": "#F3F4F6",
        "--t2": "#BCC0C8",
        "--t3": "#9CA1AC",
        "--t4": "#9CA1AC",
        "--input-placeholder": "#9CA1AC",
        "--read": "var(--lk-read)",
    }),
    ("品牌与主按钮（不覆写 shadcn 中性 --accent，避免骨架屏与排版代码块变蓝）", {
        "--accent-soft": "rgba(20, 110, 230, 0.18)",
        "--a1": "#6CAEFF",
        "--a2": "#6CAEFF",
        "--accent-t": "#6CAEFF",
        "--accent-bg": "rgba(20, 110, 230, 0.18)",
        "--btn-bg": "#146EE6",
        "--btn-bg-hover": "#1B7BF8",
        "--btn-fg": "#FFFFFF",
        "--btn-pri": "#F3F4F6",
        "--btn-pri-hover": "#FFFFFF",
        "--btn-pri-ink": "#17181A",
    }),
    ("共用 look.py 四分状态色（深色，正文与角标均过对比度门槛）", {
        "--wait": "#F8B84E",
        "--wait-bg": "rgba(240, 156, 46, 0.16)",
        "--wait-tint": "rgba(240, 156, 46, 0.12)",
        "--warn-soft": "rgba(240, 156, 46, 0.16)",
        "--run": "#6CAEFF",
        "--run-bg": "rgba(20, 110, 230, 0.18)",
        "--run-soft": "rgba(20, 110, 230, 0.18)",
        "--done": "#58D68D",
        "--ok-bg": "rgba(46, 184, 107, 0.16)",
        "--res-soft": "rgba(46, 184, 107, 0.16)",
        "--fail": "#FB898E",
        "--fail-t": "#FB898E",
        "--stop-bg": "rgba(234, 89, 94, 0.16)",
        "--stop-soft": "rgba(234, 89, 94, 0.16)",
        "--stop": "#9CA1AC",
        "--mute-bg": "rgba(255, 255, 255, 0.06)",
        "--step-done": "#9CA1AC",
    }),
    ("深色琥珀角标配深墨字（实测对比度 >= 8:1）", {
        "--badge-bg": "#F09C2E",
        "--badge-ink": "#17181A",
        "--badge-wait-bg": "#F09C2E",
        "--badge-wait-fg": "#17181A",
        "--bar-actual": "#7B859E",
    }),
    ("9 态状态词表（与 look.py 同源四分色相）", {
        "--st-waiting": "#F09C2E",
        "--st-stuck": "#F09C2E",
        "--st-running": "#6CAEFF",
        "--st-result": "#58D68D",
        "--st-stopped": "#FB898E",
        "--st-queued": "#9CA1AC",
        "--st-done": "#9CA1AC",
        "--st-cancelled": "#9CA1AC",
        "--st-idle": "#9CA1AC",
        "--st-project": "var(--t3)",
    }),
    ("兼容旧组件的 --lk-* 语义映射", {
        "--lk-brand": "#6CAEFF",
        "--lk-surface": "#1B1C1F",
        "--lk-panel": "#232428",
        "--lk-raised": "#2C2D32",
        "--lk-line": "#2E3035",
        "--lk-line2": "#3C3F46",
        "--lk-text": "#F3F4F6",
        "--lk-sub": "#BCC0C8",
        "--lk-muted": "#9CA1AC",
        "--lk-faint": "#9CA1AC",
    }),
    ("结论带与克制表面（无紫蓝渐变光晕）", {
        "--band-top": "#232428",
        "--band-bottom": "#232428",
        "--band-line": "#2E3035",
        "--band-bg": "#232428",
        "--band-edge": "inset 0 0 0 1px rgba(255, 255, 255, 0.10)",
        "--band-grid": "rgba(255, 255, 255, 0.04)",
        "--num-grad": "none",
        "--grid": "rgba(255, 255, 255, 0.025)",
        "--glow": "0",
        "--hi": "inset 0 1px 0 rgba(255, 255, 255, 0.06)",
    }),
    ("阴影", {
        "--shadow": "0 0 0 1px rgba(255, 255, 255, 0.12), 0 14px 36px rgba(0, 0, 0, 0.45)",
        "--shadow-sm": "0 1px 2px rgba(0, 0, 0, 0.35)",
        "--elev-shadow": "0 0 0 1px rgba(255, 255, 255, 0.12), 0 14px 36px rgba(0, 0, 0, 0.45)",
        "--dock-shadow": "0 -6px 20px rgba(0, 0, 0, 0.34)",
    }),
    ("用户气泡与对话场景（方案 A v2 柔灰无框胶囊 + 丝绒石墨底板）", {
        "--owner-bubble": "#2C2D32",
        "--said-bg": "#2C2D32",
        "--said-line": "transparent",
        "--room-feed": "#1B1C1F",
        "--room-um-bg": "#2C2D32",
        "--room-um-line": "transparent",
        "--room-msg-bg": "#232428",
        "--room-msg-line": "#2E3035",
        "--topic-who-bg": "transparent",
        "--topic-who-top": "transparent",
        "--topic-who-bot": "transparent",
        "--mcomp-bg": "#232428",
        "--mcomp-btn-bg": "#2C2D32",
    }),
    ("会话体检构成条冷色刻度与图片标注暗画布衬底", {
        "--sx-tools": "#6CAEFF",
        "--sx-chat": "#2DD4BF",
        "--sx-sys": "#94A3B8",
        "--sx-rules": "#818CF8",
        "--sx-think": "#64748B",
        "--sx-track": "#2C2D32",
        "--ia-scrim": "rgba(12, 13, 15, 0.88)",
        "--ia-stage-bg": "#1B1C1F",
        "--ia-canvas-bg": "#232428",
        "--ia-ink-on-accent": "#FFFFFF",
    }),
    ("桌面顶栏三档标签与分段标签语义色（方案 A v2 · 深色）", {
        "--wt-bar-bg": "#17181A",
        "--wt-bar-line": "transparent",
        "--wt-tab-on-bg": "#232428",
        "--wt-tab-on-line": "rgba(255, 255, 255, 0.10)",
        "--wt-tab-on-shadow": "0 1px 2px rgba(0, 0, 0, 0.36)",
        "--wt-tab-pane-bg": "#1E1F23",
        "--wt-tab-pane-line": "rgba(255, 255, 255, 0.08)",
        "--wt-tab-pane-ink": "#BCC0C8",
        "--wt-tab-idle-ink": "#9CA1AC",
        "--wt-tab-hover-bg": "#292B30",
        "--wt-sep": "#2E3035",
        "--seg-track-bg": "#2C2D32",
        "--seg-on-line": "rgba(255, 255, 255, 0.10)",
    }),
    ("桌面多窗格分屏语义色（方案 A v2 · 深色）", {
        "--pane-divider": "#2E3035",
        "--pane-grip": "#3C3F46",
        "--pane-focus-bar": "#6CAEFF",
        "--drop-bg": "rgba(108, 174, 255, 0.14)",
        "--drop-line": "rgba(108, 174, 255, 0.62)",
        "--drop-pill-bg": "#1C2B42",
        "--drop-pill-fg": "#D6E6FF",
    }),
    ("桌面主面板与悬浮输入卡语义色（方案 A v2 · 深色）", {
        "--d-shell-bg": "#17181A",
        "--d-paper-bg": "#1B1C1F",
        "--d-paper-line": "#2E3035",
        "--d-paper-shadow": "0 0 0 1px rgba(255, 255, 255, 0.10)",
        "--d-dock-bg": "#1B1C1F",
        "--d-comp-bg": "#232428",
        "--d-comp-line": "rgba(255, 255, 255, 0.12)",
        "--d-comp-focus-line": "rgba(108, 174, 255, 0.55)",
        "--d-comp-shadow": "0 0 0 1px rgba(255, 255, 255, 0.10), 0 8px 24px rgba(0, 0, 0, 0.32)",
        "--d-comp-focus-shadow": "0 0 0 1px rgba(108, 174, 255, 0.55), 0 12px 30px rgba(0, 0, 0, 0.42)",
        "--d-ask-bg": "#232428",
        "--d-ask-line": "rgba(255, 255, 255, 0.12)",
        "--d-chip-bg": "#2C2D32",
        "--d-um-bg": "#2C2D32",
        "--d-um-line": "transparent",
    }),
    ("通用聊天语义色（中性深色板，全站唯一色值源，imChat.css 零裸 hex）", {
        "--im-unread-red": "#CC292E",
        "--im-unread-red-fg": "#FFFFFF",
        "--im-unread-muted": "#52555E",
        "--im-unread-muted-fg": "#F3F4F6",
        "--im-pin-toggle-bg": "#292B30",
        "--im-card-bg": "#232428",
        "--im-card-line": "#2E3035",
        "--im-card-code-bg": "#1E1F23",
        "--im-card-panel-bg": "#1E1F23",
        "--im-bullet": "#6CAEFF",
        "--im-hover-row": "#292B30",
        "--im-highlight-flash": "rgba(108, 174, 255, 0.22)",
        "--im-tone-default-bg": "rgba(255, 255, 255, 0.06)",
        "--im-tone-default-fg": "#D0D4DC",
        "--im-tone-blue-bg": "rgba(108, 174, 255, 0.16)",
        "--im-tone-blue-fg": "#7DB0FF",
        "--im-tone-cyan-bg": "rgba(45, 212, 191, 0.16)",
        "--im-tone-cyan-fg": "#4DE0CE",
        "--im-tone-green-bg": "rgba(46, 184, 107, 0.16)",
        "--im-tone-green-fg": "#58D68D",
        "--im-tone-yellow-bg": "rgba(240, 156, 46, 0.16)",
        "--im-tone-yellow-fg": "#F8B84E",
        "--im-tone-orange-bg": "rgba(251, 146, 60, 0.16)",
        "--im-tone-orange-fg": "#FCA45D",
        "--im-tone-red-bg": "rgba(234, 89, 94, 0.16)",
        "--im-tone-red-fg": "#FB898E",
        "--im-tone-pink-bg": "rgba(244, 114, 182, 0.16)",
        "--im-tone-pink-fg": "#F78BC4",
        "--im-tone-purple-bg": "rgba(167, 139, 250, 0.18)",
        "--im-tone-purple-fg": "#C4B5FD",
        "--im-tone-indigo-bg": "#5B53D6",
        "--im-tone-indigo-fg": "#FFFFFF",
        "--im-tone-grey-bg": "rgba(255, 255, 255, 0.08)",
        "--im-tone-grey-fg": "#BCC0C8",
    }),
    ("原生宽屏图解与 ECharts 中性深色板（6 色高区分，供图表、流程图与排查对比表共用）", {
        "--cv-chart-1": "#6CAEFF",
        "--cv-chart-2": "#58D68D",
        "--cv-chart-3": "#F8B84E",
        "--cv-chart-4": "#FB898E",
        "--cv-chart-5": "#A78BFA",
        "--cv-chart-6": "#94A3B8",
        "--cv-chart-grid": "#2E3035",
        "--cv-chart-axis": "#9CA1AC",
        "--cv-chart-tip-bg": "#232428",
        "--cv-chart-tip-line": "#3C3F46",
        "--cv-tone-blue-bg": "rgba(108, 174, 255, 0.15)",
        "--cv-tone-blue-fg": "#7EB3FF",
        "--cv-tone-blue-line": "rgba(108, 174, 255, 0.42)",
        "--cv-tone-ok-bg": "rgba(46, 184, 107, 0.14)",
        "--cv-tone-ok-fg": "#58D68D",
        "--cv-tone-ok-line": "rgba(46, 184, 107, 0.40)",
        "--cv-tone-warn-bg": "rgba(240, 156, 46, 0.15)",
        "--cv-tone-warn-fg": "#F8B84E",
        "--cv-tone-warn-line": "rgba(240, 156, 46, 0.42)",
        "--cv-tone-red-bg": "rgba(234, 89, 94, 0.15)",
        "--cv-tone-red-fg": "#FB898E",
        "--cv-tone-red-line": "rgba(234, 89, 94, 0.44)",
    }),
)

# Dark only (.cv:not(.light)): the --lk-* text greys that light leaves to its own block.
LEGACY_DARK_ONLY = (
    ("", {
        "--lk-ink": "#F3F4F6",
        "--lk-read": "#E5E7EB",
        "--lk-body": "#BCC0C8",
    }),
)

# The same on .cv.light, aligned to 方案 A v2 neutral light palette.
LEGACY_LIGHT = (
    ("表面：柔灰托盘、极简白侧栏、纯白浮卡", {
        "--bg": "#F3F4F6",
        "--bg-canvas": "#F3F4F6",
        "--surface": "#FFFFFF",
        "--side": "#FAFAFB",
        "--side-bg": "#FAFAFB",
        "--bg-rail": "#FAFAFB",
        "--bg-subtle": "#F7F8FA",
        "--bg-hover": "#F5F6F8",
        "--bg-tabbar": "#FAFAFB",
        "--code-bg": "#F7F8FA",
        "--s1": "#F3F4F6",
        "--s2": "#F7F8FA",
        "--s3": "#F1F2F5",
        "--s4": "#EAECEF",
        "--hover": "#F5F6F8",
        "--sel": "#EAECEF",
    }),
    ("线", {
        "--hairline": "#ECEEEF",
        "--hairline-strong": "#DFE2E7",
        "--line": "#ECEEEF",
        "--line2": "#DFE2E7",
    }),
    ("字", {
        "--ink": "#1F2124",
        "--ink-2": "#52565F",
        "--ink-3": "#646973",
        "--t1": "#1F2124",
        "--t2": "#52565F",
        "--t3": "#646973",
        "--t4": "#646973",
        "--input-placeholder": "#646973",
        "--read": "#1F2124",
    }),
    ("品牌与主按钮（不覆写 shadcn 中性 --accent，避免骨架屏与排版代码块变蓝）", {
        "--accent-soft": "#EDF4FF",
        "--a1": "#0A5ED2",
        "--a2": "#0A5ED2",
        "--accent-t": "#0A5ED2",
        "--accent-bg": "#EDF4FF",
        "--btn-bg": "#0C6EF2",
        "--btn-bg-hover": "#0A5ED2",
        "--btn-fg": "#FFFFFF",
        "--btn-pri": "#1F2124",
        "--btn-pri-hover": "#30333A",
        "--btn-pri-ink": "#FFFFFF",
    }),
    ("共用 look.py 四分状态色（浅色，均过 WCAG AA >= 4.5:1）", {
        "--wait": "#9A4D06",
        "--wait-bg": "#FDF4E6",
        "--wait-tint": "#FDF4E6",
        "--warn-soft": "#FDF4E6",
        "--run": "#0A5ED2",
        "--run-bg": "#EDF4FF",
        "--run-soft": "#EDF4FF",
        "--done": "#117A42",
        "--ok-bg": "#EAF7F0",
        "--res-soft": "#EAF7F0",
        "--fail": "#BD1E24",
        "--fail-t": "#BD1E24",
        "--stop-bg": "#FDEEEF",
        "--stop-soft": "#FDEEEF",
        "--stop": "#646973",
        "--mute-bg": "#F1F2F5",
        "--step-done": "#646973",
    }),
    ("浅色提醒角标", {
        "--badge-bg": "#9A4D06",
        "--badge-ink": "#FFFFFF",
        "--badge-wait-bg": "#9A4D06",
        "--badge-wait-fg": "#FFFFFF",
    }),
    ("9 态状态词表", {
        "--st-waiting": "#9A4D06",
        "--st-stuck": "#9A4D06",
        "--st-running": "#0A5ED2",
        "--st-result": "#117A42",
        "--st-stopped": "#BD1E24",
        "--st-queued": "#646973",
        "--st-done": "#646973",
        "--st-cancelled": "#646973",
        "--st-idle": "#646973",
    }),
    ("兼容旧组件的 --lk-* 语义映射", {
        "--lk-brand": "#0A5ED2",
        "--lk-surface": "#F3F4F6",
        "--lk-panel": "#FFFFFF",
        "--lk-raised": "#F7F8FA",
        "--lk-line": "#ECEEEF",
        "--lk-line2": "#DFE2E7",
        "--lk-text": "#1F2124",
        "--lk-sub": "#52565F",
        "--lk-muted": "#646973",
        "--lk-faint": "#646973",
    }),
    ("结论带与表面", {
        "--band-top": "#F3F4F6",
        "--band-bottom": "#F3F4F6",
        "--band-line": "#ECEEEF",
        "--band-bg": "#F3F4F6",
        "--band-edge": "inset 0 0 0 1px #ECEEEF",
        "--band-grid": "rgba(17, 19, 24, 0.03)",
        "--num-grad": "none",
        "--grid": "rgba(17, 19, 24, 0.03)",
        "--hi": "inset 0 1px 0 rgba(255, 255, 255, 0.85)",
    }),
    ("阴影", {
        "--shadow": "0 0 0 1px rgba(17, 19, 24, 0.06), 0 12px 32px -4px rgba(17, 19, 24, 0.12)",
        "--shadow-sm": "0 1px 2px rgba(17, 19, 24, 0.06)",
        "--elev-shadow": "0 0 0 1px rgba(17, 19, 24, 0.06), 0 12px 32px -4px rgba(17, 19, 24, 0.12)",
        "--dock-shadow": "0 -6px 18px rgba(17, 19, 24, 0.06)",
    }),
    ("用户气泡与对话场景（方案 A v2 柔灰无框胶囊 + 纯白对话面）", {
        "--owner-bubble": "#F1F2F5",
        "--said-bg": "#F1F2F5",
        "--said-line": "transparent",
        "--room-feed": "#F3F4F6",
        "--room-um-bg": "#F1F2F5",
        "--room-um-line": "transparent",
        "--room-msg-bg": "#FFFFFF",
        "--room-msg-line": "#ECEEEF",
        "--topic-who-bg": "transparent",
        "--topic-who-top": "transparent",
        "--topic-who-bot": "transparent",
        "--mcomp-bg": "#FFFFFF",
        "--mcomp-btn-bg": "#F1F2F5",
    }),
    ("会话体检与图片标注", {
        "--sx-tools": "#0A5ED2",
        "--sx-chat": "#0D9488",
        "--sx-sys": "#64748B",
        "--sx-rules": "#6366F1",
        "--sx-think": "#94A3B8",
        "--sx-track": "#F1F2F5",
        "--ia-scrim": "rgba(17, 19, 24, 0.62)",
        "--ia-stage-bg": "#F3F4F6",
        "--ia-canvas-bg": "#FFFFFF",
        "--ia-ink-on-accent": "#FFFFFF",
    }),
    ("桌面顶栏三档标签与分段标签语义色（方案 A v2 · 浅色）", {
        "--wt-bar-bg": "#FAFAFB",
        "--wt-bar-line": "transparent",
        "--wt-tab-on-bg": "#FFFFFF",
        "--wt-tab-on-line": "#ECEEEF",
        "--wt-tab-on-shadow": "0 1px 2px rgba(17, 19, 24, 0.06)",
        "--wt-tab-pane-bg": "#FFFFFF",
        "--wt-tab-pane-line": "#ECEEEF",
        "--wt-tab-pane-ink": "#52565F",
        "--wt-tab-idle-ink": "#646973",
        "--wt-tab-hover-bg": "#F5F6F8",
        "--wt-sep": "#DFE2E7",
        "--seg-track-bg": "#F1F2F5",
        "--seg-on-line": "#ECEEEF",
    }),
    ("桌面多窗格分屏语义色（方案 A v2 · 浅色）", {
        "--pane-divider": "#ECEEEF",
        "--pane-grip": "#DFE2E7",
        "--pane-focus-bar": "#0C6EF2",
        "--drop-bg": "rgba(12, 110, 242, 0.10)",
        "--drop-line": "rgba(12, 110, 242, 0.54)",
        "--drop-pill-bg": "#0C6EF2",
        "--drop-pill-fg": "#FFFFFF",
    }),
    ("桌面主面板与悬浮输入卡语义色（方案 A v2 · 浅色）", {
        "--d-shell-bg": "#FAFAFB",
        "--d-paper-bg": "#FFFFFF",
        "--d-paper-line": "#ECEEEF",
        "--d-paper-shadow": "0 0 0 1px #ECEEEF, 0 2px 6px rgba(17, 19, 24, 0.03)",
        "--d-dock-bg": "#FFFFFF",
        "--d-comp-bg": "#FFFFFF",
        "--d-comp-line": "#DFE2E7",
        "--d-comp-focus-line": "rgba(12, 110, 242, 0.44)",
        "--d-comp-shadow": "0 0 0 1px #ECEEEF, 0 1px 2px rgba(17, 19, 24, 0.03), 0 6px 20px rgba(17, 19, 24, 0.05)",
        "--d-comp-focus-shadow": "0 0 0 1px rgba(12, 110, 242, 0.44), 0 8px 24px rgba(17, 19, 24, 0.08), 0 0 0 3px rgba(12, 110, 242, 0.10)",
        "--d-ask-bg": "#FFFFFF",
        "--d-ask-line": "#ECEEEF",
        "--d-chip-bg": "#F1F2F5",
        "--d-um-bg": "#F1F2F5",
        "--d-um-line": "transparent",
    }),
    ("通用聊天语义色（中性浅色板）", {
        "--im-unread-red": "#C62828",
        "--im-unread-red-fg": "#FFFFFF",
        "--im-unread-muted": "#767B84",
        "--im-unread-muted-fg": "#FFFFFF",
        "--im-pin-toggle-bg": "#F1F2F5",
        "--im-card-bg": "#FFFFFF",
        "--im-card-line": "#ECEEEF",
        "--im-card-code-bg": "#F7F8FA",
        "--im-card-panel-bg": "#F7F8FA",
        "--im-bullet": "#0A5ED2",
        "--im-hover-row": "#F5F6F8",
        "--im-highlight-flash": "rgba(12, 110, 242, 0.14)",
        "--im-tone-default-bg": "#F1F2F5",
        "--im-tone-default-fg": "#52565F",
        "--im-tone-blue-bg": "#EDF4FF",
        "--im-tone-blue-fg": "#0A5ED2",
        "--im-tone-cyan-bg": "#E6F6F4",
        "--im-tone-cyan-fg": "#0B6B62",
        "--im-tone-green-bg": "#EAF7F0",
        "--im-tone-green-fg": "#117A42",
        "--im-tone-yellow-bg": "#FDF4E6",
        "--im-tone-yellow-fg": "#9A4D06",
        "--im-tone-orange-bg": "#FFF0E3",
        "--im-tone-orange-fg": "#9A4100",
        "--im-tone-red-bg": "#FDEEEF",
        "--im-tone-red-fg": "#BD1E24",
        "--im-tone-pink-bg": "#FCEBF3",
        "--im-tone-pink-fg": "#A31D5D",
        "--im-tone-purple-bg": "#F1EDFF",
        "--im-tone-purple-fg": "#5241B8",
        "--im-tone-indigo-bg": "#4F46C8",
        "--im-tone-indigo-fg": "#FFFFFF",
        "--im-tone-grey-bg": "#F1F2F5",
        "--im-tone-grey-fg": "#646973",
    }),
    ("原生宽屏图解与 ECharts 中性浅色板（6 色高区分，深浅双色统一口径）", {
        "--cv-chart-1": "#0C6EF2",
        "--cv-chart-2": "#17A35B",
        "--cv-chart-3": "#E38612",
        "--cv-chart-4": "#DF4247",
        "--cv-chart-5": "#5E47C2",
        "--cv-chart-6": "#64748B",
        "--cv-chart-grid": "#ECEEEF",
        "--cv-chart-axis": "#646973",
        "--cv-chart-tip-bg": "#FFFFFF",
        "--cv-chart-tip-line": "#DFE2E7",
        "--cv-tone-blue-bg": "#EDF4FF",
        "--cv-tone-blue-fg": "#0A5ED2",
        "--cv-tone-blue-line": "rgba(12, 110, 242, 0.34)",
        "--cv-tone-ok-bg": "#EAF7F0",
        "--cv-tone-ok-fg": "#117A42",
        "--cv-tone-ok-line": "rgba(23, 163, 91, 0.34)",
        "--cv-tone-warn-bg": "#FDF4E6",
        "--cv-tone-warn-fg": "#9A4D06",
        "--cv-tone-warn-line": "rgba(227, 134, 18, 0.34)",
        "--cv-tone-red-bg": "#FDEEEF",
        "--cv-tone-red-fg": "#BD1E24",
        "--cv-tone-red-line": "rgba(223, 66, 71, 0.36)",
    }),
    ("浅色兼容阅读字色（与 --ui-ink / --ui-ink-2 对齐）", {
        "--lk-ink": "#1F2124",
        "--lk-read": "#1F2124",
        "--lk-body": "#52565F",
    }),
)

# 方案 A v2 (the spec's section 2), each token (light, dark). Words: ink for titles and body, ink-2 for what is secondary,
# ink-3 for meta (time, counts, the T number's grey); each at least 4.5:1 on page, canvas, surface and inset in both themes
# (tests/test_look.py TokensTest). brand-ink is the brand as words (links): the brand ground itself reads too dark as text on
# the dark surface. Colour means state and stays small: a 22px badge, a dot, a soft-ground pill; counts and summaries stay grey.
UI = (
    ("三层表面：侧栏与外衬底、工作区托盘、浮起的卡片；凹槽和输入框的底；悬停的两档底", {
        "--ui-page": ("#FAFAFB", "#17181A"),
        "--ui-canvas": ("#F3F4F6", "#1B1C1F"),
        "--ui-surface": ("#FFFFFF", "#232428"),
        "--ui-inset": ("#F7F8FA", "#1E1F23"),
        "--ui-field": ("#F1F2F5", "#2C2D32"),
        "--ui-hover": ("#F5F6F8", "#292B30"),
        "--ui-hover-2": ("#EAECEF", "#32343A"),
    }),
    ("实色发丝线两档", {
        "--ui-line": ("#ECEEEF", "#2E3035"),
        "--ui-line-strong": ("#DFE2E7", "#3C3F46"),
    }),
    ("字三档与占位字", {
        "--ui-ink": ("#1F2124", "#F3F4F6"),
        "--ui-ink-2": ("#52565F", "#BCC0C8"),
        "--ui-ink-3": ("#646973", "#9CA1AC"),
        "--ui-placeholder": ("#646973", "#9CA1AC"),
    }),
    ("电光蓝：主钮底、悬停、钮上的字、淡底、当字用的蓝（链接）、键盘焦点环", {
        "--ui-brand": ("#0C6EF2", "#146EE6"),
        "--ui-brand-hover": ("#0A5ED2", "#257CF0"),
        "--ui-brand-fg": ("#FFFFFF", "#FFFFFF"),
        "--ui-brand-tint": ("#EDF4FF", "rgba(20, 110, 230, 0.18)"),
        "--ui-brand-ink": ("#0A5ED2", "#6CAEFF"),
        "--ui-ring": ("#0C6EF2", "#6CAEFF"),
        "--ui-owner-bg": ("#EFF5FF", "rgba(20, 110, 230, 0.16)"),
        "--ui-owner-line": ("#D9E8FF", "rgba(108, 174, 255, 0.22)"),
    }),
    ("实心主钮（墨色）与危险钮", {
        "--ui-pri-bg": ("#1F2124", "#F3F4F6"),
        "--ui-pri-fg": ("#FFFFFF", "#17181A"),
        "--ui-danger-bg": ("#C62828", "#CC292E"),
        "--ui-danger-fg": ("#FFFFFF", "#FFFFFF"),
    }),
    ("状态色：实色（圆徽标、圆点）、字色、淡底；绿是有结果和做完，橙是等你，红是停住了", {
        "--ui-ok": ("#17A35B", "#2EB86B"),
        "--ui-ok-ink": ("#117A42", "#58D68D"),
        "--ui-ok-tint": ("#EAF7F0", "rgba(46, 184, 107, 0.16)"),
        "--ui-warn": ("#E38612", "#F09C2E"),
        "--ui-warn-ink": ("#9A4D06", "#F8B84E"),
        "--ui-warn-tint": ("#FDF4E6", "rgba(240, 156, 46, 0.16)"),
        "--ui-err": ("#DF4247", "#EA595E"),
        "--ui-err-ink": ("#BD1E24", "#FB898E"),
        "--ui-err-tint": ("#FDEEEF", "rgba(234, 89, 94, 0.16)"),
    }),
    ("投影：卡片靠 1px 细环加几层极淡的云雾影，浮层才有明显的影；深色靠提亮分层，细环是柔白", {
        "--ui-shadow-hairline": ("0 0 0 1px var(--ui-line)", "0 0 0 1px rgba(255, 255, 255, 0.08)"),
        "--ui-shadow-btn": ("0 0 0 1px var(--ui-line-strong), 0 1px 2px rgba(0, 0, 0, 0.04)",
                            "0 0 0 1px rgba(255, 255, 255, 0.10), 0 1px 2px rgba(0, 0, 0, 0.28)"),
        "--ui-shadow-card": ("0 0 0 1px var(--ui-line), 0 1px 2px rgba(0, 0, 0, 0.03), 0 4px 12px rgba(0, 0, 0, 0.035), "
                             "0 12px 28px rgba(0, 0, 0, 0.025)",
                             "0 0 0 1px rgba(255, 255, 255, 0.10), 0 1px 2px rgba(0, 0, 0, 0.22), 0 4px 12px rgba(0, 0, 0, 0.20)"),
        "--ui-shadow-raised": ("0 0 0 1px var(--ui-line), 0 2px 6px rgba(0, 0, 0, 0.04), 0 10px 26px rgba(0, 0, 0, 0.06), "
                               "0 20px 44px rgba(0, 0, 0, 0.04)",
                               "0 0 0 1px rgba(255, 255, 255, 0.12), 0 4px 14px rgba(0, 0, 0, 0.30), 0 14px 36px rgba(0, 0, 0, 0.32)"),
        "--ui-shadow-overlay": ("0 0 0 1px var(--ui-line-strong), 0 12px 36px rgba(0, 0, 0, 0.12), 0 4px 12px rgba(0, 0, 0, 0.06)",
                                "0 0 0 1px rgba(255, 255, 255, 0.15), 0 14px 40px rgba(0, 0, 0, 0.48)"),
        "--ui-shadow-filled": ("inset 0 1px 0 rgba(255, 255, 255, 0.22)", "inset 0 1px 0 rgba(255, 255, 255, 0.20)"),
        "--ui-scrim": ("rgba(17, 19, 24, 0.32)", "rgba(0, 0, 0, 0.52)"),
    }),
)

# Where a topic's soft tint is worked out against: the light surface and the dark one of ``UI``. Light: an 11% wash of the
# topic's colour under the colour itself (darkened when it reads under AA on the wash); dark: a 16% wash, which the grey
# ground already takes most of the saturation out of, under the colour lifted towards white until it reads.
TINT_LIGHT = {"ground": "#FFFFFF", "wash": 0.11}
TINT_DARK = {"ground": "#232428", "wash": 0.16, "lift": 0.40}

# @layer state: the open soft keyboard already covers the home bar, so the bottom safe area goes to 0.
KEYBOARD = (
    ("", {
        "--sa-b": "0px",
    }),
)


def _rgb(color: str) -> tuple[float, float, float]:
    """A colour of ``UI`` as sRGB in 0..1: #RRGGBB, or rgba() laid over ``UI``'s dark surface (the only ground its
    translucent colours sit on)."""
    if color.startswith("#"):
        return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    r, g, b, a = (float(x) for x in color[color.index("(") + 1:-1].split(","))
    ground = _rgb(TINT_DARK["ground"])
    return tuple((c / 255) * a + ground[i] * (1 - a) for i, c in enumerate((r, g, b)))


def _mix(top: str, ground: str, share: float) -> str:
    """``share`` of ``top`` over ``ground``, as #RRGGBB."""
    a, b = _rgb(top), _rgb(ground)
    return "#" + "".join(f"{round(min(max(a[i] * share + b[i] * (1 - share), 0.0), 1.0) * 255):02X}" for i in range(3))


def contrast(fg: str, bg: str) -> float:
    """The WCAG contrast ratio of two colours of ``UI`` (1 to 21)."""
    def lum(rgb):
        lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(_rgb(fg)), lum(_rgb(bg))), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def topic_tints() -> dict[str, tuple[str, str]]:
    """The soft T number of each of ``TOPIC_COLORS`` (``--ui-tid-<i>-bg``, ``--ui-tid-<i>-fg``), each (light, dark): the
    same hue as the topic's card colour in Feishu, so a topic keeps its colour across the two, at a wash quiet enough
    beside the state colours. The words are moved off the hue only as far as they must to reach ``TINT_AIM``."""
    out: dict[str, tuple[str, str]] = {}
    for i, color in enumerate(TOPIC_COLORS):
        light_bg = _mix(color, TINT_LIGHT["ground"], TINT_LIGHT["wash"])
        light_fg, dark_ink = color, 0.0
        while contrast(light_fg, light_bg) < TINT_AIM:
            dark_ink += 0.04
            light_fg = _mix("#000000", color, dark_ink)
        dark_bg = _mix(color, TINT_DARK["ground"], TINT_DARK["wash"])
        lift = TINT_DARK["lift"]
        dark_fg = _mix("#FFFFFF", color, lift)
        while contrast(dark_fg, dark_bg) < TINT_AIM:
            lift += 0.04
            dark_fg = _mix("#FFFFFF", color, lift)
        out[f"--ui-tid-{i}-bg"] = (light_bg, dark_bg)
        out[f"--ui-tid-{i}-fg"] = (light_fg, dark_fg)
    return out


def ui_groups() -> tuple[tuple[str, dict[str, tuple[str, str]]], ...]:
    """``UI`` with the topics' tints as its last group."""
    return (*UI, ("轻彩 T 号：话题身份色的淡底和同色相的字（与飞书卡片一题一色），按 T 号 × TOPIC_STEP 模 12 取第几组", topic_tints()))


def _resolve(name: str, groups) -> str:
    """The value of ``name`` in ``groups``, a var() of another token of them followed."""
    values = {key: value for _, row in groups for key, value in row.items()}
    value = values[name]
    while value.startswith("var(--"):
        value = values[value[4:-1]]
    return value


def web_state(key: str) -> str:
    """A state's colour on the web page's dark ground (``--st-<key>``), what core/look.py's ``Look.web`` carries."""
    return _resolve(f"--st-{key}", LEGACY_DARK)


def web_brand() -> str:
    """The brand on the web page's dark ground (``--a1``)."""
    return _resolve("--a1", LEGACY_DARK)


def _block(layer: str, selector: str, note: str, groups) -> dict:
    return {"layer": layer, "selector": selector, "note": note,
            "groups": [{"note": group_note, "values": dict(row)} for group_note, row in groups]}


def sheet() -> list[dict]:
    """tokens.css as data, block by block in its order: each block its layer, selector, the line above it and its groups
    (the line above each, its tokens in order). web/scripts/gen-look.mjs prints it as it is."""
    ui = ui_groups()
    light = tuple((note, {name: pair[0] for name, pair in row.items()}) for note, row in ui)
    dark = tuple((note, {name: pair[1] for name, pair in row.items()}) for note, row in ui)
    return [
        _block("theme", ":root", "", SCALES + UI_SCALES),
        _block("theme", ":root", "html、body 和平台组件读的基础色（shadcn 的名字，tailwind-theme.css 把它们接给 bg-primary 这些类）· 深色",
               SHADCN_DARK),
        _block("theme", 'html[data-theme="light"], .cv.light', "同上 · 浅色：作用于 html 与 .cv.light，body、浮层和工作台同一套底色",
               SHADCN_LIGHT),
        _block("theme", ".cv", "暖石纸感 · 深色（默认）：现有页面读的颜色，页面换到 components/ui 以后按组退掉", LEGACY_DARK),
        _block("theme", ".cv:not(.light)", "", LEGACY_DARK_ONLY),
        _block("theme", ".cv.light", "暖石纸感 · 浅色", LEGACY_LIGHT),
        _block("theme", ".cv", "方案 A v2 · 深色（默认）：components/ui 的组件读它，现有页面不读", dark),
        _block("theme", ".cv.light", "方案 A v2 · 浅色", light),
        _block("state", 'html[data-kb="1"], .cv.kb-open', "软键盘弹起时归零底部安全区：系统键盘已盖住 Home 条，避免输入栏上方多出空带",
               KEYBOARD),
    ]


def check_contrast() -> list[str]:
    """Verify every WCAG AA pair of ``UI`` and all 12 topic tints in both light and dark themes."""
    table = {key: value for _, row in ui_groups() for key, value in row.items()}
    pairs = [(ink, ground) for ink in ("--ui-ink", "--ui-ink-2", "--ui-ink-3", "--ui-brand-ink")
             for ground in ("--ui-page", "--ui-canvas", "--ui-surface", "--ui-inset")]
    pairs += [("--ui-placeholder", "--ui-field"), ("--ui-placeholder", "--ui-surface"),
              ("--ui-brand-fg", "--ui-brand"), ("--ui-danger-fg", "--ui-danger-bg"), ("--ui-pri-fg", "--ui-pri-bg")]
    pairs += [(f"--ui-{tone}-ink", ground) for tone in ("ok", "warn", "err")
              for ground in (f"--ui-{tone}-tint", "--ui-surface")]
    pairs += [(f"--ui-tid-{i}-fg", f"--ui-tid-{i}-bg") for i in range(len(TOPIC_COLORS))]
    failures: list[str] = []
    for ink, ground in pairs:
        for side, theme in ((0, "light"), (1, "dark")):
            ratio = contrast(table[ink][side], table[ground][side])
            if ratio < AA:
                failures.append(f"{theme} {ink} ({table[ink][side]}) on {ground} ({table[ground][side]}): {ratio:.2f} < {AA}")
    return failures


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Validate Covey single-source web design tokens.")
    parser.add_argument("--check", action="store_true", help="verify light/dark WCAG AA contrast pairs")
    args = parser.parse_args()
    if args.check:
        bad = check_contrast()
        if bad:
            sys.stderr.write("\n".join(bad) + "\n")
            raise SystemExit(1)
        sys.stdout.write("tokens ok\n")
