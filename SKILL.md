---
name: skill-orchestration
description: >-
  Progressively discovers, prunes, fuses, and schedules local Agent Skills for
  one task instead of injecting every SKILL.md into context. Use when a task
  spans multiple skills, when the user asks to fuse, combine, orchestrate, or
  parallelize skills (融合 skill、编排 skill、多个 skill 一起用、渐进扫描), or
  when loading all skills would bloat context.
type: action
read_only: true
idempotent: true
triggers:
  - "融合 skill"
  - "编排多个 skill"
  - "渐进扫描 skill"
anti_triggers:
  - "只修改某一个 skill 的写法或 SKILL.md 结构"
  - "任务已经明确只使用一个 skill"
  - "实现或部署独立编排服务、队列或数据库"
---

# Skill Orchestration

先看目录，再读正文。规范融进对应动作，只读步骤才能并行。不要把技能库整库塞进上下文。

本 skill 是调度规程。融合和规划由你完成；索引和体检用本目录脚本。这里没有单独的执行服务。

## 何时不用

- 任务只对应一个 skill：直接读那一个。
- 用户要改 skill 的写法：不要套这套编排。
- 用户要的是队列、数据库或常驻编排服务：这不是那个系统。

## 流程

```
- [ ] 1. 只建目录
- [ ] 2. 剪枝
- [ ] 3. 按预算读正文
- [ ] 4. 融合 policy
- [ ] 5. 排 action
- [ ] 6. 执行
- [ ] 7. 回执
```

### 1. 只建目录

确定本 `SKILL.md` 所在目录，记为 `<skill-dir>`。对技能库根目录运行：

```bash
python <skill-dir>/scripts/index_skills.py <skills-root> [more-roots]
```

技能库根是「里面放着多个 skill 目录」的那一层，例如项目的 `.cursor/skills`，或用户目录下实际会加载的 skills 目录。不要把用户主目录传进去。

这一步只使用脚本输出。不要打开候选 `SKILL.md`，也不要读它们的 `references/`。

同一对话里如果已有同一任务的回执，且相关 `SKILL.md` 没有改过，沿用那份选择和依赖，跳到第 6 步。

### 2. 剪枝

用目录里的 `description`、`anti_triggers`、`conflicts_with` 选 skill。每个入选项只标一种：`required`（不做就完不成）或 `high-gain`（有明确、不可替代的增益）。说不出损失的，丢掉。

硬上限：`action` ≤ 3，`policy` ≤ 2。`type` 为 `unknown` 的按 action 计，不能当 policy 融合。`anti_triggers` 命中当前任务就排除。`conflicts_with` 不能两个都留，留增益更高的那个。

策略三选一，并在回执里写明：

- `simplicity_first`：默认。只留最短路径。
- `efficiency_first`：用户要快，且子任务明显互不依赖时。尽量拆成可并行的只读步骤。
- `quality_first`：用户要审查或可交付质量时。关键产出之后，如果目录里确有检查类 skill，再串一个。

### 3. 按预算读正文

默认预算：入选 skill 正文加本次真正读到的 `references/`，合计 24000 字节。先读 required，再读 high-gain。下一份会超预算就停，并在回执里写明没读哪一份。

同一路径只读一次。skill 正文指向 `references/` 时，只有当前步骤用到才读，字节计入预算。

### 4. 融合 policy

只融合 `type: policy`。规则见 [fusion.md](references/fusion.md)。融合结果注入到对应 action，不在回答开头堆两份原文。

### 5. 排 action

规则见 [execution.md](references/execution.md)。先写出依赖，再决定哪些能同一轮并行。

### 6. 执行

你自己执行。选中的 skill 若要求跑它自己的脚本，跑那个脚本，不要另写一份。

并行的意思是：同一轮里对互不依赖、且 execution.md 允许并发的步骤发起工具调用。有副作用或 `read_only` 不明的步骤，不要和别的步骤并到同一轮。

非关键步骤失败：记下 `degraded`，用已经成功的结果继续。关键步骤失败：它的下游不做，回执照样给。

### 7. 回执

做完后给这段，不要附推理过程：

```
strategy: simplicity_first | efficiency_first | quality_first
selected:
  - name (required|high-gain): 不做会损失什么
dropped:
  - name: 原因
unread:
  - name: 超预算或其他
fused_policy: 一段融合结果，或 none
order:
  - id: skill, after: [ids], batch: parallel|serial
results:
  - id: succeeded|failed|degraded: 一行结果
```

不要新建 skill 目录，除非用户明确要求把这次融合保存成 skill。保存时：新目录、合法 `name`、正文写融合后的步骤而不是两份原文拼接，然后对它运行 doctor。

## 扩展元数据

只有 `name` 和 `description` 的 skill 是合法的。出现 [contract.md](references/contract.md) 里的字段时，按那些字段执行，不要猜测缺省值。

技能库较大，或刚加过 skill 时，先体检：

```bash
python <skill-dir>/scripts/doctor.py <skills-root>
```

有 error 的 skill 不进入候选，除非用户点名要它。

## 例子

见 [example.md](references/example.md)。
