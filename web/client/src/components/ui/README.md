# 基础 UI 组件

目录：`client/src/components/ui/`

工作台实际使用的 3 个基础组件（其余未使用的模板组件已清理）：

- `button.tsx`：已没有地方用（原来唯一的一处在 `cv/Shell.tsx` 加载出错时的「重试」，已换成站里的 `.btn`），等删
- `markdown.tsx`：Markdown 渲染容器（`Markdown`）
- `skeleton.tsx`：加载占位骨架（`Skeleton`）
- `sonner.tsx`：全局轻提示容器（`Toaster`）
