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

## 固定论文库的可信证据评测

`fixtures/research-evidence-v1.json` 包含 10 篇论文、100 道中文问题、参考答案和 120 个原文或单元格锚点。开发组和保留组按论文分开，共 51 题和 49 题。标注由开发助手对照原件整理，尚待独立人工复核。Ma 的 RNN 输入问题在本轮用作公开诊断案例，保留组不宜解释为盲测。

在含有这 10 份相同 PDF、抽取结果和 Wiki 索引的副本上运行。工作目录为仓库根目录。

```bash
source .venv/bin/activate
python benchmarks/research_evidence.py --workspace /path/to/library --verify-fixture
python benchmarks/research_evidence.py --workspace /path/to/library --top-k 5 --candidate-budget 40 --output /tmp/research-evidence.json
```

- A0 只搜原文，A1 只搜 Wiki，A2 保留并行检索。A3 单独为论断排序，A4 增加 Wiki 定向召回并保留全库原文，A5 检查要点并最多补查一次。`A5-no-independent`、`A5-no-retry`、`A5-untargeted` 分别考察独立通道、补查和补查方向。
- 75 道有原文片段的题用于文本 Recall@5 和 MRR。同一论文、页码和经原件核验的区间覆盖参考片段至少一半才计命中。跨论文题逐锚点评分并先在题内平均。原文缺口题按旧库已支持论断的区间选取，可能存在措辞不同的同义 Wiki 记录。
- 15 道数值题保留原表行列及单元格 ID，其中 4 道为跨论文比较。另有 10 道无答案题。两类题各自验收。回放逐项报告候选数、补查次数与打包预算，额外原文查询会产生额外本地计算。
- 各策略固定最终候选池上限，`channel_totals` 记录各召回通道的实际查询次数和原始候选量。`retrieved` 按最终检索结果计分，`packed` 按字符预算内进入模型上下文的证据计分。回放校验运行前后的原件、索引及检索代码指纹。
- 线上抽检通过现有 HTTP/SSE 服务调用已配置的模型。以下命令会使用 DeepSeek API 额度。`original_locations` 逐个回查正文引用；数字或结论是否完整正确，还需对照参考答案。

```bash
python benchmarks/research_evidence_online.py --base-url http://127.0.0.1:8765 \
  --strategy A5 --ids RW-005 RW-021 RW-042 RW-081 --output /tmp/research-evidence-online.json
```

本轮实测包含九组离线对照、真实 DeepSeek 问答、历史论断迁移与跨论文表格验收。[2026 年 11 月 26 日验收报告](results/trustworthy-evidence-20261126.md)

## 科研问答 B0–B5 与 Oracle

以同一实际 A2 候选池比较回答策略。下列命令需在含相同 PDF、解析记录、Wiki 和已配置 DeepSeek 的工作区运行。`freeze` 会验证 Oracle 对应的原件；`replay` 与 `grade` 会产生在线模型用量。将本轮原始证据和下发提示保存在 Git 忽略的私有目录。已存在的快照不会覆盖，回放会跳过已有结果，复测需要新目录。

```bash
mkdir -p tmp/qa-policy-run/.baseline
git archive 6c22207 | tar -x -C tmp/qa-policy-run/.baseline
PYTHONPATH="$PWD/tmp/qa-policy-run/.baseline" python benchmarks/answer_policies.py freeze --root . --directory tmp/qa-policy-run
PYTHONPATH="$PWD/tmp/qa-policy-run/.baseline" python benchmarks/answer_policies.py replay --root . --directory tmp/qa-policy-run --groups B0 oracle-B0
python benchmarks/answer_policies.py replay --root . --directory tmp/qa-policy-run --groups B1 B2 B3 B4 B5 oracle-B5
python benchmarks/answer_policies.py controls --root . --directory tmp/qa-policy-run --groups B3 B5
python benchmarks/answer_policy_grading.py grade --root . --directory tmp/qa-policy-run --groups B0 B1 B2 B3 B4 B5 oracle-B0 oracle-B5
python benchmarks/answer_policy_grading.py summary --root . --directory tmp/qa-policy-run --groups B0 B1 B2 B3 B4 B5 oracle-B0 oracle-B5
```

默认最多同时运行 3 题，可传 `--workers 1` 顺序调用。可以用 `--ids overview accuracy` 选题。评分模型看到最终答案、题目要点、实际编号和原文，对策略组名盲评。问答调用与评分调用分开统计，供应商未返回用量的流式调用记为缺失。[六组实测和 Oracle 结果](results/answer-policies-20261126.md)
