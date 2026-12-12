/* memory_edit 的 payload 校验（v37 旧版 + v43 新版）和 v43 的仓库校验（settings 的 repos_*、启动与换配置的 repos）。
 * 纯函数，单测在 scripts/memory-v43.test.mjs。v37 的校验原样搬来，一字未改。 */
import { BadRequestException } from '@nestjs/common';
import { MEMORY_BATCH_ACTIONS, MEMORY_EDIT_ACTIONS_V43, MEMORY_KINDS, MEMORY_SCOPES, type OutboxRequest, type TurnMemory, type TurnMemoryUsed } from '@shared/api.interface';
import { str } from './workbench.util';

const len = (v: unknown): number => Array.from(str(v)).length;
const isStr = (v: unknown): v is string => typeof v === 'string';

/* v43：memory_edit 的新 payload（payload.v === 43）。只挡形状不对的；能不能记、有没有冲突由 Covey 回执说 */
const MEMORY_FIELDS_V43: readonly string[] = ['v', 'action', 'keys', 'title', 'text', 'why', 'kind', 'scope', 'project_key', 'topic_key', 'repos', 'undo_token', 'base', 'ops', 'to'];
/* v53：accept 一条 AGENTS.md 建议时带的 to：agents 写进主目录 AGENTS.md（正文最多 600 字，一行要写清环境），memory 改记进记忆 */
const MEMORY_TO: readonly string[] = ['agents', 'memory'];
const NO_KEYS_V43: readonly string[] = ['add', 'accept_all', 'reject_all', 'undo', 'batch'];
/* batch（T1000 记忆画布）：一次最多几处（和 Covey 的 web_memory.BATCH_MAX 一样）；每处的字段 */
export const MEMORY_BATCH_MAX = 100;
const BATCH_FIELDS: readonly string[] = ['action', 'key', 'base', 'kind', 'text', 'title', 'why', 'scope', 'project_key', 'topic_key', 'confirm'];

/* batch 的每一处：形状不对的挡下；条目在不在、版本对不对由 Covey 一起校验（一处不行整批不存） */
function checkBatchOps(ops: unknown): void {
  if (!Array.isArray(ops) || !ops.length) throw new BadRequestException('memory_edit 的 batch 要 ops（至少一处）');
  if (ops.length > MEMORY_BATCH_MAX) throw new BadRequestException(`memory_edit 的 batch 一次最多 ${MEMORY_BATCH_MAX} 处`);
  ops.forEach((raw: unknown, i: number) => {
    const n: number = i + 1;
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new BadRequestException(`batch 的第 ${n} 处不是对象`);
    const op = raw as Record<string, unknown>;
    if (Object.keys(op).some((k: string) => !BATCH_FIELDS.includes(k))) throw new BadRequestException(`batch 的第 ${n} 处有不认识的字段`);
    const action: string = str(op.action);
    if (!(MEMORY_BATCH_ACTIONS as readonly string[]).includes(action)) throw new BadRequestException(`batch 的第 ${n} 处 action 不认识`);
    for (const [k, max] of [['key', 200], ['base', 200], ['title', 40], ['why', 200], ['project_key', 200], ['topic_key', 200], ['text', 200]] as const) {
      if (op[k] !== undefined && (!isStr(op[k]) || len(op[k]) > max)) throw new BadRequestException(`batch 的第 ${n} 处 ${k === 'text' ? '正文' : k}最多 ${max} 字`);
    }
    if (op.kind !== undefined && op.kind !== 'rule' && op.kind !== 'note') throw new BadRequestException(`batch 的第 ${n} 处只能记成规矩或资料`);
    if (op.scope !== undefined && !(MEMORY_SCOPES as readonly string[]).includes(str(op.scope))) throw new BadRequestException(`batch 的第 ${n} 处 scope 不认识`);
    if (op.confirm !== undefined && typeof op.confirm !== 'boolean') throw new BadRequestException(`batch 的第 ${n} 处 confirm 要是 true 或 false`);
    if (action === 'add') {
      if (!str(op.text).trim() || !op.kind || !op.scope) throw new BadRequestException(`batch 的第 ${n} 处 add 要 text、kind 和 scope`);
    } else if (!str(op.key) || !str(op.base)) throw new BadRequestException(`batch 的第 ${n} 处要 key 和 base`);
    if (action === 'move' && !op.scope) throw new BadRequestException(`batch 的第 ${n} 处 move 要 scope`);
  });
}

