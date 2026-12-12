import { Controller, Get, Render, Req } from '@nestjs/common';
import type { Request } from 'express';
import { manifestHrefFor } from './pwa-manifest';

@Controller()
export class ViewController {

  @Get(['/', '*'])
  @Render('index')
  async render(@Req() req: Request): Promise<{ __platform__: string; manifestHref: string }>  {
    // you can add custom render params here
    const platformData = req.__platform_data__ ?? {};
    const rawBase: unknown = platformData.basename ?? process.env.CLIENT_BASE_PATH;
    return {
      // don't delete this line, it's used by client to get platform info
      __platform__: JSON.stringify(platformData),
      manifestHref: manifestHrefFor(typeof rawBase === 'string' ? rawBase : ''),
    };
  }
}
