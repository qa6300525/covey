/**
 * 分享长图与只读网页的纯前端隐私脱敏与分块涂红引擎（零外部依赖，前后端共用单测可直接导入）：
 * - 内置多类敏感信息正则（PEM 私钥、Bearer/Basic/Cookie 认证、JWT、平台密钥与 Slack webhook、
 *   中英文密钥口令赋值、敏感环境变量、飞书 ID、手机号、身份证号、私网/回环 IP、内网域名、邮箱、
 *   Unix/Windows 路径、内网数据表标识、内部开发分支），并排除常见研发误伤；
 * - 网页导出与长图共用同一套“去行内格式后再匹配”的块级脱敏结果，解决粗体/行内代码/跨行换行漏脱敏、
 *   附图 alt 漏脱敏与敏感链接破坏 href 的问题；
 * - 支持全量自动脱敏、单条误伤还原、原文复原切换，以及按区块 ID 手动点击涂红/取消。
 */
import type { ShareDocumentInput, ShareImage, ShareTurn } from '@shared/shareHtml';

export const REDACT_INLINE_TOKEN = '[[已脱敏]]';
export const REDACT_BLOCK_TOKEN = '[[已隐私涂红]]';

export interface SensitiveRule {
  readonly id: string;
  readonly label: string;
  readonly pattern: RegExp;
  readonly accept?: (text: string, start: number, end: number) => boolean;
}