function checkMemoryEditV43(payload: Record<string, unknown>): void {
  if (Object.keys(payload).some((k: string) => !MEMORY_FIELDS_V43.includes(k))) throw new BadRequestException('memory_edit 有不认识的字段');
  const action: string = str(payload.action);
  if (!(MEMORY_EDIT_ACTIONS_V43 as readonly string[]).includes(action)) throw new BadRequestException('memory_edit 的 action 不认识');
  const keys: unknown = payload.keys;
  if (!Array.isArray(keys) || !keys.every((k: unknown) => isStr(k) && k.length > 0 && len(k) <= 200)) throw new BadRequestException('memory_edit 的 keys 要是文字列表（每个 1–200 字）');
  if (keys.length > 200) throw new BadRequestException('memory_edit 的 keys 最多 200 个');
  if (!keys.length && !NO_KEYS_V43.includes(action)) throw new BadRequestException('memory_edit 要 keys');
  for (const [k, max] of [['title', 40], ['why', 200], ['project_key', 200], ['topic_key', 200], ['base', 200]] as const) {
    if (payload[k] !== undefined && (!isStr(payload[k]) || len(payload[k]) > max)) throw new BadRequestException(`memory_edit 的 ${k} 最多 ${max} 字`);
  }
  if (payload.kind !== undefined && !(MEMORY_KINDS as readonly string[]).includes(str(payload.kind))) throw new BadRequestException('memory_edit 的 kind 不认识');
  if (payload.scope !== undefined && !(MEMORY_SCOPES as readonly string[]).includes(str(payload.scope))) throw new BadRequestException('memory_edit 的 scope 不认识');
  if (payload.to !== undefined) {
    if (!MEMORY_TO.includes(str(payload.to))) throw new BadRequestException('memory_edit 的 to 要是 agents 或 memory');
    if (action !== 'accept') throw new BadRequestException('只有 accept 带 to');
  }
  if (payload.text !== undefined) {
    const long: boolean = payload.kind === 'decision' || payload.to === 'agents';
    const max: number = long ? 600 : 200;
    if (!isStr(payload.text) || len(payload.text) > max) throw new BadRequestException(`一条${payload.kind === 'decision' ? '决定' : payload.to === 'agents' ? 'AGENTS.md 建议' : '记忆'}最多 ${max} 字`);
  }
  if (payload.repos !== undefined) {
    const r: unknown = payload.repos;
    if (!Array.isArray(r) || r.length > 10 || !r.every((x: unknown) => isStr(x) && x.length > 0 && len(x) <= 64)) throw new BadRequestException('memory_edit 的 repos 最多 10 个、每个 1–64 字');
  }
  if (payload.undo_token !== undefined && (!isStr(payload.undo_token) || len(payload.undo_token) > 64)) throw new BadRequestException('memory_edit 的 undo_token 最多 64 字');
  if (action === 'undo' && !str(payload.undo_token)) throw new BadRequestException('undo 要 undo_token');
  // add 的标题可以不带：Covey 按正文起（T1000 起；记忆画布逐条发的旧路也不带）
  if (action === 'add') {
    if (!str(payload.text).trim()) throw new BadRequestException('add 要 text');
    if (!payload.kind || !payload.scope) throw new BadRequestException('add 要 kind 和 scope');
  }
  if (action === 'batch') checkBatchOps(payload.ops);
  else if (payload.ops !== undefined) throw new BadRequestException('只有 batch 带 ops');
}

