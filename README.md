# 学术元搜索 (Academic Metasearch)

一个在本地运行的学术元搜索引擎：在一个界面里检索，后端并发查询多个公开学术数据源，去重归并后统一返回。

> 本版本只接**公开学术 API**。不包含任何付费墙站点抓取。全文获取通过 DOI / 原文链接跳转到合法来源。

## 当前能力

| 数据源 | 覆盖 | 需要 key | 实测状态 |
|--------|------|----------|----------|
| OpenAlex | 论文、作者、机构（2.5 亿+ 实体） | 可选 | ✅ 稳定 |
| Crossref | DOI 元数据、出版社、引文 | 否 | ✅ 稳定 |
| DataCite | **数据集 / 数据论文**（Zenodo、Dryad、figshare 等） | 否 | ✅ 稳定（偏慢） |
| arXiv | 预印本，全文开放 | 否 | ✅ 稳定 |
| Europe PMC | 生医文献，部分开放全文 | 否 | ✅ 稳定（偶慢） |
| DOAJ | 开放获取期刊 | 否 | ✅ 稳定 |
| OpenAIRE | 欧盟开放科学聚合 | 否 | ✅ 可用（15~30s，已放宽超时） |
| Semantic Scholar | 摘要/引用网络 | 建议 | ⚠️ 无 key 时限流 429 |
| Zenodo | 通用数据仓储 | 否 | ❌ 本机网络不可达 |
| OpenReview | ML/CS 会议论文（ICLR/NeurIPS 等） | 否 | ✅ 可用（只取带标题的，见下） |
| HAL | 法国开放仓储、论文、学位论文 | 否 | 新增，验证结果见下 |
| OSTI | 能源、材料、核科学、技术报告 | 否 | 新增，验证结果见下 |
| NASA NTRS | 航空航天工程与技术报告 | 否 | 新增，验证结果见下 |
| INSPIRE HEP | 高能物理文献 | 否 | 新增，验证结果见下 |
| DBLP | 计算机科学正式版文献（期刊/会议） | 否 | ⚠️ 本机被 Anubis 反爬拦截，优雅失败不绕过 |
| PubMed | 生医文献（NCBI eutils），PMC 开放全文 | 可选 | ✅ 真实联调通过 |

表中原有源的状态是历史记录，不保证当前网络可用；新源的当次联调结论见文末。每源返回条数及 `total` 都只代表本次结果，不能当作全库覆盖。技术报告/预印本仍显示在论文类别，具体源类型保存在 `extra`，不是专利。

