import { BadRequestException, Body, Controller, ForbiddenException, Get, Inject, Param, Post, Query, Req, Res } from '@nestjs/common';
import type { Request, Response } from 'express';
import type {
  ImageBatchUploadRequest,
  ImageBatchUploadResponse,
  ImageHaveRequest,
  ImageHaveResponse,
  ImageOrBatchUploadRequest,
  ImageOrBatchUploadResponse,
  ImageUploadRequest,
  InboxResponse,
  OpenPeerNodesResponse,
  OpenPeerSearchResponse,
  OpenPeerTopicsResponse,
  OpenPeerTurnsResponse,
  OpenUploadInfo,
  OpenUploadPart,
  SnapshotResponse,
  SnapshotTopic,
  SyncAckRequest,
  SyncAckResponse,
  SyncLimits,
  SyncUpsertRequest,
  SyncUpsertResponse,
  UploadDoneResponse,
  UploadPartRequest,
  UploadStartRequest,
  UploadStartResponse,
} from '@shared/api.interface';
import { CONTRACT_VERSION, INBOX_SKIP_MAX } from '@shared/api.interface';
import type { BlobPlace } from './workbench.blobs';
import { bodyBytes, heapLimitMb, imageBytes, memLimitMb, rssMb } from './workbench.limits';
import { IMAGE_BLOBS, UPLOAD_BLOBS } from './workbench.tokens';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchQueryService } from './workbench.query.service';
import { WorkbenchSyncService } from './workbench.sync.service';
import { nodeName, parseSkip } from './workbench.util';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { waitSeconds } from './workbench.wake';
import { forgetBody, respond, timed } from './workbench.respond';
import { pageVersion } from './workbench.webbuild';

/** 取件最多挂多久（秒）：Covey 带 wait 时的上限 */
const INBOX_WAIT_MAX = 10;

function mustNode(v: string): string {
  const node: string | null = nodeName(v);
  if (!node) throw new BadRequestException('机器名只能是小写字母、数字、- 和 _，不超过 32 个字');
  return node;
}

function clampInt(raw: string | undefined, fallback: number, min: number, max: number): number {
  const n: number = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return fallback;
  return Math.min(Math.max(Math.trunc(n), min), max);
}

function matchesTopicQuery(topic: SnapshotTopic, needle: string): boolean {
  const hay: string = [
    topic.number != null ? `t${topic.number}` : '',
    topic.key,
    topic.title,
    topic.latest,
    topic.gist?.essence ?? '',
    topic.gist?.goal ?? '',
  ]
    .join('\n')
    .toLowerCase();
  return hay.includes(needle);
}

@Controller('openapi/sync')
export class WorkbenchOpenApiController {
  constructor(
    private readonly svc: WorkbenchSyncService,
    private readonly query: WorkbenchQueryService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
    @Inject(IMAGE_BLOBS) private readonly imageBlobs: BlobPlace,
    @Inject(UPLOAD_BLOBS) private readonly uploadBlobs: BlobPlace,
  ) {}

  /** v44：这个服务端的上限和内存读数（Covey 照它放大批次和图片；内存的数看 NODE_OPTIONS 生效没有） */
  private limits(): SyncLimits {
    const body: number = bodyBytes();
    return {
      body_bytes: body,
      image_bytes: imageBytes(body),
      store: this.imageBlobs.mode === 'file' && this.uploadBlobs.mode === 'file' ? 'file' : 'db',
      heap_limit_mb: heapLimitMb(),
      rss_mb: rssMb(),
      mem_limit_mb: memLimitMb(),
    };
  }

  /** 请求体（一批最多 500 条、几 MB）交给服务后就从 req 上拿掉：平台日志拦截器不再把它整个序列化一遍（workbench.respond.ts 的 forgetBody）。
   *  响应带这个网页的数据约定版本 contract（T1165，版本握手）：Covey 读到就记下，旧 Covey 不认这个键，照旧。
   *  v92 再带这一版网页的构建提交 web_rev、构建时刻 web_build 和还开着的旧构建标签页数 stale_tabs（workbench.webbuild.ts） */
  @Post('upsert')
  upsert(@Req() req: Request, @Res({ passthrough: true }) res: Response, @Body() body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    forgetBody(req);
    return timed(res, async () => ({ ...(await this.svc.upsert(body)), limits: this.limits(), contract: CONTRACT_VERSION, ...pageVersion() }));
  }

