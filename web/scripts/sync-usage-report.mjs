#!/usr/bin/env node
/**
 * 同步用量战报的共享资产：唯一准源在 covey/assets/usage_report/（palettes.json、copy.json、poster.js），
 * 镜像到 web/client/src/cv/usage-report/ 供前端打包、类型检查、单测与独立打包部署共用。
 *
 * 用法（在 web/ 下）：
 *   node scripts/sync-usage-report.mjs          从 covey/assets/usage_report/ 同步
 *   node scripts/sync-usage-report.mjs --check  只核对逐字节一致（不一致退出 1）
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const WEB = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SRC = path.resolve(WEB, '..', 'covey', 'assets', 'usage_report');
const DST = path.join(WEB, 'client', 'src', 'cv', 'usage-report');
const FILES = ['palettes.json', 'copy.json', 'poster.js'];
const checkOnly = process.argv.includes('--check');

if (!fs.existsSync(SRC)) {
  const missing = FILES.filter((f) => !fs.existsSync(path.join(DST, f)));
  if (missing.length > 0) {
    console.error(`[sync-usage-report] 缺少共享资产：${missing.join(', ')}`);
    process.exit(1);
  }
  process.exit(0);
}

if (checkOnly) {
  const diffs = [];
  for (const name of FILES) {
    const a = path.join(SRC, name);
    const b = path.join(DST, name);
    if (!fs.existsSync(b) || !fs.readFileSync(a).equals(fs.readFileSync(b))) diffs.push(name);
  }
  if (diffs.length > 0) {
    console.error(`[sync-usage-report] 网页镜像与 covey/assets/usage_report/ 不一致：${diffs.join(', ')}；请运行 node scripts/sync-usage-report.mjs`);
    process.exit(1);
  }
  process.exit(0);
}

fs.mkdirSync(DST, { recursive: true });
let copied = 0;
for (const name of FILES) {
  const from = path.join(SRC, name);
  const to = path.join(DST, name);
  const raw = fs.readFileSync(from);
  if (fs.existsSync(to) && fs.readFileSync(to).equals(raw)) continue;
  fs.writeFileSync(to, raw);
  copied += 1;
}
if (copied > 0) console.log(`[sync-usage-report] 已同步 ${copied} 个文件到 ${path.relative(WEB, DST)}`);
