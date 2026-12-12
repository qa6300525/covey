import { Logger, Module, ServiceUnavailableException } from '@nestjs/common';
import type { MiddlewareConsumer, NestModule } from '@nestjs/common';
import type { NextFunction, Request, Response } from 'express';
import { DRIZZLE_DATABASE, FileService } from '@lark-apaas/fullstack-nestjs-core';
import { WorkbenchController } from './workbench.controller';
import { WorkbenchExecOpenApiController, WorkbenchNodeExecOpenApiController } from './workbench.exec.controller';
import { WorkbenchExecService } from './workbench.exec.service';
import { WorkbenchNodeOpenApiController, WorkbenchOpenApiController } from './workbench.openapi.controller';
import { WorkbenchShareViewController, WorkbenchSharesApiController } from './workbench.shares.controller';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchQueryService } from './workbench.query.service';
import { WorkbenchSharesService } from './workbench.shares.service';
import { WorkbenchSyncService } from './workbench.sync.service';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { BlobPlace, PlatformBlobs, type FileServiceLike } from './workbench.blobs';
import { gated, GateBusy, inRequest, laneOfPath, memory, newCost, requestPrio, type Executes } from './workbench.guard';
import { apiGzipMiddleware } from './workbench.gzip';
import { DEGRADED_HEADER, INTENT_HEADER } from '@shared/api.interface';
import { BLOB_PATH_COLUMNS, IMAGE_BLOBS, UPLOAD_BLOBS, WB_DB } from './workbench.tokens';

const log = new Logger('Workbench');

/** 内存到了 critical（workbench.guard.ts）时先让出来的页面请求：整份快照、统计、报告、取图、传附件。
 *  别的（增量快照、轮次、发件、回执、搜索、Covey 的推送和取件）照常，页面不至于整个打不开。搜索（v68）回的是至多几十个会话、
 *  每个几段一百来字的摘录，进程里占不了多少，扫表在库里：不再因为内存紧就 503（以前打字搜一下常碰上） */
const HEAVY = /\/api\/(snapshot$|stats$|images\/|uploads|projects\/[^/]+\/report$)/u;

/** 每个请求进自己的车道（库查询的闸门按车道限并发）和档（K4：交互的先排，预取、统计让路，见 requestPrio）；
 *  内存 critical 时重请求回 503。这个请求在闸门和库里花的时间记在它自己的 ReqCost 里，控制器写进 Server-Timing */
function laneMiddleware(req: Request, res: Response, next: NextFunction): void {
  const path: string = (req.originalUrl || req.url || '').split('?')[0];
  const lane = laneOfPath(path);
  const pressure = memory.pressure();
  if (lane === 'page' && pressure !== 'ok') {
    res.setHeader(DEGRADED_HEADER, pressure);
  }
  if (lane === 'page' && pressure === 'critical' && (HEAVY.test(path) && !(path.endsWith('/snapshot') && 'since' in (req.query ?? {})))) {
    res.status(503).setHeader('Retry-After', '5');
    res.json({ statusCode: 503, message: '服务端内存紧张，稍后再试' });
    return;
  }
  const prio = requestPrio(lane, req.method || 'GET', path, req.headers[INTENT_HEADER.toLowerCase()], req.headers['content-length']);
  inRequest(newCost(lane, prio), () => next());
}

/** 平台的文件存储（妙搭）包成 BlobStore；自托管没有它（垫片里是个空类，没人提供），图片和附件照旧存库里。
 *  自托管还说明库里没有路径列（BLOB_PATH_COLUMNS 是 false）：直接按没有路径列走，不先查一次报 42703 */
function blobsOf(fs: FileService | undefined, columns: boolean | undefined, what: string): BlobPlace {
  const store = fs && typeof (fs as unknown as FileServiceLike).upload === 'function' ? new PlatformBlobs(fs as unknown as FileServiceLike) : null;
  if (!store) log.log(`${what}：没有文件存储，存本应用库`);
  const place = new BlobPlace(store, (m: string) => log.warn(m));
  return columns === false ? place.knownWithoutColumns() : place;
}

@Module({
  controllers: [
    WorkbenchController,
    WorkbenchOpenApiController,
    WorkbenchNodeOpenApiController,
    WorkbenchExecOpenApiController,
    WorkbenchNodeExecOpenApiController,
    WorkbenchSharesApiController,
    WorkbenchShareViewController,
  ],
  providers: [
    {
      provide: WB_DB,
      useFactory: (db: Executes): Executes => gated(db, undefined, undefined, (e: GateBusy) => new ServiceUnavailableException(e.message)),
      inject: [DRIZZLE_DATABASE],
    },
    {
      provide: IMAGE_BLOBS,
      useFactory: (fs?: FileService, columns?: boolean) => blobsOf(fs, columns, '图片'),
      inject: [{ token: FileService, optional: true }, { token: BLOB_PATH_COLUMNS, optional: true }],
    },
    {
      provide: UPLOAD_BLOBS,
      useFactory: (fs?: FileService, columns?: boolean) => blobsOf(fs, columns, '附件'),
      inject: [{ token: FileService, optional: true }, { token: BLOB_PATH_COLUMNS, optional: true }],
    },
    WorkbenchQueryService,
    WorkbenchSharesService,
    WorkbenchSyncService,
    WorkbenchImagesService,
    WorkbenchUploadsService,
    WorkbenchExecService,
  ],
})
export class WorkbenchModule implements NestModule {
  configure(consumer: MiddlewareConsumer): void {
    consumer.apply(apiGzipMiddleware).forRoutes('/api', '/api/*');
    consumer.apply(laneMiddleware).forRoutes('*');
  }
}
