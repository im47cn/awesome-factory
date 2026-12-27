"""prove.sh 契约：修前红 / 修后绿判定的正反路径、临时 worktree 清理、单文件取出执行。

夹具仓用假 runner 真跑 test_*.py 并写 surefire XML（秒级，不依赖真 Maven）：A（calc 有 bug）
→ B（修复 + test_calc.py）；broken = B + 恒失败断言；more = B + 新增通过断言。
A 自带两份旧 XML（一份被 runner 原地覆盖、一份不动）钉住「只统计本次运行新增/更新的报告」。
"""
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from gitenv import git_env

PROVE = Path(__file__).resolve().parents[1] / "prove.sh"
BUG, FIX = "def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n"
TESTS = ("import calc\n\n\ndef test_add_ints():\n    assert calc.add(5, 3) == 8\n\n\n"
         "def test_add_neg():\n    assert calc.add(-1, 1) == 0\n")
REPORTS = "target/surefire-reports/"
# argv[1] 是 test 名子串过滤：传不存在的名字 = 拷了测试文件但一条没执行。
RUNNER = """import glob, importlib, os, sys
sys.path[:0] = [os.getcwd()]
ran = failed = 0
for path in glob.glob("test_*.py"):
    mod = importlib.import_module(path[:-3])
    for name in dir(mod):
        if name.startswith("test_") and (len(sys.argv) < 2 or sys.argv[1] in name):
            ran += 1
            try:
                getattr(mod, name)()
            except AssertionError:
                failed += 1
os.makedirs("target/surefire-reports", exist_ok=True)
with open("target/surefire-reports/TEST-calc.xml", "w") as fh:
    # 头计数写死 0：复刻 surefire 对 JUnit5 @Nested 类的 XML（用例只在 <testcase> 里）。
    fh.write('<testsuite tests="0" failures="0" errors="0">' + '<testcase><failure/></testcase>' * failed
             + '<testcase/>' * (ran - failed) + '</testsuite>')
sys.exit(1 if failed else 0)
"""
NO_TESTS = ["NO-RED base {a} test_calc: no tests ran (tests=0)",
            "NOT-GREEN head {b} test_calc: no tests ran (tests=0)"]


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.email=test@example.com", "-c", "user.name=test",
                        "-c", "commit.gpgsign=false", *args], env=git_env(), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _commit(repo, files):
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fixture")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    shas = {}
    shas["a"] = _commit(r, {"calc.py": BUG, REPORTS + "TEST-calc.xml": '<testsuite tests="99"/>',
                            REPORTS + "TEST-stale.xml": '<testsuite tests="50"/>'})
    shas["b"] = _commit(r, {"calc.py": FIX, "test_calc.py": TESTS})
    _git(r, "update-ref", "refs/remotes/origin/develop", shas["a"])
    for branch, key, extra in (("broken", "c", "\n\ndef test_bogus():\n    assert calc.add(1, 1) == 3\n"),
                               ("more", "d", "\n\ndef test_add_zero():\n    assert calc.add(0, 0) == 0\n")):
        shas[key] = _commit(r, {"test_calc.py": TESTS + extra})
        _git(r, "branch", branch)
        _git(r, "reset", "-q", "--hard", shas["b"])
    return r, shas


@pytest.fixture()
def runner(tmp_path):
    p = tmp_path / "runner.py"
    p.write_text(RUNNER)
    return str(p)


def _prove(tmp_path, cwd, *argv):
    env = git_env()
    env["TMPDIR"] = str(tmp_path / "tmp")  # mktemp 落私有目录：清空断言不受套件外进程干扰
    (tmp_path / "tmp").mkdir(exist_ok=True)
    p = subprocess.run(["bash", *argv], cwd=cwd, env=env, capture_output=True, text=True, timeout=180)
    assert not list((tmp_path / "tmp").iterdir()), p.stderr  # 临时目录（含两个 worktree）已清
    return p


