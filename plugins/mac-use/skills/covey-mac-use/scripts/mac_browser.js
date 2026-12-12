// Mac Use 静默档的浏览器内核：在 Mac 上跑（osascript -l JavaScript），经 covey device run 从开发机调用。只用系统自带的东西：
// Chrome 系浏览器的 AppleScript 接口（开关标签页、读标题网址、执行页面 JS 取正文）、CoreGraphics 窗口列表、screencapture。
// 参数是一个 JSON：{action: probe|windows|browse, app, bundle, window_id, url, visible, wait_text, timeout, max_chars,
// shot_path, eval_js, keep_tab, host, hint}；结果打印一个 JSON。只关自己开的那个标签页（按标签 id），不动别的标签。
// 这里只跟浏览器打交道，不问 System Events：从 ssh 起的非图形会话里问它会一直卡到超时。在线和锁屏由开发机那一侧用只读的
// ioreg 看（mac_use.py），不在这里查。
ObjC.import('Foundation');
ObjC.import('AppKit');        // NSRunningApplication
ObjC.import('CoreGraphics');

const NO_TEXT = 200;   // 后台读到的正文少于这么多字，就临时切到前面再读一次（有的页面在后台不渲染）

function run(argv) {
  let a;
  try { a = JSON.parse(argv[0] || '{}'); } catch (e) { return fail('bad_args', e); }
  let app;
  try {
    const picked = pickBrowser(a);
    if (!picked) return fail('chrome_missing', '没找到支持的浏览器（Chrome、Edge、Brave）');
    app = picked.app;
    a.app = picked.name;
    a.bundle = picked.bundle;
    if (!app.running()) {
      return a.action === 'probe' ? JSON.stringify({ ok: true, running: false, browser: a.app })
                                  : fail('chrome_not_running', a.app + ' 没开');
    }
  } catch (e) { return fail('chrome_missing', e); }
  try {
    if (a.action === 'probe') return JSON.stringify(Object.assign(probe(app, a), { browser: a.app }));
    if (a.action === 'windows') {
      return JSON.stringify({ ok: true, browser: a.app, frontmost: app.frontmost(), windows: windows(app, a) });
    }
    if (a.action === 'browse') return JSON.stringify(Object.assign(browse(app, a), { browser: a.app }));
    return fail('bad_args', 'unknown action ' + a.action);
  } catch (e) { return fail(code(e), e); }
}

// 支持的浏览器（都是 Chromium 系，AppleScript 接口相同）。app 写 auto 时：先挑开着的，再挑装了的。
const BROWSERS = [['Google Chrome', 'com.google.Chrome'], ['Microsoft Edge', 'com.microsoft.edgemac'],
                  ['Brave Browser', 'com.brave.Browser']];

function pickBrowser(a) {
  const wanted = a.app && a.app !== 'auto' ? [[a.app, a.bundle || '']] : BROWSERS;
  const found = [];
  for (const [name, bundle] of wanted) {
    try {
      const app = Application(name);
      found.push({ app: app, name: name, bundle: bundle || app.id(), running: app.running() });
    } catch (e) { /* 没装 */ }
  }
  return found.find(b => b.running) || found[0] || null;
}

function fail(c, e) {
  return JSON.stringify({ ok: false, code: c, message: String((e && e.message) || e) });
}

function code(e) {
  const m = String((e && e.message) || e);
  if ((e && e.errorNumber === -1743) || /not authori[sz]ed|不允许|未获得授权|没有权限/i.test(m)) return 'not_authorized';
  if (/JavaScript/i.test(m) && /Apple ?Event|AppleScript|turned off|关闭|开启/i.test(m)) return 'js_disabled';
  if (/screencapture|could not create image/i.test(m)) return 'screen_recording';
  return 'error';
}

// 每个窗口：id、序号（1 是最前面的）、标题、普通还是无痕、最小化、标签数，以及有没有标签开在目标域名或带提示词。
// 不把用户别的标签的网址带回开发机。
function windows(app, a) {
  const host = String(a.host || '').toLowerCase();
  const hint = String(a.hint || '').toLowerCase();
  return app.windows().map((w, i) => {
    let urls = [], titles = [];
    try { urls = w.tabs.url(); titles = w.tabs.title(); } catch (e) {}
    const hay = urls.concat(titles).map(s => String(s || '').toLowerCase());
    return {
      id: w.id(), index: i + 1, title: w.name(), mode: w.mode(), minimized: w.minimized(), visible: w.visible(),
      tabs: urls.length, has_host: !!host && urls.some(u => hostOf(u) === host || hostOf(u).endsWith('.' + host)),
      has_hint: !!hint && hay.some(s => s.indexOf(hint) >= 0),
    };
  });
}

