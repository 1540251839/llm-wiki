# QASPER 20 题对照

生成时间：2026-11-30T03:48:41+00:00。模型：`deepseek` / `deepseek-flash`。
数据集 SHA-256：`2ae7ee62a65b1c4225791c70de80c2aad4e8998cf1fd4f09a53103db4f21af93`。题目在运行前按固定规则选出，共 20 题。

## 做法

- 选题沿用 `benchmarks/qasper.py`：QASPER v0.3 dev，每篇最多 2 题；先保留原来的 6 篇，再按论文 ID 排序续取，直到 20 题。历史 11 题是这条规则在第 11 题处截断的结果。
- 三组使用同一个生成模型和同一批论文。直接回答只收到论文标题和问题，不接收正文。基础 RAG 与 ResearchWiki 都把该题限制在它所属的那一篇论文里检索。
- 基础 RAG 只做离线 basic 导入，按原文片段取前 5 条。ResearchWiki 用 standard 深读并编译 Wiki 页面，再按原文与已支持论断混合取前 5 条。
- 两组检索回答使用同一套回答过程（augmented，B3，英文）。英文是为了让 Answer F1 和 ROUGE-L 能与英文参考答案比较。
- Recall@5 沿用现有 QASPER 脚本：前 5 条证据的原文区间与标注段落重合至少 40 个字符（短段落则需覆盖全段），多个标注取最高召回。直接回答没有检索，这项不计算。
- Answer F1 是现有脚本的词元 F1（小写、去标点、去掉 a/an/the），多个参考答案取最高。ROUGE-L 是词级最长公共子序列的 F1，多个参考答案取最高，对应 WeKnora 生成指标里的 ROUGE-L F 值；中文分词路径不用于这组英文题。
- 向量、重排和查询改写关闭。没有另做消融。工作目录在仓库外，现有资料库只做了修改时间核对。

## 汇总

| 系统 | 已评分题数 | Recall@5 | Answer F1 | ROUGE-L |
| --- | ---: | ---: | ---: | ---: |
| DeepSeek 直接回答 | 20 | — | 0.1117 (n=20) | 0.1085 (n=20) |
| 基础 RAG | 20 | 0.5500 (n=20) | 0.1526 (n=20) | 0.1426 (n=20) |
| ResearchWiki | 20 | 0.3750 (n=20) | 0.0652 (n=20) | 0.0592 (n=20) |

## 逐题

