#!/usr/bin/env bash
# upstream-sync-check.sh — M2：工厂机制自动消费上游修复（设计 §11.2）。
#
# 不复用 fix-issue 链：guard PERIMETER 含 .factory/（质检线纪律），链内
# 工具链改动必被周界门拦下——工具链自变更走本确定性 PR 流（机器执行、
# 人类合并），与 validate-pr 同构。全程零 LLM 节点，不占 R4 熔断预算。
#
# 用法: upstream-sync-check.sh [--dry-run]
# 分诊（确定性，无 LLM）:
#   full 漂移  → apply → 同步门 → factory/sync-<锚点短SHA> 分支 push
#                → gh pr create（factory:needs-review）→ 人工合并
#   local 漂移 → gh issue create 落 needs-human（local 面是语义决策，
#                不可自动合并——判据 c 周界语义在同步面的投影）
#   无漂移     → 静默退出 0
#
# 护栏（设计 §11.2 第 4 条）:
#   - 幂等：PR head 分支名含锚点 SHA，同锚点重跑 push 同分支（PR 自动
#     更新），不叠加 PR
#   - fail-closed：同步门红不 push（并回退本次 apply），漂移保留人工介入（退出码 1）
#   - 凭据探测：gh auth 不可用（无凭据环境）→ 降级为本地报告 + exit 3，
#     由调用方（dispatch）决定落 issue 或仅记日志——降级不产生任何
#     远端副作用
#   - 自我指涉由调用方处理：apply 后 dispatch 当轮即止（本脚本退出码 0
#     即「已应用」，dispatch 见 0 即停本轮后续派发）
#
# 退出码: 0 = 无漂移或 PR 已开（同步已推进，调用方当轮即止）
#         1 = 漂移存在但推进失败（同步门红/分支推失败）→ 人工介入
#         2 = 用法/上游不可用/锁文件缺 upstream 字段/基线不可解析（#133）
#         3 = 无凭据降级（本地已报告，无远端副作用）
set -euo pipefail

DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

REPO="$(git rev-parse --show-toplevel)"
FACTORY="$REPO/.factory"
HOST="python3 ${FACTORY}/hosting.py"
LOCK="$FACTORY/upstream-lock.json"

# 基线分支两级解析（与 fix-issue.sh 同不变量，issue #133 收口）：env 显式 →
# origin 实际默认分支；两者皆无 fail-closed 拒猜——固定回退 main 在
# master 仓上落错基线。分步执行：set -e 下 $(...) 内嵌失败带 git rc 直接
# 终止（fix-issue #133 实测 rc=128），|| 兜底接不住。
BASE_BRANCH="${FACTORY_BASE_BRANCH:-}"
if [ -z "${BASE_BRANCH}" ]; then
  BASE_BRANCH="$(git -C "${REPO}" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||' || true)"
fi
[ -n "${BASE_BRANCH}" ] || { echo "[base] FACTORY_BASE_BRANCH 未配置且 origin/HEAD 默认分支不可读：拒猜基线，fail-closed 终止（issue #133）" >&2; exit 2; }

# 上游路径：锁文件 upstream 字段（M2 约定）> 环境变量 > 退出 2
UP="$(python3 -c '
import json, sys
try: print(json.loads(open(sys.argv[1]).read())["upstream"])
except Exception: pass' "$LOCK" 2>/dev/null || true)"
UP="${FACTORY_UPSTREAM:-${UP:-}}"
[ -n "$UP" ] || { echo "upstream-sync: upstream-lock.json 缺 upstream 字段且未设 FACTORY_UPSTREAM" >&2; exit 2; }

# 锚点 = 上游默认分支 HEAD：M2 的语义是「追平上游」，不是「校验本地 vs 旧
# 安装点」——后者令安装点冻结后 --check 恒报干净，形成假象（finding
# 2026-12-06）；与 downstream-check.sh 已用的 --anchor main 口径一致。默认
# 分支取自上游仓（拒猜 main：#133 同源，master 型上游会落错基线）。
git -C "$UP" rev-parse --git-dir >/dev/null 2>&1 \
  || { echo "上游仓不可用: $UP" >&2; exit 2; }
