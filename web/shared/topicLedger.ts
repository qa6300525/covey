/** 编号总账（v98，settings 条目 topic_ledger）的读：服务端 GET /api/ledger 和网页都只认这里放行的形状。
 *  Covey 那边按构造保证各行加起来等于最新号（covey/app/web/web_ledger.py）；对不上就是数据坏了，当没有，不画一份自相矛盾的账。 */
import { LEDGER_OUTSIDE, LEDGER_ROWS, type TopicLedger } from './api.interface';

const count = (v: unknown): number | null => (typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 ? v : null);

export function ledgerOf(data: unknown): TopicLedger | null {
  if (!data || typeof data !== 'object') return null;
  const d = data as Record<string, unknown>;
  const latest = count(d.latest);
  const oldOnBoard = count(d.old_on_board);
  const rawRows = d.rows && typeof d.rows === 'object' ? (d.rows as Record<string, unknown>) : null;
  if (latest === null || oldOnBoard === null || !rawRows) return null;
  const rows = {} as TopicLedger['rows'];
  let sum = 0;
  for (const row of LEDGER_ROWS) {
    const n = count(rawRows[row]);
    if (n === null) return null;
    rows[row] = n;
    sum += n;
  }
  if (sum !== latest) return null;
  const rawOutside = d.outside && typeof d.outside === 'object' ? (d.outside as Record<string, unknown>) : {};
  const outside: TopicLedger['outside'] = {};
  for (const kind of LEDGER_OUTSIDE) {
    const n = count(rawOutside[kind]);
    if (n) outside[kind] = n;
  }
  return { latest, rows, outside, old_on_board: oldOnBoard };
}
