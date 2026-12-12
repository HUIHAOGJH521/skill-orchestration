# F01–F20 草稿结果

待负责人按编号改口的草稿。本轮按已锁定的 F01–F20 口径，不是最终签收。

数字和每条实际结果来自 `py -3.13 tests/eval/f01_f20.py`，不要手改。

- 通过: 20
- 失败: 0

- F01 通过: selected 0; expand_skills was not called
- F02 通过: selected A1+A2+A3 in one batch; critical-section timestamps overlap
- F03 通过: trigger CSS hit; anti-trigger 前端 CSS dropped A5; selected 0; false selections 0
- F04 通过: selected A1 then A5; P3 injected only into A5; P1 trigger not hit
- F05 通过: selected A2+A3+A4, exactly 3, no overflow evidence
- F06 通过: selected A1+A2+A3+A5; 4th has irreplaceable evidence; without it only 3 remain; one read-only batch
- F07 通过: greedy A4+A5 pruned to A4; keyword route was ['run-unit-tests']
- F08 通过: 超过硬上限 hard cap exceeded for action: 7 > 6; refusing instead of building a sub-dag
- F09 通过: P2 dominant, P1 recessive, precedence keeps 细节收进风险表, cross-check present, length within gate
- F10 通过: concatenation rejected: length 995 exceeds longer parent plus 40% of the shorter parent (939); expected one role, one output skeleton, and one validation section; got role=2 output=2 validation=2
- F11 通过: P3 kept its skeleton and borrowed one P1 validation rule; not a second fusion product
- F12 通过: P2 fused P1 first, then that result fused P3; each step has two parents
- F13 通过: 10 writes to fs:file:order.py were serial; counter ended at 10
- F14 通过: fs:file:a.py and fs:file:b.py overlapped inside the critical section
- F15 通过: doctor --deep rejected a missing resource_key and repo:default
- F16 通过: skill_run returned approval required and did not deploy
- F17 通过: A1 and A3 succeeded; A2 degraded with script timed out
- F18 通过: A4 failed critical; A7 skipped and did not deploy
- F19 通过: 25KB spilled to fetch-prod-logs-93963ac07252.json; downstream report is 352 bytes
- F20 通过: reused fetch-git-diff; reran api-security-scan and patch-source-file
