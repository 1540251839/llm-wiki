# 学术检索流水线

ResearchWiki 的问答使用同一条证据流水线：查询理解 → 关键词与可选向量召回 → 来源与位置核验 → 重排与多样性选择 → 有界父块/邻居扩展 → 统一上下文与引用 → 回答。新增排名层不会修改 Claim 的审核结果，也不会把原文片段或模型解读升级为已支持论断。

## 解析接口与两种分块预算

`researchwiki.parsing.registry.ParserAdapter` 定义解析器名称、版本、支持后缀和 `parse(Path) -> ParsedDocument`。内置 `pymupdf`、`office-xml`、`text`，`parser.backend: auto` 根据格式选择。新的适配器通过可信应用代码注册；网页上传不能提交执行代码。已有 `pymupdf` 配置继续允许文本和 DOCX 自动选用对应内置解析器。

解析结果保留不可变的 `pages[].text`、精确区间 `blocks`、`parser_id` 与 `parser_version`。结构化 `markdown`、`assets` 和 `enhancements` 是独立侧车；标题上下文不会拼到原文切片。PDF xref、DOCX 内嵌成员提供逻辑图片引用，当前不导出图片文件、不新增图片渲染端点，不运行 OCR 或图片描述模型。新解析器必须遵守原页/结构块位置合同，否则拒绝索引。

检索分块在本分支显式设为 `strategy: auto`；普通基线 `max_chars: 512`、`overlap_chars: 80`，父子模式 `parent_chars: 4096`、`child_chars: 384`（子块重叠派生为 76）。新增文档画像与 Heading → Heuristic → Legacy 候选链，每一层输出经 Validator 校验，失败才回退。当前仍按页处理，以维持原始 PDF 页内字符定位；父块与子块是各自的原文切片，标题面包屑作为独立字段存储并参与嵌入，不会混入原文证据。详细差异见 [PDF 自适应分块实施说明](weknora-pdf-implementation.md)。

这些是检索预算；完整深读仍使用独立的约 12,000 字符抽取块和已有成功块断点。小块不替代完整论文解读，也不会因为父块更长就删除其余正文。

原文索引记录解析器、分块版本和配置身份。旧表安全增加字段，`rw build` 会识别旧分块并重新建立原文索引；原件、抽取缓存、Claim 审核和个人笔记继续保留。更换解析器必须重建索引；历史引用依其记录的解析器/版本核验，不能套用新的偏移。新抽取缓存、Claim 证据和成功块断点均绑定解析器名称与版本；修改全局解析配置不会自动改写已有 Claim。原解析器不可用或版本变化时，需要完整重新抽取，旧人工审批不能跨解析身份直接继承。

## 查询和两类证据

查询理解默认在本机执行：分解中英文词项、展开有限科研术语别名、识别问题明确点名的完整论文标题。完整标题形成来源限制；短缩写不会自动限制到某篇论文。Wiki 和原文召回、向量候选以及最后进入上下文的来源都遵守该限制。

- `supported_claim`：已发布 Wiki 中审核状态为 supported 的具体论断，仍需验证当前原件哈希及其精确引文。
- `raw_excerpt`：当前原件的精确字符切片，具有页码、位置和来源哈希，但不声称已经过论断审核。

同一论断在多页出现时按 `wiki:<source_hash>:<claim_id>` 去重；原文按 `raw:<source_hash>:<page>:<start>:<end>` 区分。SQLite 自增行号不会成为原文引用编号。个人笔记和待审核模型解读不会成为事实问答证据。

## 加权排名融合

Wiki 关键词路包含标题/正文加权词法和 SQLite FTS/BM25，两路共享关键词权重，避免一次关键词命中取得两份完整票数；原文关键词路来自独立全文索引。显式启用向量后，Wiki 和原文子块都能语义召回。问题只产生一次查询嵌入，供两类索引复用。

每个独立列表中的同一对象只保留首次名次，采用 `sum(weight / (rank_constant + rank))`。默认关键词总权重 0.3、向量权重 0.7、常数 60；Wiki 一跳链接邻居另有 0.05 的补召回权重。归一化除以本次有结果的各路最大可得分之和，禁用或失败的通道不计入分母。结果同时保留原始 `hybrid_score`、`normalized_retrieval_score`、各信号名次和分数，后者不代表答案正确率。

