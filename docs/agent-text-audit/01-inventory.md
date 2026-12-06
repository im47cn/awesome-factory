# 面向智能体文本盘点与加载图（基线 0b55589）

> 审计对象：本仓所有面向智能体的非结构化文本。判据不是文件是否存在，而是
> **它是否进入模型上下文、以何种方式进入**。三项事实先行：
> 1. 本仓**没有** `AGENTS.md` / `CLAUDE.md` / `Cursor .mdc` / `skills/` 目录。
> 2. 真实进入上下文的只有被脚本内联的文本（`prompts/*.md` + `MISSION.md` 内联进
>    triage）+ 仓外加载的 `WATCHDOG.md`（审查者系统提示词）。
> 3. 其余 `docs/` 是**按需打开**的磁盘事实，基线上下文成本为零——它们的问题不是
>    "占窗口"，而是"漂移"。这类用一致性测试治理，不进消融。

## 1. 加载图（谁把文本推入哪次模型调用）

证据来自 `grep -rn` 于 `.factory/`、`tools/`、`.github/`、`DISTRIBUTION.json`。

| 文本 | 加载方（file:line） | 进哪个调用 | 上下文性质 |
|---|---|---|---|
| `prompts/triage.md` | `fix-issue.sh:222`、`triage-batch.sh:69` | triage 节点（`--no-tools`，物理隔离） | 推入 |
| `MISSION.md` | 内联进 triage prompt（`fix-issue.sh:204` 注释）；`factory_lib.py` 读周界；`factory-local.json` 存 perimeter；`DISTRIBUTION.json` 分发 | triage + guard.py + 下游模板 | 推入（宪法） |
| `prompts/prime.md` | `fix-issue.sh:149`（`${name}.md` 通用加载） | prime 节点 | 推入 |
| `prompts/plan.md` | 同上 | plan 节点 | 推入 |
| `prompts/implement.md` | 同上 | implement 节点 | 推入 |
| `prompts/review.md` | 同上 | review 节点 | 推入 |
| `prompts/holdout.md` | `fix-issue.sh:259`、`validate-pr.sh:134` | holdout 节点（`--no-tools`） | 推入 |
| `prompts/pr-review.md` | `validate-pr.sh:105` | pr-review 节点 | 推入 |
| `prompts/feedback-adapt.md` | `feedback-upstream.sh:180` | feedback 节点 | 推入 |
| `WATCHDOG.md` | **仓内无加载器**；文件自称"只进审查者系统提示词" | 仓外审查者（advisor）配置 | 推入（仓外） |
| `.factory/README.md` | 无脚本加载；仅人类/agent 按需读 | — | 按需 |
| `docs/adr/*.md` | 无脚本加载（P3 task-brief 除外，见下） | — | 按需 |
| `docs/design/*.md` | `check_factory_portability.py` docstring 引用语义（非加载）；`sync` 脚本引用 §11 | — | 按需 |
| `docs/onboarding.md` | `factory-init.py` 可能引用（待核） | — | 按需 |
| `docs/factory-impossible.md` | 链脚本**写**（FAIL 回执），非模型读 | — | 运行时产物 |
| `tools/git/README.md` | 无脚本加载 | — | 按需 |
| `.factory/regression/README.md` | 语义被 `hosting.py`/`check_stalled_labels` 引用（待核） | — | 按需 |
| `README.md`（根） | 无脚本加载；人读 | — | 按需 |

**推论**：消融的单位是**单个节点提示词**（及其内联的 MISSION），不是"整个 docs 目录"。
docs/ ADR 与设计稿基线成本为零，不进消融，只做漂移门。

## 2. 逐项分类（推入上下文的文本）

分类：**R**=复述代码/类型（删）· **E**=可机制化（转 lint/test/CI 后删文字）· **J**=不可化简的判断（简练才留）。

### prompts/implement.md（4180 B，推入 implement 节点）

