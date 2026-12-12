// 对话末屏窗口的纯核心（client/src/cv/feedWindow.ts 的 nextWin 加 topicSlot.ts 的 computeFeedStart）、动态组的 key 沿用
// （feedRows.ts keepClusterKeys）和本页展开记忆（foldMemory.ts FoldScope），用 fast-check 随机排事件对着模型核对。
// 守的是 T1949、T1955 踩过的几件事：你翻在上面看历史时新来组、补到更早的组，原来画着的一组都不卸（卸了就是闪一下折起来、
// 图片重取）；跟着最新时窗口不越涨越大、最新一组一直在；往上续画、定位只加不减；回底裁剪只裁上面，不裁掉最新一组和未读分界线；
// 窗口起点挪了、动态组第一条被挤出去，组的 key 照旧；展开记忆按最近用过的留，超了先丢最旧的。跑：npm run test:feedwin
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';
import { nextWin } from '../client/src/cv/feedWindow.ts';
import { computeFeedStart } from '../client/src/cv/topicSlot.ts';
import { keepClusterKeys } from '../client/src/cv/feedRows.ts';
import { FOLD_MAX, FoldScope } from '../client/src/cv/foldMemory.ts';

/* ---------- 末屏窗口 ---------- */

/** 被测的：useFeedWindow 里窗口那几行的接法（组数变了当次渲染就过一遍 nextWin，起点照 computeFeedStart 算） */
function render(w) {
  if (w.lenWas !== w.groups.length) {
    w.win = nextWin(w.win, { t: 'groups', lenWas: w.lenWas, len: w.groups.length, follow: w.follow, lineIdx: lineIdx(w) });
    w.lenWas = w.groups.length;
  }
  const start = computeFeedStart(w.groups.length, w.win, lineIdx(w));
  return { start, shown: w.groups.slice(start) };
}
const lineIdx = (w) => (w.line === null ? -1 : w.groups.indexOf(w.line));
const covers = (big, small) => small.every((id) => big.includes(id));

function always(w, view) {
  const len = w.groups.length;
  assert.ok(view.start >= 0 && view.start <= Math.max(0, len - 1), `起点 ${view.start} 落在 0..${len - 1}`);
  if (len) assert.equal(view.shown.at(-1), w.groups.at(-1), '最新一组一直画着');
  const li = lineIdx(w);
  if (li >= 0) assert.ok(view.shown.includes(w.groups[Math.max(0, li - 2)]), '未读分界线和它上面两组在窗口里');
}

const add = (w, k) => Array.from({ length: k }, () => (w.next += 1));

const windowCommands = [
  fc.integer({ min: 1, max: 5 }).map((k) => ({
    check: () => true,
    run(w) {
      const before = render(w);
      const win = w.win;
      w.groups.push(...add(w, k));
      const after = render(w);
      if (!w.follow) assert.ok(covers(after.shown, before.shown), '翻在上面看时新来组，原来画着的一组都不卸');
      else assert.equal(w.win, win, '跟着最新时窗口不变大');
      always(w, after);
    },
    toString: () => `新来 ${k} 组`,
  })),
  fc.integer({ min: 1, max: 5 }).map((k) => ({
    check: () => true,
    run(w) {
      const before = render(w);
      w.groups.unshift(...add(w, k).map((id) => -id));
      const after = render(w);
      assert.ok(covers(after.shown, before.shown), '补到更早的，原来画着的一组都不卸');
      if (w.follow && before.start > 0) assert.deepEqual(after.shown, before.shown, '跟着最新、窗口画满时补到更早的，画着的不变');
      always(w, after);
    },
    toString: () => `补到更早的 ${k} 组`,
  })),
  fc.constantFrom(16, 100).map((step) => ({
    check: (w) => render(w).start > 0,
    run(w) {
      const before = render(w);
      w.win = nextWin(w.win, { t: 'earlier', len: w.groups.length, start: before.start, step });
      const after = render(w);
      assert.ok(covers(after.shown, before.shown) && after.shown.length > before.shown.length, '往上续画只加不减、至少多一组');
      always(w, after);
    },
    toString: () => `往上续画 ${step} 组`,
  })),
  fc.constantFrom(8, 24).map((target) => ({
    check: () => true,
    run(w) {
      const before = render(w);
      w.win = nextWin(w.win, { t: 'expand', target });
      const after = render(w);
      assert.ok(covers(after.shown, before.shown), '第一帧后扩窗只加不减');
      always(w, after);
    },
    toString: () => `扩到 ${target} 组`,
  })),
  fc.nat().map((n) => ({
    check: (w) => render(w).start > 0,
    run(w) {
      const before = render(w);
      const gi = n % before.start;
      w.win = nextWin(w.win, { t: 'locate', len: w.groups.length, gi });
      const after = render(w);
      assert.ok(after.shown.includes(w.groups[gi]) && after.shown.includes(w.groups[Math.max(0, gi - 2)]), '定位的那组和它上面两组画出来');
      assert.ok(covers(after.shown, before.shown), '定位只加不减');
      always(w, after);
    },
    toString: () => `定位到第 ${n} 组`,
  })),
  // 回底裁剪：只在跟着最新时；起点收到 (现在的起点, 按基线组数算的起点] 里的某处（trimStartByHeight 量过像素定的）
  fc.record({ base: fc.constantFrom(8, 24), n: fc.nat() }).map(({ base, n }) => ({
    check: (w) => w.follow && computeFeedStart(w.groups.length, base, lineIdx(w)) > render(w).start,
    run(w) {
      const before = render(w);
      const baseStart = computeFeedStart(w.groups.length, base, lineIdx(w));
      const next = before.start + 1 + (n % (baseStart - before.start));
      w.win = nextWin(w.win, { t: 'trim', len: w.groups.length, start: next });
      const after = render(w);
      assert.ok(covers(before.shown, after.shown) && after.shown.length < before.shown.length, '回底裁剪只裁上面');
      always(w, after);
    },
    toString: () => `回底裁剪（基线 ${base}，第 ${n} 处）`,
  })),
  fc.boolean().map((follow) => ({
    check: () => true,
    run(w) {
      w.follow = follow;
    },
    toString: () => (follow ? '回到最新、跟着' : '往上翻、不跟了'),
  })),
];