const HTTP_URL_PREFIX_RE = /https?:\/\/[^\s"'`<>()]*$/iu;
const AUTH_HEADER_PREFIX_RE = /authorization[ \t]*:[ \t]*$/iu;
const CJK_CHAR_RE = /[\u4e00-\u9fff]/u;
const TRIVIAL_ASSIGN_VALUES = new Set(['true', 'false', 'null', 'none', 'undefined', 'yes', 'no', 'on', 'off']);
const BEARER_DOC_WORDS = new Set([
  'authentication', 'authorization', 'token', 'tokens', 'credential', 'credentials',
  'scheme', 'header', 'headers', 'format', 'prefix', 'string', 'value', 'placeholder',
]);
const NON_SECRET_ENV_SUFFIXES = new Set([
  'ENABLED', 'DISABLED', 'MODE', 'TYPE', 'COUNT', 'LIMIT', 'SIZE', 'LEN', 'LENGTH',
  'TTL', 'EXPIRES', 'TIMEOUT', 'MAX', 'MIN', 'STRATEGY', 'PROVIDER', 'HEADER', 'FIELD',
  'NAME', 'ALGO', 'FORMAT', 'LEVEL', 'DEBUG', 'FLAG', 'REQUIRED', 'OPTIONAL', 'STRICT',
]);
const NON_SECRET_TOKEN_PREFIXES = new Set([
  'NEXT', 'PREV', 'PREVIOUS', 'PAGE', 'CONTINUATION', 'CURSOR', 'SYNC', 'RESUME', 'SCROLL',
  'MAX', 'MIN', 'NUM', 'TOTAL', 'INPUT', 'OUTPUT', 'PROMPT', 'COMPLETION', 'CACHED',
  'REASONING', 'THINKING', 'USED', 'SPENT', 'LEFT', 'REMAINING', 'BUDGET', 'LIMIT', 'COUNT',
  'CONTEXT', 'WINDOW',
]);
const NON_SECRET_KEY_PREFIXES = new Set([
  'PRIMARY', 'FOREIGN', 'SORT', 'CACHE', 'SHARD', 'PARTITION', 'PUBLIC', 'PUB', 'TOPIC',
  'ROW', 'HASH', 'INDEX', 'GROUP', 'JOIN', 'BUCKET', 'OBJECT', 'FILE', 'PATH', 'HOT',
  'UNIQUE', 'COMPOSITE', 'LOOKUP', 'ORDER', 'METRIC', 'STATE', 'ROUTE', 'MENU', 'TAB',
  'PROP', 'MAP', 'DATA', 'ITEM', 'NODE', 'REACT', 'VIEW', 'ENTER', 'ESCAPE', 'SHIFT',
  'CTRL', 'ALT', 'META', 'ARROW', 'SHORTCUT', 'STORAGE', 'LOCAL', 'TRANSLATION', 'I18N',
  'LANG', 'LOCALE', 'CONFIG', 'OPTION', 'SETTING', 'FIELD', 'COLUMN', 'TABLE', 'RECORD',
  'ENTRY', 'EVENT', 'ACTION', 'MESSAGE', 'ERROR', 'STATUS', 'TYPE', 'KIND', 'NAME', 'ID',
  'TEST', 'MOCK', 'DEFAULT', 'FALLBACK', 'PARENT', 'CHILD', 'ROOT', 'BASE', 'NEXT', 'PREV',
  'CURRENT', 'ACTIVE', 'SELECTED', 'TARGET', 'SOURCE', 'FROM', 'TO', 'OLD', 'NEW',
]);
const HIGH_CONF_KEY_PREFIXES = new Set([
  'API', 'ACCESS', 'PRIVATE', 'SIGNING', 'APP', 'SESSION', 'AUTH', 'SECRET', 'MASTER',
  'ENCRYPT', 'ENCRYPTION', 'DECRYPT', 'LICENSE', 'CLIENT', 'SERVICE', 'WEBHOOK', 'OAUTH',
  'SSH', 'TLS', 'SSL', 'HMAC', 'AES', 'RSA', 'JWT',
]);
const EXPLICIT_SECRET_COMPOUNDS = new Set([
  'APIKEY', 'ACCESSKEY', 'PRIVATEKEY', 'SIGNINGKEY', 'APPKEY', 'SECRETKEY', 'SESSIONKEY',
  'AUTHKEY', 'MASTERKEY', 'CLIENTKEY', 'PASSKEY', 'APITOKEN', 'ACCESSTOKEN', 'REFRESHTOKEN',
  'AUTHTOKEN', 'SESSIONTOKEN', 'BOTTOKEN', 'IDTOKEN', 'PRIVATETOKEN', 'OAUTHTOKEN',
  'CLIENTSECRET', 'APPSECRET', 'APISECRET', 'AUTHSECRET', 'SESSIONSECRET', 'SIGNINGSECRET',
  'WEBHOOKSECRET', 'USERPASSWORD', 'DBPASSWORD', 'ROOTPASSWORD', 'ADMINPASSWORD', 'AUTHPASSWORD',
]);
const CODE_MEMBER_ACCESS_RE = /^[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)+$/u;
const CURL_NON_SECRET_GROUPS = new Set([
  'root', 'wheel', 'staff', 'nobody', 'nogroup', 'www-data', 'daemon', 'users', 'admin',
]);
const SECRET_ENV_SINGLE_WORDS = new Set([
  'SECRET', 'PASSWD', 'PASSWORD', 'PASS', 'TOKEN', 'COOKIE', 'CREDENTIAL', 'CREDENTIALS',
  'WEBHOOK', 'APIKEY', 'ACCESSKEY', 'PRIVATEKEY', 'SIGNINGKEY', 'APPKEY',
  'SESSIONID', 'SESSIONKEY', 'SESSIONSECRET',
]);
const DOMAIN_FILE_EXTS = new Set([
  'json', 'yml', 'yaml', 'toml', 'ini', 'env', 'conf', 'cfg', 'txt', 'md', 'js', 'ts',
  'jsx', 'tsx', 'mjs', 'cjs', 'py', 'rb', 'go', 'rs', 'java', 'kt', 'class', 'css', 'scss',
  'html', 'xml', 'sh', 'zsh', 'bash', 'log', 'lock', 'bak', 'sql', 'csv', 'properties',
  'example', 'sample', 'template', 'key', 'pub', 'crt', 'pem', 'dist',
]);
const CODE_DOMAIN_ROOTS = new Set([
  'this', 'self', 'super', 'window', 'document', 'global', 'globalthis', 'process',
  'module', 'exports', 'console', 'object', 'array', 'string', 'number', 'math', 'json',
  'jdk', 'java', 'javax', 'sun', 'kotlin', 'android', 'system', 'std', 'core', 'alloc',
  'react', 'node', 'vue', 'angular', 'django', 'flask', 'spring',
]);
const GIT_PREFIX_WORDS = new Set([
  'feat', 'fix', 'chore', 'hotfix', 'topic', 'docs', 'style', 'refactor', 'perf', 'test', 'build', 'ci', 'revert',
]);
const PHONE_UNIT_AFTER_RE = /^[ \t]*(?:字节|bytes?|kb|mb|gb|tb|ms|ns|us|μs|tokens?\b)/iu;
const API_TOKEN_PREFIX_RE = /^(?:sk-(?:proj-|live-|test-)?|[rs]k_(?:live|test)_|gh[pousr]_|github_pat_|glpat-|(?:xoxe\.)?xox[baprs]-|xapp-|AIza|hf_|npm_|pypi-|AKIA|ASIA|ABIA|ACCA|ur-|t-|u-)/u;
const PUBLIC_NON_TABLE_WORDS = new Set([
  'static', 'void', 'class', 'final', 'const', 'function', 'method', 'field',
  'property', 'interface', 'enum', 'struct', 'type', 'default', 'export', 'import',
  'async', 'return', 'new', 'this', 'super', 'prototype', 'length', 'tostring',
  'valueof', 'html', 'css', 'js', 'ts', 'json', 'png', 'svg', 'jpg', 'ico', 'txt', 'md',
  'key', 'pem', 'crt', 'cer', 'pub', 'cert', 'der', 'p12', 'pfx', 'yml', 'yaml', 'xml',
  'pdf', 'zip', 'tar', 'gz', 'sh', 'py', 'go', 'rs', 'java', 'map', 'woff', 'woff2', 'ttf',
  'webp', 'gif', 'mp4', 'mp3', 'lock', 'log', 'env', 'conf', 'cfg', 'ini', 'toml', 'sql',
  'csv', 'bak', 'tmp', 'dist', 'build', 'assets', 'dir', 'folder', 'path', 'url', 'api',
  'repo', 'package', 'index', 'main', 'app',
]);

function splitIdentWords(name: string): string[] {
  return name
    .replace(/-/gu, '_')
    .replace(/([a-z0-9])([A-Z])/gu, '$1_$2')
    .replace(/([A-Z]+)([A-Z][a-z])/gu, '$1_$2')
    .split('_')
    .filter(Boolean)
    .map((w: string) => w.toUpperCase());
}

function classifySecretKey(rawKey: string): { sensitive: boolean; minLen: number; needAlpha: boolean } {
  const clean: string = stripOuterQuotes(rawKey).replace(/^[_-]+|[_-]+$/gu, '');
  const words: string[] = splitIdentWords(clean);
  if (!words.length) return { sensitive: false, minLen: 3, needAlpha: false };
  const last: string = words[words.length - 1];
  if (words.length >= 2 && NON_SECRET_ENV_SUFFIXES.has(last)) {
    return { sensitive: false, minLen: 3, needAlpha: false };
  }
  if (last === 'PASSWORD' || last === 'PASSWD') {
    return { sensitive: true, minLen: 3, needAlpha: false };
  }
  if (last === 'SECRET') {
    return { sensitive: true, minLen: words.length === 1 ? 6 : 3, needAlpha: false };
  }
  if (last === 'TOKEN') {
    if (words.length === 1) return { sensitive: true, minLen: 8, needAlpha: true };
    const prev: string = words[words.length - 2];
    if (NON_SECRET_TOKEN_PREFIXES.has(prev) || NON_SECRET_TOKEN_PREFIXES.has(words[0])) {
      return { sensitive: false, minLen: 3, needAlpha: false };
    }
    return { sensitive: true, minLen: 3, needAlpha: false };
  }
  if (last === 'KEY') {
    if (words.length < 2) return { sensitive: false, minLen: 3, needAlpha: false };
    const prev: string = words[words.length - 2];
    if (HIGH_CONF_KEY_PREFIXES.has(prev)) {
      return { sensitive: true, minLen: 3, needAlpha: false };
    }
    if (NON_SECRET_KEY_PREFIXES.has(prev) || NON_SECRET_KEY_PREFIXES.has(words[0])) {
      return { sensitive: false, minLen: 3, needAlpha: false };
    }
    return { sensitive: true, minLen: 6, needAlpha: false };
  }
  if (last === 'PAT' && words.length >= 2) {
    return { sensitive: true, minLen: 8, needAlpha: false };
  }
  if (words.length === 1 && EXPLICIT_SECRET_COMPOUNDS.has(words[0])) {
    return { sensitive: true, minLen: 3, needAlpha: false };
  }
  return { sensitive: false, minLen: 3, needAlpha: false };
}

function isSensitiveEnvName(name: string): boolean {
  const words: string[] = splitIdentWords(name);
  if (!words.length) return false;
  const last: string = words[words.length - 1];
  if (words.length >= 2 && NON_SECRET_ENV_SUFFIXES.has(last)) return false;
  if (last === 'TOKEN' && words.length >= 2 && (NON_SECRET_TOKEN_PREFIXES.has(words[words.length - 2]) || NON_SECRET_TOKEN_PREFIXES.has(words[0]))) {
    return false;
  }
  for (let i = 0; i < words.length; i += 1) {
    const w: string = words[i];
    if (SECRET_ENV_SINGLE_WORDS.has(w)) return true;
    if (w === 'PWD' && words.length >= 2) return true;
    const next: string = words[i + 1] ?? '';
    if ((w === 'API' || w === 'ACCESS' || w === 'PRIVATE' || w === 'SIGNING' || w === 'APP') && next === 'KEY') return true;
    if (w === 'SESSION' && (next === 'ID' || next === 'KEY' || next === 'SECRET')) return true;
    if (w === 'AUTH' && (next === 'TOKEN' || next === 'KEY' || next === 'SECRET' || next === 'PASS' || next === 'PASSWD' || next === 'PASSWORD' || next === 'CODE')) return true;
  }
  return false;
}

function isCodeExprValue(rawVal: string, text: string, end: number): boolean {
  const trimmed: string = rawVal.trim();
  if (!trimmed || trimmed.startsWith('"') || trimmed.startsWith("'")) return false;
  if (text[end] === '(') return true;
  return CODE_MEMBER_ACCESS_RE.test(trimmed) && !trimmed.startsWith('eyJ');
}

function stripOuterQuotes(s: string): string {
  const t: string = s.trim();
  if ((t.startsWith('"') && t.endsWith('"')) || (t.startsWith("'") && t.endsWith("'"))) {
    return t.slice(1, -1).trim();
  }
  return t;
}

function isPlausibleSecretValue(rawVal: string, minLen = 3): boolean {
  const val: string = stripOuterQuotes(rawVal);
  if (val.length < minLen) return false;
  if (CJK_CHAR_RE.test(val)) return false;
  if (TRIVIAL_ASSIGN_VALUES.has(val.toLowerCase())) return false;
  return true;
}

/** 内置敏感信息规则：覆盖凭据、私钥、令牌、认证头、口令赋值、命令行密钥参数、个人标识、内网地址/域名与本机路径 */
export const SENSITIVE_RULES: readonly SensitiveRule[] = [
  {
    id: 'pem_key',
    label: 'PEM 私钥',
    // 禁止跨越下一个 BEGIN 头回溯，同时覆盖 PGP 私钥块及无 END 且正文含空行的半截私钥
    pattern: /-----BEGIN (?:[A-Z0-9 ]{1,32} )?PRIVATE KEY(?: BLOCK)?-----(?:(?:(?!-----BEGIN )[\s\S])*?-----END (?:[A-Z0-9 ]{1,32} )?PRIVATE KEY(?: BLOCK)?-----|(?:(?:[ \t]*\n)+[ \t]*[A-Za-z0-9+/=]{16,})+)?/gu,
  },
  {
    id: 'bearer',
    label: 'Bearer 令牌',
    pattern: /(?<![A-Za-z0-9])(?:Bearer|(?:Authorization|authorization)[ \t]*:[ \t]*(?:token|Token))(?:[ \t]+|[ \t]*\n[ \t]*)[A-Za-z0-9._~+/=-]{8,}/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      const val: string = raw.replace(/^(?:Bearer|authorization[ \t]*:[ \t]*token)\s+/iu, '');
      if (BEARER_DOC_WORDS.has(val.toLowerCase())) return false;
      if (/^authorization/iu.test(raw)) return !/^[a-z]+$/u.test(val);
      const before: string = text.slice(Math.max(0, start - 32), start);
      if (AUTH_HEADER_PREFIX_RE.test(before)) return true;
      return !/^[a-z]+$/u.test(val);
    },
  },
  {
    id: 'basic_auth',
    label: 'Basic 认证头',
    pattern: /(?<![A-Za-z0-9])Basic(?:[ \t]+|[ \t]*\n[ \t]*)[A-Za-z0-9+/]{8,}={0,2}(?![A-Za-z0-9+/=])/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const before: string = text.slice(Math.max(0, start - 32), start);
      if (AUTH_HEADER_PREFIX_RE.test(before)) return true;
      const val: string = text.slice(start, end).replace(/^Basic\s+/u, '');
      return val.endsWith('=') || (/[0-9+/]/u.test(val) && /[a-z]/u.test(val) && /[A-Z]/u.test(val));
    },
  },
  {
    id: 'cookie_header',
    label: 'Cookie 会话',
    pattern: /(?<![A-Za-z0-9])(?:Set-)?Cookie[ \t]*:[ \t]*[A-Za-z0-9_.-]+=[^\s;'"`<>，。；：、（）！？【】《》]+(?:[ \t]*;[ \t]*[A-Za-z0-9_.-]+(?:=[^\s;'"`<>，。；：、（）！？【】《》]+)?)*/giu,
  },
  {
    id: 'jwt',
    label: 'JWT 令牌',
    // 左边界挡住自身可吞字符 _/-，避免在 eyJ_ / eyJ- 长串上出现平方级重扫，同时保留前导下划线包裹拦截
    pattern: /(?<![A-Za-z0-9_-])_*eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])/gu,
  },
  {
    id: 'slack_webhook',
    label: 'Webhook 地址',
    pattern: /https:\/\/hooks\.slack\.com\/services\/[A-Za-z0-9/_-]{10,}/gu,
  },
  {
    id: 'api_token',
    label: '平台密钥令牌',
    // 前缀型密钥不用 \b（正则把 _ 视为单词字符，会放过紧贴下划线的令牌），改为非字母数字边界并在 accept 挡住普通标识符
    pattern: /(?<![A-Za-z0-9])(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{8,}|[rs]k_(?:live|test)_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{12,}|(?:xoxe\.)?xox[baprs]-[A-Za-z0-9-]{8,}|xapp-[A-Za-z0-9-]{12,}|AIza[0-9A-Za-z_-]{30,48}|hf_[A-Za-z0-9]{20,}|npm_[A-Za-z0-9]{20,}|pypi-[A-Za-z0-9_-]{24,}|(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{12,}|(?:ur|t|u)-[A-Za-z0-9]{16,}(?:\.[A-Za-z0-9_-]{4,})?)(?![A-Za-z0-9])/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      const payload: string = raw.replace(API_TOKEN_PREFIX_RE, '');
      const prev: string = start > 0 ? text[start - 1] : '';
      if (raw.startsWith('t-') || raw.startsWith('u-') || raw.startsWith('ur-')) {
        if (prev === '-') return false;
        return /[A-Za-z]/u.test(payload) && /\d/u.test(payload);
      }
      if (prev === '-' && !/[A-Z0-9]/u.test(payload)) return false;
      if (prev === '_') {
        let p: number = start - 1;
        while (p >= 0 && text[p] === '_') p -= 1;
        const embeddedInIdent: boolean = p >= 0 && /[A-Za-z0-9]/u.test(text[p]);
        if (/^(?:AKIA|ASIA|ABIA|ACCA)/u.test(raw)) {
          if (payload.length !== 16) return false;
          return !embeddedInIdent || /\d/u.test(payload);
        }
        if (/^[rs]k_(?:live|test)_/u.test(raw)) {
          if (embeddedInIdent) return payload.length >= 16 && /[A-Z]/u.test(payload) && /\d/u.test(payload);
          return /[A-Z0-9]/u.test(payload);
        }
        if (embeddedInIdent || raw.startsWith('github_pat_')) {
          return /[A-Z0-9]/u.test(payload);
        }
      }
      return true;
    },
  },
  {
    id: 'secret_kv',
    label: '密钥或口令赋值',
    // 左边界挡住自身可吞字符并限定键前缀长度，覆盖任意前缀 + TOKEN/SECRET/KEY/PASSWORD/PAT 及引号键名写法
    pattern: /(?:"[a-z0-9_-]{0,64}(?:token|secret|key|password|passwd|pat)_*"|'[a-z0-9_-]{0,64}(?:token|secret|key|password|passwd|pat)_*'|(?<![A-Za-z0-9_-])[a-z0-9_-]{0,64}(?:token|secret|key|password|passwd|pat)_*(?![A-Za-z0-9_-]))[ \t]*[:：=][ \t]*(?:\n[ \t]*)?(?:"[^"\n]{3,}"|'[^'\n]{3,}'|[^\s,;'"`<>()&{}，。；：、（）！？【】《》]{3,})|(?:密码|口令|密钥|私钥|令牌)[ \t]*[：:][ \t]*(?:\n[ \t]*)?(?=[A-Za-z0-9_!@#$%^&*.~+/=-]{4,})[^\s，。；：、（）！？【】《》,;'"`<>()&{}]+/giu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      const sepMatch = /[:：=]/u.exec(raw);
      if (!sepMatch) return false;
      const keyPart: string = raw.slice(0, sepMatch.index).trim();
      const valPart: string = raw.slice(sepMatch.index + 1).trim();
      if (/^(?:密码|口令|密钥|私钥|令牌)$/u.test(keyPart)) {
        return isPlausibleSecretValue(valPart, 4);
      }
      const cls = classifySecretKey(keyPart);
      if (!cls.sensitive) return false;
      if (isCodeExprValue(valPart, text, end)) return false;
      if (cls.needAlpha && !/[A-Za-z]/u.test(stripOuterQuotes(valPart))) return false;
      return isPlausibleSecretValue(valPart, cls.minLen);
    },
  },
  {
    id: 'url_secret_param',
    label: 'URL 查询密钥参数',
    pattern: /(?<=[?&])(?:key|sig|signature|x-amz-signature|x-amz-security-token|x-goog-signature|auth|secret|token|apikey|api[_-]?key|access[_-]?token)=[^&\s,;'"`<>()[\]{}，。；：、（）！？【】《》]{6,}/giu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      const eqIdx: number = raw.indexOf('=');
      if (eqIdx <= 0) return false;
      const param: string = raw.slice(0, eqIdx).toLowerCase();
      const val: string = raw.slice(eqIdx + 1);
      if (!isPlausibleSecretValue(val, 6)) return false;
      if (param === 'key' || param === 'auth') {
        return val.length >= 16 || (val.length >= 8 && (/\d/u.test(val) || (/[a-z]/u.test(val) && /[A-Z]/u.test(val))));
      }
      return true;
    },
  },
  {
    id: 'url_credentials',
    label: '链接内嵌口令',
    pattern: /(?<![A-Za-z0-9])(?:https?|postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqps?|ftp|ftps|sftp|smtp|smtps|ldap|ldaps|clickhouse|mssql|sqlserver|oracle):\/\/[^:/\s@"'`<>]{1,64}:[^@\s/"'`<>]{1,128}@/giu,
  },
  {
    id: 'cli_secret_flag',
    label: '命令行密钥参数',
    pattern: /(?:^|(?<=[\s(]))(?:--(?:api[-_]?key|access[-_]?token|refresh[-_]?token|auth[-_]?token|session[-_]?token|secret[-_]?key|client[-_]?secret|app[-_]?secret|private[-_]?key|signing[-_]?key|password|passwd|secret|token)(?:[ \t]*=[ \t]*|[ \t]+)(?:"[^"\n]{3,}"|'[^'\n]{3,}'|[^\s,;'"`<>()&{}，。；：、（）！？【】《》]{3,})|(?:-u|--user)[ \t]+(?:"[^"\n:]+:[^"\n]{3,}"|'[^'\n:]+:[^'\n]{3,}'|[^\s:,'"<>`]+:[^\s,;'"`<>()&{}，。；：、（）！？【】《》]{3,}))/giu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      const m = /^(--?[a-z0-9_-]+)(?:[ \t]*=[ \t]*|[ \t]+)([\s\S]+)$/iu.exec(raw);
      if (!m) return false;
      const flag: string = m[1].toLowerCase();
      const val: string = stripOuterQuotes(m[2]);
      if (!val || val.startsWith('-')) return false;
      if (flag === '-u' || flag === '--user') {
        const colonIdx: number = val.indexOf(':');
        if (colonIdx <= 0) return false;
        const user: string = val.slice(0, colonIdx);
        const pass: string = val.slice(colonIdx + 1);
        if (!pass || /^\d+$/u.test(pass) || pass === user || CURL_NON_SECRET_GROUPS.has(pass.toLowerCase())) return false;
        return isPlausibleSecretValue(pass, 3);
      }
      if ((flag === '--token' || flag === '--secret') && val.length < 8) return false;
      return isPlausibleSecretValue(val, 3);
    },
  },
  {
    id: 'env_assign',
    label: '敏感环境变量赋值',
    pattern: /(?<![A-Za-z0-9_])_*[A-Za-z][A-Za-z0-9_]{1,80}=(?:"[^"\n]+"|'[^'\n]+'|[^\s,;'"`<>()&{}，。；：、（）！？【】《》]+)/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      const eqIdx: number = raw.indexOf('=');
      if (eqIdx <= 0) return false;
      const name: string = raw.slice(0, eqIdx);
      const val: string = raw.slice(eqIdx + 1);
      if (isCodeExprValue(val, text, end)) return false;
      const cls = classifySecretKey(name);
      if (cls.sensitive) {
        if (cls.needAlpha && !/[A-Za-z]/u.test(stripOuterQuotes(val))) return false;
        return isPlausibleSecretValue(val, cls.minLen);
      }
      if (!isSensitiveEnvName(name)) return false;
      return isPlausibleSecretValue(val, 1);
    },
  },
  {
    id: 'feishu_id',
    label: '飞书会话或用户 ID',
    pattern: /(?<![A-Za-z0-9])(?:ou|oc)_[0-9a-fA-F]{16,}(?![A-Za-z0-9])/gu,
  },
  {
    id: 'cn_id_card',
    label: '身份证号',
    pattern: /(?<![0-9A-Za-z_])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z_])/gu,
  },
  {
    id: 'cn_phone',
    label: '手机号',
    pattern: /(?<![0-9A-Za-z_-])(?:\+?86[\s-]?)?1[3-9]\d{9}(?![0-9A-Za-z_-])/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const raw: string = text.slice(start, end);
      if (raw.startsWith('+') || raw.startsWith('86') || /[\s-]/u.test(raw)) return true;
      const after: string = text.slice(end, Math.min(text.length, end + 16));
      if (PHONE_UNIT_AFTER_RE.test(after)) return false;
      return true;
    },
  },
  {
    id: 'private_ip',
    label: '私网与回环 IP',
    pattern: /(?<![A-Za-z0-9]|\d\.)(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|127\.0\.0\.1)(?::\d{1,5})?(?![A-Za-z0-9]|\.\d)/gu,
  },
  {
    id: 'internal_domain',
    label: '内网域名',
    // 左边界同时挡住前一段标签与紧贴点号，消除 a.a.a... 长串二次耗时且保留 Domain=.api.corp.internal 命中
    pattern: /(?<![a-z0-9-]\.?)(?:https?:\/\/)?(?:[a-z0-9-]+\.)+(?:internal|intranet|corp|local|lan|private)(?:\.[a-z0-9-]+)*(?::\d{1,5})?(?:\/[^\s"'`<>()\]），。；：、！？【】《》]*)?/giu,
    accept: (text: string, start: number, end: number): boolean => {
      if (start > 0 && text[start - 1] === '@') return false;
      const raw: string = text.slice(start, end);
      if (/^https?:\/\//iu.test(raw)) return true;
      const hasPortOrPath: boolean = raw.includes(':') || raw.includes('/');
      const host: string = raw.split(/[/:]/u)[0];
      const parts: string[] = host.split('.').filter(Boolean);
      const lowerParts: string[] = parts.map((p: string) => p.toLowerCase());
      if (!hasPortOrPath) {
        // 仅两段且无端口/路径（如 item.private / window.local）容易与代码属性混淆
        if (parts.length < 3) return false;
        const last: string = lowerParts[lowerParts.length - 1];
        // 本地配置文件（settings.local.json / docker-compose.local.yml / app.env.local）不是内网域名
        if (DOMAIN_FILE_EXTS.has(last)) return false;
        if (last === 'local' && lowerParts.includes('env')) return false;
        // 代码属性链与语言包路径（this.state.private / jdk.internal.misc.Unsafe）不是内网域名
        if (CODE_DOMAIN_ROOTS.has(lowerParts[0])) return false;
        if (parts.some((p: string) => /[A-Z]/u.test(p))) return false;
      }
      return true;
    },
  },
  {
    id: 'email',
    label: '邮箱地址',
    // 左边界挡住本地部分可吞字符 [._%+-]，根治中文百分号链接与 a-/a. 长串的平方复杂度
    pattern: /(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9])/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const lower: string = text.slice(start, end).toLowerCase();
      if (lower.startsWith('git@') && (text[end] === ':' || /@(?:github\.com|gitlab\.com|bitbucket\.org|gitee\.com)$/u.test(lower))) {
        return false;
      }
      return true;
    },
  },
  {
    id: 'unix_path',
    label: 'Unix 本机路径',
    pattern: /(?:~\/|\/(?:Users|home|root|workspace|mnt|data\d*|var|etc|opt|srv)\/)[\w@./:+~-]+/gu,
    accept: (text: string, start: number): boolean => {
      if (start === 0) return true;
      const before: string = text.slice(Math.max(0, start - 96), start);
      if (HTTP_URL_PREFIX_RE.test(before)) return false;
      return !/[A-Za-z0-9]/u.test(text[start - 1]);
    },
  },
  {
    id: 'win_path',
    label: 'Windows 路径',
    pattern: /[A-Za-z]:\\(?:[^\s\\'"`<>|，。；：、（）！？【】《》]+\\)+[^\s\\'"`<>|，。；：、（）！？【】《》]*/gu,
  },
  {
    id: 'db_schema',
    label: '内网数据表标识',
    pattern: /\bpublic\.[a-zA-Z_][\w]*/gu,
    accept: (text: string, start: number, end: number): boolean => {
      const name: string = text.slice(start + 7, end).toLowerCase();
      if (PUBLIC_NON_TABLE_WORDS.has(name)) return false;
      return name.includes('_') || !/^[A-Z]/u.test(text.slice(start + 7, end));
    },
  },
  {
    id: 'git_branch',
    label: '内部开发分支',
    pattern: /\b(?:feat|fix|chore|hotfix|topic)\/[A-Za-z0-9._/-]+/gu,
    accept: (text: string, start: number, end: number): boolean => {
      if (start > 0) {
        const before: string = text.slice(Math.max(0, start - 96), start);
        if (HTTP_URL_PREFIX_RE.test(before)) return false;
      }
      const raw: string = text.slice(start, end);
      const segments: string[] = raw.toLowerCase().split('/').filter(Boolean);
      // 提交前缀举例词组（如 fix/feat、feat/fix/chore）不是具体分支名
      if (segments.length >= 2 && segments.every((seg: string) => GIT_PREFIX_WORDS.has(seg))) return false;
      return true;
    },
  },
];

const RULE_LABELS: ReadonlyMap<string, string> = new Map(SENSITIVE_RULES.map((r) => [r.id, r.label]));
export const sensitiveRuleLabel = (ruleId: string): string => RULE_LABELS.get(ruleId) ?? '敏感信息';

export interface SensitiveRange {
  start: number;
  end: number;
  ruleId: string;
}

export interface SensitiveSegment {
  kind: 'text' | 'masked';
  text: string;
}

export interface SensitiveHitItem {
  /** 稳定命中 ID（按位置 + 规则 + 原文片段 + 序次生成），供单条还原状态追踪 */
  id: string;
  /** 所属位置标签（如「标题」「第 1 条 · 正文」「第 1 条 · 附图说明」） */
  where: string;
  ruleId: string;
  ruleLabel: string;
  /** 命中的原始文本片段（仅在本地脱敏清单展示，外发时按 restored 决定是否放行） */
  raw: string;
  /** 单行截断后的紧凑预览 */
  preview: string;
  /** 当前是否已被用户单条还原放行 */
  restored: boolean;
}

/** 找出文本中所有敏感片段并合并重叠区间（纯函数） */
export function findSensitiveRanges(text: string): SensitiveRange[] {
  const s = String(text ?? '');
  if (!s) return [];
  const raw: SensitiveRange[] = [];
  for (const rule of SENSITIVE_RULES) {
    const re = new RegExp(rule.pattern.source, rule.pattern.flags);
    let m: RegExpExecArray | null;
    while ((m = re.exec(s)) !== null) {
      if (!m[0]) break;
      const start = m.index;
      const end = start + m[0].length;
      if (!rule.accept || rule.accept(s, start, end)) {
        raw.push({ start, end, ruleId: rule.id });
      }
    }
  }
  if (!raw.length) return [];
  raw.sort((a, b) => a.start - b.start || b.end - a.end);
  const merged: SensitiveRange[] = [];
  for (const r of raw) {
    const prev = merged[merged.length - 1];
    if (!prev || r.start > prev.end) {
      merged.push({ ...r });
    } else if (r.end > prev.end) {
      prev.end = r.end;
    }
  }
  return merged;
}

/** 统计单段文本命中的敏感区间数（按去格式感知规则统计，与实际脱敏结果对齐） */
export function countSensitiveHits(text: string): number {
  const s = String(text ?? '');
  if (!s) return 0;
  return collectMarkdownRedaction(s, {
    scope: 'count',
    where: '',
    autoRedact: true,
    restoredHitIds: EMPTY_SET,
    plainOnly: false,
  }).hits.length;
}

/** 将文本拆成普通段与脱敏段（同时识别已写入的 [[已脱敏]] 标记，便于 Canvas 画斜纹胶囊） */
export function splitSensitiveSegments(text: string, autoRedact = true): SensitiveSegment[] {
  const s = String(text ?? '');
  if (!s) return [];

  const spans: { start: number; end: number }[] = [];
  if (autoRedact) {
    for (const r of findSensitiveRanges(s)) spans.push({ start: r.start, end: r.end });
  }
  let idx = s.indexOf(REDACT_INLINE_TOKEN);
  while (idx >= 0) {
    spans.push({ start: idx, end: idx + REDACT_INLINE_TOKEN.length });
    idx = s.indexOf(REDACT_INLINE_TOKEN, idx + REDACT_INLINE_TOKEN.length);
  }
  if (!spans.length) return [{ kind: 'text', text: s }];

  spans.sort((a, b) => a.start - b.start || b.end - a.end);
  const merged: { start: number; end: number }[] = [];
  for (const sp of spans) {
    const prev = merged[merged.length - 1];
    if (!prev || sp.start > prev.end) merged.push({ ...sp });
    else if (sp.end > prev.end) prev.end = sp.end;
  }

  const out: SensitiveSegment[] = [];
  let pos = 0;
  for (const sp of merged) {
    if (sp.start > pos) out.push({ kind: 'text', text: s.slice(pos, sp.start) });
    out.push({ kind: 'masked', text: REDACT_INLINE_TOKEN });
    pos = sp.end;
  }
  if (pos < s.length) out.push({ kind: 'text', text: s.slice(pos) });
  return out;
}

/** 将文本中的敏感片段替换为统一脱敏标记（纯文本直接匹配）；autoRedact=false 时原样返回 */
export function redactText(text: string, autoRedact = true): string {
  const s = String(text ?? '');
  if (!autoRedact || !s) return s;
  const ranges = findSensitiveRanges(s);
  if (!ranges.length) return s;
  let out = '';
  let pos = 0;
  for (const r of ranges) {
    out += s.slice(pos, r.start) + REDACT_INLINE_TOKEN;
    pos = r.end;
  }
  return out + s.slice(pos);
}

/* ---------- 去行内格式投影 + 链接安全脱敏 + 单条还原引擎 ---------- */

const EMPTY_SET: ReadonlySet<string> = new Set<string>();

function shortHash(text: string): string {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return (h >>> 0).toString(36);
}

function hitPreview(raw: string): string {
  const flat: string = raw.replace(/\s+/gu, ' ').trim();
  return flat.length > 48 ? `${flat.slice(0, 48)}…` : flat;
}

interface InlineWrapper {
  delim: string;
  openStart: number;
  openEnd: number;
  closeStart: number;
  closeEnd: number;
}

interface ProjectedMarkdown {
  plain: string;
  /** plain[i] 对应的原始字符串下标 */
  map: number[];
  wrappers: InlineWrapper[];
}

/** 查找与起始标记配对的闭合位置（不跨换行） */
function findInlineClose(src: string, from: number, delim: string): number {
  const nl: number = src.indexOf('\n', from);
  const limit: number = nl >= 0 ? nl : src.length;
  let pos: number = from;
  while (pos < limit) {
    const idx: number = src.indexOf(delim, pos);
    if (idx < 0 || idx >= limit) return -1;
    if (idx > from) return idx;
    pos = idx + delim.length;
  }
  return -1;
}

/** 将行内 Markdown（**粗体**、__粗体__、`行内代码`、~~删除线~~、*斜体*、_斜体_）剥离成纯文本，同时记录字符映射与包裹边界 */
function projectInlineMarkdown(src: string): ProjectedMarkdown {
  let plain = '';
  const map: number[] = [];
  const wrappers: InlineWrapper[] = [];

  const isIdentChar = (ch: string | undefined): boolean => Boolean(ch) && /[A-Za-z0-9_]/u.test(ch);

  const walk = (start: number, end: number): void => {
    let i: number = start;
    while (i < end) {
      const ch: string = src[i];
      if (ch === '`') {
        const close: number = findInlineClose(src, i + 1, '`');
        if (close > i + 1 && close < end) {
          wrappers.push({ delim: '`', openStart: i, openEnd: i + 1, closeStart: close, closeEnd: close + 1 });
          for (let k = i + 1; k < close; k += 1) {
            plain += src[k];
            map.push(k);
          }
          i = close + 1;
          continue;
        }
      }
      if ((ch === '*' && src[i + 1] === '*') || (ch === '~' && src[i + 1] === '~')) {
        const delim: string = ch + ch;
        const close: number = findInlineClose(src, i + 2, delim);
        if (close > i + 2 && close < end) {
          wrappers.push({ delim, openStart: i, openEnd: i + 2, closeStart: close, closeEnd: close + 2 });
          walk(i + 2, close);
          i = close + 2;
          continue;
        }
      }
      if (ch === '_' && src[i + 1] === '_' && !isIdentChar(src[i - 1]) && !/\s/u.test(src[i + 2] ?? '')) {
        const close: number = findInlineClose(src, i + 2, '__');
        if (close > i + 2 && close < end && !/\s/u.test(src[close - 1] ?? '') && !isIdentChar(src[close + 2])) {
          wrappers.push({ delim: '__', openStart: i, openEnd: i + 2, closeStart: close, closeEnd: close + 2 });
          walk(i + 2, close);
          i = close + 2;
          continue;
        }
      }
      if (ch === '*' && src[i + 1] !== '*' && !/\s/u.test(src[i + 1] ?? '') && (i === start || src[i - 1] !== '*')) {
        const close: number = findInlineClose(src, i + 1, '*');
        if (close > i + 1 && close < end && src[close + 1] !== '*' && !/\s/u.test(src[close - 1] ?? '')) {
          wrappers.push({ delim: '*', openStart: i, openEnd: i + 1, closeStart: close, closeEnd: close + 1 });
          walk(i + 1, close);
          i = close + 1;
          continue;
        }
      }
      if (ch === '_' && src[i + 1] !== '_' && !isIdentChar(src[i - 1]) && !/\s/u.test(src[i + 1] ?? '')) {
        const close: number = findInlineClose(src, i + 1, '_');
        if (close > i + 1 && close < end && src[close + 1] !== '_' && !/\s/u.test(src[close - 1] ?? '') && !isIdentChar(src[close + 1])) {
          wrappers.push({ delim: '_', openStart: i, openEnd: i + 1, closeStart: close, closeEnd: close + 1 });
          walk(i + 1, close);
          i = close + 1;
          continue;
        }
      }
      plain += ch;
      map.push(i);
      i += 1;
    }
  };

  walk(0, src.length);
  return { plain, map, wrappers };
}

interface MarkdownLinkSpan {
  start: number;
  end: number;
  label: string;
  url: string;
}

/** 扫描非代码块文本中的 Markdown 链接 [label](url)（忽略图片 ![alt](url) 与行内代码内的字面量，单遍栈配对保证线性耗时） */
function findMarkdownLinks(src: string): MarkdownLinkSpan[] {
  if (!src.includes('](')) return [];

  const bracketClose = new Map<number, number>();
  const bStack: number[] = [];
  for (let k = 0; k < src.length; k += 1) {
    const ch: string = src[k];
    if (bStack.length === 0 && ch === '`') {
      const close: number = findInlineClose(src, k + 1, '`');
      if (close > k + 1) {
        k = close;
        continue;
      }
    }
    if (bStack.length > 0 && ch === '\\' && k + 1 < src.length) {
      k += 1;
      continue;
    }
    if (ch === '\n') {
      bStack.length = 0;
    } else if (ch === '[') {
      bStack.push(k);
    } else if (ch === ']' && bStack.length > 0) {
      bracketClose.set(bStack.pop() as number, k);
    }
  }

  const parenClose = new Map<number, number>();
  const pStack: number[] = [];
  for (let k = 0; k < src.length; k += 1) {
    const ch: string = src[k];
    if (ch === '\n' || /\s/u.test(ch)) {
      pStack.length = 0;
    } else if (ch === '(') {
      pStack.push(k);
    } else if (ch === ')' && pStack.length > 0) {
      parenClose.set(pStack.pop() as number, k);
    }
  }

  const out: MarkdownLinkSpan[] = [];
  let i = 0;
  while (i < src.length) {
    if (src[i] === '`') {
      const close: number = findInlineClose(src, i + 1, '`');
      if (close > i + 1) {
        i = close + 1;
        continue;
      }
    }
    if (src[i] === '[' && (i === 0 || src[i - 1] !== '!')) {
      const labelEnd: number | undefined = bracketClose.get(i);
      if (labelEnd !== undefined && src[labelEnd + 1] === '(') {
        const urlClose: number | undefined = parenClose.get(labelEnd + 1);
        if (urlClose !== undefined && urlClose > labelEnd + 2) {
          out.push({
            start: i,
            end: urlClose + 1,
            label: src.slice(i + 1, labelEnd),
            url: src.slice(labelEnd + 2, urlClose),
          });
          i = urlClose + 1;
          continue;
        }
      }
    }
    i += 1;
  }
  return out;
}

interface RedactRunOpts {
  scope: string;
  where: string;
  autoRedact: boolean;
  restoredHitIds: ReadonlySet<string>;
  plainOnly: boolean;
  seqCounter?: Map<string, number>;
}

interface RedactRunResult {
  text: string;
  hits: SensitiveHitItem[];
}

function nextHitId(
  scope: string,
  ruleId: string,
  raw: string,
  seqCounter: Map<string, number>,
): string {
  const key = `${scope}|${ruleId}|${shortHash(raw)}`;
  const n: number = (seqCounter.get(key) ?? 0) + 1;
  seqCounter.set(key, n);
  return `${key}#${n}`;
}

/** 对一段无链接的普通文本或行内 Markdown 片段执行去格式投影脱敏并产出命中条目 */
function redactNonLinkSegment(src: string, opts: RedactRunOpts, seqCounter: Map<string, number>): RedactRunResult {
  if (!src) return { text: '', hits: [] };
  if (opts.plainOnly) {
    const ranges: SensitiveRange[] = findSensitiveRanges(src);
    if (!ranges.length) return { text: src, hits: [] };
    const hits: SensitiveHitItem[] = [];
    let out = '';
    let pos = 0;
    for (const r of ranges) {
      const raw: string = src.slice(r.start, r.end);
      const id: string = nextHitId(opts.scope, r.ruleId, raw, seqCounter);
      const restored: boolean = opts.restoredHitIds.has(id);
      hits.push({
        id,
        where: opts.where,
        ruleId: r.ruleId,
        ruleLabel: sensitiveRuleLabel(r.ruleId),
        raw,
        preview: hitPreview(raw),
        restored,
      });
      if (opts.autoRedact && !restored) {
        out += src.slice(pos, r.start) + REDACT_INLINE_TOKEN;
        pos = r.end;
      }
    }
    return { text: out + src.slice(pos), hits };
  }

  const proj: ProjectedMarkdown = projectInlineMarkdown(src);
  const ranges: SensitiveRange[] = findSensitiveRanges(proj.plain);
  if (!ranges.length) return { text: src, hits: [] };

  const hits: SensitiveHitItem[] = [];
  const edits: { start: number; end: number; replacement: string }[] = [];

  for (const r of ranges) {
    const rawPlain: string = proj.plain.slice(r.start, r.end);
    const id: string = nextHitId(opts.scope, r.ruleId, rawPlain, seqCounter);
    const restored: boolean = opts.restoredHitIds.has(id);
    hits.push({
      id,
      where: opts.where,
      ruleId: r.ruleId,
      ruleLabel: sensitiveRuleLabel(r.ruleId),
      raw: rawPlain,
      preview: hitPreview(rawPlain),
      restored,
    });
    if (!opts.autoRedact || restored) continue;

    let rawStart: number = proj.map[r.start];
    let rawEnd: number = proj.map[r.end - 1] + 1;
    let prefix = '';
    let suffix = '';

    // 处理行内定界符边界：若命中完整覆盖了包裹起点/终点则顺带吞掉定界符，若半切包裹则补齐闭合避免残缺 Markdown
    for (const w of proj.wrappers) {
      const coversStart: boolean = rawStart <= w.openEnd && rawEnd >= w.closeStart;
      if (coversStart && rawStart >= w.openStart && rawEnd <= w.closeEnd) {
        rawStart = Math.min(rawStart, w.openStart);
        rawEnd = Math.max(rawEnd, w.closeEnd);
      } else if (rawStart <= w.openEnd && rawEnd > w.closeStart && rawStart >= w.openStart) {
        rawStart = Math.min(rawStart, w.openStart);
      } else if (rawStart < w.openStart && rawEnd >= w.closeStart && rawEnd <= w.closeEnd) {
        rawEnd = Math.max(rawEnd, w.closeEnd);
      } else if (rawStart > w.openEnd && rawStart < w.closeStart && rawEnd >= w.closeStart) {
        // 命中切掉右定界符但保留了前半段正文，在脱敏标记前补回右定界符
        prefix = `${w.delim}${prefix}`;
        rawEnd = Math.max(rawEnd, w.closeEnd);
      } else if (rawStart <= w.openStart && rawEnd > w.openEnd && rawEnd < w.closeStart) {
        // 命中切掉左定界符但保留了后半段正文，在脱敏标记后补回左定界符
        rawStart = Math.min(rawStart, w.openStart);
        suffix = `${suffix}${w.delim}`;
      }
    }

    edits.push({ start: rawStart, end: rawEnd, replacement: `${prefix}${REDACT_INLINE_TOKEN}${suffix}` });
  }

  if (!edits.length) return { text: src, hits };
  edits.sort((a, b) => a.start - b.start || b.end - a.end);
  const mergedEdits: { start: number; end: number; replacement: string }[] = [];
  for (const e of edits) {
    const prev = mergedEdits[mergedEdits.length - 1];
    if (!prev || e.start >= prev.end) {
      mergedEdits.push({ ...e });
    } else if (e.end > prev.end) {
      prev.end = e.end;
    }
  }

  let out = '';
  let pos = 0;
  for (const e of mergedEdits) {
    out += src.slice(pos, e.start) + e.replacement;
    pos = e.end;
  }
  return { text: out + src.slice(pos), hits };
}

/** 对单段 Markdown（含 [label](url) 链接与行内格式）做统一脱敏，链接地址含敏感信息时整段降级不破坏 href */
function collectMarkdownRedaction(src: string, opts: RedactRunOpts): RedactRunResult {
  const seqCounter: Map<string, number> = opts.seqCounter ?? new Map<string, number>();
  if (opts.plainOnly) return redactNonLinkSegment(src, opts, seqCounter);

  const links: MarkdownLinkSpan[] = findMarkdownLinks(src);
  if (!links.length) return redactNonLinkSegment(src, opts, seqCounter);

  const hits: SensitiveHitItem[] = [];
  let out = '';
  let pos = 0;

  for (const link of links) {
    if (link.start > pos) {
      const before = redactNonLinkSegment(src.slice(pos, link.start), opts, seqCounter);
      out += before.text;
      hits.push(...before.hits);
    }

    const urlRanges: SensitiveRange[] = findSensitiveRanges(link.url);
    const labelTrimmed: string = stripInlineMarks(link.label).trim();
    const urlTarget: string = link.url.replace(/^mailto:/iu, '').trim();
    const labelSameAsUrl: boolean = Boolean(labelTrimmed && labelTrimmed === urlTarget);

    if (!urlRanges.length) {
      const labelRes = redactNonLinkSegment(link.label, opts, seqCounter);
      hits.push(...labelRes.hits);
      out += `[${labelRes.text}](${link.url})`;
      pos = link.end;
      continue;
    }

    // 链接文字与目标地址指向同一敏感值（如 [alice@corp.example](mailto:alice@corp.example)）时合并为单条命中，避免重复计数与双次还原
    if (labelSameAsUrl) {
      const mainRule: string = urlRanges[0].ruleId;
      const id: string = nextHitId(`${opts.scope}:link`, mainRule, link.url, seqCounter);
      const restored: boolean = opts.restoredHitIds.has(id);
      hits.push({
        id,
        where: opts.where,
        ruleId: mainRule,
        ruleLabel: sensitiveRuleLabel(mainRule),
        raw: link.url,
        preview: hitPreview(link.url),
        restored,
      });
      out += opts.autoRedact && !restored ? REDACT_INLINE_TOKEN : src.slice(link.start, link.end);
      pos = link.end;
      continue;
    }

    const labelRes = redactNonLinkSegment(link.label, opts, seqCounter);
    hits.push(...labelRes.hits);

    const urlHitIds: string[] = [];
    let anyUrlMasked = false;
    for (const ur of urlRanges) {
      const rawPiece: string = link.url.slice(ur.start, ur.end);
      const id: string = nextHitId(`${opts.scope}:href`, ur.ruleId, rawPiece, seqCounter);
      const restored: boolean = opts.restoredHitIds.has(id);
      urlHitIds.push(id);
      hits.push({
        id,
        where: opts.where,
        ruleId: ur.ruleId,
        ruleLabel: sensitiveRuleLabel(ur.ruleId),
        raw: rawPiece,
        preview: hitPreview(rawPiece),
        restored,
      });
      if (opts.autoRedact && !restored) anyUrlMasked = true;
    }

    if (anyUrlMasked && urlHitIds.length > 0) {
      const cleanLabel: string = labelRes.text.trim();
      out += !cleanLabel || cleanLabel === REDACT_INLINE_TOKEN
        ? REDACT_INLINE_TOKEN
        : `${labelRes.text} ${REDACT_INLINE_TOKEN}`;
    } else {
      out += `[${labelRes.text}](${link.url})`;
    }
    pos = link.end;
  }

  if (pos < src.length) {
    const tail = redactNonLinkSegment(src.slice(pos), opts, seqCounter);
    out += tail.text;
    hits.push(...tail.hits);
  }
  return { text: out, hits };
}

/** 对 Markdown 文本执行去格式投影与安全链接脱敏（便于外部和单测直接调用） */
export function redactMarkdownText(md: string, autoRedact = true): string {
  const s = String(md ?? '');
  if (!autoRedact || !s) return s;
  return collectMarkdownRedaction(s, {
    scope: 'md',
    where: '',
    autoRedact: true,
    restoredHitIds: EMPTY_SET,
    plainOnly: false,
  }).text;
}

/* ---------- 分享对话统一分块解析（长图 Canvas 与只读网页共用同一套 blockId） ---------- */

export type ShareBlockKind = 'owner' | 'heading' | 'paragraph' | 'list' | 'code' | 'quote' | 'table' | 'image';

export interface ParsedShareMdBlock {
  kind: Exclude<ShareBlockKind, 'owner' | 'image'>;
  /** 保留原始 Markdown 行，供只读网页导出时按原结构重建 */
  rawLines: string[];
  /** 去除行内格式符号后的纯文本行，供长图 Canvas 绘制与预览摘要使用 */
  lines: string[];
  level?: number;
  rows?: string[][];
}

export interface ShareBlockSummary {
  id: string;
  turnIndex: number;
  kind: ShareBlockKind;
  label: string;
  preview: string;
}

export interface LongImageBlockRect {
  id: string;
  turnIndex: number;
  kind: ShareBlockKind;
  label: string;
  x: number;
  y: number;
  w: number;
  h: number;
  redacted: boolean;
}

const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/u;

export function stripInlineMarks(s: string): string {
  return s
    .replace(/\[([^[\]\n]+)\]\(((?:[^()\s\n]|\([^()\s\n]*\))+)\)/gu, '$1')
    .replace(/\*\*([^*]+)\*\*/gu, '$1')
    .replace(/(?<![A-Za-z0-9_])__([^_]+)__(?![A-Za-z0-9_])/gu, '$1')
    .replace(/(?<![A-Za-z0-9_])_([^_\s][^_]*)_(?![A-Za-z0-9_])/gu, '$1')
    .replace(/`([^`]+)`/gu, '$1')
    .replace(/~~([^~]+)~~/gu, '$1');
}

function splitTableCells(line: string): string[] {
  return line.trim().replace(/^\|/u, '').replace(/\|$/u, '').split('|').map((c) => stripInlineMarks(c.trim()));
}

/** 解析助手轮次 Markdown 为稳定区块数组（长图排版与手动涂红共用） */
export function parseShareMarkdownBlocks(md: string): ParsedShareMdBlock[] {
  const lines = String(md || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: ParsedShareMdBlock[] = [];
  let i = 0;
  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();
    if (!trimmed) {
      i += 1;
      continue;
    }
    const fence = /^(`{3,}|~{3,})/u.exec(trimmed);
    if (fence) {
      const mark = fence[1][0];
      const len = fence[1].length;
      const rawLines: string[] = [raw];
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const cur = lines[i];
        rawLines.push(cur);
        if (cur.trim().startsWith(mark.repeat(len))) {
          i += 1;
          break;
        }
        codeLines.push(cur);
        i += 1;
      }
      blocks.push({ kind: 'code', rawLines, lines: codeLines.length ? codeLines : [''] });
      continue;
    }
    const hd = /^(#{1,6})\s+(.+)$/u.exec(raw);
    if (hd) {
      blocks.push({ kind: 'heading', level: Math.min(4, hd[1].length), rawLines: [raw], lines: [stripInlineMarks(hd[2].trim())] });
      i += 1;
      continue;
    }
    if (i + 1 < lines.length && raw.includes('|') && TABLE_SEP_RE.test(lines[i + 1])) {
      const rawLines: string[] = [raw, lines[i + 1]];
      const rows: string[][] = [splitTableCells(raw)];
      i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rawLines.push(lines[i]);
        rows.push(splitTableCells(lines[i]));
        i += 1;
      }
      blocks.push({ kind: 'table', rawLines, lines: rows.map((r) => r.join(' · ')), rows });
      continue;
    }
    if (/^>\s?/u.test(trimmed)) {
      const rawLines: string[] = [];
      const q: string[] = [];
      while (i < lines.length && /^>\s?/u.test(lines[i].trim())) {
        rawLines.push(lines[i]);
        q.push(stripInlineMarks(lines[i].trim().replace(/^>\s?/u, '')));
        i += 1;
      }
      blocks.push({ kind: 'quote', rawLines, lines: q });
      continue;
    }
    if (/^\s*(?:[-*+]|\d+\.)\s+/u.test(raw)) {
      const rawLines: string[] = [];
      const listLines: string[] = [];
      while (i < lines.length && /^\s*(?:[-*+]|\d+\.)\s+/u.test(lines[i])) {
        rawLines.push(lines[i]);
        const cleaned = lines[i].replace(/^\s*[-*+]\s+/u, '• ').replace(/^\s*(\d+\.)\s+/u, '$1 ');
        listLines.push(stripInlineMarks(cleaned));
        i += 1;
      }
      blocks.push({ kind: 'list', rawLines, lines: listLines });
      continue;
    }
    if (/^-----BEGIN (?:[A-Z0-9 ]{1,32} )?PRIVATE KEY(?: BLOCK)?-----$/u.test(trimmed)) {
      const rawLines: string[] = [raw];
      const p: string[] = [stripInlineMarks(raw)];
      i += 1;
      while (i < lines.length) {
        const cur = lines[i];
        const curTrim = cur.trim();
        if (/^-----END (?:[A-Z0-9 ]{1,32} )?PRIVATE KEY(?: BLOCK)?-----$/u.test(curTrim)) {
          rawLines.push(cur);
          p.push(stripInlineMarks(cur));
          i += 1;
          break;
        }
        if (!curTrim) {
          let peek = i + 1;
          while (peek < lines.length && !lines[peek].trim()) peek += 1;
          const nextTrim = peek < lines.length ? lines[peek].trim() : '';
          if (
            /^-----END (?:[A-Z0-9 ]{1,32} )?PRIVATE KEY(?: BLOCK)?-----$/u.test(nextTrim)
            || /^[A-Za-z0-9+/=]{16,}$/u.test(nextTrim)
          ) {
            rawLines.push(cur);
            p.push('');
            i += 1;
            continue;
          }
          break;
        }
        if (/^[A-Za-z0-9+/=]{16,}$/u.test(curTrim) || /^[A-Za-z0-9-]+:[ \t]+\S/u.test(curTrim)) {
          rawLines.push(cur);
          p.push(stripInlineMarks(cur));
          i += 1;
          continue;
        }
        break;
      }
      blocks.push({ kind: 'paragraph', rawLines, lines: p });
      continue;
    }
    const rawLines: string[] = [raw];
    const p: string[] = [stripInlineMarks(raw)];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|`{3,}|~{3,}|>\s?|\s*(?:[-*+]|\d+\.)\s+)/u.test(lines[i].trim())) {
      if (i + 1 < lines.length && lines[i].includes('|') && TABLE_SEP_RE.test(lines[i + 1])) break;
      rawLines.push(lines[i]);
      p.push(stripInlineMarks(lines[i]));
      i += 1;
    }
    blocks.push({ kind: 'paragraph', rawLines, lines: p });
  }
  return blocks;
}

const BLOCK_LABELS: Record<ShareBlockKind, string> = {
  owner: '提问正文',
  heading: '标题',
  paragraph: '段落',
  list: '列表',
  code: '代码块',
  quote: '引用',
  table: '表格',
  image: '附图',
};

export type ShareTurnRef = number | Pick<ShareTurn, 'key'>;

/** 轮次区块编号前缀：有稳定 key 时绑定轮次身份，缺省退回选中下标兼容旧调用方 */
export function shareTurnPrefix(turn: ShareTurnRef, fallbackIndex = 0): string {
  if (typeof turn === 'number') return `t${turn}`;
  const key: string = typeof turn.key === 'string' ? turn.key.trim() : '';
  return key ? `k:${key}` : `t${fallbackIndex}`;
}

export const ownerBlockId = (turn: ShareTurnRef, fallbackIndex = 0): string => `${shareTurnPrefix(turn, fallbackIndex)}:owner`;
export const agentBlockId = (turn: ShareTurnRef, blockIndex: number, fallbackIndex = 0): string => `${shareTurnPrefix(turn, fallbackIndex)}:b${blockIndex}`;
export const imageBlockId = (turn: ShareTurnRef, imageIndex: number, fallbackIndex = 0): string => `${shareTurnPrefix(turn, fallbackIndex)}:img${imageIndex}`;

/** 从待分享的轮次中提取所有可点击涂红的区块摘要（长图与网页共源） */
export function extractShareBlocks(turns: readonly ShareTurn[]): ShareBlockSummary[] {
  const out: ShareBlockSummary[] = [];
  turns.forEach((turn, ti) => {
    if (turn.role === 'owner') {
      if (turn.body.trim()) {
        out.push({
          id: ownerBlockId(turn, ti),
          turnIndex: ti,
          kind: 'owner',
          label: BLOCK_LABELS.owner,
          preview: turn.body.trim().replace(/\s+/gu, ' ').slice(0, 64),
        });
      }
    } else {
      const blocks = parseShareMarkdownBlocks(turn.body);
      blocks.forEach((b, bi) => {
        out.push({
          id: agentBlockId(turn, bi, ti),
          turnIndex: ti,
          kind: b.kind,
          label: BLOCK_LABELS[b.kind],
          preview: b.lines.join(' ').replace(/\s+/gu, ' ').trim().slice(0, 64) || BLOCK_LABELS[b.kind],
        });
      });
    }
    (turn.images ?? []).forEach((im, ii) => {
      out.push({
        id: imageBlockId(turn, ii, ti),
        turnIndex: ti,
        kind: 'image',
        label: BLOCK_LABELS.image,
        preview: im.alt ? `附图：${im.alt}` : `附图 ${ii + 1}`,
      });
    });
  });
  return out;
}

/** 切换某个区块的手动涂红状态（返回新集合，不修改原集合） */
export function toggleRedactedBlock(current: ReadonlySet<string>, blockId: string): Set<string> {
  const next = new Set<string>(current);
  if (next.has(blockId)) next.delete(blockId);
  else next.add(blockId);
  return next;
}

/** 切换某条自动检出敏感信息的单条还原状态（返回新集合，不修改原集合） */
export function toggleRestoredHit(current: ReadonlySet<string>, hitId: string): Set<string> {
  const next = new Set<string>(current);
  if (next.has(hitId)) next.delete(hitId);
  else next.add(hitId);
  return next;
}

/** 长图预览点击坐标命中检测：返回命中的区块（含已涂红块，便于再次点击复原） */
export function hitLongImageBlock(
  blocks: readonly LongImageBlockRect[],
  x: number,
  y: number,
): LongImageBlockRect | null {
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const b = blocks[i];
    if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) return b;
  }
  return null;
}

/** 按区块结构执行块内脱敏：保留围栏代码块、标题前缀、表格分隔线、引用前缀与列表前缀，确保网页与长图解析结果完全一致 */
function redactParsedBlock(
  b: ParsedShareMdBlock,
  opts: RedactRunOpts,
  seqCounter: Map<string, number>,
): RedactRunResult {
  if (b.kind === 'code') {
    const first: string = b.rawLines[0] ?? '';
    const last: string = b.rawLines.length > 1 ? b.rawLines[b.rawLines.length - 1] : '';
    const fence = /^(`{3,}|~{3,})/u.exec(first.trim());
    const hasClose: boolean = Boolean(fence && b.rawLines.length > 1 && last.trim().startsWith(fence[1][0].repeat(fence[1].length)));
    const inner: string = (hasClose ? b.rawLines.slice(1, -1) : b.rawLines.slice(1)).join('\n');
    const res = collectMarkdownRedaction(inner, { ...opts, plainOnly: true, seqCounter });
    const rebuilt: string = hasClose ? `${first}\n${res.text}\n${last}` : `${first}\n${res.text}`;
    return { text: rebuilt, hits: res.hits };
  }

  if (b.kind === 'heading') {
    const raw: string = b.rawLines[0] ?? '';
    const m = /^(#{1,6}\s+)(.*)$/u.exec(raw);
    if (!m) return collectMarkdownRedaction(raw, { ...opts, plainOnly: false, seqCounter });
    const res = collectMarkdownRedaction(m[2], { ...opts, plainOnly: false, seqCounter });
    return { text: `${m[1]}${res.text}`, hits: res.hits };
  }

  if (b.kind === 'table') {
    const hits: SensitiveHitItem[] = [];
    const outLines: string[] = b.rawLines.map((line, idx) => {
      if (idx === 1) return line;
      const trimmed: string = line.trim();
      const leadPipe: boolean = trimmed.startsWith('|');
      const tailPipe: boolean = trimmed.endsWith('|');
      const inner: string = trimmed.replace(/^\|/u, '').replace(/\|$/u, '');
      const cells: string[] = inner.split('|').map((cell) => {
        const res = collectMarkdownRedaction(cell.trim(), { ...opts, plainOnly: false, seqCounter });
        hits.push(...res.hits);
        return res.text;
      });
      return `${leadPipe ? '| ' : ''}${cells.join(' | ')}${tailPipe ? ' |' : ''}`;
    });
    return { text: outLines.join('\n'), hits };
  }

  if (b.kind === 'quote') {
    const innerLines: string[] = b.rawLines.map((l) => l.trim().replace(/^>\s?/u, ''));
    const res = collectMarkdownRedaction(innerLines.join('\n'), { ...opts, plainOnly: false, seqCounter });
    return {
      text: res.text.split('\n').map((l) => `> ${l}`).join('\n'),
      hits: res.hits,
    };
  }

  if (b.kind === 'list') {
    const hits: SensitiveHitItem[] = [];
    const outLines: string[] = b.rawLines.map((line) => {
      const m = /^(\s*(?:[-*+]|\d+\.)\s+)(.*)$/u.exec(line);
      if (!m) {
        const res = collectMarkdownRedaction(line, { ...opts, plainOnly: false, seqCounter });
        hits.push(...res.hits);
        return res.text;
      }
      const res = collectMarkdownRedaction(m[2], { ...opts, plainOnly: false, seqCounter });
      hits.push(...res.hits);
      return `${m[1]}${res.text}`;
    });
    return { text: outLines.join('\n'), hits };
  }

  return collectMarkdownRedaction(b.rawLines.join('\n'), { ...opts, plainOnly: false, seqCounter });
}