/* v43：启动、换配置带的 repos（可选）：≤10 项，name 1–64 字，mode 是 read 或 write。返回错误文字，没问题返回 null */
export function launchReposError(v: unknown): string | null {
  if (v === undefined) return null;
  if (!Array.isArray(v) || v.length > 10) return 'repos 最多 10 项';
  for (const r of v as unknown[]) {
    const o = r as { name?: unknown; mode?: unknown } | null;
    if (!o || typeof o !== 'object' || !isStr(o.name) || !o.name || len(o.name) > 64) return 'repos 的 name 要是 1–64 字的文字';
    if (o.mode !== 'read' && o.mode !== 'write') return 'repos 的 mode 要是 read 或 write';
  }
  return null;
}

/* v43：settings 的 repos_set、repos_add、repos_remove、worktrees_prune。返回错误文字，没问题返回 null */
export function reposSettingsError(what: string, payload: Record<string, unknown>): string | null {
  const tooLong = (k: string, max: number): boolean => payload[k] !== undefined && (!isStr(payload[k]) || len(payload[k]) > max);
  if (what === 'repos_set') {
    if (!str(payload.name) || len(payload.name) > 64) return 'repos_set 要 name（最多 64 字）';
    if (tooLong('note', 200)) return 'repos_set 的 note 最多 200 字';
    if (payload.status !== undefined && !['active', 'readonly', 'frozen'].includes(str(payload.status))) return 'repos_set 的 status 要是 active、readonly 或 frozen';
    if (payload.write_mode !== undefined && !['worktree', 'inplace'].includes(str(payload.write_mode))) return 'repos_set 的 write_mode 要是 worktree 或 inplace';
  } else if (what === 'repos_add') {
    if (!str(payload.path).trim() || len(payload.path) > 500) return 'repos_add 要 path（最多 500 字）';
    if (tooLong('name', 64)) return 'repos_add 的 name 最多 64 字';
    if (tooLong('note', 200)) return 'repos_add 的 note 最多 200 字';
    if (payload.device !== undefined && payload.device !== '' && !DEVICE_ALIAS.test(str(payload.device))) return 'repos_add 的 device 要是设备名';
  } else if (what === 'repos_remove') {
    if (!str(payload.name) || len(payload.name) > 64) return 'repos_remove 要 name（最多 64 字）';
  } else if (what === 'worktrees_prune') {
    const p: unknown = payload.paths;
    if (!Array.isArray(p) || !p.every((x: unknown) => isStr(x) && x.length > 0 && len(x) <= 500)) return 'worktrees_prune 要 paths（文字列表，每个 1–500 字）';
    if (p.length > 50) return 'worktrees_prune 的 paths 最多 50 个';
  }
  return null;
}

const DEVICE_ALIAS = /^[a-z][a-z0-9-]{0,23}$/u;

/* v46：settings 的 device_add、device_set、device_remove、device_check（设备名单 devices.json）。返回错误文字，没问题返回 null。
   不收密码、私钥：ssh 只是地址（~/.ssh/config 的别名或 user@host 加选项），能不能连由 Covey 体检说 */
export function devicesSettingsError(what: string, payload: Record<string, unknown>): string | null {
  const line = (k: string, max: number): boolean =>
    payload[k] !== undefined && (!isStr(payload[k]) || len(payload[k]) > max || /[\r\n]/u.test(payload[k] as string));
  const key: string = what === 'device_add' ? 'name' : 'alias';
  if (!DEVICE_ALIAS.test(str(payload[key]))) return `${what} 要 ${key}：小写字母开头，只用小写字母、数字和 -，最多 24 个`;
  if (what === 'device_remove' || what === 'device_check') return null;
  if (line('title', 40)) return `${what} 的 title 最多 40 字、一行`;
  if (line('note', 60)) return `${what} 的 note 最多 60 字、一行`;
  if (line('ssh', 200)) return `${what} 的 ssh 最多 200 字、一行`;
  if (payload.access !== undefined && payload.access !== 'write' && payload.access !== 'read') return `${what} 的 access 要是 write 或 read`;
  for (const k of ['password', 'key', 'private_key', 'identity']) if (payload[k] !== undefined) return '不收密码和私钥：钥匙留在 ~/.ssh 里';
  return null;
}

