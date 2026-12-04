# 轻量科研智能体协同改进

本次只调整既有 Supervisor–Researcher、取证及 B3 生成核验流程，不增加外部 Agent 框架或新的模型依赖。

- Open Deep Research: https://github.com/langchain-ai/open_deep_research —— 参考根据中间研究结果继续委派的思路，保持已有预算边界，仅对显式选定/命名多篇论文的常规深度分析增加最多两轮不同缺口补查。
- PaperQA2: https://github.com/Future-House/paper-qa —— 在现有研究者提示中明确论文发现、原文取证、章节和实验条件工具的使用场景，保留现有工具授权、原文哈希检查及注册表。
- GPT Researcher: https://github.com/assafelovic/gpt-researcher —— 参考审核、修订的分离思路。最终生成后，只为已进入上下文且仍遗漏的直接证据要点生成补充陈述。补充仍经过独立的原有 B3 审核，沿用原始引用编号，失败不影响已核验内容。

不是上述仓库的代码移植。新增代码使用本项目已有工具和数据结构。普通问答不变，单篇深度分析及显式传入 coverage/followup 的旧对照路径保持原调度流程（研究者工具提示有小幅改进）。可在 config.yaml 设置 qa.research_refinement: false 恢复旧调度路径。启用时为最终生成/核验预留四次请求（以前为三次），因此可能相应减少探索请求；总请求、读取、上下文及 Token 上限不提高。补充仅处理保守规则可识别且有直接证据的要点，不自动把无原文的结论写入知识库。

测试入口：python -m pytest -q tests/test_lightweight_research_refinement.py tests/test_research_coverage.py tests/test_research_worker_budget.py tests/test_deep_research.py

真实多论文对照和在线模型质量须另行验收；本改动不主张已经获得性能提升。

## 后续修复：导航与 CI 依赖

PR #36 首轮 CI（193）安装 FastAPI 0.165.1 与 OpenTelemetry API 1.46.0，HTTP 请求在 fastapi/telemetry/_asgi.py 处触发 get_logger 签名不匹配，导致 73 failed、20 errors、1202 passed、1 skipped（另 9 个子测试通过）。上一轮成功的 #35 CI 安装 FastAPI 0.165.0 与 OpenTelemetry API 1.45.3。暂时限制这两个依赖的上界，后续确认兼容后再放开。新的全量测试结果以 CI 为准。

原 Wiki 路由统一 replaceState，导致资料库、图谱与 Wiki 深链之间的浏览器返回记录被覆盖。改为用户跳转 pushState、恢复及刷新 replaceState，论文精读页新增返回按钮；无站内历史时回到资料库。新增 Node 路由回归，覆盖 Wiki 连续跳转、原文模式恢复、图谱返回及直接打开深链的情况。真实浏览器尚需验收。
