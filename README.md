# skill-orchestration

Phase 1 嵌入式 Skill 编排内核。任务跨多个 skill 时，先索引 frontmatter，按软硬上限剪枝，融合 policy，再由引擎执行 action DAG。断点续跑复用本地 SQLite 里的凭证。

这不是常驻服务。没有 Postgres、Redis、FastAPI、Worker、热路径缓存或复合 skill 结晶。

## 要求

Python 3.11+、Pydantic v2。测试用 pytest，不访问网络，不调用付费模型。

```powershell
py -3.13 -m pip install -e ".[dev]"
py -3.13 -m pytest
```

## 命令

`sk-orch`（或 `python -m adapters.embedded.cli`）：

- `trust <dir>` 把目录写入本地信任名单
- `index <skills-root>` 扁平索引。未信任目录不进入可执行索引
- `doctor <skills-root>` 拦截缺字段、互斥共存、依赖环、泛化锁键。`doctor --deep` 做同一套严格检查
- `build --skills <dir> --task "..."` 计划
- `run --skills <dir> --task "..."` 执行。写节点默认要确认，`--auto-approve` 才跳过
- `receipt` 查看凭证
- `resume --task-id <dag_id>` 按凭证续跑。没有历史凭证就拒绝

MCP 工具是 `skill_index`、`skill_plan`、`skill_run`、`skill_resume`。`build` 与 `skill_plan` 对同一任务给出同一 DAG。`run` 与 `skill_run` 在同一批准集合下结果一致。`resume` 与 `skill_resume` 对同一个 task_id 给出同一组复用节点和重跑节点。

`scripts/index_skills.py` 和 `scripts/doctor.py` 转到内核，frontmatter 只以 `core/schema.py` 为准。

## 布局

- `core/schema.py` 契约
- `core/indexer.py` `doctor.py` `retriever.py` `fuser.py` `planner.py` `executor.py` `resume.py`
- `adapters/embedded/` CLI、MCP 处理函数、SQLite、文件锁、嵌入式审批、假 LLM

端口是 `StateStore`、`LockProvider`、`ApprovalGate`、`LLMClient`。本阶段的实现是 SQLite、本地文件锁、上面的审批，以及测试用假 LLM。