功能：
- **流式返回（SSE）**：哪个源先回来就先展示，首个结果通常 1~2s 内出现
- **Unpaywall 开放获取标注**：自动判断每篇有无合法免费全文，并补全 PDF 链接
- 多源并发检索，单源失败/超时不影响整体（超时按源可单独配置）
- 三级去重：DOI 优先 → 归一标题+首作者+年份 → 标题模糊兜底（0.92 阈值，装了 `rapidfuzz` 自动加速）；共享 arXiv/PMID/OpenAlex id 的记录用并查集跨桶合并；「综述/review/survey」尾缀不再直接剥掉，只有标题其余部分相同且首作者姓或年份佐证时才视为同一篇的综述变体
- arXiv 查询按「词」做字面匹配（不解释 AND/OR/括号等 Lucene 语法），避免用户输入改变检索语义或触发 400
- 流式场景下支持**增量去重**（后到的源能并入已有结果，来源标签自动累积）
- 多源共现加成排序，结果标注来源标签
- 类型过滤（论文/数据集）、开放获取过滤、按年份排序
- 数据源可逐个开关
- 每条结果生成「知网检索 / 学校入口 / DOI」跳转链接（只生成外链，不抓取）
- **学校图书馆资源面板**：拉取本校电子资源导航站（超星 ersp）的已购数据库清单，名称过滤 + 标签筛选 + 一键直达（只读公开接口，不代登录）
- **本地题录导入与保守去重**：BibTeX、RIS、知网常见 EndNote（% 标签）/ RefWorks 格式
- **引用导出**：BibTeX、RIS、CSL-JSON；缺失字段不编造，可导出当前筛选结果
- **校内知网检索面板**：校园网内对知网做一次主题检索（第 1 页 ≤20 条）；校外自动降级为 CARSI/知网检索页跳转，不代登录、不绕过验证
- **引文滚雪球**：引文面板一键把被引/参考文献并入主结果（DOI/OpenAlex id 去重），并入的卡片可继续点「引用关系」扩下一跳
- **检索历史与新论文对比**：每次检索自动记录查询词/参数/标识符集合（本机 `data/history.json`，最多 50 条，不入库）；「重跑对比」用相同参数重查并把新出现的论文标「新增」，支持「只看新增」过滤
- **可选 AI 相关度评分**：配置 OpenAI 兼容接口后出现评分按钮，对当前结果前 20 条打 0-10 分并给中文理由（悬停徽章可见）；默认关闭，密钥只进请求头
- **合并审计与作品级去重**：每条结果保留 `members` 成员明细（同源多版本不再互相覆盖 ID）、`merge_rule`（同键精确/共享标识符/标题模糊/综述变体/作品级）与相似度；卡片「合并 N 条」徽章悬停可见明细。去重策略可选 `strict`（默认）/ `work`（作品级：归一标题完全相同+首作者姓+年份才跨 DOI 合并，带通用/短标题护栏）；DataCite `relatedIdentifiers`、Zenodo `conceptdoi` 采集为辅助证据
- **检索证据包**：每次真实检索保存 `data/runs/<run_id>/`（原始记录、最终结果、各源状态、去重分组、清单、日志），保留最近 20 次；状态栏「导出证据包」一键下载 ZIP，清单同时记录原始/严格/作品级三种条目数，某源下次不可用也能用保存的原始记录离线重跑去重；历史条目关联 `run_id`
- **排序透明化与可选 RRF**：分数构成（基础相关度/多源加成/最终分/RRF 融合分/最佳源排名）写进 `extra` 并在卡片「评分」徽章悬停可见；并列按归一标题/DOI/id 固定顺序保证可复现；排序可选 `score`（默认）/ `rrf`（按各源原始排名的倒数排名融合，前端「多源融合(RRF)」选项）
- **Crossref 题录补全**：扩展卷/期/页/文章号与「网络首发年/卷期年」双年份，导出（BibTeX/RIS/CSL-JSON）自动拾取卷期页；卡片「刷新题录」按 DOI 用 Crossref 补全（`/api/crossref/refresh`）
- **数据源健康状态**：失败记录结构化 `http_status`/`error_class`/`attempts`；仅瞬态错误（429/503/超时/传输层）退避重试一次，403/DBLP 反爬不重试；内存健康表 `last_success_at` 经 `/api/health`、`/api/sources` 暴露，解释「为什么本次少一个成功源」而不伪造成功
- **缓存与导入一致性**：缓存键含去重策略、排序方法与工具版本，规则升级后不命中旧缓存；本地题录导入沿用刻意保守的去重（DOI 不同绝不合并、保留标点与完整作者列表），与检索合并层区分并在代码/文档写明

### 开放获取标注（Unpaywall）

对每条有 DOI 且尚未判定为开放的结果，向 Unpaywall 查询：
- `hybrid` / `bronze` / `gold` → 有免费全文，直接给出 PDF 链接
- `green` → 仓库版本可免费获取（可能是预印本）
- `closed` → 标记「需订阅」，不给假链接

配置真实邮箱（Unpaywall 要求）：
```bash
# Windows PowerShell
$env:UNPAYWALL_EMAIL="your@email.com"
# 或写进 .env 由启动脚本读取
```
未配置时用占位邮箱，请求仍可工作但可能被限流。

