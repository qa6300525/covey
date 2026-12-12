// 编号总账（v98）的形状校验：服务端 GET /api/ledger 和网页都经 web/shared/topicLedger.ts 的 ledgerOf，七行加起来不等于最新号的当没有。
// 跑：npm run test:ledger
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ledgerOf } from '../shared/topicLedger.ts';

const good = () => ({
  latest: 10,
  rows: { board: 4, archive: 1, lead: 1, empty: 1, outside: 2, unlisted: 1, missing: 0 },
  outside: { group: 1, answer_only: 1 },
  old_on_board: 3,
});

test('a ledger whose rows add up to the latest number comes through as it is', () => {
  assert.deepEqual(ledgerOf(good()), good());
});

test('rows that do not add up, a row missing or a count that is no count read as no ledger', () => {
  assert.equal(ledgerOf({ ...good(), latest: 11 }), null);
  const missingRow = good();
  delete missingRow.rows.missing;
  assert.equal(ledgerOf(missingRow), null);
  assert.equal(ledgerOf({ ...good(), old_on_board: -1 }), null);
  assert.equal(ledgerOf({ ...good(), rows: { ...good().rows, board: 4.5 } }), null);
  assert.equal(ledgerOf(null), null);
  assert.equal(ledgerOf('x'), null);
});

test('only the known channels of the outside row are kept, and none of zero', () => {
  const led = ledgerOf({ ...good(), outside: { group: 1, answer_only: 1, proxy: 0, elsewhere: 5 } });
  assert.deepEqual(led.outside, { group: 1, answer_only: 1 });
});
