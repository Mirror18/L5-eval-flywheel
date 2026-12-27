# L5 评测飞轮 · 文档架构导航

> 本文档是 L5 评测飞轮（L5-eval-flywheel）的知识库总入口。知识库严格遵循 **Diátaxis 四象限** 组织，确保不同诉求的开发者能够快速精准定位信息。

**当前状态**：P0–P6 全部完成（`.venv/bin/python -m pytest -q` → `92 passed`）；
各阶段目标、交付、问题与解决记录见文末[阶段报告索引](#阶段报告索引)。

---

## 知识库全景导航 (Diátaxis)

```
                            面向学习 (Learning-oriented)
                                        │
                 Tutorials (新手教程)   │   Explanation (原理解析)
             从零构建与跑通首个评测闭环   │   评测飞轮哲学与 Judge 偏置缓解
                                        │
      实践导向 ────────────────────────┼──────────────────────── 理论导向
     (Practical)                        │                        (Theoretical)
                 How-To (实操指南)      │   Reference (参考手册)
             沉淀Badcase/CI门禁/自建指标 │   指标口径定义/Schema/CLI字典
                                        │
                            面向信息 (Information-oriented)
```

---

## 四象限文档清单与规划

### 1. Tutorials (新手教程，`docs/tutorials/`)
面向初学者，提供手把手、包含全部预期输出的完整实验路径：

- [从零跑通评测飞轮 (Quickstart)](tutorials/quickstart.md)
  - 学习如何安装依赖、配置离线 Mock 或本地环境、运行自带示例评测用例集、查看控制台摘要与渲染出的 Markdown 报告。
- [端到端串联 L2 Agent 实战评测](tutorials/e2e-with-l2.md)
  - 引导开发者连通本地真实 L2 Agent 服务，发起一轮完整评测，观察 Trace 捕获、评分计算与最终报告归档。

### 2. How-To Guides (操作指南，`docs/how-to/`)
面向解决具体工程问题，提供步骤明确、直奔主题的操作方案：

- [如何从 Trace 自动化沉淀 Badcase 为评测用例](how-to/import-badcases.md)
  - 指导如何使用 `eval import-badcase` 命令扫描 `$AICODING_TRACE_DIR`，提取运行故障点并转为回归测试用例。
- [如何在 GitHub Actions 中配置 PR 质量门禁](how-to/configure-ci-gate.md)
  - 提供标准的 CI 工作流模板，解析如何对比基线（Baseline）、配置允许滑坡阈值（Tolerance）、在指标倒退时阻断 PR。
- [如何编写自定义评分器 (Custom Scorer)](how-to/add-custom-scorer.md)
  - 讲解如何继承 `BaseScorer` 扩展领域特定的打分逻辑（如严格正则提取、复杂业务校验逻辑等）。
- [如何执行多版本回归对比与退化排查](how-to/diff-against-baseline.md)
  - 说明如何利用 `eval compare` 对比不同模型或 Prompt 版本的评测报告，快速定位退化用例集。

### 3. Reference (参考手册，`docs/reference/`)
面向快速查阅，提供不带任何修饰的权威事实标准：

- [核心指标口径与计算公式标准](reference/metrics.md)
  - 权威定义：工具选择准确率（Precision/Recall/F1）、参数匹配率（Jaccard/Exact Match）、任务完成率、引用准确率及 LLM-as-a-judge 判定细则。
- [评测套件与用例 YAML Schema 规范](reference/suite-spec.md)
  - 详细定义 `suite.yaml` 的每一个字段类型、默认值、必填性及示例。
- [评测报告 JSON 数据字典 (Report Schema)](reference/report-schema.md)
  - 完整记录导出的 `report.json` 数据结构、分项明细以及 Delta 差值字段。
- [Trace 协议与 kind=eval 规范](reference/trace-spec.md)
  - 明确评测系统所产生的 Trace 事件格式规范及与全栈 Trace 的关联树构造。
- [CLI 命令行参数与退出码完全速查](reference/cli.md)
  - `eval` 命令全量子命令、Flag 参数详解与退出码（0/1/2）对应关系。
- [存储设计（无数据库）](reference/storage.md)
  - 套件 YAML、报告 JSON/Markdown、基线 JSON 与 Trace JSONL 的文件布局、Schema 索引与生命周期。

### 4. Explanation (原理解析，`docs/explanation/`)
面向深入理解，阐述背后的架构权衡、技术挑战与设计哲学：

- [评测飞轮闭环机制与工程价值](explanation/eval-flywheel-concept.md)
  - 阐述为何传统静态单测无法度量 Agent、如何通过「运行 → 捕获 → 沉淀 → 评测 → 阻断 → 优化」形成自增飞轮。
- [LLM-as-a-judge 体系与偏置缓解机制](explanation/llm-judge-design.md)
  - 深度解析位置偏置 (Position Bias)、冗长度偏置 (Verbosity Bias) 的成因与在 Prompt/结构化输出层面的缓解对策。
- [高可复现性评测保障策略](explanation/reproducibility.md)
  - 讲解在面对大模型天然随机性时，如何通过固定种子、零温控制、确定性上下文切片获得高度可信的评分。
- [根因归因与自动化优化建议生成算法](explanation/failure-attribution.md)
  - 介绍失败用例的多维度归因聚类算法及规则驱动的优化建议生成机制。
- [测试设计与测试目录架构](explanation/testing-architecture.md)
  - 测试分层、离线确定性策略、目录架构、MockTarget/httpx 替身与扩展规范。

---

## 文档维护准则

1. **事实统一**：若指标口径、CLI 参数、协议格式发生变动，优先就地更新 `reference/` 下的规范文件，再同步更新代码与测试。
2. **代码示例可测**：所有 Markdown 文档中的 CLI 命令与 YAML 示例必须在本地通过冒烟校验，严禁伪代码或过期命令残留。
3. **语言风格**：术语统一规范（如统一使用“评测套件”、“基线报告”、“回归门禁”等标准词汇），行文精炼严谨。

---

## 阶段报告索引

每个研发阶段均产出「目标 / 做了什么 / 遇到的问题与解决 / 验收对照」四段式阶段报告，位于 `docs/phase-reports/`：

- [P0 架构制定与工程初始化](phase-reports/P0-架构与工程初始化.md)
- [P1 领域数据模型与配置体系](phase-reports/P1-领域数据模型与配置体系.md)
- [P2 目标适配器与异步执行编排引擎](phase-reports/P2-目标适配器与异步编排引擎.md)
- [P3 多维评分器矩阵](phase-reports/P3-多维评分器矩阵.md)
- [P4 Trace 采集、沉淀与失败归因分析](phase-reports/P4-Trace采集沉淀与失败归因.md)
- [P5 报告生成、基线对比与 CI 回归门禁](phase-reports/P5-报告基线与CI回归门禁.md)
- [P6 工业级用例集、全套文档与综合验收](phase-reports/P6-工业级用例集与综合验收.md)
