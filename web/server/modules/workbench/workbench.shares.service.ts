import { randomBytes } from 'node:crypto';
import { BadRequestException, Inject, Injectable } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import {
  normalizeShareInput,
  type CreateShareResponse,
  type ShareDocumentInput,
  type ShareMeta,
  type ShareTurn,
} from '@shared/shareHtml';
import type { Executes } from './workbench.guard';
import { WB_DB } from './workbench.tokens';
import { asRows, obj, safeJson, str } from './workbench.util';

const SHARE_PREFIX = 'share:';
const TOKEN_RE = /^[0-9a-f]{32}$/u;
const MAX_SHARES_KEPT = 50;

export interface StoredShare extends ShareDocumentInput {
  token: string;
  createdAt: number;
  expiresAt: number | null;
}

/** 网页只读分享快照服务：存在现有 sync_state 表（name='share:<32hex>'），托管与自托管零迁移共用 */
@Injectable()
export class WorkbenchSharesService {
  constructor(@Inject(WB_DB) private readonly db: Executes) {}

  /** 清理已过期分享记录，避免僵尸条目长期占库或挤占列表额度 */
  private async purgeExpired(nowSec: number): Promise<void> {
    await this.db.execute(
      sql`delete from sync_state
          where name like 'share:%'
            and jsonb_typeof(value->'expiresAt') = 'number'
            and (value->>'expiresAt')::double precision <= ${nowSec}`,
    );
  }

  async create(raw: unknown): Promise<CreateShareResponse> {
    const nowSec = Math.floor(Date.now() / 1000);
    const parsed = normalizeShareInput(raw, nowSec);
    if ('error' in parsed) throw new BadRequestException(parsed.error);
    const clean = parsed.value;
    const token = randomBytes(16).toString('hex');
    const stored: StoredShare = {
      token,
      title: clean.title,
      ...(clean.subtitle ? { subtitle: clean.subtitle } : {}),
      turns: clean.turns,
      theme: clean.theme,
      createdAt: nowSec,
      expiresAt: clean.expiresAt,
    };
    const key = SHARE_PREFIX + token;
    await this.purgeExpired(nowSec);
    await this.db.execute(
      sql`insert into sync_state(name, value) values (${key}, ${JSON.stringify(stored)}::jsonb)
          on conflict (name) do update set value = excluded.value, _updated_at = now()`,
    );
    return {
      token,
      url: `/share/${token}`,
      title: stored.title,
      created_at: stored.createdAt,
      expires_at: stored.expiresAt,
    };
  }

  async list(): Promise<ShareMeta[]> {
    const nowSec = Math.floor(Date.now() / 1000);
    await this.purgeExpired(nowSec);
    // 只在 SQL 侧投影轻量元数据列，不把最多 50×2 MB 的完整 turns/base64 JSONB 拉进服务端内存
    const res = await this.db.execute(
      sql`select name,
            value->>'title' as title,
            value->>'subtitle' as subtitle,
            case when jsonb_typeof(value->'turns') = 'array' then jsonb_array_length(value->'turns') else 0 end as turns_count,
            case when jsonb_typeof(value->'createdAt') = 'number' then (value->>'createdAt')::double precision else 0 end as created_at,
            case when jsonb_typeof(value->'expiresAt') = 'number' then (value->>'expiresAt')::double precision else null end as expires_at
          from sync_state
          where name like 'share:%'
            and (jsonb_typeof(value->'expiresAt') <> 'number' or (value->>'expiresAt')::double precision > ${nowSec})
          order by _updated_at desc
          limit ${MAX_SHARES_KEPT}`,
    );
    const rows = asRows<{
      name: string;
      title: unknown;
      subtitle: unknown;
      turns_count: unknown;
      created_at: unknown;
      expires_at: unknown;
    }>(res);
    const out: ShareMeta[] = [];
    for (const row of rows) {
      const token = row.name.slice(SHARE_PREFIX.length);
      if (!TOKEN_RE.test(token)) continue;
      const expNum = row.expires_at === null || row.expires_at === undefined ? null : Number(row.expires_at);
      const expiresAt = expNum !== null && Number.isFinite(expNum) ? expNum : null;
      if (expiresAt !== null && expiresAt <= nowSec) continue;
      const createdNum = Number(row.created_at);
      const turnsNum = Number(row.turns_count);
      const subtitle = str(row.subtitle);
      out.push({
        token,
        url: `/share/${token}`,
        title: str(row.title) || 'Covey 对话分享',
        ...(subtitle ? { subtitle } : {}),
        turns_count: Number.isFinite(turnsNum) && turnsNum >= 0 ? Math.floor(turnsNum) : 0,
        created_at: Number.isFinite(createdNum) ? createdNum : 0,
        expires_at: expiresAt,
      });
    }
    return out;
  }

  async remove(token: string): Promise<boolean> {
    if (!TOKEN_RE.test(token)) return false;
    const key = SHARE_PREFIX + token;
    const res = await this.db.execute(sql`delete from sync_state where name = ${key} returning 1 as n`);
    return asRows<{ n: number }>(res).length > 0;
  }

  async read(token: string): Promise<{ status: 'ok'; share: StoredShare } | { status: 'missing' } | { status: 'expired' }> {
    if (!TOKEN_RE.test(token)) return { status: 'missing' };
    const key = SHARE_PREFIX + token;
    const res = await this.db.execute(sql`select value from sync_state where name = ${key}`);
    const row = asRows<{ value: unknown }>(res)[0];
    if (!row) return { status: 'missing' };
    const val = obj(typeof row.value === 'string' ? safeJson(row.value) : row.value);
    const nowSec = Math.floor(Date.now() / 1000);
    const expiresAt = typeof val.expiresAt === 'number' ? val.expiresAt : null;
    if (expiresAt !== null && expiresAt <= nowSec) {
      await this.db.execute(sql`delete from sync_state where name = ${key}`);
      return { status: 'expired' };
    }
    const turns = Array.isArray(val.turns) ? (val.turns as ShareTurn[]) : [];
    return {
      status: 'ok',
      share: {
        token,
        title: str(val.title) || 'Covey 对话分享',
        ...(str(val.subtitle) ? { subtitle: str(val.subtitle) } : {}),
        turns,
        theme: val.theme === 'dark' ? 'dark' : 'light',
        createdAt: typeof val.createdAt === 'number' ? val.createdAt : nowSec,
        expiresAt,
      },
    };
  }
}
