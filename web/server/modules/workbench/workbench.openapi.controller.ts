import { BadRequestException, Body, Controller, ForbiddenException, Get, Param, Post, Query, Res } from '@nestjs/common';
import type { Response } from 'express';
import type {
  ImageHaveRequest,
  ImageHaveResponse,
  ImageUploadRequest,
  InboxResponse,
  OpenPeerNodesResponse,
  OpenPeerSearchResponse,
  OpenPeerTopicsResponse,
  OpenPeerTurnsResponse,
  OpenUploadInfo,
  OpenUploadPart,
  SnapshotTopic,
  SyncAckRequest,
  SyncAckResponse,
  SyncUpsertRequest,
  SyncUpsertResponse,
  TurnLiveRequest,
  TurnLiveResponse,
} from '@shared/api.interface';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchLiveService } from './workbench.live.service';
import { WorkbenchQueryService } from './workbench.query.service';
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
    topic.workspace ?? '',
    topic.latest,
    topic.gist?.essence ?? '',
    topic.gist?.goal ?? '',
  ]
    .join('\n')
    .toLowerCase();
  return hay.includes(needle);
}

/** 主节点（Covey 的 base_url 是 …/openapi） */
@Controller('openapi/sync')
export class WorkbenchOpenApiController {
  constructor(
    private readonly svc: WorkbenchSyncService,
    private readonly query: WorkbenchQueryService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
    private readonly live: WorkbenchLiveService,
  ) {}

  @Post('upsert')
  upsert(@Body() body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    return this.svc.upsert(body);
  }

  /** v63 Wave 3：活跃轮次流式增量直推（支持 gzip，向后兼容旧版 Bridge） */
  @Post('turn-live')
  turnLive(@Body() body: TurnLiveRequest): Promise<TurnLiveResponse> {
    return this.live.ingest(body, '');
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
    return this.svc.ack(body, '');
  }

  /** 主节点只读查询：已同步的副节点列表与最近同步时间（绝不挂在 /openapi/node/:node/*） */
  @Get('nodes')
  async nodes(): Promise<OpenPeerNodesResponse> {
    return { nodes: await this.query.nodes() };
  }

  /** 主节点只读查询：按副节点机器名查话题列表与状态摘要（支持 number 精确按 T 号查找，不受 200 条截断限制） */
  @Get('peers/topics')
  async peerTopics(
    @Query('node') node?: string,
    @Query('q') q?: string,
    @Query('number') numberRaw?: string,
    @Query('limit') limit?: string,
  ): Promise<OpenPeerTopicsResponse> {
    const target: string = mustNode(node ?? '');
    const snap = await this.query.snapshot(target);
    let filtered: SnapshotTopic[] = snap.topics;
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
      questions: snap.questions,
    };
  }

  /** 主节点只读查询：查指定副节点话题的轮次正文与状态（核验确属副节点/指定副节点，防止反读主节点） */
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
    const [hits, syncedAt] = await Promise.all([this.query.search(text, cap, target), this.query.syncedAt(target)]);
    return { node: target, synced_at: syncedAt, q: text, hits };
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
    private readonly live: WorkbenchLiveService,
  ) {}

  @Post('upsert')
  upsert(@Param('node') node: string, @Body() body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    return this.svc.upsert(body, mustNode(node));
  }

  @Post('turn-live')
  turnLive(@Param('node') node: string, @Body() body: TurnLiveRequest): Promise<TurnLiveResponse> {
    return this.live.ingest(body, mustNode(node));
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
    return this.svc.ack(body, mustNode(node));
  }
}
