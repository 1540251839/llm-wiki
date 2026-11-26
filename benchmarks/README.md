# 分阶段验证

## QASPER 固定对照

这组离线实验用 6 篇公开论文、11 道英文问题对照 PR #21 和本地证据筛选策略。选择规则为 QASPER v0.3 dev 按论文 ID 排序的前 6 篇，每篇至多取前两题。题目、原始论文范围、分块配置、上下文预算和 top-k 都固定。每篇用发布的结构化文本做 basic 导入，使用逻辑页内字符区间对齐标注。脚本校验数据文件的 SHA-256，每次创建独立临时库。数据来自 [QASPER 作者的数据与论文](https://aclanthology.org/2021.naacl-main.365/)。

在项目根目录执行以下命令。前两行下载和展开公开开发集。两个实验都离线运行，关闭查询改写、向量和模型重排。

```bash
curl -fL https://qasper-dataset.s3.us-west-2.amazonaws.com/qasper-train-dev-v0.3.tgz -o /tmp/qasper-v0.3.tgz
tar -xzf /tmp/qasper-v0.3.tgz -C /tmp qasper-dev-v0.3.json
PYTHONPATH=. .venv/bin/python benchmarks/qasper.py /tmp/qasper-dev-v0.3.json --strategy baseline
PYTHONPATH=. .venv/bin/python benchmarks/qasper.py /tmp/qasper-dev-v0.3.json --strategy focused
```

要独立重放历史基线，可从同一根目录执行以下命令。脚本来自当前工作树，检索与问答模块从 PR #21 的确切合并提交加载。

```bash
baseline_dir=$(mktemp -d)
git archive edb75b5e205d5bd9db6f36bdae18edf58ab59162 | tar -x -C "$baseline_dir"
PYTHONPATH="$baseline_dir" .venv/bin/python benchmarks/qasper.py /tmp/qasper-dev-v0.3.json --strategy baseline
```

| 11 题的宏平均 | PR #21 | 本地关闭筛选 | 本地开启筛选 |
| --- | ---: | ---: | ---: |
| Evidence Recall@5 | 0.5455 | 0.5455 | 0.6061 |
| 段落集合 F1@5 | 0.0815 | 0.0815 | 0.0944 |
| 离线摘录与参考答案的英文词元 F1 | 0.1099 | 0.1099 | 0.1074 |
| 正文引用中与人工标注段落重合的比例 | 0.1500 | 0.1500 | 0.1455 |

- **段落召回**使用最终候选中的前五个证据对象，包含展开的父块。区间与段落重合至少 40 个字符，或完整覆盖不足 40 字符的段落，即计为命中。对能完全定位的一组人工标注计分，多组标注取最高分。长父块可能覆盖很多段落，召回与段落 F1 需结合阅读。
- **答案**在离线模式比较实际返回的摘录和参考答案，多个人工答案取最高词元 F1。这个指标不能衡量生成模型的回答正确性。
- **引用**检查正文使用的各编号的真实区间是否与任一人工标注段落重合。它检验定位，逐句语义支持仍需单独评审。
- 查看逐题数据可对照 [PR #21 基线](results/qasper-pr21-baseline.json) 和 [启用筛选](results/qasper-focused.json)。保留原策略的本地结果与基线逐题相同。11 道题仅用于回归和暴露取舍，结论尚不能外推到整个 QASPER 或中文论文。

显式传入 `--provider-config /path/to/configured-workspace --limit 4` 会使用配置的模型为前 4 道公开题目生成回答。两种策略分别运行会分别产生模型用量。论文仍来自校验过的公开开发集。

## Docling 与 PyMuPDF

```bash
python -m pip install -e '.[docling]'
python -m benchmarks.docling_layout
# 如本机已备齐标准布局、表格、公式的公开权重
python -m benchmarks.docling_layout --artifacts /path/to/docling-models
```

固定夹具包含双栏、2×2 表格及一个公式。PyMuPDF 1.28.2 与 Docling 2.153.0 原生模式均沿交错内容流读取双栏。PyMuPDF 的表格检测器认出全部 4 个单元格，Docling 原生模式识别为网格的为 0/4，公式区域分类为 0/1；表格值与公式的文本可回查。两者的版面质量需要与实际启用的模式一起报告。

另对 Bi-GCN、HateCheck、ABSA-BERT 三篇 PDF 的 36 个物理页做了本地对齐验收。Docling 原生模式返回 3,701 个非空文本候选，其中 2,717 个通过原件页内回读（73.41%），272 个在同页有重复，712 个未能对齐。67 个无文本图片项未计入分母。核对使用原件 SHA-256、原解析器和版本，只归一化空白。这个比例是机器定位一致率；双栏顺序、公式含义与表格语义仍需要独立评估。可在有相应资料的工作区向上述脚本重复传入 `--source <sha256>` 复跑。训练权重和原件由本机提供。

## 跨论文检索

```bash
python -m pytest -qs tests/test_graph_path_retrieval.py
```

四篇受控论文中，两道题各有两处人工指定的目标区间。`top_k=5`，同一上下文预算下按完整原文位置计算 Recall@5。

| 策略 | 共享数据集题 | 共享方法题 |
| --- | ---: | ---: |
| 原文与 Wiki | 0.0 | 0.5 |
| 加入 Wiki 邻居 | 0.0 | 0.5 |
| 加入两段已核验关系 | 1.0 | 1.0 |

对当前资料库（10 个论文页）的 Weibo 测试、HateCheck 测试和 BERT 情感分析三道题，三种策略均各返回 5 条文本证据，分别覆盖 3、3、2 篇论文。三道题的已核验双边路径均为 0。受控实验验证了完整区间的召回；在实际库中，路径收益仍受已审核关系的覆盖限制。数值比较另测了划分不同的实验，接口返回不可比并省略排名。
