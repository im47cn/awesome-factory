# 跨仓任务治理实施与验证记录

日期：2026-12-03。使用说明见 [跨仓协作开发与交付记录](coordinated-development.md)。

## 范围和基线

- 在独立工作树、`feature/task-governance-20261203` 分支实施。
- 创建分支时，远端原需求分支 `feature/local-runner-reliability-20261104` 最新提交为 `96cfaeabfefc03ecd525a1964376eeb59b31173f`；新目标分支尚不存在，首次增量检查使用该创建基线，不切换到主干或其他分支。
- 不包含 Factory 主目录原有未提交的上下文连续性改动，不修改 Rules 或驾驶舱业务代码，不合并分支、部署或修改数据库。
- 修改前后核对仓库和远端，冻结公共运行时、相关测试与六个工作流 Skill 来源，共 118 个文件；最终测试结束后逐项核对摘要无漂移。

## 已实现的控制点

| 控制点 | 实现和记录 |
| --- | --- |
| 共同需求与修订 | 父任务 ID、不可覆盖的 `revisions/N`、父版本摘要、确认原文与引用、新子任务 `-rN`；不继承通过状态。 |
| 各仓需求范围 | 各仓必须提供独立 `request`；共享父需求与契约仅提供只读定位，启动前由原生分类器核对声明领域。 |
| 跨仓契约 | 区分 API、展示规则和操作规则；冻结各方原文与角色。仅显式 JSON 投影执行精确值比较，文本引用不代表语义兼容或授权。 |
| 阶段证据 | 回读各仓真实任务身份、当前修订、阶段收据、manifest、源码与 Spec 摘要；归档改为 `outputs/<stage>/`，防止同名产物覆盖。 |
| 交付状态 | 本地、Mock、浏览器、真实联调、父层联合验收、提交、推送和部署分别记录，不能互相替代。 |
| 执行入口 | `tools/factory-task.py` 提供 create、revise、run、status、acceptance-request 和只读 observe-git。 |

## 复查发现和修复

1. 失败子任务的局部维度可能仍为通过，父任务曾误报本地完成。已在完成判断和重复执行短路处同时核对子任务状态；失败、阻断、过期均不得绕过执行或申请联合验收。
2. 单仓真实联调曾被直接复制为测试环境验收。已删除别名，父层联合验收需要独立收据。
3. 整份全栈需求曾污染后端分类，使其进入 Figma、浏览器流程；背景中的历史分析措辞也可能污染执行判断。已改为按仓冻结可执行需求，共享内容只读定位，并在启动前拒绝领域冲突。

上述反例经过定向验证和修复后复审；最终独立复审未发现剩余或新增 P1/P2。首次受影响回归在发现第 3 项后主动中断，其 87 项通过结果没有并入最终结果；原日志单独保留。

## 最终验证

- 运行 11 个受影响测试文件，329 项测试、152 个子用例通过，耗时 437.27 秒。未运行整个仓库的全量测试或其他全量门禁。
- 双仓桥接使用两个隔离 Git 仓库，实际启动五次子 Runner：两仓分别运行到 Spec 审查，再继续到本地验证，修订后再启动一个新子任务。验证阶段执行、真实本地命令、归档、恢复、父子任务 ID 和 r2 隔离均由真实 Runner 完成。
- 桥接中的模型响应用固定夹具替代；它证明协调链路和阶段证据机制，不证明真实模型质量、业务接口联调或 UI 验收。
- `coordination.py`、`crossrepo_contracts.py`、`delivery.py` 和 CLI 共 708 个执行语句、314 个分支，覆盖率均为 100%。
- `diff-cover` 检查五个生产文件的差异，712 个报告行全部覆盖。另按 Python 语句映射独立核对 713 个新增或变更执行语句，全部匹配覆盖率报告并命中，无零匹配误通过。
- 两种计数相差一行，原因是 Runner 修改的一行字典续行归属原语句首行；独立核对覆盖全部五处 Runner 修改，不把续行漏出门禁。
- 未发现仓库已有的增量阈值脚本，本次采用新增生产执行行 100% 的严格检查，没有修改或降低共享阈值。
- 当前源码、JSON 示例解析和差异空白检查通过；没有活动 Git hook，不涉及跳过或修改共享 hook。

最终受影响测试范围：

```text
tests/local/test_coordination.py
tests/local/test_crossrepo_contracts.py
tests/local/test_delivery.py
tests/local/test_coordinated_workflow.py
tests/local/test_spec_feedback.py
tests/local/test_acceptance.py
tests/local/test_workflow.py
tests/local/test_revisions.py
tests/local/test_requirement_history.py
tests/local/test_local_manual_acceptance.py
.factory/tests/test_local_runtime_template.py
```

执行时将 `FACTORY_TEST_RULES_ROOT` 指向实际 Rules 根目录，为上述文件生成当前版本覆盖率 XML，再对创建基线执行：

```bash
diff-cover /absolute/path/coverage.xml \
  --compare-branch origin/feature/local-runner-reliability-20261104 \
  --diff-range-notation '..' --ignore-unstaged --minimum-change 0 --fail-under 100 \
  --include runtime/local/coordination.py runtime/local/crossrepo_contracts.py \
            runtime/local/delivery.py runtime/local/runner.py tools/factory-task.py
```

此命令需要先精确暂存本次文件，且必须额外检查所有新增执行语句是否进入报告；单独的差异覆盖率 100% 不能排除零匹配或多行语句漏计。

## 原始记录和限制

本次原始记录保存在工作树内忽略入库的 `.factory/artifacts/task-governance-20261203/`：`source-freeze.json`、最终 `affected-tests.log`、JUnit、覆盖率 XML/JSON、`diff-coverage.json`、`incremental-executable-lines.json`、`independent-review.json`、`validation-result.json`；中断日志单独存放。可复现的范围和判定写入本文，机器运行产物不提交。

本次没有给业务仓自动安装 Runner，也没有运行真实模型、采集 Figma、打开业务浏览器、完成部署或测试环境联合验收。验收人工材料仍按原生 Runner 的入口提交；父层状态与实际证据分别核验。契约哈希和收据摘要证明关联与字节一致性，不提供签名身份认证或业务语义正确性保证。
