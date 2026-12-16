#!/usr/bin/env bash
# install.sh 再注入机制自测：--update 覆盖 lefthook.yml 不再丢仓自有 hook 命令
# （2026-12-06 修复：覆盖前迁移到 .lefthook/lefthook-local.yml，模板 extends 深合并）。
# 只依赖 git+bash+python3（node/npm/lefthook/git 用桩；HOME 指向沙箱防污染真机 ~/.gitmessage）。
# 用法: bash tools/git/lefthook/lefthook-tests/test_install.sh   # 全绿 exit 0
set -u
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
INSTALL="$ROOT/tools/git/install.sh"
TPL="$ROOT/tools/git/lefthook.yml"
MIG="$ROOT/tools/git/migrate_lefthook_local.py"
S="$(mktemp -d "${TMPDIR:-/tmp}/lkinst.XXXXXX")"
trap 'rm -rf "$S"' EXIT

ok=0
bad=0
pass() { ok=$((ok + 1)); echo "✔ $1"; }
fail() { bad=$((bad + 1)); echo "✘ $1"; }
need() { [ "$2" = "0" ] && pass "$1" || fail "$1（rc=$2）"; }

# ── 桩：git(rev-parse 失败→跳过§4, config 吞掉)、npm/node/lefthook(no-op) ──
STUB="$S/stub"; mkdir -p "$STUB"
printf '#!/bin/sh\ncase "$1" in rev-parse) exit 1;; *) exit 0;; esac\n' > "$STUB/git"
printf '#!/bin/sh\necho "{}"\n' > "$STUB/npm"
printf '#!/bin/sh\ncat >/dev/null 2>&1\nexit 0\n' > "$STUB/node"
printf '#!/bin/sh\nexit 0\n' > "$STUB/lefthook"
chmod +x "$STUB"/git "$STUB"/npm "$STUB"/node "$STUB"/lefthook
mkdir -p "$S/home"

run_update() { # $1=目标目录 → 输出落 $1/.out
  HOME="$S/home" PATH="$STUB:$PATH" bash "$INSTALL" --update "$1" >"$1/.out" 2>&1
}

# 仿真下游仓旧 lefthook.yml（模板同名 job 用旧体，含仓自有 jobs 与 gates 注入件）
mk_old_yml() { # $1=输出路径 [含gates=1] [含同名旧体tests=1]
  { echo 'commit-msg:'
    echo '  commands:'
    echo '    commitmsg:'
    echo '      run: bash .lefthook/commitmsg-check.sh {1}'
    echo 'pre-commit:'
    echo '  parallel: true'
    echo '  commands:'
    echo '    coverage-light:'
    echo '      run: bash .lefthook/coverage.sh light {staged_files}'
    echo '    eslint:'
    echo '      glob: "src/**/*.{js,vue}"'
    echo '      run: npx eslint --fix {staged_files}'
    if [ "${2:-0}" = "1" ]; then
      echo '    comment-gate:'
      echo '      run: python3 .lefthook/comment-gate.py check --repo . {staged_files}'
    fi
    echo 'pre-push:'
    echo '  piped: true'
    echo '  commands:'
    echo '    sca-gate:'
    echo '      run: bash .lefthook/sca-gate.sh {push_files}'
    if [ "${3:-0}" = "1" ]; then
      echo '    # 旧体 tests（无 delete-guard 前缀）'
      echo '    tests:'
      echo '      run: bash .lefthook/run-tests.sh {push_files}'
    fi
    if [ "${2:-0}" = "1" ]; then
      echo '    mutation-gate:'
      echo '      use_stdin: true'
      echo '      run: bash .lefthook/mutation-gate.sh'
      echo 'post-merge:'
      echo '  commands:'
      echo '    comment-sync:'
      echo '      run: python3 .lefthook/comment-gate.py sync --repo .'
    fi
  } > "$1"
}

T1_T="$S/t1"; mkdir -p "$T1_T"
mk_old_yml "$T1_T/lefthook.yml" 0 0
echo "── T1 迁移存活 + 模板字节复位 ──"
run_update "$T1_T"; need "T1 --update rc=0" $?
grep -q "↳ 迁移 pre-commit.eslint" "$T1_T/.out" && pass "T1 报告点名 eslint" || fail "T1 报告缺 eslint（见 $(tail -3 "$T1_T/.out")）"
cmp -s "$TPL" "$T1_T/lefthook.yml" && pass "T1 lefthook.yml 与上游模板字节一致" || fail "T1 lefthook.yml ≠ 模板"
grep -q "parallel: true" "$T1_T/.lefthook/lefthook-local.yml" && pass "T1 hook 级标量 parallel 迁入" || fail "T1 parallel 未迁"
grep -q "run: npx eslint --fix {staged_files}" "$T1_T/.lefthook/lefthook-local.yml" \
  && pass "T1 eslint 体逐字保真" || fail "T1 eslint 体丢失/变形"
