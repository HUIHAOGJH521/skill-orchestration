# SkillMesh

Phase 1 嵌入式 Skill 编排内核。任务跨多个 skill 时，先索引 frontmatter，按软硬上限剪枝，融合 policy，再由引擎执行 action DAG。断点续跑复用本地 SQLite 里的凭证。

基于 [skill-orchestration](https://github.com/HUIHAOGJH521/skill-orchestration) 的本地 v1.2 内核改进。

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
- `index <skills-root>` 扁平索引。未信任目录不进入可执行索引。只有 `name` 和 `description` 的 skill 列在 `catalog_only`
- `doctor <skills-root>` 拦截缺字段、互斥共存、依赖环、泛化锁键。`doctor --deep` 做同一套严格检查。`doctor --strict` 把 `catalog_only` 也当 error
- `build --skills <dir> --task "..."` 计划
- `run --skills <dir> --task "..."` 执行。写节点默认要确认，`--auto-approve` 才跳过
- `receipt` 查看凭证
- `resume --task-id <dag_id>` 按凭证续跑。没有历史凭证就拒绝

MCP 工具是 `skill_index`、`skill_plan`、`skill_run`、`skill_resume`。`build` 与 `skill_plan` 对同一任务给出同一 DAG。`run` 与 `skill_run` 在同一批准集合下结果一致。`resume` 与 `skill_resume` 对同一个 task_id 给出同一组复用节点和重跑节点。

`scripts/index_skills.py` 和 `scripts/doctor.py` 转到内核，frontmatter 只以 `core/schema.py` 为准。

## 兼容模式

宿主客户端的普通 skill 通常只写 `name` 和 `description`。frontmatter 里没有任何编排字段（`type`、`read_only`、`io_schema` 等，见 [contract.md](references/contract.md)）的 skill 进入 `catalog_only`：

- `index` 列出它们，但不进入可执行索引，也不会被路由、规划或执行。
- `doctor` 检查名称格式、缺描述、重名（包括与完整 skill 重名）、描述过长和描述重叠，不因缺编排字段报错。
- 只要写了任意一个编排字段，就按完整契约校验，缺字段照样报错。

## 编码与 YAML 子集

`SKILL.md` 和 `references/` 应为 UTF-8（可带 BOM）或带 BOM 的 UTF-16。其他编码报 `not valid UTF-8 at byte N`，该 skill 记为无效，其余 skill 照常索引。

解析器支持行尾 `#` 注释（引号内和紧贴词的 `#` 保留）、缩进或不缩进的 `-` 列表、`[a, b]` 列表、跨行普通标量、`>` / `|` 块（保留相对缩进）和单双引号转义。不支持锚点、多行引号字符串和多层嵌套。解析器改动时 `PARSER_VERSION` 递增，索引缓存随之失效。

## 布局

- `core/schema.py` 契约
- `core/indexer.py` `doctor.py` `retriever.py` `fuser.py` `planner.py` `executor.py` `resume.py`
- `adapters/embedded/` CLI、MCP 处理函数、SQLite、文件锁、嵌入式审批、假 LLM

端口是 `StateStore`、`LockProvider`、`ApprovalGate`、`LLMClient`。本阶段的实现是 SQLite、本地文件锁、上面的审批，以及测试用假 LLM。