function hostOf(url) {
  const m = /^[a-z]+:\/\/([^\/:?#]+)/i.exec(String(url || ''));
  return m ? m[1].toLowerCase() : '';
}

function winById(app, id) {
  const found = app.windows.whose({ id: Number(id) })();   // 调用一下才取成数组
  if (found.length === 0) throw new Error('window_gone: Chrome 窗口 ' + id + ' 不在了');
  return found[0];
}

function tabIndex(w, tabId) {
  const ids = w.tabs.id();
  const at = ids.indexOf(tabId);
  return at < 0 ? 0 : at + 1;
}

function tabById(w, tabId) {
  const found = w.tabs.whose({ id: tabId })();
  return found.length ? found[0] : null;
}

function js(app, tab, source) {
  return app.execute(tab, { javascript: source });
}

function waitLoaded(getTab, timeout) {
  const end = Date.now() + timeout * 1000;
  delay(0.5);
  while (Date.now() < end) {
    let loading = true;
    try { loading = getTab().loading(); } catch (e) { loading = true; }
    if (!loading) break;
    delay(0.3);
  }
  delay(1.5);   // 单页应用加载完还要渲染一会儿
}

function waitText(app, getTab, text, timeout) {
  const end = Date.now() + timeout * 1000;
  const probe = '(document.body ? document.body.innerText : "").indexOf(' + JSON.stringify(text) + ') >= 0';
  while (Date.now() < end) {
    if (js(app, getTab(), probe) === true) return true;
    delay(0.5);
  }
  return false;
}

function readPage(app, tab, maxChars) {
  const page = { title: tab.title(), url: tab.url(), text: '', js: true };
  try {
    const got = js(app, tab, 'JSON.stringify({title: document.title, url: location.href, ' +
      'text: (document.body ? document.body.innerText : "").slice(0, ' + Number(maxChars || 30000) + ')})');
    const parsed = JSON.parse(got);
    page.title = parsed.title || page.title;
    page.url = parsed.url || page.url;
    page.text = parsed.text || '';
  } catch (e) {
    if (code(e) !== 'js_disabled') throw e;
    page.js = false;   // 没开“允许 Apple 事件中的 JavaScript”：只有标题和网址
  }
  return page;
}

function chromePid(a) {
  const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier($(a.bundle || 'com.google.Chrome'));
  return apps.count > 0 ? apps.objectAtIndex(0).processIdentifier : null;
}

// Chrome 的窗口 id 不是系统的窗口号：按进程和位置大小在 CoreGraphics 的窗口表里找。
function cgWindow(w, a) {
  const b = w.bounds();
  const pid = chromePid(a);
  const list = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0, 0))) || [];
  const near = (x, y) => Math.abs(Number(x) - Number(y)) <= 2;
  for (const c of list) {
    const cb = c.kCGWindowBounds || {};
    if ((pid === null || c.kCGWindowOwnerPID === pid) && c.kCGWindowLayer === 0 &&
        near(cb.X, b.x) && near(cb.Y, b.y) && near(cb.Width, b.width) && near(cb.Height, b.height)) {
      return c.kCGWindowNumber;
    }
  }
  return null;
}

function shell(command) {
  const me = Application.currentApplication();
  me.includeStandardAdditions = true;
  return me.doShellScript(command);
}

