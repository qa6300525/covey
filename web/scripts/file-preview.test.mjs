import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';

import {
  HTML_PREVIEW_CSP,
  HTML_SANDBOX_ATTR,
  buildSandboxedHtml,
  decodeGzipBase64Text,
  isHtmlExt,
  parseLocalHref,
  parseLocalTextPath,
} from '../client/src/cv/filePreview.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const CLIENT_CV = resolve(HERE, '../client/src/cv');

test('parseLocalHref and parseLocalTextPath support Mac /Users, Linux /home, /tmp and line hashes', () => {
  assert.deepEqual(
    parseLocalHref('/Users/alice/Documents/URM/reports/fig2_root_cause_v3.png'),
    { path: '/Users/alice/Documents/URM/reports/fig2_root_cause_v3.png' },
  );
  assert.deepEqual(
    parseLocalHref('/home/user/repos/covey/reports/demo.html#L10-L25'),
    { path: '/home/user/repos/covey/reports/demo.html', lineStart: 10, lineEnd: 25 },
  );
  assert.deepEqual(
    parseLocalTextPath('/home/user/covey-data/reports/t377.md:42'),
    { path: '/home/user/covey-data/reports/t377.md', lineStart: 42, lineEnd: 42 },
  );
  assert.deepEqual(
    parseLocalHref('file:///home/user/tmp/report.html'),
    { path: '/home/user/tmp/report.html' },
  );
  assert.equal(parseLocalHref('https://example.com/a.html'), null);
  assert.equal(parseLocalTextPath('/home/user/a.sh; rm -rf /'), null);
});

test('HTML sandbox enforces strict origin and credential isolation', () => {
  assert.equal(HTML_SANDBOX_ATTR, 'allow-scripts');
  assert.doesNotMatch(HTML_SANDBOX_ATTR, /allow-same-origin/iu);
  assert.doesNotMatch(HTML_SANDBOX_ATTR, /allow-top-navigation/iu);
  assert.doesNotMatch(HTML_SANDBOX_ATTR, /allow-popups/iu);
  assert.doesNotMatch(HTML_SANDBOX_ATTR, /allow-forms/iu);

  assert.match(HTML_PREVIEW_CSP, /default-src 'none'/u);
  assert.match(HTML_PREVIEW_CSP, /connect-src 'none'/u);
  assert.match(HTML_PREVIEW_CSP, /form-action 'none'/u);
  assert.match(HTML_PREVIEW_CSP, /object-src 'none'/u);
  assert.match(HTML_PREVIEW_CSP, /base-uri 'none'/u);

  const fullDoc = '<!doctype html><html lang="zh"><head><meta charset="utf-8"><title>R</title></head><body>Hi</body></html>';
  const wrappedFull = buildSandboxedHtml(fullDoc);
  assert.ok(wrappedFull.includes('<head><meta http-equiv="Content-Security-Policy"'));
  assert.ok(wrappedFull.includes('<title>R</title>'));

  const noHead = '<html><body><p>bare</p></body></html>';
  const wrappedNoHead = buildSandboxedHtml(noHead);
  assert.ok(wrappedNoHead.includes('<html><head><meta http-equiv="Content-Security-Policy"'));

  const fragment = '<div>hello</div>';
  const wrappedFrag = buildSandboxedHtml(fragment);
  assert.ok(wrappedFrag.startsWith('<meta http-equiv="Content-Security-Policy"'));

  assert.equal(isHtmlExt('.html'), true);
  assert.equal(isHtmlExt('.HTM'), true);
  assert.equal(isHtmlExt('.md'), false);
});

test('decodeGzipBase64Text accurately restores compressed UTF-8 HTML', async () => {
  const original = '<!doctype html><html><body><h1>中文单文件报告</h1><p>12345</p></body></html>';
  const b64 = gzipSync(Buffer.from(original, 'utf-8')).toString('base64');
  const decoded = await decodeGzipBase64Text(b64);
  assert.equal(decoded, original);
});

test('FilePreviewDrawer and Md wire sandboxed iframe, accept_gzip, and /home/ prefix', () => {
  const drawerSrc = readFileSync(resolve(CLIENT_CV, 'FilePreviewDrawer.tsx'), 'utf-8');
  assert.match(drawerSrc, /sandbox=\{HTML_SANDBOX_ATTR\}/u);
  assert.match(drawerSrc, /referrerPolicy="no-referrer"/u);
  assert.match(drawerSrc, /srcDoc=\{sandboxedHtml\}/u);
  assert.match(drawerSrc, /accept_gzip:\s*true/u);
  assert.doesNotMatch(drawerSrc, /allow-same-origin/u);

  const mdSrc = readFileSync(resolve(CLIENT_CV, 'Md.tsx'), 'utf-8');
  assert.match(mdSrc, /\/home\//u);
});
