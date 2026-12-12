// m01 瑞士国际大字报（极简占位版）：满版撞色底、巨型无衬线数字、日报 24 小时方块节奏条 / 周报 7 天柱。
// 还没落地的母题都先用它画（registry.js 的 FALLBACK），所以它只用 kit 里的通用件，不依赖哪套母题自己的数据。
(function (root) {
  'use strict';
  // 三组撞色：朱红、钴蓝、芥末黄。ink、muted 对 paper，band_ink 对 band（页脚）都过 WCAG 4.5:1（tests/test_report_v2.py 核对）。
  const PALETTES = [
    {name: '朱红', paper: '#C2361F', ink: '#FFFFFF', muted: '#FFE7DF', band: '#1B1B1B', band_ink: '#FFFFFF'},
    {name: '钴蓝', paper: '#1F4AA8', ink: '#FFFFFF', muted: '#DCE6FA', band: '#F2C230', band_ink: '#1B1B1B'},
    {name: '芥末黄', paper: '#E3B23C', ink: '#1B1B1B', muted: '#3D2F10', band: '#B32D1A', band_ink: '#FFFFFF'},
  ];

  function chart(view, k, c, x, y, w, h) {
    const parts = [];
    if (view.period === 'daily') {
      const hours = view.series.hourly, top = Math.max(...hours, 0.001), step = w / 24;
      hours.forEach((v, i) => {
        const side = v > 0 ? 6 + (step - 8) * Math.sqrt(v / top) : 3;
        parts.push(`<rect x="${(x + i * step + (step - side) / 2).toFixed(1)}" y="${(y + h - side).toFixed(1)}" `
          + `width="${side.toFixed(1)}" height="${side.toFixed(1)}" fill="${v > 0 ? c.ink : c.muted}"/>`);
      });
      [0, 6, 12, 18, 24].forEach(t => parts.push(k.text(String(t), x + t * step, y + h + 24,
        {size: 14, fill: c.muted, anchor: t === 0 ? 'start' : t === 24 ? 'end' : 'middle'})));
      return parts.join('');
    }
    const days = view.series.days, top = Math.max(...days.map(d => d.hours), 0.001), step = w / days.length;
    days.forEach((d, i) => {
      const bar = Math.max(d.hours > 0 ? 4 : 2, (h - 8) * d.hours / top);
      parts.push(`<rect x="${(x + i * step + step * .18).toFixed(1)}" y="${(y + h - bar).toFixed(1)}" `
        + `width="${(step * .64).toFixed(1)}" height="${bar.toFixed(1)}" fill="${d.hours > 0 ? c.ink : c.muted}"/>`);
      parts.push(k.text(d.weekday, x + i * step + step / 2, y + h + 24, {size: 14, fill: c.muted, anchor: 'middle'}));
    });
    return parts.join('');
  }

  function render(view, opts) {
    const k = opts.kit, c = opts.palette, W = opts.width, H = opts.height, m = view.metrics;
    const poster = view.copy.poster, rows = k.facts(view).slice(0, 3);
    const out = [`<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" data-motif="m01">`,
      `<rect width="${W}" height="${H}" fill="${c.paper}"/>`];
    const badge = view.label;
    out.push(`<rect x="40" y="40" width="${Math.min(520, 40 + k.measure(badge, k.fit(badge, 22, 480))).toFixed(0)}" height="46" fill="${c.ink}"/>`,
      k.text(badge, 60, 71, {size: 22, weight: 700, fill: c.paper, width: 480}));
    if (view.fallback) out.push(k.text(view.fallback, 40, 116, {size: 16, fill: c.muted, width: 520}));
    const number = k.one(m.hours);
    const big = k.fit(number, 176, 400);
    out.push(k.text(number, 34, 300, {size: big, weight: 900, fill: c.ink, width: 400, track: -4}),
      k.text('小时', 46 + k.measure(number, big), 300, {size: 40, weight: 700, fill: c.ink}),
      k.text(`AI 累计干活 · 约等于 ${k.one(m.workdays)} 个工作日`, 40, 350, {size: 24, fill: c.muted, width: 520}));
    if (poster) {
      out.push(k.text(poster.title, 40, 430, {size: 36, weight: 800, fill: c.ink, width: 520}),
        k.text(poster.sub, 40, 470, {size: 20, fill: c.muted, width: 520}));
    }
    rows.forEach((row, i) => {
      const y = 520 + i * 48;
      out.push(`<rect x="40" y="${y}" width="520" height="2" fill="${c.ink}"/>`,
        k.text(row.label, 40, y + 33, {size: 18, fill: c.muted}),
        k.text(row.value, 560, y + 33, {size: 22, weight: 700, fill: c.ink, anchor: 'end', width: 330}));
    });
    out.push(chart(view, k, c, 40, 676, 520, 46));
    out.push(`<rect x="0" y="${H - 64}" width="${W}" height="64" fill="${c.band}"/>`,
      k.seal(view.owner, 40, H - 56, 48, c.band_ink));
    const who = view.owner.name ? `${view.owner.name} 的 Covey 用量战报` : 'Covey 用量战报';
    out.push(k.text(who, 100, H - 26, {size: 18, weight: 700, fill: c.band_ink, width: 260}));
    if (view.footnote) out.push(k.text(view.footnote, 560, H - 26, {size: 14, fill: c.band_ink, anchor: 'end', width: 190}));
    out.push('</svg>');
    return out.join('');
  }

  root.CoveyReport.register('m01', render, {palettes: PALETTES});
})(typeof window !== 'undefined' ? window : globalThis);
