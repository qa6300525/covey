import test from 'node:test';
import assert from 'node:assert/strict';
import { parseSearchQuery } from '../server/modules/workbench/search-query.ts';

test('parseSearchQuery extracts Feishu document token from URLs', () => {
  const res = parseSearchQuery('https://bytedance.larkoffice.com/docx/AbCdEf1234567890?from=from_copylink');
  assert.deepEqual(res, {
    raw: 'https://bytedance.larkoffice.com/docx/AbCdEf1234567890?from=from_copylink',
    kind: 'token',
    needle: 'abcdef1234567890',
    tail: '',
  });
});

test('parseSearchQuery preserves full path and extracts last two segments for fallback', () => {
  const res = parseSearchQuery('/Users/bytedance/covey-data/tmp/t160-7231fbc/full-no-ext.log');
  assert.deepEqual(res, {
    raw: '/Users/bytedance/covey-data/tmp/t160-7231fbc/full-no-ext.log',
    kind: 'path',
    needle: '/users/bytedance/covey-data/tmp/t160-7231fbc/full-no-ext.log',
    tail: 't160-7231fbc/full-no-ext.log',
  });
});

test('parseSearchQuery normalizes plain keywords and returns null for blank input', () => {
  assert.equal(parseSearchQuery('   '), null);
  assert.deepEqual(parseSearchQuery('“Run_Carbon.py”'), {
    raw: 'Run_Carbon.py',
    kind: 'keyword',
    needle: 'run_carbon.py',
    tail: '',
  });
});
