#!/usr/bin/env bash
# coverage.sh 全量红线确定性测试（仿 gates/gates-tests/test_mutation-gate.sh 先例）
# 用法: bash tools/git/lefthook/lefthook-tests/test_coverage.sh [coverage.sh 路径]
#       （缺省测同目录 coverage.sh; 传路径可对任意版本做前后语义对照）
# 计数器取下游真实报告（gtsp-wop-callback develop@e6ed163, 真实 jacoco.xml 原始数）:
#   行 6466/6525=99.10% 绿; 分支 3117/3181=97.99% <98% → 无预算必红, 预算 32/30 → 扣除后 99.58/98.92 双绿
# 覆盖: 无预算红线真拦(T1, 兼回归预置零缺陷——缺它 set -u 子 shell 中止旧版 rc=0 静默放行) /
#       台账缺失不再 fail-closed(T2/T3, 去掉 LEDGER_TOTAL 的核心语义) / 前导零十进制化(T4) /
#       环境变量注入被预置零阻断(T5, 信任边界) / 预算吃满棘轮上限(T6) /
#       无测试模块出路: 一条放行、门禁构建强制编译测试、十一条仍拦的 fail-closed 情形(T10–T22, 带空格检出路径)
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
  for d in ${DIRS[@]+"${DIRS[@]}"}; do rm -rf "$d" "$d.git" "$d.args" 2>/dev/null; done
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
printf '%s\n' "$*" >> "${COV_STUB_ARGS:-/dev/null}"   # 记下门禁调 mvn 的参数（仓库外, 不弄脏工作区）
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
  cp "$T/stubs/mvn" "$T/stubs/mvnd"   # T23 反证用: mvnd 在 PATH 上也不得被门禁选中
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
run_cov() { OUT=$(cd "$T" && env PATH="$T/stubs:$PATH" COV_STUB_ARGS="$T.args" bash "$COV" full 2>&1); RC=$?; }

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

# ── 无测试模块的出路（2026-12-15: 纯接口/DTO 模块改一行即永久红, 无可达豁免路径）──
# 场景: 子模块 sub 是 maven 模块、构建过(target/ 在)、src/test 与 target/test-classes 都空 →
#       跑不起测试 JVM, 永远产不出 jacoco 报告 → 按「无测试基建」提示放行并明示未度量;
#       有测试源码/测试产物/未构建/无 pom/工作区与 HEAD 不一致 任一情形仍按收集缺口拦截（fail-closed）。
# 新开临时仓且检出路径带空格: 门禁的路径处理在带空格目录下同样成立（Windows Git Bash 常见）
SP=$(mktemp -d "${TMPDIR:-/tmp}/cov sp.XXXXXX"); DIRS+=("$SP")
mkdir -p "$SP/cov space"
TMPDIR="$SP/cov space" mkrepo
mkdir -p "$T/sub/src/main/java/sub" "$T/sub/target/classes"
echo 'package sub; public interface Baz {}' > "$T/sub/src/main/java/sub/Baz.java"
printf '%s\n' '<project><parent><groupId>demo</groupId><artifactId>root</artifactId></parent>' \
  '<artifactId>sub</artifactId></project>' > "$T/sub/pom.xml"
git -C "$T" add -A
git -C "$T" -c commit.gpgsign=false commit -qm ahead3
# 全量红线预算(同 T2): 新仓不带预算文件, 不写会先撞 97.99%<98% 红线, 测不到 sub 的分类
printf 'BUDGET_LINE_MISSED=32\nBUDGET_BRANCH_MISSED=30\n' > "$T/.lefthook/coverage-budget.env"

# T10: 子模块构建过、无测试源码也无测试产物 → 提示放行并点名模块（旧版此处误拦 rc=1「未产出 jacoco 报告」）
expect "T10 子模块无测试: 提示放行" 0 '所在模块(./sub) 无测试'

