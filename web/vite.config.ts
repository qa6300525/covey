import path from 'path';
import { defineConfig } from '@lark-apaas/coding-preset-vite-react';
import { vendorChunk } from './vite-vendor-chunks';
import { webBuildMeta } from './vite-web-build';
import { layerOrder } from './vite-layer-order';
import { pwaManifestPlugin } from './vite-pwa-manifest';

/** 稳定的第三方分块：妙搭预设自己的几块（toolkit、radix、dataloom）照旧，其余的规则和自托管构建同一份（vite-vendor-chunks.ts） */
function hostedChunk(id: string): string | undefined {
  if (id.includes('@lark-apaas/client-toolkit-lite')) return 'toolkit';
  if (id.includes('@radix-ui')) return 'radix';
  if (id.includes('@data-loom')) return 'dataloom';
  return vendorChunk(id);
}

export default defineConfig({
  // 构建时刻写进页面，认出没刷新的旧页面（shared/webBuild.ts）；构建末尾照浏览器的规矩核样式层的先后（vite-layer-order.ts），并保持同源 PWA 清单
  plugins: [webBuildMeta(), layerOrder(), pwaManifestPlugin({ hosted: true })],
  // 妙搭构建里没有自托管的功能：设置页的「登录设备」（client/src/selfhost/SessionsPanel）整段摇掉，一键部署也不再推自托管的文件
  define: {
    __SELFHOST__: 'false',
  },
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
