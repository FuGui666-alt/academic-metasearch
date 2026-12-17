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
      toggle: (name, force) => {
        const has = this.className.split(' ').includes(name);
        const want = force === undefined ? !has : !!force;
        if (want) this.classList.add(name); else this.classList.remove(name);
      },
    };
  }
  set textContent(text) { this._text = String(text ?? ''); this.children = []; this._html = ''; }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  set innerHTML(html) { this._html = html; this._text = ''; this.children = []; }
  get innerHTML() { return this._html || this._text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;'); }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  setAttribute(k, v) { this[k] = v; }
  querySelector(sel) {
    const cls = sel.replace(/^\./, '');
    const walk = (node) => {
      for (const c of node.children) {
        if (c.className.split(' ').includes(cls)) return c;
        const deep = walk(c);
        if (deep) return deep;
      }
      return null;
    };
    return walk(this);
  }
  appendChild(child) { if (child.tagName === 'fragment') this.children.push(...child.children); else this.children.push(child); return child; }
  replaceChildren(...children) { this._text = ''; this._html = ''; this.children = children; }
  insertAdjacentHTML(_position, html) { this._html = this.innerHTML + html; }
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
    'schoolPanel', 'schoolToggleBtn', 'schoolStatus', 'schoolTags', 'schoolSearch', 'schoolGrid', 'schoolOpen',
    'campusPanel', 'campusQuery', 'campusSearchBtn', 'campusStatus', 'campusResults', 'campusLinks',
    'historyPanel', 'historyList', 'historyStatus', 'historyClearBtn', 'compareWrap', 'compareOnly',
    'aiScoreBtn', 'dedupSelect', 'limitSelect',
  ].map(id => [id, new Element()]));
  ids.sortBy.value = 'score'; ids.bibliographyFormat.value = 'auto';
  ids.dedupSelect.value = 'strict'; ids.limitSelect.value = '20';
  ids.bibliographyExportFormat.value = 'bibtex'; ids.bibliographyExport.disabled = true;
  const created = [], calls = [], blobs = [];
  let response, error, readStream;
  const document = {
    getElementById: id => ids[id], body: new Element('body'),
    addEventListener() {},
    createElement: tag => { const node = new Element(tag); created.push(node); return node; },
    createTextNode: text => { const n = new Element('#text'); n.textContent = text; return n; },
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
      if (path === '/api/ai/config') return { ok: true, json: async () => ({ enabled: true, model: 'test-model' }) };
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
const settle = () => new Promise(resolve => setImmediate(resolve));
const searchRecord = { title: 'Search result', authors: ['Researcher'], year: 2024,
  type: 'paper', oa_status: 'unknown', sources: ['hal'] };
function controlledStream(s) {
  let pending;
  // Deliberately allow delivery after abort: an already-buffered event must also
  // be rejected by the search identity guard, not just by fetch cancellation.
  s.stream(() => new Promise(resolve => { pending = resolve; }));
  return {
    async send(event, data) {
      assert.ok(pending, 'the search must be waiting for its next event');
      const resolve = pending; pending = null;
      resolve({ done: false, value: new TextEncoder().encode(
        'event: ' + event + '\ndata: ' + JSON.stringify(data) + '\n\n') });
      await settle();
    },
    async end() {
      if (pending) { const resolve = pending; pending = null; resolve({ done: true }); }
      await settle();
    },
  };
}
async function completedSearch(s, stream) {
  s.ids.q.value = 'library';
  await s.ids.searchForm.fire('submit'); await settle();
  await stream.send('done', { query: 'library', total: 1, elapsed_ms: 12,
    results: [searchRecord], sources: [] });
  assert.equal(s.ids.bibliographyImport.disabled, false);
}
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

test('dedup toggle: work sends dedup=work, strict omits it', async () => {
  const a = setup(); await new Promise(resolve => setImmediate(resolve));
  a.ids.q.value = 'catalysis';
  await a.ids.searchForm.fire('submit');
  const strictPath = a.calls.find(c => c.path.startsWith('/api/search/stream')).path;
  assert.doesNotMatch(strictPath, /dedup=/);
  const b = setup(); await new Promise(resolve => setImmediate(resolve));
  b.ids.dedupSelect.value = 'work';
  b.ids.q.value = 'catalysis';
  await b.ids.searchForm.fire('submit');
  const workPath = b.calls.find(c => c.path.startsWith('/api/search/stream')).path;
  assert.match(workPath, /(?:^|[?&])dedup=work(?:&|$)/);
});

test('done with run_id shows an evidence-pack zip link and saves run_id to history', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    s.respond({ ok: true });
    s.ids.q.value = 'catalysis';
    await s.ids.searchForm.fire('submit'); await settle();
    await stream.send('done', { query: 'catalysis', total: 1, elapsed_ms: 12,
      run_id: '20261217-120000-abc123', results: [searchRecord], sources: [] });
    const link = s.created.find(n => (n.className || '').split(' ').includes('run-zip'));
    assert.ok(link, 'status must offer an evidence-pack download');
    assert.equal(link.href, '/api/runs/20261217-120000-abc123/zip');
    const save = s.calls.find(c => c.path === '/api/history' && c.options?.method === 'POST');
    assert.equal(JSON.parse(save.options.body).run_id, '20261217-120000-abc123');
  } finally { await stream.end(); }
});