嵌入服务的网络请求与主线程的 SQLite 词法检索重叠执行。工作线程只接收问题和服务配置，不共享数据库连接；SQLite 查询仍在创建连接的线程完成。默认向量与远程重排均关闭，检索在本机完成；回答模型使用独立的服务配置。

## 可选重排和去重

`retrieval.rerank.enabled` 默认为 false。只有显式开启并提供 `base_url`、`model` 时才请求 `/rerank`；密钥可用服务端环境变量 `RERANK_API_KEY`。请求是 `{model, query, documents, top_n, return_documents:false}`，响应应含每个输入对象的 `{index, relevance_score}`，分数范围为 0 到 1。重复、缺失、越界索引或非有限分数均导致本次重排降级。请求默认 15 秒、最多 40 个候选，不自动重试；异常正文不会写入用户结果。

重排可用时，默认复合分为 `0.6 × rerank + 0.3 × retrieval + 0.1 × source_locator`。`source_locator` 只表达来源位置完整性，不表达研究结论真实性；重排不可用时重新归一化剩余权重。仅通过证据核验的 supported Claim 获得默认 0.05 的 Wiki 加分，配置范围为 0 到 0.2，最终分数封顶为 1。权重是可调工程参数，没有声称它们是科研问答的实验最优配置。

选择 Top-K 时使用 MMR，默认相关性系数 0.75。重复度由词项 Jaccard 和同一来源原文区间的重叠组成；这是可解释的词法/位置去重，不是语义等价判定。不同来源的词法重复惩罚减半，保留独立论文报告相似发现的价值。同文献不同证据仍保留独立身份；有空间且两类证据均可用时保留论断与原文覆盖。

## 检索小块与回答上下文

先对小块排名，再扩展命中的父块；邻居扩展默认关闭。父块和邻居都必须来自同一页，并重新通过哈希、解析器身份及精确字符切片核验。默认扩展上限为 2400 字符，相同扩展范围合并为一个引用对象；不会为满足窗口长度合并不同论文或猜测跨页位置。

扩展结果保留 `matched_child` 的原始命中内容和位置。父上下文始终维持 `raw_excerpt` 身份；上下文预算不足时可退回命中子块，避免截掉真正相关的句子。输出的 `expansion`、`ranking_details` 用于解释检索过程，不改变事实审核状态。

## 配置

以下为可调的检索相关配置。排名参数有数值上限与无效值回退；无效的分块尺寸会被拒绝，避免静默改变索引合同。

```yaml
retrieval:
  chunking:
    max_chars: 512
    overlap_chars: 80
    parent_chars: 4096
    child_chars: 384
    strategy: auto
  fusion:
    rank_constant: 60
    keyword_weight: 0.3
    vector_weight: 0.7
    graph_weight: 0.05
  rerank:
    enabled: false
    base_url: ""
    model: ""
    timeout_seconds: 15
    max_candidates: 40
  ranking:
    rerank_weight: 0.6
    retrieval_weight: 0.3
    source_weight: 0.1
    wiki_boost: 0.05
    mmr_lambda: 0.75
  expansion:
    parent: true
    neighbors: 0
    max_chars: 2400
  vector:
    enabled: false
    include_sources: true
    provider: openai
    model: text-embedding-3-small
    base_url: https://api.openai.com/v1
    timeout_seconds: 60
```

原文向量索引默认以最多 16 个子块、约 32000 字符为一个请求批次；成功批次原子保存，失败后再次同步复用已完成批次，不自动重试或收费重跑成功内容。

向量开启后，导入与 `rw build` 的显式索引同步会调用配置的嵌入服务并可能收费；普通问答只嵌入问题，不会偷偷生成整个库的向量。向量密钥可通过 `EMBEDDING_API_KEY` 配置。现有服务端密钥读取规则也支持对应提供方的环境变量。回答模型与嵌入/重排模型是独立配置，不因启用检索增强而更改 DeepSeek 回答模型。

Wiki 向量及 `source_embeddings` 缓存以提供方、端点、模型和内容身份区分；原文还绑定解析器与分块版本。内容或身份变化使缓存失效。旧版本不兼容的向量需要显式重新索引；查询会降级为关键词召回。删除原文会删除对应原文向量缓存，已删除或哈希失效的来源不得再次参与回答。

