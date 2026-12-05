# 科研知识提取专项评测

## 评测目标

将原文定位、实体识别、论文内身份融合、科研关系抽取和知识属性覆盖分开测量。默认复用 [既有证据题集](fixtures/research-evidence-v1.json) 的10篇论文及69个唯一文本锚点；其中开发34处、留出35处。题集中表格单元格锚点不参加本评测。原参考答案由助手整理，独立人工复核尚待完成。它不是完整知识抽取金标，不能据此报告实体及关系 Precision/F1。

## 运行方式

从项目仓库执行（使用现有虚拟环境），准备含同一批原件和已完成抽取缓存的独立工作目录。先停止该目录的写入，避免运行过程中更新文件：

```bash
python -m benchmarks.knowledge_extraction --template --output knowledge-gold.json
python -m benchmarks.knowledge_extraction \
  --run A=/path/to/baseline-snapshot \
  --run D=/path/to/improved-snapshot \
  --output extraction-report.json
```

命令不会下载文献、调用模型或修改抽取和审核缓存；缺失或变化的原件、错误的锚点、不同解析器等直接报错，不作为漏抽取计分。默认基准只报告原文覆盖和候选数量。若已经人工核对并填写独立金标，可增加 `--gold knowledge-gold.json`。也可以用 `--fixture` 指定同格式的新冻结锚点集。

## 人工标注合同

模板中每篇论文包含 source_id 和五个 labels 家族。逐项补充后再将 对应家族的 complete 设为 true；未穷尽时必须保持 false。每个标签形如：

```json
{
  "key": ["method", "原文中的方法全称"],
  "anchors": [
    {"page": 1, "start": 120, "end": 148, "text_sha256": "对应解析原文 UTF-8 字符片段的 SHA-256"}
  ]
}
```

上面仅是格式例子，不能作为真实金标。论文层可记录 parser 对象，含 parser_id 和 parser_version。原文锚点使用当前解析器输出，字符偏移从0开始、end 不包含末尾字符，PDF页码从1开始。具体键如下：

| 家族 | key 结构 |
| --- | --- |
| mentions | [type, 原始称谓] |
| entities | [type, 期望统一后的标准名称] |
| aliases | [type, 明确简称, 明确全称] |
| relations | [source_type, source_name, predicate, target_type, target_name] |
| details | [type, 标准名称, 属性字段] |

Paper 作为关系主语或属性对象时，用其 source_id 作为 name。关系方向、端点类型见 researchwiki/relations.py，属性见 extraction/evidence.py 的 DETAIL_FIELDS。标注在论文级别进行，不因成页规则或图谱筛选删掉原文事实。标准名称采用同类型的规范空白及大小写匹配；不自动按预测的别名合并金标。基础导入也能评测，但报告明确保留其 mode。完整标注的微平均只覆盖实际标注的论文；部分标注只计算 Recall（无分母时为 null）。

## 指标及对照

- 文本锚点覆盖：任意单个同源同页、经当前原文定位核对的片段覆盖冻结锚点至少一半。分别记录 located_claims、supported_claims、located_details、located_fields；不等同于语义正确率。
- 关系：在当前核验与谓词绑定规则下的源内语义关系，先于 Wiki 成页粒度。参考文献引用及派生导航不计入该项。
- 属性：已定位的结构化知识属性键，不评价解释文字的科学真实性。
- 原件、抽取缓存、Claim 缓存与解析器身份摘要随报告保存。比较必须使用同一组原件、同一解析器、同一人工金标；全库实体治理规则也应固定。

建议独立运行 A（原分块抽取）、B（论文内归一）、C（统一关系约束）、D（定向补充）四臂。每个阶段保存独立缓存快照，记录版本、模型、提示、预算、用户主动补充范围和实际 Token 使用量，不把当前重放验证器的结果称作旧版本在线运行结果。评测器不会自动生成四组不同抽取结果。固定资料不应混入开发与留出标签。

当前只提供可复现评测程序和已有真实参考锚点的入口。新增测试用受控文本和冻结人工模拟标签验证指标、身份及原文约束；尚未执行真实论文缓存的四臂对照，不提供未经实际运行的结果。
