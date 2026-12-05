import { BadRequestException, Body, Controller, Get, Param, Post, Query, Res } from '@nestjs/common';
import type { Response } from 'express';
import type {
  ImageHaveRequest,
  ImageHaveResponse,
  ImageUploadRequest,
  InboxResponse,
  OpenUploadInfo,
  OpenUploadPart,
  SyncAckRequest,
  SyncAckResponse,
  SyncUpsertRequest,
  SyncUpsertResponse,
} from '@shared/api.interface';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchSyncService } from './workbench.sync.service';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { nodeName } from './workbench.util';

function inboxFor(
  svc: WorkbenchSyncService,
  res: Response,
  node: string,
  after?: string,
  limit?: string,
  waitMs?: string,
  lookback?: string,
  inFlight?: string,
): Promise<InboxResponse> {
  const a: number = Number(after ?? 0) || 0;
  const l: number = Math.min(Math.max(Number(limit ?? 100) || 100, 1), 500);
  const w: number = Number(waitMs ?? 0) || 0;
  const useLookback: boolean = lookback === '1' || lookback === 'true';
  const excludeOpIds: string[] = inFlight ? inFlight.split(',').map((s: string) => s.trim()).filter(Boolean) : [];
  const opts = useLookback || excludeOpIds.length ? { lookback: useLookback, excludeOpIds } : undefined;
  if (w <= 0) return svc.inbox(a, l, 0, undefined, node, opts);
  const ctrl = new AbortController();
  res.once('close', () => {
    if (!res.writableEnded) ctrl.abort();
  });
  return svc.inbox(a, l, w, ctrl.signal, node, opts);
}

function mustNode(v: string): string {
  const node: string | null = nodeName(v);
  if (!node) throw new BadRequestException('机器名只能是小写字母、数字、- 和 _，不超过 32 个字');
  return node;
}

/** 主节点（Covey 的 base_url 是 …/openapi） */
@Controller('openapi/sync')
export class WorkbenchOpenApiController {
  constructor(
    private readonly svc: WorkbenchSyncService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
  ) {}

  @Post('upsert')
  upsert(@Body() body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    return this.svc.upsert(body);
  }

  /** v19：一张图的一份（缩略图或大图） */
  @Post('image')
  image(@Body() body: ImageUploadRequest): Promise<{ ok: true }> {
    return this.images.upload(body);
  }

  /** v19：哪些图已经有了 */
  @Post('images/have')
  have(@Body() body: ImageHaveRequest): Promise<ImageHaveResponse> {
    return this.images.have(body);
  }

  /** v20：输入框的一个附件（传完、没过期的才给；不带路径参数，方便给密钥按路由放行） */
  @Get('upload')
  upload(@Query('id') id?: string): Promise<OpenUploadInfo> {
    return this.uploads.info(id ?? '');
  }

  /** v20：附件的第 n 段（base64） */
  @Get('upload/part')
  uploadPart(@Query('id') id?: string, @Query('n') n?: string): Promise<OpenUploadPart> {
    return this.uploads.getPart(id ?? '', Number(n ?? -1));
  }

  @Get('inbox')
  inbox(
    @Res({ passthrough: true }) res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('wait_ms') waitMs?: string,
    @Query('lookback') lookback?: string,
    @Query('in_flight') inFlight?: string,
  ): Promise<InboxResponse> {
    return inboxFor(this.svc, res, '', after, limit, waitMs, lookback, inFlight);
  }

  @Post('ack')
  ack(@Body() body: SyncAckRequest): Promise<SyncAckResponse> {
    return this.svc.ack(body);
  }
}

/** 多台机器共用一个后端（docs/web.md 多台机器）：别的机器的 Covey 把 base_url 写成 …/openapi/node/<机器名>，
 * 推的话题、轮次、问题记在这台机器名下，取发件箱只拿发给它的。图片和附件按 id 存取，和主节点同一份 */
@Controller('openapi/node/:node/sync')
export class WorkbenchNodeOpenApiController {
  constructor(
    private readonly svc: WorkbenchSyncService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
  ) {}

  @Post('upsert')
  upsert(@Param('node') node: string, @Body() body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    return this.svc.upsert(body, mustNode(node));
  }

  @Post('image')
  image(@Param('node') node: string, @Body() body: ImageUploadRequest): Promise<{ ok: true }> {
    mustNode(node);
    return this.images.upload(body);
  }

  @Post('images/have')
  have(@Param('node') node: string, @Body() body: ImageHaveRequest): Promise<ImageHaveResponse> {
    mustNode(node);
    return this.images.have(body);
  }

  @Get('upload')
  upload(@Param('node') node: string, @Query('id') id?: string): Promise<OpenUploadInfo> {
    mustNode(node);
    return this.uploads.info(id ?? '');
  }

  @Get('upload/part')
  uploadPart(@Param('node') node: string, @Query('id') id?: string, @Query('n') n?: string): Promise<OpenUploadPart> {
    mustNode(node);
    return this.uploads.getPart(id ?? '', Number(n ?? -1));
  }

  @Get('inbox')
  inbox(
    @Param('node') node: string,
    @Res({ passthrough: true }) res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('wait_ms') waitMs?: string,
    @Query('lookback') lookback?: string,
    @Query('in_flight') inFlight?: string,
  ): Promise<InboxResponse> {
    return inboxFor(this.svc, res, mustNode(node), after, limit, waitMs, lookback, inFlight);
  }

  @Post('ack')
  ack(@Param('node') node: string, @Body() body: SyncAckRequest): Promise<SyncAckResponse> {
    mustNode(node);
    return this.svc.ack(body);
  }
}
