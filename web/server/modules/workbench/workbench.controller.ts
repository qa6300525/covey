import { BadRequestException, Body, ConflictException, Controller, ForbiddenException, Get, GoneException, NotFoundException, Param, Post, Put, Query, Req, Res, ServiceUnavailableException } from '@nestjs/common';
import type { Request, Response } from 'express';
import { NeedLogin } from '@lark-apaas/fullstack-nestjs-core';
import type {
  LocateResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  PluginDetailResponse,
  PluginDirtyResponse,
  PluginIndexResponse,
  ProjectDetailResponse,
  ReportResponse,
  RoomReadRequest,
  RoomReadResponse,
  RoomRoleFilter,
  RoomScopeKind,
  SearchHit,
  SearchResult,
  SettingsResponse,
  StepsFetchResult,
  TidyResponse,
  TopicLedgerResponse,
  StatsResponse,
  UsageDetailResponse,
  UsageReportResponse,
  HomeFilesResponse,
  UsageResponse,
  UploadDoneResponse,
  UploadPartRequest,
  UploadStartRequest,
  UploadStartResponse,
  MainMemoryResponse,
  UpgradeResponse,
  QuotaResponse,
  SchedulesResponse,
  BrowserResponse,
  MemoryKeyResponse,
} from '@shared/api.interface';
import { MEMORY_KEY_RE, PLUGIN_ID_RE, ROOM_LIMIT_MAX, ROOM_ROLES, ROOM_SCOPES, TURNS_LIMIT_MAX } from '@shared/api.interface';
import { contentDisposition, inlineMediaMime, parseByteRange, planPartSlices, type ByteRange, type PartSlice } from './workbench.download';
import { memory } from './workbench.guard';
import { WorkbenchExecService } from './workbench.exec.service';
import { WorkbenchImagesService } from './workbench.images.service';
import { imageTiming } from './workbench.images.read';
import { isPluginHeavyReadAction, isPluginReadAction } from './workbench.plugins';
import { WorkbenchQueryService } from './workbench.query.service';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { waitSeconds } from './workbench.wake';
import { forgetBody, respond, timed } from './workbench.respond';
import { noteTab, servedBuild, stampBuild } from './workbench.webbuild';
import { WEB_BUILD_HEADER, staleRefusal } from '@shared/webBuild';
import { intParam, NODE_HEADER, nodeName, numParam, str } from './workbench.util';

/** 页面问回执最多挂多久（秒） */
const OUTBOX_WAIT_MAX = 8;
/** 插件工作台脏通知长轮询最多挂多久（秒） */
const PLUGIN_DIRTY_WAIT_MAX = 15;

/** 用户的妙搭 user_id 放环境变量 COVEY_OWNER_USER_ID；没配就谁都不放行 */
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

/** 查询参数是 1、true 算开 */
const flag = (v: unknown): boolean => v === '1' || v === 'true';

/*
 * 大响应（快照、轮次、大厅、统计、专项报告、用量明细、主目录文件）不 return 给 Nest：workbench.respond.ts 的 respond 序列化一次、
 * res.end 写出，平台日志拦截器拿到的是 undefined，不再把几 MB 的返回值整个 JSON.stringify 一遍（T1082）。
 * 响应头 Server-Timing 带 gate（库查询排队）、db（跑库）、app（整个处理）三段；内容不带“此刻”的几个给弱 ETag，没变回 304。
 */

@Controller('api')
@NeedLogin()
export class WorkbenchController {
  constructor(
    private readonly svc: WorkbenchQueryService,
    private readonly images: WorkbenchImagesService,
    private readonly uploads: WorkbenchUploadsService,
    private readonly exec: WorkbenchExecService,
  ) {}

  private async onlineExecutors(): Promise<Set<string>> {
    const { nodes } = await this.exec.listNodes();
    return new Set(nodes.filter((n) => n.online).map((n) => n.node));
  }

  /** 当前登录的人：页面左下角头像用。没有名字就是 null，页面画中性图标。
   *  id（T992）：登录身份的编号，页面只拿它算哈希、给首屏本地快照的键分身份（cv/snapCache.ts）；旧服务端没有，页面就只认名字 */
  @Get('me')
  async me(
    @Req() req: Request,
  ): Promise<{
    name: string | null;
    id?: string;
    peer?: { label: string; url: string; last_sync?: string };
    peers?: { label: string; url: string; last_sync?: string }[];
  }> {
    mustBeOwner(req);
    const name: string = String(req.userContext?.userName ?? '').trim();
    const id: string = String(req.userContext?.userId ?? '').trim();
    const nodes = await this.svc.nodes();
    const peers = nodes.map((n) => ({
      label: n.label,
      url: `node:${n.node}`,
      ...(n.at ? { last_sync: n.at } : {}),
    }));
    return {
      name: name || null,
      ...(id ? { id } : {}),
      ...(peers.length ? { peer: peers[0], peers } : {}),
    };
  }

