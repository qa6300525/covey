import { BadRequestException, Body, ConflictException, Controller, ForbiddenException, Get, NotFoundException, Param, Post, Query, Req, Res } from '@nestjs/common';
import type { Request, Response } from 'express';
import { NeedLogin } from '@lark-apaas/fullstack-nestjs-core';
import {
  ROOM_LIMIT_MAX,
  type ArchiveTopicRequest,
  type ArchiveTopicResponse,
  type RenameTopicRequest,
  type RenameTopicResponse,
  type LocateResponse,
  type OutboxRequest,
  type OutboxResponse,
  type OutboxStatus,
  type ReportResponse,
  type SearchHit,
  type SettingsResponse,
  type TidyResponse,
  type StatsResponse,
  type UsageResponse,
  type SnapshotResponse,
  type SubagentDetailResponse,
  type TopicByNumberResponse,
  type TurnsResponse,
  type RoomResponse,
  type UploadDoneResponse,
  type UploadPartRequest,
  type UploadStartRequest,
  type UploadStartResponse,
} from '@shared/api.interface';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchExecService } from './workbench.exec.service';
import { WorkbenchLiveService } from './workbench.live.service';
import { WorkbenchQueryService } from './workbench.query.service';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { servedBuild, stampBuild } from './workbench.webbuild';
import { WEB_BUILD_HEADER, staleRefusal } from '@shared/webBuild';
import { intParam, NODE_HEADER, nodeName, numParam } from './workbench.util';

/** 主人的妙搭 user_id 放环境变量 COVEY_OWNER_USER_ID；没配就谁都不放行 */
function mustBeOwner(req: Request): void {
  const owner: string = process.env.COVEY_OWNER_USER_ID ?? '';
  const uid: string = String(req.userContext?.userId ?? '');
  if (!owner || uid !== owner) throw new ForbiddenException('只有主人能用');
}

/** 页面读哪台机器的数据（请求头 x-covey-node，docs/web.md 多台机器）；没带是主节点 '' */
function nodeOf(req: Request): string {
  const node: string | null = nodeName(req.headers?.[NODE_HEADER]);
  if (node === null) throw new BadRequestException('x-covey-node 不合法');
  return node;
}

/** 把服务端耗时放进 Server-Timing，浏览器的 performance 条目里能读到 */
async function timed<T>(res: Response, fn: () => Promise<T>): Promise<T> {
  const t0: bigint = process.hrtime.bigint();
  try {
    return await fn();
  } finally {
    res.setHeader('Server-Timing', `app;dur=${(Number(process.hrtime.bigint() - t0) / 1e6).toFixed(1)}`);
  }
}

@Controller('api')
@NeedLogin()
export class WorkbenchController {
  constructor(
    private readonly svc: WorkbenchQueryService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
    private readonly exec: WorkbenchExecService,
    private readonly live: WorkbenchLiveService,
  ) {}

  /** 当前登录的人：页面左下角头像用。没有名字就是 null，页面画中性图标。
   * peers：所有推过数据的副节点（按最近同步时间降序），url 写成 node:<机器名>，页面读它时带 x-covey-node；
   * peer：保留首台（向后兼容旧前端） */
  @Get('me')
  async me(
    @Req() req: Request,
  ): Promise<{
    name: string | null;
    peer?: { label: string; url: string; last_sync?: string };
    peers?: { label: string; url: string; last_sync?: string }[];
  }> {
    mustBeOwner(req);
    const name: string = String(req.userContext?.userName ?? '').trim();
    const nodes = await this.svc.nodes();
    const peers = nodes.map((n) => ({
      label: n.label,
      url: `node:${n.node}`,
      ...(n.at ? { last_sync: n.at } : {}),
    }));
    return peers.length ? { name: name || null, peer: peers[0], peers } : { name: name || null };
  }

