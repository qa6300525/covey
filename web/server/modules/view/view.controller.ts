import { Controller, Get, Render, Req } from '@nestjs/common';
import type { Request } from 'express';
import { normalizePublicBase } from './manifest';

@Controller()
export class ViewController {

  @Get(['/', '*'])
  @Render('index')
  async render(@Req() req: Request): Promise<{ __platform__: string; publicBase: string }> {
    // you can add custom render params here
    const platformData = req.__platform_data__ ?? {};
    return {
      // don't delete this line, it's used by client to get platform info
      __platform__: JSON.stringify(platformData),
      publicBase: normalizePublicBase(platformData.basename),
    };
  }
}
