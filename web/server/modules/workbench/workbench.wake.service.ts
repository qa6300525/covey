import { Injectable } from '@nestjs/common';
import { WakeHub } from './workbench.wake.logic';

export type { AckSnapshot } from './workbench.wake.logic';

@Injectable()
export class WorkbenchWakeService extends WakeHub {}