/* v52：settings 的 home_config、home_file_save、home_file_restore、repo_rules_peek（主目录）；v54 加 home_check、home_set、home_switch_cancel
   （换主目录）；v55 加 home_snapshot_peek（历史里读一份快照的全文）。返回错误文字，没问题返回 null。
   这里只核形状；模板里的变量、文件哈希对不对、64 KB 以内由 Covey 核（core/home_files.py） */
const HOME_FILE_NAMES: readonly string[] = ['AGENTS.md', '.ignore'];
const HOME_SHA = /^([0-9a-f]{64})?$/u;
const HOME_SNAPSHOT = /^\d{8}-\d{6}-[0-9a-f]{8}\.md$/u;
const HOME_TEXT_MAX = 64 * 1024;

export function homeSettingsError(what: string, payload: Record<string, unknown>): string | null {
  const extra = (allowed: readonly string[]): string | undefined => Object.keys(payload).find((k: string) => k !== 'what' && !allowed.includes(k));
  if (what === 'home_config') {
    const keys: readonly string[] = ['runs_template', 'sessions_template', 'cache_env', 'run_scope'];
    const bad: string | undefined = extra(keys);
    if (bad) return `home_config 不认识 ${bad}`;
    if (!keys.some((k: string) => payload[k] !== undefined)) return 'home_config 要带要改的项';
    for (const k of ['runs_template', 'sessions_template']) {
      const v: unknown = payload[k];
      if (v !== undefined && (!isStr(v) || !v.startsWith('{home}/') || len(v) > 300 || /[\r\n\t]/u.test(v))) return `${k} 要是 {home}/ 开头、一行、最多 300 字的路径模板`;
    }
    if (payload.cache_env !== undefined && typeof payload.cache_env !== 'boolean') return 'cache_env 要是布尔';
    if (payload.run_scope !== undefined && payload.run_scope !== 'topic_day' && payload.run_scope !== 'turn') return 'run_scope 要是 topic_day 或 turn';
    return null;
  }
  if (what === 'home_check' || what === 'home_set') {
    // v54：换主目录。路径能不能用（家目录、系统目录、数据目录、能不能写）由 Covey 核（core/home.py check_home）
    if (extra(what === 'home_check' ? ['path'] : ['path', 'mode', 'add_rules', 'config'])) {
      return what === 'home_check' ? 'home_check 只带 path' : 'home_set 只带 path、mode、add_rules、config';
    }
    if (!isStr(payload.path) || !payload.path.trim() || len(payload.path) > 1000 || /[\r\n\t\0]/u.test(payload.path)) return `${what} 要 path（一行、最多 1000 字的完整路径）`;
    if (what === 'home_check') return null;
    if (payload.mode !== 'seed' && payload.mode !== 'adopt') return 'home_set 的 mode 要是 seed（Covey 新建）或 adopt（接管）';
    if (payload.add_rules !== undefined && typeof payload.add_rules !== 'boolean') return 'add_rules 要是布尔';
    if (payload.config !== undefined) {
      if (payload.config === null || typeof payload.config !== 'object' || Array.isArray(payload.config)) return 'home_set 的 config 要是产物目录设置';
      const config: Record<string, unknown> = payload.config as Record<string, unknown>;
      if (Object.keys(config).length) {
        const err: string | null = homeSettingsError('home_config', config);
        if (err) return err.replace('home_config', 'home_set 的 config');
      }
    }
    return null;
  }
  if (what === 'home_switch_cancel') {
    if (extra(['id'])) return 'home_switch_cancel 只带 id';
    if (!isStr(payload.id) || !/^hs-[0-9a-z-]{1,40}$/u.test(payload.id)) return 'home_switch_cancel 要 id（这次切换的）';
    return null;
  }
  if (what === 'repo_rules_peek') {
    if (extra(['name'])) return 'repo_rules_peek 只带 name';
    if (!str(payload.name) || len(payload.name) > 64) return 'repo_rules_peek 要 name（最多 64 字）';
    return null;
  }
  if (!HOME_FILE_NAMES.includes(str(payload.file))) return `${what} 的 file 要是 AGENTS.md 或 .ignore`;
  if (what === 'home_snapshot_peek') {
    // v55：历史里要对比时读一份快照的全文，什么都不改
    if (extra(['file', 'snapshot'])) return 'home_snapshot_peek 只带 file、snapshot';
    if (!isStr(payload.snapshot) || !HOME_SNAPSHOT.test(payload.snapshot)) return 'home_snapshot_peek 要 snapshot（历史里的一份）';
    return null;
  }
  if (!isStr(payload.base_sha) || !HOME_SHA.test(payload.base_sha)) return `${what} 要 base_sha（打开时的 sha256，文件不存在是空串）`;
  if (what === 'home_file_save') {
    if (extra(['file', 'base_sha', 'own', 'text'])) return 'home_file_save 只带 file、base_sha、own 或 text';
    if ((payload.own === undefined) === (payload.text === undefined)) return 'home_file_save 要 own（自己的约定）或 text（整份）中的一个';
    if (payload.own !== undefined && payload.file !== 'AGENTS.md') return '.ignore 只收 text';
    const body: unknown = payload.own ?? payload.text;
    if (!isStr(body) || new TextEncoder().encode(body).length > HOME_TEXT_MAX) return '内容要是不超过 64 KB 的文字';
    return null;
  }
  if (what === 'home_file_restore') {
    if (extra(['file', 'base_sha', 'snapshot'])) return 'home_file_restore 只带 file、base_sha、snapshot';
    if (!isStr(payload.snapshot) || !HOME_SNAPSHOT.test(payload.snapshot)) return 'home_file_restore 要 snapshot（历史里的一份）';
    return null;
  }
  return null;
}