# T19: 门禁自己的构建强制编译测试——命令行属性压过 MAVEN_OPTS / .mvn/maven.config / settings / pom 里的
# maven.test.skip, 否则「test-classes 空」会被当成本机跳过测试的无测试模块放行
if grep -q -- '-Dmaven.test.skip=false' "$T.args"; then ok "T19 门禁构建带 -Dmaven.test.skip=false"
else bad "T19 门禁构建带 -Dmaven.test.skip=false"; fi

# T11: 补上测试源码（无报告）→ 有测试却无报告 = 收集缺口, 拦截
mkdir -p "$T/sub/src/test/java/sub"
echo 'package sub; class BazTest {}' > "$T/sub/src/test/java/sub/BazTest.java"
expect "T11 有测试源码无报告: 仍拦收集缺口" 1 '未产出 jacoco 报告'
rm -rf "$T/sub/src/test"

# T12: 测试源码在自定义目录（pom 的 testSourceDirectory / build-helper）→ 编译进 target/test-classes → 拦截
mkdir -p "$T/sub/target/test-classes/sub"
echo 'x' > "$T/sub/target/test-classes/sub/BazTest.class"
expect "T12 测试产物非空(自定义测试目录): 拦截" 1 '未产出 jacoco 报告'
rm -rf "$T/sub/target/test-classes"

# T13: src/test 下只有资源文件也算测试基建 → 拦截
mkdir -p "$T/sub/src/test/resources"
echo 'k=v' > "$T/sub/src/test/resources/app.properties"
expect "T13 src/test 只剩资源: 仍算测试基建, 拦截" 1 '未产出 jacoco 报告'
rm -rf "$T/sub/src/test"

# T14: src/test 是指向真实测试目录的软链 → 软链里的测试算数, 拦截
mkdir -p "$T/shared-tests/sub"
echo 'package sub; class BazTest {}' > "$T/shared-tests/sub/BazTest.java"
if ln -s "$T/shared-tests" "$T/sub/src/test" 2>/dev/null; then
  expect "T14 src/test 软链到有测试的目录: 拦截" 1 '未产出 jacoco 报告'
else echo "  - T14 src/test 软链: 本机建不了软链, 跳过"; fi
rm -f "$T/sub/src/test"; rm -rf "$T/shared-tests"

# T15: 子模块没构建过（无 target/）→ 无法证明「无测试」, 拦截
rm -rf "$T/sub/target"
expect "T15 子模块未构建: 无法取证, 拦截" 1 '未产出 jacoco 报告'
mkdir -p "$T/sub/target/classes"

# T16: 子模块无 pom → 不是 maven 模块, 拦截
rm -f "$T/sub/pom.xml"
expect "T16 子模块无 pom: 无法取证, 拦截" 1 '未产出 jacoco 报告'
printf '%s\n' '<project><parent><groupId>demo</groupId><artifactId>root</artifactId></parent>' \
  '<artifactId>sub</artifactId></project>' > "$T/sub/pom.xml"

# T18: 测试产物目录不可读 → 不能证明为空, 拦截（find 报错不得当成「空」）
mkdir -p "$T/sub/target/test-classes/sub"
chmod 000 "$T/sub/target/test-classes"
if [ "$(id -u)" -eq 0 ]; then echo "  - T18 测试产物目录不可读: root 不受权限位约束, 跳过"
else expect "T18 测试产物目录不可读: 无法取证, 拦截" 1 '未产出 jacoco 报告'; fi
chmod 755 "$T/sub/target/test-classes"; rm -rf "$T/sub/target/test-classes"

# T20: 测试产物目录的上级不可进入 → 「存在性判假」不得当成「不存在=空」, 拦截
mkdir -p "$T/sub/target/test-classes/sub"
chmod 000 "$T/sub/target"
if [ "$(id -u)" -eq 0 ]; then echo "  - T20 测试产物上级目录不可进入: root 不受权限位约束, 跳过"
else expect "T20 测试产物上级目录不可进入: 无法取证, 拦截" 1 '未产出 jacoco 报告'; fi
chmod 755 "$T/sub/target"; rm -rf "$T/sub/target/test-classes"