### OpenAlex 额度与可选 API key

OpenAlex 支持匿名调用，但官方有日/秒级额度限制（额度政策可能调整，
以官方文档为准）。如果检索频繁或接入多人使用，建议申请 API key：

```powershell
# Windows PowerShell（写入 .env.bat 时同样用 set 语法）
$env:OPENALEX_API_KEY="your-key"
```

配置后 connector 与引文网络会自动带上 `api_key` 参数；不配置时行为不变。
未配置 key 时请保留 `METADATA_EMAIL`，以便进入 OpenAlex 的 polite pool。

### 知网与知乎的边界

- **知网（CNKI）**：本项目没有获得或接入通用知网检索授权接口，不爬取网页、绕过登录或下载付费全文。支持检索跳转，以及用户自行取得、按其权限允许使用的 EndNote / RefWorks / BibTeX / RIS 题录导入。学校订阅权限不自动授予批量采集或再分发权。
- **知乎**：已有官方数据开放平台，但属于社区内容，不是同行评审论文库。本轮未接入；若后续增加，将单独展示为扩展阅读，需要申请凭据并确认服务条款和额度。

### 学校图书馆资源面板（超星 ersp 导航）

`app/school_resources.py` 调用学校电子资源导航站（如皖西学院
`https://wxc.metaersp.cn/databaseList`）前端所用的同一组**公开接口**，
把学校已购 / 共享 / 试用数据库清单拉到本地，供前端「学校图书馆资源」
面板过滤与直达跳转：

- 接口匿名可用，无需登录、无需 key；请求签名复现自公开前端 JS
  （nonce + SHA256 链密钥流 + 循环移位，联调脚本见 `tools/probe_metaersp.py`）
- 清单用 `portalLdbguideList`（导航页渲染分类清单的接口，一次全量、
  稳定）。**不用** `getPortalDatabaseRecommendVo`：实测其分页集合每次
  请求都在变（随机推荐位），会静默漏资源
- 学校录入的裸域名 / `httpps://` 笔误按浏览器惯例补全为 https；
  伪协议、停用、无链接条目丢弃，不出假链接
- 机构信息缓存 24h，清单缓存 1h；并发请求共享一次拉取
- 配置：`SCHOOL_LIBRARY_URL=https://{code}.metaersp.cn/...` 自动推导，
  或显式 `SCHOOL_ERSP_BASE` + `SCHOOL_ERSP_CODE`；未配置则功能关闭
- API：`GET /api/school/resources?kw=&tag=`；边界与知网一致——
  只跳转，不代登录、不抓取数据库内容，全文获取依赖校园网 / WebVPN

### OpenReview 的已知限制

`/notes/search` 是全文搜索，返回结果混合了论文正文与**审稿意见**（后者无 title 字段）。
取主论文的 `/notes?id=` 接口需要人机验证（403），本项目**不做绕过**。
因此只保留带 title 的条目（实测 25 条原始结果中约 4 条是论文），属于补充源而非主力源。

## 快速开始

```bash
pip install -r requirements.txt
python run.py
```

浏览器打开 <http://127.0.0.1:8000>

## 项目结构

```
app/
  models.py          统一数据模型 PaperRecord / MergedRecord
  normalize.py       字段规范化、DOI 规范化、去重键计算
  merger.py          去重合并 + 排序（多源共现加成）
  aggregator.py      并发扇出、超时隔离、失败降级
  main.py            FastAPI 路由
  connectors/
    base.py          Connector 基类 + 注册表
    openalex.py      OpenAlex
    crossref.py      Crossref
    datacite.py      DataCite（数据集）
    arxiv.py         arXiv
    europepmc.py     Europe PMC
web/                 前端（原生 HTML/CSS/JS，无需构建）
run.py               启动入口
```

## 新增一个数据源

只需两步，不动主流程：

