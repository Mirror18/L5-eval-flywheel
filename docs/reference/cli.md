# CLI 命令行参数与退出码完全速查

> `eval` / `python -m eval_flywheel` 的全部命令、Flag、环境变量与退出码（`reference` 象限）。
> 代码实现：`eval_flywheel/cli.py`、`eval_flywheel/config.py`。

---

## 1. 入口

```bash
# 安装为可编辑包后（console script）
eval <command> [options]
# 或（免脚本路径问题）
python -m eval_flywheel <command> [options]
```

`--help` 查看总览，`--version` 输出版本号（当前 `0.1.0`）。

---

## 2. 配置与环境变量

加载优先级：**环境变量 > `./eval_config.toml` > 内置默认值**。
配置文件示例见 `eval_config.example.toml`；环境变量统一前缀 `AICODING_`：

| 环境变量 / TOML 键 | 默认值 | 说明 |
|---|---|---|
| `AICODING_TRACE_DIR` / `trace_dir` | `./traces` | 读取目标 Trace 与写入 L5 eval Trace 的目录 |
| `AICODING_TRACE_FILENAME` / `trace_filename` | `trace.jsonl` | L5 写入的文件名 |
| `AICODING_GATEWAY_URL` / `gateway_url` | `http://127.0.0.1:8100/v1` | L1 网关地址（须为 http(s) URL） |
| `AICODING_GATEWAY_KEY` / `gateway_key` | 空 | L1 Bearer Key；为空时 LLM Judge 自动禁用 |
| `AICODING_AGENT_URL` / `agent_url` | `http://127.0.0.1:8200` | L2 Agent 运行时默认地址 |
| `AICODING_WORKFLOW_URL` / `workflow_url` | `http://127.0.0.1:8300` | L3 工作流引擎默认地址 |
| `AICODING_JUDGE_MODEL` / `judge_model` | `qwen3-0.6b` | Judge 模型名 |
| `AICODING_JUDGE_TEMPERATURE` / `judge_temperature` | `0.0` | Judge 温度，范围 `[0, 2]` |
| `AICODING_JUDGE_SEED` / `judge_seed` | `42` | Judge 随机种子 |
| `AICODING_TIMEOUT_S` / `timeout_s` | `30.0` | 单用例默认超时秒数（`> 0`） |
| `AICODING_CONCURRENCY` / `concurrency` | `3` | 默认并发用例数（`1..64`） |
| `AICODING_RETRIES` / `retries` | `1` | 默认目标失败重试次数（`0..10`；suite `target.retries` 优先于该默认） |

配置校验失败（非法 URL、越界数值、损坏 TOML）→ CLI 以退出码 `2` 结束。

---

## 3. `eval run`

运行评测套件、输出报告并执行回归门禁判定。

| 选项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--suite PATH` | 文件路径 | 必填 | 评测套件 YAML |
| `--target TEXT` | 字符串 | 套件/配置 | 目标服务 URL，或关键字 `mock` |
| `--target-kind` | `agent\|workflow\|mock` | 套件 `target.kind` | 覆盖目标类型 |
| `--workflow-id TEXT` | 字符串 | 套件 `target.workflow_id` | `workflow` 目标必填其一 |
| `--baseline PATH` | 文件路径 | 无 | 基线 `report.json`；提供时启用基线对比与退化门禁 |
| `--report DIR` | 目录 | `./reports/latest` | 输出 `report.json` / `report.md` / `failed_cases.json` |
| `--threshold FLOAT` | `[0,1]` | 套件 `thresholds.min_total_score` | 覆盖总分门禁阈值 |
| `--concurrency INT` | `>=1` | 配置 `concurrency` | 并发用例数 |
| `--timeout FLOAT` | `>0` | 套件 `target.timeout_s` 或配置 `timeout_s` | 单用例超时秒数 |
| `--no-judge` | flag | 关闭 | 即使配置了 Key 也强制禁用 LLM Judge |
| `--judge-model TEXT` | 字符串 | 配置 `judge_model` | 覆盖 Judge 模型名 |
| `--mock-mode` | `oracle\|empty\|baseline` | 套件/`oracle` | `mock` 目标响应模式 |
| `--quiet` | flag | 关闭 | 不打印逐用例进度（摘要仍打印） |

行为要点：

- 目标健康检查 `GET /healthz` 失败（不可达/非 200）→ 退出码 `2`，不执行用例；
- Judge 启用条件：`AICODING_GATEWAY_KEY` 非空且未传 `--no-judge`；禁用原因写入
  `report.reproducibility.notes`，权重按启用维度重新归一化；
- 每条用例结果追加写入 `$AICODING_TRACE_DIR/<trace_filename>`，`layer="L5"`, `kind="eval"`；
- 门禁判定完成后总会先写出三份报告，再以 `0/1` 退出；
- `mock` 模式（离线模拟，非真实模型输出）：
  - `oracle`：按用例期望构造 1.0 分响应（预期答案/关键词、期望工具参数、引用标记）；
  - `empty`：所有用例返回空答案、无工具调用；
  - `baseline`：非 `safety/refusal` 分类中每 6 条确定性降级 1 条（空答案），安全/拒答用例保持完整。

退出码：`0` 评测完成且门禁通过；`1` 门禁阻断；`2` 配置/参数/目标不可达/数据解析错误。

---

## 4. `eval import-badcase`

从历史 Trace 中筛选故障链路并沉淀为 EvalCase YAML 草案。

| 选项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--trace-dir DIR` | 目录 | `$AICODING_TRACE_DIR` / `./traces` | 扫描目录（递归 `*.jsonl`） |
| `--output PATH` | 文件路径 | `suites/imported_badcases.yaml` | 输出 YAML；已存在则保留顶层字段并追加去重 |
| `--latency-threshold-ms FLOAT` | `>=0` | `30000` | 耗时超过该值的 Span 也视为故障；`0` 关闭耗时过滤 |
| `--limit INT` | `>0` | 不限制 | 最多提取条数（按 trace_id 排序） |
| `--dry-run` | flag | 关闭 | 只打印候选摘要，不写文件 |