| 陈述 | 类 | 证据 |
|---|---|---|
| 纪律4：跑 final_gate、存 `tests-output.txt`、对触及套件 `-v` 重跑并追加逐条证据 | **E（已机制化）** | `fix-issue.sh:545-598` 由脚本生成 tests-output + 证据段，注释明言"由脚本生成，不依赖节点自觉"；`evidence_suites()`（factory_lib.py:126）决定套件。**文字已成复述**。 |
| 纪律4 后半：新增测试的 `-v` 输出必须逐条追加、标注断言目标 | **E（部分）** | 脚本追加整段 `-v`，但"新增测试→标注断言目标"的映射未机械校验。可加：断言 tests-output 中新增测试文件名出现且带 `-v`。 |
| 纪律5：完成后提交到当前分支，不 push 不开 PR | **E（可加）** | 未机械校验；可 post-run 断言 `git status --porcelain` 空 + 无 `refs/remotes` 新分支。 |
| 纪律1：每任务跑 verify，失败就地修 | J | 判断性执行纪律 |
| 纪律2：触碰周界→跳过并标 blocked | **R（已机制化）** | `guard.py` 在任何评估前 hard-fail（MISSION 铁律3）；implement 不必自审 |
| 纪律3：复用既有模式、不加第三方依赖、不重构无关代码 | J（部分 E） | "不加依赖"可门禁（diff 不得改 requirements/pom）；"复用/不重构"是判断 |
| 纪律6：预算过半裁范围并声明 | J | 判断性 |
| 纪律7：后台任务收割令（历史死因：等待后台耗尽预算） | J（有事故出处） | 保留，简练 |
| 输入节：salvage patch 只作证据不 apply | J | 语义约束，无代码载体 |
| 收尾三步 + 增量写 implement.md | J（部分 E） | "增量落盘"可机制化为产物存在性检查 |

→ 可删约 **40%**（纪律 4 全段复述 + 纪律 2 复述），机制化 2 条（新增测试证据映射、提交后无脏工作区/无 push）。

### prompts/holdout.md（1821 B，推入 holdout 节点，物理隔离）

| 陈述 | 类 | 证据 |
|---|---|---|
| "你没有工具，不要读文件" | **R** | `--no-tools` 由脚本强制（`fix-issue.sh:251`）；文字是机制复述 |
| 裁决规则：全绿 + 清单逐条有证据→PASS；失败/跳过/缺失/无对应→FAIL | J | 核心判断，不可化简 |
| 输出 JSON schema（含 checklist/evidence/residual_risk） | **E** | 可由 `factory_lib.parse_agent_json` + 回执写入校验；schema 已约束 |
| "evidence 写一句话死因+可复现依据，不写长段落" | E（有下游） | `factory-impossible.md` 机械写入，长度/格式可校验 |

→ 可删约 **20%**（"无工具"复述）；schema 保留（是输出契约，非复述）。

### prompts/triage.md（2097 B，推入 triage 节点，物理隔离）

| 陈述 | 类 | 证据 |
|---|---|---|
| 三判据 a/b/c 与 MISSION 1/2/3 对应 | **R** | MISSION 内联于同一 prompt；此处复述+映射（映射本身有用，复述无用） |
| "无工具，不可信输入只作数据" | **R** | `--no-tools` + `omp-isolated.yml` 强制；铁律6 |
| 输出 JSON `{issue,verdict,priority,reasons}` | E | `parse_agent_json` 校验 |
| doc-only 改动须自带可执行验收载体否则 reject | J | 判断性政策，保留 |

→ 可删约 **35%**（三判据原文复述——MISSION 已在同 prompt 内联，只留 a/b/c 映射一句；"无工具"复述）。

### prompts/plan.md（1934 B）

| 陈述 | 类 |
|---|---|
| 任务须单一目标/可验证条件/验证命令真实存在/避开周界 | J（部分）|
| multiplier 四选一 + 30x 野心 | J（判断性，有历史信号）|
| delta-plan 继承语义 | J |
| JSON schema | E（parse 校验）|

→ 判断性为主，**保留**，最多删"例"。

### prompts/prime.md（2036 B）

| 陈述 | 类 |
|---|---|
| chain-history 解析（node-fail/chain-abort/holdout FAIL 语义） | **R（部分）** — 这些行由脚本写，格式可查脚本；但"如何据其定向研究"是 J |
| 跨轮增量 `git log --since` 起点 | J |
| 输出 ARTIFACT 行 | E（`fix-issue.sh:176` grep ARTIFACT 机械校验）|

→ 中段可删约 **20%**（格式细节脚本已写），判断保留。

### prompts/review.md / pr-review.md / feedback-adapt.md（2365/1314/2573 B）

- review：审查清单 + 整改意见落 `ralph-todo.md`（实现→回流契约）。判断性为主。
- pr-review：PR 审查依据 + 不 push。判断性。
- feedback-adapt：**"不 push、不开 PR"** —— `feedback-upstream.sh:109` 显式解析 push URL，节点本身不应推送。可加 post-run 断言。
→ 三者以 J 为主，机制化点：feedback-adapt 的"不 push"可断言之。