```python
# app/connectors/yoursource.py
from ..models import PaperRecord
from .base import BaseConnector, register

@register
class YourConnector(BaseConnector):
    name = "yoursource"
    label = "你的数据源"

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        r = await self.client.get("https://api.example.com/search",
                                  params={"q": query, "n": limit})
        r.raise_for_status()
        return [PaperRecord(...) for i, item in enumerate(r.json()["items"], 1)]
```

然后在 `app/connectors/__init__.py` 里 import 一下即可。

## API

| 端点 | 说明 |
|------|------|
| `GET /api/search/stream?q=&limit=&sources=&oa=&dedup=&rank=` | **流式检索（SSE）**，前端默认使用；`dedup=strict\|work`、`rank=score\|rrf` |
| `GET /api/search?q=&limit=&sources=&dedup=&rank=` | 一次性检索（等所有源返回后统一输出），返回含 `run_id` |
| `GET /api/citations?id=&limit=` | **引文网络**（本文引用了谁 / 谁引用了本文） |
| `GET /api/oa/{doi}` | 查单个 DOI 的开放获取情况 |
| `GET /api/crossref/refresh?doi=` | 按 DOI 用 Crossref 刷新题录（卷期页/文章号/双年份） |
| `GET /api/runs` | 列出本机保存的检索证据包清单 |
| `GET /api/runs/{run_id}` | 查看某次检索的清单（原始/严格/作品级条目数等） |
| `GET /api/runs/{run_id}/zip` | 下载该次检索证据包 ZIP |
| `GET /api/sources` | 列出所有数据源（含 `last_success_at`） |
| `GET /api/health` | 健康检查（含 `source_health` 各源最近状态） |
| `POST /api/bibliography/import` | JSON `{text, format?}`，导入题录并保守去重 |
| `POST /api/bibliography/export` | JSON `{records, format?}`，生成引用文本 |

### 题录导入与引用导出

网页展开「导入本地题录 / 导出引用」，选择文件或粘贴文本，点击「导入并去重」。文件支持 UTF-8（含 BOM）和浏览器解码的 GB18030。导入成功会替换当前结果，不追加至正在运行的检索。
检索的 `done` 到达后即可导入；通过本地体积校验后，发起导入会中止旧检索流并使已缓冲的旧事件失效，迟到的 OA 快照不会覆盖题录。导入失败保留当时已显示的结果，但不恢复已中止的 OA 更新；需要补 OA 时重新检索。超限文本在发请求前拒绝，不中止原 OA 更新。

- 输入格式：`auto` / `bibtex` / `ris` / `endnote` / `refworks`。知网须选对应的标准题录导出，不支持 CAJ、PDF、HTML 或任意 GB/T 7714 纯文本。
- 单次最多 **500 条输入、1 MiB UTF-8 文本**；超限需分批，不静默截断。JSON 请求体总上限 8 MiB。导出同样最多 500 条。
- 导入结果：`format,input_count,total,duplicates,warnings,results`。警告说明损坏/缺字段；无法识别或全无效输入返回错误。
- 保守去重：同 DOI 合并；无 DOI 时仅完整题名、作者与年份一致才合并；不同 DOI 不合并。卷、期、页码等引用字段保存在 `extra.bibliography`，缺失的不联网补写。同 DOI 的非空题名、作者、年份等冲突保存在 `extra.bibliography.conflicts` 并告警；导出采用主值并提示冲突。
- INSPIRE 已提供的卷、期、页保留用于引用；文章号保存为 note，不假装是页码。多个出版条目保留在源元数据中，主引用不混用不同条目的卷期页。RIS 单个 AU 标签中的机构名分号保持原样；知网 EndNote/RefWorks 仍支持分号作者分隔。
- 导出格式：`bibtex` / `ris` / `csl-json`。返回 `format,content,media_type,extension,warnings`；网页下载当前筛选的结果。不是 GB/T 7714 排版引擎，CSL-JSON 可交给 Zotero 等引用管理工具按目标样式排版。
- **隐私**：文件内容上传到你当前访问的后端。本地启动时留在本机；远程部署则会上传到该服务器。导入/导出不调用学术 API、Unpaywall 或读取任意服务器路径，不主动写入历史/文件。服务器或宿主的外部日志政策仍由部署者负责。
- 导入链接不代表免费全文，OA 始终先标未知；只有检索/明确执行 OA 增强才会查询上游服务。
- MCP 新工具要重启 MCP 子进程并刷新客户端工具清单；现有搜索、引文和 OA 工具签名不变。新源变量占位未实现，不能仅设置未支持的密钥变量就自动开启来源。