test('末屏窗口：随机来新组、补更早的、续画、扩窗、定位、回底裁剪、跟不跟随，画着的组按规矩只加不减、最新一组一直在', () => {
  fc.assert(
    fc.property(
      fc.integer({ min: 0, max: 40 }),
      fc.constantFrom(4, 8, 24),
      fc.option(fc.nat(), { nil: null }),
      fc.boolean(),
      fc.commands(windowCommands, { maxCommands: 60, size: 'medium' }),
      (len, win, line, follow, cmds) => {
        const w = { groups: [], next: 0, win, lenWas: 0, follow, line: null };
        w.groups.push(...add(w, len));
        w.lenWas = len;
        if (line !== null && len) w.line = w.groups[line % len];
        always(w, render(w));
        fc.modelRun(() => ({ model: w, real: w }), cmds);
      },
    ),
    { numRuns: 300 },
  );
});

/* ---------- 动态组的 key ---------- */

/** 按 buildFeedRows 的分法把一串动态排成行：相邻两条以上可并的并成动态组（key 是 cl:第一条），钉住的（等你、出错）单独一行 */
function rowsOf(items) {
  const out = [];
  let buf = [];
  const flush = () => {
    if (buf.length === 1) out.push({ kind: 'act', key: buf[0].key });
    else if (buf.length > 1) out.push({ kind: 'cluster', key: `cl:${buf[0].key}`, items: buf.map((x) => ({ key: x.key })) });
    buf = [];
  };
  for (const it of items) {
    if (it.pinned) {
      flush();
      out.push({ kind: 'act', key: it.key });
    } else buf.push(it);
  }
  flush();
  return out;
}

test('动态组的 key：窗口起点往后挪、新动态接在后面、并组边界变了，还在的组 key 不变，同一屏里 key 不重复', () => {
  const event = fc.record({ drop: fc.integer({ min: 0, max: 3 }), add: fc.integer({ min: 0, max: 4 }), pinnedEvery: fc.integer({ min: 2, max: 7 }) });
  fc.assert(
    fc.property(fc.integer({ min: 0, max: 12 }), fc.array(event, { minLength: 1, maxLength: 20 }), (first, events) => {
      let n = 0;
      const make = (k, every) => Array.from({ length: k }, () => ({ key: `t${(n += 1)}`, pinned: n % every === 0 }));
      let items = make(first, 5);
      let prev = keepClusterKeys(null, rowsOf(items));
      for (const ev of events) {
        items = [...items.slice(ev.drop), ...make(ev.add, ev.pinnedEvery)];
        const next = keepClusterKeys(prev, rowsOf(items));
        assert.equal(new Set(next.map((r) => r.key)).size, next.length, '同一屏里 key 不重复');
        const was = new Map();
        for (const r of prev) if (r.kind === 'cluster') for (const it of r.items) was.set(it.key, r);
        for (const r of next) {
          if (r.kind !== 'cluster') continue;
          const olds = new Set(r.items.map((it) => was.get(it.key)).filter(Boolean));
          if (olds.size !== 1) continue;
          const [old] = olds;
          const heirs = next.filter((x) => x.kind === 'cluster' && x.items.some((it) => old.items.some((o) => o.key === it.key)));
          if (heirs.length === 1) assert.equal(r.key, old.key, `${old.key} 还在（换成 ${r.items.map((it) => it.key).join(',')}），key 照旧`);
        }
        prev = next;
      }
    }),
    { numRuns: 400 },
  );
});

/* ---------- 本页展开记忆 ---------- */

test('展开记忆：随机点开收起几百条，读回来的和模型一样；超过上限先丢最久没动过的', () => {
  const op = fc.oneof(
    fc.record({ t: fc.constant('set'), ids: fc.array(fc.integer({ min: 0, max: 600 }), { minLength: 1, maxLength: 3 }), v: fc.boolean() }),
    fc.record({ t: fc.constant('any'), ids: fc.array(fc.integer({ min: 0, max: 600 }), { maxLength: 4 }) }),
  );
  fc.assert(
    fc.property(fc.array(op, { minLength: 1, maxLength: 1500 }), (ops) => {
      const scope = new FoldScope();
      const model = new Map();
      for (const o of ops) {
        const ids = o.ids.map((i) => `f${i}`);
        if (o.t === 'set') {
          scope.set(ids, o.v);
          for (const id of ids) {
            if (model.get(id) === o.v) continue;
            model.delete(id);
            model.set(id, o.v);
          }
          while (model.size > FOLD_MAX) model.delete(model.keys().next().value);
        } else {
          const vals = ids.map((id) => model.get(id));
          const want = vals.includes(true) ? true : vals.includes(false) ? false : undefined;
          assert.equal(scope.any(ids), want);
        }
      }
      for (let i = 0; i <= 600; i += 1) assert.equal(scope.get(`f${i}`), model.get(`f${i}`));
    }),
    { numRuns: 60 },
  );
});
