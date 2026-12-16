import { Module } from '@nestjs/common';
import { WorkbenchController } from './workbench.controller';
import { WorkbenchExecOpenApiController, WorkbenchNodeExecOpenApiController } from './workbench.exec.controller';
import { WorkbenchExecService } from './workbench.exec.service';
import { WorkbenchNodeOpenApiController, WorkbenchOpenApiController } from './workbench.openapi.controller';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchLiveService } from './workbench.live.service';
import { WorkbenchQueryService } from './workbench.query.service';
import { WorkbenchSyncService } from './workbench.sync.service';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { WorkbenchWakeService } from './workbench.wake.service';

@Module({
  controllers: [
    WorkbenchController,
    WorkbenchOpenApiController,
    WorkbenchNodeOpenApiController,
    WorkbenchExecOpenApiController,
    WorkbenchNodeExecOpenApiController,
  ],
  providers: [
    WorkbenchQueryService,
    WorkbenchSyncService,
    WorkbenchImagesService,
    WorkbenchUploadsService,
    WorkbenchWakeService,
    WorkbenchLiveService,
    WorkbenchExecService,
  ],
})
export class WorkbenchModule {}
