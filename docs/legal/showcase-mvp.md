# 公安法律知识与案例检索平台：V1.1 展示集成（第二阶段）

> **实现状态：可运行的本地演示 MVP。** 不等于完整 V1.1 交付，更不是正式公安执法业务系统。用户提供的详细设计文档是范围依据；此文件给出已落地代码、数据导入方法、限制及验证流程。

## 1. 实现范围与视觉设计

基于 `feature/police-legal-wiki`，保留 ResearchWiki 原科研功能，法律服务仍需通过环境变量显式开启。Web 演示入口为 `http://127.0.0.1:8765/legal-demo`，同一个 FastAPI 进程与数据库，不开第二套 RAG 服务。

UI 采用用户选定的六张页面参考的视觉语言：深蓝侧边栏、蓝白渐变标题栏、统计卡片、检索过滤区、左右主从详情、图谱节点、对话与来源侧栏。使用纯 CSS、HTML、原生 JavaScript 实现，而不是把图片作为不可交互的页面。保留“演示原型（非正式执法系统）”标识。

| 页面 | 已落地交互 | 数据边界 |
|---|---|---|
| 首页总览 | 实时查询法规版本/程序/案例入库数量、快捷入口、示范问题、当前会话操作记录 | 没导入时展示真实 0/未连接，不使用视觉参考中的虚构数量 |
| 法律知识库 | 已审条款关键词和指定日期筛选、详情、原文跨度、发布机关链接 | 只读通过来源及版本审核的文档，其他文件不进入默认结果 |
| 执法程序指引 | 已审程序查询、字段分类、引用法规原文 | 程序先人工录入、绑定已审条文、再人工批准，不自动出具执法决定 |
| 相似案例检索 | LeCaRD 样本选择/案情自由检索、排序、详情和原始 JSON 文件位置 | 首期字符 N-gram BM25；原数据不自带争点标签；评分非概率 |
| 知识图谱 | 法规→条文、条文→已审核程序的受控关系、点击节点展示关联 | 不自动从 LeCaRD 文本猜测法条适用；候选实体关系抽取尚未实现 |
| 智能问答 | 意图计划驱动的来源片段汇总、法律/程序/案例引用栏、证据不足提示 | **规则式摘录**，不是已完成的 LLM 法律推理问答；不构造无出处法律结论 |
| 系统设置 | 本地令牌连接、法规原件上传、人工审核、程序知识创建及审核、LeCaRD 导入命令 | 单令牌仅适合本机演示，不等于 RBAC |

## 2. 具体复用来源

