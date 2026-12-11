# Policy 融合

只融合 `type: policy`。同一阶段最多两个父本。多出来的按顺序两两归约，不做 Sub-DAG。

1. 指定 `dominant` 和 `recessive`。dominant 提供结构，recessive 只补充局部检查。用户目标或路由结果决定谁是 dominant，不按文件长短决定。
2. 每一节只做一种：`keep`、`merge`、`drop`。drop 要有理由。
3. 冲突必须写成 `precedence_rules`，并写明谁赢。禁止折中成两边各留一点，也禁止把两份原文拼起来。

四道门禁都要通过，否则拒绝这份融合：

1. 融合后的长度不超过较长父本，再加上较短父本的 40%。
2. 结果里只有一套角色、一套输出骨架、一套校验段。
3. 有冲突却没有写明胜者的 `precedence_rules` 就拒绝。
4. `quality_checks` 里至少一条同时覆盖两个父本。

门禁失败时内核抛出错误，不会静默退回拼接文本。融合结果只注入到用得上它的 action（显式 `policy_targets`，否则按 category 前缀），不在回答开头堆两份原文。