  /** v7：设置页的快照；Covey 还没推过就是 null */
  @Get('settings')
  settings(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    const node: string = nodeOf(req);
    return respond<SettingsResponse | null>(
      req,
      res,
      async () => {
        const settings = await this.svc.settings(node);
        const workspaces = settings?.data.launch?.workspaces;
        if (workspaces?.some((w) => w.exec_node)) {
          const online = await this.onlineExecutors();
          for (const w of workspaces) {
            if (w.exec_node) w.exec_online = online.has(w.exec_node);
          }
        }
        return settings;
      },
      { etag: true },
    );
  }

  /** v52：主目录的文件（AGENTS.md 全文和自己的约定、快照、操作记录、仓库 AGENTS.md 的预览）；Covey 还没推过就是 null。
   *  工作空间页打开时才取；设置快照的 home 块只有元数据 */
  @Get('home-files')
  homeFiles(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<HomeFilesResponse | null>(req, res, () => this.svc.homeFiles(), { etag: true });
  }

  /** v37：主记忆（全局和各工作区的原则、知识条目、候选）；Covey 还没推过就是 null。
   *  v43：带 ?key=memory:index（或 MEMORY_KEY_RE 认的别的 memory:* 键）取记忆中心那一键，没推过是 null；不认的键 400 */
  @Get('memory')
  memory(@Req() req: Request, @Res() res: Response, @Query('key') key?: string): Promise<void> {
    mustBeOwner(req);
    if (key === undefined || key === '') {
      return respond<MainMemoryResponse | null>(req, res, () => this.svc.memory(), { etag: true });
    }
    const k: string = String(key);
    if (!MEMORY_KEY_RE.test(k)) throw new BadRequestException('key 要是 memory:* 记忆键（memory:index、memory:global、memory:p:<专项 id>…）');
    return respond<MemoryKeyResponse | null>(req, res, () => this.svc.memoryKey(k), { etag: true });
  }

  /** v39：版本与更新（现网和最新的 release、更新内容、上次升级的结果）；Covey 没推过就是 null */
  @Get('upgrade')
  upgrade(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UpgradeResponse | null>(req, res, () => this.svc.upgrade(), { etag: true });
  }

  /** v42：账号与额度（每个来源的号、两个窗口的剩余和时刻）；Covey 没推过就是 null */
  @Get('quota')
  quota(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<QuotaResponse | null>(req, res, () => this.svc.quota(), { etag: true });
  }

  /** v48：周期任务（规则、交给谁、下一次、最近几次）；Covey 没推过就是 null */
  @Get('schedules')
  schedules(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<SchedulesResponse | null>(req, res, () => this.svc.schedules(), { etag: true });
  }

  /** v94：网页签（常驻浏览器的页面、驾驶权四态、直连实时通道的端口和一次性令牌、看进度的最新一帧）；Covey 没推过就是 null */
  @Get('browser')
  browser(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<BrowserResponse | null>(req, res, () => this.svc.browser(), { etag: true });
  }

  /** v80：插件中心全局紧凑索引（sync_state plugin:index），带弱 ETag/304 并经 respond 绕过日志拦截器 */
  @Get('plugins/index')
  pluginsIndex(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<PluginIndexResponse | null>(req, res, () => this.svc.pluginsIndex(), { etag: true });
  }

  /** 插件工作台脏通知长轮询（GET /api/plugins/dirty?wait=15&since=<rev>）：内存吃紧时自动降级短回 */
  @Get('plugins/dirty')
  pluginsDirty(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Query('wait') wait?: string,
    @Query('since') since?: string,
  ): Promise<PluginDirtyResponse> {
    mustBeOwner(req);
    res.setHeader('Cache-Control', 'no-store');
    let closed = false;
    res.once('close', () => { closed = true; });
    const sinceStr: string = typeof since === 'string' ? since.slice(0, 512) : '';
    return this.svc.pluginsDirty(sinceStr, waitSeconds(wait, PLUGIN_DIRTY_WAIT_MAX) * 1000, () => closed);
  }

