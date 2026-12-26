---
name: skillmesh
description: >-
  Progressively discovers, prunes, fuses, and schedules local Agent Skills for
  one task instead of injecting every SKILL.md into context. Use when a task
  spans multiple skills, when the user asks to fuse, combine, orchestrate, or
  parallelize skills (融合 skill、编排 skill、多个 skill 一起用、渐进扫描), or
  when loading all skills would bloat context.
version: 1.2.0
type: action
category: orchestration/meta
execution_mode: llm_only
entrypoint: null
max_turns: 1
summary: 先建可执行目录，再按预算剪枝、融合 policy，并由嵌入式内核执行 action DAG。
triggers:
  - "融合 skill"
  - "编排多个 skill"
  - "渐进扫描 skill"
anti_triggers:
  - "只修改某一个 skill 的写法或 SKILL.md 结构"
  - "任务已经明确只使用一个 skill"
  - "实现或部署独立编排服务、队列或数据库"
read_only: true
idempotent: true
resource_key: ""
allow_global_lock: false
conflicts_with: []
depends_on: []
io_schema:
  inputs: ["task"]
  outputs: ["receipt"]
---

# SkillMesh

先看目录，再读正文。写操作由内核执行，不把节点交回宿主自由发挥。不要把技能库整库塞进上下文。

Phase 1 是嵌入式内核：本地 CLI 和 MCP 工具共用同一套计划与执行。没有常驻服务。`resume` 按凭证里的 skill SHA-256 续跑。

## 何时不用

- 任务只对应一个 skill：直接读那一个。
- 用户要改 skill 的写法：不要套这套编排。
- 用户要的是队列、数据库、热路径缓存或复合 skill 结晶：这不是那个系统。

## 流程

```
- [ ] 1. 信任目录并建索引
- [ ] 2. 体检
- [ ] 3. 计划（剪枝、融合、DAG）
- [ ] 4. 批准写节点
- [ ] 5. 内核执行
- [ ] 6. 回执
- [ ] 7. 断点续跑（可选）
```

`<skill-dir>` 是本文件所在目录。技能库根是「里面放着多个 skill 目录」的那一层。不要把用户主目录传进去。

### 1. 信任并索引

未信任目录不会进入可执行索引，也不会跑脚本。

```bash
python -m adapters.embedded.cli --state-dir .sk-orch trust <skills-root>
python -m adapters.embedded.cli --state-dir .sk-orch index <skills-root>
```

`scripts/index_skills.py` 是同一命令的薄封装。索引只使用 frontmatter 和指纹；技能少于或多于 30 个都保持扁平表。

### 2. 体检

```bash
python -m adapters.embedded.cli doctor <skills-root>
python -m adapters.embedded.cli doctor --deep <skills-root>
```

有 error 的技能库不能执行。`doctor --deep` 和 `doctor` 做同一套严格检查。doctor 拦截缺字段、互斥却互相依赖、`depends_on` 成环，以及 `*:default` / `*:global` / `*:all` 这类泛化锁键。字段规则以 [contract.md](references/contract.md) 为准，实现在 `core/schema.py`。

只有 `name` 和 `description` 的 skill 是 `catalog_only`：能列出、能体检，不能执行。需要执行时补全契约字段；`doctor --strict` 会把它们列成 error。

### 3. 计划

```bash
python -m adapters.embedded.cli build --skills <skills-root> --task "<task>" --strategy simplicity_first --budget 24000
```

内核把 L1 短目录交给路由端口，只保留 required 或 high-gain，并写明缺了它会损失什么。默认软上限 3 个 action、2 个 policy。超过软上限必须带不可替代证据，硬上限 6 个 action、3 个 policy，再多就拒绝。

L2 按字节预算展开正文和当前需要的 reference，超预算截断，循环引用则停。Policy 融合见 [fusion.md](references/fusion.md)。Action 图见 [execution.md](references/execution.md)。

策略：

- `simplicity_first`：默认。只留最短路径。
- `efficiency_first`：在真实依赖允许时把只读节点放进同一批。
- `quality_first`：检查类节点排在产出节点之后。

### 4. 批准写节点

`read_only: false` 的节点必须先批准。CLI 默认要确认，只有 `--auto-approve` 或 `--approve id1,id2` 才放行。MCP 的 `skill_plan` 返回 `pending_write_nodes` 和副作用摘要；`skill_run` 只执行 `approved_write_nodes` 里有的写节点。

### 5. 内核执行

不要自己并行跑写脚本。`run` 与 `skill_run` 按同一 DAG 执行：绑定输入、审批、按渲染后的 `resource_key` 加锁、执行、校验输出、超过 4KB 的输出落盘、写凭证。同批只读节点并发。同一把锁串行。

```bash
python -m adapters.embedded.cli run --skills <skills-root> --task "<task>" --approve <write-node>
```

### 6. 回执

```bash
python -m adapters.embedded.cli receipt --task-id <dag_id>
```

非关键失败记 `degraded`，下游可以继续用已经成功的结果。关键失败时，依赖它的节点记 `skipped`，不要编造输出。幂等节点失败最多再试一次。

### 7. 断点续跑

```bash
python -m adapters.embedded.cli resume --state-dir .sk-orch --task-id <dag_id>
```

MCP 用 `skill_resume`。两边对同一个 task_id 给出同一组复用节点和重跑节点。没有历史凭证就拒绝，不会假装跑完。节点上次成功、skill 文件 SHA-256 未变、且没有上游要重跑时，复用旧凭证并不再执行。上游变了，自身 SHA 没变也要重跑。

## 例子

见 [example.md](references/example.md)。
