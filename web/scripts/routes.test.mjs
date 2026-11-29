// 按路由拆包（T86 体检 #21a）的几条约束。跑：npm run test:routes
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const app = readFileSync(join(SRC, 'app.tsx'), 'utf8');

test('拆出去的页面用 lazyRoute，不用 React.lazy 和 Suspense（重试优先级的渲染会被每秒的更新一直打断，在跑的话题打开是空白）', () => {
  assert.doesNotMatch(app, /\blazy\(|<Suspense\b/u);
  assert.match(app, /lazyRoute\(\(\) => import\('\.\/cv\/TopicPage'\)\)/u);
  // 看板（首页）跟外壳一起到，不拆
  assert.match(app, /^import Board from '\.\/cv\/Board';$/mu);
});

test('各页从 cv/Head 引页头，不再从 Shell 引（否则拆出去的块会把外壳带上）', () => {
  const cv = join(SRC, 'cv');
  const bad = readdirSync(cv).filter((f) => /\.tsx$/u.test(f) && f !== 'Shell.tsx').filter((f) => /from '\.\/Shell'/u.test(readFileSync(join(cv, f), 'utf8')));
  assert.deepEqual(bad, []);
});
