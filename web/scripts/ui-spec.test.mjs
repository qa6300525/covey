// 智能 UI 的 ui 块：网页的规格和表达式（client/src/cv/uiSpec.ts）和 Bridge 的 covey/core/ui_spec.py 读同一份样例
// （covey tests/fixtures/ui/），表达式的值、写出来的字、规格认不认、默认值和指标都要一模一样
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const src = readFileSync(new URL('../client/src/cv/uiSpec.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText;
const { evaluate, show, fill, parseUi, defaults, metricLines } = await import(`data:text/javascript,${encodeURIComponent(js)}`);
const expr = JSON.parse(readFileSync(new URL('../../tests/fixtures/ui/expr.json', import.meta.url), 'utf8'));
const specs = JSON.parse(readFileSync(new URL('../../tests/fixtures/ui/specs.json', import.meta.url), 'utf8'));

for (const c of expr.cases) {
  test(`表达式和 Python 一样：${c.expr}`, () => {
    assert.equal(show(evaluate(c.expr, expr.names)), c.shown);
  });
}
for (const c of specs) {
  test(`规格和 Python 一样：${c.name}`, () => {
    if (!c.ok) {
      assert.throws(() => parseUi(c.text));
      return;
    }
    const spec = parseUi(c.text);
    assert.deepEqual(defaults(spec), c.defaults);
    for (const row of c.lines) assert.deepEqual(metricLines(spec, row.values), row.lines);
  });
}
test('模板里算不出来的写成破折号', () => {
  assert.equal(fill('a={{ 1 + 1 }}, b={{ nope }}', {}), 'a=2, b=—');
});