| # | 论文 | 系统 | Recall@5 | Answer F1 | ROUGE-L | 状态 |
| ---: | --- | --- | ---: | ---: | ---: | --- |
| 1 | 1503.00841 | DeepSeek 直接回答 | — | 0.0370 | 0.1000 | direct |
| 1 | 1503.00841 | 基础 RAG | 0.0000 | 0.0976 | 0.0567 | partial_answer |
| 1 | 1503.00841 | ResearchWiki | 0.0000 | 0.0857 | 0.0741 | partial_answer |
| 2 | 1503.00841 | DeepSeek 直接回答 | — | 0.0408 | 0.1017 | direct |
| 2 | 1503.00841 | 基础 RAG | 1.0000 | 0.4667 | 0.5676 | partial_answer |
| 2 | 1503.00841 | ResearchWiki | 0.0000 | 0.2121 | 0.1282 | partial_answer |
| 3 | 1601.02403 | DeepSeek 直接回答 | — | 0.1053 | 0.0909 | direct |
| 3 | 1601.02403 | 基础 RAG | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 3 | 1601.02403 | ResearchWiki | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 4 | 1601.02403 | DeepSeek 直接回答 | — | 0.0800 | 0.0741 | direct |
| 4 | 1601.02403 | 基础 RAG | 1.0000 | 0.3529 | 0.3077 | partial_answer |
| 4 | 1601.02403 | ResearchWiki | 0.0000 | 0.0656 | 0.0299 | partial_answer |
| 5 | 1603.01514 | DeepSeek 直接回答 | — | 0.1250 | 0.1429 | direct |
| 5 | 1603.01514 | 基础 RAG | 1.0000 | 0.4628 | 0.4571 | partial_answer |
| 5 | 1603.01514 | ResearchWiki | 1.0000 | 0.0000 | 0.0816 | no_evidence |
| 6 | 1603.01514 | DeepSeek 直接回答 | — | 0.1538 | 0.0870 | direct |
| 6 | 1603.01514 | 基础 RAG | 1.0000 | 0.1455 | 0.1504 | augmented_answer |
| 6 | 1603.01514 | ResearchWiki | 1.0000 | 0.1154 | 0.0984 | partial_answer |
| 7 | 1603.01987 | DeepSeek 直接回答 | — | 0.0308 | 0.0260 | direct |
| 7 | 1603.01987 | 基础 RAG | 0.0000 | 0.0000 | 0.0000 | partial_answer |
| 7 | 1603.01987 | ResearchWiki | 0.0000 | 0.0000 | 0.0000 | partial_answer |
| 8 | 1603.08594 | DeepSeek 直接回答 | — | 0.0000 | 0.0000 | direct |
| 8 | 1603.08594 | 基础 RAG | 1.0000 | 0.0000 | 0.0000 | no_evidence |
| 8 | 1603.08594 | ResearchWiki | 1.0000 | 0.0000 | 0.0000 | no_evidence |
| 9 | 1603.08594 | DeepSeek 直接回答 | — | 0.1509 | 0.1170 | direct |
| 9 | 1603.08594 | 基础 RAG | 1.0000 | 0.3196 | 0.1982 | partial_answer |
| 9 | 1603.08594 | ResearchWiki | 0.0000 | 0.2125 | 0.1596 | partial_answer |
| 10 | 1603.09631 | DeepSeek 直接回答 | — | 0.0690 | 0.0962 | direct |
| 10 | 1603.09631 | 基础 RAG | 0.0000 | 0.2177 | 0.1325 | partial_answer |
| 10 | 1603.09631 | ResearchWiki | 0.0000 | 0.1132 | 0.1452 | augmented_answer |
| 11 | 1603.09631 | DeepSeek 直接回答 | — | 0.0571 | 0.0500 | direct |
| 11 | 1603.09631 | 基础 RAG | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 11 | 1603.09631 | ResearchWiki | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 12 | 1604.00400 | DeepSeek 直接回答 | — | 0.1250 | 0.1053 | direct |
| 12 | 1604.00400 | 基础 RAG | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 12 | 1604.00400 | ResearchWiki | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 13 | 1604.00400 | DeepSeek 直接回答 | — | 0.2979 | 0.3214 | direct |
| 13 | 1604.00400 | 基础 RAG | 1.0000 | 0.2326 | 0.2194 | partial_answer |
| 13 | 1604.00400 | ResearchWiki | 1.0000 | 0.2975 | 0.2714 | partial_answer |
| 14 | 1604.00727 | DeepSeek 直接回答 | — | 0.0000 | 0.0000 | direct |
| 14 | 1604.00727 | 基础 RAG | 0.0000 | 0.0000 | 0.0000 | no_evidence |
| 14 | 1604.00727 | ResearchWiki | 0.0000 | 0.0000 | 0.0000 | partial_answer |
| 15 | 1604.00727 | DeepSeek 直接回答 | — | 0.0833 | 0.1176 | direct |
| 15 | 1604.00727 | 基础 RAG | 0.0000 | 0.0465 | 0.0755 | partial_answer |
| 15 | 1604.00727 | ResearchWiki | 0.0000 | 0.0241 | 0.0305 | partial_answer |
| 16 | 1604.03114 | DeepSeek 直接回答 | — | 0.0851 | 0.1290 | direct |
| 16 | 1604.03114 | 基础 RAG | 1.0000 | 0.0892 | 0.1099 | partial_answer |
| 16 | 1604.03114 | ResearchWiki | 0.5000 | 0.1186 | 0.1159 | partial_answer |
| 17 | 1604.03114 | DeepSeek 直接回答 | — | 0.4615 | 0.3750 | direct |
| 17 | 1604.03114 | 基础 RAG | 1.0000 | 0.1875 | 0.2000 | partial_answer |
| 17 | 1604.03114 | ResearchWiki | 1.0000 | 0.0000 | 0.0000 | no_evidence |
| 18 | 1604.05372 | DeepSeek 直接回答 | — | 0.0833 | 0.0741 | direct |
| 18 | 1604.05372 | 基础 RAG | 1.0000 | 0.2667 | 0.2162 | partial_answer |
| 18 | 1604.05372 | ResearchWiki | 1.0000 | 0.0000 | 0.0000 | no_evidence |
| 19 | 1604.08504 | DeepSeek 直接回答 | — | 0.0435 | 0.0333 | direct |
| 19 | 1604.08504 | 基础 RAG | 0.0000 | 0.0000 | 0.0000 | partial_answer |
| 19 | 1604.08504 | ResearchWiki | 1.0000 | 0.0000 | 0.0000 | partial_answer |
| 20 | 1604.08504 | DeepSeek 直接回答 | — | 0.2051 | 0.1277 | direct |
| 20 | 1604.08504 | 基础 RAG | 1.0000 | 0.1667 | 0.1600 | partial_answer |
| 20 | 1604.08504 | ResearchWiki | 0.0000 | 0.0602 | 0.0494 | augmented_answer |

## 题目

