/** 自托管服务的配置：全部来自环境变量（见 deploy/selfhost/README.md） */
import { readFileSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';

export interface SelfhostConfig {
  host: string;
  port: number;
  /** 外部 Postgres 的连接串；空就用进程内 PGlite */
  databaseUrl: string;
  dbDir: string;
  staticDir: string;
  allowRemoteOpenapi: boolean;
  /** 公网 HTTPS：地址列表空就不开 */
  publicNames: string[];
  publicPort: number;
  publicHost: string;
  tlsDir: string;
  /** 自己的证书和私钥（两个一起给才算） */
  tlsCert: string;
  tlsKey: string;
  /** /openapi/selfhost/backup 最多给多大 */
  backupMaxBytes: number;
  /** 多久看一次证书（秒）：自签的快过期就重建、自己的证书文件换了（如 certbot 续期）就地换上，不用重启 */
  tlsCheckSeconds: number;
}

const portOf = (v: string | undefined, fallback: number): number => {
  const n: number = Number(v || fallback);
  return Number.isInteger(n) && n > 0 && n < 65536 ? n : fallback;
};

/** DATABASE_URL；没设时读 COVEY_WEB_DATABASE_URL_FILE 指的文件（Manager 拉起时指 <数据根>/web/database-url，有这个文件就用外部库：连接串可能带密码，不放服务清单） */
export function databaseUrlOf(env: NodeJS.ProcessEnv): string {
  const direct: string = (env.DATABASE_URL || '').trim();
  if (direct) return direct;
  const file: string = env.COVEY_WEB_DATABASE_URL_FILE || '';
  if (!file) return '';
  try {
    return readFileSync(file, 'utf8').trim();
  } catch {
    return '';
  }
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): SelfhostConfig {
  const port: number = Number(env.COVEY_WEB_PORT || '18650');
  return {
    host: env.COVEY_WEB_HOST || '127.0.0.1',
    port: Number.isInteger(port) && port > 0 && port < 65536 ? port : 18650,
    databaseUrl: databaseUrlOf(env),
    dbDir: resolve(env.COVEY_WEB_DB_DIR || './data/db'),
    // 构建产物里本文件在 dist-selfhost/server/selfhost/，前端在 dist-selfhost/client（单测按 ESM 直接导入时没有 __dirname）
    staticDir: resolve(env.COVEY_WEB_STATIC_DIR || join(typeof __dirname === 'string' ? __dirname : process.cwd(), '..', '..', 'client')),
    allowRemoteOpenapi: env.COVEY_WEB_OPENAPI_ALLOW_REMOTE === '1',
    publicNames: (env.COVEY_WEB_PUBLIC_NAMES || '').split(',').map((n) => n.trim()).filter(Boolean),
    publicPort: portOf(env.COVEY_WEB_PUBLIC_PORT, 18443),
    publicHost: env.COVEY_WEB_PUBLIC_HOST || '0.0.0.0',
    tlsDir: resolve(env.COVEY_WEB_TLS_DIR || './data/tls'),
    tlsCert: env.COVEY_WEB_TLS_CERT || '',
    tlsKey: env.COVEY_WEB_TLS_KEY || '',
    backupMaxBytes: Number(env.COVEY_WEB_BACKUP_MAX_BYTES) > 0 ? Number(env.COVEY_WEB_BACKUP_MAX_BYTES) : 256 * 1024 * 1024,
    tlsCheckSeconds: Number(env.COVEY_WEB_TLS_CHECK_SECONDS) >= 1 ? Number(env.COVEY_WEB_TLS_CHECK_SECONDS) : 86400,
  };
}

/** 开放接口的密钥。密钥文件每次按修改时间重读：换了文件不用重启；文件读不到就当没配（接口全拒）。 */
export class KeySource {
  private cache: { path: string; mtimeMs: number; key: string } | null = null;

  private readonly env: NodeJS.ProcessEnv;

  constructor(env: NodeJS.ProcessEnv = process.env) {
    this.env = env;
  }

  current(): string {
    const file: string = this.env.COVEY_WEB_KEY_FILE || '';
    if (!file) return (this.env.COVEY_WEB_OPENAPI_KEY || '').trim();
    try {
      const mtimeMs: number = statSync(file).mtimeMs;
      if (!this.cache || this.cache.path !== file || this.cache.mtimeMs !== mtimeMs) {
        this.cache = { path: file, mtimeMs, key: readFileSync(file, 'utf8').trim() };
      }
      return this.cache.key;
    } catch {
      this.cache = null;
      return '';
    }
  }
}

const NODE_KEY_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/u;

export function parseNodeKeys(raw: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const line of raw.split(/[\r\n,]+/u)) {
    const text: string = line.trim();
    if (!text || text.startsWith('#')) continue;
    const eq: number = text.indexOf('=');
    if (eq <= 0) continue;
    const node: string = text.slice(0, eq).trim().toLowerCase();
    const secret: string = text.slice(eq + 1).trim();
    if (NODE_KEY_RE.test(node) && secret) out.set(node, secret);
  }
  return out;
}

/** 副节点专用开放接口密钥（可选，COVEY_WEB_NODE_KEYS_FILE 或 COVEY_WEB_NODE_KEYS）。
 * 每个条目格式 node=secret，命中后只允许访问 /openapi/node/<node>/sync/*，不能访问主节点 /openapi/sync/* 或其他副节点。
 * 未配置时返回空 Map，保持原有单密钥向后兼容。 */
export class NodeKeySource {
  private cache: { path: string; mtimeMs: number; keys: Map<string, string> } | null = null;

  private readonly env: NodeJS.ProcessEnv;

  constructor(env: NodeJS.ProcessEnv = process.env) {
    this.env = env;
  }

  entries(): Map<string, string> {
    const file: string = this.env.COVEY_WEB_NODE_KEYS_FILE || '';
    if (!file) {
      const raw: string = (this.env.COVEY_WEB_NODE_KEYS || '').trim();
      return raw ? parseNodeKeys(raw) : new Map();
    }
    try {
      const mtimeMs: number = statSync(file).mtimeMs;
      if (!this.cache || this.cache.path !== file || this.cache.mtimeMs !== mtimeMs) {
        this.cache = { path: file, mtimeMs, keys: parseNodeKeys(readFileSync(file, 'utf8')) };
      }
      return this.cache.keys;
    } catch {
      this.cache = null;
      return new Map();
    }
  }
}
