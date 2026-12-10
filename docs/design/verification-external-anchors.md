# 外部锚点对照：Claude Code 团队的验证实践

- 日期: 2026-12-10
- 来源: <https://claude.dev/blog/how-the-claude-code-team-thinks-about-verification/>（2026-11-16）
- 性质: 外部第一方工程经验，非本仓需求、非规范；只作对照与缺口登记
- 状态: 参考记录（非决策，不产生实施承诺）
- 关联: [factory-harness-design.md](factory-harness-design.md) §8/§9、ADR-010/016/017

## 0. 摘要与结论

文章回答两个问题：写哪些测试最值、如何让验证门本身保持诚实。本仓已有机制覆盖其
大部分治理主张，并在「门灵敏度」一项上更强（文章未覆盖）；真正的缺口有三条，
其中只有一条值得跟进（§2）。本文不复述原文，原文改版以 URL 为准。

## 1. 对照表

判定：**等价** / **更强** / **部分** / **不适用** / **缺**。

| # | 文章主张 | 本仓对应（file:line） | 判定 | falsifier / 备注 |
|---|---|---|---|---|
| 1 | 独立 grader 按验收标准判结果 | 铁律 1 `MISSION.md:54`；holdout 节点 `fix-issue.sh:256-282`（`--no-tools`，白名单内联） | 等价 | holdout 只看 tests-output，不执行变更——见 §2-A |
| 2 | 变更不能修改判它的检查 | `guard.py:1-18`（周界 hard-fail）；周界清单 `MISSION.md:40-50`；自举悖论 `factory-harness-design.md:367` | 更强 | 若发现 docs/design 以外路径可被工厂链改写，本行作废 |
| 3 | 先证明门能拦住缺陷 | 铁律 5 `MISSION.md:62-63`；`.factory/mutations/run.py`；证据 `mutations/EVIDENCE-*.md` | 更强 | 文章无此维度；mutation-gate.sh 是下游源码变异门，同名异物（`tools/git/gates/gates.json:2`） |
| 4 | 审「审查者」：回滚率、人工驳回率、干净对照组 | `tools/revert_rate.py`；日回归消费 `.factory/regression/daily-regression.sh:173` | 部分 | 只有分子/分母；无人工驳回数、无尺寸匹配对照组、无分段召回 |
| 5 | eval 调参集与固定测试集分离、基线只升不降 | `tools/check_evals_baseline.py:1-17`；holdout 只验收不回流 `ADR-017:15` | 部分 | 只锁基线单调，不校验集合分离 |
| 6 | 失败检查三轮后交人 | ralph ≤2 轮后 holdout，FAIL 即停 `fix-issue.sh:532-545` | 部分 | 轮数口径不同（2 vs 3） |
| 7 | flaky 测试会训练 agent 重跑而非修 | 同日两次运行 `diff -r` 检 flake `.factory/regression/README.md:68` | 部分 | 有检测，无「flaky 即修/隔离」处置纪律 |
| 8 | 把漏网变成规则（≥2 PR、可 diff 识别、多方证伪） | 漏拦事故 → 新 defect 条目 `factory-harness-design.md:372`；否决沉淀 `ADR-017:13-15`；反哺 `feedback-upstream.sh` | 部分 | 无「≥2 PR 阈值」与「三方证伪」的机械化判定 |
| 9 | 每个 commit 盖验证方式戳（含 none）+ observe/enforce 提交门 | 无。`write_stamp` 只记周界 blob + evidence 文件名 `mutations/run.py:127-157`；`tools/git/gates/` 无 observe/enforce | 缺 | 若上述位置已出现验证方式字段或模式开关，本行作废 |
| 10 | E2E / property / differential 三类测试 | 本仓是工具链无应用面；差分类比：ADR-010 双实现漂移锁 `ADR-010:24-29`、factory-init golden 字节比对 `test_factory_init.py:353-377`；property 库未见 | 不适用 | 对下游业务仓适用；本仓不引入 E2E |
| 11 | 带 diff 触发条件的可靠性清单（39 条） | 无同形物；ADR-002 证据清单与 regression routing 用途不同 | 缺（不跟） | 清单内容无法独立核实，不照搬 |
| 12 | 一个 reviewer 多轮、REVIEW.md、review 绑定 commit | review/ralph 为本仓链内节点，REVIEW.md 在本仓无落点 | 不适用 | 属下游仓或工具面，不在工厂本体范围 |

## 2. 缺口与处置

**A. 不真跑变更。** holdout 是物理隔离判分节点（`--no-tools`），与文章「验证 = 把变更跑一遍」
正相反。这是定位差异：工厂产出是 PR，不是可启动的应用；执行式验证属下游仓的
`verify` 技能，不在本仓补。

**B. 无 commit 级验证方式戳与提交门（唯一建议跟进项）。**
`write_stamp` 记录的是「mutation 全绿 + 周界指纹 + 证据文件名」，回答不了「这个 commit
用了哪种验证」。若要做，落点是已分发的 `tools/git/gates/`（`gates-install.sh` 消费），
而非 `.factory/`：
- 先 observe：只记录「本会拦谁」，用真实数据查误报；
- enforce 需两条退出通道：commit message 写豁免理由；同会话连续被拦 2 次后放行；
- 前置未决：验证类型枚举、戳存 commit trailer 还是旁路文件（后者不随 commit 迁移）；
- 日落条件：下游一周 observe 若「无验证 commit」占比 <5% 且误报 >2 例，撤下该门。

**C. 无干净对照组、分段召回、事故重放 eval。** 需要原始事故流水与一句话答案键，
当前只有 `revert_rate.py` 的分子分母；建造成本高于现有维护预算，暂不做，缺证见 §3。

**不做什么**：不照搬 39 条清单；不在工厂本体引入 E2E；不把 holdout 改成执行器；
不因本文新增任何自动化门。

## 3. 验证要素与缺证声明

- **外部证据**：原文 URL（2026-11-16），2026-12-10 抓取；文中「+10 分」是内部结构化
  文件生成任务数据，外部不可复现，不作本仓收益预期。
- **原始素材**：对照表每行指向仓内文件与行号；未做下游 10 仓的提交门实测。
- **falsifier 1**：若 `write_stamp` 或 `tools/git/gates/` 已记录验证方式，§2-B 作废。
- **falsifier 2**：若存在未列入对照表的成熟「漏网→规则」机械化判定，§1 第 8 行作废。
- **falsifier 3**：若 holdout 已能执行变更（非 `--no-tools`），§2-A 作废。
- **缺证**：39 条清单内容、事故重放 eval 的答案键、下游 observe 误报率均未取得原始
  数据；本文据此不做实施决策。
- **复核**：原文改版或 2027-06-10 到期时重核；失效条款直接删除，不保留僵尸对照。