/* v57：settings 的 role_rule_save、role_rule_reset、role_rule_restore（管家、负责人规则后面的「我的追加」）。只核形状；
   追加最多 1500 字（去掉首尾空白后）、sha 对不对、历史里有没有这一份由 Covey 核（core/role_rules.py） */
const RULE_ROLE_NAMES: readonly string[] = ['butler', 'lead'];
const ROLE_RULE_TEXT_MAX = 4000;
const ROLE_RULE_KEPT = /^(butler|lead)-\d{8}-\d{6}\.md$/u;

export function roleRuleSettingsError(what: string, payload: Record<string, unknown>): string | null {
  const allowed: Record<string, readonly string[]> = {
    role_rule_save: ['role', 'text', 'base_sha'], role_rule_reset: ['role', 'base_sha'], role_rule_restore: ['role', 'name', 'base_sha'],
  };
  const keys: readonly string[] | undefined = allowed[what];
  if (!keys) return `不认识的 ${what}`;
  const bad: string | undefined = Object.keys(payload).find((k: string) => k !== 'what' && !keys.includes(k));
  if (bad) return `${what} 只带 ${keys.join('、')}`;
  if (!RULE_ROLE_NAMES.includes(str(payload.role))) return `${what} 的 role 要是 butler（管家）或 lead（负责人）`;
  if (!isStr(payload.base_sha) || !HOME_SHA.test(payload.base_sha)) return `${what} 要 base_sha（读到的追加的 sha256，没有追加是空串）`;
  if (what === 'role_rule_save' && (!isStr(payload.text) || len(payload.text) > ROLE_RULE_TEXT_MAX)) return '追加要是文字（最多 1500 字）';
  if (what === 'role_rule_restore' && (!isStr(payload.name) || !ROLE_RULE_KEPT.test(payload.name) || !payload.name.startsWith(`${str(payload.role)}-`))) {
    return 'role_rule_restore 要 name（这个角色历史里的一份）';
  }
  return null;
}

/* v37：memory_edit 的 payload（改主记忆，Covey 的 app/web/web_memory.py edit）。不带 topic_key、project_key；正文最多 200 字（和 Covey 一样，
   这里先拦下明显不对的，具体能不能记、有没有重复由 Covey 回执说） */
