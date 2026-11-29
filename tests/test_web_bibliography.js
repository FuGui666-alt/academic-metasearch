/* Execute the actual frontend handlers in a small DOM test double.
 * This is a JS regression suite, not a replacement for visual browser testing. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { test } = require('node:test');
const source = fs.readFileSync('web/app.js', 'utf8');
class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.children = []; this.listeners = {}; this.dataset = {};
    this.disabled = false; this.value = ''; this.checked = false; this.files = [];
    this.className = ''; this._text = ''; this._html = '';
    this.classList = {
      add: (...names) => { this.className = [...new Set([...this.className.split(' '), ...names])].join(' '); },
      remove: (...names) => { this.className = this.className.split(' ').filter(n => !names.includes(n)).join(' '); },
    };
  }
  set textContent(text) { this._text = String(text ?? ''); this.children = []; this._html = ''; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set innerHTML(html) { this._html = html; this._text = ''; this.children = []; }
  get innerHTML() { return this._html || this._text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'); }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  appendChild(child) { if (child.tagName === 'fragment') this.children.push(...child.children); else this.children.push(child); return child; }
  replaceChildren(...children) { this._text = ''; this._html = ''; this.children = children; }
  remove() { this.removed = true; }
  click() { this.clicked = true; }
  async fire(type) { return this.listeners[type]?.({ preventDefault() {} }); }
}
function setup() {
  const ids = Object.fromEntries([
    'searchForm', 'q', 'submitBtn', 'toolbar', 'status', 'results', 'empty', 'hero',
    'sourcesBar', 'typeFilter', 'oaFilter', 'sortBy', 'bibliographyFile', 'bibliographyText',
    'bibliographyStatus', 'bibliographyWarnings', 'bibliographyImport', 'bibliographyExport',
    'bibliographyFormat', 'bibliographyExportFormat',
  ].map(id => [id, new Element()]));
  ids.sortBy.value = 'score'; ids.bibliographyFormat.value = 'auto';
  ids.bibliographyExportFormat.value = 'bibtex'; ids.bibliographyExport.disabled = true;
  const created = [], calls = [], blobs = [];
  let response, error, readStream;
  const document = {
    getElementById: id => ids[id], body: new Element('body'),
    createElement: tag => { const node = new Element(tag); created.push(node); return node; },
    createDocumentFragment: () => new Element('fragment'),
    querySelectorAll: () => ids.sourcesBar.children.filter(c => c.className.split(' ').includes('on')),
  };
  const url = class extends URL {};
  url.createObjectURL = blob => { blobs.push(blob); return 'blob:test-download'; };
  url.revokeObjectURL = () => {};
  const context = {
    document, location: { search: '' }, TextEncoder, TextDecoder, URLSearchParams, URL: url,
    AbortController, Blob, performance, console, setTimeout: cb => cb(),
    fetch: async (path, options) => {
      calls.push({ path, options });
      if (path === '/api/sources') return { json: async () => ({ sources: [{ name: 'hal', label: 'HAL' }] }) };
      if (path.startsWith('/api/search/stream')) return { ok: true, body: { getReader: () => ({ read: readStream }) } };
      if (error) throw error;
      return { ok: response.ok !== false, status: response.status || 200, json: async () => response };
    },
  };
  vm.runInNewContext(source, context);
  return { ids, calls, created, blobs, respond: value => { response = value; error = null; }, fail: value => { error = value; }, stream: fn => { readStream = fn; } };
}
const result = {
  format: 'ris', input_count: 2, total: 1, duplicates: 1, warnings: ['<img src=x onerror=alert(1)>'],
  results: [{ title: '<script>alert(1)</script>', authors: ['张三'], year: 2024,
    type: 'paper', oa_status: 'unknown', sources: ['local'], landing_url: 'javascript:alert(1)' }],
};
test('import handler renders text safely, resets filters, enables export', async () => {
  const s = setup(); await Promise.resolve();
  s.respond(result); s.ids.oaFilter.checked = true; s.ids.typeFilter.value = 'dataset';
  s.ids.bibliographyText.value = 'TY  - JOUR\nTI  - 标题\nER  -\n';
  await s.ids.bibliographyImport.fire('click');
  assert.match(s.ids.bibliographyStatus.textContent, /合并 1 条/);
  assert.equal(s.ids.typeFilter.value, ''); assert.equal(s.ids.oaFilter.checked, false);
  assert.equal(s.ids.bibliographyExport.disabled, false);
  assert.equal(s.ids.results.children.length, 1);
  assert.equal(s.ids.results.children[0].children[0].textContent, result.results[0].title);
  assert.equal(s.ids.bibliographyWarnings.children[0].textContent, result.warnings[0]);
  assert.equal(s.created.some(n => ['img', 'script'].includes(n.tagName)), false);
  assert.equal(s.created.some(n => n.href?.startsWith('javascript:')), false);
  assert.deepEqual(s.calls.filter(c => c.options).map(c => c.path), ['/api/bibliography/import']);
  s.ids.typeFilter.value = 'dataset'; await s.ids.typeFilter.fire('change');
  assert.equal(s.ids.bibliographyExport.disabled, true);
  s.ids.typeFilter.value = ''; await s.ids.typeFilter.fire('change');
  assert.equal(s.ids.bibliographyExport.disabled, false);
  s.respond({ format: 'bibtex', content: '@article{a,title={标题}}', warnings: [] });
  await s.ids.bibliographyExport.fire('click');
  const download = s.created.find(n => n.download);
  assert.equal(download.download, 'academic-metasearch.bib'); assert.equal(download.clicked, true);
  assert.equal(await s.blobs[0].text(), '@article{a,title={标题}}');
  assert.equal(JSON.parse(s.calls.at(-1).options.body).records.length, 1);
});
test('failed import keeps existing results and restores controls', async () => {
  const s = setup(); s.respond(result); s.ids.bibliographyText.value = 'valid';
  await s.ids.bibliographyImport.fire('click');
  s.respond({ ok: false, status: 422, detail: '格式错误' });
  await s.ids.bibliographyImport.fire('click');
  assert.match(s.ids.bibliographyStatus.textContent, /导入失败：格式错误/);
  assert.equal(s.ids.results.children.length, 1);
  assert.equal(s.ids.submitBtn.disabled, false); assert.equal(s.ids.bibliographyImport.disabled, false);
});
test('large file is rejected before reading, GB18030 is explicitly decoded', async () => {
  const s = setup(); let reads = 0;
  s.ids.bibliographyFile.files = [{ size: 1024 * 1024 + 1, arrayBuffer: async () => { reads++; } }];
  await s.ids.bibliographyFile.fire('change'); assert.equal(reads, 0);
  assert.match(s.ids.bibliographyStatus.textContent, /超过 1 MiB/);
  s.ids.bibliographyFile.files = [{ name: 'cnki.txt', size: 2, arrayBuffer: async () => Uint8Array.from([0xd6, 0xd0]).buffer }];
  await s.ids.bibliographyFile.fire('change');
  assert.equal(s.ids.bibliographyText.value, '中'); assert.match(s.ids.bibliographyStatus.textContent, /GB18030/);
});
test('SSE search locks import/export and later releases controls', async () => {
  const s = setup(); await new Promise(resolve => setImmediate(resolve));
  let finish; s.stream(() => new Promise(resolve => { finish = resolve; }));
  s.ids.q.value = 'soil moisture'; await s.ids.searchForm.fire('submit');
  assert.equal(s.ids.bibliographyImport.disabled, true); assert.equal(s.ids.bibliographyFile.disabled, true);
  const count = s.calls.length; await s.ids.bibliographyImport.fire('click');
  assert.equal(s.calls.length, count);
  finish({ done: true }); await new Promise(resolve => setImmediate(resolve));
  assert.equal(s.ids.bibliographyImport.disabled, false); assert.equal(s.ids.submitBtn.disabled, false);
});

test('done unlocks controls before the OA stream ends and skipped is not a failure', async () => {
  const s = setup(); await new Promise(resolve => setImmediate(resolve));
  const done = {
    query: '图书馆', total: 0, enriched: 0, elapsed_ms: 12, cached: false, results: [],
    sources: [{ name: 'europepmc', label: 'Europe PMC', ok: false,
      error: '中文查询已跳过（相关度低）', skipped: true }],
  };
  let release;
  s.stream(() => {
    if (!done.sent) {
      done.sent = true;
      return Promise.resolve({
        value: new TextEncoder().encode('event: done\ndata: ' + JSON.stringify(done) + '\n\n'),
        done: false,
      });
    }
    return new Promise(resolve => { release = () => resolve({ done: true }); });
  });
  s.ids.q.value = '图书馆';
  await s.ids.searchForm.fire('submit');
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  // 结果已可见，OA 增强还挂起时按钮应已解锁。
  assert.equal(s.ids.submitBtn.disabled, false);
  assert.equal(s.ids.bibliographyImport.disabled, false);
  assert.match(s.ids.status.innerHTML, /已跳过/);
  assert.doesNotMatch(s.ids.status.innerHTML, /失败/);
  release(); await new Promise(resolve => setImmediate(resolve));
});

test('all sources off sends an empty sources list, never the __none__ sentinel', async () => {
  const s = setup(); await new Promise(resolve => setImmediate(resolve));
  assert.equal(s.ids.sourcesBar.children.length, 1);
  await s.ids.sourcesBar.children[0].fire('click');   // 关掉唯一数据源
  s.ids.q.value = 'library';
  await s.ids.searchForm.fire('submit');
  const path = s.calls.find(c => c.path.startsWith('/api/search/stream')).path;
  assert.match(path, /(?:^|&)sources=(?:&|$)/);
  assert.doesNotMatch(path, /__none__/);
});
