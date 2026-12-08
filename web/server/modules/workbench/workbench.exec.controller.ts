import { Body, Controller, Get, Param, Post, Query, Res } from '@nestjs/common';
import type { Response } from 'express';
import { WorkbenchExecService } from './workbench.exec.service';

/** 主节点侧（Mac）：发起远端工具调用、查询在线执行节点、长轮询取结果 */
@Controller('openapi/sync/exec')
export class WorkbenchExecOpenApiController {
  constructor(private readonly exec: WorkbenchExecService) {}

  @Get('nodes')
  nodes() {
    return this.exec.listNodes();
  }

  @Post('call')
  call(@Body() body: Record<string, unknown>) {
    return this.exec.enqueueCall(body);
  }

  @Get('result')
  result(
    @Res({ passthrough: true }) res: Response,
    @Query('call_id') callId?: string,
    @Query('wait_ms') waitMs?: string,
  ) {
    const w: number = Number(waitMs ?? 0) || 0;
    if (w <= 0) return this.exec.getResult(callId ?? '', 0);
    const ctrl = new AbortController();
    res.once('close', () => {
      if (!res.writableEnded) ctrl.abort();
    });
    return this.exec.getResult(callId ?? '', w, ctrl.signal);
  }

  @Post('cancel')
  cancel(@Body() body: Record<string, unknown>) {
    return this.exec.cancelCall(body);
  }
}

/** 远端执行节点侧（win-pc）：上报心跳、长轮询领取工具调用、回传执行结果 */
@Controller('openapi/node/:node/sync/exec')
export class WorkbenchNodeExecOpenApiController {
  constructor(private readonly exec: WorkbenchExecService) {}

  @Post('heartbeat')
  heartbeat(@Param('node') node: string, @Body() body: Record<string, unknown>) {
    return this.exec.heartbeat(node, body);
  }

  @Get('poll')
  poll(
    @Param('node') node: string,
    @Res({ passthrough: true }) res: Response,
    @Query('wait_ms') waitMs?: string,
  ) {
    const w: number = Number(waitMs ?? 0) || 0;
    if (w <= 0) return this.exec.pollNode(node, 0);
    const ctrl = new AbortController();
    res.once('close', () => {
      if (!res.writableEnded) ctrl.abort();
    });
    return this.exec.pollNode(node, w, ctrl.signal);
  }

  @Post('result')
  result(@Param('node') node: string, @Body() body: Record<string, unknown>) {
    return this.exec.submitResult(node, body);
  }
}