  /** v7：设置页的快照；Covey 还没推过就是 null */
  @Get('settings')
  async settings(@Req() req: Request): Promise<SettingsResponse | null> {
    mustBeOwner(req);
    const settings = await this.svc.settings(nodeOf(req));
    const workspaces = settings?.data.launch?.workspaces;
    if (workspaces?.some((w) => w.exec_node)) {
      const online = await this.onlineExecutors();
      for (const w of workspaces) {
        if (w.exec_node) w.exec_online = online.has(w.exec_node);
      }
    }
    return settings;
  }

  private async onlineExecutors(): Promise<Set<string>> {
    const { nodes } = await this.exec.listNodes();
    return new Set(nodes.filter((n) => n.online).map((n) => n.node));
  }

  /** v16：整理专项的建议；Covey 还没推过就是 null */
  @Get('tidy')
  tidy(@Req() req: Request): Promise<TidyResponse | null> {
    mustBeOwner(req);
    return this.svc.tidy();
  }

  @Get('snapshot')
  async snapshot(@Req() req: Request, @Res({ passthrough: true }) res: Response): Promise<SnapshotResponse | undefined> {
    mustBeOwner(req);
    const node: string = nodeOf(req);
    // 这一版网页的构建时刻：页面每几秒取一次快照，拿它认出自己是不是发版前打开、没刷新的旧页面（shared/webBuild.ts）
    stampBuild(res);
    return timed(res, async () => {
      res.setHeader('Cache-Control', 'private, no-cache');
      const buildStamp: string = String(servedBuild());
      const inm: string = typeof req.headers['if-none-match'] === 'string' ? req.headers['if-none-match'] : '';
      if (inm) {
        const etag: string = await this.svc.snapshotEtag(node, buildStamp);
        res.setHeader('ETag', etag);
        if (inm === etag || inm.split(',').some((t) => t.trim() === etag || t.trim() === '*')) {
          res.status(304);
          return undefined;
        }
        return this.svc.snapshot(node);
      }
      const [etag, snap] = await Promise.all([
        this.svc.snapshotEtag(node, buildStamp),
        this.svc.snapshot(node),
      ]);
      res.setHeader('ETag', etag);
      return snap;
    });
  }

  @Get('topics/by-number/:number')
  topicByNumber(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Param('number') raw: string,
  ): Promise<TopicByNumberResponse> {
    mustBeOwner(req);
    const clean: string = String(raw ?? '').trim();
    if (!/^[1-9]\d{0,5}$/u.test(clean)) throw new BadRequestException('话题号应为 1..999999 的正整数');
    const node: string = nodeOf(req);
    return timed(res, () => this.svc.topicByNumber(Number(clean), node));
  }

  @Get('topics/:key/turns')
  turns(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Param('key') key: string,
    @Query('after') after?: string,
    @Query('since') since?: string,
    @Query('live_only') liveOnly?: string,
  ): Promise<TurnsResponse> {
    mustBeOwner(req);
    const n: number = after === undefined || after === '' ? NaN : Number(after);
    const isLiveOnly: boolean = liveOnly === '1' || liveOnly === 'true';
    return timed(res, () => this.svc.turns(key, Number.isFinite(n) ? n : null, since ? String(since) : null, isLiveOnly));
  }

  /** v63 Wave 3：话题活跃轮次 SSE 直推（15s 心跳 + 55-120s 自动 reconnect + 跨 Pod PG NOTIFY 扇出） */
  @Get('topics/:key/stream')
  streamTopic(
    @Req() req: Request,
    @Res() res: Response,
    @Param('key') key: string,
    @Query('turn_seq') turnSeqRaw?: string,
    @Query('last_live_seq') lastLiveSeqRaw?: string,
  ): void {
    mustBeOwner(req);
    const headerId = typeof req.headers['last-event-id'] === 'string' ? req.headers['last-event-id'].trim() : '';
    let turnSeq: number | null = turnSeqRaw !== undefined && turnSeqRaw !== '' && Number.isFinite(Number(turnSeqRaw)) ? Number(turnSeqRaw) : null;
    let lastLiveSeq: number | null = lastLiveSeqRaw !== undefined && lastLiveSeqRaw !== '' && Number.isFinite(Number(lastLiveSeqRaw)) ? Number(lastLiveSeqRaw) : null;
    if (headerId && headerId.includes(':')) {
      const [ts, ls] = headerId.split(':');
      if (turnSeq === null && Number.isFinite(Number(ts))) turnSeq = Number(ts);
      if (lastLiveSeq === null && Number.isFinite(Number(ls))) lastLiveSeq = Number(ls);
    }
    this.live.subscribe(key, res, { turnSeq, lastLiveSeq });
  }