- **llm-wiki**：继续复用 `researchwiki/parsing/registry.py:parse_document()`、`researchwiki/index/database.py:Database`、来源校验及 Web 主服务 `researchwiki/web`。新增法律域 SQL 表均使用既有 `Database.conn`。
- **TrustRAG**：仅参考通用查询扩展、问题拆解思想；本阶段仍使用第一阶段 `legal/query/intent_router.py` 的规则意图计划，没有集成其网络搜索或 LLM 规划执行器。
- **law-kg**：参考法规层级、实体/关系约束思想。法规按条原文及跨度解析由 `legal/ingestion/legal_document_parser.py` 独立实现；尚未引入自动概念抽取。
- **LeCaRD**：[原始数据与结构说明](https://github.com/myx666/LeCaRD)。本阶段直接适配官方候选字段 `writId`、`writName`、`ajId`、`ajjbqk`、`pjjg`、`qw`；与 LegalGraphRAG 的自动图推理、LeCaRD 重排序训练模型不同。**不在本项目仓库重新发布 LeCaRD 原始案例压缩包**。
- **LegalGraphRAG**：案例—法律关联方法仅留作后续可选拓展；目前无自动案例到法条的关系发现，避免示例数据制造错误司法因果。

## 3. 本地启动

```bash
git switch feature/police-legal-wiki
python -m pip install -e '.[dev]'
rw --root ./legal-workspace init
export RESEARCHWIKI_ENABLE_LEGAL=1
export RESEARCHWIKI_LEGAL_API_TOKEN="$(python -c 'import secrets; print(secrets.token_hex(24))')"
rw --root ./legal-workspace web --host 127.0.0.1 --port 8765
```

在本地浏览器访问 `http://127.0.0.1:8765/legal-demo`，点击右上角“本地演示”，输入环境变量里的令牌。**令牌只保存在浏览器当前页面 JS 运行内存**，刷新需要重新输入。请勿开放公网端口，勿在仓库中提交令牌，勿输入未授权案卷。未开启 `RESEARCHWIKI_ENABLE_LEGAL=1` 时新页面、API 均不注册。

## 4. LeCaRD 正式数据导入步骤

官方数据说明：<https://github.com/myx666/LeCaRD>。建议直接从其 `data/candidates` 目录读取 `candidates1.zip`、`candidates2.zip`；导入器只读取 ZIP JSON，不解压，因此不存在 ZIP 路径穿越写文件的风险。官方 `query.json` 为 JSONL，可选加载检索演示查询。

```bash
python -m researchwiki.legal.cases.cli \
  --root ./legal-workspace \
  --candidates /绝对路径/LeCaRD/data/candidates \
  --queries /绝对路径/LeCaRD/data/query/query.json \
  --limit 500
```

返回导入数量、查询数量、跳过记录数等统计。候选案例统一按 `writId`（优先）等生成稳定 ID；遇到相同 ID 对应不同正文时拒绝覆盖。原始 ZIP 名称、成员路径、记录内容哈希保留在数据表和详情页，可回查原始数据。

- 导入范围 `--limit` 为 1–1500；推荐展示 200–500。全库检索当前有 1500 篇候选扫描上限，**不是**面向 43,000+ 全文档的高性能服务。
- 如果候选的内层目录与 query.ridx 一致，则记录相应候选池；若不一致，UI 明确回退“当前导入的案例全库检索”，不可把全库排序当作官方固定候选池评测。
- 未导入官方相关性标签；没有提供 NDCG/Recall 指标，也不自动把未标注案例判为无关。
- LeCaRD 为**刑事司法类案**语料，不能用于替代公安行政执法程序法律规范。
- 测试程序所用案例为**人工合成的单元测试 fixture**，不会自动作为真实 LeCaRD 案例进入用户数据库。

## 5. 现行法律知识库和 Procedure Wiki 构建

优先从官方发布机关或国家法律法规数据库取得允许使用的法规原文 PDF/DOCX/TXT。可经“系统设置”上传原件，填写准确的法规名称、版本说明、发布机关、权威原文网址及适用日期，上传状态为 `pending_review`。操作员须核对来源和条款后显式审批，原始文本更改或解析器版本变更会使已有审核失效。

Procedure Wiki 可以在设置页面从已审核条文中选择适用法律依据，人工录入适用条件、审批、办理步骤、期限与例外，审核后展示。**不要依据合成演示样本或模型猜测生成正式的程序要求。**

## 6. API 摘要

首期延续 `/api/v1/legal/` Bearer 保护；在原 `api.py` 中新增：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `demo/overview` | 各类真实入库数量 |
| GET | `laws/search` | 已审法条文本与时点查询 |
| GET | `laws/{version_id}` | 已审法规版本的全文与跨度 |
| POST/GET | `procedures` | 提交待审 Procedure、查看可检索 Procedure |
| POST | `procedures/{id}/review` | 人工审核程序知识 |
| GET | `procedures/{id}` | 查看已审程序和对应的条文来源 |
| GET | `cases/queries` | 已导入 LeCaRD 查询列表 |
| POST | `cases/search` | 对已导入候选运行可解释 BM25 召回 |
| GET | `cases/{id}`、`cases/{id}/wiki` | 案例详情、结构化原始字段 Wiki |
| GET | `graph` | 已核验法规—条文—程序关系图 |
| POST | `qa/ask` | 意图路由+证据片段汇总（非模型推理） |

## 7. 测试、边界与下个阶段

```bash
node --check researchwiki/legal/web/app.js
python -m pytest -q tests/test_legal_foundation.py tests/test_legal_showcase.py
python -m pytest -q
```

新测试覆盖 ZIP 入库安全、查询样本、来源追溯、同一候选去重、字符级召回、法规审核前不可检索、审后来源失效、程序审核及受控图谱、无证据时问答不编造。`tests/test_legal_application_integration.py` 需在完整仓库 CI 下运行，检查原系统路由不变、`/legal-demo` 静态资源存在、空库行为正确等。

当前**尚未完成**：真正经过人工核验的法规和公安程序语料装载、LeCaRD 官方完整 500 篇候选下载到本地、知识图谱候选边自动抽取、完整 Law/Procedure/Case 双向导航、Dense/RRF 法律多源索引、案例交叉编码器重排、LLM 法律回答、生产 RBAC 和业务试点。因此验收定位为“可实际载入并演示数据的交互 MVP”，不是最终 V1.1 法律检索质量或合规上线结论。
