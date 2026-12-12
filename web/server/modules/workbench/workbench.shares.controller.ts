import { randomBytes } from 'node:crypto';
import { Body, Controller, Delete, ForbiddenException, Get, Param, Post, Req, Res } from '@nestjs/common';
import type { Request, Response } from 'express';
import { NeedLogin } from '@lark-apaas/fullstack-nestjs-core';
import { escapeHtml, renderShareDocument, type CreateShareResponse, type ShareMeta } from '@shared/shareHtml';
import { forgetBody } from './workbench.respond';
import { WorkbenchSharesService } from './workbench.shares.service';

function mustBeOwner(req: Request): void {
  const owner: string = process.env.COVEY_OWNER_USER_ID ?? '';
  const uid: string = String(req.userContext?.userId ?? '');
  if (!owner || uid !== owner) throw new ForbiddenException('仅限本人使用');
}

function statusPage(title: string, message: string): string {
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8" /><meta name="viewport" content="width=device-width,initial-scale=1" /><meta name="robots" content="noindex,nofollow" /><title>${escapeHtml(title)} · Covey</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f6f8;color:#111318;font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}.box{max-width:420px;margin:20px;padding:28px;background:#fff;border:1px solid #e5e7eb;border-radius:14px;text-align:center}h1{margin:0 0 8px;font-size:17px}p{margin:0;color:#6b7280}</style></head><body><div class="box"><h1>${escapeHtml(title)}</h1><p>${escapeHtml(message)}</p></div></body></html>`;
}

/** 网页分享管理接口（严格仅用户本人可创建、查看与撤销） */
@Controller('api/shares')
@NeedLogin()
export class WorkbenchSharesApiController {
  constructor(private readonly shares: WorkbenchSharesService) {}

  @Post()
  create(@Req() req: Request, @Body() body: unknown): Promise<CreateShareResponse> {
    mustBeOwner(req);
    // 分享请求体可能含最多 2 MB 内嵌 base64 图片，交给服务后立即从 req 释放，避免日志拦截器重复序列化
    forgetBody(req);
    return this.shares.create(body);
  }

  @Get()
  list(@Req() req: Request): Promise<ShareMeta[]> {
    mustBeOwner(req);
    return this.shares.list();
  }

  @Delete(':token')
  async remove(@Req() req: Request, @Param('token') token: string): Promise<{ ok: boolean }> {
    mustBeOwner(req);
    const removed = await this.shares.remove(token);
    return { ok: removed };
  }
}

/** 只读网页分享视图（凭 32 位随机 token 访问，不暴露任何工作台 API；严格 CSP 与禁止索引） */
@Controller('share')
export class WorkbenchShareViewController {
  constructor(private readonly shares: WorkbenchSharesService) {}

  @Get(':token')
  async view(@Param('token') token: string, @Res() res: Response): Promise<void> {
    const nonce = randomBytes(16).toString('base64');
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    res.setHeader('Cache-Control', 'private, no-store');
    res.setHeader('X-Robots-Tag', 'noindex, nofollow');
    res.setHeader('Referrer-Policy', 'no-referrer');
    res.setHeader('Content-Security-Policy', `default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-${nonce}'; img-src data:; frame-ancestors 'none'`);

    const found = await this.shares.read(token);
    if (found.status === 'missing') {
      res.status(404).send(statusPage('分享链接不存在或已撤销', '这条对话分享可能已被创建者删除，或链接输入不完整。'));
      return;
    }
    if (found.status === 'expired') {
      res.status(410).send(statusPage('分享链接已过期', '这条对话分享已超过有效期，系统已自动清理。'));
      return;
    }
    res.status(200).send(renderShareDocument(found.share, { scriptNonce: nonce }));
  }
}