@pytest.mark.parametrize("case", [
    ([], ["RED base {a} test_calc: failed (tests=2)", "GREEN head {b} test_calc: passed (tests=2)"], 0,
     "# base: code=1 xml=1 tests=2 failures=2 errors=0"),
    (["--test-cmd", "python3 {runner} add -Dtest=calc"],
     ["RED base {a} calc: failed (tests=2)", "GREEN head {b} calc: passed (tests=2)"], 0, "# PROVED"),
    (["--label", "add v2"], ["RED base {a} add-v2: failed (tests=2)", "GREEN head {b} add-v2: passed (tests=2)"], 0),
    (["--base-branch", "{b}", "--head-ref", "more"],  # sha 当基线：基线已修复 → 不红
     ["NO-RED base {b} test_calc: passed (tests=3)", "GREEN head {d} test_calc: passed (tests=3)"], 1,
     "# NOT PROVED: base: expected failure, got passed"),
    (["--head-ref", "broken"],  # HEAD 带恒失败断言 → 不绿
     ["RED base {a} test_calc: failed (tests=3)", "NOT-GREEN head {c} test_calc: failed (tests=3)"], 1,
     "head: expected success, got failed"),
    (["--test-cmd", "python3 {runner} NoSuch"], NO_TESTS, 1,  # exit 0 但 tests=0
     "# head: code=0 xml=1 tests=0 failures=0 errors=0"),
    (["--test-cmd", "true"], NO_TESTS, 1, "# base: code=0 xml=0 tests=0 failures=0 errors=0"),  # 不产 XML
    (["--test-cmd", "printf '%s' '<testsuites tests=\"2\"><testsuite tests=\"2\" failures=\"1\"/></testsuites>' > junit.xml"],  # 无 <testcase>：属性兜底、根不重复计；exit 0 但 XML 有失败仅告警
     ["NO-RED base {a} test_calc: passed (tests=2)", "GREEN head {b} test_calc: passed (tests=2)"], 1,
     "# base: code=0 xml=1 tests=2 failures=1 errors=0  [warn: exit code disagrees with xml failures/errors]"),
    (["--base-branch", "no-such-ref"], [], 2),
    (["--base-branch", "{b}"], [], 2),  # diff 无测试文件
], ids=["red-green", "label-from-Dtest", "label-flag", "base-not-red", "head-not-green", "zero-tests-xml",
        "zero-tests-no-xml", "exit-xml-mismatch", "bad-ref", "no-test-files"])