  /** v80：单插件 5 段式详情（sync_state plugin:item:<id>），经 PLUGIN_ID_RE 校验并带弱 ETag/304 */
  @Get('plugins/:id')
  pluginDetail(@Req() req: Request, @Res() res: Response, @Param('id') id: string): Promise<void> {
    mustBeOwner(req);
    if (!PLUGIN_ID_RE.test(id)) throw new BadRequestException('插件 id 不合法');
    return respond<PluginDetailResponse | null>(req, res, () => this.svc.pluginDetail(id), { etag: true });
  }

  /** v16：整理专项的建议；Covey 还没推过就是 null */
  @Get('tidy')
  tidy(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<TidyResponse | null>(req, res, () => this.svc.tidy(), { etag: true });
  }

  /** v98：编号总账：从 T1 到最新号每个号去了哪一行，只有个数；Covey 还没推过就是 null */
  @Get('ledger')
  ledger(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<TopicLedgerResponse>(req, res, () => this.svc.ledger(), { etag: true });
  }

  /** K1（T1082）：pinc=1（和 since 一起）专项也只回改过的；compact=1 专项不带 memory、library（K1b 给条数）；rev=<data_rev> 没变只回 unchanged；
   *  K7（二期）：khash、qhash 是上一份的 keys_hash、questions_hash，带 since 且对上了不发 keys、questions。都可不带 */
  @Get('snapshot')
  snapshot(
    @Req() req: Request,
    @Res() res: Response,
    @Query('since') since?: string,
    @Query('pinc') pinc?: string,
    @Query('compact') compact?: string,
    @Query('rev') rev?: string,
    @Query('khash') khash?: string,
    @Query('qhash') qhash?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const hash = (v: unknown): string | null => (typeof v === 'string' && /^[0-9a-f]{1,64}$/u.test(v) ? v : null);
    const node: string = nodeOf(req);
    const opts = { pinc: flag(pinc), compact: flag(compact), rev: typeof rev === 'string' ? rev.slice(0, 64) : null, khash: hash(khash), qhash: hash(qhash), node };
    // 这一版网页的构建时刻：页面每几秒取一次快照，拿它认出自己是不是发版前打开、没刷新的旧页面（shared/webBuild.ts）；
    // 页面也带来自己的构建时刻，记下还在用的旧构建标签页，Covey 从 /sync 的应答里知道（v92，workbench.webbuild.ts noteTab）
    stampBuild(res);
    noteTab(req.headers[WEB_BUILD_HEADER.toLowerCase()]);
    return respond(req, res, () => this.svc.snapshotFor(since ? String(since) : null, opts));
  }

  /** K2（T1082）：不带 after 时 limit（1..200）取最近几轮、before（seq）往前翻，响应带 has_more */
  @Get('topics/:key/turns')
  turns(
    @Req() req: Request,
    @Res() res: Response,
    @Param('key') key: string,
    @Query('after') after?: string,
    @Query('since') since?: string,
    @Query('limit') limit?: string,
    @Query('before') before?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const n: number = after === undefined || after === '' ? NaN : Number(after);
    // before 越界（seq 是 integer）当没带，不让库报错成 500
    const page = { limit: intParam(limit, 1, TURNS_LIMIT_MAX), before: intParam(before, 0, 2147483647) };
    return respond(req, res, () => this.svc.turns(key, Number.isFinite(n) ? n : null, since ? String(since) : null, page));
  }

  /** 单轮执行步骤与进展说明按需直查（大厅已完成轮次折叠后展开时按主键读库） */
  @Get('turns/:key/steps')
  turnSteps(@Req() req: Request, @Res() res: Response, @Param('key') key: string): Promise<void> {
    mustBeOwner(req);
    if (!key || key.length > 160) throw new BadRequestException('turn key 不合法');
    return respond<StepsFetchResult>(req, res, () => this.svc.turnSteps(key), { etag: true });
  }

