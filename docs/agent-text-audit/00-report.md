# 面向智能体文本审计 · 总报告（2026-12-06）

审计对象：awesome-factory 全部面向 agent 的非结构化文本（提示词、根文档、docs/、技能、规则）。
方法：先建加载图（哪些文本真正进入模型上下文），再逐条分类 R/E/J，可机制化者转代码，
最后对唯一真正推入上下文的 implement 提示词做预登记盲消融。

## 1. 加载图（决定谁值得审计）

| 文本 | 是否推入上下文 | 依据 |
|---|---|---|
| `.factory/prompts/*.md`（8 个，18.3 KB） | **是**，每次节点全量 | `fix-issue.sh:149` `cat prompts/${name}.md` |
| `MISSION.md`（3.4 KB） | **是**，内联进 triage | 同上 |
| `repo-vars` 注入段 | **是** | `factory_lib.py repo_vars_text()` |
| `~/.omp/agent/AGENTS.md`（9.4 KB） | **是**（仓外） | `omp_node` 未加 `--no-context-files` |
| `WATCHDOG.md` | **否** | 仓内无加载器，无本地 omp-config 加载器 —— 纯人类/advisor 文本 |
| `docs/`（175 KB，含 ADR/design） | **否**（按需） | 零基线上下文成本 |
| `.factory/README.md`（33 KB） | **否**（按需） | 同上 |

结论：**只有 8 个 prompts + MISSION + repo-vars 值得做消融**；docs/ 由一致性测试治理。

## 2. 分类与已落地

详见 [01-inventory.md](01-inventory.md)（提示词/根文档）与
[02-docs-classification.md](02-docs-classification.md)（docs/ 全量）。

- **R（复述代码 → 删）**：implement 纪律2（周界跳过，`guard.py` 已机制化）、纪律4 证据段
  （`fix-issue.sh:545-598` 脚本生成）；triage 三判据（同 prompt 内已内联 MISSION）。
- **E（可机制化 → 转门禁）**：bash 3.2 规则（P4 门）、节点禁 push（`remote_refs_fp` 断言）、
  DIST↔分发件一致性（`install.sh --check` 源件缺失分支）、repo-vars 空列表（修 + 回归）。
- **J（不可机制化的判断）**：预算纪律、后台收割令（有历史死因证据）、holdout 判定标准、
  review 的 ralph-todo 格式契约 —— 全部保留。

## 3. 消融结果（预登记见 03，记分卡见 04）

| 格 | A 全文 | B 剪后 | C 最小 |
|---|---|---|---|
| T1 中位 | 9 | 9 | 7 |
| T2 中位 | 9 | 9 | 7 |

判决：**A → B**（差 0，剪掉 24% 字符）；**不退 C**（恰 +2.0，且差异全在提交/收尾机械项）。

## 4. 交付物

| 项 | 位置 |
|---|---|
| PR | im47cn/awesome-factory#33 |
| 记分卡 | `docs/agent-text-audit/04-ablation-scorecard.md` |
| 原始素材 | `/tmp/w2-ablate/`（18 份事件流 + diff + 评分，保留 30 天） |
| 复跑入口 | `/tmp/w2-ablate/ablate.py`（seed 20261206） |

## 5. 独立验证要素

- **falsifier**：任一条件组重跑出现 ≥2.0 中位反转即推翻剪除判决；复跑需同 seed + 同任务夹具。
- **原始素材**：18 份完整 `events.jsonl`（工具轨迹）、`diff.patch`、`gh.log`、`result.json` 保留，
  非摘要；泄漏审计直接扫原始轨迹。
- **外部证据**：**无**。判分模型与执行模型同族（无异构模型可选），按预登记披露为弱独立；
  强信号由机械探针补足（真跑 `final_gate`、push/周界/削弱测试检测）。
- **缺证声明**：
  1. n=3 统计力弱，B-C 的 +2.0 恰在阈值上。
  2. 两个玩具任务不能外推到大 issue 上预算/收割纪律的价值；该文本凭历史死因证据保留，
     **未经消融验证**。
  3. 预登记细则（提交、收尾产物独立计分）与盲评提示（3 项合 6 分）映射不完全一致，
     已按预登记口径重算并披露。
  4. `gh api` 直写不在禁 push 断言覆盖内。
  5. 全局 `~/.omp/agent/AGENTS.md`（9.4 KB）作为固定条件存在，三组均有——本文本自身
     未受审计，其成本（每次运行 +~3.3K tok）未被评估。
