# Frontmatter 契约

参与编排的 `SKILL.md` 必须声明下列字段。缺一不可。解析和校验只在 `core/schema.py`，`scripts/doctor.py` 不再维护第二套规则。

```yaml
---
name: api-security-audit
version: 1.2.0
type: policy                  # action 或 policy
category: backend/security
execution_mode: llm_only      # llm_only | script_only | hybrid
entrypoint: null              # script_only 与 hybrid 必填，且必须落在该 skill 目录内
max_turns: 1
summary: 审查接口鉴权与注入风险，输出可修复清单。
triggers:
  - "接口安全审查"
anti_triggers:
  - "不要用于纯前端样式审查"
read_only: true
idempotent: true
resource_key: ""              # read_only true 必须为空；false 必填
allow_global_lock: false
global_lock_reason: ""        # 只有允许泛化锁键时才要写理由
conflicts_with: []
depends_on: []
io_schema:
  inputs: ["diff_text"]
  outputs: ["security_findings"]
---
```

约束：

- `name`：小写字母、数字、连字符，最长 64。
- `type: policy` 是规范、清单、风格或检查。`type: action` 是要执行的步骤。
- `read_only: true` 时 `resource_key` 必须为空。`read_only: false` 时必填。
- `repo:default`、`cache:global`、`lock:all` 这类 `*:default`、`*:global`、`*:all` 默认非法。只有 `allow_global_lock: true` 且 `global_lock_reason` 非空才放行。
- `resource_key` 里的 `{变量}` 在执行时用该节点输入渲染。渲染后相同的键串行。
- `entrypoint` 对 `script_only` 和 `hybrid` 必填。`hybrid` 最多 `max_turns` 轮，且只能跑这个入口脚本。
- `conflicts_with` 的双方不能同时被选中。若一边 `depends_on` 另一边，doctor 直接报互斥共存。
- `depends_on` 成环则 doctor 失败，规划时 Kahn 算法也会拒绝。
- 宿主仍然可以保留 `description`。内核忽略它，目录摘要用 `summary`。

## 只有 name 和 description 的 skill

frontmatter 里没有任何编排字段（上面除 `name`、`version` 以外的字段）时，skill 记为 `catalog_only`。它需要合法的 `name` 和非空的 `description`，能进入目录和 doctor，但不会被路由或执行。写了任意一个编排字段就必须写全。
