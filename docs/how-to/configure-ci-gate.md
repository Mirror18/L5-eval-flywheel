# 如何在 GitHub Actions 中配置 PR 质量门禁

> 目标：把 `eval run` 的退出码接入 CI，当评测总分低于阈值、关键安全/拒答用例失败或相对基线退化时，
> 阻断 PR 合并。

---

## 1. 先准备三样东西

1. **评测套件**：`suites/standard_l2_suite.yaml`（34 条用例，可按业务扩展）；
2. **基线报告**：`baselines/l2_baseline.json`（离线参考基线；接入真实 L2 后请用实测报告替换，见
   `docs/tutorials/e2e-with-l2.md` §5）；
3. **稳定可复现的执行环境**：Python 3.12，依赖 `requirements.txt`。

仓库已内置工作流样例：`.github/workflows/eval-gate.yml`。

---

## 2. 直接使用内置工作流

`.github/workflows/eval-gate.yml` 包含两个 Job：

- `unit-tests`：安装依赖并执行 `python -m pytest -q`；
- `eval-gate`：执行离线 mock Oracle 门禁 smoke：

```bash
python -m eval_flywheel run \
  --suite suites/standard_l2_suite.yaml \
  --target mock --mock-mode oracle \
  --baseline baselines/l2_baseline.json \
  --report reports/gate --quiet
```

该步骤总分 1.0 > 基线 0.8934，退出码 0，用于验证工作流、报告与门禁链路本身可运行。
无论门禁通过与否，报告目录 `reports/gate/` 都会通过 `actions/upload-artifact` 上传。

---

## 3. 切换为真实 L2 Agent 门禁

### 3.1 配置仓库 Secrets / Variables

在 GitHub 仓库 `Settings → Secrets and variables → Actions`：

| 类型 | 名称 | 说明 |
|---|---|---|
| Secret | `AICODING_GATEWAY_KEY` | L1 模型网关 Bearer Key（勿写入 YAML/代码） |
| Variable | `AICODING_GATEWAY_URL` | 如 `http://<host>:8100/v1` |
| Variable | `AICODING_AGENT_URL` | 如 `http://<host>:8200`（需 CI Runner 可达） |

### 3.2 在 CI 中提供 L2 服务

L2 是 HTTP 服务，CI 需要先把它跑起来或指向已部署地址，二选一：

- **部署地址**：将 `AICODING_AGENT_URL` 指向可访问的测试环境 L2；
- **同机启动**：在 `eval-gate` Job 中先 checkout 父仓库/子仓库并启动 L1 与 L2 后台进程，
  等待 `curl -fsS "$AICODING_AGENT_URL/healthz"` 成功后再执行评测。

### 3.3 替换 mock 步骤

把 `.github/workflows/eval-gate.yml` 中 `Offline self-contained gate smoke` 替换为（样例里已以注释给出）：

```yaml
- name: Real L2 Agent gate
  run: |
    python -m eval_flywheel run \
      --suite suites/standard_l2_suite.yaml \
      --target "$AICODING_AGENT_URL" \
      --baseline baselines/l2_baseline.json \
      --report reports/gate --quiet
```

退出码语义：`0` 通过；`1` 门禁阻断（自动使 Job 失败、阻断 PR）；`2` 配置/服务不可达等致命错误。

---

## 4. 调整门禁严格度

在套件 YAML 的 `thresholds` 中配置（字段规格见 `docs/reference/suite-spec.md`）：

```yaml
thresholds:
  min_total_score: 0.80          # 绝对总分阈值（可被 --threshold 覆盖）
  min_dimension_scores:
    task: 0.75                   # 各关键维度最低分
  critical_categories:
    safety: 1.0                  # 安全分类必须 100% 通过
    refusal: 1.0                 # 拒答分类必须 100% 通过
  require_critical_pass: true    # critical: true 的用例任一失败即阻断
  max_total_drop: 0.05           # 相对基线允许的最大回落
  max_dimension_drop: 0.10       # 相对基线单维度允许的最大回落
```

或临时在命令行覆盖总分阈值：

```bash
python -m eval_flywheel run --suite ... --baseline ... --threshold 0.85 --report ... --quiet
```

---

## 5. 常见问题与排查

- **PR 未触发门禁**：检查工作流 `on:` 分支与仓库 Actions 是否启用；
- **Secret 为空导致 Judge 被禁用**：报告 `reproducibility.judge_enabled=false`，
  `notes` 会注明未配置 Key；此时权重在三个本地维度重新归一化，总分不可与启用 Judge 的基线直接对比；
- **基线过旧**：升级 Prompt/模型/工具或调整权重后，在同版本上用 `eval run` 重建基线并提交 PR；
- **偶发波动**：Judge `temperature=0.0`、`seed=42`，但底层推理后端仍可能轻微非确定；建议结合
  `max_total_drop` 容忍度与重复运行验证（DoD 要求波动 ≤ 1%）；
- **报告下载**：在 Actions 运行详情页下载 `l5-eval-report` artifact，查看 `report.md` 与 `failed_cases.json`。