  @Get('subagents/:threadId')
  subagent(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Param('threadId') threadId: string,
  ): Promise<SubagentDetailResponse> {
    mustBeOwner(req);
    return timed(res, () => this.svc.subagent(threadId));
  }

  @Post('topics/:key/archive')
  archiveTopic(
    @Req() req: Request,
    @Param('key') key: string,
    @Body() body: ArchiveTopicRequest,
  ): Promise<ArchiveTopicResponse> {
    mustBeOwner(req);
    return this.svc.setTopicArchived(key, body?.archived !== false, typeof body?.why === 'string' ? body.why : '');
  }

  @Post('topics/:key/title')
  renameTopic(
    @Req() req: Request,
    @Param('key') key: string,
    @Body() body: RenameTopicRequest,
  ): Promise<RenameTopicResponse> {
    mustBeOwner(req);
    return this.svc.setTopicTitle(key, body?.title ?? '');
  }

  /** K3（T1082）：不带 after 时 limit（1..200）按一条时间线取最新几条、before（秒）往前翻，响应带 has_more。
   * project（T1144）：专项页的负责人对话，只取这个专项的那部分（增量和分页都是） */
  @Get('room')
  room(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('before') before?: string,
    @Query('project') project?: string,
  ): Promise<RoomResponse> {
    mustBeOwner(req);
    const b: number | null = numParam(before);
    const page = { limit: intParam(limit, 1, ROOM_LIMIT_MAX), before: b !== null && b >= 0 && b < 1e11 ? b : null };
    if (project !== undefined && (typeof project !== 'string' || !project || project.length > 128)) throw new BadRequestException('project 不对');
    return timed(res, () => this.svc.room(after ? String(after) : null, page, project ?? null));
  }

  @Get('stats')
  stats(@Req() req: Request, @Res({ passthrough: true }) res: Response): Promise<StatsResponse> {
    mustBeOwner(req);
    const node: string = nodeOf(req);
    return timed(res, () => this.svc.stats(node));
  }

  /** v26：用量页的按天用量；Covey 还没推过是 null */
  @Get('usage')
  usage(@Req() req: Request): Promise<UsageResponse | null> {
    mustBeOwner(req);
    return this.svc.usage();
  }

  @Get('projects/:key/progress')
  projectProgress(@Req() req: Request, @Res({ passthrough: true }) res: Response, @Param('key') key: string): Promise<import('@shared/projectProgress').ProgressResponse> {
    mustBeOwner(req);
    return timed(res, () => this.svc.projectProgress(key));
  }

  @Get('projects/:key/report')
  report(@Req() req: Request, @Res({ passthrough: true }) res: Response, @Param('key') key: string): Promise<ReportResponse> {
    mustBeOwner(req);
    return timed(res, () => this.svc.report(key));
  }

  @Get('search')
  search(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Query('q') q?: string,
    @Query('limit') limit?: string,
  ): Promise<SearchHit[]> {
    mustBeOwner(req);
    const node: string = nodeOf(req);
    return timed(res, () => this.svc.search(q ?? '', Number(limit) || 30, node));
  }

