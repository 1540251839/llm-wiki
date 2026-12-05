<h1 align="center">研知循证 · ResearchWiki</h1>

<p align="center"><strong>面向科研文献的循证知识管理与智能分析工作台</strong></p>
<p align="center">让文献阅读形成知识，让知识积累支撑下一次研究。</p>

<p align="center">
  <a href="https://github.com/1540251839/llm-wiki/actions/workflows/tests.yml"><img alt="自动化测试" src="https://github.com/1540251839/llm-wiki/actions/workflows/tests.yml/badge.svg?branch=main"></a>
  <a href="docs/docker-deployment.md">Docker 本地部署</a> ·
  <a href="docs/user-guide.md">使用指南</a> ·
  <a href="docs/architecture.md">技术架构</a> ·
  <a href="benchmarks/README.md">实验评测</a>
</p>

---

## 项目简介

ResearchWiki 面向科研人员的文献阅读、知识整理和研究分析需求，融合大语言模型、检索增强生成（RAG）与结构化知识 Wiki，帮助用户将分散的论文转化为可阅读、可关联、可追溯、可持续维护的科研知识库。

系统以论文原文为主要事实依据，将模型解读、已核验论断和个人研究思考分开管理。原件、知识页面与研究记录保存在本地；需要模型分析时，按配置调用相应服务。

## 核心功能

| 功能 | 主要能力 |
| --- | --- |
| **文献资源管理** | 导入 PDF、DOCX、Markdown、TXT；按主题、标签、年份、收藏与阅读状态整理资料，支持批量深读。 |
| **科研文献精读** | 原文与结构化解读对照；划词解释、翻译、图表框选、实验表格定位和原文标注。 |
| **知识 Wiki** | 自动组织 Paper、Method、Dataset、Topic 四类页面，支持实体归一、证据核验与增量知识更新。 |
| **科研知识图谱** | 探索论文引用、方法组成与演化、数据集用途及研究主题，区分已核验关系与待核验关联。 |
| **智能科研分析** | 原文检索、任务自适应路由、多智能体增强分析、跨论文比较与回答引用核验。 |
| **研究知识积累** | 保存原文选摘、科研问答、个人理解、研究假设及实验建议，关联已有知识页面。 |

## 快速开始

### Docker 部署（推荐）

安装 Docker Engine / Docker Desktop 和 Docker Compose v2，无需 GPU。

```bash
git clone https://github.com/1540251839/llm-wiki.git
cd llm-wiki
docker compose up -d --build
```

启动后访问 **[http://127.0.0.1:8765](http://127.0.0.1:8765/)**。

首次使用：在「资料库」上传论文，先进行快速导入；如需完整深读或生成式问答，在「系统设置」配置模型 API Key，再主动发起分析。

Docker 基础版默认关闭 BGE 向量检索与重排，原件、Wiki、数据库、笔记、审核和配置均存放在独立持久化卷。详见 [Docker 部署、升级与备份恢复](docs/docker-deployment.md)。

> 请勿直接暴露公网或删除工作数据卷。原生 Python 旧库尚不支持直接跨路径迁移到容器，迁移前请保留原工作区。

<details>
<summary>原生 Python 运行（推荐 Python 3.11）</summary>

```bash
git clone https://github.com/1540251839/llm-wiki.git
cd llm-wiki
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
rw init
rw web --host 127.0.0.1 --port 8765
```

原生运行、其他模型服务、可选 BGE 与参数配置见 [开发与配置参考](docs/development.md)。

</details>

## 工作原理

```mermaid
flowchart TD
    A["科研文献"] --> B["结构解析与原文索引"]
    B --> C["按需知识抽取"]
    C --> D["实体归一 · 论断核验 · 知识编译"]
    D --> E["知识 Wiki 与科研图谱"]
    B --> F["原文检索与证据核对"]
    E -. "可选知识辅助" .-> F
    F --> G["精读 · 科研问答 · 跨论文分析"]
    E --> G
    G --> H["研究笔记与个人思考"]
    H -. "有原文依据的知识建议，用户确认" .-> D
```

**原文可回查，知识可维护，分析有依据。** 知识库默认从原文取证；Wiki 与图谱提供独立的知识组织和探索能力，也可按需辅助分析。原文定位和论断审核不等于证明论文结论本身正确。

技术栈：Python · FastAPI · SQLite / FTS5 · PyMuPDF · PDF.js · Docker

可选增强：BGE-M3 向量检索 · BGE-Reranker-v2-M3 重排 · Docling 结构解析 · 兼容大模型 API

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [使用指南](docs/user-guide.md) | 从导入、精读到问答、图谱与笔记 |
| [Docker 部署](docs/docker-deployment.md) | 启动、配置、持久化、备份恢复及安全边界 |
| [科研知识引擎](docs/knowledge-engine.md) | 分块抽取、实体融合、关系约束、论断核验与 Wiki 编译 |
| [技术架构与数据流](docs/architecture.md) · [数据流](docs/data-flow.md) | 系统分层、处理链路与接口 |
| [开发与配置参考](docs/development.md) | 原生运行配置、可选检索增强、CLI、API 及测试 |
| [学术检索流水线](docs/academic-rag.md) | 检索、融合、重排及原文证据机制 |
| [实验评测](benchmarks/README.md) · [知识抽取评测](benchmarks/knowledge_extraction.md) | 复现方法、历史实验与评测边界 |

## 当前版本与边界

已通过 GitHub Actions 自动化回归和 Linux 真实 Docker 构建、上传、数据持久化、备份恢复验收。自动化测试通过不等于真实论文抽取和问答质量已经得到全面验证。

当前定位为本地单用户科研工作台，不提供公网多用户服务。扫描件需先获得可用文字层；BGE 容器、原生旧库跨路径迁移与 macOS / Windows 真机部署仍需后续验证。调用配置的外部模型或检索服务时，相关材料会发送到该服务。

---

<p align="center"><strong>研知循证 · 让科研知识持续积累</strong></p>
