# 采纳指南：从零长出自己的「刹车先行」AI 产线

> 面向：想复制这套人机协作实践的其他团队。
> 定位：**为什么这么设计 + 按什么顺序引入 + 每步的验收信号**。
> 接入本工厂的部署级操作见 [onboarding.md](onboarding.md)（场景 A 新电脑 / B 新项目 / C 增量维护）；本文不复述部署细节，只讲采纳路径。

## 0. 心法：先刹车，后油门

Accelerators without brakes make a slop cannon——只有加速器没有刹车的工厂，批量生产的是泔水。
AI 编码代理把产能放大了一个量级，但没有配套审查体系时，它同样把缺陷产出放大一个量级。
所以采纳顺序不是「先上 AI 再补规范」，而是**每上一个自动化的加速器，先配上对应的刹车**。

三道刹车（按拦截时机排序）：

| 刹车 | 何时拦截 | 本仓对应组件 |
|---|---|---|
| ① 自动检查 | push 之前 | awesome-rules: lefthook 九道门禁（见 §2） |
| ② 自动审查 | 人看之前 | 审查 bot 先读 diff + 变异测试 + LLM 评审 |
| ③ 人工审查 | 合并之前 | 工程师修复 + 负责人终审 + UAT 验收 |

人的每次发现都要沉淀为新的自动检查——这是刹车越踩越灵的唯一途径。

## 1. Slot 模型：先认清你要填哪些坑

任何「AI 产线」都由固定槽位（slot）组成，产品可以换，槽位不能缺：

| Slot | 职责 | 我们的填充 |
|---|---|---|
| Ticket tracker / source | 需求唯一真相源 | 云效工作项（人和 Agent 同池认领） |
| Git host | 分支/MR/审查载体 | Codeup（MR 先 bot 后人） |
| Automated checks | 第一道刹车 | awesome-rules `tools/git/`（lefthook 分发） |
| Automated review | 第二道刹车 | 审查 bot + 变异测试 + LLM 评审 |
| Human review | 第三道刹车 | 工程师 + 负责人 + UAT |
| Orchestrator | 需求→PR 的编排 | awesome-factory（黑盒工厂） |
| Observability | 看见每次运行 | 云效 CI + 门禁产物落盘 |

一个产品可以填多个 slot；关键是**每个 slot 都有人负责、有产物可查**。

## 2. Phase 1——规范与门禁（第 1-2 周）

**产出**：任何 AI 生成的代码，不穿过九道门禁就无法到达他人眼前。

1. 规范先行：从 awesome-rules `steering/` 挑 3-5 篇起步（git-conventions / testing-standards / openapi-standards / task-package-standards）。规范是门禁判罚的依据，没有规范先行的门禁是任意的。
2. 一键分发：`tools/git/install.sh <目标仓>` 安装 lefthook + commitlint + hook 脚本；`--update` 刷新；`--check` 巡检漂移（可挂 CI）。
3. 门禁分三档上（全部 `piped` 串联，先慢后快）：
   - commit-msg：提交信息规范（commitlint + 特殊提交双因子放行）
   - pre-commit：变更行覆盖率（coverage-light）+ spec↔测试双向核对（spec-check）
   - pre-push：全量测试 → 全量覆盖率 → LLM 评审 → 变异测试 → 建议性评审
4. 防误伤：`pre-push-delete-guard.sh` 挡 `push --delete`；全部门禁可 `--no-verify` 跳过但约定仅限紧急回滚。

**验收信号**：AI 提的 MR 在无人工介入下被门禁拦下的比例稳定可见；提交信息 100% 合规。

## 3. Phase 2——契约与变异（第 3-4 周）

覆盖率是弱信号：测试「摸过」那行代码不代表「守住」那个行为。两把更锋利的刀：

- **japicmp 契约冻结**：SDK/API 仓对 baseline jar 做二进制兼容比对，破坏性 API 变更直接红。契约真相在机器产物（static-openapi.json），不在文档。
- **变异测试（PIT）**：主动篡改生产代码，看测试会不会失败。抓住变异体的比例 = 测试真实效力。`src/main/java` 变更才触发，阈值写进各模块 pom。

**踩坑预警**（我们的真实教训）：阈值只升不降是理想，业务挤压下会下行（84→78→76）。正确做法不是放宽门禁，而是**挂账**：MUTATION-DEBT 台账记录每一分损失 + 补强计划。下行本身是门禁在报警，不是门禁失效。

**验收信号**：变异分数化可见；契约破坏在本地/pre-push 就红，而不是上线后。

## 4. Phase 3——自动审查与人审闭环（第 5-6 周）

1. 审查 bot 先于人读每个 diff：风格/规范轴（可自动化）与规格轴（对照需求）分开判。
2. 人的时间只花在 bot 判不了的：设计取舍、规格符合度、风险。
3. **闭环纪律**：人工 review 发现的每类问题，评估能否沉淀为新门禁/新规范条目（awesome-rules skills/ 里的 guard 技能就是这么长出来的：ddl-guard、api-guard、arch-guard、contract-guard、impact-guard）。
4. 节流起步：start slow, throttle 1-in-10——自动编排先只接 1/10 的需求流量，观察两周再放量。

**验收信号**：人工 review 意见中「可自动化类」占比逐月下降；每条新门禁都能指向一次真实漏网。

## 5. Phase 4——编排（黑盒工厂，第 7 周起，可选）

awesome-factory：需求进 → PR 出的黑盒工厂。核心不是自动化写码，而是**把上述三道刹车固化进流水线**：

- 中央调度：factory-hub（LaunchAgent 定时 dispatch + 租约仲裁防双跑，ADR-001/003/005）
- 台账：`ledger.jsonl` 记录每次分发的输入/产物/验收；`floor.json` 锁分发面
- 熔断：连续失败即停（breaker），不烧穿 token 预算
- 日回归：每日 03:00 四层回归（factory-tests + dispatch-liveness），四层全绿才允许第二天放量
- 结构化验收：holdout 清单输入，验收结果不回流调参

抄模式不抄部署：orchestrator 槽位用什么产品填（GitHub Actions / 云效流水线 / 本地 launchd）不重要，**租约防重、台账可查、熔断止损、日回归守底**这四个语义必须有。

## 6. 一页检查表

- [ ] 每个加速器配了刹车才上线
- [ ] 规范先行于门禁，门禁先行于编排
- [ ] 变异分数可见，下行有台账
- [ ] 契约冻结对机器产物，不对文档
- [ ] 人工发现 → 新自动检查的闭环有人在维护
- [ ] 编排有租约/台账/熔断/日回归四件套
- [ ] 自动流量从 1/10 起步

## 权威指针

- 规范与技能库：`~/sources/awesome-rules`（steering/ 规范、skills/ guard 技能、tools/git/install.sh）
- 工厂接入部署：本仓 [onboarding.md](onboarding.md)
- 设计决策：本仓 `docs/adr/`（ADR-001~009）
- 方法论原文：software-factory skill（slot/task/brakes）
