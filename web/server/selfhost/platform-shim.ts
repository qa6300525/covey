/**
 * 妙搭平台包 @lark-apaas/fullstack-nestjs-core 里 workbench 现有代码用到的那几个名字，自托管用本地实现。
 * register-hook.ts 把对那个包的 require 指到这里。
 */
import { SetMetadata } from '@nestjs/common';

/** 数据库的注入令牌：自托管模块里提供 PGlite 或外部 Postgres 的包装（只用 execute，形状见 workbench.guard.ts 的 Executes） */
export const DRIZZLE_DATABASE = 'DRIZZLE_DATABASE';

export const NEED_LOGIN = 'selfhost:need_login';

/** 平台上靠它挂登录校验；自托管里 /api 的会话校验在 guards.ts 的 apiGuard，这里只留标记 */
export function NeedLogin(): ClassDecorator & MethodDecorator {
  return SetMetadata(NEED_LOGIN, true);
}

/** 妙搭的文件存储服务（T876 图片、附件放文件存储）。自托管没有：这是个空类，没人提供它，
 *  workbench.module.ts 可选注入拿到 undefined，图片和附件照旧存库里 */
export class FileService {}