test('card shows volume/issue/pages and refresh-bib updates via Crossref', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    s.respond({ ok: true });
    s.ids.q.value = 'demo';
    await s.ids.searchForm.fire('submit'); await settle();
    await stream.send('done', { query: 'demo', total: 1, elapsed_ms: 5,
      results: [{ ...searchRecord, doi: '10.1234/demo.2027',
        extra: { bibliography: { volume: '12', issue: '3', pages: '101-110' } } }], sources: [] });
    assert.ok(s.created.some(n => (n.className || '').split(' ').includes('bib') && /卷 12/.test(n.textContent)));
    const rb = s.created.find(n => (n.className || '').split(' ').includes('refresh-bib'));
    assert.ok(rb, 'card with DOI must offer a refresh button');
    s.respond({ ok: true, year: 2027, venue: 'Journal of Demo',
      extra: { bibliography: { volume: '13', issue: '4', pages: '200-210' } } });
    await rb.fire('click'); await settle();
    const call = s.calls.find(c => c.path.startsWith('/api/crossref/refresh'));
    assert.ok(call, 'refresh must call the Crossref endpoint');
    assert.match(call.path, /doi=10\.1234/);
    assert.ok(s.created.some(n => (n.className || '').split(' ').includes('bib') && /卷 13/.test(n.textContent)));
  } finally { await stream.end(); }
});

test('rrf sort sends rank=rrf and orders client-side by fusion score', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    s.respond({ ok: true });
    s.ids.sortBy.value = 'rrf';
    s.ids.q.value = 'demo';
    await s.ids.searchForm.fire('submit'); await settle();
    const path = s.calls.find(c => c.path.startsWith('/api/search/stream')).path;
    assert.match(path, /(?:^|[?&])rank=rrf(?:&|$)/);
    await stream.send('done', { query: 'demo', total: 2, elapsed_ms: 5, results: [
      { ...searchRecord, title: 'Low fusion', extra: { _rrf_score: 0.01 } },
      { ...searchRecord, title: 'High fusion', extra: { _rrf_score: 0.03 } },
    ], sources: [] });
    await s.ids.sortBy.fire('change'); await settle();
    assert.equal(s.ids.results.children[0].children[0].textContent, 'High fusion');
  } finally { await stream.end(); }
});

test('import after done keeps local records when a late OA snapshot arrives', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    await completedSearch(s, stream);
    s.respond(result); s.ids.bibliographyText.value = 'valid local bibliography';
    await s.ids.bibliographyImport.fire('click');
    const status = s.ids.status.textContent;
    await stream.send('oa', { open_count: 1, results: [{ ...searchRecord, oa_status: 'open' }] });
    assert.equal(s.ids.results.children[0].children[0].textContent, result.results[0].title);
    assert.equal(s.ids.status.textContent, status);
    assert.equal(s.ids.status.innerHTML.includes('免费全文'), false);
    assert.equal(s.calls.find(c => c.path.startsWith('/api/search/stream')).options.signal.aborted, true);
    assert.equal(s.ids.submitBtn.disabled, false);
  } finally { await stream.end(); }
});

test('import invalidates the old stream before awaiting the import response', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  let release;
  try {
    await completedSearch(s, stream);
    s.respond(new Promise(resolve => { release = resolve; }));
    s.ids.bibliographyText.value = 'valid local bibliography';
    const importing = s.ids.bibliographyImport.fire('click');
    await settle();
    assert.equal(s.ids.submitBtn.disabled, true);
    await stream.send('oa', { open_count: 0, results: [{ ...searchRecord, title: 'Stale OA' }] });
    await stream.send('error', { message: 'late old search error' });
    await stream.end();
    const title = s.ids.results.children[0].children[0].textContent;
    const status = s.ids.status.innerHTML;
    const disabled = s.ids.submitBtn.disabled;
    release(result); await importing;
    assert.equal(title, searchRecord.title);
    assert.doesNotMatch(status, /late old search error/);
    assert.equal(disabled, true, 'old stream cleanup must not unlock an active import');
    assert.equal(s.ids.results.children[0].children[0].textContent, result.results[0].title);
    assert.equal(s.ids.submitBtn.disabled, false);
  } finally { if (release) release(result); await stream.end(); }
});