  /** v19：一张图的一份（缩略图或大图），同时兼容批量缩略图请求体（items 数组，免旧密钥重签）；base64 请求体用完即丢 */
  @Post('image')
  image(@Req() req: Request, @Body() body: ImageOrBatchUploadRequest): Promise<ImageOrBatchUploadResponse> {
    forgetBody(req);
    if (body && typeof body === 'object' && Array.isArray((body as ImageBatchUploadRequest).items)) {
      return this.images.uploadBatch(body as ImageBatchUploadRequest);
    }
    return this.images.upload(body as ImageUploadRequest);
  }

  /** 批量上传缩略图（单次最多 20 张、总解码字节不超过 1 MiB） */
  @Post('images/batch')
  imageBatch(@Req() req: Request, @Body() body: ImageBatchUploadRequest): Promise<ImageBatchUploadResponse> {
    forgetBody(req);
    return this.images.uploadBatch(body);
  }

  /** v19：哪些图已经有了 */
  @Post('images/have')
  async have(@Body() body: ImageHaveRequest): Promise<ImageHaveResponse> {
    return { ...(await this.images.have(body)), limits: this.limits() };
  }

  /** v44（T876）：把还只在库里（bytea）的历史图片搬进文件存储，一次最多 50 行。只手动调，Covey 不调。
   *  drop 不是 true 时只复制（bytea 留着，不丢）；drop=true 在读回核对大小以后才清 bytea */
  @Post('blobs/backfill')
  backfill(@Body() body: { limit?: number; drop?: boolean }): Promise<{ copied: number; dropped: number; left: number; errors: number; store: 'file' | 'db' }> {
    return this.images.backfill(Number(body?.limit ?? 20), body?.drop === true);
  }

  /** v20：输入框的一个附件（传完、没过期的才给；不带路径参数，方便给密钥按路由放行） */
  @Get('upload')
  upload(@Query('id') id?: string): Promise<OpenUploadInfo> {
    return this.uploads.info(id ?? '');
  }

  /** v20：附件的第 n 段（base64，最多几 MB）：自己写出，平台日志拦截器不再整个序列化返回值（T1082） */
  @Get('upload/part')
  uploadPart(@Req() req: Request, @Res() res: Response, @Query('id') id?: string, @Query('n') n?: string): Promise<void> {
    return respond<OpenUploadPart>(req, res, () => this.uploads.getPart(id ?? '', Number(n ?? -1)));
  }

  /** v87：Bridge 推送聊天插件下载的普通文件（复用 uploads 分片通道，支持最大 20 MB，免增表） */
  @Post('upload')
  uploadStartOpen(@Body() body: UploadStartRequest): Promise<UploadStartResponse> {
    return this.uploads.start(body);
  }

  @Post('upload/part')
  uploadPartOpen(
    @Req() req: Request,
    @Query('id') qid?: string,
    @Body() body?: UploadPartRequest & { id?: string },
  ): Promise<{ ok: true }> {
    forgetBody(req);
    return this.uploads.part(qid || body?.id || '', body as UploadPartRequest);
  }

  @Post('upload/done')
  uploadDoneOpen(@Query('id') qid?: string, @Body() body?: { id?: string }): Promise<UploadDoneResponse> {
    return this.uploads.done(qid || body?.id || '');
  }

  /** K6（T1082）：skip=<seq,seq,…>（最多 64 个）是 Covey 已经取走、还没回执的，不再返回；带了 skip 的响应有 skipping: true。
   *  T188：lookback=1/true 且 after>0 时，在 state='new' 中有限回查 (after - 512, after] 之间晚提交的低序号操作（复用 skip 排除在途）。
   *  响应同 upsert 带 contract（T1165）和 v92 的 web_rev、web_build、stale_tabs */
  @Get('inbox')
  inbox(
    @Res({ passthrough: true }) res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('wait') wait?: string,
    @Query('skip') skip?: string,
    @Query('lookback') lookback?: string,
  ): Promise<InboxResponse> {
    const a: number = Number(after ?? 0) || 0;
    const l: number = Math.min(Math.max(Number(limit ?? 100) || 100, 1), 500);
    // wait（秒，可选，≤10）：没有新操作时挂着等；Covey 断开了就不再等（响应还没发出就 close，是连接断了）
    let closed = false;
    res.once('close', () => { closed = true; });
    const skips: number[] | null = skip === undefined ? null : parseSkip(String(skip), INBOX_SKIP_MAX);
    const useLookback: boolean = lookback === '1' || lookback === 'true';
    return timed(res, async () => ({ ...(await this.svc.inbox(a, l, wait === undefined ? null : waitSeconds(wait, INBOX_WAIT_MAX) * 1000, () => closed, skips, '', useLookback)), contract: CONTRACT_VERSION, ...pageVersion() }));
  }

