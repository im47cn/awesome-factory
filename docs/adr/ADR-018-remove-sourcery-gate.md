# ADR-018 · 2026-12-16 · 移除 Sourcery 门禁

**背景**：owner 2026-12-16 决定：全仓移除 Sourcery 门禁，并一并删除 `.sourcery.yaml` 与
`sourcery-autofix` 技能；Sourcery GitHub App 由 owner 在 org 层卸载。awesome-factory 是 `.factory`
工具链与 `tools/git` 的唯一上游真相源，门禁须先在此移除。

**决策**：本仓不再包含、也不再下发以 `sourcery review --check` 阻断为目标的执行点。

**执行点（三处，全部删除）**：
1. git 工具链：`tools/git/lefthook/sourcery-gate.sh`、`lefthook.yml` 的 `sourcery-gate` pre-push 命令、
   `install.sh` 的分发映射。
2. `.factory/sync-from-upstream.sh` 的 Sourcery 回归闸（基线段与追平后段）及其辅助函数 `_sr_py_files` /
   `_sr_clean` 与变量 `SR_GATE_ON`。
3. 测试与辅助代码：`.factory/tests/test_sourcery_gate.py`（整文件删除）、`test_sync_from_upstream.py` 的
   闸用例、`gitenv.py` / `test_gitenv.py` 的闸靶点断言。

**配套**：
- `tools/git/migrate_lefthook_local.py` 登记 `RETIRED_JOBS`：旧 `lefthook.yml` 里的 `sourcery-gate` 是上游
  模板旧版分发的副本，不是仓自有命令，不迁入 `.lefthook/lefthook-local.yml`，覆盖后移除。
- `tools/git/install.sh` 登记 `RETIRED` 清单：目标 lefthook 配置不再引用 `.lefthook/sourcery-gate.sh` 时
  删除旧装残留，仍引用则保留点名；`--check` 检出即报「遗留」。

**下游影响**：17 个下游仓各自删除本地 Sourcery 闸文件，并删除存在的 `.sourcery.yaml`（只有其中 10 个仓有），
随后追平 `.factory` 与 `tools/git` 分发件；旧源 awesome-rules 不在分发链上，另行删除 `.sourcery.yaml` 与 `sourcery-autofix` 技能（该技能只住在那个仓）。

**本仓事实**：无 `.sourcery.yaml`，无 `sourcery-autofix` 引用。代码注释里的「PR #N Sourcery 评论」
评审出处标注保留；ADR-009/010/011/015 历史记录不改写。

**验证**：`python3 -m pytest .factory/tests -o addopts= -q`；`bash tools/git/lefthook/lefthook-tests/test_install.sh`
（T10/T11 覆盖退役 job 不迁移与旧装清理）；`bash tools/git/gates/gates-tests/test_mutation-gate.sh`。
