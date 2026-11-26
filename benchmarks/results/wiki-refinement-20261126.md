# Wiki 知识综合验收 · 2026-11-26

以 main 的 `757966e` 为基线，使用现有资料库与配置的 DeepSeek（`deepseek-flash`），温度为 0。开发案例为 Bi-GCN 和 Inconsistency Matters，留出案例为 HateCheck。三篇论文均使用原有深读结果。此次比较的是 Wiki 写作与归因，未重新抽取论文。

## 结果

人工对三个版本的**总体可读性均给出 3/5**。人工评价没有显示优势。在线裁判在 Bi-GCN、HateCheck 上给出了较高的新版可读性评分。三篇的旧模板都已覆盖预设核心机制。可明确观察的改进在于两篇开发论文减少重复，以及综合陈述能逐条定位原文。

A 取旧模板的研究问题、方法、贡献、结果及局限栏目。B 是综合初稿。C 取同一份 B 初稿，逐项核对后保留或修正引用。三版按同一套机制清单独立打分。第一轮评审可读到同一组候选原文，第二轮仅向裁判提供每个知识项实际引用的原句。

| 论文 | 版本 | 核心覆盖 | 机制解释正确 | 原文支持的事实 / 可检验事实 | 重复 / 可检验事实 | 错误归因 | 模型可读性 |
|---|---|---:|---:|---:|---:|---:|---:|
| Bi-GCN | A | 5/5 | 5/5 | 15/18 | 4/18 | 0/18 | 3/5 |
| | B | 5/5 | 5/5 | 20/22 | 2/22 | 0/22 | 4/5 |
| | C | 5/5 | 5/5 | 16/18 | 2/18 | 0/18 | 4/5 |
| Inconsistency Matters | A | 5/5 | 5/5 | 18/22 | 3/22 | 0/22 | 4/5 |
| | B | 5/5 | 5/5 | 20/22 | 2/22 | 0/22 | 4/5 |
| | C | 5/5 | 5/5 | 20/22 | 2/22 | 0/22 | 4/5 |
| HateCheck（留出） | A | 4/4 | 4/4 | 11/14 | 3/14 | 0/14 | 3/5 |
| | B | 4/4 | 4/4 | 27/29 | 3/29 | 0/29 | 4/5 |
| | C | 4/4 | 4/4 | 27/29 | 3/29 | 0/29 | 4/5 |

第二轮以完整知识项为单位，和上表的事实拆分口径不同。A 的模板正文缺少逐项绑定的精确引用，故该项记为不适用。

| 论文 | B 实际引文支持 | C 实际引文支持 | B 生成调用 / tokens | C 含初稿的调用 / tokens |
|---|---:|---:|---:|---:|
| Bi-GCN | 18/18 | 17/17 | 1 / 6,883 | 4 / 11,452 |
| Inconsistency Matters | 11/12 | 10/10 | 1 / 6,833 | 3 / 10,818 |
| HateCheck | 30/30 | 28/29 | 1 / 7,605 | 5 / 13,474 |
| 合计 | 59/60 | 55/56 | 3 / 21,321 | 12 / 35,744 |

A 读取已有模板的新增调用为 0；上表的 B、C 成本不重复累计。实验用的引文复评另用了 20 次调用、21,118 tokens。三版的整篇评分独立于生成，未纳入生成成本。HateCheck 第 18 项的复评标签为证据不足，其理由却认为将 *slurs* 译为“侮辱词”合理。统计保留了评分器的原始标签。裁判与写作器使用同一供应商；只有三个案例，这些数字不能证明人工可读性或来源支持率普遍上升。

## 页面实际变化

| 页面 | 基线内容 | 新版可核对内容 |
|---|---|---|
| Bi-GCN | 研究问题与方法段多次介绍传播方向 | 将图构建、双向传播、根节点增强等分别组织。图构建项可定位到第 4 页字符 303–418、419–564。 |
| Inconsistency Matters | 多个抽取块重复解释两类不一致性 | 将实体抽取、图文表示分解、内容与知识的关联等按模块解释。实体抽取项引用第 3 页四段，包括字符 2583–2683。 |
| HateCheck | 研究动机散落在拼接段落 | 连接聚合指标的缺点、功能测试选择与诊断用途。功能选择项可定位到第 3 页字符 1774–1886。留出稿仍有 29 项，篇幅还有压缩空间。 |
| BERT（3 篇相关论文） | 定义和原理取第一条非空字段 | 分列词片切分、掩码建模、句对分类和 HateCheck 微调设置。复测剔除了缺数据集条件的独立 F1 数值。正文 13 项，另有 4 项未保留。 |
| Rumor Detection（3 篇） | 论文、方法、数据集链接 | 两批形成时序、传播图和图文知识路线，产出 6 项跨批差异候选通过原文核对。正文每栏限量选取并兼顾来源覆盖。作者局限和待验证问题有独立栏目。 |
| Weibo（2 篇） | 简介、角色和统计采用首条记录 | 区分 Ma 等人的采集与早期检测实验，以及 Bi-GCN 使用该数据集的实验；各自有独立原文指针。这次未找到可发布的规模与划分依据，页面明确标出。 |

