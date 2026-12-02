import path from 'path';
import { defineConfig } from '@lark-apaas/coding-preset-vite-react';
import { webBuildMeta } from './vite-web-build';

export default defineConfig({
  // 构建时刻写进页面，认出没刷新的旧页面（shared/webBuild.ts）
  plugins: [webBuildMeta()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'client/src'),
    },
  },
});
