# 扩展 frontmatter

普通 skill 只需要：

```yaml
---
name: example-skill
description: 做什么，以及在什么情况下使用。
---
```

需要参与编排时再加下面的字段。没写的字段保持未知，不要补默认值。

```yaml
---
name: api-security-audit
description: 审查接口鉴权与注入风险，输出可修复清单。
type: policy                 # action 或 policy；不写则按 action 候选，不能当规范融合
triggers:
  - "接口安全审查"
anti_triggers:
  - "不要用于纯前端样式审查"
read_only: true              # 不写 = 未知，禁止与其他步骤并行
idempotent: true             # 不写 = 失败不自动重试
resource_key: "repo:api"     # read_only: false 时必填；相同 key 的写步骤串行
conflicts_with:
  - "quick-draft-no-audit"
---
```

约束：

- `name`：小写字母、数字、连字符，最长 64。
- `description`：非空，最长 1024，第三人称，写清做什么、何时用。
- `type: policy` 是规范、清单、风格或检查，不是去改系统的那一步。
- `type: action` 是要执行的步骤。
- `anti_triggers` 命中就排除。扩展字段写了 `type` 却没有 `anti_triggers` 时，doctor 只警告，不阻止加载。
- `resource_key` 不要抄同一个全局默认值。键应该对应真实共享资源；所有写 skill 共用一个键时，会全部退化成串行。
- 索引只读 frontmatter。正文长度和引用文件不在目录里。