const MEMORY_ACTIONS: readonly string[] = ['add', 'edit', 'pin', 'unpin', 'delete', 'keep', 'drop'];
const MEMORY_KEY = /^(principle:p[0-9a-f]{6}|knowledge:k[0-9a-f]{6}|candidate:c[0-9a-f]{8})$/u;
const MEMORY_FIELDS: readonly string[] = ['action', 'key', 'what', 'scope', 'workspace', 'text', 'base', 'knowledge_kind', 'why'];
const MEMORY_TEXT = 200;

export function checkMemoryEdit(payload: Record<string, unknown>, req: OutboxRequest): void {
  if (str(req.topic_key) || str(req.project_key)) throw new BadRequestException('memory_edit 不带 topic_key、project_key');
  // v43：带 v: 43 走新校验；没有 v 的是 v37 旧网页，下面一字未改
  if (payload.v === 43) return checkMemoryEditV43(payload);
  if (Object.keys(payload).some((k: string) => !MEMORY_FIELDS.includes(k))) throw new BadRequestException('memory_edit 有不认识的字段');
  const action: string = str(payload.action);
  if (!MEMORY_ACTIONS.includes(action)) throw new BadRequestException('memory_edit 的 action 不认识');
  const long = (k: string): boolean => payload[k] !== undefined && Array.from(str(payload[k])).length > MEMORY_TEXT;
  if (['text', 'base', 'why'].some(long)) throw new BadRequestException(`一条记忆最多 ${MEMORY_TEXT} 字`);
  if (str(payload.workspace).length > 200 || str(payload.knowledge_kind).length > 20) throw new BadRequestException('memory_edit 的字段太长');
  if (action === 'add') {
    if (payload.what !== 'principle' && payload.what !== 'knowledge') throw new BadRequestException('要选记成原则还是知识条目');
    if (payload.scope !== 'global' && payload.scope !== 'workspace') throw new BadRequestException('要选记在全局还是某个工作区');
    if (payload.scope === 'workspace' && !str(payload.workspace).trim()) throw new BadRequestException('要选记在哪个工作区');
    if (!str(payload.text).trim()) throw new BadRequestException('记忆的正文是空的');
    return;
  }
  if (!MEMORY_KEY.test(str(payload.key))) throw new BadRequestException('memory_edit 的 key 不合法');
  if (action === 'edit' && !str(payload.text).trim()) throw new BadRequestException('记忆的正文是空的');
}

/** v43：一轮的 memory（Covey app/web/web_turns.py memory_of：带了几条、说用到的 {code,title}（旧的只有标题）、带的全部短码），只留认得的形状；没有或不像就是 null */
export function turnMemoryOf(v: unknown): TurnMemory | null {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
  const o = v as Record<string, unknown>;
  const count: number = typeof o.count === 'number' && Number.isFinite(o.count) && o.count >= 0 ? Math.floor(o.count) : 0;
  const texts = (x: unknown, most: number, chars: number): string[] =>
    (Array.isArray(x) ? x : []).filter((t): t is string => typeof t === 'string' && t.length > 0).slice(0, most).map((t: string) => t.slice(0, chars));
  // used：新 Bridge 发 [{code, title}]（code 可能是空串），旧 Bridge 只发标题字符串；两种都收，转成对象
  const used: TurnMemoryUsed[] = (Array.isArray(o.used) ? o.used : [])
    .map((u: unknown): TurnMemoryUsed | null => {
      if (typeof u === 'string') return u ? { code: '', title: u.slice(0, 80) } : null;
      if (!u || typeof u !== 'object' || Array.isArray(u)) return null;
      const r = u as Record<string, unknown>;
      const title: string = typeof r.title === 'string' ? r.title.slice(0, 80) : '';
      const code: string = typeof r.code === 'string' ? r.code.slice(0, 16) : '';
      return title || code ? { code, title } : null;
    })
    .filter((u: TurnMemoryUsed | null): u is TurnMemoryUsed => u !== null)
    .slice(0, 40);
  const codes: string[] = texts(o.codes, 40, 16);
  if (!count && !used.length && !codes.length) return null;
  return { count, used, codes };
}