  /** 分房时间线查询（数据约定 v83）：scope=butler|lead|activity，兼容未传 scope 的旧客户端（# compat(v83)） */
  @Get('room')
  room(
    @Req() req: Request,
    @Res() res: Response,
    @Query('after') after?: string,
    @Query('limit') limit?: string,
    @Query('before') before?: string,
    @Query('project') project?: string,
    @Query('scope') scope?: string,
    @Query('role') role?: string,
    @Query('unread_only') unreadOnly?: string,
  ): Promise<void> {
    mustBeOwner(req);
    // before 是秒，限在 0 到 1e11（公元 5000 年）之间，越界当没带
    const b: number | null = numParam(before);
    const page = { limit: intParam(limit, 1, ROOM_LIMIT_MAX), before: b !== null && b >= 0 && b < 1e11 ? b : null };
    if (project !== undefined && (typeof project !== 'string' || !project || project.length > 128)) throw new BadRequestException('project 不对');
    let parsedScope: RoomScopeKind | undefined;
    if (scope !== undefined && scope !== '') {
      if (typeof scope !== 'string' || !(ROOM_SCOPES as readonly string[]).includes(scope)) {
        throw new BadRequestException('scope 只能是 butler、lead 或 activity');
      }
      parsedScope = scope as RoomScopeKind;
    }
    if (parsedScope === 'lead' && !project) throw new BadRequestException('scope=lead 必须传 project');
    let parsedRole: RoomRoleFilter | undefined;
    if (role !== undefined && role !== '') {
      if (typeof role !== 'string' || !(ROOM_ROLES as readonly string[]).includes(role)) {
        throw new BadRequestException('role 只能是 all、butler、lead 或 topic');
      }
      parsedRole = role as RoomRoleFilter;
    }
    const opts = {
      ...(parsedScope ? { scope: parsedScope } : {}),
      ...(parsedRole ? { role: parsedRole } : {}),
      ...(flag(unreadOnly) ? { unreadOnly: true } : {}),
    };
    return respond(req, res, () => this.svc.room(after ? String(after) : null, page, project ?? null, opts), { etag: true });
  }

  /** v83：跨端分房已读水位单调防回退写入（支持单条与最多 20 项批量） */
  @Put('room/read')
  roomRead(@Req() req: Request, @Body() body: RoomReadRequest): Promise<RoomReadResponse> {
    mustBeOwner(req);
    return this.svc.markRoomRead(body);
  }

  @Get('stats')
  stats(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    const node: string = nodeOf(req);
    return respond<StatsResponse>(req, res, () => this.svc.stats(node), { etag: true });
  }

  /** v26：用量页的按天用量；Covey 还没推过是 null */
  @Get('usage')
  usage(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UsageResponse | null>(req, res, () => this.svc.usage(), { etag: true });
  }

  /** v51：用量页的用量明细（每天按话题、按模型拆开，网页自己按选的日子加）；Covey 还没推过是 null */
  @Get('usage/detail')
  usageDetail(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UsageDetailResponse | null>(req, res, () => this.svc.usageDetail(), { etag: true });
  }

  /** v99：用量战报，六期的脱敏快照和成稿（网页工坊切周期、出图都读它）；Covey 还没推过是 null */
  @Get('usage/report')
  usageReport(@Req() req: Request, @Res() res: Response): Promise<void> {
    mustBeOwner(req);
    return respond<UsageReportResponse | null>(req, res, () => this.svc.usageReport(), { etag: true });
  }

  @Get('projects/:key/report')
  report(@Req() req: Request, @Res() res: Response, @Param('key') key: string): Promise<void> {
    mustBeOwner(req);
    return respond<ReportResponse>(req, res, () => this.svc.report(key), { etag: true });
  }