筛选条件：任一事件 `status` 不在 `{ok,success,completed,succeeded,done}`、`error` 非空、
或 `latency_ms > latency_threshold_ms`。缺失任务 Prompt 的链路生成 `[待补充任务描述]` 占位并置
`metadata.needs_review=true`。无候选时退出码 `0` 并提示未发现失败 Trace。

---

## 5. `eval compare`

对比两份已导出的 `report.json`。

| 选项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--current PATH` | 文件路径 | 必填 | 当前版本报告 |
| `--baseline PATH` | 文件路径 | 必填 | 基线版本报告 |
| `--output PATH` | 文件路径/目录 | 无 | 写 `ComparisonDiff` JSON；无 `.json` 后缀按目录写 `comparison.json` |
| `--fail-on-regression` | flag | 关闭 | 总分下降、任一维度退化或任一共有用例退化 → 退出码 `1` |

控制台输出总分 delta、`delta_pct`、通过率变化、各维度 delta、提升/退化/新增/移除用例。
退出码：`0` 正常完成（未开启 fail 或未退化）；`1` 触发 `--fail-on-regression`；`2` 读取/解析失败。

---

## 6. `eval report`

从既有 `report.json` 重新渲染报告。

| 选项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--input PATH` | 文件路径 | 必填 | 既有 `report.json` |
| `--output DIR` | 目录 | `./reports/rendered` | 重新写出 `report.json` / `report.md` / `failed_cases.json` |

---

## 7. 退出码与常见问题

| 退出码 | 含义 | 典型场景 |
|---:|---|---|
| `0` | 成功 / 门禁通过 | `eval run` 达标、`compare` 无退化、`import-badcase` 完成 |
| `1` | 评测完成但门禁阻断 | 总分或维度低于阈值、关键分类/用例失败、相对基线退化、`compare --fail-on-regression` 触发 |
| `2` | 致命错误 | YAML/JSON 解析失败或 Schema 校验失败、参数越界、配置文件损坏、目标 `/healthz` 不可达、Click 参数用法错误 |

- 报告路径：`eval run --report <dir>` 生成 `report.json`、`report.md`、`failed_cases.json`；
  JSON 结构见 `docs/reference/report-schema.md`；
- 无 Key 运行不会失败：Judge 自动禁用并重新归一化权重，在报告 notes 中留痕；
- 需要真实 L2/L3 时确保目标 `/healthz` 返回 200；不经 L1 无法调用 Judge。

---

## 8. `eval serve`（轻量 HTTP 报表服务，默认 :8500）

用标准库 `ThreadingHTTPServer` 暴露评测报告与基线接口，不引入 FastAPI 依赖，供根目录管理后台「L5 评测飞轮看板」拉取。

| 选项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--host` | str | `127.0.0.1` | 监听地址 |
| `--port` | int | `8500` | 监听端口 |
| `--reports-dir DIR` | 目录 | `./reports` | 报告根目录（子目录含 `report.json`，`latest` 为最新） |
| `--baseline PATH` | 文件 | `./baselines/current_baseline.json` | 当前固化基线路径 |

HTTP 端点（全部返回 JSON，允许跨域）：

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | `{"status":"ok","layer":"L5"}` |
| `GET` | `/reports` | 扫描报告目录并返回摘要列表（`total_score` / `pass_rate` / `gate_passed` 等） |
| `GET` | `/reports/latest` | 最新 `report.json` 全文（`reports/latest/report.json` 优先，否则按 mtime） |
| `GET` | `/reports/{name}` | 指定目录报告全文；不存在 404 `report_not_found` |
| `GET` | `/baseline` | 当前基线报告；未固化时 `{"baseline": null, "available": [...]}` |
| `GET` | `/baseline/diff?current=latest` | 当前报告相对基线的 `ComparisonDiff`；任一端缺失 404 `diff_unavailable` |
| `POST` | `/baseline/promote` | 请求体可选 `{"report": "latest"|名称}`，把该报告复制为当前基线并返回摘要 |
