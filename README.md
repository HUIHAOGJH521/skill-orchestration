# skill-orchestration

渐进发现、剪枝、融合并受控并行本地 Agent Skill。任务跨多个 skill 时，先读目录，只展开选中的 `SKILL.md`，而不是把整个技能库注入上下文。

这是给 Agent 安装的 skill，不是常驻编排服务。没有队列、数据库或 HTTP API。

## 安装

克隆到客户端实际加载的 skills 目录，文件夹名保持 `skill-orchestration`，`SKILL.md` 放在该目录根上。

```powershell
git clone https://github.com/HUIHAOGJH521/skill-orchestration.git "$env:USERPROFILE\.agents\skills\skill-orchestration"
```

也可以放到：

- `%USERPROFILE%\.cursor\skills\skill-orchestration`
- 某个项目的 `.cursor/skills/skill-orchestration`

## 使用

对复杂任务直接说「融合这些 skill」或「这几个 skill 一起做」。Agent 应先跑索引，再决定读哪些正文。

```powershell
python scripts/index_skills.py path\to\skills-root
python scripts/doctor.py path\to\skills-root
```

`index_skills.py` 只输出 frontmatter。`doctor.py` 检查缺字段、非法名称、重名、描述过长和写 skill 缺少 `resource_key`。有 error 时退出码为 1。

只有 `name` 和 `description` 的现有 skill 可以编进目录。`type`、`read_only`、`resource_key`、`anti_triggers`、`conflicts_with` 是可选扩展，见 [references/contract.md](references/contract.md)。

## 开发

需要 Python 3.10+，没有第三方依赖。

```powershell
python -m unittest discover -s tests -v
```

## 许可

MIT