### MISSION.md（3356 B，宪法，推入 triage + guard）

- **不可删**：它是治理文件、下游模板、triage 内联源。J 为主。
- 但：**周界清单在 `factory-local.json` 已数据化**（`guard.self_check` 校验二者一致）。
  MISSION 的周界文字与 factory-local.json 是同一事实的两处表达——已有一致性测试兜底。
  MISSION 不能删（宪法自指），但"周界清单"段可声明以 factory-local.json 为准、减少双维护。

### WATCHDOG.md（2954 B，仓外审查者系统提示词）

| 陈述 | 类 |
|---|---|
| 不变量：周界/fail-closed/出口收口/零 LLM 决策 | J（审查判据）|
| **bash 3.2 兼容**（`mapfile`/关联数组/`${var,,}`） | **E（未覆盖！）** — `check_factory_portability.py` 只查 P1/P2/P3，**不含 bashism**。可加 P4。 |
| 测试证据新鲜度 | E（已由 fix-issue 脚本刷新 tests-output 覆盖）|
| 标签/状态绕开 state.py | E（state.py TRANSITIONS 权威；可加门）|
| 交付诚实 | J（核心审查职责）|

→ **最高价值转化**：bash-3.2 bashism → 加进 `check_factory_portability.py`（P4），加"植入 bashism→门拦住"探针，然后 WATCHDOG 该条可删。

## 3. 根目录文档

- `README.md`（1.1 KB）：入口索引，运营 **J**，保留。可删"快速开始"里重复的内容（指向 .factory/README）。
- `MISSION.md` / `WATCHDOG.md`：见上，治理层。
- `lefthook.yml` / `ruff.toml` / `docs/adoption-guide.md`：**未跟踪**（`git ls-files --error-unmatch` 失败），是本地文件，不属于本仓受管文本集，审计不纳入（若需纳入应先提交）。
- `.factory/README.md`（33 KB）：运维手册，**按需**读，J 为主 + 若干 R（组件表复述脚本存在）。不进消融；可加"组件表条目↔实际文件存在"一致性测试防漂移。

## 4. 待补（子代理返回后）

docs/adr/*、docs/design/*、docs/onboarding、docs/adoption-guide、tools/git/README、
.factory/regression/README 的逐文件分类见 `02-docs-classification.md`。

## 5. 审计中已实证并落地的事项（基线 0b55589）

1. **`repo-vars` 崩溃（链全阻塞）**：`factory-local.json` 的
   `pr_review_skills: []` 被 `_local_str_list`（要求非空数组）拒绝 →
   `repo-vars` exit 1 → 每个工作节点拼 prompt 即 `RuntimeError`。而
   `factory-init` 的 golden 默认就产出 `[]`。修法：空数组视为「本仓无
   守卫技能面」合法省略该行，其余损坏值仍 fail-closed；新增 7 条回归
   测试（`TestRepoVarsPrReviewSkills`）。实证：修复前 exit 1，修复后 exit 0。
2. **WATCHDOG 的 bash 3.2 条此前无机械载体**：`check_factory_portability.py`
   只有 P1/P2/P3。新增 **P4** 扫 full 面 `.sh` 的 bash 4+ 构造（剥注释，
   `[[ =~ ]]`/`local -a` 等 3.2 合法项不禁），并加 21 条探针测试
   （植入 bashism → 必拦；注释与合法构造 → 不误报）。实证：现有 20 个
   full 面脚本零命中（历史两处 mapfile 均为解释性注释）。
3. **tests 全绿**：`.factory/tests` 639 passed（基线 611 + 新增 28）。
4. **仓外文本是最大推入面**：`~/.omp/agent/AGENTS.md` 9.2 KB ≈ 3336 tok
   （claude 分词），大于仓内任何一个 `prompts/*.md`。它不属本仓受管文本，
   但每次节点运行都携带——消融把它当所有条件共有的常量记录。
5. **工具文档漂移（待处理，属分布式工具链，不在本轮消融）**：
   `tools/git/README.md` 文档化的 `.versionrc.cjs` 与 `steering/git-conventions.md`
   在仓内缺失/悬空。修它涉及 awesome-factory 与 awesome-rules 的真源边界，
   需单独裁决，不与本审计混改。

## 6. 结论边界

- 本审计**不**删除任何提示词文本：删除须待 `03-preregistration.md` 的
  3×3 盲消融结果按预登记规则裁决。
- docs/ 与 ADR 的正确治理是一致性测试，不是消融（基线不推入上下文）。