Python 示例（在项目根目录运行）：
```python
from pathlib import Path
from app.bibliography import import_bibliography, export_bibliography

# 文件读取由调用者明确执行；核心函数只处理内容。
result = import_bibliography(Path("references.ris").read_text(encoding="utf-8"))
print(result["total"], result["warnings"])
output = export_bibliography(result["results"], "bibtex")
Path("references.bib").write_text(output["content"], encoding="utf-8")
```

### SSE 事件协议

| 事件 | 说明 |
|------|------|
| `source` | 某个源完成（含成功/失败、条数、耗时） |
| `partial` | 结果增量更新（含当前全部结果的快照） |
| `oa` | 在 `done` 之后补充开放获取标注（标注条数、免费全文篇数、增强后的结果快照） |
| `done` | 各源检索结束（基础结果 + 各源统计），不代表 SSE 已关闭 |
| `error` | 整体异常 |

## 引文网络

结果卡片上的「引用关系」按钮，追两个方向：

- **被引 · 谁引用了本文** → 找最新进展（关键词搜不到的新论文，因为未必用你搜的词）
- **引用 · 本文引用了谁** → 找奠基文献（按被引数排序，高被引的多半是经典）

数据全部来自 OpenAlex 官方 API；支持匿名调用，额度有限，
可通过 `OPENALEX_API_KEY` 提升额度（可选）。

支持的标识符（后端自动解析）：

| 输入 | 示例 |
|------|------|
| OpenAlex work id | `W2582566895` |
| DOI | `10.2136/vzj2016.10.0105` |
| arXiv ID | `2401.00001` 或 `arXiv:2401.00001` |
| OpenAlex URL | `https://openalex.org/W2582566895` |

```bash
curl "http://127.0.0.1:8000/api/citations?id=10.2136/vzj2016.10.0105&limit=25"
```

**滚雪球（多跳扩展）**：引文面板底部的「滚雪球」按钮把被引/参考文献并入主结果列表，
按 DOI 与 OpenAlex id 去重；并入的卡片自带「引用关系」按钮，可以一路扩下去。
数据仍全部来自 OpenAlex，不引入新的抓取行为。

## 校内知网检索（需校园网）

`/api/campus/search?q=...&limit=20` 与首页「校内知网检索」面板：

- 只在校园网出口 IP（机构授权）内有效；只取第 1 页、最多 20 条，不翻页、不并发、不自动重试
- 知网风控按 TLS 指纹/JS 环境识别程序请求，**校园网内也可能被滑块验证拦截**；第一步请求遇验证页立即停止（不发第二步），返回 `ok=false` 与 CARSI/知网检索页/学校图书馆跳转链接，由用户在自己的浏览器里完成验证与检索（2026-12-16 校园网实测确认）
- 会话 Cookie 只存在于单次调用的内存中；检索与下载分离（下载仅 MCP 侧 `campus_download`，Web 面板不提供）

## 检索历史与新论文对比

- 存储：本机 `data/history.json`（已 gitignore），原子写入，最多 50 条；同查询同参数只刷新不重复
- 每条记录查询词、参数（每源条数/排序/过滤/源开关）与结果的 DOI/OpenAlex id 集合（各 ≤500）
- 「重跑对比」恢复参数重新检索，上次没见过的论文标「新增」；工具栏出现「只看新增」过滤
- API：`GET/POST/DELETE /api/history`、`DELETE /api/history/{id}`；无任何云端同步

