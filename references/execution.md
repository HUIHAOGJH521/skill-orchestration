# 执行

计划由 `sk-orch build` 和 MCP `skill_plan` 生成，两边对同一任务必须得到同一 DAG。执行由 `sk-orch run` 和 `skill_run` 完成，不把节点交回宿主。

## 策略

- `efficiency_first`：只保留真实数据依赖，同一批里能并行的只读节点放在一起。
- `quality_first`：检查、审计、测试、审查类节点排在产出节点之后。
- `simplicity_first`：默认。去掉高增益旁路，只留最短路径。

Kahn 算法发现环就拒绝计划。`input_bindings` 必须指向已选上游的输出字段。`conflicts_with` 不能同时出现在计划里。

## 节点顺序

每个要跑的节点严格按这个顺序：

1. 绑定输入。`{变量}` 用这份输入渲染 `resource_key`。
2. 审批。`read_only: false` 未经批准就失败，脚本不会启动。
3. 加锁。同一渲染后的 `resource_key` 用本地文件锁串行。同批只读节点用 asyncio 并发，不加这把锁。
4. 执行。`llm_only` 走可替换 LLM 端口，单次结构化输出，不跑脚本。`script_only` 在受限子进程跑 `entrypoint`，stdin/stdout 为 JSON，工作目录限在该 skill 内，环境变量只留白名单。`hybrid` 最多 `max_turns` 轮，且只能跑声明的入口脚本。
5. 校验输出包含 `io_schema.outputs`。
6. 单节点输出超过 4KB 时全文落盘并记录 SHA-256，下游只拿摘要和路径。
7. 写凭证。`sk-orch receipt` 查看。`sk-orch resume --task-id <dag_id>` 与 MCP `skill_resume` 按凭证续跑：没有历史凭证就拒绝。skill 文件 SHA-256 未变且上游也不必重跑的节点复用旧凭证，不再执行。上游要重跑时，自身 SHA 没变的下游也重跑。

## 失败

- 非关键失败记 `degraded`，输出留空，不编造成功结果。下游可以继续使用其他已经成功的结果。
- 关键失败记 `failed`。依赖它的节点记 `skipped`。
- `idempotent: true` 时失败最多再试一次。否则不重试。
