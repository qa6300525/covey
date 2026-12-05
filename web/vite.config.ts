import path from 'path';
import { defineConfig } from '@lark-apaas/coding-preset-vite-react';
import { coveyBrandHead, webBuildMeta } from './vite-web-build';

export default defineConfig({
  // 构建时刻写进页面，认出没刷新的旧页面（shared/webBuild.ts）；还原被妙搭 ogMetaPlugin 覆盖的 Covey 图标与默认标题
  plugins: [webBuildMeta(), coveyBrandHead()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'client/src'),
    },
  },
});