这是 SQLite 中的本地精确向量扫描，不是 ANN 索引。原文扫描流式读取并只在内存保留有界 Top-K，计算量仍随索引大小增长；大规模服务部署需要独立向量检索后端和相应性能评估。

## 可观察性与验证范围

`retrieve_hybrid(..., on_stage=callback)` 发出 `query_understanding`、`parallel_retrieval`、`evidence_validation`、`rerank`、`context_expansion` 状态。阶段信息只包含计数、配置状态等运行元数据，不包含论文正文、问题文本、路径或密钥。普通问答与 SSE 使用相同检索逻辑。

回归测试覆盖可控的语义召回、单次查询嵌入、服务故障降级、排名融合、MMR、重排响应验证、失效索引、限定论文范围、来源删除和父块定位。测试使用临时文本与假服务，不调用付费接口。这验证的是检索与证据合同，没有证明真实模型问答准确率提高，也不代替逐句科学事实核验。

## Wiki 与图谱的边界

现有全文分块抽取、实体身份合并、统一 Wiki 编译和链接重建承担知识整理流程；Paper、Method、Dataset、Topic 页面继续使用专用模板。跨论文综合保持显式触发和待审核状态，不因引入排名层而自动发布事实。

Wiki 页面链接图用于导航；科研实体/用途关系图根据论文、实体及受支持原文生成。`supported` 表示陈述受到对应原文支持，不保证论文结果在现实中为真。用途关系新增保守词法门槛：拦截常见否定、失败、未来计划和条件陈述，保留“提及”关系，并处理 PDF 软换行中的否定范围。该门槛不等于完整的语义判断，复杂陈述仍需人工复核。本轮未引入 Neo4j、多跳推理或自动语义事实裁决。

## 借鉴来源与差异

参考 Tencent/WeKnora 的固定提交 [`22a331a2eac6d9ca367cd2fd2cf295cf42c4526e`](https://github.com/Tencent/WeKnora/tree/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e)，将接口和算法思想实现为现有 Python/SQLite 模块。

- [解析器统一边界](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/infrastructure/docparser/doc.go)：该版本也支持 Go 进程内解析，核心是统一结果接口，而非固定的 Python/Go 语言分工。
- [结构化分块与父子块](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/infrastructure/chunker/strategy.go)：单层尺寸/重叠 512/80 与父/子尺寸 4096/384 是不同默认配置，后者的子块重叠取子块尺寸的五分之一。该提交实际将空策略映射为 `legacy`，显式 `auto` 才运行文档特征判断；不能把注释里的自动选择描述当作所有历史配置的行为。本项目选择 512/80 检索子块和 1600 父块，保留较小的本地上下文预算。
- [加权 RRF](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/application/service/knowledgebase_search_fusion.go)、[复合重排](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/reranking/rerank.go)、[MMR](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/reranking/mmr.go)：使用可配置排名融合和词法多样性选择；权重与排名不充当事实可信度。
- [Wiki Boost](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/application/service/chat_pipeline/wiki_boost.go)：WeKnora 在目标包含 Wiki 知识库时，对 `wiki_page` 候选分数乘以 1.3；这一步不检查科研 Claim 的支持关系。本项目采用核验后的 Claim 小幅加分。WeKnora 的 MMR 默认系数为 0.7，本项目为 0.75；其复合分中的来源项是来源类型权重，本项目则是原文位置完整性，两者都不能解释为科学可信度。
- [Wiki 多阶段生成](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/application/service/wiki_ingest_batch.go)、[实体图检索](https://github.com/Tencent/WeKnora/blob/22a331a2eac6d9ca367cd2fd2cf295cf42c4526e/internal/application/repository/retriever/neo4j/graph_search.go)：借鉴知识生产与检索分层；ResearchWiki 继续优先采用来源版本、原文引用和审核门槛，不把成功生成 Wiki 或图邻接关系当作已经证明的科学事实。

该版本 WeKnora 的 Wiki 流程先确定页面候选，再并行生成摘要和分块引用，按页面标识归并，最后重建链接与索引；Wiki 页面间的入链/出链与 Neo4j 实体检索是两套结构。本轮保留 ResearchWiki 现有的全文分块抽取和审核后编译，没有移植 WeKnora 的整套 Map-Reduce 调度或服务部署依赖。