def test_verdicts(repo, runner, tmp_path, case):
    r, shas = repo
    extra, lines, code, *summary = case
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--test-cmd", f"python3 {runner}",
               *[a.format(runner=runner, **shas) for a in extra])
    assert p.stdout.splitlines()[:2] == [line.format(**shas) for line in lines]
    assert p.returncode == code
    assert all(s in p.stdout for s in summary)
    assert _git(r, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert _git(r, "rev-parse", "HEAD") == shas["b"] and not _git(r, "status", "--porcelain")


def test_single_file_copy_from_other_cwd(repo, runner, tmp_path):
    r, shas = repo
    solo = tmp_path / "solo"  # 只放拷走的单文件：同目录没有任何可依赖的东西
    solo.mkdir()
    shutil.copy2(PROVE, solo / "copied-prove.sh")
    p = _prove(tmp_path, tmp_path, str(solo / "copied-prove.sh"), "--repo", str(r), "--base-branch", "origin/develop",
               "--test-cmd", f"python3 {runner}")
    assert p.returncode == 0, p.stderr
    assert p.stdout.splitlines()[:2] == [
        f"RED base {shas['a']} test_calc: failed (tests=2)", f"GREEN head {shas['b']} test_calc: passed (tests=2)"]
    assert "# test files copied into base (1): test_calc.py" in p.stdout


RUNNER_SKIP = RUNNER.replace("'<testcase/>' * (ran - failed)",
                             "'<testcase/>' * (ran - failed) + '<testcase><skipped/></testcase>'")
SKIP_ONLY = """import os, sys
sys.path.insert(0, os.getcwd())
import calc
open("TEST-skip.xml", "w").write('<testsuite><testcase><skipped/></testcase></testsuite>')
sys.exit(0 if calc.add(1, 1) == 2 else 1)
"""


def test_test_file_heuristic_java_and_dunder_tests(repo, tmp_path):
    r, shas = repo
    _git(r, "checkout", "-q", "-b", "nested", shas["a"])
    _commit(r, {"src/main/java/FooTest.java": "class FooTest {}\n",
                "web/__tests__/bar.js": "test('x', () => {});\n"})
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--test-cmd", "true")
    assert p.returncode == 1, p.stderr  # 认出测试文件（非 exit 2），只是无报告
    assert "FooTest.java" in p.stdout and "__tests__/bar.js" in p.stdout


def test_skipped_testcases_not_counted(repo, tmp_path):
    r, shas = repo
    skip_runner = tmp_path / "runner_skip.py"
    skip_runner.write_text(RUNNER_SKIP)
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--test-cmd", f"python3 {skip_runner} add")
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.splitlines()[:2] == [
        f"RED base {shas['a']} test_calc: failed (tests=2)", f"GREEN head {shas['b']} test_calc: passed (tests=2)"]


def test_skipped_testsuite_attr_fallback(repo, tmp_path):
    r, shas = repo
    cmd = "printf '%s' '<testsuite tests=\"3\" skipped=\"1\" failures=\"1\"/>' > junit.xml"
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--test-cmd", cmd)
    assert "# head: code=0 xml=1 tests=2 failures=1 errors=0" in p.stdout


def test_only_skipped_is_no_tests_ran(repo, tmp_path):
    r, shas = repo
    script = tmp_path / "skip_only.py"
    script.write_text(SKIP_ONLY)
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--test-cmd", f"python3 {script}")
    assert p.returncode == 1
    assert p.stdout.splitlines()[1] == f"NOT-GREEN head {shas['b']} test_calc: no tests ran (tests=0)"


def test_pipefail_propagates_pipeline_failure(repo, runner, tmp_path):
    r, shas = repo
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--test-cmd", f"python3 {runner} add | tee /dev/null")
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.splitlines()[:2] == [
        f"RED base {shas['a']} test_calc: failed (tests=2)", f"GREEN head {shas['b']} test_calc: passed (tests=2)"]


HANG = """import os, subprocess, sys, time
sys.path.insert(0, os.getcwd())
import calc
if calc.add(1, 1) != 0:  # 仅基线（bug 版 calc）挂起；head 正常跑 runner
    sys.exit(0)
open(sys.argv[1], "w").write(str(os.getpid()))
child = subprocess.Popen(["sleep", "60"])
open(sys.argv[1] + ".child", "w").write(str(child.pid))
time.sleep(60)
"""


def _dead(pid):
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_side_timeout_kills_children_and_continues(repo, runner, tmp_path):
    r, shas = repo
    hang_py = tmp_path / "hang.py"
    hang_py.write_text(HANG)
    pidfile = tmp_path / "hang.pid"
    hang = f"python3 {hang_py} {pidfile} && python3 {runner} add"
    p = _prove(tmp_path, r, str(PROVE), "--base-branch", "develop", "--timeout", "1", "--test-cmd", hang)
    assert p.returncode == 1
    assert p.stdout.splitlines()[:2] == [
        f"NO-RED base {shas['a']} test_calc: timed out (tests=0)", f"GREEN head {shas['b']} test_calc: passed (tests=2)"]
    assert "# base: code=-9 xml=0 tests=0 failures=0 errors=0 timeout=True" in p.stdout
    assert _dead(int(pidfile.read_text())) and _dead(int(Path(str(pidfile) + ".child").read_text()))


def test_sigterm_cleans_worktrees_and_children(repo, tmp_path):
    r, shas = repo
    hang_py = tmp_path / "hang.py"
    hang_py.write_text(HANG)
    pidfile = tmp_path / "term.pid"
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    env = git_env()
    env["TMPDIR"] = str(tmp)
    proc = subprocess.Popen(["bash", str(PROVE), "--base-branch", "develop", "--test-cmd", f"python3 {hang_py} {pidfile}"],
                            cwd=r, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for _ in range(100):
        if Path(str(pidfile) + ".child").exists():
            break
        time.sleep(0.1)
    assert Path(str(pidfile) + ".child").exists()
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=30)
    assert proc.returncode == 128 + signal.SIGTERM
    assert _git(r, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert not list(tmp.iterdir())
    assert _dead(int(pidfile.read_text())) and _dead(int(Path(str(pidfile) + ".child").read_text()))