UP_HEAD_REF="$(git -C "$UP" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
[ -n "$UP_HEAD_REF" ] || { echo "upstream-sync: 上游默认分支不可解析（fail-closed，拒猜 main）" >&2; exit 2; }
SYNC_ARGS=(--anchor "$UP_HEAD_REF")

# 凭据探测：无凭据环境降级（设计约束：降级不产生远端副作用）
if ! ${HOST} auth ok >/dev/null 2>&1; then
  echo "upstream-sync: 无托管平台凭据（降级模式）——本地漂移报告：" >&2
  bash "$FACTORY/sync-from-upstream.sh" "$UP" --check "${SYNC_ARGS[@]}" 2>&1 | sed 's/^/  /' >&2 || true
  echo "upstream-sync: 人工追平: $FACTORY/sync-from-upstream.sh $UP --apply ${SYNC_ARGS[*]}" >&2
  exit 3
fi

# 漂移检查：--check exit 1 = full 面有漂移；local 面仅报告（stdout 摘要）。
# rc=0 干净；rc=1 漂移；rc=2+（用法/上游不可用/锚点不可解析）是致命失败——
# 输出不带 [local]/[full] 标记，落入下方分支会被当「无漂移」吞掉而 exit 0，
# 调用方把致命检查失败误判为干净（Sourcery PR#14 评论 1）→ 必须原样上抛
CHECK_RC=0
CHECK_OUT="$(bash "$FACTORY/sync-from-upstream.sh" "$UP" --check "${SYNC_ARGS[@]}" 2>&1)" || CHECK_RC=$?
if [ "$CHECK_RC" -eq 0 ]; then
  echo "$CHECK_OUT" | grep -q 'local.*人工\|漂移' || true
  echo "upstream-sync: full 面与上游 ${UP_HEAD_REF} 一致，无动作"
  exit 0
fi
if [ "$CHECK_RC" -ge 2 ]; then
  echo "$CHECK_OUT" >&2
  exit "$CHECK_RC"
fi

echo "$CHECK_OUT"
# local 漂移落 needs-human issue（零 LLM 分诊：语义决策归人类）
if echo "$CHECK_OUT" | grep -q '\[local\].*差'; then
  LOCAL_SUMMARY="$(echo "$CHECK_OUT" | grep '\[local\].*差' | head -20)"
  if [ "$DRY" = 0 ]; then
    ${HOST} issue create --title "factory 上游 local 面漂移（人工合并）" \
      --label factory:needs-human --body "上游 \`${UP}\` 与本仓 local 面文件存在分叉——local 含仓特定区，不可自动合并（设计 §11.2 分诊）。

正道：对上游修通用缺陷 → feedback-upstream.sh 反哺 PR → 上游合并 → 本仓 --apply 追平。

${LOCAL_SUMMARY}

## 验收（可机械判定）

