import { NestFactory } from '@nestjs/core';
import { Logger } from '@nestjs/common';
import { configureApp } from '@lark-apaas/fullstack-nestjs-core';
import { join } from 'path';
import { __express as hbsExpressEngine } from 'hbs';

import type { NestExpressApplication } from '@nestjs/platform-express';
import { AppModule } from './app.module';
import { createManifestMiddleware, normalizePublicBase } from './modules/view/manifest';
import { API_GZIP_THRESHOLD, createApiGzipMiddleware } from './modules/workbench/workbench.gzip';
import { loadServedBuild } from './modules/workbench/workbench.webbuild';

async function bootstrap() {
  const app = await NestFactory.create<NestExpressApplication>(AppModule, {
    abortOnError: process.env.NODE_ENV !== 'development',
  });
  const basePrefix = normalizePublicBase(process.env.CLIENT_BASE_PATH);
  app.use(createManifestMiddleware(join(process.cwd(), 'dist/client'), process.env.CLIENT_BASE_PATH));
  await configureApp(app, { 
    disableSwagger: true,
  });
  // /api/* 与 /openapi/* 自动 Gzip（跳过 SSE、Range、/api/uploads、/api/__platform__ 与 /openapi 上传/图片二进制链路）
  const apiGzip = createApiGzipMiddleware(API_GZIP_THRESHOLD, basePrefix);
  app.use(basePrefix ? `${basePrefix}/api` : '/api', apiGzip);
  app.use(basePrefix ? `${basePrefix}/openapi` : '/openapi', apiGzip);
  if (basePrefix) {
    app.use('/api', apiGzip);
    app.use('/openapi', apiGzip);
  }
  const logger = new Logger('Bootstrap');
  const host = process.env.SERVER_HOST || 'localhost';
  const port = Number(process.env.SERVER_PORT || '3000');

  // 注册视图引擎, 渲染 client 目录下的 html 文件
  app.setBaseViewsDir(join(process.cwd(), 'dist/client'));
  // 这一版网页的构建时刻（shared/webBuild.ts）：快照和发件的响应带上它，页面认出没刷新的旧页面
  loadServedBuild(join(process.cwd(), 'dist/client/index.html'));
  app.setViewEngine('html');
  app.engine('html', hbsExpressEngine);

  await app.listen(port, host);
  logger.log(`Server running on ${host}:${port}`);
  logger.log(`API endpoints ready at http://${host}:${port}/api`);
}

bootstrap();
