# 例子

任务：给现有 API 补鉴权，并写测试。回答要短，不要改样式。

目录（正文还没读）：

```
name                    type     ro       description
api-security-audit      policy   yes      审查鉴权、越权与注入，输出可修复清单
concise-output          policy   yes      最终说明保持简短
implement-auth          action   no       修改接口鉴权
write-api-tests         action   yes      为接口补测试
css-review              action   yes      审查 CSS
```

`css-review` 的 anti_triggers 含「不要用于后端接口」，排除。

选择：

- `implement-auth` required。不改代码就没有鉴权。
- `write-api-tests` required。用户明确要测试，且依赖鉴权改动。
- `api-security-audit` required policy。提供检查项。
- `concise-output` high-gain policy。用户要求短回答。

已到 2 个 action、2 个 policy，停止。策略用 `quality_first`：先改，再测，安全清单注入这两步，而不是再加一个 skill。

融合：`api-security-audit` 是 dominant，骨架是检查清单。`concise-output` 是 recessive，只保留「最终说明用清单，不写背景」。冲突时清单项优先于「再短一点」；短，不能短到删掉失败用例。

顺序：

```
- implement-auth, after: [], batch: serial, resource_key: repo:api
- write-api-tests, after: [implement-auth], batch: serial
```

测试 skill 虽然只读，但依赖改动完成，不能和改动同一轮并行。