grep -q "coverage-light" "$T1_T/.lefthook/lefthook-local.yml" \
  && fail "T1 模板同名 job 误迁（coverage-light）" || pass "T1 模板同名 job 未误迁"
! grep -q "sca-gate" "$T1_T/lefthook.yml" && pass "T1 模板本体干净（无残留自有 job）" || fail "T1 模板被污染"

echo "── T2 幂等：再次 --update 产物字节不变 ──"
M1=$(md5 -q "$T1_T/.lefthook/lefthook-local.yml")
run_update "$T1_T"; need "T2 rc=0" $?
M2=$(md5 -q "$T1_T/.lefthook/lefthook-local.yml")
[ "$M1" = "$M2" ] && pass "T2 local 文件字节不变" || fail "T2 产物漂移"
grep -q "↳ 迁移" "$T1_T/.out" && fail "T2 二次运行重复迁移" || pass "T2 无重复迁移"

T3_T="$S/t3"; mkdir -p "$T3_T"
mk_old_yml "$T3_T/lefthook.yml" 0 1
echo "── T3 同名不同体：告警不迁移，上游版本生效 ──"
run_update "$T3_T"; need "T3 rc=0" $?
grep -q "⚠ pre-push.tests 与上游同名不同体" "$T3_T/.out" && pass "T3 告警点名 tests" || fail "T3 缺告警"
grep -q "tests" "$T3_T/.lefthook/lefthook-local.yml" 2>/dev/null && fail "T3 tests 被误迁移" || pass "T3 tests 未迁移"
grep -q "pre-push-delete-guard.sh || bash .lefthook/run-tests.sh" "$T3_T/lefthook.yml" \
  && pass "T3 上游新版 tests 体在位" || fail "T3 上游体丢失"

T4_T="$S/t4"; mkdir -p "$T4_T"
echo "── T4 首装（无旧 yml）：不建 local 文件 ──"
run_update "$T4_T"; need "T4 rc=0" $?
[ -f "$T4_T/lefthook.yml" ] && pass "T4 模板就位" || fail "T4 模板未装"
[ -f "$T4_T/.lefthook/lefthook-local.yml" ] && fail "T4 空仓误建 local 文件" || pass "T4 未建 local 文件"

T5_T="$S/t5"; mkdir -p "$T5_T"
mk_old_yml "$T5_T/lefthook.yml" 1 0
echo "── T5 gates 三件不迁移（留待 §4b 重注入）──"
run_update "$T5_T"; need "T5 rc=0" $?
for j in comment-gate mutation-gate comment-sync; do
  grep -q "$j" "$T5_T/.lefthook/lefthook-local.yml" && fail "T5 $j 误入 local 文件" || pass "T5 $j 未迁移"
done
grep -q "留待 install.sh 重注入" "$T5_T/.out" && pass "T5 报告说明 gates 去向" || fail "T5 报告缺去向说明"

T6_T="$S/t6"; mkdir -p "$T6_T"
printf 'pre-commit:\n\tcommands:\n\t\tx:\n\t\t\trun: echo hi\n' > "$T6_T/lefthook.yml"
echo "── T6 结构守卫：tab 缩进 → 中止覆盖，原文件未动 ──"
run_update "$T6_T"; R=$?
[ "$R" != "0" ] && pass "T6 非零退出" || fail "T6 rc=${R}（应失败）"
grep -q "无法归类\|tab 缩进" "$T6_T/.out" && pass "T6 报告根因" || fail "T6 报告缺根因"
grep -q "run: echo hi" "$T6_T/lefthook.yml" && pass "T6 原文件未动" || fail "T6 原文件被覆盖"
[ -f "$T6_T/.lefthook/lefthook-local.yml" ] && fail "T6 失败路径误建 local" || pass "T6 未建 local"

T7_T="$S/t7"; mkdir -p "$T7_T/.lefthook"
run_update "$T7_T"
printf 'pre-commit:\n  commands:\n    lint-staged:\n      run: npx my-own-lint-staged\n' \
  > "$T7_T/.lefthook/lefthook-local.yml"