三张实体页最终在线生成分别使用 4 次 / 8,207 tokens、13 次 / 32,951 tokens、3 次 / 4,092 tokens。主题开销包括批内写作、组间对照与归因检查。完全相同的输入命中本地缓存。

## 实现与复核

- 保留原分块抽取和 Claim V3。论文综合使用章节原文、已支持 Claim 和实验字段提示。对外只发布通过逐项归因的派生正文，原文定位同时绑定来源哈希、解析器及其版本、页码和字符区间。
- 方法页通过模型提出等价归并，再核对论文角色、条件和归属。不同变体、划分和不一致结果独立保留。旧版人工确认知识继续单独呈现。
- 主题沿用有界比较窗口及断点缓存，纳入有效 Paper 综合作为线索，正式引文回到每篇原文。数据集按论文与条件展示实验，表格抽取字段本身不能充当原文。
- 页面筛选兼顾论文提出的方法、实际测试数据集、标题及跨论文共享。重复关联同一实体的 Claim 对优先级的贡献有上限。基础导入和普通编译保持离线；深读会尝试更新论文和已经综合过的受影响实体。删除或更改来源后，失效的综合从当前页面撤下并标为待更新，可在 Wiki 阅读器中重新生成。
- 正常编译、缓存复用、失败保留、原件损坏、不同论文划分、撤回来源、人工笔记及经确认知识均有自动化覆盖。六张示例页在真实本地服务中逐条核对了 184 个派生引文卡片的原文字符、页码和来源哈希。浏览器点击每页正文引用后均展开对应原文卡片。
- 线上资料库验收前后分别比较 10 份原件、10 个 Claim 文件和研究笔记表的校验值，均一致。全库确定性编译后索引为 116 页、412 条链接，暂停索引页为 0。

实现取自本项目现有代码。上游参考了 RAGFlow 固定提交中 MAP 的来源组织、REDUCE 的知识归并、PLAN 的页面选择、REFINE 的原块与证据联合输入，以及独立的预算、增量身份和来源定位校验。[主流程](https://github.com/infiniflow/ragflow/blob/a9ec65d9418088af96e89ebb8271fcb3d6af3a8f/internal/ingestion/component/knowledge_compiler/wiki/wiki.go#L979) · [提示词](https://github.com/infiniflow/ragflow/blob/a9ec65d9418088af96e89ebb8271fcb3d6af3a8f/internal/ingestion/component/knowledge_compiler/wiki/prompt.go) · [预算](https://github.com/infiniflow/ragflow/blob/a9ec65d9418088af96e89ebb8271fcb3d6af3a8f/internal/ingestion/component/knowledge_compiler/wiki/wiki_budget.go) · [主题规划](https://github.com/infiniflow/ragflow/blob/a9ec65d9418088af96e89ebb8271fcb3d6af3a8f/internal/ingestion/component/knowledge_compiler/wiki/wiki_topic_plan.go) · [增量状态](https://github.com/infiniflow/ragflow/blob/a9ec65d9418088af96e89ebb8271fcb3d6af3a8f/internal/ingestion/component/knowledge_compiler/wiki/wiki_incremental_state.go) · [原文定位](https://github.com/infiniflow/ragflow/blob/a9ec65d9418088af96e89ebb8271fcb3d6af3a8f/internal/ingestion/component/knowledge_compiler/structure/evidence.go)

## 复现与原始记录

本机 `tmp/wiki-refine/dev-v2` 和 `holdout` 保存 A/B/C 正文、生成阶段输入、引用映射、在线逐项与整篇评分。实体页前后正文及证据在 `method-final`、`topic-final`、`dataset`。盲评稿、打乱顺序和人工总体评分保存在同级目录。本地原文材料不随源码分发。

在带有相同论文的独立资料库中，可用下列命令运行同一套比较。已有生成缓存时，输出目录需包含该次生成的 `trace.json`，才能还原核验前初稿。在线评分有模型用量。

```bash
python -m benchmarks.wiki_refinement 8dee 1fdd --output tmp/wiki-refine/dev-v2
python -m benchmarks.wiki_refinement 7517 --output tmp/wiki-refine/holdout
python -m benchmarks.wiki_refinement --audit-saved 8dee 1fdd --output tmp/wiki-refine/dev-v2
python -m benchmarks.wiki_refinement --audit-saved 7517 --output tmp/wiki-refine/holdout
```
