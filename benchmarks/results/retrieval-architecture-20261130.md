# 检索与回答架构：诊断、修改和对照

冻结代码 `9db5fb8720dffa0638572e87188fd7d5437bfdb4`。诊断集是已经用过的 QASPER 20 题，不是留出测试。模型是 `deepseek-flash`。向量和重排关闭。现有资料库没有被改写。

本文记录的是当时的 A6 和简洁回答。两者后来都重写了，现在的行为和留出题上的结果见 [模型重排、A6 修复和简洁回答](rerank-a6-concise-20261130.md)。

## 更正（同日复查）

复查代码并在本地重放检索后，下文有几处结论需要按这里的说法读。数字没有变，变的是它们能说明什么。复查没有调用模型。

1. **A6 与原文召回持平，不是 Wiki 线索“没有增益”的实验结果。** Wiki 补查到的原文没有相关性分数：20 题共 100 条，分数全是 0，在同一个查询里只能排在所有基础原文之后。最终 100 个席位里最多 4 个带 Wiki 标记，没有一题的召回因此变化。这 20 题里，补查到的原文也没有碰到任何一条原文 Top-5 漏掉的金标段落。这组实验因此无法判断 Wiki 引导有没有用。
2. **`extend` 没有真正扩展预算。** `retrieve_plan` 会把结果截回 Top-5，20 题返回的都是 5 条。扩展预算的对照没有跑成。
3. **`wiki_first` 和 `collaborative` 只是切到 A6。** 两条路径都没有读取 Wiki 页面内容，也没有覆盖检查和定向补查。A6 返回的全部是原文片段。打开路由后，这 20 题有 19 题走纯原文，而路由规则是对照这 20 题调过的。
4. **网页上选不到 A6。** 策略下拉框只有 A2 到 A5。A6 只能通过 API 的 `evidence_strategy` 或 `config.yaml` 选择。
5. **简洁回答不核验 Yes/No。** 只要引用编号存在就放行。两组共放行 5 个明确的 Yes/No 答案，只有 1 个与标注一致。
6. **简洁回答的提示只给每条证据的前 1500 个字符。** 100 条上下文里有 74 条被截断。有 1 题（第 2 题）已经检索到的金标句子因此没有进入提示。第 5、13、17、18 题的金标句子在提示里，结果仍是 `rejected_core`；评测脚本没有保存核验前的答案，无法从结果文件判断模型当时答了什么。
7. **第 7 题的答案翻转发生在同一批段落上。** 原文和 A6 给出的 5 条段落相同，只是顺序不同，答案从 Unanswerable 变成了 Yes。20 题单次生成时，一题翻转会让平均 F1 变动 0.05。

## 参考实现

| 项目 | 提交 | 读到的位置 | 借鉴 | 没有照搬的部分 |
| --- | --- | --- | --- | --- |
| Tencent/WeKnora | `c3786353b79b0541ebd5c37b40b6fbd905053ef6` | `config/agent_type_presets.yaml`，`config/prompt_templates/agent_system_prompt.yaml` 的 `progressive_rag_agent`、`wiki_researcher`、`hybrid_rag_wiki_agent` | 三条独立路径：`rag-qa` 用 `search_knowledge` 再 `read_document`；`wiki-qa` 用 `wiki_search` → `wiki_read_page` → `read_document`；混合路径先读 Wiki，精确事实回到原文。缺索引时回退，不把 Wiki 页当成比原文更高的证据 | 不引入多轮智能体、工具白名单和 30 到 40 次迭代 |
| nashsu/llm_wiki | `e08cfce65aad8b76b13546a081c1a8d4422b70c3` | `src-tauri/src/agent/runtime.rs`，`router.rs`，`types.rs` | `wiki.search`、`source.search`、`graph.search` 分开调用。`Faithful` 模式只允许原文摘录，Wiki、图谱和网页不能充当证据；证据不足就停止，不补造 | 不做 Rust 运行时，也不默认开启图谱搜索 |
| tobi/qmd | `8be0c42395c02ff73bce6d6c2e67d7905b0a771c` | `src/store.ts` 的 `reciprocalRankFusion` | Lex、Vec、HyDE 分路后做 RRF。排名第 1 加 0.05、前 3 加 0.02，用来保住高排名结果 | 不引入 QMD 的嵌入、HyDE 模型和重排依赖。本轮用名额锁定实现同样的保护 |
| NiharShrotri/llm-wiki | `940730b794d20da90bfa244770d42b3299fe42b7` | `src/llm_wiki/query.py`，`search.py` | `wiki`、`raw`、`hybrid` 是三套独立集合，页面检索和原文检索不共用一个名额 | 不把 QMD 当作搜索后端 |