## 可选 AI 相关度评分

默认关闭。配置三个环境变量后首页出现「AI 相关度评分」按钮：

```bat
set AI_API_BASE=http://127.0.0.1:8000/v1
set AI_API_KEY=你的密钥
set AI_MODEL=模型名
```

- 兼容任何 OpenAI 格式 `/chat/completions` 服务（本地反代、官方接口均可）
- 只发送标题/摘要/年份/来源等公开元数据（前 20 条），不发送凭据或本地文件
- 密钥只进请求头；错误信息经脱敏；`GET /api/ai/config` 只返回 enabled 与模型名

## 作为 MCP Server 接入 AI 助手（DSH / Claude 等）

仓库自带 `mcp_server.py`（stdio MCP server），把检索/引文/OA 查询
以工具形式暴露给支持 MCP 的 AI 客户端，进程内直连检索核心，
无需启动 HTTP 服务：

| 工具 | 说明 |
|------|------|
| `metasearch(q, limit, sources, oa)` | 多源并发检索 + 三级去重，`oa=true` 附 Unpaywall 标注 |
| `citations(id, limit)` | 引文网络（谁引用了它 / 它引用了谁） |
| `oa_lookup(doi)` | 单 DOI 开放获取查询 |
| `list_sources()` | 数据源清单 |
| `import_bibliography(text, format)` | 内容导入（不是文件路径），默认自动识别，不联网 |
| `export_bibliography(records, format)` | 引用导出，默认 BibTeX，不保存文件 |

DSH 中注册：MCP 连接器 → stdio → command `python`，
args 填 `mcp_server.py` 绝对路径，cwd 填项目目录。
注册示例中的 `<PROJECT_ROOT>` 需在本机替换；不要将个人绝对路径提交到仓库。
MCP 不读取 `.env.bat`，请在宿主环境中设置 `METADATA_EMAIL`（真实联系邮箱）、可选的 `S2_API_KEY` 和可选的 `OPENALEX_API_KEY`；不要把邮箱或密钥写入源码或提交记录。
默认邮箱 `noreply@example.com` 仅为占位符，不保证上游 API 接受，尤其使用 Unpaywall 前应配置真实邮箱。
浏览器版（启动.bat/exe）与 MCP 版可同时使用，互不影响。
协议层自测：`python tools/mcp_e2e.py`。

端口默认 8000。若被其他软件占用（如本机 RDE/Rte.exe 占用 8000），在
`.env.bat`（已由 .gitignore 排除）加一行 `set METASEARCH_PORT=8001` 即可，
启动脚本与两个停止入口（`stop.bat` / `停止.bat`）都会跟随该端口。脚本先加载 `.env.bat`，其中设置的值优先于调用环境；未设置时使用环境变量，再缺省为 8000。端口必须是 1–65535 的十进制整数，非法配置直接报错。
停止逻辑共用 `tools/stop_server.ps1`，只停止身份可确认属于当前项目的监听进程；相对 `python run.py` 启动的进程无法确定工作目录时会拒绝停止，请在其终端按 Ctrl+C。源码版脚本改用绝对入口路径，可从其他目录调用。
`python run.py` 本身不读取 `.env.bat`，使用当前环境中的 `METASEARCH_PORT` / `METASEARCH_HOST`。脚本浏览器入口目前固定本机 127.0.0.1，日常使用请保留默认监听地址。

## 工具脚本

### `tools/probe_oai.py` —— OAI-PMH 端点探测

OAI-PMH 是图书馆行业标准元数据协议。若学校图书馆开放此端点，可**合规地**
批量采集馆藏元数据，无需抓取网页。

```bash
python tools/probe_oai.py https://某校图书馆域名/
python tools/probe_oai.py https://某图书馆域名 --deep
```

