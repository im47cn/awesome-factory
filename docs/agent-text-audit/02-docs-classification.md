# docs/ 与工具文档分类（基线 0b55589）

> 全部为**按需打开**的磁盘文本（除 P3 task-brief 被 guard 作 PERIMETER 数据读取），
> 基线上下文成本为零。问题不是占窗口，是**漂移**。分类：R=复述代码 · E=可机制化 · J=判断。

## 汇总

| 文件 | 字节 | 加载方 | R/E/J 估值 | 漂移 |
|---|---|---|---|---|
| docs/design/factory-harness-design.md | 28862 | 仅注释/链接引用 | 35/20/45 | 抽检 3/3 命中 |
| docs/design/distribution-verification-and-suite-design.md | 29045 | 仅引用（在 PERIMETER 前缀内） | 20/**45**/35 | 1 行锚点漂移（downstream-check.sh L60/64→实际 16/67/68/72） |
| docs/onboarding.md | 7738 | factory-init.py:645 错误指针 | 35/30/35 | 3/3 命中 |
| docs/P3-…task-brief.md | 5333 | **guard.py 读 PERIMETER 数据** | 15/10/**75** | 3/3 存在性命中 |
| docs/factory-impossible.md | 1227 | **只写不读**（fix-issue.sh append） | 40/15/45 | 1/1 命中 |
| docs/adoption-guide.md | — | **基线不存在**（仅未提交工作树有） | — | — |
| tools/git/README.md | 13690 | **零加载器**（走 install.sh 独立分发） | **70**/15/15 | **2 处真漂移** |
| .factory/regression/README.md | 5174 | DISTRIBUTION.json `skip`；3 处语义引用 | 45/25/30 | 低（plist Minute 键）|
| README.md（根） | 1081 | DISTRIBUTION.json `skip` | 60/10/30 | 低（全过）|

## 最高价值可机制化项（E）

1. **tools/git/README.md 真漂移（已发生事故）**：
   - `.versionrc.cjs` 被 install.sh:38 DIST 清单与 README 三处文档化，但仓内无此文件
     （`find` 零命中）→ `--update` 复制失败、`--check` 对每个正确安装的下游报漂移。
     注：用户工作树有**未跟踪**的 `tools/git/.versionrc.cjs`——补提交即可消。
   - `steering/git-conventions.md` 三处引用悬空（awesome-rules 拆分时丢失）。
   - 修法：**DIST↔README 一致性 lint**（install.sh DIST 清单 ↔ README 文档化条目），
     可同时防两类漂移；并把 `install.sh --check` 挂 CI（README 自己提议但未接线）。
2. **distribution-verification 的 DIST-1..10 条款表**（§2.7，全仓最有价值的可 lint 面）：
   DIST-5 shlock 零命中 lint（分发面禁 macOS 专有 shlock）、DIST-7 漂移阈值、
   DIST-2 intent/adopt.md 四字段结构校验——每条都自带验收机制，可直接转 CI。
3. **regression/README.md 行为契约**：退出码 0/1/2、`--dry-run` 零副作用、issue 标题前缀
   路由键——可断言测试（现仅语义引用，hosting.py:1445/test_hosting.py:956 引用其文字，
   README 改写即静默腐化）。
4. **factory-impossible 失败账本**：只写不读；README:479 自承"holdout FAIL 率无自动脚本"、
   "同一死因≥3 次升级"可做 triage 时检查。两个已承认的自动化缺口。

## 一致性（防漂移）机制，不进消融

- P3 task-brief 已被 guard 作 PERIMETER 数据读取——不是"无用文档"，改它即改保护面。
- 设计文档 §11 / DIST-编号 / M 编号交叉引用可加"标题锚点对齐"测试（低价值但从众）。
- `docs/factory-impossible.md` 无读者 → 要么补 metric 脚本（治理价值），要么标记为纯运行日志。

## 结论

docs/ 的 175KB 不进任何模型上下文（P3 除外，作为 guard 数据）。它们的正确治理是
**一致性测试**，不是消融或删除。消融只针对 8 个 prompts + MISSION 内联 + WATCHDOG。