## D0–D5：损失出在哪

同一批检索结果被两个回答流程各用一次。D0 与 D1 的原文上下文相同，D2 与 D3 的混合上下文相同。金标段落只用于诊断，不进入检索。

| 编号 | 上下文 | 回答 | Recall@5 | Answer F1 | ROUGE-L |
| --- | --- | --- | ---: | ---: | ---: |
| D0 | 原文 Top-5 | 基础回答 | 0.5500 | 0.1264 | 0.1180 |
| D1 | 原文 Top-5 | ResearchWiki 回答 | 0.5500 | 0.1319 | 0.1137 |
| D2 | 当前混合检索 | 基础回答 | 0.3750 | 0.1073 | 0.1054 |
| D3 | 当前混合检索 | ResearchWiki 回答 | 0.3750 | 0.0683 | 0.0702 |
| D4 | 金标段落 | 基础回答 | 1.0000 | 0.2784 | 0.2512 |
| D5 | 金标段落 | ResearchWiki 回答 | 1.0000 | 0.1611 | 0.1459 |

20 题的混合 Top-5 里，100 个席位有 79 个是 supported Claim。典型结构是 1 条原文加 4 条论断，论断带 `wiki_boost` 0.05。

因此有两段损失：

1. 检索。混合检索把 Recall@5 从 0.5500 降到 0.3750。换回答流程不会改变这个召回。
2. 核验。在同一份原文上下文上，两种回答的 F1 接近（0.1264 和 0.1319）。在同一份混合上下文上，ResearchWiki 回答降到 0.0683。金标段落已经给定时，ResearchWiki 回答仍只有 0.1611，基础回答是 0.2784。生成失败后的摘录回退，有时比核验后的短回答更接近参考答案。

### 第 5、8、17、18 题

第 5 题，基线模型。原文和混合检索的召回都是 1。混合列表第 1 条是命中的原文，后面 4 条是带 0.05 加成的论断。基础回答在混合上下文上的 F1 是 0.712；ResearchWiki 回答把整题拒绝，F1 是 0。只给金标段落时，摘录回退的 F1 是 0.946，核验后的回答仍是 0。这是核验误拒绝，不是没检索到。

第 8 题，平行语料规模。召回是 1，但两种回答都几乎没有写出 “1500 sentences”。金标段落上的 F1 也只有 0.098 和 0。这是生成失败。

第 17 题，辩论数据集。召回是 1。ResearchWiki 回答在混合上下文上的 F1 是 0.267，高于基础回答的 0.090。金标段落上基础回答是 0.400，ResearchWiki 回答是 0.167。检索已经命中，回答只保留了部分表述。

第 18 题，评价指标。原文召回是 1。混合列表仍以论断为主，两种回答的 F1 都是 0。金标段落上基础回答是 0.667，ResearchWiki 回答是 0.421。这里同时有上下文被论断挤占，以及核验后答案变短。

逐题记录在 `benchmarks/results/qasper-loss-audit-20261130.json`。

## 代码改动

默认仍是 A2，`knowledge_route` 和 `concise_facts` 都是 false。旧策略的排序、`wiki_boost` 和类型补位没有改。