  /** v68：带 v=2 是按会话聚合的 SearchResult；不带的旧页面照旧拿平铺的 SearchHit[]。页面关掉这次请求后不再起后面的查询 */
  @Get('search')
  search(
    @Req() req: Request,
    @Res({ passthrough: true }) res: Response,
    @Query('q') q?: string,
    @Query('limit') limit?: string,
    @Query('v') v?: string,
  ): Promise<SearchHit[] | SearchResult> {
    mustBeOwner(req);
    const node: string = nodeOf(req);
    const text: string = String(q ?? '');
    if (v !== '2') return timed(res, () => this.svc.searchLegacy(text, Number(limit) || 30, node));
    let closed = false;
    res.once('close', () => { closed = true; });
    return timed(res, () => this.svc.search(text, () => closed, node));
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

  /** 专项页（记忆、文件与简报详情全量）：自己写出并附弱 ETag，平台日志拦截器不再整个序列化 */
  @Get('projects/:key')
  project(@Req() req: Request, @Res() res: Response, @Param('key') key: string): Promise<void> {
    mustBeOwner(req);
    return respond<ProjectDetailResponse>(req, res, () => this.svc.project(key), { etag: true });
  }

  /** v19：一轮的图片。只有用户；浏览器只在本机缓存（private），id 是内容哈希所以不变（immutable）。
   *  过期了 410，网页上没有 404，文件存储这会儿取不到 503（页面照这三种分别写“已过期”“没加载出来”并稍后再取）；出错的回答不缓存 */
  @Get('images/:id')
  async image(
    @Req() req: Request,
    @Res() res: Response,
    @Param('id') id: string,
    @Query('v') v?: string,
    @Query('wait') wait?: string,
  ): Promise<void> {
    mustBeOwner(req);
    const t0: bigint = process.hrtime.bigint();
    res.setHeader('Cache-Control', 'no-store');
    const want: 'thumb' | 'full' = v === 'full' ? 'full' : 'thumb';
    const waitMs: number = want === 'full' ? waitSeconds(wait, OUTBOX_WAIT_MAX) * 1000 : 0;
    let closed = false;
    if (waitMs > 0) res.once('close', () => { closed = true; });
    const found = waitMs > 0
      ? await this.images.getWait(id, want, waitMs, () => closed)
      : await this.images.get(id, want);
    if (found === 'expired') throw new GoneException('图片已过期');
    if (!found) throw new NotFoundException('网页上没有这张图');
    res.setHeader('Content-Type', found.mime);
    res.setHeader('Content-Length', String(found.data.length));
    res.setHeader('X-Image-Variant', found.variant);
    res.setHeader('Server-Timing', imageTiming(t0, found.source));
    // 请求 full 但原图尚未异步补传完、回退返回 thumb 时绝不下发 immutable 强缓存，避免浏览器锁死在缩略图
    const isFullFallback: boolean = want === 'full' && found.variant === 'thumb';
    res.setHeader('Cache-Control', isFullFallback ? 'no-store' : 'private, max-age=604800, immutable');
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
    // 一段 base64 最多几 MB：交给服务后从 req 上拿掉，平台日志拦截器不再整个序列化（T1082）
    forgetBody(req);
    return this.uploads.part(id, body);
  }

  /** v20：段齐了，收尾 */
  @Post('uploads/:id/done')
  uploadDone(@Req() req: Request, @Param('id') id: string): Promise<UploadDoneResponse> {
    mustBeOwner(req);
    return this.uploads.done(id);
  }

  /** v87：下载聊天插件推送的普通文件（强制 attachment + nosniff + sandbox 防 XSS，逐片写出避免峰值翻倍）。
   *  v93：带 inline=1、类型是能在页面里播放的语音视频（INLINE_MEDIA_MIMES）且不超过 INLINE_MEDIA_MAX_BYTES 的按内联给，
   *  支持单段 Range（206，不可满足的 416）；别的情况完全照旧：attachment、octet-stream、不认 Range */
  @Get('uploads/:id/download')
  async uploadDownload(
    @Req() req: Request,
    @Res() res: Response,
    @Param('id') id: string,
    @Query('inline') inline?: string,
  ): Promise<void> {
    mustBeOwner(req);
    res.setHeader('Cache-Control', 'no-store');
    const meta = await this.uploads.openDownload(id);
    const mime: string | null = inline === '1' ? inlineMediaMime(meta.mime, meta.size) : null;
    const range: ByteRange | 'full' | 'unsatisfiable' = mime ? parseByteRange(req.headers.range, meta.size) : 'full';
    if (range === 'unsatisfiable') {
      res.status(416);
      res.setHeader('Content-Range', `bytes */${meta.size}`);
      res.setHeader('Accept-Ranges', 'bytes');
      res.end();
      return;
    }
    // 响应头等第一段读出来再写：取不到时 Nest 还能回一个正常的错误，不会写出半个文件
    const writeHead = (status: number, length: number): void => {
      res.status(status);
      res.setHeader('Content-Type', mime ?? 'application/octet-stream');
      res.setHeader('Content-Length', String(length));
      res.setHeader('Content-Disposition', contentDisposition(mime ? 'inline' : 'attachment', meta.name));
      if (mime) res.setHeader('Accept-Ranges', 'bytes');
      res.setHeader('Cache-Control', 'private, max-age=3600, no-transform');
      res.setHeader('X-Content-Type-Options', 'nosniff');
      res.setHeader('Content-Security-Policy', "default-src 'none'; sandbox");
    };
    if (range === 'full') {
      const first: Buffer = meta.parts > 0 ? await this.uploads.readPartBuffer(id, 0) : Buffer.alloc(0);
      writeHead(200, meta.size);
      if (first.length) res.write(first);
      for (let n = 1; n < meta.parts; n += 1) res.write(await this.uploads.readPartBuffer(id, n));
      res.end();
      return;
    }
    // Range：只读和这段重叠的那几段，逐段读出、切片后写出，不把整个文件读进内存
    const slices: PartSlice[] = planPartSlices(await this.uploads.partSizes(id), meta.size, range);
    const sliceOf = async (s: PartSlice): Promise<Buffer> => {
      const buf: Buffer = await this.uploads.readPartBuffer(id, s.n);
      if (buf.length === s.bytes) return buf.subarray(s.from, s.to);
      // 存下的这段和库里记的长度对不上：不切出错位的字节。头已写出时只能断开连接，错误由 Nest 记日志
      if (res.headersSent) res.destroy();
      throw new Error(`附件第 ${s.n} 段读出 ${buf.length} 字节，和记下的 ${s.bytes} 字节对不上`);
    };
    const head: Buffer = await sliceOf(slices[0]);
    writeHead(206, range.end - range.start + 1);
    res.setHeader('Content-Range', `bytes ${range.start}-${range.end}/${meta.size}`);
    res.write(head);
    for (const s of slices.slice(1)) res.write(await sliceOf(s));
    res.end();
  }

  /** K5（T1082）：Covey 回执随带了条目时，响应带 patched；v70 steps_fetch 随带最大 2 MiB 步骤 data，走 respond() 流式写出避免平台日志拦截器二次序列化 */
  @Get('outbox/:opId')
  outboxStatus(@Req() req: Request, @Res() res: Response, @Param('opId') opId: string, @Query('wait') wait?: string): Promise<void> {
    mustBeOwner(req);
    // wait（秒，可选，≤8）：还没有回执就挂着等；页面断开了就不再等
    let closed = false;
    res.once('close', () => { closed = true; });
    return respond<OutboxStatus>(req, res, () => this.svc.outboxStatus(opId, waitSeconds(wait, OUTBOX_WAIT_MAX) * 1000, () => closed));
  }

  @Post('outbox')
  async outbox(
    @Req() req: Request,
    @Res() res: Response,
    @Body() body: OutboxRequest,
    @Query('wait') wait?: string,
  ): Promise<void> {
    // plugin_op 可能携带明文密钥或 PIN 码，im_assist 带着聊天原文：先剥离 req.body 防止平台日志拦截器落盘
    if (body?.kind === 'plugin_op' || body?.kind === 'im_assist') forgetBody(req);
    mustBeOwner(req);
    stampBuild(res);
    const action: string = body?.kind === 'plugin_op'
      ? str((body.payload as Record<string, unknown> | undefined)?.action).trim()
      : '';
    if (body?.kind === 'plugin_op' && memory.pressure() === 'critical') {
      if (isPluginHeavyReadAction(action)) {
        res.setHeader('Retry-After', '5');
        throw new ServiceUnavailableException('服务端内存紧张，稍后再试');
      }
    }
    // 没刷新的旧页面发来的话不收：它按旧的规则算交给谁，修过的串台会再出现
    const stale: string = body?.kind === 'say' ? staleRefusal(req.headers[WEB_BUILD_HEADER.toLowerCase()], servedBuild()) : '';
    if (stale) throw new ConflictException(stale);
    const node: string = nodeOf(req);
    if (body.kind === 'launch') {
      const launch = (await this.svc.settings(node))?.data.launch;
      const target = launch?.workspaces?.find((w) => w.name === body.payload.workspace)?.exec_node;
      if (target && !(await this.onlineExecutors()).has(target)) {
        throw new ConflictException(`远端 · ${target} 已离线，请启动执行端后再发送`);
      }
    }
    const waitMs: number = body?.kind === 'plugin_op' && isPluginReadAction(action)
      ? waitSeconds(wait, OUTBOX_WAIT_MAX) * 1000
      : 0;
    let closed = false;
    if (waitMs > 0) res.once('close', () => { closed = true; });
    return respond<OutboxResponse>(
      req,
      res,
      () => (waitMs > 0 ? this.svc.addOutboxAndWait(body, waitMs, () => closed, node) : this.svc.addOutbox(body, node)),
      { status: 201 },
    );
  }
}
