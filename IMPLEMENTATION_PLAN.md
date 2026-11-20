# 本地题录导入与公开源扩展实施计划

## 范围与当前基线
- 用户于 2026-11-19 确认开始前轮第 1、2 项：题录导入、去重、引用格式化；OSTI、NASA NTRS、INSPIRE HEP、HAL 公开源。
- TaskStartSnapshot：工作目录为当前仓库；HEAD `3a2a0fd`；唯一原有未跟踪目录 `.learnings/`，不读写、不提交。Python 3.12.10，原有隔离离线测试 122 passed（3.64s）。未新建分支，不修改已有历史，不发布。
- 既有 10 个 connector，FastAPI `/api/search` 与 SSE，4 个 stdio MCP 工具。公开源仍使用现有共享 httpx 客户端和逐源故障隔离。
- 不实现知乎、知网直接检索、专利模型、密钥源、付费服务、下载全文、全库收割、定时任务或高级检索协议。

## 契约
1. 本地题录：支持 BibTeX、RIS、知网常见 EndNote（% 标签）与 RefWorks（RT/A1/T1 等标签）导出。自动识别或显式指定格式。不是任意知网页面/PDF/自由格式 GB/T 文本解析器。
2. 提供 `import_bibliography(text, format='auto')`（无网络/无磁盘操作）和 `export_bibliography(records, format='bibtex')` 核心函数。返回 JSON 可序列化结果：导入含 format、input_count、total、duplicates、warnings、results；导出含 format、content、media_type、extension、warnings。
3. 单次 UTF-8 文本最大 1 MiB、最多 500 条输入记录；拒绝超限而非静默截断。损坏记录提供可解释告警；空/不支持输入不成功返回空白结果。保留中文、多作者、有效 DOI、卷期页与出版信息；缺字段不虚构。
4. 导入以 DOI/保守题名+作者+年份去重；不同 DOI 不合并，不使用宽松模糊合并。保留被合并记录提供的引用字段。导入来源标为本地题录，OA 状态未知，用户 URL 仅作为 http/https 详情链接；不凭 URL 判定开放全文。
5. 引用导出至少 BibTeX、RIS、CSL-JSON；可选纯文本引用为便捷格式，不宣称完整 GB/T 7714。不能遗漏已解析卷期页；控制字符、换行及 BibTeX 特殊字符需安全处理。导出不得触发网络、下载或服务端文件保存。
6. HTTP 增加 POST `/api/bibliography/import`、`/api/bibliography/export`（JSON body），设置实际流式请求体上限以防巨型 JSON。MCP 新增 `import_bibliography`、`export_bibliography`，输入内容而非任意文件路径；保留原 4 工具签名。
7. 网页增加独立题录面板：选择本地 UTF-8 或 GB18030 文件/粘贴文本、格式选择、导入状态/告警、沿用结果卡片；明确这是上传到当前部署后端而非第三方学术源。结果可导出，不额外保存历史/笔记。不与正在运行的 SSE 混写结果，使用安全 DOM 文本渲染。
8. 新增公开源 `hal`、`osti`、`ntrs`、`inspire`，采用官方文档接口。源端限量、健壮逐条解析、错误/取消传播、不带用户凭据，不冒充公开直链许可。主要题录和源类型映射到 PaperRecord.extra，不扩既有模型契约。
9. 来源列表自动发现；MCP 工具描述更新源数量。未实际联调成功的源只报告离线测试通过与具体网络限制，不伪造实时验证。

## 文件与协作
- 题录实现者独占：`app/bibliography.py`、`tests/test_bibliography.py`。协调者负责依赖安装；使用稳定 `bibtexparser>=1.4.1,<2` 而非脆弱的完整 BibTeX 手写解析器。
- 来源实现者独占：`app/connectors/hal.py`、`osti.py`、`ntrs.py`、`inspire.py`，可新增只用于这4源的解析辅助模块，以及 `tests/test_new_connectors.py`。不改注册/主路由/依赖。
- 协调者：`requirements.txt`、`app/connectors/__init__.py`、`app/main.py`、`mcp_server.py`、`web/index.html`、`web/app.js`、`web/style.css`、接口/前端回归测试、README、已有使用手册与 `tools/mcp_e2e.py` 的源数量断言；更新断言为明确新增的14源，不删除原检索/引文断言，不创建重复说明。
- 现有 aggregator/merger/normalize/model、A06–A14、打包二进制不在本轮变更范围。

## 执行与检查
Execution Route：分离文件范围的独立实现并行，协调者整合；实现后先需求符合性审阅，后代码质量审阅，发现问题修复后复核。无需再次确认；付款/密钥配置/发布另需用户确认。
TDD Route：Mode off；Decision skipped；Strict authority not applicable；post-change regression。原测试和新增 MockTransport / ASGI / stdio 测试必须通过。
- 原测试命令（禁用无关宿主插件与缓存）：
  `python -B -c "import os; os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD']='1'; os.environ['PYTHONDONTWRITEBYTECODE']='1'; import pytest; raise SystemExit(pytest.main(['tests','-q','-p','no:cacheprovider']))"`
