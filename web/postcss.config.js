/**
 * @type {import('postcss-load-config').Config}
 */
module.exports = {
  plugins: [
    require('postcss-import'),
    require('@tailwindcss/postcss'),
    require('autoprefixer'),
    // 排版插件的 .prose 一族挪进 @layer components（scripts/prose-layer.cjs）：utilities 排到旧样式表上面以后，回答正文的排版仍由 Covey 的样式表说了算
    require('./scripts/prose-layer.cjs'),
    // 悬停样式只给有鼠标的设备（T1002，scripts/hover-only.cjs）：触屏上点过的行不再“粘住”悬停的样子
    require('./scripts/hover-only.cjs'),
    // 旧样式表整个包进 @layer legacy（scripts/wrap-legacy-layer.cjs）：新写的 @layer ui/phone 等层才压得过它们
    require('./scripts/wrap-legacy-layer.cjs'),
    // 第三方依赖（node_modules）未进层的规则统一包进 @layer components（scripts/wrap-vendor-layer.cjs），防止宿主/组件库击穿分层
    require('./scripts/wrap-vendor-layer.cjs'),
    // 每张样式表开头写上 layers.css 那句完整的层序声明（scripts/layer-order.cjs）：分块样式表哪张先挂上来层的先后都一样。
    // 放在最后，声明留在各层外面
    require('./scripts/layer-order.cjs'),
  ],
}
