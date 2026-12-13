// 全站共用一个计时器（T86 体检 #21b）：只开一个、按各自间隔到点、页面隐藏时停、回来补一次。跑：npm run test:tick
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { makeTicker, TICK_BASE_MS } from '../client/src/cv/tick.ts';

// 假时钟：advance 推进时间并按间隔触发计时器
function fakeEnv() {
  let now = 0;
  let hidden = false;
  const timers = new Map();
  let next = 1;
  return {
    env: {
      now: () => now,
      setInterval: (fn, ms) => { const id = next++; timers.set(id, { fn, ms, due: now + ms }); return id; },
      clearInterval: (id) => timers.delete(id),
      hidden: () => hidden,
    },
    advance(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers.values()].sort((a, b) => a.due - b.due)[0];
        if (!due || due.due > end) break;
        now = due.due;
        due.due += due.ms;
        due.fn();
      }
      now = end;
    },
    setHidden(v) { hidden = v; },
    count: () => timers.size,
  };
}

test('多处订阅只开一个计时器，退订完就关', () => {
  const f = fakeEnv();
  const t = makeTicker(f.env);
  const offs = [t.subscribe(1000, () => {}), t.subscribe(30000, () => {}), t.subscribe(60000, () => {})];
  assert.equal(f.count(), 1);
  assert.equal(t.running(), 1);
  offs.forEach((off) => off());
  assert.equal(f.count(), 0);
  assert.equal(t.running(), 0);
});

test('各处按自己的间隔收到', () => {
  const f = fakeEnv();
  const t = makeTicker(f.env);
  const got = { a: 0, b: 0, c: 0 };
  t.subscribe(1000, () => { got.a += 1; });
  t.subscribe(5000, () => { got.b += 1; });
  t.subscribe(30000, () => { got.c += 1; });
  f.advance(60000);
  assert.equal(got.a, 60);
  assert.equal(got.b, 12);
  assert.equal(got.c, 2);
  assert.equal(TICK_BASE_MS, 1000);
});

test('页面隐藏时停表，一次都不叫；回来先补一次再接着走', () => {
  const f = fakeEnv();
  const t = makeTicker(f.env);
  let n = 0;
  t.subscribe(1000, () => { n += 1; });
  f.advance(3000);
  assert.equal(n, 3);
  f.setHidden(true);
  t.visibility();
  assert.equal(f.count(), 0);
  f.advance(60000);
  assert.equal(n, 3);
  f.setHidden(false);
  t.visibility();
  assert.equal(n, 4);
  assert.equal(f.count(), 1);
  f.advance(2000);
  assert.equal(n, 6);
});

test('隐藏时新来的订阅不开表，回来才开', () => {
  const f = fakeEnv();
  f.setHidden(true);
  const t = makeTicker(f.env);
  let n = 0;
  t.subscribe(1000, () => { n += 1; });
  assert.equal(f.count(), 0);
  f.setHidden(false);
  t.visibility();
  assert.equal(f.count(), 1);
  assert.equal(n, 1);
});