- Ruff 检查新增/变更文件，旧文件既有问题不得冒称本次引入或越界整改。
- `node --check web/app.js`；浏览器验证导入/导出、恶意文本安全、筛选/检索流程和14源显示（访问项目自己的实际地址，不是 DSH GUI，不另起替代 GUI）。
- 一次小样本公开接口验证，每源最多少量请求；失败记录 HTTP/网络事实，不使用验证码绕过、改变身份或凭据。
- 修改完成独立需求审阅与代码质量审阅；协调者复跑全部测试、检查 diff、确认原无关目录未变化。无部署、push、release。

## 风险和撤回
- 标准格式细节由真实 parser 与固定输入夹具测试；不接受未知数据当成功。
- 本地界面上传内容会到当前后端，云部署内容会出机；无第三方 API 自动增强。
- DOI 元数据重复与来源类型可能不一致：保守去重，OA 未知优于误报开放。
- 依赖只新增 BibTeX 解析必需库，无仓库代码自动执行。
- 撤回仅本轮新增模块、入口和依赖，不恢复/覆盖 `.learnings/` 或改写已有历史。

## 检查点
- [x] 确认范围、读现有协议、运行122项基线。
- [x] 题录核心与4源实现：初版完整隔离回归367 passed（10.60s）；后续需求及质量问题已修复并独立复核，最终完整回归394 passed（8.27s）。未提交、未推送、未部署；所有临时验收服务已停止。
- 实际uvicorn进程HTTP验证：BibTeX导入200，1记录；CSL-JSON导出200，题名与卷2/期3/页7--9一致。未编造缺失字段。
- 新增包bibtexparser1.4.4，元数据许可证LGPLv3 or BSD；选择作为外部BSD许可依赖，不内嵌其代码。没有修改系统浏览器插件或调用其不兼容控制保护。
- [x] Web/HTTP/MCP整合与文档；19项integration passed，4项JS事件回归passed。BrowserSkill能导航与只读观察14源，但sync遇CLI不支持--policy，已停session，不尝试绕过合作保护；图形交互未完成。生产Aggregator小样本HAL/OSTI/INSPIRE各1结果，NTRS官方API403。
- [x] 独立两阶段审阅、问题修复复核、完整回归、可行的实时小样本验证与本地代码交付；完整图形交互仍未验证，具体限制如下，不冒充全端到端验收。
- 需求审阅 round1 发现真实CNKI RefWorks常用小写 `vo` 被拒、无SP的 `OP` 页码被丢；题录原owner修复并加入真实导出夹具，LK详情链接一并按安全URL规则支持。既有测试不减弱。
- 需求审阅 round2 PASS（advisory）：独立reviewer原样结果 `118 passed in 5.34s` exit0，原CNKI最小复现经MCP/no-network三种输出回读均保留volume49/issue12/pages1106-1111+1117/LK。REQ-01、REQ-02已resolved。core最终99tests passed，来源143tests passed，各新增文件全Ruff passed。
- 前一完整回归 `383 passed in 7.85s` exit0；Node4passed。真实HTTP由 `tests/live_bibliography_acceptance.py` 显式调用：CNKI2->1/卷页保留/BibTeX与RIS回读/CSL字段/invalid422/unsafeURL/14sources all PASS。临时服务测试结束会停止，不持久部署。
- 独立quality-stage2初审需修4项：QC-01无效Unicode DOI导致500；QC-02同DOI非空主要字段冲突静默丢失；QC-03 RIS AU分号作者回读被拆；QC-04 INSPIRE已取得卷/文章号未保存。原成员续跑在修改前失败退出，经状态/文件快照核验无并行写者，lead认领待办task-1并修复，未越界改旧model/aggregator。
- QC修复后完整回归原样 `394 passed in 11.36s` exit0，新增模块及测试全Ruff passed，Node4passed。Unicode硬验证统一BibliographyError；主要字段冲突保留在extra且告警；RIS AU保持literal；INSPIRE同一出版条目真实卷期页保留，文章号进入note而非伪造页码，另存publication_info。定向独立复核PASS：QC01–04全部resolved，无剩余fix；独立原样结果 `11 passed in 2.34s`、`35 passed, 92 deselected in 4.48s`，exit0。另独立验证1MiB/500条精确边界及HTTP8MiB实际流式限额。仅advisory，不授权发布。
- 修复后最终真实HTTP验收：CNKI2->1、三导出回读、无效Unicode DOI三格式422、RIS机构名分号保持、unsafeURL拒绝及14源 all PASS；INSPIRE再做1条生产样本gravity，ID2917734，卷63/期24/页2484-2498真实保留，CSL类型article-journal。
