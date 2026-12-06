#!/usr/bin/env bash
# coverage.sh 全量红线确定性测试（仿 gates/gates-tests/test_mutation-gate.sh 先例）
# 用法: bash tools/git/lefthook/lefthook-tests/test_coverage.sh [coverage.sh 路径]
#       （缺省测同目录 coverage.sh; 传路径可对任意版本做前后语义对照）
# 计数器取下游真实报告（gtsp-wop-callback develop@e6ed163, 真实 jacoco.xml 原始数）:
#   行 6466/6525=99.10% 绿; 分支 3117/3181=97.99% <98% → 无预算必红, 预算 32/30 → 扣除后 99.58/98.92 双绿
# 覆盖: 无预算红线真拦(T1, 兼回归预置零缺陷——缺它 set -u 子 shell 中止旧版 rc=0 静默放行) /
#       台账缺失不再 fail-closed(T2/T3, 去掉 LEDGER_TOTAL 的核心语义) / 前导零十进制化(T4) /
#       环境变量注入被预置零阻断(T5, 信任边界) / 预算吃满棘轮上限(T6)
# 兼容 macOS bash 3.2: 不用 mapfile/${var,,}; set -u 空数组用 ${DIRS[@]+...} 守卫
set -u

LEFTHOOK=$(cd "$(dirname "$0")/.." && pwd)
COV="${1:-$LEFTHOOK/coverage.sh}"
PASS=0; FAIL=0
DIRS=()

ok()  { PASS=$((PASS+1)); echo "  ✓ $1"; }
bad() { FAIL=$((FAIL+1)); echo "  ✗ $1"; }
# shellcheck disable=SC2329  # 经 trap cleanup EXIT 间接调用
cleanup() {
  for d in ${DIRS[@]+"${DIRS[@]}"}; do rm -rf "$d" "$d.git" 2>/dev/null; done
}
trap cleanup EXIT

mkrepo() { # → $T: 临时仓, 已推 origin(@{push} 可解析), 桩 mvn/mvnd/dc + 真实 jacoco 计数
  T=$(mktemp -d "${TMPDIR:-/tmp}/cov-t.XXXXXX")
  DIRS+=("$T")
  mkdir -p "$T/stubs" "$T/src/main/java/demo" "$T/.lefthook"
  # 桩 mvn: 忽略全部参数, 直接写真实计数 jacoco.xml（clean/test/report 都走这里）。
  # 报告须含 Foo.java 的插桩行 nr=1（= diff 新增行）——上游 49fee23 行号交集分类器
  # 按报告对证据, 无 sourcefile 即「收集缺口」拦截; 报告级 counter 置文档序最后供 jacoco_totals 取值
  cat > "$T/stubs/mvn" <<'EOF'
#!/bin/bash
mkdir -p target/site/jacoco
printf '%s\n' '<report name="t">' \
  '<package name="demo">' \
  '<sourcefile name="Foo.java">' \
  '<line nr="1" mi="0" ci="2" mb="0" cb="0"/>' \
  '</sourcefile>' \
  '<counter type="LINE" missed="59" covered="6466"/>' \
  '<counter type="BRANCH" missed="64" covered="3117"/>' \
  '</package>' \
  '<counter type="LINE" missed="59" covered="6466"/>' \
  '<counter type="BRANCH" missed="64" covered="3117"/>' \
  '</report>' > target/site/jacoco/jacoco.xml
EOF
  cp "$T/stubs/mvn" "$T/stubs/mvnd"   # coverage.sh 优先探测 mvnd, 不桩会跑真构建
  # 桩 diff-cover: 脚本内 dc() 优先找 PATH 的 diff-cover 本尊; 静默 rc=0 隔离出全量红线被测面
  printf '#!/bin/bash\nexit 0\n' > "$T/stubs/diff-cover"
  chmod +x "$T/stubs/mvn" "$T/stubs/mvnd" "$T/stubs/diff-cover"
  printf '%s\n' '<project><build><plugins><plugin>' \
    '  <artifactId>jacoco-maven-plugin</artifactId><version>0.8.11</version>' \
    '</plugin></plugins></build></project>' > "$T/pom.xml"
  git -C "$T" init -q -b master
  git -C "$T" config user.email t@t.t
  git -C "$T" config user.name t
  echo 'package demo; public class Foo {}' > "$T/src/main/java/demo/Foo.java"
  git -C "$T" add -A
  git -C "$T" -c commit.gpgsign=false commit -qm init
  git -C "$T" init -q --bare "$T.git"
  git -C "$T" remote add origin "$T.git"
  git -C "$T" push -q -u origin master
  echo 'package demo; public class Foo { int a = 1; }' > "$T/src/main/java/demo/Foo.java"
  git -C "$T" -c commit.gpgsign=false commit -qam ahead
}

OUT=''; RC=0
run_cov() { OUT=$(cd "$T" && env PATH="$T/stubs:$PATH" bash "$COV" full 2>&1); RC=$?; }