test('failed import preserves the visible search snapshot and ignores late OA', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    await completedSearch(s, stream);
    s.respond({ ok: false, status: 422, detail: '格式错误' });
    s.ids.bibliographyText.value = 'invalid bibliography';
    await s.ids.bibliographyImport.fire('click');
    const status = s.ids.status.innerHTML;
    await stream.send('oa', { open_count: 0, results: [{ ...searchRecord, title: 'Stale OA' }] });
    assert.equal(s.ids.results.children[0].children[0].textContent, searchRecord.title);
    assert.equal(s.ids.status.innerHTML, status);
    assert.match(s.ids.bibliographyStatus.textContent, /导入失败：格式错误/);
    assert.equal(s.ids.bibliographyImport.disabled, false);
  } finally { await stream.end(); }
});

test('old stream completion cannot unlock a new search started after import', async () => {
  const s = setup(); await settle(); const oldStream = controlledStream(s);
  let newStream;
  try {
    await completedSearch(s, oldStream);
    s.respond(result); s.ids.bibliographyText.value = 'valid local bibliography';
    await s.ids.bibliographyImport.fire('click');
    newStream = controlledStream(s);
    s.ids.q.value = 'new query'; await s.ids.searchForm.fire('submit'); await settle();
    await oldStream.send('error', { message: 'late old search error' });
    await oldStream.end();
    assert.equal(s.ids.submitBtn.disabled, true);
    assert.equal(s.ids.bibliographyImport.disabled, true);
    assert.doesNotMatch(s.ids.status.innerHTML, /late old search error/);
    await newStream.send('done', { total: 1, elapsed_ms: 12, sources: [],
      results: [{ ...searchRecord, title: 'New search result' }] });
    assert.equal(s.ids.results.children[0].children[0].textContent, 'New search result');
  } finally { await oldStream.end(); if (newStream) await newStream.end(); }
});

test('OA still updates a completed search when no bibliography import intervenes', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    await completedSearch(s, stream);
    await stream.send('oa', { open_count: 1, results: [{ ...searchRecord, title: 'Enriched search result', oa_status: 'open' }] });
    assert.equal(s.ids.results.children[0].children[0].textContent, 'Enriched search result');
    assert.match(s.ids.status.innerHTML, /免费全文/);
    assert.equal(s.calls.find(c => c.path.startsWith('/api/search/stream')).options.signal.aborted, false);
  } finally { await stream.end(); }
});

test('AbortError from the old reader cannot clear an import in progress', async () => {
  const s = setup(); await settle();
  let sent = false, release;
  s.stream(() => {
    if (!sent) {
      sent = true;
      return Promise.resolve({ done: false, value: new TextEncoder().encode(
        'event: done\ndata: ' + JSON.stringify({ total: 1, elapsed_ms: 12,
          results: [searchRecord], sources: [] }) + '\n\n') });
    }
    const signal = s.calls.find(c => c.path.startsWith('/api/search/stream')).options.signal;
    return new Promise((_resolve, reject) => signal.addEventListener('abort', () => {
      const error = new Error('search aborted'); error.name = 'AbortError'; reject(error);
    }, { once: true }));
  });
  s.ids.q.value = 'library'; await s.ids.searchForm.fire('submit'); await settle();
  s.respond(new Promise(resolve => { release = resolve; }));
  s.ids.bibliographyText.value = 'valid bibliography';
  const importing = s.ids.bibliographyImport.fire('click');
  await settle();
  const disabled = s.ids.submitBtn.disabled; const status = s.ids.status.innerHTML;
  release(result); await importing;
  assert.equal(disabled, true);
  assert.doesNotMatch(status, /检索失败|search aborted/);
  assert.equal(s.ids.results.children[0].children[0].textContent, result.results[0].title);
  assert.equal(s.ids.submitBtn.disabled, false);
});

test('oversized input rejected locally leaves the current OA stream active', async () => {
  const s = setup(); await settle(); const stream = controlledStream(s);
  try {
    await completedSearch(s, stream);
    s.ids.bibliographyText.value = 'x'.repeat(1024 * 1024 + 1);
    await s.ids.bibliographyImport.fire('click');
    assert.match(s.ids.bibliographyStatus.textContent, /超过 1 MiB/);
    assert.equal(s.calls.some(c => c.path === '/api/bibliography/import'), false);
    assert.equal(s.calls.find(c => c.path.startsWith('/api/search/stream')).options.signal.aborted, false);
    await stream.send('oa', { open_count: 0, results: [{ ...searchRecord, title: 'Still active' }] });
    assert.equal(s.ids.results.children[0].children[0].textContent, 'Still active');
  } finally { await stream.end(); }
});

