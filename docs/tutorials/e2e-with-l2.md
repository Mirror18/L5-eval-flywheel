# 端到端串联 L2 Agent 实战评测

> 面向已能启动 L1 模型网关与 L2 Agent 运行时的开发者：用标准 34 条用例对真实 L2 做评测，
> 观察 Trace 关联、报告生成、基线对比与门禁判定。

---

## 1. 前置条件

1. 父仓库 `aicoding` 的 L1 网关与 L2 Agent 运行时可用（契约见父仓库 `docs/integration.md`）：
   - L1 网关 `:8100`，OpenAI 兼容 `/v1/chat/completions`，需要已签发的 API Key；
   - L2 Agent 运行时 `:8200`，提供 `POST /v1/runs` 与 `GET /healthz`，模型调用走 L1。
2. 本仓库已完成安装（见 `docs/tutorials/quickstart.md` 第 1 节）。

父仓库参考启动方式（按各自仓库文档为准）：

```bash
# L1 模型网关（默认监听 127.0.0.1:8100）
cd ../L1-model-gateway
.venv/bin/python -m gateway serve

# L2 Agent 运行时（默认监听 127.0.0.1:8200）
cd ../L2-agent-runtime
cp docs/config.example.toml agent.toml   # 按需修改
.venv/bin/agent check
.venv/bin/agent serve --host 127.0.0.1 --port 8200
```

确认服务健康：

```bash
curl -fsS http://127.0.0.1:8200/healthz
curl -fsS http://127.0.0.1:8100/healthz
```

---

## 2. 注入环境变量

```bash
cd ../L5-eval-flywheel
export AICODING_TRACE_DIR=./traces
export AICODING_GATEWAY_URL=http://127.0.0.1:8100/v1
export AICODING_GATEWAY_KEY=<你的 L1 API Key>
export AICODING_AGENT_URL=http://127.0.0.1:8200
```

可选配置（也可写入 `eval_config.toml`，环境变量优先）：

```toml
judge_model = "qwen3-0.6b"
judge_temperature = 0.0
judge_seed = 42
concurrency = 3
timeout_s = 30.0
```

> 若暂时没有 Key，可加 `--no-judge` 或留空 Key 自动禁用 Judge；其余本地评分维度仍可用。

---

## 3. 执行评测

先用少量用例或直接使用标准套件：

```bash
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target http://127.0.0.1:8200 \
  --report reports/l2-latest
```

执行过程：

1. CLI 预检 `GET http://127.0.0.1:8200/healthz`，不可达则退出码 `2`；
2. 并发（默认 3）下发 `POST /v1/runs`，每个用例透传独立 `X-Trace-Id: tr_eval_<16hex>`；
3. 收集目标结果并按四维评分（Judge 经 L1 `/v1/chat/completions`，`temperature=0.0`, `seed=42`）；
4. 读取 `$AICODING_TRACE_DIR` 中同一 `trace_id` 的 L2 Trace 构建调用树（供引用/归因与
   `CaseResult.trace_found` 使用），并以 `layer=L5, kind=eval` 追加评测自身事件；
5. 生成 `report.json` / `report.md` / `failed_cases.json` 并按门禁返回退出码。

---

## 4. 查看结果与 Trace 关联

```bash
# 查看 Markdown 报告
sed -n '1,80p' reports/l2-latest/report.md

# 查看单条失败用例的完整结果
python - <<'PY'
import json
data = json.load(open("reports/l2-latest/report.json"))
print("总分:", data["summary"]["total_score"])
for case in data["case_results"]:
    if not case["passed"]:
        print(case["case_id"], case["total_score"], case["failure_tags"])
PY

# 在 Trace 目录中查找评测事件（layer=L5, kind=eval）
grep '"layer": "L5"' traces/trace.jsonl | head -3
```

同一 `trace_id` 下 L2 的 `agent_run` / `llm` / `tool` 事件与 L5 的 `case_evaluate` 事件可组成一棵调用树；
`CaseResult.trace_found=true` 表示成功读取到目标链路。

---

## 5. 生成真实基线并接入门禁

参考基线 `baselines/l2_baseline.json` 来自离线 Mock 模拟，只用于演示与离线冒烟；
接入真实 L2 后应重新生成团队基线，例如在稳定版本上：

```bash
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target "$AICODING_AGENT_URL" \
  --report reports/l2-baseline
cp reports/l2-baseline/report.json baselines/l2_baseline.json
```

之后每次变更（Prompt/工具/模型）重跑并对比基线：

```bash
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target "$AICODING_AGENT_URL" \
  --baseline baselines/l2_baseline.json \
  --report reports/l2-latest
# 低于阈值或相对基线退化时退出码 1，可接入 CI
```

> 对比时请保持 Judge 启用状态与模型一致，避免维度集合变化导致部分对比规则跳过；
> 切换 Judge 模型或增删维度后应重建基线。

---

## 6. 评测 L3 工作流（可选）

```bash
cd ../L3-workflow-orchestration
.venv/bin/python -m workflow_engine serve    # 默认 :8300

cd ../L5-eval-flywheel
.venv/bin/python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target-kind workflow \
  --target http://127.0.0.1:8300 \
  --workflow-id <已注册的工作流 ID> \
  --report reports/l3-latest
```

`WorkflowTarget` 会触发 `POST /v1/workflows/{id}/runs`、轮询 `GET /v1/runs/{run_id}` 并聚合步骤输出中的
最终答案、工具调用、Token 用量与引用。若工作流进入 `SUSPENDED`（等待人工审批），该用例会以明确错误
标记失败而不会挂死。

---

## 7. 常见问题

| 现象 | 处理 |
|---|---|
| 退出码 2 且报 `TargetUnavailableError` | 目标 `/healthz` 不可达；检查 L2 是否启动、端口与 `--target` 是否一致 |
| 报告 `reproducibility.judge_enabled=false` | 未设置 `AICODING_GATEWAY_KEY` 或传了 `--no-judge` |
| Judge 大量 `judge_fallback` | 检查 L1 网关 `/v1/chat/completions` 可用性、Key 权限与 Judge 模型名 |
| 所有用例 `trace_found=false` | L2/L5 未共享同一 `AICODING_TRACE_DIR`，或目标未透传 `X-Trace-Id` |
| 门禁 `baseline_total_drop` 失败 | 当前版本相对基线回落超过 `max_total_drop`，查看报告失败聚类与建议 |
