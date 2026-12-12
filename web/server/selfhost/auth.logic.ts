/**
 * 自托管登录与开放接口密钥的纯逻辑：对照码、UA 解析、频控、cookie、令牌哈希、定长比较。
 * 只用 node 内置模块、不用装饰器和枚举，scripts/selfhost-*.test.mjs 直接导入它做单测。
 */
import { createHash, randomBytes, randomInt, timingSafeEqual } from 'node:crypto';
import { chmodSync, existsSync, readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';

/** 对照码：4 位，去掉容易看混的 0/O、1/I/L、2/Z、5/S、8/B */
export const CODE_ALPHABET = 'ACDEFGHJKMNPQRTUVWXY3467';
export const CODE_LENGTH = 4;
export const LOGIN_TTL_MS = 5 * 60 * 1000;
export const SESSION_TTL_MS = 30 * 24 * 60 * 60 * 1000;
export const SESSION_CACHE_TTL_MS = 30 * 1000;
export const IP_WINDOW_MS = 30 * 1000;
export const MAX_PENDING = 5;
export const LOGIN_COOKIE = 'covey_login';
export const SESSION_COOKIE = 'covey_session';
export const CSRF_HEADER = 'x-covey-csrf';
export const OWNER_ID = 'selfhost-owner';

export function newLoginCode(rand: (n: number) => number = (n) => randomInt(n)): string {
  let out = '';
  for (let i = 0; i < CODE_LENGTH; i += 1) out += CODE_ALPHABET[rand(CODE_ALPHABET.length)];
  return out;
}

/** 128 位随机，hex：登录请求的 id、会话的 id */
export function newId(): string {
  return randomBytes(16).toString('hex');
}

/** 256 位随机，base64url：浏览器 cookie 里的令牌 */
export function newToken(): string {
  return randomBytes(32).toString('base64url');
}

export function sha256Hex(text: string): string {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

/** 定长比较：先各取 sha256 再比，长度不同、内容不同都花一样的时间 */
export function safeEqual(a: string, b: string): boolean {
  const ha: Buffer = createHash('sha256').update(a, 'utf8').digest();
  const hb: Buffer = createHash('sha256').update(b, 'utf8').digest();
  return timingSafeEqual(ha, hb);
}

export interface Agent {
  browser: string;
  os: string;
}

/** 从 User-Agent 粗略认出浏览器和系统，认不出是“未知浏览器”“未知系统”。顺序有讲究：Edge、Opera 的 UA 里也有 Chrome */
export function parseUserAgent(ua: string | undefined): Agent {
  const s: string = String(ua ?? '').slice(0, 400);
  let browser = '未知浏览器';
  if (/\b(Edg|EdgA|EdgiOS)\//u.test(s)) browser = 'Edge';
  else if (/\b(OPR|Opera)\//u.test(s)) browser = 'Opera';
  else if (/\b(Firefox|FxiOS)\//u.test(s)) browser = 'Firefox';
  else if (/\b(Chrome|CriOS|Chromium)\//u.test(s)) browser = 'Chrome';
  else if (/\bSafari\//u.test(s) && /\bVersion\//u.test(s)) browser = 'Safari';
  else if (/curl\//iu.test(s)) browser = 'curl';
  let os = '未知系统';
  if (/\b(iPhone|iPad|iPod)\b/u.test(s)) os = 'iOS';
  else if (/\bAndroid\b/u.test(s)) os = 'Android';
  else if (/\bWindows\b/u.test(s)) os = 'Windows';
  else if (/\b(Macintosh|Mac OS X)\b/u.test(s)) os = 'macOS';
  else if (/\bCrOS\b/u.test(s)) os = 'ChromeOS';
  else if (/\bLinux\b|\bX11\b/u.test(s)) os = 'Linux';
  return { browser, os };
}

export function agentLabel(a: Agent): string {
  return `${a.browser} · ${a.os}`;
}

export type LimitVerdict = { ok: true } | { ok: false; retryAfter: number; reason: 'ip' | 'pending' };

/** 发起登录的频控：同一来源 IP 在窗口内只能发一次；全局同时待定的不超过上限。IP 的记录在内存里，不跨重启（重启后至多多放一次） */
export class LoginLimiter {
  private readonly last = new Map<string, number>();

  private readonly ipWindowMs: number;
  private readonly maxPending: number;

  constructor(ipWindowMs: number = IP_WINDOW_MS, maxPending: number = MAX_PENDING) {
    this.ipWindowMs = ipWindowMs;
    this.maxPending = maxPending;
  }

  /** pending：库里现在没过期、没处理的登录请求数 */
  check(ip: string, pending: number, now: number): LimitVerdict {
    const prev: number | undefined = this.last.get(ip);
    if (prev !== undefined && now - prev < this.ipWindowMs) {
      return { ok: false, retryAfter: Math.max(1, Math.ceil((this.ipWindowMs - (now - prev)) / 1000)), reason: 'ip' };
    }
    if (pending >= this.maxPending) return { ok: false, retryAfter: Math.ceil(this.ipWindowMs / 1000), reason: 'pending' };
    return { ok: true };
  }

  /** 放行了才记，被拒的不顺延窗口 */
  record(ip: string, now: number): void {
    this.last.set(ip, now);
    if (this.last.size > 1000) {
      for (const [k, t] of this.last) if (now - t >= this.ipWindowMs) this.last.delete(k);
    }
  }
}

export interface CachedSession {
  id: string;
  expiresAt: number;
  lastUsedAt: number;
}

interface SessionCacheEntry extends CachedSession {
  cachedUntil: number;
}

/** 自托管会话令牌 30 秒进程内缓存：避免每个 API 请求反复查 web_sessions，登出时按 id 立即失效 */
export class SessionCache {
  private readonly entries = new Map<string, SessionCacheEntry>();
  private readonly ttlMs: number;
  private readonly maxEntries: number;

  constructor(ttlMs: number = SESSION_CACHE_TTL_MS, maxEntries = 256) {
    this.ttlMs = ttlMs;
    this.maxEntries = maxEntries;
  }

  get(tokenHash: string, now: number = Date.now()): CachedSession | null {
    const e: SessionCacheEntry | undefined = this.entries.get(tokenHash);
    if (!e) return null;
    if (now >= e.cachedUntil || now >= e.expiresAt) {
      this.entries.delete(tokenHash);
      return null;
    }
    return { id: e.id, expiresAt: e.expiresAt, lastUsedAt: e.lastUsedAt };
  }

  set(tokenHash: string, session: CachedSession, now: number = Date.now()): void {
    const cachedUntil: number = Math.min(now + this.ttlMs, session.expiresAt);
    if (cachedUntil <= now) return;
    this.entries.set(tokenHash, { ...session, cachedUntil });
    if (this.entries.size > this.maxEntries) {
      for (const [k, v] of this.entries) {
        if (now >= v.cachedUntil || now >= v.expiresAt) this.entries.delete(k);
      }
      while (this.entries.size > this.maxEntries) {
        const oldest: string | undefined = this.entries.keys().next().value;
        if (oldest === undefined) break;
        this.entries.delete(oldest);
      }
    }
  }

  touchLastUsed(tokenHash: string, at: number): void {
    const e: SessionCacheEntry | undefined = this.entries.get(tokenHash);
    if (e && at > e.lastUsedAt) e.lastUsedAt = at;
  }

  deleteById(id: string): void {
    for (const [k, v] of this.entries) {
      if (v.id === id) this.entries.delete(k);
    }
  }

  clear(): void {
    this.entries.clear();
  }
}

export interface CookieOptions {
  maxAgeSec?: number;
  secure?: boolean;
  path?: string;
}

/** 都是 HttpOnly + SameSite=Lax；https 时加 Secure */
export function buildCookie(name: string, value: string, opt: CookieOptions = {}): string {
  const parts: string[] = [`${name}=${encodeURIComponent(value)}`, `Path=${opt.path ?? '/'}`, 'HttpOnly', 'SameSite=Lax'];
  if (opt.maxAgeSec !== undefined) parts.push(`Max-Age=${Math.max(0, Math.floor(opt.maxAgeSec))}`);
  if (opt.secure) parts.push('Secure');
  return parts.join('; ');
}

export function clearCookie(name: string, opt: CookieOptions = {}): string {
  return buildCookie(name, '', { ...opt, maxAgeSec: 0 });
}

export function parseCookies(header: string | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const piece of String(header ?? '').split(';')) {
    const i: number = piece.indexOf('=');
    if (i <= 0) continue;
    const k: string = piece.slice(0, i).trim();
    if (!k || k in out) continue;
    try {
      out[k] = decodeURIComponent(piece.slice(i + 1).trim());
    } catch {
      out[k] = piece.slice(i + 1).trim();
    }
  }
  return out;
}

export type LoginState = 'pending' | 'approved' | 'denied' | 'expired' | 'used';

/** 库里的状态加上有没有过期，得出页面看到的状态：没处理完的过期就是 expired；denied、used 不管过没过期 */
export function loginStateOf(state: string, expiresAt: number, now: number): LoginState {
  if (state === 'denied' || state === 'used') return state;
  if (now >= expiresAt) return 'expired';
  return state === 'approved' ? 'approved' : 'pending';
}

export function isLoopback(addr: string | undefined): boolean {
  const a: string = String(addr ?? '');
  return a === '::1' || a === '127.0.0.1' || /^127\.\d+\.\d+\.\d+$/u.test(a) || /^::ffff:127\.\d+\.\d+\.\d+$/iu.test(a);
}

/** 会话和登录 cookie 要不要带 Secure：走 https（含本机反代传来的 X-Forwarded-Proto）或来自公网监听（它只有 HTTPS） */
export function isSecureRequest(req: { secure?: boolean; coveyPublic?: boolean }): boolean {
  return Boolean(req.secure || req.coveyPublic);
}

/** 存库和给用户看的来源 IP：去掉 IPv4 映射前缀（::ffff:127.0.0.1 → 127.0.0.1），最长 64 字 */
export function plainIp(addr: string | undefined): string {
  return String(addr ?? '').replace(/^::ffff:(?=\d+\.\d+\.\d+\.\d+$)/iu, '').slice(0, 64);
}

/** 请求带的是不是 `Authorization: Bearer <key>` 且密钥对（密钥没配或为空一律不对） */
export function bearerOk(header: string | undefined, key: string): boolean {
  if (!key) return false;
  const m: RegExpExecArray | null = /^Bearer[ \t]+(\S+)[ \t]*$/iu.exec(String(header ?? ''));
  return m ? safeEqual(m[1], key) : false;
}

export type PairErrorReason = 'missing' | 'invalid' | 'expired' | 'used';
export type PairConsumeResult = { ok: true; path: string } | { ok: false; reason: PairErrorReason };

const WEB_PAIR_FILE = 'pair-login.json';

interface ServiceManifestLite {
  desired_state?: unknown;
  state_dir?: unknown;
  profile?: unknown;
  command?: unknown;
}

/** 按自托管数据目录推算 Covey 数据根（`<data_home>/web/db` → `<data_home>`；独立测试目录退回父目录） */
export function discoverDataHome(dbDir: string, keyFile = ''): string {
  const resolvedDb: string = resolve(dbDir || './data/db');
  const dbParent: string = dirname(resolvedDb);
  if (basename(resolvedDb) === 'db' && basename(dbParent) === 'web') return dirname(dbParent);
  if (keyFile) {
    const keyDir: string = dirname(resolve(keyFile));
    if (basename(keyDir) === 'web') return dirname(keyDir);
  }
  return dbParent;
}

function readServiceManifests(dataHome: string): ServiceManifestLite[] {
  const dir: string = join(dataHome, 'bridge-services', 'services');
  if (!existsSync(dir)) return [];
  let names: string[];
  try {
    names = readdirSync(dir).filter((name: string) => name.endsWith('.json')).sort();
  } catch {
    return [];
  }
  const running: ServiceManifestLite[] = [];
  const other: ServiceManifestLite[] = [];
  for (const name of names) {
    try {
      const parsed: unknown = JSON.parse(readFileSync(join(dir, name), 'utf8'));
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) continue;
      const row = parsed as ServiceManifestLite;
      if (row.desired_state === 'running') running.push(row);
      else other.push(row);
    } catch {
      /* 忽略损坏或写入中的单个清单 */
    }
  }
  return [...running, ...other];
}

function manifestUsesFeishu(manifest: ServiceManifestLite): boolean {
  if (typeof manifest.profile === 'string' && manifest.profile.trim().length > 0) return true;
  if (!Array.isArray(manifest.command)) return false;
  const argv: string[] = manifest.command.map((item: unknown) => String(item ?? ''));
  for (let i = 0; i < argv.length; i += 1) {
    const arg: string = argv[i];
    if (arg === '--profile' || arg === '--app-id' || arg === '--pairing-file') {
      if ((argv[i + 1] ?? '').trim().length > 0) return true;
      continue;
    }
    const eq: number = arg.indexOf('=');
    if (eq > 0) {
      const flag: string = arg.slice(0, eq);
      const val: string = arg.slice(eq + 1).trim();
      if ((flag === '--profile' || flag === '--app-id' || flag === '--pairing-file') && val.length > 0) return true;
    }
  }
  return false;
}

/** 从本机服务清单推断是否启用飞书官方机器人（供 Bridge 首次同步前冷启动兜底）；无清单时返回 null */
export function inferFeishuEnabledFromManifests(dbDir: string, keyFile = ''): boolean | null {
  const manifests: ServiceManifestLite[] = readServiceManifests(discoverDataHome(dbDir, keyFile));
  if (!manifests.length) return null;
  const running: ServiceManifestLite[] = manifests.filter((m: ServiceManifestLite) => m.desired_state === 'running');
  const active: ServiceManifestLite[] = running.length ? running : manifests;
  return active.some(manifestUsesFeishu);
}

/** 按服务清单 state_dir → 数据根 harness-* → web 根目录顺序收集可能存在的 `pair-login.json` 候选路径 */
export function pairFileCandidates(dbDir: string, keyFile = ''): string[] {
  const dataHome: string = discoverDataHome(dbDir, keyFile);
  const ordered: string[] = [];
  const seen = new Set<string>();
  const add = (candidate: string): void => {
    const full: string = resolve(candidate);
    if (!seen.has(full)) {
      seen.add(full);
      ordered.push(full);
    }
  };
  for (const manifest of readServiceManifests(dataHome)) {
    if (typeof manifest.state_dir === 'string' && manifest.state_dir.trim()) {
      add(join(manifest.state_dir.trim(), 'web', WEB_PAIR_FILE));
    }
  }
  add(join(dataHome, 'harness-local', 'web', WEB_PAIR_FILE));
  try {
    const entries: string[] = readdirSync(dataHome).filter((name: string) => name.startsWith('harness-')).sort();
    for (const name of entries) add(join(dataHome, name, 'web', WEB_PAIR_FILE));
  } catch {
    /* 数据根不可列举时跳过 */
  }
  add(join(dirname(resolve(dbDir || './data/db')), WEB_PAIR_FILE));
  add(join(dataHome, 'web', WEB_PAIR_FILE));
  return ordered;
}

/** 校验并原子消费 pairing.py 写出的 `pair-login.json` 一次性登录令牌（同步执行，避免并发重放） */
export function consumePairToken(candidates: readonly string[], rawToken: string, nowMs: number = Date.now()): PairConsumeResult {
  const token: string = String(rawToken ?? '').trim();
  if (!token) return { ok: false, reason: 'missing' };
  const digest: string = sha256Hex(token);
  const nowSec: number = nowMs / 1000;
  for (const filePath of candidates) {
    if (!existsSync(filePath)) continue;
    let parsed: Record<string, unknown>;
    try {
      const raw: unknown = JSON.parse(readFileSync(filePath, 'utf8'));
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
      parsed = raw as Record<string, unknown>;
    } catch {
      continue;
    }
    if (parsed.kind !== 'web_pair' || typeof parsed.sha256 !== 'string' || !parsed.sha256) continue;
    if (!safeEqual(parsed.sha256, digest)) continue;
    if (parsed.used_at !== null && parsed.used_at !== undefined) return { ok: false, reason: 'used' };
    const expiresAt: number = Number(parsed.expires_at ?? 0);
    if (!Number.isFinite(expiresAt) || expiresAt <= nowSec) return { ok: false, reason: 'expired' };
    const updated: Record<string, unknown> = { ...parsed, used_at: nowSec };
    const tmpPath = `${filePath}.${process.pid}.${randomBytes(6).toString('hex')}.tmp`;
    try {
      writeFileSync(tmpPath, `${JSON.stringify(updated, null, 2)}\n`, { mode: 0o600 });
      chmodSync(tmpPath, 0o600);
      renameSync(tmpPath, filePath);
      return { ok: true, path: filePath };
    } catch {
      try {
        unlinkSync(tmpPath);
      } catch {
        /* 清理临时文件失败忽略 */
      }
      return { ok: false, reason: 'invalid' };
    }
  }
  return { ok: false, reason: 'invalid' };
}
