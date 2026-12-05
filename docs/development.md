# 开发与配置参考

[返回项目首页](../README.md) · [Docker 部署](docker-deployment.md) · [使用指南](user-guide.md)

本页保留原 README 中的详细配置、命令、接口与实验策略，供开发及高级使用。Docker 工作区的配置与原生仓库配置相互独立，容器维护请优先使用 Docker 文档。

## 原生 Python 运行

首次安装（推荐 Python 3.11）：

```bash
git clone https://github.com/1540251839/llm-wiki.git
cd llm-wiki
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
rw init
rw web --host 127.0.0.1 --port 8765
```

打开 <http://127.0.0.1:8765/>。停止按 Ctrl+C。后续启动或重启，在项目目录执行：

```bash
source .venv/bin/activate
rw web --host 127.0.0.1 --port 8765
```

默认仅监听本机，无公网登录或权限系统。配置及密钥只由服务端读取；设置页可以保存、删除本机 DeepSeek Key。健康检查的 configured 仅表示存在密钥，不表示网络或余额正常。连接测试会真实调用模型并可能收费。

## 模型与检索配置

原生配置位于工作目录的 [config.yaml](../config.yaml)，密钥放在本机 `.env` 或服务进程环境变量中，变量示例见 [.env.example](../.env.example)。回答、嵌入和重排分别配置，不会因为开启检索增强而自动切换 DeepSeek 回答模型。

| 用途 | 配置入口 | 启用方式 |
| --- | --- | --- |
| 抽取与回答 | `llm.provider`、`llm.base_url`、`llm.model` | 默认提供方为 DeepSeek；设置 `DEEPSEEK_API_KEY` 或在设置页保存 Key |
| 向量检索 | `retrieval.vector` | `config.yaml` 使用本机 BGE-M3（`provider: local`，无需密钥）；其他兼容 `/embeddings` 的服务设置 `EMBEDDING_API_KEY` |
| 模型重排 | `retrieval.rerank` | `config.yaml` 使用本机 BGE-Reranker-v2-M3；其他兼容 `/rerank` 的服务需要密钥时设置 `RERANK_API_KEY`；`provider: llm` 改用回答模型打分 |

### 本机 BGE 服务

[tools/bge_service.py](../tools/bge_service.py) 用 FlagEmbedding 加载两个模型，提供 `/v1/embeddings` 和 `/v1/rerank`，即上表两个客户端已经调用的接口。它在独立环境运行，主程序不依赖 torch：

```bash
python3 -m venv .venv-bge
.venv-bge/bin/pip install torch "FlagEmbedding>=1.3" fastapi uvicorn
.venv-bge/bin/python tools/bge_service.py --port 8766 --preload
```

首次运行会从 Hugging Face 下载两个模型，各约 2.3GB。已下载到本地时用 `--embedding-path` 和 `--rerank-path` 指向目录。服务启动后运行一次 `rw build`，为原文分块建立 BGE-M3 索引；之后问答只为问题生成向量。服务未运行时，问答退回关键词检索和未重排的顺序，检索过程里会写明 `vector_status: unavailable_fallback` 和 `rerank_error`。

修改配置或环境变量后重启服务。启用向量后，导入和 `rw build` 会为 Wiki 与原文小块生成嵌入并可能收费；问答只生成问题嵌入，不会自动补建整个资料库。启用重排后，问题与候选证据会发往重排服务。服务缺失或失败时降级使用可用检索信号；界面展示重排与回答降级，向量状态可在 API 返回的检索轨迹中查看。

默认检索参数：

| 参数 | 默认值 |
| --- | --- |
| 解析器 | `parser.backend: auto`（旧 PyMuPDF）；可显式使用 `pymupdf-layout` 试验版面增强 |
| 自适应父子分块 | 父块 4096 / 子块 384（子块重叠 76 字符），普通块基线为 512 / 80 |
| RRF 关键词 / 向量权重 | 0.3 / 0.7，排名常数 60，按有效通道归一化 |
| MMR 相关性系数 | 0.75，结合词项与原文区间去重 |
| 上下文扩展 | 父块开启，邻居默认关闭，单次扩展上限 2400 字符 |