# T21: 决定测试编译的构建配置(pom.xml)与 HEAD 不一致 → 产物不代表 HEAD, 拦截（模块目录本身干净）
echo '<!-- wip -->' >> "$T/pom.xml"
expect "T21 pom.xml 有未提交改动: 脏树不放行" 1 '不能按无测试放行'
git -C "$T" checkout -q -- pom.xml

# T22: 仓内别处的 pom.xml（既非根也非本模块）有未提交改动 → 同样拦; 只看根 pom 或只看模块目录都会漏掉它
mkdir -p "$T/other"
printf '%s\n' '<project><artifactId>other</artifactId></project>' > "$T/other/pom.xml"
git -C "$T" add other
git -C "$T" -c commit.gpgsign=false commit -qm other
echo '<!-- wip -->' >> "$T/other/pom.xml"
expect "T22 别处 pom.xml 有未提交改动: 脏树不放行" 1 '不能按无测试放行'
git -C "$T" checkout -q -- other/pom.xml

# T17: HEAD 有测试、工作区删了没提交 → 构建产物不代表 HEAD, 拦截（同「脏文件不可对齐」口径）
mkdir -p "$T/sub/src/test/java/sub"
echo 'package sub; class BazTest {}' > "$T/sub/src/test/java/sub/BazTest.java"
git -C "$T" add sub
git -C "$T" -c commit.gpgsign=false commit -qm tests
rm -rf "$T/sub/src/test"
expect "T17 HEAD 有测试但工作区删了: 脏树不放行" 1 '不能按无测试放行'

# T23: PATH 上同时有 mvn 与 mvnd → 门禁必须走标准 mvn(mvnd 跑长测试会中途崩, 2026-12-19 item46);
#      显式 COVERAGE_MVN=mvnd 才切 mvnd。桩记录的 "$*" 不含 argv[0], 故让 mvnd 桩多写一行标记判定
mkrepo   # 全新仓, 不背 T17 的脏树状态
printf '#!/bin/bash\necho MVND-CALLED >> "${COV_STUB_ARGS:-/dev/null}"\nexec "$(dirname "$0")/mvn" "$@"\n' > "$T/stubs/mvnd"
: > "$T.args"
OUT=$(cd "$T" && env PATH="$T/stubs:$PATH" COV_STUB_ARGS="$T.args" bash "$COV" full 2>&1); RC=$?
# 不看 rc(该新仓无预算文件, 分支红线本就拦): 只看调的是不是 mvn 而不是 mvnd
if ! grep -q 'MVND-CALLED' "$T.args" && grep -q -- '-Dmaven.test.skip=false' "$T.args"; then
  ok "T23 mvn 与 mvnd 并存: 门禁走标准 mvn"
else bad "T23 mvn 与 mvnd 并存: 门禁走标准 mvn (rc=$RC args=$(tr '\n' ' ' <"$T.args" | cut -c1-120))"; fi
: > "$T.args"
OUT=$(cd "$T" && env PATH="$T/stubs:$PATH" COV_STUB_ARGS="$T.args" COVERAGE_MVN=mvnd bash "$COV" full 2>&1); RC=$?
if grep -q 'MVND-CALLED' "$T.args"; then
  ok "T23b COVERAGE_MVN=mvnd: 显式启用 mvnd"
else bad "T23b COVERAGE_MVN=mvnd: 显式启用 mvnd (rc=$RC)"; fi
# light 档同样走 mvn(不跑构建, 只验分派): 无 mvnd 调用即通过
: > "$T.args"
OUT=$(cd "$T" && env PATH="$T/stubs:$PATH" COV_STUB_ARGS="$T.args" bash "$COV" light 2>&1); RC=$?
if ! grep -q 'MVND-CALLED' "$T.args"; then ok "T23c light 档不选 mvnd"
else bad "T23c light 档不选 mvnd"; fi

echo "PASS=$PASS FAIL=$FAIL"
exit $FAIL