- [ ] \`bash .factory/sync-from-upstream.sh ${UP} --check\` 不再报 [local] 分叉，或本 issue 下留有人工合并决策评论" \
      && echo "upstream-sync: local 漂移已落 needs-human issue" \
      || echo "upstream-sync: issue 创建失败（继续 full 面处理）" >&2
  else
    echo "[dry-run] 将创建 local 漂移 issue: ${LOCAL_SUMMARY}"
  fi
fi

# full 漂移 → 确定性 PR 流
if echo "$CHECK_OUT" | grep -q '\[full\].*漂移\|\[full\].*缺失'; then
  if [ "$DRY" = 1 ]; then
    echo "[dry-run] full 漂移存在，将走确定性 PR 流（apply → 同步门 → PR）"
    exit 1
  fi
  # 同步门 = 本仓 factory-local.json 的 final_gate_cmd（ADR-009 数据面）。
  # 旧实现硬编码 bash tools/gauntlet.sh——该脚本 2026-09-29 迁出本仓后，
  # 上游与下游皆无此文件，apply 档结构性 rc=127 必红（finding 2026-12-06）。
  # 门命令本就逐仓声明（下游＝本仓全量测试门），此处只作第四个消费方；
  # 缺失 fail-closed 拒猜默认门（弱化 fail-closed 等于没有门）。
  GATE_CMD="$(python3 -c '
import json, sys
try: print(json.load(open(sys.argv[1]))["final_gate_cmd"])
except Exception: pass' "$FACTORY/factory-local.json" 2>/dev/null || true)"
  [ -n "$GATE_CMD" ] || {
    echo "upstream-sync: factory-local.json 缺 final_gate_cmd——同步门不可解析（fail-closed，未 apply）" >&2
    exit 1
  }
  read -r -a GATE_ARGS <<< "$GATE_CMD"
  # apply 前要求 .factory 无 tracked 未提交改动（与 --commit 同一守卫口径）：
  # 红门后回退才是可逆的——否则回退会连人工手改一并抹掉
  dirty="$(git -C "$REPO" status --porcelain -- .factory | grep -v '^??' || true)"
  [ -z "$dirty" ] || {
    echo "upstream-sync: .factory 有未提交 tracked 改动，拒绝 apply（先落库或反哺）:" >&2
    printf '%s\n' "$dirty" >&2
    exit 1
  }
  bash "$FACTORY/sync-from-upstream.sh" "$UP" --apply "${SYNC_ARGS[@]}"
  echo "-- 同步门（factory-local.json final_gate_cmd: ${GATE_CMD}）--"
  if ! ( cd "$REPO" && "${GATE_ARGS[@]}" ); then
    # 回退本次 apply 的 tracked 改动（untracked 保留）：红门不留半同步工作树，
    # 否则下一轮 --check 又见漂移、再 apply，循环空转且 PR 永不开出
    git -C "$REPO" checkout -- .factory
    echo "upstream-sync: 同步门红——已回退本次 apply（未 push），漂移保留人工介入（fail-closed）" >&2
    exit 1
  fi
  ANCHOR="$(python3 -c '
import json, sys
print(json.loads(open(sys.argv[1]).read())["anchor"][:9])' "$LOCK")"
  BR="factory/sync-${ANCHOR}"
  git add .factory
  if git diff --cached --quiet; then
    echo "upstream-sync: apply 后无待提交变更（内容已等价）"
    exit 0
  fi
  git commit -qm "chore(factory): 上游同步追平 ${ANCHOR}（M2 确定性 PR 流）"
  git push -q --no-verify origin "HEAD:refs/heads/${BR}"
  # base 显式（PR #116 拒猜 + #133 收口）：两级解析值，不猜默认
  PR_URL="$(${HOST} pr create --head "$BR" --title "chore(factory): 上游同步追平（${ANCHOR}）" \
    --base "${BASE_BRANCH}" \
    --label factory:needs-review \
    --body "M2 确定性 PR 流（设计 §11.2）：full 面漂移自动追平，机器执行、人工合并。

- 锚点: \`${ANCHOR}\`
- 同步门（本仓 factory-local.json final_gate_cmd）已过（fail-closed：红门不 push）
- 同锚点重跑幂等（push 同分支，PR 自动更新）" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("url") or "")')" \
    || PR_URL="(PR 已存在或创建失败——分支 ${BR} 已推送，可手工开 PR)"
  echo "upstream-sync: 同步 PR ${PR_URL}（人工合并）"
  exit 0
fi

# 只有 local 漂移（无 full）：不建同步分支
echo "upstream-sync: 仅 local 面漂移——已落 issue，无 full 动作"
exit 0