- `researchwiki/qa/evidence_strategy.py`：新增 A6，以及 `extend`、`protect_top3`、`fuse` 三种原文保全。
- `researchwiki/qa/retrieval.py`：A6 先按 A2 原文取出基础池，再用 Wiki 页的别名和已支持引文锚点补查原文。Claim 不进入排序。
- `researchwiki/retrieval/ranking.py`：增加 `allow_type_quota` 和 `apply_wiki_boost`，默认保持原行为。
- `researchwiki/qa/query.py`：在现有意图上增加 `precise_fact`、`knowledge_explanation`、`research_synthesis`。精确事实、各自样本量，以及不确定的问题走原文。显式的 Wiki、原文或 A3/A4/A5 选择不会被改写。
- `researchwiki/qa/acquisition.py`：只有打开 `knowledge_route` 时才调度。Wiki 路径没有结果时回退原文。
- `researchwiki/qa/concise.py`、`researchwiki/qa/engine.py`：精确事实可以返回短答案。核心答案能在所引原文中找到时，只删除没有依据的解释，不整题拒绝。Yes/No 只要求引用存在。
- `config.yaml`、`researchwiki/web/app.py`：A6 可以显式选择，不是默认。

`protect_top3` 锁定基础原文的前 3 条，后 2 个席位只在原文候选之间竞争。本诊断集上，这 5 条的 Recall@5 与原文 Top-5 逐题相同，都是 0.5500。A6 没有低于原文的题，也没有高于原文的题。第 19 题是混合检索唯一靠 Claim 跨过召回线的题，A6 没有把那条低分锚点换进前 5。

## 简洁回答对照

原文 Top-5 和 A6 使用同一种简洁格式，各生成一次。

| 系统 | Recall@5 | Answer F1 | ROUGE-L |
| --- | ---: | ---: | ---: |
| 原文 + 简洁回答 | 0.5500 | 0.3306 | 0.3251 |
| A6 + 简洁回答 | 0.5500 | 0.3306 | 0.3251 |

均值相同，是因为两题对调：第 7 题原文回答 Unanswerable，A6 回答 Yes；第 19 题原文回答 Yes，A6 回答 No。第 19 题的两位标注都是 No。

简洁格式把若干短金标答对了，包括第 4 题的论元成分、第 6 题的潜变量、第 8 题的 “1500 sentences”。第 5、17、18 题虽然召回是 1，核心答案不是所引原文的字面片段，检查后变成 Unanswerable，F1 为 0。第 12 题一位标注是 Yes、另一位是 Unanswerable；模型回答 Unanswerable，按最高参考答案记为 1。这个分数不能当成模型判断了 Yes。

和上一轮散文式 Answer F1（原文路径大约 0.13，混合路径大约 0.07）相比，0.33 有格式优势：短答案更容易贴上短参考答案。它不能单独证明科学正确性提高。

## 成功和失败

成功：

- 混合检索的 79 个 Claim 席位被拿掉以后，20 题召回回到原文基线。
- 第 8 题在简洁格式下写出了 “1500 sentences”，上一轮两种长回答都没有写出来。
- 第 2、4、6、16 题的短答案 F1 分别为 0.538、1.000、0.857、0.583。
- 核心答案成立时，没有依据的解释会被单独删掉，而不是整题拒绝。测试覆盖了这条。

失败：

- 第 5、17、18 题的简洁检查把召回已经命中的答案拒成 Unanswerable。旧的散文回答在第 5 题上 F1 仍有 0.535。
- A6 没有在这 20 题上超过原文召回。Wiki 锚点没有进入被锁定的前排。
- 第 7 题 A6 回答了 Yes，而标注是 Unanswerable 或 No。
- 没有做新的 QASPER 留出集，也没有做独立标注的跨论文题集。

## 要不要设为默认

不要。

A6 的 `protect_top3` 在这 20 题上消除了 Claim 挤占，召回与原文持平，但没有证明 Wiki 线索带来额外召回。简洁回答提高了词面重合，同时误拒了三道已经召回的题，而且输出格式与旧回答不同。`knowledge_route` 和 `concise_facts` 继续关闭。需要显式选择 `evidence_strategy: A6` 才会走新检索。留出题和跨论文题还没有跑，不能把实验开关改成默认。
