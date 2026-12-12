// 用量战报 v2 的海报模板注册表：32 套母题共用的入口和小工具。飞书出图（app/panels/usage_report.py 把本文件、
// motifs/mNN.js 和一期数据放进一页，无头 Chromium 截图）和网页用同一份，契约见同目录 README.md。
//
// 每套母题一个文件 motifs/mNN.js，调 CoveyReport.register('mNN', render, meta) 注册：render(view, opts) 返回一段
// W × H（600 × 820）的 SVG 字符串；meta.palettes 是它的配色变体（个数和 motifs.json 的 variants 一样，前景对底色过
// WCAG 4.5:1）。还没注册的母题按 FALLBACK 画，所以 32 套可以一套一套补。模板不联网、不读文件、不用 Math.random：
// 要“随机”的装饰从 kit.stream(view.draw.seed) 取，同一期同一张永远画得一样。
(function (root) {
  'use strict';
  const W = 600, H = 820, FALLBACK = 'm01';
  const ID = /^m\d{2}$/;
  const SANS = '"Noto Sans CJK SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif';
  const SERIF = '"Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", "STSong", serif';
  const motifs = {};

  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const one = x => Number(x).toFixed(1).replace(/\.0$/, '');  // 留一位小数，整数不带 .0，同 core/report_copy.py one。
  const pct = x => (x * 100).toFixed(1).replace(/\.0$/, '') + '%';
  const every = x => x >= 10 ? String(Math.round(x)) : x.toFixed(1).replace(/\.0$/, '');

  // 32 位 FNV-1a（UTF-8 字节）和 mulberry32，和 core/report_motifs.py 的 seed、stream 逐位一样。
  function fnv1a32(text) {
    let h = 0x811c9dc5;
    for (const b of new TextEncoder().encode(String(text))) h = Math.imul(h ^ b, 0x01000193) >>> 0;
    return h >>> 0;
  }
  const seed = (ownerSeed, period, dateKey, nonce) => fnv1a32(`${ownerSeed}|${period}|${dateKey}|${nonce}`);
  function stream(value) {
    let a = value >>> 0;
    return () => {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), a | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  // 一行字估宽：中文按一个字号宽，数字 0.58，小数点、冒号和空格 0.3，其余 0.56 个字号。
  function measure(words, size) {
    let wide = 0;
    for (const ch of String(words)) {
      wide += /[\u2e80-\u9fff\uff00-\uffef]/.test(ch) ? 1 : /[.,:· ]/.test(ch) ? 0.3 : /[0-9]/.test(ch) ? 0.58 : 0.56;
    }
    return wide * size;
  }
  // 超过 width 就按比例缩字号：不折行、不截断。
  function fit(words, size, width) {
    const wide = measure(words, size);
    return width && wide > width ? Math.floor(size * width / wide * 10) / 10 : size;
  }
  function text(words, x, y, o) {
    const size = fit(words, o.size, o.width);
    return `<text x="${x}" y="${y}" font-family='${o.family || SANS}' font-size="${size}" font-weight="${o.weight || 400}"`
      + ` fill="${o.fill}" text-anchor="${o.anchor || 'start'}"${o.track ? ` letter-spacing="${o.track}"` : ''}>${esc(words)}</text>`;
  }

  // 大白话的辅证几行：[{key, label, value}]，按这一期的叙事顺序，降级藏起来的不出现。
  function facts(view) {
    const m = view.metrics, hide = new Set(view.hidden), rows = {};
    if (!hide.has('peak')) rows.peak = {label: '最多同时开动', value: `${m.peak} 个 AI`};
    if (!hide.has('night_hours')) rows.night = {label: '睡后加班（0–7 点）', value: `${one(m.night_hours)} 小时`};
    rows.done = {label: '做完', value: `${m.done} 轮` + (hide.has('pass_rate') ? '' : ` · 一次跑通 ${pct(m.pass_rate)}`)};
    if (view.no_interrupt) rows.ask = {label: '打扰你', value: '全程没打扰'};
    else if (!hide.has('ask_every')) rows.ask = {label: '打扰你', value: `每 ${every(m.ask_every)} 轮问 1 次`};
    if (!hide.has('streak')) rows.streak = {label: '连跑', value: `${m.streak} 天`};
    if (!hide.has('top_tool')) rows.tool = {label: '主力工具', value: `${m.top_tool.name} ${pct(m.top_tool.share)}`};
    if (view.period === 'weekly_7d') rows.best = {label: '最猛一天', value: `${m.best_day.weekday} ${one(m.best_day.hours)} 小时`};
    const order = view.period === 'daily' ? ['peak', 'night', 'done', 'ask', 'streak', 'tool']
      : ['done', 'best', 'night', 'tool', 'ask', 'streak', 'peak'];
    return order.filter(key => rows[key]).map(key => Object.assign({key}, rows[key]));
  }

  // 私章：shape 是 round、square 或 grid；有名字时圆章、方章里刻名字（最多 3 个字），否则刻 5×5 对称格子。
  function seal(owner, x, y, size, color) {
    const s = size, r = s / 2, cells = owner.seal.grid, name = Array.from(owner.name || '').slice(0, 3);
    const grid = (gx, gy, gs) => cells.map((row, i) => Array.from(row).map((bit, j) => bit === '1'
      ? `<rect x="${gx + j * gs / 5}" y="${gy + i * gs / 5}" width="${gs / 5}" height="${gs / 5}" fill="${color}"/>` : '').join('')).join('');
    let mark = owner.seal.shape === 'round'
      ? `<circle cx="${x + r}" cy="${y + r}" r="${r - 1.5}" fill="none" stroke="${color}" stroke-width="3"/>`
      : `<rect x="${x + 1.5}" y="${y + 1.5}" width="${s - 3}" height="${s - 3}" fill="none" stroke="${color}" stroke-width="3"/>`;
    if (name.length && owner.seal.shape !== 'grid') {
      // 竖排的字高加起来要落在章框里：三个字时 3 × .27 × 1.02 ≈ .83 个章高，两个字 .69，一个字 .5。
      const size2 = [s * .5, s * .34, s * .27][name.length - 1];
      mark += name.map((ch, i) => text(ch, x + r, y + r + size2 * .36 + (i - (name.length - 1) / 2) * size2 * 1.02,
        {size: size2, weight: 700, fill: color, anchor: 'middle', family: SERIF})).join('');
    } else {
      mark += grid(x + s * .2, y + s * .2, s * .6);
    }
    return `<g data-seal="${owner.seal.shape}">${mark}</g>`;
  }

  const kit = {W, H, SANS, SERIF, esc, one, pct, every, fnv1a32, seed, stream, measure, fit, text, facts, seal};

  function register(id, render, meta) {
    if (!ID.test(id) || typeof render !== 'function') throw new Error('母题要写成 mNN，并给一个 render(view, opts)');
    motifs[id] = {render, palettes: (meta && meta.palettes) || []};
  }
  // 这一期实际用哪套画：抽中的已经注册就是它，否则 FALLBACK。
  const resolve = view => (view.draw && motifs[view.draw.motif] ? view.draw.motif : FALLBACK);
  function renderMotif(view, opts) {
    const id = resolve(view), entry = motifs[id];
    const variant = Math.min(view.draw ? view.draw.variant : 0, Math.max(entry.palettes.length - 1, 0));
    return entry.render(view, Object.assign({width: W, height: H, kit, palette: entry.palettes[variant], variant}, opts || {}));
  }
  const info = id => (motifs[id] ? {palettes: motifs[id].palettes.slice()} : null);
  const registered = () => Object.keys(motifs).sort();

  root.CoveyReport = {W, H, FALLBACK, kit, register, resolve, renderMotif, info, registered};
})(typeof window !== 'undefined' ? window : globalThis);
