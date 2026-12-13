import { Controller, Get, Render, Req } from '@nestjs/common';
import type { Request } from 'express';
import { isCustomHostRequest, normalizePublicBase } from './manifest';

@Controller()
export class ViewController {

  @Get(['/', '*'])
  @Render('index')
  async render(@Req() req: Request): Promise<{ __platform__: string; publicBase: string }> {
    // you can add custom render params here
    const platformData = req.__platform_data__ ?? {};
    // 自定义域名（含 x-miaoda-custom-host 且无 x-miaoda-tenant-host）走根路径，避免 manifest 作用域失配
    const rawBase: unknown = isCustomHostRequest(req.headers)
      ? ''
      : (platformData.basename ?? process.env.CLIENT_BASE_PATH);
    return {
      // don't delete this line, it's used by client to get platform info
      __platform__: JSON.stringify(platformData),
      publicBase: normalizePublicBase(typeof rawBase === 'string' ? rawBase : ''),
    };
  }
}