**实测参考**：国内高校多数未开放 OAI-PMH 端点（常见路径可能返回
`410 Gone`），这是常态。如需馆藏接入，建议直接向图书馆/信息中心
咨询是否有机构仓储接口。

## 后续可做

- [x] 已接 Unpaywall，标注「哪些论文有合法免费全文」（启用前配置真实联系邮箱）
- [ ] Redis 缓存最近查询
- [x] 检索历史与新论文对比（本地 JSON 版，无用户态；收藏/数据库版仍可做）
- [ ] 本地建索引模式（定时同步，替代实时联邦查询）
- [ ] 学校馆藏对接（需先获得图书馆授权，见 README 下方说明）

## 本轮验证（2026-11-19）

通过生产 Aggregator，每源 1 条、检索词 `gravity`、不执行 OA 增强：

| 新源 | 当次事实 |
|---|---|
| HAL | 返回 1 条，ID `hal-02412702`，年份 2019 |
| OSTI | 返回 1 条，ID `2478743`，年份 2024 |
| INSPIRE | 返回 1 条，ID `2917734`，年份 2018；修复后再检同一样本，卷63/期24/页2484–2498保留至引用字段 |
| NASA NTRS | 官方 `POST /api/citations/search` 返回 HTTP 403，记录源失败，不影响其余三个；映射及故障隔离由离线固定夹具验证 |

