# 十篇论文的标准深读与默认抽取策略验收

在同一批 10 篇论文上完成了两次完整的在线标准深读，共 117 页、488,139 个解析正文字符。固定 DeepSeek 模型、原件和解析器。采用新版默认策略，保留了旧版命中的 **全部 31 个受支持 Claim 原文锚点**，知识属性命中的原文锚点从 **15/69 增至 33/69**。另行尝试的章节提示命中 26/69 个受支持 Claim 锚点，留出论文少命中 7 个，因此将其设为可选。

## 全文对照

| 样本与指标 | 259476e 基线 | 新版默认 | 可选章节提示 |
|---|---:|---:|---:|
| 全部 69 个锚点，可定位 Claim | 48 | 49 | 45 |
| 全部 69 个锚点，受支持 Claim | 31 | 31 | 26 |
| 全部 69 个锚点，已定位知识属性 | 15 | 33 | 27 |
| 全部 69 个锚点，论文级字段原句 | 21 | 42 | 37 |
| 开发 34 个锚点，受支持 Claim | 12 | 12 | 14 |
| 留出 35 个锚点，受支持 Claim | 19 | 19 | 12 |
| 开发 34 个锚点，已定位知识属性 | 6 | 15 | 14 |
| 留出 35 个锚点，已定位知识属性 | 9 | 18 | 13 |
| 经定位的原始知识属性条数 | 153 | 278 | 312 |

三列使用同一套当前核验器分别重放，按冻结锚点计数。同源同页字符位置覆盖锚点长度的一半即记为命中。各列的 Claim、知识属性、论文字段可以覆盖同一个锚点。参考集是局部原文标注，阅读文字的语义正确率、整文知识完整性、实体或关系 F1 均需额外标注。

- **259476e 基线**使用当时的通用抽取提示和后处理，对 10 篇原件重新发起真实 DeepSeek 请求。此处与只读重放资料库旧缓存的 32/69 是两组不同的输入结果。
- **新版默认**复用上面同一批模型响应，走当前完整标准深读入口，包含现行的书目信息、定位、结构融合和 Claim 核验。逐个按论文、页码和字符区间比较，31 个受支持 Claim 锚点与基线完全相同。改善主要发生在已有模型内容重新定位及组织阶段。
- **可选章节提示**来自另一轮使用相同 10 份原件及模型的在线全文抽取，最终代码以 `section_aware_extraction=true` 重放生产流程。相对新版默认，两者共同命中 19 个受支持 Claim 锚点，章节提示另命中 7 个，同时失去 12 个。它产生的已定位属性条数更多，覆盖固定参考锚点却较少。各论文仅独立采样一次，提示效果仍有模型抽样波动。

## 请求成本及重放校验

| 步骤 | 完整论文 | 模型请求 | DeepSeek 回执 Token | 成功缓存结果 | 拆分决策 |
|---|---:|---:|---:|---:|---:|
| 在线标准深读，通用提示 | 10 | 47 | 388,663 | 46 | 1 |
| 在线标准深读，章节提示 | 10 | 49 | 399,420 | 46 | 1 |
| 最终默认实现精确重放 | 10 | 0 | 0 | 46 | 1 |
| 最终可选实现精确重放 | 10 | 0 | 0 | 46 | 1 |
| **全文实验在线用量合计** | | **96** | **788,083** | | |

两组网络运行的各论文应用层耗时分别累加为 508.34 秒、537.80 秒，包含请求重试和分块处理。多篇可以并行处理，以上是逐篇耗时的和。最终断网重放均没有触发模型方法，分别完整复用了相应 46 份回复和 1 条拆分决定。每个缓存包含输入、提示、分块、解析器、客户配置身份及结果摘要。重放时复制缓存到单独目录，禁止 socket 连接。缓存缺失、身份不同、回复摘要错误或存在未消费条目都会使运行失败；使用与生成时相同的客户端身份检查。另行在临时副本中篡改一条结果摘要，程序拒绝该论文的重放并以失败状态退出，10 篇合计仍为 0 次请求。原始模型输出和原件保留在本机。

章节采样、逐项语义复核、定向补查和评审的用量另见[章节实验报告](section-knowledge-20261206.md)。该报告中的 33 项中文要点与此处 69 个固定原文锚点使用不同的样本与评价口径。

## 复现

使用现有解释器、包含冻结的 `manifest.json` 和 `snapshot/` 的 `CORPUS`、可读取 DeepSeek 配置的原资料库 `LIB`、两处源码检出 `OLD`（259476e）、`NEW`。联网运行选择独立的新输出目录。以下命令前两条会产生模型用量，其余三条用于离线复核。

```sh
cd "$NEW"
PYTHONPATH="$OLD" "$PY" benchmarks/knowledge_fulltext_trial.py --corpus "$CORPUS" --library "$LIB" --output "$CORPUS/full-A" --workers 3
PYTHONPATH="$NEW" "$PY" benchmarks/knowledge_fulltext_trial.py --corpus "$CORPUS" --library "$LIB" --output "$CORPUS/full-D" --section-aware --workers 3
PYTHONPATH="$NEW" "$PY" benchmarks/knowledge_fulltext_trial.py --corpus "$CORPUS" --library "$LIB" --output "$CORPUS/full-default" --replay-from "$CORPUS/full-A"
PYTHONPATH="$NEW" "$PY" benchmarks/knowledge_fulltext_trial.py --corpus "$CORPUS" --library "$LIB" --output "$CORPUS/full-section-replayed" --section-aware --replay-from "$CORPUS/full-D"
PYTHONPATH="$NEW" "$PY" -m benchmarks.knowledge_extraction --run "baseline=$CORPUS/full-A" --run "default=$CORPUS/full-default" --run "section=$CORPUS/full-section-replayed" --output "$CORPUS/full-final-scores.json"
```

本次完整回执及各论文得分位于 `tmp/knowledge-quality-dec06` 下的对应目录，仅保存汇总结果到仓库。
