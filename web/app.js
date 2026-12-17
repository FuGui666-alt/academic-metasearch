(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const form = $("searchForm");
  const qInput = $("q");
  const submitBtn = $("submitBtn");
  const toolbar = $("toolbar");
  const statusEl = $("status");
  const resultsEl = $("results");
  const emptyEl = $("empty");
  const hero = $("hero");
  const sourcesBar = $("sourcesBar");
  const typeFilter = $("typeFilter");
  const oaFilter = $("oaFilter");
  const sortBy = $("sortBy");

  let allResults = [];
  let disabledSources = new Set();
  let loading = false;
  let bibliographyBusy = false;
  // 同一时刻只允许一个检索流；新检索会中止旧流，避免两个流并发改写结果。
  let searchSeq = 0;
  let activeSearch = null;
  const bibliographyFile = $("bibliographyFile");
  const bibliographyText = $("bibliographyText");
  const bibliographyStatus = $("bibliographyStatus");
  const bibliographyWarnings = $("bibliographyWarnings");
  const bibliographyImport = $("bibliographyImport");
  const bibliographyExport = $("bibliographyExport");
  const MAX_BIBLIOGRAPHY_BYTES = 1024 * 1024;

  function updateBibliographyControls() {
    bibliographyFile.disabled = loading || bibliographyBusy;
    bibliographyText.disabled = loading || bibliographyBusy;
    bibliographyImport.disabled = loading || bibliographyBusy;
    bibliographyExport.disabled = loading || bibliographyBusy || !filtered().length;
    submitBtn.disabled = loading || bibliographyBusy;
  }

  function showBibliographyWarnings(warnings) {
    bibliographyWarnings.replaceChildren();
    (warnings || []).forEach((warning) => {
      const li = document.createElement("li");
      li.textContent = String(warning);
      bibliographyWarnings.appendChild(li);
    });
  }

  async function bibliographyRequest(path, payload) {
    const response = await fetch(`/api/bibliography/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${response.status}`);
    return data;
  }

  bibliographyFile.addEventListener("change", async () => {
    if (loading || bibliographyBusy) return;
    const file = bibliographyFile.files[0];
    if (!file) return;
    bibliographyBusy = true;
    updateBibliographyControls();
    showBibliographyWarnings([]);
    try {
      if (file.size > MAX_BIBLIOGRAPHY_BYTES) throw new Error("文件超过 1 MiB，请分批导入。");
      const bytes = await file.arrayBuffer();
      let text;
      let encoding = "UTF-8";
      try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
      catch (_) {
        text = new TextDecoder("gb18030", { fatal: true }).decode(bytes);
        encoding = "GB18030";
      }
      if (new TextEncoder().encode(text).length > MAX_BIBLIOGRAPHY_BYTES) {
        throw new Error("解码后 UTF-8 文本超过 1 MiB，请分批导入。");
      }
      bibliographyText.value = text;
      bibliographyStatus.textContent = `已读取 ${file.name}（${encoding}），点击“导入并去重”。`;
    } catch (e) {
      bibliographyText.value = "";
      bibliographyStatus.textContent = `文件读取失败：${e.message}`;
    } finally {
      bibliographyBusy = false;
      updateBibliographyControls();
    }
  });

  bibliographyImport.addEventListener("click", async () => {
    if (loading || bibliographyBusy) return;
    bibliographyBusy = true;
    updateBibliographyControls();
    showBibliographyWarnings([]);
    bibliographyStatus.textContent = "正在解析题录…";
    try {
      const text = bibliographyText.value;
      if (new TextEncoder().encode(text).length > MAX_BIBLIOGRAPHY_BYTES) throw new Error("文本超过 1 MiB，请分批导入。");
      // 切换到题录导入前先使旧检索身份失效：done 后的 OA 仍可能到达。
      // 序号先递增，连已缓冲的事件和旧流 finally 也不得改写当前状态。
      ++searchSeq;
      if (activeSearch) {
        activeSearch.abort();
        activeSearch = null;
      }
      const data = await bibliographyRequest("import", { text, format: $("bibliographyFormat").value });
      allResults = data.results || [];
      liveSources = [];
      typeFilter.value = "";
      oaFilter.checked = false;
      sortBy.value = "score";
      hero.classList.add("shrink");
      toolbar.hidden = false;
      emptyEl.textContent = "";
      statusEl.textContent = `本地题录 · ${data.total} 条去重结果`;
      bibliographyStatus.textContent = `${data.format}：读取 ${data.input_count} 条，合并 ${data.duplicates} 条重复题录，得到 ${data.total} 条。未查询第三方。`;
      showBibliographyWarnings(data.warnings);
      renderResults();
    } catch (e) {
      bibliographyStatus.textContent = `导入失败：${e.message}`;
    } finally {
      bibliographyBusy = false;
      updateBibliographyControls();
    }
  });

  bibliographyExport.addEventListener("click", async () => {
    if (loading || bibliographyBusy) return;
    const records = filtered();
    if (!records.length) return;
    bibliographyBusy = true;
    updateBibliographyControls();
    bibliographyStatus.textContent = "正在生成引用文件…";
    showBibliographyWarnings([]);
    try {
      const data = await bibliographyRequest("export", { records, format: $("bibliographyExportFormat").value });
      const formats = { bibtex: ["bib", "application/x-bibtex"], ris: ["ris", "application/x-research-info-systems"], "csl-json": ["json", "application/json"] };
      const spec = formats[data.format];
      if (!spec || typeof data.content !== "string") throw new Error("服务器返回的导出格式无效");
      const url = URL.createObjectURL(new Blob([data.content], { type: `${spec[1]};charset=utf-8` }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `academic-metasearch.${spec[0]}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      bibliographyStatus.textContent = `已导出当前筛选的 ${records.length} 条题录（${data.format}）。`;
      showBibliographyWarnings(data.warnings);
    } catch (e) {
      bibliographyStatus.textContent = `导出失败：${e.message}`;
    } finally {
      bibliographyBusy = false;
      updateBibliographyControls();
    }
  });

  /* ---------- 数据源开关 ---------- */
  async function loadSources() {
    try {
      const res = await fetch("/api/sources");
      const data = await res.json();
      sourcesBar.innerHTML = "";
      data.sources.forEach((s) => {
        const chip = document.createElement("span");
        chip.className = "chip on";
        chip.textContent = s.label || s.name;
        chip.title = `点击切换是否检索 ${s.label || s.name}`;
        chip.dataset.source = s.name;
        chip.addEventListener("click", () => {
          if (disabledSources.has(s.name)) {
            disabledSources.delete(s.name);
            chip.classList.add("on");
            chip.classList.remove("off");
          } else {
            disabledSources.add(s.name);
            chip.classList.remove("on");
            chip.classList.add("off");
          }
        });
        sourcesBar.appendChild(chip);
      });
    } catch (e) {
      console.warn("加载数据源失败", e);
    }
  }

  /* ---------- 检索（SSE 流式） ---------- */
  let liveSources = [];

  async function doSearch(query) {
    if (loading || bibliographyBusy) return;
    const q = (query || qInput.value).trim();
    if (!q) return;

    const runId = ++searchSeq;
    if (activeSearch) activeSearch.abort();
    const controller = new AbortController();
    activeSearch = controller;

    loading = true;
    updateBibliographyControls();
    hero.classList.add("shrink");
    emptyEl.innerHTML = "";
    resultsEl.innerHTML = "";
    toolbar.hidden = false;
    allResults = [];
    liveSources = [];
    statusEl.innerHTML = `<span class="spinner"></span>正在并发检索各数据源…`;

    const limitSelect = document.getElementById("limitSelect");
    const limit = limitSelect && limitSelect.value ? limitSelect.value : "20";
    const params = new URLSearchParams({ q, limit });
    const dedupSelect = document.getElementById("dedupSelect");
    if (dedupSelect && dedupSelect.value && dedupSelect.value !== "strict") {
      params.set("dedup", dedupSelect.value);
    }
    if (sortBy.value === "rrf") params.set("rank", "rrf");
    const enabledNames = [...document.querySelectorAll(".chip.on")]
      .map((c) => c.dataset.source)
      .filter(Boolean);
    const chipCount = sourcesBar.children.length;
    if (enabledNames.length && enabledNames.length < chipCount) {
      params.set("sources", enabledNames.join(","));
    } else if (!enabledNames.length && chipCount) {
      // 全部关闭时提交显式空白名单；后端把空串解释成“不查任何源”。
      // 不再发送 __none__ 哨兵，避免状态栏出现伪数据源。
      params.set("sources", "");
    }

    const t0 = performance.now();
    let finished = false;

    try {
      const res = await fetch(`/api/search/stream?${params}`, { signal: controller.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });

        // 按 SSE 双换行切分完整事件
        let idx;
        while ((idx = buf.indexOf("\n\n")) !== -1) {
          const block = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          handleEvent(block, t0, runId);
        }
      }
      finished = true;
    } catch (e) {
      if (e.name === "AbortError" || runId !== searchSeq) return;
      statusEl.innerHTML = `<span class="bad">检索失败：${escapeHtml(e.message)}</span>`;
      emptyEl.textContent = "请求出错，请检查网络或确认后端服务是否在运行。";
    } finally {
      // 只有当前检索流才能收尾；被新检索中止的旧流不得覆盖新状态。
      if (runId === searchSeq) {
        activeSearch = null;
        loading = false;
        updateBibliographyControls();
        if (!finished && !allResults.length) {
          emptyEl.textContent = "没有找到结果，换个关键词试试。";
        }
      }
    }
  }

  function handleEvent(block, t0, runId) {
    if (runId !== searchSeq) return;
    let event = "message";
    let data = null;
    for (const line of block.split("\n")) {
      if (line.startsWith("event: ")) event = line.slice(7).trim();
      else if (line.startsWith("data: ")) {
        try { data = JSON.parse(line.slice(6)); } catch (_) { data = null; }
      }
    }
    if (!data) return;

    if (event === "source") {
      liveSources.push(data);
      renderLiveStatus(t0);
    } else if (event === "partial") {
      allResults = data.results || [];
      renderResults();
      renderLiveStatus(t0);
    } else if (event === "oa") {
      const n = data.open_count || 0;
      if (n > 0) {
        statusEl.insertAdjacentHTML("beforeend",
          ` · <span class="oa-hint">🔓 ${n} 篇有免费全文</span>`);
      }
      // OA 增强现在发生在 done 之后（不阻塞结果展示），事件携带增强后的
      // 全量结果：重渲染卡片，补上「开放获取」标签与全文链接。
      if (data.results) {
        allResults = data.results;
        renderResults();
      }
    } else if (event === "done") {
      allResults = data.results || [];
      liveSources = data.sources || liveSources;
      renderStatus(data);
      applyCompare();
      renderResults();
      saveHistoryEntry(data);
      // 结果已在 done 到达时可见，先解锁检索/导入导出；OA 增强仍可继续
      // 在后台补标签，不应把界面锁到 oa 事件结束。
      if (loading) {
        loading = false;
        updateBibliographyControls();
      }
      if (!allResults.length) {
        emptyEl.textContent = "没有找到结果，换个关键词试试。";
      }
    } else if (event === "error") {
      statusEl.innerHTML = `<span class="bad">检索出错：${escapeHtml(data.message || "未知错误")}</span>`;
    }
  }

  function renderLiveStatus(t0) {
    const secs = ((performance.now() - t0) / 1000).toFixed(1);
    const counted = liveSources.filter((s) => !s.skipped);
    const okCount = counted.filter((s) => s.ok).length;
    const got = allResults.length;
    statusEl.innerHTML =
      `<span class="spinner"></span>已返回 <b>${got}</b> 条 · ` +
      `<span class="ok">${okCount}/${counted.length}</span> 源完成 · ${secs}s`;
  }

  function renderStatus(data) {
    const parts = [];
    const sources = data.sources || [];
    const skipped = sources.filter((s) => s.skipped);
    const counted = sources.filter((s) => !s.skipped);
    const okCount = counted.filter((s) => s.ok).length;
    parts.push(`<span class="ok">${okCount}/${counted.length}</span> 个数据源成功`);
    parts.push(`共 <b>${data.total}</b> 条 · 耗时 ${(data.elapsed_ms / 1000).toFixed(2)}s`);
    if (skipped.length) {
      const names = skipped.map((s) => `${s.label}(${s.error || "已跳过"})`).join("、");
      parts.push(`<span class="skip">已跳过：${escapeHtml(names)}</span>`);
    }
    const failed = counted.filter((s) => !s.ok);
    if (failed.length) {
      const names = failed.map((s) => `${s.label}(${s.error || "失败"})`).join("、");
      parts.push(`<span class="bad">失败：${escapeHtml(names)}</span>`);
    }
    statusEl.innerHTML = parts.join(" · ");
    if (data.run_id) {
      const a = document.createElement("a");
      a.className = "btn-link ghost run-zip";
      a.href = `/api/runs/${encodeURIComponent(data.run_id)}/zip`;
      a.textContent = "导出证据包";
      a.setAttribute("download", `run-${data.run_id}.zip`);
      a.title = "本次检索的原始记录、去重明细、各源状态与清单（ZIP），可离线复核";
      statusEl.appendChild(document.createTextNode(" · "));
      statusEl.appendChild(a);
    }
  }

  /* ---------- 渲染 ---------- */
  function filtered() {
    let list = [...allResults];
    const t = typeFilter.value;
    if (t) list = list.filter((r) => r.type === t);
    if (oaFilter.checked) list = list.filter((r) => r.oa_status === "open");
    if (compareOnly.checked && compareKnown) list = list.filter(isCompareNew);
    if (sortBy.value === "year") {
      list.sort((a, b) => (b.year || 0) - (a.year || 0));
    } else if (sortBy.value === "rrf") {
      const rrf = (r) => (r.extra && r.extra._rrf_score) || 0;
      list.sort((a, b) => rrf(b) - rrf(a) || (b.year || 0) - (a.year || 0)
        || String(a.title).localeCompare(String(b.title)));
    }
    return list;
  }

  function renderResults() {
    const list = filtered();
    updateBibliographyControls();
    resultsEl.innerHTML = "";
    if (!list.length && allResults.length) {
      emptyEl.textContent = "当前筛选条件下没有结果，试试放宽筛选。";
      return;
    }
    emptyEl.textContent = "";
    const frag = document.createDocumentFragment();
    list.forEach((r) => frag.appendChild(card(r)));
    resultsEl.appendChild(frag);
  }

  function card(r) {
    const el = document.createElement("article");
    el.className = "card";

    const titleLink = safeUrl(r.landing_url || r.fulltext_url);
    const h3 = document.createElement("h3");
    if (titleLink) {
      const a = document.createElement("a");
      a.href = titleLink;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = r.title;
      h3.appendChild(a);
    } else {
      h3.textContent = r.title;
    }
    el.appendChild(h3);

    const meta = document.createElement("div");
    meta.className = "meta";
    if (r.authors && r.authors.length) {
      const au = document.createElement("span");
      au.className = "authors";
      au.textContent = r.authors.slice(0, 4).join(", ") +
        (r.authors.length > 4 ? ` 等 ${r.authors.length} 人` : "");
      meta.appendChild(au);
    }
    if (r.venue) meta.appendChild(tag("span", r.venue, "src"));
    if (r.year) meta.appendChild(tag("span", String(r.year), ""));
    if (r.citation_count != null) meta.appendChild(tag("span", `引用 ${r.citation_count}`, ""));
    const bib = (r.extra || {}).bibliography || {};
    const bibParts = [];
    if (bib.volume) bibParts.push(`卷 ${bib.volume}`);
    if (bib.issue) bibParts.push(`期 ${bib.issue}`);
    if (bib.pages) bibParts.push(`页 ${bib.pages}`);
    if (bibParts.length) meta.appendChild(tag("span", bibParts.join(" · "), "bib"));
    el.appendChild(meta);

    if (r.abstract) {
      const ab = document.createElement("p");
      ab.className = "abstract";
      ab.textContent = r.abstract;
      el.appendChild(ab);
    }

    const tags = document.createElement("div");
    tags.className = "tags";
    tags.appendChild(tag("span", r.type === "dataset" ? "数据集" : "论文",
      r.type === "dataset" ? "tag type-dataset" : "tag type-paper"));
    if (isCompareNew(r)) tags.appendChild(tag("span", "新增", "tag new"));
    if (r._ai) {
      const ai = tag("span", `AI ${r._ai.score}`, "tag ai");
      ai.setAttribute("title", r._ai.reason || "");
      tags.appendChild(ai);
    }
    if (r.oa_status === "open") {
      const oa = (r.extra || {}).oa || {};
      const label = oa.license ? `开放获取 · ${oa.license}` : "开放获取";
      tags.appendChild(tag("span", label, "tag oa"));
    } else if (r.oa_status === "closed") {
      tags.appendChild(tag("span", "需订阅", "tag closed"));
    }
    (r.sources || []).forEach((s) => tags.appendChild(tag("span", s, "tag src")));
    if (r.members && r.members.length > 1) {
      const ruleLabels = { exact_key: "同键精确", identifier_union: "共享标识符",
        title_fuzzy: "标题模糊", review_variant: "综述变体", work_key: "作品级", single: "" };
      const mg = tag("span", `合并 ${r.members.length} 条`, "tag merge");
      const detail = (r.members || []).map((m) => `${m.source}#${m.id}${m.doi ? " (" + m.doi + ")" : ""}`).join("\n");
      mg.setAttribute("title", `${ruleLabels[r.merge_rule] || r.merge_rule || "合并"}${r.merge_similarity != null ? " · 相似度 " + r.merge_similarity : ""}\n${detail}`);
      tags.appendChild(mg);
    }
    const ex = r.extra || {};
    if (ex._final_score != null) {
      const sc = tag("span", `评分 ${ex._final_score}`, "tag score");
      const best = ex._best_source_rank != null ? ex._best_source_rank : "—";
      sc.setAttribute("title",
        `基础相关度 ${ex._base_score} + 多源加成 ${ex._source_boost} = ${ex._final_score}\n` +
        `RRF 融合分 ${ex._rrf_score != null ? ex._rrf_score : "—"} · 最佳源排名 ${best}`);
      tags.appendChild(sc);
    }

    const actions = document.createElement("div");
    actions.className = "actions";
    if (r.fulltext_url) {
      const b = linkBtn("全文", r.fulltext_url, "btn-link");
      if (b) actions.appendChild(b);
    }
    if (r.doi) {
      // DOI 只保留合法字符（去空白/引号/尖括号），再经 safeUrl 放行
      const doi = String(r.doi).replace(/^https?:\/\/(dx\.)?doi\.org\//, "")
        .replace(/[\s"'<>]/g, "");
      const b = linkBtn("DOI", `https://doi.org/${doi}`, "btn-link ghost");
      if (b) actions.appendChild(b);
      const rb = document.createElement("button");
      rb.type = "button";
      rb.className = "btn-link ghost refresh-bib";
      rb.textContent = "刷新题录";
      rb.title = "按 DOI 用 Crossref 补全卷期页/文章号与年份";
      rb.addEventListener("click", () => refreshBibliography(r, rb));
      actions.appendChild(rb);
    }
    // 知网 / 学校入口：只生成跳转链接，不做抓取
    const links = (r.extra && r.extra.links) || {};
    if (links.cnki_title) {
      const b = linkBtn("知网检索", links.cnki_title, "btn-link ghost");
      if (b) actions.appendChild(b);
    }
    if (links.school) {
      const b = linkBtn("学校", links.school, "btn-link ghost");
      if (b) actions.appendChild(b);
    }
    // 引文网络：需要有 OpenAlex work id
    const workId = pickWorkId(r);
    if (workId) {
      const btn = document.createElement("button");
      btn.className = "btn-link ghost cite-btn";
      btn.type = "button";
      btn.textContent = "引用关系";
      btn.addEventListener("click", () => openCitation(r, workId, btn));
      actions.appendChild(btn);
    }
    tags.appendChild(actions);
    el.appendChild(tags);

    return el;
  }

  function tag(tagName, text, cls) {
    const t = document.createElement(tagName);
    t.className = cls || "tag";
    t.textContent = text;
    return t;
  }

  async function refreshBibliography(r, btn) {
    const doi = String(r.doi || "").replace(/^https?:\/\/(dx\.)?doi\.org\//, "")
      .replace(/[\s"'<>]/g, "");
    if (!doi) return;
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = "刷新中…";
    try {
      const res = await fetch(`/api/crossref/refresh?doi=${encodeURIComponent(doi)}`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
      r.extra = r.extra || {};
      if (data.extra && data.extra.bibliography) r.extra.bibliography = data.extra.bibliography;
      if (data.extra && data.extra.year_online) r.extra.year_online = data.extra.year_online;
      if (data.year) r.year = data.year;
      if (data.venue) r.venue = data.venue;
      renderResults();
    } catch (e) {
      btn.textContent = "刷新失败";
      btn.title = String((e && e.message) || e);
      setTimeout(() => { btn.textContent = old; btn.disabled = false; }, 2500);
    }
  }

  // N4 加固：外链 scheme 白名单。元数据来自外部 API，理论上可携带
  // javascript: 等伪协议——所有 href 一律先过 safeUrl。
  function safeUrl(u) {
    const s = String(u == null ? "" : u).trim();
    return /^https?:\/\//i.test(s) ? s : "";
  }

  function linkBtn(text, href, cls) {
    const url = safeUrl(href);
    if (!url) return null;
    const a = document.createElement("a");
    a.className = cls;
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.textContent = text;
    return a;
  }

  function escapeHtml(s) {
    const d = document.createElement("div");
    d.textContent = s == null ? "" : String(s);
    // textContent→innerHTML 只转义 & < >，不转义引号；补上引号转义，
    // 防止 escapeHtml 结果被放进 href="..." 之类的属性插值时逃逸。
    return d.innerHTML.replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  /* ---------- 事件 ---------- */
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    doSearch();
  });
  typeFilter.addEventListener("change", renderResults);
  oaFilter.addEventListener("change", renderResults);
  sortBy.addEventListener("change", renderResults);

  const params = new URLSearchParams(location.search);
  const initialQ = params.get("q");
  /* ---------- 引文网络 ---------- */
  // 从结果里挑一个可用于查引文的标识符
  // 优先 OpenAlex work id（最快），否则退回 DOI（后端会自动解析成 work id）
  function pickWorkId(r) {
    const allIds = r.all_ids || {};
    if (allIds.openalex) return allIds.openalex;

    const lu = String(r.landing_url || "");
    const m = lu.match(/openalex\.org\/(W\d+)/);
    if (m) return m[1];

    if (r.doi) {
      const doi = String(r.doi)
        .replace(/^https?:\/\/(dx\.)?doi\.org\//, "")
        .trim();
      if (doi) return doi;
    }

    // arXiv 结果：用 arXiv ID（后端会转成 10.48550/arxiv.<id> 再解析）
    if (allIds.arxiv) {
      const aid = String(allIds.arxiv)
        .replace(/^https?:\/\/arxiv\.org\/(abs|pdf)\//, "")
        .replace(/\.pdf$/, "")
        .replace(/v\d+$/, "")
        .trim();
      if (/^\d{4}\.\d{4,5}$/.test(aid)) return aid;
    }

    return null;
  }

  let citePanel = null;

  function ensurePanel() {
    if (citePanel) return citePanel;
    citePanel = document.createElement("div");
    citePanel.className = "cite-overlay";
    const modal = document.createElement("div");
    modal.className = "cite-modal";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    const head = document.createElement("div");
    head.className = "cite-head";
    const title = document.createElement("div");
    title.className = "cite-title";
    const close = document.createElement("button");
    close.className = "cite-close";
    close.type = "button";
    close.setAttribute("aria-label", "关闭");
    close.textContent = "×";
    head.appendChild(title);
    head.appendChild(close);
    const body = document.createElement("div");
    body.className = "cite-body";
    modal.appendChild(head);
    modal.appendChild(body);
    citePanel.appendChild(modal);
    document.body.appendChild(citePanel);

    close.addEventListener("click", closePanel);
    citePanel.addEventListener("click", (e) => {
      if (e.target === citePanel) closePanel();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closePanel();
    });
    return citePanel;
  }

  function closePanel() {
    if (citePanel) citePanel.classList.remove("open");
  }

  async function openCitation(record, workId, btn) {
    const panel = ensurePanel();
    const titleEl = panel.querySelector(".cite-title");
    const bodyEl = panel.querySelector(".cite-body");

    titleEl.textContent = record.title || "";
    bodyEl.innerHTML = `<div class="cite-loading"><span class="spinner"></span>正在获取引用关系…</div>`;
    panel.classList.add("open");
    if (btn) btn.disabled = true;

    try {
      const res = await fetch(`/api/citations?id=${encodeURIComponent(workId)}&limit=25`);
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      renderCitation(data, bodyEl);
    } catch (e) {
      bodyEl.innerHTML = `<div class="cite-error">获取失败：${escapeHtml(e.message)}</div>`;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function renderCitation(data, bodyEl) {
    const citing = data.citing || [];
    const referenced = data.referenced || [];
    const errors = data.errors || {};

    const section = (label, hint, list, emptyText, errKey) => {
      if (errors[errKey]) {
        return `<section class="cite-sec">
          <h4>${label}</h4>
          <div class="cite-error">${escapeHtml(errors[errKey])}</div>
        </section>`;
      }
      if (!list.length) {
        return `<section class="cite-sec"><h4>${label}</h4>
          <div class="cite-empty">${emptyText}</div></section>`;
      }
      const items = list.map((x) => {
        const link = safeUrl(x.doi || (x.id ? `https://openalex.org/${x.id}` : ""));
        const titleHtml = link
          ? `<a href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer">${escapeHtml(x.title)}</a>`
          : escapeHtml(x.title);
        const au = (x.authors || []).slice(0, 3).join(", ");
        const more = x.author_count > 3 ? ` 等 ${x.author_count} 人` : "";
        return `<li>
          <div class="cite-item-title">${titleHtml}</div>
          <div class="cite-item-meta">
            ${Number.isFinite(+x.year) ? `<span>${Number(x.year)}</span>` : ""}
            ${x.venue ? `<span>${escapeHtml(x.venue)}</span>` : ""}
            ${Number.isFinite(+x.cited_by) ? `<span>被引 ${Number(x.cited_by)}</span>` : ""}
            ${x.is_oa ? `<span class="oa-mini">开放</span>` : ""}
          </div>
          ${au ? `<div class="cite-item-au">${escapeHtml(au + more)}</div>` : ""}
        </li>`;
      }).join("");
      return `<section class="cite-sec">
        <h4>${label} <span class="cite-count">${list.length}</span>
          <span class="cite-hint">${hint}</span></h4>
        <ul class="cite-list">${items}</ul>
      </section>`;
    };

    bodyEl.innerHTML =
      section("被引 · 谁引用了本文（看最新进展）", "按被引数排序", citing,
        "暂无被引数据（可能是新论文）", "citing") +
      section("引用 · 本文引用了谁（找奠基文献）", "按被引数排序", referenced,
        "暂无引用数据", "referenced");

    // 滚雪球：把引文列表并入主结果（按 DOI/OpenAlex id 去重）。
    // 并入的卡片自带「引用关系」按钮，可继续扩下一跳。
    const bar = document.createElement("div");
    bar.className = "cite-snowball";
    const note = document.createElement("span");
    note.className = "cite-snowball-note";
    [["citing", "滚雪球：被引文献并入结果", citing],
     ["referenced", "滚雪球：参考文献并入结果", referenced]].forEach(([dir, label, list]) => {
      if (!list.length) return;
      const b = document.createElement("button");
      b.type = "button";
      b.className = "btn-link ghost snowball-btn";
      b.textContent = label;
      b.addEventListener("click", () => {
        const { added, dup } = snowballIntoResults(list, dir);
        note.textContent = `已并入 ${added} 条（跳过重复 ${dup} 条）；在结果里点「引用关系」可继续扩下一跳`;
      });
      bar.appendChild(b);
    });
    bar.appendChild(note);
    bodyEl.appendChild(bar);
  }

  function snowballIntoResults(works, dir) {
    const normDoi = (d) => String(d || "").trim().toLowerCase()
      .replace(/^https?:\/\/(dx\.)?doi\.org\//, "");
    const keys = new Set();
    allResults.forEach((r) => {
      const d = normDoi(r.doi);
      if (d) keys.add("doi:" + d);
      const oa = (r.all_ids || {}).openalex;
      if (oa) keys.add("oa:" + oa);
    });
    let added = 0, dup = 0;
    works.forEach((w) => {
      const d = normDoi(w.doi);
      const oaKey = w.id ? "oa:" + w.id : "";
      if ((d && keys.has("doi:" + d)) || (oaKey && keys.has(oaKey))) { dup++; return; }
      if (d) keys.add("doi:" + d);
      if (oaKey) keys.add(oaKey);
      const doiUrl = d ? `https://doi.org/${d}` : "";
      const landing = safeUrl(w.oa_url || doiUrl || (w.id ? `https://openalex.org/${w.id}` : "")) || "";
      allResults.push({
        id: "snowball:" + (w.id || d || added),
        title: w.title || "(无标题)",
        authors: w.authors || [],
        year: Number.isFinite(+w.year) ? +w.year : null,
        venue: w.venue || "",
        doi: d || null,
        abstract: "",
        type: w.type || "paper",
        oa_status: w.is_oa ? "open" : "unknown",
        citation_count: Number.isFinite(+w.cited_by) ? +w.cited_by : 0,
        landing_url: landing,
        pdf_url: "",
        links: {},
        sources: ["snowball"],
        all_ids: w.id ? { openalex: w.id } : {},
        snowball: dir,
      });
      added++;
    });
    if (added) renderResults();
    return { added, dup };
  }

  /* ---------- 可选 AI 相关度评分 ---------- */
  const aiScoreBtn = $("aiScoreBtn");
  let aiBusy = false;
  fetch("/api/ai/config").then((r) => r.json()).then((cfg) => {
    if (cfg && cfg.enabled) aiScoreBtn.hidden = false;
  }).catch(() => {});

  aiScoreBtn.addEventListener("click", async () => {
    if (aiBusy) return;
    const list = filtered().slice(0, 20);
    if (!list.length) return;
    aiBusy = true;
    aiScoreBtn.disabled = true;
    const old = aiScoreBtn.textContent;
    aiScoreBtn.textContent = "AI 评分中…";
    try {
      const res = await fetch("/api/ai/score", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query: qInput.value,
          records: list.map((r) => ({ title: r.title, abstract: r.abstract, year: r.year, venue: r.venue })),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
      if (!data.ok) throw new Error(data.error || "评分失败");
      (data.scores || []).forEach((s) => {
        const r = list[s.index];
        if (r) r._ai = { score: s.score, reason: s.reason };
      });
      renderResults();
      statusEl.insertAdjacentHTML("beforeend",
        ` · <span class="oa-hint">AI 已评分 ${(data.scores || []).length} 条（${escapeHtml(data.model || "")}，悬停徽章看理由）</span>`);
    } catch (e) {
      statusEl.insertAdjacentHTML("beforeend",
        ` · <span class="bad">AI 评分失败：${escapeHtml(e.message)}</span>`);
    } finally {
      aiBusy = false;
      aiScoreBtn.disabled = false;
      aiScoreBtn.textContent = old;
    }
  });

  /* ---------- 检索历史与新论文对比 ---------- */
  const historyPanel = $("historyPanel");
  const historyList = $("historyList");
  const historyStatus = $("historyStatus");
  const historyClearBtn = $("historyClearBtn");
  const compareWrap = $("compareWrap");
  const compareOnly = $("compareOnly");
  let pendingCompare = null;   // 等待下一次 done 的历史条目
  let compareKnown = null;     // 上次检索的标识符集合（Set）

  const normDoiKey = (d) => String(d || "").trim().toLowerCase()
    .replace(/^https?:\/\/(dx\.)?doi\.org\//, "");

  function recordKeys(r) {
    const keys = [];
    const d = normDoiKey(r.doi);
    if (d) keys.push("doi:" + d);
    const oa = (r.all_ids || {}).openalex;
    if (oa) keys.push("oa:" + oa);
    return keys;
  }

  function isCompareNew(r) {
    if (!compareKnown) return false;
    const keys = recordKeys(r);
    // 没有任何标识符的条目无法证明“见过”，按新增处理
    return !keys.some((k) => compareKnown.has(k));
  }

  function applyCompare() {
    if (!pendingCompare) return;
    const entry = pendingCompare;
    pendingCompare = null;
    compareKnown = new Set([
      ...(entry.dois || []).map((d) => "doi:" + normDoiKey(d)),
      ...(entry.openalex || []).map((i) => "oa:" + i),
    ]);
    compareWrap.hidden = false;
    compareOnly.checked = false;
    const n = allResults.filter(isCompareNew).length;
    statusEl.insertAdjacentHTML("beforeend",
      ` · <span class="new-hint">对比历史：${n} 篇新增</span>`);
  }

  function saveHistoryEntry(data) {
    const limitSelect = document.getElementById("limitSelect");
    const dedupSelect = document.getElementById("dedupSelect");
    const params = {
      limit: limitSelect && limitSelect.value ? limitSelect.value : "20",
      sort: sortBy.value,
      type: typeFilter.value,
      oa: !!oaFilter.checked,
      dedup: dedupSelect && dedupSelect.value ? dedupSelect.value : "strict",
    };
    const enabled = [...document.querySelectorAll(".chip.on")]
      .map((c) => c.dataset.source).filter(Boolean);
    const chipCount = sourcesBar.children.length;
    if (chipCount && enabled.length < chipCount) params.sources = enabled.join(",");
    const dois = [], openalex = [];
    allResults.forEach((r) => {
      const d = normDoiKey(r.doi);
      if (d) dois.push(d);
      const oa = (r.all_ids || {}).openalex;
      if (oa) openalex.push(oa);
    });
    fetch("/api/history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: data.query || qInput.value, params, dois, openalex, count: allResults.length, run_id: data.run_id || "" }),
    }).then(() => { if (historyPanel.open) loadHistory(); }).catch(() => {});
  }

  let historySeq = 0;
  async function loadHistory() {
    const seq = ++historySeq;
    historyStatus.innerHTML = `<span class="spinner"></span>正在读取本机历史…`;
    historyList.replaceChildren();
    try {
      const res = await fetch("/api/history");
      const data = await res.json().catch(() => ({}));
      if (seq !== historySeq) return;  // 已有更新的加载在跑，丢弃本次结果
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
      const entries = data.entries || [];
      historyStatus.textContent = entries.length ? `共 ${entries.length} 条历史（仅存本机）` : "暂无历史记录";
      const frag = document.createDocumentFragment();
      entries.forEach((e) => {
        const li = document.createElement("li");
        const head = document.createElement("div");
        head.className = "history-query";
        head.textContent = e.query || "";
        li.appendChild(head);
        const meta = document.createElement("div");
        meta.className = "history-meta";
        const when = e.ts ? new Date(e.ts * 1000).toLocaleString() : "";
        meta.textContent = `${when} · ${e.count || 0} 条结果`;
        li.appendChild(meta);
        const ops = document.createElement("div");
        ops.className = "history-ops";
        const rerun = document.createElement("button");
        rerun.type = "button";
        rerun.className = "btn-link ghost history-rerun";
        rerun.textContent = "重跑对比";
        rerun.addEventListener("click", () => {
          const p = e.params || {};
          const limitSelect = document.getElementById("limitSelect");
          if (limitSelect && p.limit) limitSelect.value = p.limit;
          if (p.sort) sortBy.value = p.sort;
          typeFilter.value = p.type || "";
          oaFilter.checked = !!p.oa;
          if (typeof p.sources === "string") {
            const want = new Set(p.sources.split(",").filter(Boolean));
            [...sourcesBar.children].forEach((c) => {
              if (!c.dataset.source) return;
              c.classList.toggle("on", want.has(c.dataset.source));
            });
          }
          pendingCompare = e;
          compareKnown = null;
          compareWrap.hidden = true;
          doSearch(e.query);
        });
        const del = document.createElement("button");
        del.type = "button";
        del.className = "btn-link ghost history-del";
        del.textContent = "删除";
        del.addEventListener("click", async () => {
          await fetch(`/api/history/${encodeURIComponent(e.id)}`, { method: "DELETE" }).catch(() => {});
          loadHistory();
        });
        ops.appendChild(rerun);
        ops.appendChild(del);
        li.appendChild(ops);
        frag.appendChild(li);
      });
      historyList.appendChild(frag);
    } catch (err) {
      if (seq !== historySeq) return;
      historyStatus.innerHTML = `<span class="bad">历史读取失败：${escapeHtml(err.message)}</span>`;
    }
  }

  historyPanel.addEventListener("toggle", () => { if (historyPanel.open) loadHistory(); });
  historyClearBtn.addEventListener("click", async () => {
    await fetch("/api/history", { method: "DELETE" }).catch(() => {});
    loadHistory();
  });
  compareOnly.addEventListener("change", renderResults);

  /* ---------- 学校图书馆资源 ---------- */
  // 数据来自后端 /api/school/resources（学校导航站公开接口，缓存 1h）。
  // 一次拉全量，过滤在本地做，输入即时响应、不打后端。
  const schoolPanel = $("schoolPanel");
  const schoolGrid = $("schoolGrid");
  const schoolSearch = $("schoolSearch");
  const schoolTagsEl = $("schoolTags");
  const schoolStatus = $("schoolStatus");
  const schoolLibName = $("schoolLibName");
  const schoolNav = $("schoolNav");
  let schoolResources = [];
  let schoolTag = "";
  let schoolLoading = false;
  const SCHOOL_TAG_ORDER = ["中文", "外文", "共享", "试用", "OA"];

  async function loadSchoolResources() {
    if (schoolLoading) return;
    schoolLoading = true;
    const wasHidden = schoolPanel.hidden;
    schoolStatus.innerHTML = `<span class="spinner"></span>正在加载学校数据库清单…`;
    try {
      const res = await fetch("/api/school/resources");
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
      if (!data.enabled) { schoolPanel.hidden = true; return; }
      schoolResources = data.resources || [];
      schoolPanel.hidden = false;
      schoolLibName.textContent = data.library_name ? ` · ${data.library_name}` : "";
      const nav = safeUrl(data.nav_url);
      if (nav) { schoolNav.href = nav; schoolNav.hidden = false; }
      renderSchoolTags();
      renderSchoolGrid();
    } catch (e) {
      // 旧后端没有该端点（404）且面板本就隐藏时保持隐藏，不报错打扰
      if (wasHidden && /404/.test(e.message)) { schoolPanel.hidden = true; return; }
      schoolPanel.hidden = false;
      schoolStatus.innerHTML = `<span class="bad">学校资源加载失败：${escapeHtml(e.message)}</span> `;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-link ghost school-retry";
      btn.textContent = "重试";
      btn.addEventListener("click", loadSchoolResources);
      schoolStatus.appendChild(btn);
    } finally {
      schoolLoading = false;
    }
  }

  function renderSchoolTags() {
    const counts = new Map();
    schoolResources.forEach((r) => (r.tags || []).forEach((t) => counts.set(t, (counts.get(t) || 0) + 1)));
    const names = [...counts.keys()].sort((a, b) => {
      const ia = SCHOOL_TAG_ORDER.indexOf(a), ib = SCHOOL_TAG_ORDER.indexOf(b);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib) || a.localeCompare(b, "zh");
    });
    schoolTagsEl.replaceChildren();
    names.forEach((name) => {
      const chip = document.createElement("span");
      chip.className = "chip" + (schoolTag === name ? " on" : "");
      chip.textContent = `${name} ${counts.get(name)}`;
      chip.title = `点击${schoolTag === name ? "取消" : ""}筛选「${name}」`;
      chip.addEventListener("click", () => {
        schoolTag = schoolTag === name ? "" : name;
        renderSchoolTags();
        renderSchoolGrid();
      });
      schoolTagsEl.appendChild(chip);
    });
  }

  function schoolFiltered() {
    const k = schoolSearch.value.trim().toLowerCase();
    return schoolResources.filter((r) =>
      (!k || r.name.toLowerCase().includes(k)) &&
      (!schoolTag || (r.tags || []).includes(schoolTag)));
  }

  function renderSchoolGrid() {
    const list = schoolFiltered();
    schoolGrid.replaceChildren();
    const frag = document.createDocumentFragment();
    list.forEach((r) => {
      const url = safeUrl(r.url);
      if (!url) return;
      const el = document.createElement("div");
      el.className = "school-card";
      const a = document.createElement("a");
      a.className = "school-name";
      a.href = url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = r.name;
      el.appendChild(a);
      if (r.tags && r.tags.length) {
        const t = document.createElement("div");
        t.className = "school-card-tags";
        r.tags.forEach((x) => t.appendChild(tag("span", x, "tag")));
        el.appendChild(t);
      }
      frag.appendChild(el);
    });
    schoolGrid.appendChild(frag);
    schoolStatus.textContent = list.length
      ? `显示 ${list.length} / ${schoolResources.length} 个数据库 · 清单缓存 1 小时`
      : "没有匹配的数据库，换个关键词或取消标签筛选。";
  }

  schoolSearch.addEventListener("input", renderSchoolGrid);

  /* ---------- 校内知网检索 ---------- */
  const campusPanel = $("campusPanel");
  const campusQuery = $("campusQuery");
  const campusSearchBtn = $("campusSearchBtn");
  const campusStatus = $("campusStatus");
  const campusResults = $("campusResults");
  const campusLinks = $("campusLinks");
  let campusBusy = false;

  campusPanel.addEventListener("toggle", () => {
    if (campusPanel.open && !campusQuery.value) campusQuery.value = qInput.value;
  });

  async function campusSearch() {
    const q = campusQuery.value.trim();
    if (!q || campusBusy) return;
    campusBusy = true;
    campusSearchBtn.disabled = true;
    campusStatus.innerHTML = `<span class="spinner"></span>正在校园网内检索知网…`;
    campusResults.replaceChildren();
    campusLinks.replaceChildren();
    try {
      const res = await fetch(`/api/campus/search?q=${encodeURIComponent(q)}&limit=20`);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `HTTP ${res.status}`);
      renderCampusLinks(data.links || {});
      if (!data.ok) {
        campusStatus.innerHTML = `<span class="bad">${escapeHtml(data.error || "检索未成功")}</span>`;
        return;
      }
      campusStatus.textContent = `知网返回 ${data.count} 条（第 1 页）`;
      const frag = document.createDocumentFragment();
      (data.results || []).forEach((r) => {
        const li = document.createElement("li");
        const url = safeUrl(r.url);
        if (url) {
          const a = document.createElement("a");
          a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
          a.textContent = r.title || "(无标题)";
          li.appendChild(a);
        } else {
          li.appendChild(document.createTextNode(r.title || "(无标题)"));
        }
        const meta = document.createElement("div");
        meta.className = "campus-meta";
        const parts = [];
        if (r.authors && r.authors.length) parts.push(r.authors.slice(0, 3).join(", "));
        if (r.venue) parts.push(r.venue);
        if (r.year) parts.push(String(r.year));
        meta.textContent = parts.join(" · ");
        li.appendChild(meta);
        frag.appendChild(li);
      });
      campusResults.appendChild(frag);
    } catch (e) {
      campusStatus.innerHTML = `<span class="bad">检索失败：${escapeHtml(e.message)}</span>`;
    } finally {
      campusBusy = false;
      campusSearchBtn.disabled = false;
    }
  }

  function renderCampusLinks(links) {
    campusLinks.replaceChildren();
    const labels = { carsi: "CARSI 认证入口", cnki_search: "知网检索页", school: "学校图书馆", detail: "详情页" };
    Object.entries(links).forEach(([key, href]) => {
      const b = linkBtn(labels[key] || key, href, "btn-link ghost");
      if (b) campusLinks.appendChild(b);
    });
  }

  campusSearchBtn.addEventListener("click", campusSearch);
  campusQuery.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); campusSearch(); }
  });

  loadSources();
  loadSchoolResources();
  if (initialQ) {
    qInput.value = initialQ;
    doSearch(initialQ);
  }
})();