官方依据：[HAL](https://api.archives-ouvertes.fr/docs/search)、[OSTI](https://www.osti.gov/api/v1/docs)、[INSPIRE](https://github.com/inspirehep/rest-api-doc)、[NASA 官方 OpenAPI 文档](https://sti.nasa.gov/docs/20221122_OpenAPI_Documentation.pdf)。NASA 文档声明 500 次/15 分钟，每次最多 100 条；实现每源每次仅请求一页，不全库抓取。

浏览器已验证页面加载和14源展示；当前 BrowserSkill CLI 不支持其工具注入的 `--policy` 参数，因此未宣称图形交互验收完成。导入/导出由实际 HTTP、stdio MCP 集成测试，以及执行前端真实事件处理器的 DOM 测试替身验证；DOM 测试不是完整浏览器测试。

离线测试已通过：Python **394 项**（保留原122项回归）、前端真实事件处理器 **4 项**。独立需求复核覆盖118项核心及HTTP/MCP测试，CNKI小写 `vo` 与OP-only范围页码也已纳入回归。代码质量审查的4项问题已修复并独立复核通过（11项定向测试、35项相关回归）；最后全库复跑394项通过（8.27s）。新增核心、连接器及其测试完整Ruff通过；旧文件仅检查受本轮影响的导入/语法规则，未声称原项目全规则无历史告警。

测试命令：
```bash
python -B -c "import os; os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD']='1'; os.environ['PYTHONDONTWRITEBYTECODE']='1'; import pytest; raise SystemExit(pytest.main(['tests','-q','-p','no:cacheprovider']))"
node --check web/app.js
node --test tests/test_web_bibliography.js
```

本轮未重打包旧 exe，未发布或推送；使用源码版启动并安装更新后的依赖。要在 MCP 中使用新增工具需重启服务和刷新客户端工具列表。

## 稳定性修复验证（2026-12-16）

- 修复题录导入后的旧 OA 快照覆盖；补充导入等待、失败、旧流结束、新搜索切换、AbortError、超限输入及正常 OA 更新回归。修复前新增测试中 3 项失败，修复后前端事件测试共 **13 项通过**，`node --check web/app.js` 通过。
- 两个停止入口共用严格端口/进程身份检查。新增 **54 项 Windows 隔离测试**，覆盖默认/自定义端口、配置优先级、其他工作目录、其他进程保护、PID 变化以及 Windows 驱动器/根相对路径拒绝。测试用函数 mock 和复制目录，不查询或停止真实服务。
- 最终全库命令（上方所列禁用宿主插件和缓存的 pytest 命令）**515 项通过，43.55 秒**；新增 `tests/test_stop_scripts.py` 全规则 Ruff 通过；`git -c core.whitespace=cr-at-eol diff --check` 通过，不修改 Git 配置。
- 本轮没有执行真实浏览器操作或真实端口启停验收，没有检测公开源连通性，没有重新打包、发布、推送或修改私有配置。已有旧 exe 不包含本轮源码修复。

## 缓存键版本化与真实联调验证（2026-12-17）

- 缓存键纳入工具版本号（`app.__version__`）：升级改动归一化/去重/排序规则后，旧缓存不再命中；`app/bibliography.py` 以 docstring 写明导入层保守去重与检索合并层的刻意差异（DOI 不同绝不合并、保留标点与完整作者列表、歧义保留分开并告警）。新增 `tests/test_cache_key.py` 4 项（去重策略/排序方法/版本号/OA 开关任一变化都产生不同键）。
- **修复 3 个实测发现的缺陷**：
  1. `/api/search` 首查响应 `run_id` 恒为空——`search()` 等待 singleflight 共享任务后漏复制 `run_id`（缓存命中路径才有）；已补传播并加 4 项回归（首查/缓存命中/并发共享/HTTP 响应）。
  2. 测试污染真实数据目录——早于证据包功能的测试直调真实检索路径，把夹具数据写进 `data/runs`；新增 `tests/conftest.py` autouse 夹具统一把 `RUNS_DIR`/`HISTORY_FILE` 隔离到临时目录，已清除 17 个污染目录。
  3. Crossref 标题未清洗 JATS 标签（`<sub>` 等）与排版换行，标签进入去重键与卡片显示；按摘要同一口径 `_strip_jats` 清洗，加 2 项回归。
- `tools/mcp_e2e.py` 两处过期修复：源数量断言从硬编码 14 改为随注册表动态比较；显式继承宿主环境（mcp 默认环境变量白名单会丢掉 `METADATA_EMAIL`，导致上游用占位邮箱）。
- 离线：全库 **673 项通过**（Python 3.12，禁用宿主插件）；前端 `node --check` 与真实事件处理器 **20 项通过**；改动文件 Ruff 全规则通过；`git -c core.whitespace=cr-at-eol diff --check` 通过。
- **真实联调（本机 127.0.0.1:8001，源码启动）**：健康检查/16 源清单；真实检索（crossref/openalex/arxiv）首查 3.16s、缓存命中 0.02s 且 run_id 一致；证据包清单/ZIP 下载（application/zip）；Crossref 刷新卷期页与双年份（实例 10.1088/1361-6528/abc8b2：32/8/085201，2020 首发/2021 卷期）；题录导入保守去重（3 入 2 出、同 DOI 合并、同标题不同 DOI 保留）与 RIS 导出；SSE 事件序列 source→partial→done→oa 且 done 带 run_id；MCP stdio 端到端全 PASS（握手/8 工具/metasearch 31 条/citations/16 源）；停止脚本对绝对路径启动的进程正常识别停止、对相对路径启动按设计拒绝。
- 上游当次状态：NASA NTRS 403、Semantic Scholar 无 key 429（重试一次后仍 429），均按设计优雅失败不绕过；其余源 200。版本号未变更（0.1.4），缓存键版本机制在下次升级时自动生效。未重打包 exe。

## 合规边界

1. 仅索引公开元数据与摘要，不做订阅全文的本地分发。
2. 遵循各 API 限流礼仪（User-Agent 带联系方式、合理并发）。
3. 不要用爬虫替代官方 API（反爬、条款、稳定性三重问题）。
4. 学校订阅不自动授予程序化检索/下载权。本软件未接入知网/IEEE 授权接口，不抓取订阅网页；仅支持跳转和用户合法取得的题录导入。
5. 若将来接入学校馆藏系统，**先与图书馆书面确认**。