function quote(s) {
  return "'" + String(s).replace(/'/g, "'\\''") + "'";
}

function shoot(w, a, path) {
  const number = cgWindow(w, a);
  if (number === null) throw new Error('screencapture: 找不到这个 Chrome 窗口的系统窗口号');
  shell('/bin/mkdir -p ' + quote(path.replace(/\/[^\/]*$/, '')) + ' && /usr/sbin/screencapture -x -o -l ' + number +
        ' ' + quote(path));
  const size = Number(shell('/usr/bin/stat -f %z ' + quote(path)));
  if (!(size > 0)) throw new Error('screencapture: 截出来是空的（多半没给屏幕录制权限）');
  return { path: path, bytes: size };
}

function probe(app, a) {
  const res = { ok: true, running: true, frontmost: app.frontmost(), windows: windows(app, a) };
  const usable = res.windows.filter(w => w.mode === 'normal' && !w.minimized && w.visible);
  if (!usable.length) return res;
  const w = winById(app, usable[usable.length - 1].id);
  try { res.js = js(app, w.activeTab(), '"ok"') === 'ok'; } catch (e) { res.js = false; res.js_error = code(e); }
  if (a.shot_path) {
    try {
      res.shot = shoot(w, a, a.shot_path);
      shell('/bin/rm -f ' + quote(a.shot_path));
    } catch (e) { res.shot = false; res.shot_error = String(e.message || e); }
  }
  return res;
}

// 我们开的那个标签：先按 id 找；Chromium 换页时可能给标签换了新 id，找不到就看“开之前没有的标签”——
// 只有一个就是它，有几个时只认网址落在目标站点上的那个。都认不出就返回 null（宁可不动，也不碰用户的标签）。
function ours(w, st) {
  const ids = w.tabs.id();
  if (ids.indexOf(st.id) >= 0) return st.id;
  const fresh = ids.filter(id => !st.known[id]);
  let pick = fresh.length === 1 ? fresh[0] : null;
  if (fresh.length > 1 && st.host) {
    const urls = w.tabs.url();
    const hits = fresh.filter(id => hostOf(urls[ids.indexOf(id)]).endsWith(st.host));
    pick = hits.length === 1 ? hits[0] : null;
  }
  if (pick !== null) st.id = pick;
  return pick;
}

function browse(app, a) {
  const w = winById(app, a.window_id);
  const beforeId = w.activeTab().id();
  const st = { id: null, known: {}, host: hostOf(a.url) };
  w.tabs.id().forEach(id => { st.known[id] = true; });
  w.tabs.push(app.Tab({ url: a.url }));
  for (let i = 0; i < 50 && st.id === null; i++) {
    if (ours(w, st) === null) delay(0.1);
  }
  if (st.id === null) return { ok: false, code: 'tab_not_found', message: '新标签页没出来', closed: true, notes: [] };
  const res = { ok: true, window_id: a.window_id, notes: [], closed: false };
  const tab = () => {   // 每次用之前重新认一次
    const id = ours(w, st);
    if (id === null) throw new Error('lost_tab: 认不出临时标签页了');
    return tabById(w, id);
  };
  const giveBack = () => {   // 活动标签还是我们的才换回用户原来那个；用户自己切走了就不动
    const id = ours(w, st);
    if (id !== null && w.activeTab().id() === id) {
      const at = tabIndex(w, beforeId);
      if (at) w.activeTabIndex = at;
    }
  };
  const show = () => { const at = tabIndex(w, ours(w, st)); if (at) w.activeTabIndex = at; };
  let step = 'giveBack';
  try {
    if (!a.visible) giveBack();   // 默认在后台读：用户那个窗口的活动标签马上换回去
    step = 'load';
    waitLoaded(() => tab(), a.timeout || 30);
    if (a.wait_text && !waitText(app, () => tab(), a.wait_text, a.timeout || 30)) {
      res.notes.push('没等到“' + a.wait_text + '”，按当前内容读');
    }
    step = 'read';
    let page = readPage(app, tab(), a.max_chars);
    if (!a.visible && page.js && page.text.length < NO_TEXT && !/conditionalaccess/i.test(page.url)) {
      show();
      delay(2.5);
      page = readPage(app, tab(), a.max_chars);
      giveBack();
      res.notes.push('页面在后台没渲染出正文，临时切到前面读了一下');
    }
    res.page = page;
    step = 'eval';
    if (a.eval_js) res.eval = js(app, tab(), a.eval_js);   // 在临时标签页里点、填、取东西
    if (a.shot_path) {
      step = 'show';
      show();
      delay(1.0);
      step = 'shoot';
      res.shot = shoot(w, a, a.shot_path);
      step = 'giveBack';
      giveBack();
    }
  } catch (e) {
    res.ok = false;
    res.code = code(e);
    res.message = step + ': ' + String(e.message || e);
  } finally {
    try {
      if (a.keep_tab) {
        res.kept = ours(w, st);
      } else {
        const id = ours(w, st);
        if (id === null) throw new Error('认不出临时标签页，没敢关');
        const wasActive = w.activeTab().id() === id;
        app.close(tabById(w, id));
        if (wasActive) { const at = tabIndex(w, beforeId); if (at) w.activeTabIndex = at; }
        delay(0.3);
        if (ours(w, st) !== null) throw new Error('关了但还在');   // 又冒出来（换了 id）就算没关上
        res.closed = true;
      }
    } catch (e) {
      res.notes.push('临时标签页没关上：' + String(e.message || e));
    }
  }
  return res;
}
