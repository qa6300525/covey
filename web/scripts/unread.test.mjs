// 大厅未读位置的单测（T992，cv/unread.ts）。跑：npm run test:unread
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as U from '../client/src/cv/unread.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const row = (key, at, role = 'agent', synth) => ({ key, role, room_at: at, ...(synth ? { synth } : {}) });
const rows = [
  row('a1', 10, 'owner'), row('a2', 20), row('a3', 30), row('e1', 35, 'event'), row('o1', 40, 'owner'), row('a4', 50),
  row('q1', 55, 'event', 'question'), row('p1', 60, 'event', 'project'), row('c1', 65, 'event', 'collab'), row('a5', 70),
];

test('数的是别人说的：回答和等你的问题；你自己说的、事件行、专项进出、协作往返不数', () => {
  const u = U.unreadOf(rows, { key: 'a1', at: 10 });
  assert.deepEqual(u, { first: 1, n: 5 }); // a2 a3 a4 q1 a5
  assert.equal(U.counts(row('x', 1, 'owner', 'sent')), false);
  assert.equal(U.counts(row('x', 1, 'event', 'receipt')), false);
  assert.equal(U.counts(row('x', 1, 'event')), false);
});

test('没有已读位置当全读过：第一次来不画线、不数', () => {
  assert.deepEqual(U.unreadOf(rows, null), { first: -1, n: 0 });
  assert.equal(U.lineBefore(rows, null), -1);
});

test('已读位置在最新一条：没有未读；在中间：从下一条数起', () => {
  assert.deepEqual(U.unreadOf(rows, U.latestMark(rows)), { first: -1, n: 0 });
  assert.deepEqual(U.unreadOf(rows, { key: 'a3', at: 30 }), { first: 5, n: 3 }); // a4 q1 a5
});

test('已读位置那一条已经不在窗口里：按时刻找位置', () => {
  assert.deepEqual(U.unreadOf(rows, { key: 'gone', at: 52 }), { first: 6, n: 2 }); // q1 a5
  assert.equal(U.boundary(rows, { key: 'gone', at: 5 }), -1);
  // 整个窗口都比它新：全算未读（页面写 99+ 封顶），第一条前面没东西，不画线
  assert.equal(U.unreadOf(rows, { key: 'gone', at: 5 }).first, 1);
  assert.equal(U.lineBefore(rows.slice(1), { key: 'gone', at: 5 }), -1);
});

test('同一条换了位置（在跑的一轮结束后时刻变了）：按 key 找，不当未读', () => {
  const moved = [row('a1', 10, 'owner'), row('a2', 90)];
  assert.deepEqual(U.unreadOf(moved, { key: 'a2', at: 20 }), { first: -1, n: 0 });
});

test('分界线画在第一条未读前面；第一条未读是时间线的第一条时不画', () => {
  assert.equal(U.lineBefore(rows, { key: 'a3', at: 30 }), 5);
  assert.equal(U.lineBefore(rows.slice(1), { key: 'gone', at: 0 }), -1);
});

test('已读位置只往前推，不退回去', () => {
  const a = { key: 'a3', at: 30 };
  const b = { key: 'a5', at: 70 };
  assert.deepEqual(U.advance(a, b), b);
  assert.deepEqual(U.advance(b, a), b);
  assert.deepEqual(U.advance(null, a), a);
  assert.deepEqual(U.advance(a, null), a);
  assert.equal(U.sameMark(a, { ...a }), true);
  assert.equal(U.sameMark(a, null), false);
  assert.equal(U.sameMark(null, null), true);
});

test('浮动按钮分两段：分界线在下面写“↓ N 条未读”，已经到了或过了就是“回到最新”；在底部不画', () => {
  assert.equal(U.stageOf(false, 3, true), 'none');
  assert.equal(U.stageOf(true, 3, true), 'unread');
  assert.equal(U.stageOf(true, 3, false), 'latest');
  assert.equal(U.stageOf(true, 0, true), 'latest');
  assert.equal(U.unreadWords(3), '3 条未读');
  assert.equal(U.unreadWords(100), '99+ 条未读');
});

test('存取：坏数据、满了、没有 localStorage 都当没有', () => {
  const mem = new Map();
  const store = { getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => void mem.set(k, v), removeItem: (k) => void mem.delete(k) };
  assert.equal(U.loadMark(store), null);
  U.saveMark({ key: 'a2', at: 20 }, store);
  assert.deepEqual(U.loadMark(store), { key: 'a2', at: 20 });
  mem.set('covey.room.read', '{"key":3}');
  assert.equal(U.loadMark(store), null);
  mem.set('covey.room.read', 'not json');
  assert.equal(U.loadMark(store), null);
  const full = { getItem: () => null, setItem: () => { throw new Error('quota'); }, removeItem: () => {} };
  assert.doesNotThrow(() => U.saveMark({ key: 'a', at: 1 }, full));
  assert.equal(U.loadMark(null), null);
});

test('跨端分房未读接入：纯管家、专项负责人与全部动态三类房间共用水位引擎，且不挪用橙色', () => {
  const scrollSrc = readFileSync(join(CV, 'useFeedScroll.ts'), 'utf8');
  assert.match(scrollSrc, /const activeReadKey: string \| null =/u);
  assert.match(scrollSrc, /const hall: boolean = Boolean\(activeReadKey\);/u);
  assert.match(readFileSync(join(CV, 'Conversation.tsx'), 'utf8'), /import '\.\/unread\.css'/u);
  const css = readFileSync(join(CV, 'unread.css'), 'utf8');
  assert.doesNotMatch(css, /--wait|orange|#f5a524|#f5b13d/iu); // 橙色只说等你和可能卡住
});