  /** K5（T1082）：items（可选，≤10 条、≤256 KB）先写进库再记回执 */
  @Post('ack')
  ack(@Req() req: Request, @Res({ passthrough: true }) res: Response, @Body() body: SyncAckRequest): Promise<SyncAckResponse> {
    forgetBody(req);
    return timed(res, () => this.svc.ack(body, ''));
  }

  /** 主节点只读查询：已同步的副节点列表与最近同步时间（绝不挂在 /openapi/node/:node/*） */
  @Get('nodes')
  async nodes(): Promise<OpenPeerNodesResponse> {
    return { nodes: await this.query.nodes() };
  }

  /** 主节点只读查询：按副节点机器名查话题列表与状态摘要 */
  @Get('peers/topics')
  async peerTopics(
    @Query('node') node?: string,
    @Query('q') q?: string,
    @Query('number') numberRaw?: string,
    @Query('limit') limit?: string,
  ): Promise<OpenPeerTopicsResponse> {
    const target: string = mustNode(node ?? '');
    const snap = (await this.query.snapshotFor(null, { node: target })) as SnapshotResponse;
    let filtered: SnapshotTopic[] = snap.topics ?? [];
    if (numberRaw !== undefined && numberRaw.trim() !== '') {
      const parsed: number = Number(numberRaw.trim().replace(/^[tT]/u, ''));
      if (!Number.isInteger(parsed) || parsed <= 0) throw new BadRequestException('number 必须是正整数');
      filtered = filtered.filter((t) => t.number === parsed);
    }
    const needle: string = (q ?? '').trim().toLowerCase();
    if (needle) filtered = filtered.filter((t) => matchesTopicQuery(t, needle));
    const cap: number = clampInt(limit, 50, 1, 200);
    return {
      node: target,
      synced_at: snap.synced_at,
      total: filtered.length,
      truncated: filtered.length > cap,
      topics: filtered.slice(0, cap),
      questions: snap.questions ?? [],
    };
  }

  /** 主节点只读查询：查指定副节点话题的轮次正文与状态（核验确属副节点，防止反读主节点） */
  @Get('peers/topics/:key/turns')
  async peerTopicTurns(
    @Param('key') key: string,
    @Query('node') node?: string,
    @Query('after') after?: string,
    @Query('since') since?: string,
  ): Promise<OpenPeerTurnsResponse> {
    const expected: string = node?.trim() ? mustNode(node) : '';
    const afterNum: number | null = after !== undefined && after !== '' && Number.isFinite(Number(after)) ? Number(after) : null;
    const res = await this.query.turns(key, afterNum, since ?? null);
    const ownerNode: string = (res.topic.node ?? '').trim();
    if (!ownerNode) throw new ForbiddenException('只能查询副节点的话题');
    if (expected && ownerNode !== expected) throw new ForbiddenException('该话题不属于指定副节点');
    const [syncedAt, totalTurns] = await Promise.all([this.query.syncedAt(ownerNode), this.query.countTurns(key)]);
    return {
      ...res,
      node: ownerNode,
      synced_at: syncedAt,
      total_turns: totalTurns,
      turns_truncated: totalTurns > res.turns.length,
    };
  }

  /** 主节点只读查询：按副节点搜索话题与轮次 */
  @Get('peers/search')
  async peerSearch(
    @Query('node') node?: string,
    @Query('q') q?: string,
    @Query('limit') limit?: string,
  ): Promise<OpenPeerSearchResponse> {
    const target: string = mustNode(node ?? '');
    const text: string = (q ?? '').trim();
    if (!text) throw new BadRequestException('请提供搜索词 q');
    const cap: number = clampInt(limit, 20, 1, 100);
    const [hits, syncedAt] = await Promise.all([this.query.searchLegacy(text, cap, target), this.query.syncedAt(target)]);
    return { node: target, synced_at: syncedAt, q: text, hits };
  }
}