  /** v31：记忆的“查看原文”：那道题或那条消息在哪个话题的哪一轮 */
  @Get('locate')
  locate(@Req() req: Request, @Query('message_id') messageId?: string, @Query('question') question?: string): Promise<LocateResponse> {
    mustBeOwner(req);
    const mid: string = String(messageId ?? '').slice(0, 160);
    const q: string = String(question ?? '').slice(0, 160);
    if (!mid && !q) throw new NotFoundException('要 message_id 或 question');
    return this.svc.locate(mid, q);
  }

  /** v19：一轮的图片。只有主人；浏览器只在本机缓存（private），id 是内容哈希所以不变（immutable）；没有或过期了 404 */
  @Get('images/:id')
  async image(@Req() req: Request, @Res() res: Response, @Param('id') id: string, @Query('v') v?: string): Promise<void> {
    mustBeOwner(req);
    const found = await this.images.get(id, v === 'full' ? 'full' : 'thumb');
    if (!found) throw new NotFoundException('图片已过期或不存在');
    res.setHeader('Content-Type', found.mime);
    res.setHeader('Content-Length', String(found.data.length));
    res.setHeader('Cache-Control', 'private, max-age=604800, immutable');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('Content-Security-Policy', "default-src 'none'; sandbox");
    res.setHeader('Content-Disposition', 'inline');
    res.end(found.data);
  }

  /** v20：输入框附件，先开一个上传 */
  @Post('uploads')
  uploadStart(@Req() req: Request, @Body() body: UploadStartRequest): Promise<UploadStartResponse> {
    mustBeOwner(req);
    return this.uploads.start(body);
  }

  /** v20：传第 n 段（原始字节 ≤ 512 KiB，base64） */
  @Post('uploads/:id/parts')
  uploadPart(@Req() req: Request, @Param('id') id: string, @Body() body: UploadPartRequest): Promise<{ ok: true }> {
    mustBeOwner(req);
    return this.uploads.part(id, body);
  }

  /** v20：段齐了，收尾 */
  @Post('uploads/:id/done')
  uploadDone(@Req() req: Request, @Param('id') id: string): Promise<UploadDoneResponse> {
    mustBeOwner(req);
    return this.uploads.done(id);
  }

  @Get('outbox/:opId')
  outboxStatus(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Param('opId') opId: string,
    @Query('wait_ms') waitMs?: string,
  ): Promise<OutboxStatus> {
    mustBeOwner(req);
    const w: number = Number(waitMs ?? 0) || 0;
    if (w <= 0) return this.svc.outboxStatus(opId);
    const ctrl = new AbortController();
    res.once('close', () => {
      if (!res.writableEnded) ctrl.abort();
    });
    return this.svc.outboxStatus(opId, w, ctrl.signal);
  }

  @Post('outbox')
  async outbox(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Body() body: OutboxRequest,
    @Query('wait_ms') waitMs?: string,
  ): Promise<OutboxResponse> {
    mustBeOwner(req);
    stampBuild(res);
    // 没刷新的旧页面发来的话不收：它按旧的规则算交给谁，修过的串台会再出现（12-01 飞书工作台标签开了一整天，对负责人说的话又交给了管家）
    const stale: string = body?.kind === 'say' ? staleRefusal(req.headers[WEB_BUILD_HEADER.toLowerCase()], servedBuild()) : '';
    if (stale) throw new ConflictException(stale);
    const node: string = nodeOf(req);
    if (body.kind === 'launch') {
      const launch = (await this.svc.settings(node))?.data.launch;
      const target = launch?.workspaces.find((w) => w.name === body.payload.workspace)?.exec_node;
      if (target && !(await this.onlineExecutors()).has(target)) {
        throw new ConflictException(`远端 · ${target} 已离线，请启动执行端后再发送`);
      }
    }
    const w: number = Number(waitMs ?? 0) || 0;
    if (w <= 0) return this.svc.addOutbox(body, 0, undefined, node);
    const ctrl = new AbortController();
    res.once('close', () => {
      if (!res.writableEnded) ctrl.abort();
    });
    return this.svc.addOutbox(body, w, ctrl.signal, node);
  }
}