echo "── T7 --check：同名冲突为信息项，不改退出码 ──"
HOME="$S/home" PATH="$STUB:$PATH" bash "$INSTALL" --check "$T7_T" >"$T7_T/.cout" 2>&1; need "T7 rc=0（分发件一致）" $?
grep -q "冲突  pre-commit.lint-staged" "$T7_T/.cout" && pass "T7 点名遮蔽冲突" || fail "T7 缺冲突提示"

T8_T="$S/t8"; mkdir -p "$T8_T/.lefthook"
mk_old_yml "$T8_T/lefthook.yml" 0 0
printf '# 已有 local\npre-push:\n  commands:\n    sca-gate:\n      run: bash .lefthook/sca-gate-v1.sh {push_files}\n' \
  > "$T8_T/.lefthook/lefthook-local.yml"
echo "── T8 local 已有同名不同体：保留现值不覆盖 ──"
python3 "$MIG" --template "$TPL" --old "$T8_T/lefthook.yml" \
  --local "$T8_T/.lefthook/lefthook-local.yml" >"$T8_T/.out" 2>&1
need "T8 rc=0" $?
grep -q "保留现值" "$T8_T/.out" && pass "T8 报告保留决策" || fail "T8 缺保留报告"
grep -q "sca-gate-v1" "$T8_T/.lefthook/lefthook-local.yml" && pass "T8 现值未被覆盖" || fail "T8 现值丢失"
grep -q "# 已有 local" "$T8_T/.lefthook/lefthook-local.yml" && pass "T8 既有头注释保真" || fail "T8 头注释丢失"

echo "── T9 真实下游仓回归：waa-admin/developer/gateway/service 现网 yml 迁移面核对 ──"
SRC=/Users/dreambt/sources/open-platform
# 模板同名 job 集（遮蔽面判定用），先于循环生成
python3 - "$TPL" "$S/.tpl_names" <<'PYEOF'
import re, sys
out, hook = [], None
for ln in open(sys.argv[1]).read().splitlines():
    if not ln.startswith(" ") and ln.endswith(":") and ln[:-1] != "extends":
        hook = ln[:-1]
    m = re.match(r"^    ([A-Za-z][A-Za-z0-9_-]*):", ln)
    if m and hook:
        out.append(hook + "." + m.group(1))
