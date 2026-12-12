import { NestFactory } from '@nestjs/core';
import { Logger } from '@nestjs/common';
import { configureApp } from '@lark-apaas/fullstack-nestjs-core';
import { join } from 'path';
import { __express as hbsExpressEngine } from 'hbs';

import type { NestExpressApplication } from '@nestjs/platform-express';
import { AppModule } from './app.module';
import { bodyLimit } from './modules/workbench/workbench.limits';
import { loadServedBuild } from './modules/workbench/workbench.webbuild';
import { createPwaManifestMiddleware } from './modules/view/pwa-manifest';

async function bootstrap() {
  const app = await NestFactory.create<NestExpressApplication>(AppModule, {
    abortOnError: process.env.NODE_ENV !== 'development',
  });
  // 同源 PWA 清单中间件须早于 configureApp 内的平台公共静态中间件注册，确保返回标准 manifest MIME 与子路径 scope
  app.use(createPwaManifestMiddleware({
    clientDir: join(process.cwd(), 'dist/client'),
    fallbackPublicDir: join(process.cwd(), 'client/public'),
    defaultBasePath: process.env.CLIENT_BASE_PATH,
  }));
  // 请求体上限（T876）：平台包默认 1mb；BODY_SIZE_LIMIT 没设时用 8mb（妙搭 FaaS 硬顶 12 MB），Covey 一批、一张图、附件一段都能放大，请求更少
  await configureApp(app, {
    disableSwagger: true,
    bodyLimit: bodyLimit(),
  });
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