1. `1503.00841` 50be4a737dc0951b35d139f51075011095d77f2a: What background knowledge do they leverage?
2. `1503.00841` 6becff2967fe7c5256fe0b00231765be5b9db9f1: What are the three regularization terms?
3. `1601.02403` 2cd37743bcc7ea3bd405ce6d91e79e5339d7642e: Do they report results only on English data?
4. `1601.02403` eac9dae3492e17bc49c842fb566f464ff18c049b: What argument components do the ML methods aim to identify?
5. `1603.01514` 6bf5620f295b5243230bc97b340fae6e92304595: What baseline model is used?
6. `1603.01514` 4986f420884f917d1f60d3cea04dc8e64d3b5bf1: Which additional latent variables are used in the model?
7. `1603.01987` 6a633811019e9323dc8549ad540550d27aa6d972: Is it valid to presume a bad medical wikipedia article should not contain much domain-specific jargon?
8. `1603.08594` 9cf070d6671ee4a6353f79a165aa648309e01295: What is the size of the parallel corpus used to train the model constraints?
9. `1603.08594` 87bc6f83f7f90df3c6c37659139b92657c3f7a38: How does enforcing agreement between parse trees work across different languages?
10. `1603.09631` 455d4ef8611f62b1361be4f6387b222858bb5e56: How was this data collected?
11. `1603.09631` bc16ce6e9c61ae13d46970ebe6c4728a47f8f425: What is the average length of dialog?
12. `1604.00400` c49ee6ac4dc812ff84d255886fd5aff794f53c39: Do the authors report results only on English data?
13. `1604.00400` 3f856097be2246bde8244add838e83a2c793bd17: In the proposed metric, how is content relevance measured?
14. `1604.00727` 784ce5a983c5f2cc95a2c60ce66f2a8a50f3636f: Do the authors also try the model on other datasets?
15. `1604.00727` 7705dd04acedaefee30d8b2c9978537afb2040dc: What word level and character level model baselines are used?
16. `1604.03114` 26327ccebc620a73ba37a95aabe968864e3392b2: what aspects of conversation flow do they look at?
17. `1604.03114` ababb79dd3c301f4541beafa181f6a6726839a10: what debates dataset was used?
18. `1604.05372` aefa333b2cf0a4000cd40566149816f5b36135e7: What evaluation metric do they use?
19. `1604.08504` dac087e1328e65ca08f66d8b5307d6624bf3943f: LDA is an unsupervised method; is this paper introducing an unsupervised approach to spam detection?
20. `1604.08504` a1645d0ba50e4c29f0feb806521093e7b1459081: What is the benchmark dataset and is its quality high?

## ResearchWiki 页面

| 论文 | 抽取模式 | 论文页 | 实体页 | 论断摘要 |
| --- | --- | ---: | ---: | --- |
| 1503.00841 | deep | 1 | 12 | {"insufficient": 7, "pending_review": 35, "supported": 23} |
| 1601.02403 | deep | 1 | 12 | {"insufficient": 39, "pending_review": 193, "supported": 36} |
| 1603.01514 | deep | 1 | 12 | {"insufficient": 17, "pending_review": 37, "supported": 15} |
| 1603.01987 | deep | 1 | 12 | {"insufficient": 7, "pending_review": 47, "supported": 19} |
| 1603.08594 | deep | 1 | 12 | {"insufficient": 8, "pending_review": 48, "supported": 9} |
| 1603.09631 | deep | 1 | 9 | {"insufficient": 4, "pending_review": 28, "supported": 13} |
| 1604.00400 | deep | 1 | 12 | {"insufficient": 15, "pending_review": 98, "supported": 30} |
| 1604.00727 | deep | 1 | 12 | {"insufficient": 11, "pending_review": 63, "supported": 21} |
| 1604.03114 | deep | 1 | 12 | {"insufficient": 8, "pending_review": 38, "supported": 17} |
| 1604.05372 | deep | 1 | 12 | {"insufficient": 16, "pending_review": 54, "supported": 3} |
| 1604.08504 | deep | 1 | 12 | {"insufficient": 15, "pending_review": 40, "supported": 19} |

## 用量

| 阶段 | 请求 | prompt tokens | completion tokens | total tokens |
| --- | ---: | ---: | ---: | ---: |
| connectivity_check | 1 | 38 | 48 | 86 |
| direct | 20 | 2219 | 29469 | 31688 |
| basic_ingest | 0 | 0 | 0 | 0 |
| basic_rag | 40 | 104459 | 47413 | 151872 |
| researchwiki_ingest | 72 | 193944 | 122042 | 315986 |
| researchwiki | 40 | 52712 | 39219 | 91931 |

## 现有资料库

运行前：`{"data/researchwiki.db": {"size": 30973952, "mtime_ns": 1796002960150362725}, "wiki/manifest.json": {"size": 2033351, "mtime_ns": 1796002955629158021}}`

运行后：`{"data/researchwiki.db": {"size": 30973952, "mtime_ns": 1796002960150362725}, "wiki/manifest.json": {"size": 2033351, "mtime_ns": 1796002955629158021}}`

两次记录一致表示本轮没有改写仓库里的数据库和 Wiki 清单。

这 20 题各系统只生成一次。召回和词面重合不能说明科学结论为真，也不能外推到整个 QASPER。
