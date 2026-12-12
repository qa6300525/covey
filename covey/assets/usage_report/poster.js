// 用量战报的海报：一张 900 × 1680 逻辑像素的画布，按 2 倍出 1800 × 3360。
// 只读两样东西：快照 snap（app/panels/usage_report.py 的 snapshot，全是聚合后的数）和成稿 ed（core/report_style.py
// 的 edition：色盘和填好数的文字）。Bridge 出图（无头 Chromium 截图）和网页工坊用同一个 draw，版式只有这一份。
// 不联网、不读文件，字体用机器上的宋体和黑体，没有就退回浏览器默认。
(function (root) {
  'use strict';
  const W = 900, H = 1680, SCALE = 2;
  const SERIF = '"Noto Serif CJK SC", "Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", serif';
  const SANS = '"Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif';
  const EDITIONS = {today: '日报', yesterday: '日报', week: '周报', last_week: '周报', '7d': '七日刊', '30d': '月刊'};
  const pad = x => String(x).padStart(2, '0');
  const fix = x => Number(x).toFixed(1);
  const pct = x => (x * 100).toFixed(1) + '%';
  const dm = d => Number(d.slice(5, 7)) + ' 月 ' + Number(d.slice(8, 10)) + ' 日';
  const weekDay = d => '周' + '日一二三四五六'[new Date(d + 'T12:00:00Z').getUTCDay()];
  const biggest = a => a.indexOf(Math.max(...a));
  const amount = v => v >= 1e8 ? [fix(v / 1e8), '亿'] : v >= 1e4 ? [fix(v / 1e4), '万'] : [String(Math.round(v)), ''];

  function pen(canvas) {
    const g = canvas.getContext('2d', {alpha: false});
    const line = (x1, y1, x2, y2, color, size = 1) => {
      g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.lineWidth = size; g.strokeStyle = color; g.stroke();
    };
    const rect = (x, y, w, h, color) => { g.fillStyle = color; g.fillRect(x, y, w, h); };
    const disc = (x, y, r, color) => { g.fillStyle = color; g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI); g.fill(); };
    const path = (d, color, stroke = 0) => {
      const p = typeof d === 'string' ? new Path2D(d) : d;
      if (stroke) { g.lineWidth = stroke; g.strokeStyle = color; g.stroke(p); } else { g.fillStyle = color; g.fill(p); }
    };
    // 一行字：超出 width 就按比例缩小字号，不折行、不截断。
    const text = (words, x, y, size, color, font = SERIF, align = 'left', width = 790, track = 0, weight = 400) => {
      g.save(); g.fillStyle = color; g.textAlign = align; g.textBaseline = 'alphabetic';
      g.letterSpacing = track + 'px';
      let scale = size;
      g.font = `${weight} ${scale}px ${font}`;
      const w = g.measureText(words).width;
      if (w > width) { scale = size * width / w; g.font = `${weight} ${scale}px ${font}`; }
      const drawn = g.measureText(words).width;
      g.fillText(words, x, y); g.restore();
      return drawn;
    };
    const rosette = (x, y, r, color) => {
      g.save(); g.translate(x, y);
      for (let j = 0; j < 12; j++) { g.rotate(Math.PI / 6); rect(-r * .083, 0, r * .166, r, color); }
      g.restore();
    };
    return {g, line, rect, disc, path, text, rosette};
  }

  // 鹌鹑印章：背羽、脸纹和尾羽都是矢量线条，放大不糊。
  function quail(p, x, y, scale, col) {
    const {g, line, disc, path} = p, i = col.ink, w = col.paper, a = col.accent;
    g.save(); g.translate(x, y); g.scale(scale, scale); g.lineJoin = 'round'; g.lineCap = 'round';
    disc(141, 94, 79, a);
    g.save(); g.clip(new Path2D('M62 94a79 79 0 1 1 158 0a79 79 0 1 1-158 0'));
    for (let h = 110; h < 183; h += 5) line(54, h, 224, h, w, .8 + (h - 110) * .021);
    g.restore();
    path('M84 191 L89 213 71 220 90 216 99 218 97 214 92 212 96 192 M131 188 L147 208 134 217 150 212 163 215 151 209 139 186', i);
    path('M73 62 Q61 38 37 44 Q21 46 22 34 Q23 23 38 28 Q65 36 77 60', i);
    path('M74 60 Q66 39 46 30 Q35 25 39 20 Q44 15 53 24 Q73 42 78 57', i);
    const body = 'M45 82 Q46 56 71 51 Q92 47 107 75 Q113 86 131 91 Q177 96 198 130 L228 144 204 152 222 164 181 163 Q165 202 105 202 Q66 203 44 174 Q22 151 40 114 Q52 93 45 82Z';
    path(body, w, 8); path(body, i);
    path('M47 79 L23 90 48 91 55 87 M27 92 L48 99 53 92', i);
    path('M44 76 Q65 45 93 67 Q67 56 48 82Z M52 92 Q59 111 77 107 Q96 99 93 78 C107 97 88 125 62 115 L48 101Z', w);
    disc(64, 78, 6.1, w); disc(64.4, 78, 3.6, i); disc(63, 76.8, 1, w);
    path('M104 83 C120 121 71 145 43 117 Q57 123 67 122 C81 131 106 109 104 83', w);
    const belly = 'M40 129 Q67 143 85 138 Q105 180 162 180 C113 218 29 193 40 129';
    path(belly, w);
    g.save(); g.clip(new Path2D(belly));
    for (let v = 128; v < 207; v += 10) {
      for (let u = 26 + (v % 20) * .67; u < 172; u += 13) path('M' + u + ' ' + v + 'q6 9 12 -1q-4 16 -12 1', i);
    }
    g.restore();
    path('M89 132 C107 90 163 101 195 140 Q135 124 116 131 Q161 134 202 155 Q125 185 89 132Z', i);
    for (let j = 0; j < 7; j++) path('M' + (94 + j * 4) + ' ' + (127 - j * 3) + ' Q' + (114 + j * 5) + ' ' + (91 + j * 2) + ' ' + (169 + j * 5) + ' ' + (127 + j * 3), w, 1.6);
    for (let j = 0; j < 8; j++) path('M' + (92 + j * 5) + ' ' + (135 - j * .1) + ' Q' + (108 + j * 6) + ' ' + (166 - j * 3) + ' ' + (152 + 7 * j) + ' ' + (167 - j * 1.65), w, j === 0 ? 2.7 : 1.4);
    for (let j = 0; j < 3; j++) line(167 + j * 8, 136 + j * 3, 207 + j * 3, 150 + j * 3, w, 1.3);
    for (let j = 0; j < 3; j++) line(41 + j * 22, 223 + j * 3, 185 - j * 16, 223 + j * 3, i, 1.3 - j * .25);
    g.restore();
  }

  // 纸面：固定种子的细纤维点，同一张图每次画出来一样。
  function paper(p, col) {
    const {g, rect} = p;
    rect(0, 0, W, H, col.paper);
    let seed = 7253;
    const rand = () => { seed = seed * 16807 % 2147483647; return seed / 2147483647; };
    g.save(); g.globalAlpha = .065; g.fillStyle = col.ink;
    for (let n = 0; n < 41000; n++) g.fillRect(rand() * W, rand() * H, .4 + rand() * 1.45, .35 + rand() * .6);
    g.restore();
  }

  function draw(canvas, snap, ed) {
    canvas.width = W * SCALE; canvas.height = H * SCALE;
    const p = pen(canvas), {g, text: T, line, rect, rosette} = p, col = ed.palette;
    const {paper: w, ink: i, muted: m, rule: r, tint: t, accent: a} = col;
    g.scale(SCALE, SCALE); paper(p, col);
    const left = 53, right = 847, span = 794;
    const rule = (y, size = 1, color = r) => line(left, y, right, y, color, size);
    const daily = snap.days.length === 1, monthly = snap.days.length > 10;
    const range = snap.since.replace(/-/g, ' . ') + (daily ? '' : ' — ' + snap.until.slice(5).replace('-', ' . '));

    // 报头
    T('Covey', 49, 112, 91, i, SERIF, 'left', 298, -4.6, 700);
    line(339, 55, 339, 115, i, 1.8);
    T('用量' + EDITIONS[snap.period], 364, 103, 43, i, SERIF, 'left', 200, 3, 700);
    T(range, right, 76, 22, i, SANS, 'right', 277, .2);
    T(snap.partial ? '截至 ' + dm(snap.until) + ' ' + snap.cutoff : dm(snap.until) + ' 收版', right, 114, 22, m, SANS, 'right', 278);
    rule(149, 5, i); rule(158, 1.7, i);
    if (!(snap.hours > 0)) {
      T('这一期还没有可统计的工时', left, 326, 52, i, SERIF, 'left', 790, 0, 700);
      T('等任务跑起来再看，或者换个周期。', left, 393, 35, m, SANS);
      return null;
    }

    // 头条：题目、鹌鹑、大数字、副标题
    T(ed.title, left, 241, 52, i, SERIF, 'left', 788, .5, 700);
    quail(p, 626, 266, .94, col);
    const unitW = Math.min(250, 30 + ed.unit.length * 44);
    const numberW = T(ed.number, 43, 466, 232, a, SERIF, 'left', 555 - unitW, -10, 700);
    T(ed.unit, 55 + numberW + 9, 461, 44, i, SERIF, 'left', unitW, 0, 700);
    T(ed.subtitle, 54, 547, 31, i, SERIF, 'left', 789, .05);
    rule(584, 2.2, i);

    // 柱图：单日每三小时一根，多日每天一根
    const hours = snap.hourly;
    const bars = daily ? Array.from({length: 8}, (_, j) => hours.slice(j * 3, j * 3 + 3).reduce((x, y) => x + y, 0))
      : snap.days.map(day => day.hours);
    const max = Math.max(...bars, 1e-9), best = biggest(bars), barW = span / bars.length, gap = monthly ? 6 : barW * .28;
    const cut = Number(snap.cutoff.slice(0, 2)) + Number(snap.cutoff.slice(3, 5)) / 60;
    T(daily ? '每三小时，跑了多久' : '每天跑了多久', left, 641, 34, i, SERIF, 'left', 400, 0, 700);
    const tag = daily ? pad(best * 3) + ':00–' + pad(best * 3 + 3) + ':00' : dm(snap.days[best].date);
    T((bars.filter(h => h === max).length > 1 ? '并列最高  ' : '最高  ') + tag + '  /  ' + fix(max) + ' 小时', right, 639, 24, a, SANS, 'right', 416);
    for (let j = 0; j < bars.length; j++) {
      const ctr = left + (j + .5) * barW, b = bars[j], h = b / max * 146, hi = b === max;
      const future = daily && snap.partial && j * 3 >= cut;
      const ongoing = snap.partial && (daily ? (j * 3 < cut && (j + 1) * 3 > cut) : j === bars.length - 1);
      if (b > 0) rect(ctr - (barW - gap) / 2, 840 - h, barW - gap, h, hi ? a : i);
      if (!monthly) T(future ? '—' : fix(b), ctr, 840 - h - 13, 26, hi ? a : future ? m : i, SANS, 'center', barW - 5);
      if (!monthly || j === 0 || j === bars.length - 1 || (j % 5 === 4 && j < bars.length - 3)) {
        const mark = daily ? pad(j * 3) + '–' + pad(j * 3 + 3) : monthly ? snap.days[j].date.slice(5).replace('-', '/') : weekDay(snap.days[j].date);
        // 月刊三十根柱子很窄，首尾日期居中会探出版心，改成贴着两边对齐
        const edge = monthly && j === 0 ? 'left' : monthly && j === bars.length - 1 ? 'right' : 'center';
        const at = edge === 'left' ? left : edge === 'right' ? right : ctr;
        T(mark + (ongoing ? '*' : ''), at, 877, monthly ? 20 : 23, hi ? a : m, SANS, edge, monthly ? 72 : barW - 3);
      }
    }
    rule(841, 1.8, i);
    T(snap.partial ? '* 截至 ' + snap.cutoff + (daily ? '    — 还没到这个时段' : '，这天还没过完') : '* 整期已收版', left, 917, 20, m, SANS);
    T('单位 · 小时', right, 917, 20, m, SANS, 'right');
    rule(941);

    // 24 小时节律：96 格，每格 15 分钟，上下对称
    T('24 小时节律', left, 995, 34, i, SERIF, 'left', 400, 0, 700);
    T((daily ? '' : '每天同一时段相加  ·  ') + '每格 15 分钟', right, 993, 22, m, SANS, 'right');
    const step = span / 96, high = Math.max(...snap.quarter, 1e-9), hot = biggest(hours);
    for (let j = 0; j < 96; j++) {
      const x = left + step * (j + .5), height = snap.quarter[j] / high * 81;
      if (daily && snap.partial && j / 4 >= cut) { rect(x - 1, 1061, 2, 2, r); continue; }
      if (height) rect(x - 2.35, 1062 - height / 2, 4.7, Math.max(height, 1), Math.floor(j / 4) === hot ? a : i);
    }
    for (let j = 0; j <= 24; j += 3) T(pad(j), left + span * j / 24, 1132, 21, m, SANS, j === 0 ? 'left' : j === 24 ? 'right' : 'center');
    rosette(65, 1171, 11.5, a);
    T(ed.note, 90, 1181, 27, i, SERIF, 'left', 755);

    // 放手比、Token、引擎
    const y0 = 1214, third = span / 3, tk = snap.tokens;
    rect(left, y0, span, 150, t); rule(y0, 2.1, i); rule(y0 + 150, 2.1, i);
    const cell = (j, label, value, unit, sub) => {
      const x = left + j * third + 22;
      if (j > 0) line(left + j * third, y0 + 18, left + j * third, y0 + 132, r, 1);
      T(label, x, y0 + 40, 22, m, SANS, 'left', third - 40, .8);
      const vw = T(value, x, y0 + 98, 52, i, SERIF, 'left', third - 120, -1, 700);
      if (unit) T(unit, x + vw + 8, y0 + 98, 22, i, SANS, 'left', third - vw - 52);
      T(sub, x, y0 + 132, 19, m, SANS, 'left', third - 40);
    };
    const asked = snap.tasks.created ? snap.questions : null;
    if (asked === 0) cell(0, '省心放手比', '0', '次问你', snap.tasks.created + ' 轮，没发问题卡');
    else cell(0, '省心放手比', snap.autonomy == null ? '—' : fix(snap.autonomy), '轮问一次', '问题卡 ' + (asked ?? 0) + ' 张 · 共 ' + snap.tasks.created + ' 轮');
    const [tv, tu] = amount(tk.total);
    cell(1, 'Token 吞吐', tk.total ? tv : '—', tk.total ? (tu + ' Token').trim() : '',
      (tk.cache_ratio == null ? '缓存命中 —' : '缓存命中 ' + pct(tk.cache_ratio)) + (tk.speed == null ? '' : ' · ' + Math.round(tk.speed) + ' Token/秒'));
    const ex = left + 2 * third + 22, bw = third - 44, engines = snap.engines;
    if (engines.some(e => e.share > 0)) {
      T('引擎分工', ex, y0 + 40, 22, m, SANS, 'left', bw, .8);
      let x = ex;
      engines.forEach((e, n) => { const len = bw * e.share; rect(x, y0 + 58, Math.max(len - 2, 0), 16, n === 0 ? a : n === 1 ? i : r); x += len; });
      engines.slice(0, 2).forEach((e, n) => T(e.name + '  ' + pct(e.share), ex, y0 + 104 + n * 28, 20, n === 0 ? a : i, SANS, 'left', bw));
    } else cell(2, '引擎分工', '—', '', '这期没有 Token 记录');

    // 四格总数
    const c0 = 1384;
    rect(left, c0, span, 119, t); rule(c0, 2.1, i); rule(c0 + 119, 2.1, i);
    let cells = [['累计工时', fix(snap.hours)], ['并发峰值', String(snap.peak)], ['做完 · 轮', String(snap.tasks.done)], ['凌晨 0–7 点', fix(snap.night_hours)]];
    if (ed.metric === 'done') cells[2] = ['新开 · 轮', String(snap.tasks.created)];
    const twin = {hours: 0, workdays: 0, peak: 1, night: 3}[ed.metric];
    if (twin !== undefined && ed.metric !== 'workdays') cells[twin] = daily ? ['最忙时段', pad(hot) + '–' + pad(hot + 1)] : ['活跃天数', String(snap.active_days)];
    if (ed.metric === 'workdays') cells[0] = ['跑通率', snap.tasks.success == null ? '—' : pct(snap.tasks.success)];
    cells.forEach(([key, v], j) => {
      const x = left + (j + .5) * span / 4;
      if (j > 0) line(x - span / 8, c0 + 17, x - span / 8, c0 + 103, r, 1);
      T(key, x, c0 + 39, 22, m, SANS, 'center', 187, .8);
      T(v, x, c0 + 98, 46, i, SERIF, 'center', 181, -1.3, 700);
    });

    // 印章
    const stamp = ed.badge ? ed.badge.name : '用量特刊';
    g.save(); g.translate(134, 1561); g.rotate(-.033);
    rect(-80, -26, 160, 52, a); T(stamp, 0, 10, 28, w, SERIF, 'center', 149, 3, 700);
    g.restore();
    T(ed.badge ? ed.badge.why : '这一期的数都在上面了。', 235, 1570, 26, i, SERIF, 'left', 604);
    rule(1611, 1, r);
    T('重叠工时相加 · 凌晨按 0–7 点 · 8 小时折 1 个工作日', left, 1650, 19, m, SANS, 'left', 487);
    T('Covey  /  ' + col.name + '  ·  ' + snap.tz, right, 1650, 19, m, SANS, 'right', 297);
    return {cells};
  }

  root.CoveyPoster = {W, H, SCALE, draw};
})(typeof window !== 'undefined' ? window : globalThis);
