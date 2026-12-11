# 例子

任务：给现有 API 补鉴权，并写测试。回答要短，不要改样式。接口安全也要看。

目录里有 `api-security-audit`（policy，backend/security）、`concise-output`（policy，style/brevity）、`implement-auth`（action，写 `repo:api`）、`write-api-tests`（action，只读，依赖 implement-auth）、`css-review`（anti_triggers 含「不要改样式」）。

`css-review` 被排除。选中的两个 action 和两个 policy 都在软上限内。策略用 `quality_first` 时，测试排在改动之后；默认 `simplicity_first` 也会因为 `depends_on` 把测试放在下一批。

融合：`api-security-audit` 是 dominant。冲突时它胜出，并且有一条同时覆盖两个父本的 quality check。融合结果注入 category 前缀同为 `backend` 的 action，不注入无关节点。

`implement-auth` 是待审批写节点。CLI 要 `--approve implement-auth` 或 `--auto-approve` 才会执行。MCP 把这个 id 放进 `approved_write_nodes`。未批准时脚本不跑。