test('snowball merges citation works into results, dedups by DOI, supports next hop', async () => {
  const s = setup(); await Promise.resolve();
  const stream = controlledStream(s);
  s.ids.q.value = 'seed';
  await s.ids.searchForm.fire('submit'); await settle();
  await stream.send('done', { query: 'seed', total: 1, elapsed_ms: 5,
    results: [{ ...searchRecord, all_ids: { openalex: 'Wseed' }, doi: '10.1/seed' }], sources: [] });
  const citeBtn = s.created.find(n => n.className.includes('cite-btn'));
  assert.ok(citeBtn, 'seed card must expose a citation button');
  s.respond({ citing: [
    { id: 'W1', title: 'Citing A', doi: 'https://doi.org/10.1/seed', year: 2025, authors: ['A'], cited_by: 3, is_oa: true, oa_url: 'https://oa.example/a' },
    { id: 'W2', title: 'Citing B', doi: null, year: 2024, authors: [], cited_by: 1, is_oa: false },
  ], referenced: [], errors: {} });
  await citeBtn.fire('click'); await settle();
  const snowBtn = s.created.find(n => n.className.includes('snowball-btn'));
  assert.ok(snowBtn, 'citation panel must offer a snowball button');
  const before = s.ids.results.children.length;
  await snowBtn.fire('click'); await settle();
  assert.equal(s.ids.results.children.length, before + 1); // W1 shares seed DOI -> skipped
  await snowBtn.fire('click'); await settle();
  assert.equal(s.ids.results.children.length, before + 1); // second click: all duplicates
  assert.ok(s.created.filter(n => n.className.includes('cite-btn')).length >= 2,
    'snowball card must carry its own citation button for the next hop');
});

test('history rerun marks new papers, saves entry, and filters to new only', async () => {
  const s = setup(); await Promise.resolve();
  const entry = { id: 'h1', ts: 1700000000, query: 'mold detection',
    params: { limit: '20', sort: 'score', type: '', oa: false },
    dois: ['10.1/old'], openalex: ['Wold'], count: 1 };
  s.respond({ entries: [entry] });
  s.ids.historyPanel.open = true;
  await s.ids.historyPanel.fire('toggle'); await settle();
  const rerun = s.created.find(n => n.className.includes('history-rerun'));
  assert.ok(rerun, 'history list must offer a rerun button');
  const stream = controlledStream(s);
  await rerun.fire('click'); await settle();
  await stream.send('done', { query: 'mold detection', total: 2, elapsed_ms: 9, results: [
    { ...searchRecord, title: 'Old paper', doi: 'https://doi.org/10.1/old', all_ids: { openalex: 'Wold' } },
    { ...searchRecord, title: 'New paper', doi: '10.1/new', all_ids: { openalex: 'Wnew' } },
  ], sources: [] });
  assert.match(s.ids.status.innerHTML, /1 篇新增/);
  assert.equal(s.ids.compareWrap.hidden, false);
  assert.ok(s.created.some(n => n.className.split(' ').includes('new') && n.textContent === '新增'));
  const save = s.calls.find(c => c.path === '/api/history' && c.options?.method === 'POST');
  assert.ok(save, 'done must persist a history entry');
  assert.deepEqual(JSON.parse(save.options.body).dois.sort(), ['10.1/new', '10.1/old']);
  s.ids.compareOnly.checked = true;
  await s.ids.compareOnly.fire('change'); await settle();
  assert.equal(s.ids.results.children.length, 1);
});

test('AI scoring adds badges with reason tooltips', async () => {
  const s = setup(); await settle();
  const stream = controlledStream(s);
  s.ids.q.value = 'mold';
  await s.ids.searchForm.fire('submit'); await settle();
  await stream.send('done', { query: 'mold', total: 1, elapsed_ms: 3,
    results: [{ ...searchRecord, abstract: 'x' }], sources: [] });
  assert.equal(s.ids.aiScoreBtn.hidden, false);
  s.respond({ ok: true, model: 'test-model', scores: [{ index: 0, score: 8.5, reason: '高度相关' }] });
  await s.ids.aiScoreBtn.fire('click'); await settle();
  const badge = s.created.find(n => n.className.split(' ').includes('ai') && /^AI /.test(n.textContent));
  assert.ok(badge, 'scored card must show an AI badge');
  assert.equal(badge.title, '高度相关');
  assert.match(s.ids.status.innerHTML, /AI 已评分 1 条/);
  const call = s.calls.find(c => c.path === '/api/ai/score');
  assert.equal(JSON.parse(call.options.body).records.length, 1);
});
