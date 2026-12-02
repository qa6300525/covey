import { Module } from '@nestjs/common';
import { WorkbenchController } from './workbench.controller';
import { WorkbenchNodeOpenApiController, WorkbenchOpenApiController } from './workbench.openapi.controller';
import { WorkbenchImagesService } from './workbench.images.service';
import { WorkbenchQueryService } from './workbench.query.service';
import { WorkbenchSyncService } from './workbench.sync.service';
import { WorkbenchUploadsService } from './workbench.uploads.service';
import { WorkbenchWakeService } from './workbench.wake.service';

@Module({
  controllers: [WorkbenchController, WorkbenchOpenApiController, WorkbenchNodeOpenApiController],
  providers: [WorkbenchQueryService, WorkbenchSyncService, WorkbenchImagesService, WorkbenchUploadsService, WorkbenchWakeService],
})
export class WorkbenchModule {}
