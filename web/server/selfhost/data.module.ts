import { Global, Module } from '@nestjs/common';
import type { DynamicModule } from '@nestjs/common';
import { DRIZZLE_DATABASE } from './platform-shim';
import type { SelfhostDb } from './db';
import { STATIC_DIR } from './view.controller';
import { BLOB_PATH_COLUMNS } from '../modules/workbench/workbench.tokens';

export const SELFHOST_RUNTIME_PATHS = 'SELFHOST_RUNTIME_PATHS';

export interface SelfhostRuntimePaths {
  dbDir: string;
  keyFile: string;
}

/** 库（PGlite 或外部 Postgres 的包装）和前端目录，全局可注入：workbench 的服务照旧 @Inject(DRIZZLE_DATABASE)。
 *  BLOB_PATH_COLUMNS 是 false：schema.ts 不建文件存储的路径列（妙搭 v44 的 thumb_path 等），图片和附件一直存库里，
 *  workbench 一开始就按没有路径列走，不先查一次报 42703（T1161 D2；补列会改成存文件，属于行为变更，另定） */
@Global()
@Module({})
export class SelfhostDataModule {
  static forRoot(db: SelfhostDb, staticDir: string, runtimePaths: SelfhostRuntimePaths): DynamicModule {
    return {
      module: SelfhostDataModule,
      global: true,
      providers: [
        { provide: DRIZZLE_DATABASE, useValue: db },
        { provide: STATIC_DIR, useValue: staticDir },
        { provide: SELFHOST_RUNTIME_PATHS, useValue: runtimePaths },
        { provide: BLOB_PATH_COLUMNS, useValue: false },
      ],
      exports: [DRIZZLE_DATABASE, STATIC_DIR, SELFHOST_RUNTIME_PATHS, BLOB_PATH_COLUMNS],
    };
  }
}