expect() { # $1=用例名 $2=期望rc $3=输出须含的字面量(可空)
  run_cov
  if [ "$RC" -ne "$2" ]; then
    bad "$1: 期望 rc=$2 实得 $RC"
    printf '%s\n' "$OUT" | tail -6 | sed 's/^/      /'
    return 0
  fi
  if [ -n "${3:-}" ] && ! printf '%s\n' "$OUT" | grep -qF -- "$3"; then
    bad "$1: rc=$2 对, 但输出缺「$3」"
    printf '%s\n' "$OUT" | tail -6 | sed 's/^/      /'
    return 0
  fi
  ok "$1 (rc=$RC)"
}

# ── coverage.sh full ───────────────────────────────────────────────────────

# T1: 无预算文件, 分支实数 97.99%<98% → 红线真拦截（预置零缺陷旧版此处 rc=0 静默放行）
mkrepo
expect "T1 无预算文件: 分支红线真拦截" 1 '全量分支覆盖'

# T2: 预算 32/30 且台账不存在 → 双绿（预算>0 不再要求 LEDGER_TOTAL 申报行, 旧版 rc=1 fail-closed）
printf 'BUDGET_LINE_MISSED=32\nBUDGET_BRANCH_MISSED=30\n' > "$T/.lefthook/coverage-budget.env"
expect "T2 预算32/30无台账: 不再 fail-closed" 0 '豁免预算生效'

# T3: 台账文件存在但无 LEDGER_TOTAL 申报行 → 同样放行（台账退回纯 CR 文档, 不参与门禁）
printf '# 台账逐项条目（CR 审查口径）\n' > "$T/.lefthook/coverage-exemptions.md"
expect "T3 台账存在但无申报行: 同样放行" 0 '全量行覆盖'
rm -f "$T/.lefthook/coverage-exemptions.md"

# T4: 前导零预算 032/030（10# 十进制化, 否则按八进制解析语法错误中止）
printf 'BUDGET_LINE_MISSED=032\nBUDGET_BRANCH_MISSED=030\n' > "$T/.lefthook/coverage-budget.env"
expect "T4 前导零预算 032/030: 十进制化生效" 0 '行 ≤32 / 分支 ≤30'

# T5: 环境变量注入 9999 试图绕过, 无预算文件 → 预置零阻断, 红线仍拦
rm -f "$T/.lefthook/coverage-budget.env"
export BUDGET_LINE_MISSED=9999 BUDGET_BRANCH_MISSED=9999
expect "T5 环境变量注入 9999: 预置零阻断绕过" 1 '全量分支覆盖'
unset BUDGET_LINE_MISSED BUDGET_BRANCH_MISSED

# T6: 预算吃满 200/300（实 missed 59/64 ≤ 预算 → 满分绿, 棘轮上限语义）
printf 'BUDGET_LINE_MISSED=200\nBUDGET_BRANCH_MISSED=300\n' > "$T/.lefthook/coverage-budget.env"
expect "T6 预算吃满 200/300: 棘轮上限" 0 '✓'

# ── pom <exclude> 归一化（2026-12-06: 排除类被误拦为收集缺口）──────────────
# 场景: 变更集含桩报告外的新类 Bar（jacoco.xml 只含 Foo → sf_rc=4 → exclude 匹配路径）
echo 'package demo; public class Bar {}' > "$T/src/main/java/demo/Bar.java"
git -C "$T" add -A
git -C "$T" -c commit.gpgsign=false commit -qm ahead2
pom_with_exclude() { # $1=exclude 模式（pom.xml 工作树版即可, 分类器只看 java diff）
  printf '%s\n' '<project><build><plugins><plugin>' \
    '  <artifactId>jacoco-maven-plugin</artifactId><version>0.8.11</version>' \
    '  <configuration><excludes>' \
    "    <exclude>$1</exclude>" \
    '  </excludes></configuration>' \
    '</plugin></plugins></build></project>' > "$T/pom.xml"
}

# T7: JaCoCo 惯例书写 **/demo/Bar.class（带 .class 后缀）→ 归一化后放行
#     （修复前 cls=demo/Bar 与模式永不匹配 → 误拦「收集缺口」rc=1）
pom_with_exclude '**/demo/Bar.class'
expect "T7 pom exclude 带 .class 后缀: 归一化后放行" 0 ''

# T8: 无后缀书写 **/demo/Bar → 直接匹配（回归守护, 修复前后都须绿）
pom_with_exclude '**/demo/Bar'
expect "T8 pom exclude 无后缀: 直接匹配" 0 ''

# T9: 排除的是别的类（Wrong.class）→ Bar 仍按收集缺口拦截（fail-closed 语义不放宽）
pom_with_exclude '**/demo/Wrong.class'
expect "T9 pom exclude 别的类: Bar 仍拦收集缺口" 1 '收集缺口'

echo "PASS=$PASS FAIL=$FAIL"
exit $FAIL