这些参数是可调工程策略，未经真实科研问答基准证明为最优值。配置键、重排接口约定和向量缓存规则见 [学术检索流水线](academic-rag.md#配置)。

系统提供 WeKnora 风格自适应分块、分块验证和父子块独立存储，并提供只读预览：
`rw chunk-preview /path/paper.pdf --backend pymupdf-layout --strategy auto`。
新 PDF 布局解析器必须显式选用，旧解析器身份和已经审核的原文位置不会自动变更。详见
[PDF 自适应分块实施说明](weknora-pdf-implementation.md)。

## 检索与问答

默认问答（`retrieval.evidence_strategy: A0`）只从论文原文取证。Wiki 页面、Claim、实体别名和图谱关系不参与检索和排序；Wiki 编译、知识图谱、研究笔记和增量更新照常工作。问答依次执行：查询理解（只用问题本身和所选论文题名）→ BM25 与 BGE-M3 向量召回，加权 RRF 融合 → 原件哈希、解析器身份与原文位置核验 → BGE-Reranker-v2-M3 重排、复合评分和 MMR → 同一篇论文内逐字重复的段落只保留一条 → 有界父块/邻居扩展并再次核验 → 上下文与引用组装 → 回答。不同论文中文字相同的段落仍是各自独立的证据。回答提示要求模型先判断哪些段落与问题有关，逐项回答问题，并把每个具体事实归到它出自的论文；每条证据标出论文、章节和页码。界面可展开检索过程和每条证据的排序依据；上下文预算不足时退回命中的子块，引用位置随实际使用的内容调整。

`qa.evidence_min_relevance` 可以按重排分数去掉低相关段落（至少保留 3 条），默认 0 即关闭：留出 QASPER 题上，BGE 分数低于 0.01 的返回段落里仍有 32 条含标注证据（共 71 条）。默认 A0 保持原文取证；对已绑定的整篇论文阅读任务，可使用原文分章节阅读路径，A2 仍可主动选用。四种原文检索方案的对照见[原文检索：BM25、BGE-M3 与重排](../benchmarks/results/original-retrieval-bge-20261130.md)。

- `GET /api/search`：独立 Wiki 检索，FTS/词法、图关系、可选向量融合；Docker 基础版默认关闭向量，仓库原生配置默认开启本地 BGE。
- `GET /api/source-search?q=术语&top_k=8`：独立原文检索，返回页码、字符区间及原文摘录。原件与解析定位必须匹配。
- `POST /api/ask` 和 `POST /api/ask/stream` 默认只检索原文片段；`evidence_strategy: A2` 同时检索受支持论断和原文片段，用同一批编号证据生成回答。`evidence_scope: wiki` 总是检索 Wiki 论断。
- 网页默认使用**智能科研问答**（`answer_policy: augmented`）。概念解释和研究建议可以使用通用学术知识。论文具体事实需能定位原文，回答中用编号标出。选择论文或要求“仅依据本库”会限制回答范围。
- **严格文献问答**（`grounded`）只根据本轮文献证据回答。两种方式均可选择 `evidence_scope` 为 `hybrid`（按检索策略）、`wiki` 或 `raw`，还可在高级设置中指定检索策略。
- 智能模式逐项核对论文事实。缺引或归因不一致时，最多修订一轮，保留有支持的陈述，并提示哪些内容暂未确认。原文位置、审核状态和语义复核结果可在证据卡及核对明细中查看。
- 缺少本地依据的通用回答会标明来源性质。模型离线时可返回可核对的本地摘录。停止或断流会清除未完成的回答。保存研究笔记只记录正文和实际引用的证据快照。
- 在 `config.yaml` 的 `qa` 节中设置默认 `answer_policy`。智能模式的 `augmented_variant` 默认 B3，B4 增加原文筛选，B5 另用科研意图和 Wiki 页面组织候选。检索策略仍由 `retrieval.evidence_strategy` 控制。[十题在线对照与验收记录](../benchmarks/results/answer-policies-20261126.md)

### 论断复核与实验比较

升级已有资料库时，可先运行 `rw compile --dry-run --claim-report` 查看每篇论文旧论断的去向、触发原因和原文位置。确认后运行 `rw compile --claim-report` 应用复核并重建索引。局部补充保留已有论断和仍在使用的证据位置，资料详情会显示同一陈述的候选差异。

在「可溯源问答 → 高级检索设置」的检索策略中，可选仅原文检索（A0，默认）、并行检索（A2，Wiki 论断与原文）、论断排序（A3）、Wiki 引导原文（A4）或按缺失要点补查（A5）。API 的 `evidence_strategy` 对单次请求生效。A5 的检索过程会列出各论文的直接依据、背景材料和缺失项，最多补查一次。复现实验的方法和指标见[检索评测说明](../benchmarks/README.md)。

实验策略 A6「原文为主，Wiki 补充原文段落」先原样执行原文检索，再用 Wiki 页面的名称、别名和已定位论断的引文位置找出更多原文段落。两部分由同一个评分者打分后合并，返回的都是通过原件核验的原文段落，Claim 不参与排序。`retrieval.a6_preservation` 选择合并方式：`protect_top3`（默认）保留原文检索的前 3 条，`fuse` 全部按分数，`extend` 在原文结果后追加最多 `a6_extra` 条。`retrieval.a6_claim_anchors` 可设为 `located`（默认，含待审核但引文已定位的论断）、`supported` 或 `off`；待审核论断只提供位置，措辞不进入回答，状态也不改变。

将 `retrieval.rerank` 设为 `enabled: true` 和 `provider: llm`，会用已配置的回答模型代替 BGE 为候选段落打分。每个问题多一次模型请求（两套留出题上平均约 3,300 到 4,300 Token），候选段落会发送到该模型服务。回复不完整时退回未重排的顺序。深度科研分析的工具不使用这一项。

`qa.knowledge_route` 和 `qa.concise_facts` 是实验开关，默认关闭。前者让没有指定范围和策略的问题使用 A6，并对识别为精确事实的问题给出简短答案；后者对所有问题使用简短答案，用于评测。简短答案的用词和数字必须出现在所引原文里；Yes/No 只核对依据句真实存在，回答正文会注明这一判断未经独立核验。在两套留出题上的结果、失败案例和用量见[模型重排、A6 修复和简洁回答](../benchmarks/results/rerank-a6-concise-20261130.md)。

### 分块预览、解析增强与证据筛选

在「资料中心 → 详情 → 原文检索分块」可查看命中的子块及其父块、页码和字符范围，点击「核对精确片段」可读取对应原文。问答完成后展开「查看检索过程」，可按证据查看召回渠道、各渠道名次、上下文取舍与正文引用。

- `retrieval.diagnostics` 默认开启。分页只读接口为 `GET /api/documents/{source_id}/chunks?offset=0&limit=8`。
- 在问答页勾选「按研究要点筛选证据（本地）」可逐题试用。普通问答和 SSE 均接受 `"evidence_selection": true` 或 `false`。省略时沿用 `retrieval.evidence_selection`，默认为关闭。筛选在引用编号前完成，综合匹配词、研究要点、论文覆盖和重复片段，不增加模型请求。
- PDF 可选 Docling 结构预览。在运行服务的虚拟环境执行 `python -m pip install -e '.[docling]'`，在 `config.yaml` 中开启 `parser.docling.enabled`，重启后到 PDF 详情展开「PDF 结构与原文对齐」，按需生成。空的 `artifacts_path` 使用原生文字模式。填写已备好的本地 Docling 模型目录可请求版面、表格和公式处理。点击生成才执行转换，页面只为通过原件对齐的项提供引用定位。
- 结构接口为 `GET /api/documents/{source_id}/structure`（读取）及 `POST /api/documents/{source_id}/structure`（本机生成）。侧存文件位于 `data/docling_structure/`。既有资料可直接使用这些入口。

分阶段实测数据与复现命令见[解析、检索及图路径实验](../benchmarks/README.md)。

## 跨论文图路径检索实验

`POST /api/graph/retrieval` 提供独立、离线的候选证据检索。下例查找有原文支持的共享数据集关系。

```bash
curl -sS http://127.0.0.1:8765/api/graph/retrieval \
  -H 'Content-Type: application/json' \
  -d '{"question":"哪些论文在 Weibo 数据集上进行测试？","strategy":"paths","bridge_type":"dataset","entity":"Weibo","top_k":5}'
```

对照时可将 `strategy` 切换为 `baseline`（原文和 Wiki）或 `neighbors`（加入 Wiki 邻居）。`paths` 支持 `dataset` 和 `method`，使用两篇论文各自已审核并可定位的原文建立路径。可用 `source_ids` 限定范围。找不到双边证据时，`paths` 数组为空，`evidence` 仍可包含检索命中的原文。只有用户指定两篇论文的具体实验记录 `measurements` 时，接口才检查实验可比性。

## CLI 与任务 API

```bash
rw ingest /path/paper.pdf                         # 默认离线
rw ingest /path/paper.pdf --quality standard      # 主动完整深读
rw ingest /path/paper.pdf --quality high --resume  # 高质量，复用有效断点
rw ingest /path/paper.pdf --quality standard --fresh
rw parse /path/paper.pdf                         # 只输出解析/基础结构，不生成 Wiki
rw ask "这篇论文如何处理标签噪声？"
rw ask "这篇论文如何处理标签噪声？" --answer-policy grounded --evidence-scope wiki
rw ask "什么是 Transformer？" --answer-policy augmented
rw search "方法名称"
rw compile --dry-run
rw compile
rw build
rw jobs
rw reviews
rw synthesize "主题名称"                           # 主动模型调用
```

全局路径参数放在命令前：`rw --root /path/workspace web`。Web 导入、enrich、supplement 先持久化任务，再由单线程执行；mode、operation、focus、fresh、阶段进度及耗时可从任务接口读取。失败任务不会自动收费重跑。

`force_refresh=true` 需要网页明确确认；旧 `force=true` 保持完整重算语义。普通 retry 复用断点。删除移到项目回收区并移除来源相关索引，原件目录之外的文件不会删除。

## 已有资料库升级

停止运行中的服务并备份工作目录，保留 `raw/`、`wiki/`、`data/`、`config.yaml` 与本机密钥。更新代码后，在原工作目录执行：

```bash
source .venv/bin/activate
python -m pip install -e '.[dev]'
rw build
rw web --host 127.0.0.1 --port 8765
```

`rw build` 增补旧数据库字段、识别过期分块并重建检索索引，不重新调用回答模型抽取论文；启用向量时会同步嵌入索引并可能收费。升级分块不需要 `--fresh`，原件、抽取缓存、审核和个人笔记继续保留。

若提示已编译知识层过期，在重新启动服务前运行 `rw compile --dry-run` 检查，再运行 `rw compile` 从缓存重编译并更新索引。解析器缺失或版本变化造成的引用失效，需要恢复原解析器或完整重新抽取，单纯重建索引不能修复历史引用。

## 存储与安全

`raw/papers/` 为哈希原件，`data/extractions/` 为最终结构化缓存，`data/claims/` 为论断与审核，`data/ingest_checkpoints/` 为成功块和拆分计划，`data/syntheses/` 和 `data/synthesis_checkpoints/` 为主动跨论文综合结果及断点。按实体确认的知识点及版本记录位于 `data/knowledge_points/`。SQLite 保存资料、任务、原文片段、页面证据与索引。

原件、Wiki、运行缓存、日志、私有密钥均不应加入 Git。已有 Git 历史中的文件不会因忽略规则而从历史消失。调用抽取、回答、嵌入或重排模型时，对应正文、问题或证据会发送到配置的提供方。

## 当前边界与扩展方向

- 图片目前保存 PDF xref、DOCX 内嵌成员等逻辑引用；没有图片导出、OCR 或图片描述生成。扫描件需先获得可用文字层。
- 解析器通过可信应用代码注册，不接受网页提交可执行插件。默认内置 PyMuPDF、Office XML 和文本解析器。
- 向量后端为 SQLite 本地精确扫描，计算量随资料库增长；大规模部署需要独立检索后端与性能评估。
- Wiki 页面链接与科研实体关系分别服务导航和证据浏览；尚未实现 Neo4j、多跳推理或 WeKnora 的完整 Map-Reduce 调度。
- 精确出处、supported 状态和高重排分数都不能替代科学事实核验。现有语境和数值一致性检查属于保守验证，不是完整语义蕴含或通用数值推理证明。

系统的解析和检索模块参考 [Tencent/WeKnora](https://github.com/Tencent/WeKnora) 的解析边界、结构分块和检索流水线，在现有 Python/FastAPI/SQLite 架构中实现；未引入其整套 Go/Python 服务依赖。固定提交源码和实现差异见 [借鉴来源与差异](academic-rag.md#借鉴来源与差异)。

## 验证

JavaScript 语法检查及前端回归测试需要 Node.js 18+；仅运行 Python 后端不要求 Node。

```bash
python -m pytest -q
node --check researchwiki/web/static/app.js
git diff --check
```

自动测试使用临时资料和模拟模型，Docker CI 另实际构建并运行基础服务、验证持久化及备份恢复，不调用收费 API；覆盖解析器切换、旧索引迁移、重排故障降级、父块扩展、引用裁剪、实体治理和前端交互。测试通过不等于已经证明真实科研问答准确率提高。

相关文档：[学术检索流水线](academic-rag.md) · [数据流](data-flow.md) · [架构](architecture.md) · [ResearchWiki 与 RAG 的区别](deepseek-and-rag-report.md)。
