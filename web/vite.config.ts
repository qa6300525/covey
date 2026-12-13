import path from 'path';
import { defineConfig } from '@lark-apaas/coding-preset-vite-react';
import { vendorChunk } from './vite-vendor-chunks';
import { coveyBrandHead, webBuildMeta } from './vite-web-build';

/** 稳定的第三方分块：保留妙搭预设的 toolkit / radix / dataloom 分块，其余复用公共 vendorChunk 规则 */
function hostedChunk(id: string): string | undefined {
  if (id.includes('@lark-apaas/client-toolkit-lite')) return 'toolkit';
  if (id.includes('@radix-ui')) return 'radix';
  if (id.includes('@data-loom')) return 'dataloom';
  return vendorChunk(id);
}

export default defineConfig({
  // 构建时刻写进页面，认出没刷新的旧页面（shared/webBuild.ts）；还原被妙搭 ogMetaPlugin 覆盖的 Covey 图标与默认标题
  plugins: [webBuildMeta(), coveyBrandHead()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'client/src'),
    },
  },
  build: {
    rollupOptions: {
      output: { manualChunks: hostedChunk },
    },
  },
});