open(sys.argv[2], "w").write("\n".join(out))
PYEOF
for r in gtsp-waa-admin gtsp-wop-developer gtsp-wop-gateway gtsp-wop-service; do
  R9="$S/r9-$r"; mkdir -p "$R9/.lefthook"
  if [ -f "$SRC/$r/lefthook.yml" ]; then
    cp "$SRC/$r/lefthook.yml" "$R9/lefthook.yml"
    python3 "$MIG" --template "$TPL" --old "$R9/lefthook.yml" \
      --local "$R9/.lefthook/lefthook-local.yml" >"$R9/.out" 2>&1
    need "T9 $r 迁移 rc=0" $?
    # 守恒：local 文件 job 头数 = 报告 job 迁移行数（python 计数，绕开 bash 3.2 多字节地雷）
    COUNTS=$(python3 - "$R9/.out" "$R9/.lefthook/lefthook-local.yml" <<'PYEOF'
import re, sys, os
out = open(sys.argv[1]).read() if os.path.exists(sys.argv[1]) else ""
m = sum(1 for l in out.splitlines() if l.startswith("  ↳ 迁移") and " → " in l)
l = 0
if os.path.exists(sys.argv[2]):
    for ln in open(sys.argv[2]):
        if re.match(r"^    [A-Za-z][A-Za-z0-9_-]*:", ln):
            l += 1
print(m, l)
PYEOF
)
    M=${COUNTS% *}; L=${COUNTS#* }
    [ "$L" = "$M" ] && pass "T9 ${r} 迁移数守恒（${M}）" || fail "T9 ${r} 报告 ${M} ≠ 产物 ${L}"
    DUP=$(python3 - "$S/.tpl_names" "$R9/.lefthook/lefthook-local.yml" <<'PYEOF'
import re, sys, os
tpl = set(l.strip() for l in open(sys.argv[1]) if l.strip())
loc = open(sys.argv[2]).read() if os.path.exists(sys.argv[2]) else ""
hook, dup = None, []
for ln in loc.splitlines():
    if not ln.startswith(" ") and ln.endswith(":"):
        hook = ln[:-1]
    m = re.match(r"^    ([A-Za-z][A-Za-z0-9_-]*):", ln)
    if m and (hook + "." + m.group(1)) in tpl:
        dup.append(hook + "." + m.group(1))
print(",".join(dup))
PYEOF
)
    [ -z "$DUP" ] && pass "T9 $r 无模板同名遮蔽" || fail "T9 $r 遮蔽: $DUP"
  else
    echo "（跳过 T9 ${r}：本机无该仓检出）"
  fi
done

# 仿真下线前的模板（含 sourcery-gate job，即下游现网旧 lefthook.yml 形态）+ 一件仓自有 job
# （令迁移计划非空，渲染阶段执行——只测计划阶段会漏掉渲染侧过滤）
mk_retired_yml() { # $1=输出路径
  python3 - "$TPL" "$1" <<'PYEOF'
import sys
old = open(sys.argv[1]).read().splitlines()
i = next(n for n, l in enumerate(old) if l.startswith("    # CodeRabbit"))
old[i:i] = ["    custom-gate:", "      run: bash .lefthook/custom-gate.sh {push_files}",
            "    sourcery-gate:", "      use_stdin: true",
            "      run: bash .lefthook/pre-push-delete-guard.sh || bash .lefthook/sourcery-gate.sh {push_files}"]
open(sys.argv[2], "w").write("\n".join(old) + "\n")
PYEOF
}

echo "── T10 已下线分发件：--update 清理、退役 job 不迁入 local、旧装残留单独构成漂移 ──"
T10_T="$S/t10"; mkdir -p "$T10_T/.lefthook"
mk_retired_yml "$T10_T/lefthook.yml"
echo "# 旧装残留" > "$T10_T/.lefthook/sourcery-gate.sh"
run_update "$T10_T"; need "T10 --update rc=0" $?
[ ! -e "$T10_T/.lefthook/sourcery-gate.sh" ] && pass "T10 旧装 sourcery-gate.sh 已清理" || fail "T10 sourcery-gate.sh 残留"
grep -q "已清理下线分发件" "$T10_T/.out" && pass "T10 报告清理" || fail "T10 缺清理报告"
if grep -q "sourcery-gate" "$T10_T/lefthook.yml" "$T10_T/.lefthook/lefthook-local.yml" 2>/dev/null; then
  fail "T10 退役 job 经 lefthook 配置复活"
else
  pass "T10 退役 job 不迁入 local"
fi
grep -q "custom-gate" "$T10_T/.lefthook/lefthook-local.yml" && pass "T10 同批仓自有 job 照迁" || fail "T10 仓自有 job 丢失"
grep -q "已下线上游模板 job，不迁移" "$T10_T/.out" && pass "T10 报告退役 job 去向" || fail "T10 缺退役报告"
HOME="$S/home" PATH="$STUB:$PATH" bash "$INSTALL" --check "$T10_T" >"$T10_T/.cout2" 2>&1
need "T10 清理后 --check rc=0" $?
# 分发件已一致后单独回放旧装残留：仅它一件即构成漂移（更新前的目标本就缺分发件，
# 那时的非零 rc 证明不了旧装残留自身计入漂移）
echo "# 旧装残留" > "$T10_T/.lefthook/sourcery-gate.sh"
HOME="$S/home" PATH="$STUB:$PATH" bash "$INSTALL" --check "$T10_T" >"$T10_T/.cout3" 2>&1; R=$?
[ "$R" = "1" ] && grep -q "遗留  .lefthook/sourcery-gate.sh" "$T10_T/.cout3" \
  && pass "T10 旧装残留单独构成漂移：--check rc=1 且报遗留" || fail "T10 --check 未按旧装残留报漂移（rc=${R}）"

echo "── T11 install 拒绝覆盖旧 yml：仍被引用的旧件保留点名 ──"
T11_T="$S/t11"; mkdir -p "$T11_T/.lefthook"
mk_retired_yml "$T11_T/lefthook.yml"
echo "# 旧装残留" > "$T11_T/.lefthook/sourcery-gate.sh"
HOME="$S/home" PATH="$STUB:$PATH" bash "$INSTALL" "$T11_T" </dev/null >"$T11_T/.out" 2>&1
need "T11 install rc=0" $?
[ -f "$T11_T/.lefthook/sourcery-gate.sh" ] && pass "T11 仍被引用 → 旧件保留" || fail "T11 旧件被误删（push 会断）"
grep -q "保留 .lefthook/sourcery-gate.sh" "$T11_T/.out" && pass "T11 保留点名" || fail "T11 缺保留点名"

echo "── T12 退役判定按 hook + job 名：其他 hook 下的同名仓自有 job 照迁 ──"
T12_T="$S/t12"; mkdir -p "$T12_T/.lefthook"
mk_retired_yml "$T12_T/lefthook.yml"
# 往既有 pre-commit 段追加一件同名仓自有 job（pre-push 之外）
python3 - "$T12_T/lefthook.yml" <<'PYEOF'
import sys
p = sys.argv[1]
ls = open(p).read().splitlines()
i = ls.index("pre-push:")
ls[i:i] = ["    sourcery-gate:", "      run: bash .lefthook/custom-check.sh"]
open(p, "w").write("\n".join(ls) + "\n")
PYEOF
echo "# 旧装残留" > "$T12_T/.lefthook/sourcery-gate.sh"
run_update "$T12_T"; need "T12 --update rc=0" $?
JOBS=$(python3 - "$T12_T/.lefthook/lefthook-local.yml" <<'PYEOF'
import re, sys
hook, out = None, []
for ln in open(sys.argv[1]):
    if not ln.startswith(" ") and ln.rstrip().endswith(":"):
        hook = ln.strip()[:-1]
    m = re.match(r"^    ([A-Za-z0-9_-]+):", ln)
    if m:
        out.append(hook + "." + m.group(1))
print(" ".join(sorted(out)))
PYEOF
)
[ "$JOBS" = "pre-commit.sourcery-gate pre-push.custom-gate" ] \
  && pass "T12 pre-push.sourcery-gate 退役、pre-commit.sourcery-gate 照迁" || fail "T12 local jobs=$JOBS"
[ ! -e "$T12_T/.lefthook/sourcery-gate.sh" ] && pass "T12 旧装 sourcery-gate.sh 已清理" || fail "T12 sourcery-gate.sh 残留"

echo "── T13 配置无法读取：按仍引用处理（fail-closed）──"
T13_T="$S/t13"; mkdir -p "$T13_T/.lefthook"
mk_retired_yml "$T13_T/lefthook.yml"
echo "# 旧装残留" > "$T13_T/.lefthook/sourcery-gate.sh"
chmod 000 "$T13_T/lefthook.yml"
HOME="$S/home" PATH="$STUB:$PATH" bash "$INSTALL" "$T13_T" </dev/null >"$T13_T/.out" 2>&1; R=$?
chmod 644 "$T13_T/lefthook.yml"
if [ "$(id -u)" = "0" ]; then
  echo "（跳过 T13：root 下 chmod 000 不生效）"
else
  need "T13 install rc=0" $R
  [ -f "$T13_T/.lefthook/sourcery-gate.sh" ] && pass "T13 配置不可读 → 旧件保留" || fail "T13 配置不可读仍删旧件（push 会断）"
  grep -q "无法读取" "$T13_T/.out" && pass "T13 保留点名含无法读取" || fail "T13 缺无法读取提示"
fi

echo "── T14 仅整行注释提到旧件：不算引用，照常清理 ──"
T14_T="$S/t14"; mkdir -p "$T14_T/.lefthook"
cp "$TPL" "$T14_T/lefthook.yml"
printf '# 已有 local\npre-push:\n  commands:\n    # sourcery-gate.sh 已下线，勿再调用\n    sca-gate:\n      run: bash .lefthook/sca-gate.sh {push_files}\n' \
  > "$T14_T/.lefthook/lefthook-local.yml"
echo "# 旧装残留" > "$T14_T/.lefthook/sourcery-gate.sh"
run_update "$T14_T"; need "T14 --update rc=0" $?
[ ! -e "$T14_T/.lefthook/sourcery-gate.sh" ] && pass "T14 整行注释提及不拦清理" || fail "T14 注释提及被当成引用，旧件残留"

echo "── T15 .lefthook 是符号链接：拒绝沿链删除，仓外旧件原样 ──"
T15_T="$S/t15"; T15_OUT="$S/t15-out"; mkdir -p "$T15_T" "$T15_OUT"
echo "# 仓外旧装残留" > "$T15_OUT/sourcery-gate.sh"
ln -s "$T15_OUT" "$T15_T/.lefthook"
run_update "$T15_T"; need "T15 --update rc=0" $?
[ -f "$T15_OUT/sourcery-gate.sh" ] && pass "T15 仓外旧件未被删" || fail "T15 沿软链删了仓外文件"
grep -q "符号链接" "$T15_T/.out" && pass "T15 报告拒绝沿链删除" || fail "T15 缺软链拒绝提示"

echo
echo "═══ install 再注入自测: ok=$ok bad=$bad ═══"
[ "$bad" -eq 0 ] || exit 1
exit 0