/** 多台机器共用一个后端（docs/web.md 多台机器）：副节点的 Covey 把 base_url 写成 …/openapi/node/<机器名> */
@Controller('openapi/node/:node/sync')
export class WorkbenchNodeOpenApiController {
  constructor(
    private readonly svc: WorkbenchSyncService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
    @Inject(IMAGE_BLOBS) private readonly imageBlobs: BlobPlace,
    @Inject(UPLOAD_BLOBS) private readonly uploadBlobs: BlobPlace,
  ) {}

  private limits(): SyncLimits {
    const body: number = bodyBytes();
    return {
      body_bytes: body,
      image_bytes: imageBytes(body),
      store: this.imageBlobs.mode === 'file' && this.uploadBlobs.mode === 'file' ? 'file' : 'db',
      heap_limit_mb: heapLimitMb(),
      rss_mb: rssMb(),
      mem_limit_mb: memLimitMb(),
    };
  }

  @Post('upsert')
  upsert(@Param('node') node: string, @Req() req: Request, @Res({ passthrough: true }) res: Response, @Body() body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    forgetBody(req);
    const target: string = mustNode(node);
    return timed(res, async () => ({ ...(await this.svc.upsert(body, target)), limits: this.limits(), contract: CONTRACT_VERSION, ...pageVersion() }));
  }

  @Post('image')
  image(@Param('node') node: string, @Req() req: Request, @Body() body: ImageOrBatchUploadRequest): Promise<ImageOrBatchUploadResponse> {
    mustNode(node);
    forgetBody(req);
    if (body && typeof body === 'object' && Array.isArray((body as ImageBatchUploadRequest).items)) {
      return this.images.uploadBatch(body as ImageBatchUploadRequest);
    }
    return this.images.upload(body as ImageUploadRequest);
  }

  @Post('images/batch')
  imageBatch(@Param('node') node: string, @Req() req: Request, @Body() body: ImageBatchUploadRequest): Promise<ImageBatchUploadResponse> {
    mustNode(node);
    forgetBody(req);
    return this.images.uploadBatch(body);
  }

  @Post('images/have')
  async have(@Param('node') node: string, @Body() body: ImageHaveRequest): Promise<ImageHaveResponse> {
    mustNode(node);
    return { ...(await this.images.have(body)), limits: this.limits() };
  }

  @Get('upload')
  upload(@Param('node') node: string, @Query('id') id?: string): Promise<OpenUploadInfo> {
    mustNode(node);
    return this.uploads.info(id ?? '');
  }

  @Get('upload/part')
  uploadPart(@Param('node') node: string, @Req() req: Request, @Res() res: Response, @Query('id') id?: string, @Query('n') n?: string): Promise<void> {
    mustNode(node);
    return respond<OpenUploadPart>(req, res, () => this.uploads.getPart(id ?? '', Number(n ?? -1)));
  }

  @Get('inbox')
  inbox(
    @Param('node') node: string,
    @Res({ passthrough: true }) res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('wait') wait?: string,
    @Query('skip') skip?: string,
    @Query('lookback') lookback?: string,
  ): Promise<InboxResponse> {
    const target: string = mustNode(node);
    const a: number = Number(after ?? 0) || 0;
    const l: number = Math.min(Math.max(Number(limit ?? 100) || 100, 1), 500);
    let closed = false;
    res.once('close', () => { closed = true; });
    const skips: number[] | null = skip === undefined ? null : parseSkip(String(skip), INBOX_SKIP_MAX);
    const useLookback: boolean = lookback === '1' || lookback === 'true';
    return timed(res, async () => ({ ...(await this.svc.inbox(a, l, wait === undefined ? null : waitSeconds(wait, INBOX_WAIT_MAX) * 1000, () => closed, skips, target, useLookback)), contract: CONTRACT_VERSION, ...pageVersion() }));
  }

  @Post('ack')
  ack(@Param('node') node: string, @Req() req: Request, @Res({ passthrough: true }) res: Response, @Body() body: SyncAckRequest): Promise<SyncAckResponse> {
    forgetBody(req);
    const target: string = mustNode(node);
    return timed(res, () => this.svc.ack(body, target));
  }
}