export interface ApplyShareRedactionOptions {
  autoRedact: boolean;
  redactedBlockIds: ReadonlySet<string>;
  /** 用户在脱敏明细里单条放行还原的命中 ID 集合 */
  restoredHitIds?: ReadonlySet<string>;
  /** 长图预览需保留被手动涂红图片的槽位以绘制可点击复原的斜纹块；网页导出为 false 直接剔除原图 */
  keepRedactedImages?: boolean;
}

export interface ApplyShareRedactionResult {
  doc: ShareDocumentInput;
  /** 检出的敏感信息总条数（按去格式感知规则统计） */
  autoHitCount: number;
  /** 当前仍处于脱敏态的条数（开启 autoRedact 时为 autoHitCount - restoredHitCount） */
  activeAutoHitCount: number;
  /** 已被用户单条还原的条数 */
  restoredHitCount: number;
  manualBlockCount: number;
  /** 全部检出明细（供单条还原清单展示与复核） */
  hits: SensitiveHitItem[];
}

/** 对整份分享文档执行本地自动脱敏 + 单条还原 + 手动区块涂红，产出长图与只读网页共用的安全副本 */
export function applyShareRedaction(
  doc: ShareDocumentInput,
  opts: ApplyShareRedactionOptions,
): ApplyShareRedactionResult {
  const { autoRedact, redactedBlockIds } = opts;
  const restoredHitIds: ReadonlySet<string> = opts.restoredHitIds ?? EMPTY_SET;
  const keepRedactedImages: boolean = Boolean(opts.keepRedactedImages);
  const seqCounter = new Map<string, number>();
  const allHits: SensitiveHitItem[] = [];
  let manualBlockCount = 0;

  const titleRes = collectMarkdownRedaction(doc.title, {
    scope: 'title',
    where: '标题',
    autoRedact,
    restoredHitIds,
    plainOnly: true,
    seqCounter,
  });
  allHits.push(...titleRes.hits);

  const subRes = doc.subtitle !== undefined
    ? collectMarkdownRedaction(doc.subtitle, {
        scope: 'subtitle',
        where: '副标题',
        autoRedact,
        restoredHitIds,
        plainOnly: true,
        seqCounter,
      })
    : null;
  if (subRes) allHits.push(...subRes.hits);

  const turns: ShareTurn[] = (doc.turns ?? []).map((turn, ti) => {
    const turnLabel = `第 ${ti + 1} 条`;
    const whoRes = turn.who
      ? collectMarkdownRedaction(turn.who, {
          scope: `${shareTurnPrefix(turn, ti)}:who`,
          where: `${turnLabel} · ${turn.role === 'owner' ? '提问人' : '回答人'}`,
          autoRedact,
          restoredHitIds,
          plainOnly: true,
          seqCounter,
        })
      : null;
    if (whoRes) allHits.push(...whoRes.hits);
    let nextBody: string;
    if (turn.role === 'owner') {
      const bid = ownerBlockId(turn, ti);
      if (turn.body.trim() && redactedBlockIds.has(bid)) {
        manualBlockCount += 1;
        nextBody = REDACT_BLOCK_TOKEN;
      } else {
        const res = collectMarkdownRedaction(turn.body, {
          scope: bid,
          where: `${turnLabel} · 提问`,
          autoRedact,
          restoredHitIds,
          plainOnly: false,
          seqCounter,
        });
        allHits.push(...res.hits);
        nextBody = res.text;
      }
    } else {
      const blocks = parseShareMarkdownBlocks(turn.body);
      if (!blocks.length) {
        const res = collectMarkdownRedaction(turn.body, {
          scope: `${shareTurnPrefix(turn, ti)}:body`,
          where: `${turnLabel} · 正文`,
          autoRedact,
          restoredHitIds,
          plainOnly: false,
          seqCounter,
        });
        allHits.push(...res.hits);
        nextBody = res.text;
      } else {
        const rendered: string[] = blocks.map((b, bi) => {
          const bid = agentBlockId(turn, bi, ti);
          if (redactedBlockIds.has(bid)) {
            manualBlockCount += 1;
            return REDACT_BLOCK_TOKEN;
          }
          const res = redactParsedBlock(
            b,
            {
              scope: bid,
              where: `${turnLabel} · ${BLOCK_LABELS[b.kind]}`,
              autoRedact,
              restoredHitIds,
              plainOnly: false,
              seqCounter,
            },
            seqCounter,
          );
          allHits.push(...res.hits);
          return res.text;
        });
        nextBody = rendered.join('\n\n');
      }
    }

    const keptImages: ShareImage[] = [];
    let removedAnyImg = false;
    (turn.images ?? []).forEach((im, ii) => {
      const iid = imageBlockId(turn, ii, ti);
      if (redactedBlockIds.has(iid)) {
        manualBlockCount += 1;
        if (keepRedactedImages) {
          keptImages.push({ dataUrl: im.dataUrl });
        } else {
          removedAnyImg = true;
        }
        return;
      }
      if (im.alt) {
        const altRes = collectMarkdownRedaction(im.alt, {
          scope: `${iid}:alt`,
          where: `${turnLabel} · 附图说明`,
          autoRedact,
          restoredHitIds,
          plainOnly: true,
          seqCounter,
        });
        allHits.push(...altRes.hits);
        const rawAltText: string = altRes.text;
        let finalAlt: string = rawAltText;
        if (rawAltText.length > 160) {
          let cut = 159;
          const openIdx: number = rawAltText.lastIndexOf('[[', cut);
          if (openIdx >= 0 && rawAltText.indexOf(']]', openIdx) + 2 > cut) cut = openIdx;
          finalAlt = `${rawAltText.slice(0, cut).trimEnd()}…`;
        }
        keptImages.push({ dataUrl: im.dataUrl, alt: finalAlt });
      } else {
        keptImages.push({ dataUrl: im.dataUrl });
      }
    });

    if (removedAnyImg && !nextBody.trim()) {
      nextBody = REDACT_BLOCK_TOKEN;
    }

    return {
      ...turn,
      ...(whoRes ? { who: whoRes.text } : {}),
      body: nextBody,
      ...(keptImages.length ? { images: keptImages } : { images: undefined }),
    };
  });

  const restoredHitCount: number = allHits.filter((h) => h.restored).length;
  const activeAutoHitCount: number = autoRedact ? allHits.length - restoredHitCount : 0;

  return {
    doc: {
      ...doc,
      title: titleRes.text,
      ...(subRes !== null ? { subtitle: subRes.text } : {}),
      turns,
    },
    autoHitCount: allHits.length,
    activeAutoHitCount,
    restoredHitCount,
    manualBlockCount,
    hits: allHits,
  };
}
