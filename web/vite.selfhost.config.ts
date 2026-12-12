// 自托管前端构建：不用 @lark-apaas 的 Vite 预设；把代码里用到的 @lark-apaas/client-toolkit 换成 client/src/selfhost/ 下的垫片。
// 页面不引入任何妙搭监控、埋点、水印脚本。输出到 dist-selfhost/client（index.html + assets），并预生成 .br/.gz 静态压缩文件。
import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import path from 'path';
import { brotliCompressSync, constants as zlibConstants, gzipSync } from 'node:zlib';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';
import { vendorChunk } from './vite-vendor-chunks';
import { webBuildMeta } from './vite-web-build';
import { layerOrder } from './vite-layer-order';
import { pwaManifestPlugin } from './vite-pwa-manifest';

const shim = (name: string): string => path.resolve(__dirname, 'client/src/selfhost', name);
const SELFHOST_OUT_DIR = path.resolve(__dirname, 'dist-selfhost/client');
const PRECOMPRESS_EXTS = new Set(['.js', '.mjs', '.css', '.html', '.svg', '.json', '.webmanifest']);

function precompressSelfhost(): Plugin {
  return {
    name: 'covey-selfhost-precompress',
    apply: 'build',
    closeBundle() {
      if (!existsSync(SELFHOST_OUT_DIR)) return;
      const walk = (dir: string): void => {
        for (const entry of readdirSync(dir)) {
          const full: string = path.join(dir, entry);
          const st = statSync(full);
          if (st.isDirectory()) {
            walk(full);
            continue;
          }
          if (!st.isFile() || st.size < 512 || !PRECOMPRESS_EXTS.has(path.extname(entry).toLowerCase())) continue;
          const raw: Buffer = readFileSync(full);
          const br: Buffer = brotliCompressSync(raw, { params: { [zlibConstants.BROTLI_PARAM_QUALITY]: 6 } });
          if (br.length < raw.length) writeFileSync(`${full}.br`, br);
          const gz: Buffer = gzipSync(raw, { level: 9 });
          if (gz.length < raw.length) writeFileSync(`${full}.gz`, gz);
        }
      };
      walk(SELFHOST_OUT_DIR);
    },
  };
}

export default defineConfig({
  root: path.resolve(__dirname, 'client/selfhost'),
  publicDir: path.resolve(__dirname, 'client/public'),
  base: '/',
  plugins: [react(), webBuildMeta(), layerOrder(), pwaManifestPlugin({ hosted: false }), precompressSelfhost()],
  define: {
    __SELFHOST__: 'true',
    'process.env.CLIENT_BASE_PATH': JSON.stringify('/'),
    'process.env.NODE_ENV': JSON.stringify('production'),
  },
  resolve: {
    alias: [
      { find: '@client', replacement: path.resolve(__dirname, 'client') },
      { find: '@shared', replacement: path.resolve(__dirname, 'shared') },
      { find: /^@lark-apaas\/client-toolkit\/utils\/getAxiosForBackend$/u, replacement: shim('getAxiosForBackend.ts') },
      { find: /^@lark-apaas\/client-toolkit\/components\/AppContainer$/u, replacement: shim('AppContainer.tsx') },
      { find: /^@lark-apaas\/client-toolkit\/components\/ErrorRender$/u, replacement: shim('ErrorRender.tsx') },
      { find: /^@lark-apaas\/client-toolkit\/components\/NotFoundRender$/u, replacement: shim('NotFoundRender.tsx') },
      { find: /^@lark-apaas\/client-toolkit\/lib\/index\.css$/u, replacement: shim('toolkit.css') },
      { find: /^@\//u, replacement: `${path.resolve(__dirname, 'client/src')}/` },
    ],
  },
  build: {
    outDir: SELFHOST_OUT_DIR,
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 2500,
    // 同妙搭构建的稳定第三方分块（vite-vendor-chunks.ts）
    rollupOptions: {
      output: { manualChunks: vendorChunk },
    },
  },
});
