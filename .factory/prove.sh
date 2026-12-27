#!/usr/bin/env bash
# prove.sh —— 修前红 / 修后绿硬门禁：变更的测试文件拷回基线必红、在 HEAD 必绿。
# 自包含：可从已审副本单文件取出执行；用法与口径见 README「prove」一节。
exec python3 - "$@" <<'PY'
import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

# git hook 链会导出仓库发现变量，泄漏后 git -C 认错仓；子进程一律用剥离后的环境。
STALE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
         "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE")
ENV = {k: v for k, v in os.environ.items() if k not in STALE}
TEST_FILE = re.compile(r"src/test/|(^|/)tests?/|(^|/)__tests__/|(^|/)Test[^/]*\.(java|kt)$|[^/]+Tests?\.(java|kt)$"
                      r"|(^|/)test_[^/]+\.py$|[^/]+_test\.\w+$|[^/]+\.(test|spec)\.[cm]?[jt]sx?$")
SIDES = ("base", "head")


def die(msg):
    print(f"prove: error: {msg}", file=sys.stderr)
    sys.exit(2)


def git(repo, *args, check=True):
    r = subprocess.run(["git", "-C", str(repo), *args], env=ENV, capture_output=True, text=True)
    if check and r.returncode:
        die(r.stderr.strip() or f"git {args[0]} failed")
    return r.stdout.strip()


def resolve(repo, ref):
    """裸分支名优先远端同名 ref（防本地同名分支过期）；全大写伪 ref（HEAD 等）按原样。"""
    cands = ("refs/remotes/origin/" + ref, ref) if "/" not in ref and not ref.isupper() else (ref,)
    for cand in cands:
        if sha := git(repo, "rev-parse", "--verify", "--quiet", cand + "^{commit}", check=False):
            return sha
    die(f"cannot resolve ref {ref!r} in {repo}")


def reports(root):
    """JUnit/surefire XML → {path: mtime_ns}。"""
    found = {}
    for d, _, names in os.walk(root):
        for n in names:
            if n.endswith(".xml") and (n.startswith("TEST-") or "junit" in n.lower()):
                p = Path(d) / n
                found[p] = os.lstat(p).st_mtime_ns
    return found


def tally(path):
    """按 <testcase> 求和（surefire 给 JUnit5 @Nested 类写的 tests 属性可为 0）；没有 <testcase> 才退回 <testsuite> 属性。<skipped> 不算已执行。"""
    try:
        root = ET.parse(path).getroot()
        cases = [[c.tag.rsplit("}", 1)[-1] for c in e] for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "testcase"]
        if cases:
            ran = [c for c in cases if "skipped" not in c]
            return {"tests": len(ran), **{k + "s": sum(k in c for c in ran) for k in ("failure", "error")}}
        suites = [e for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "testsuite"] or [root]
        tot = {k: sum(int(e.get(k) or 0) for e in suites) for k in ("tests", "failures", "errors", "skipped")}
        tot["tests"] -= tot.pop("skipped")
        return tot
    except (OSError, ValueError, ET.ParseError):
        return None


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # macOS 组内只剩僵尸时 killpg 报 EPERM，视同组已消失
        pass
    proc.wait()


def copy_test(src, root, rel):
    """拷进 base worktree；路径含符号链接或 realpath 逃出 root 即拒绝（防覆盖工作树外文件）。"""
    dst, cur = root / rel, root
    for part in Path(rel).parts:
        cur /= part
        if cur.is_symlink():
            die(f"refusing to copy test file via symlink in base worktree: {rel}")
    if not dst.resolve().is_relative_to(root.resolve()):
        die(f"refusing to copy test file outside base worktree: {rel}")
    dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dst)


def run_side(wt, cmd, timeout):
    before = reports(wt)
    proc, timed_out = None, False
    # 屏蔽 SIGTERM 到 proc 赋值：否则 Popen 窗口内到达的信号会在构造器抛 SystemExit，漏杀进程组；子进程 preexec 还原掩码避免继承屏蔽。
    old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        try:
            proc = subprocess.Popen(["bash", "-o", "pipefail", "-c", cmd], cwd=wt, env=ENV, stdin=subprocess.DEVNULL,
                                    stdout=sys.stderr, start_new_session=True,
                                    preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, old_mask))
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)  # 在 try 内放行，中断落到清理分支
        code = proc.wait(timeout=timeout or None)
    except subprocess.TimeoutExpired:
        _kill(proc); code = proc.returncode; timed_out = True
    except BaseException:
        if proc is not None:
            _kill(proc)
        raise
    fresh = {p: m for p, m in reports(wt).items() if before.get(p) != m}
    tot = dict.fromkeys(("tests", "failures", "errors"), 0)
    for p in fresh:
        for k, v in (tally(p) or {}).items():
            tot[k] += v
    r = {"code": code, "xml": len(fresh), **tot}
    return {**r, "timeout": True} if timed_out else r


def judge(side, sha, label, r):
    ok = not r.get("timeout") and r["tests"] > 0 and (r["code"] != 0 if side == "base" else r["code"] == 0)
    state = "timed out" if r.get("timeout") else "no tests ran" if not r["tests"] else "passed" if r["code"] == 0 else "failed"
    good, bad = {"base": ("RED", "NO-RED"), "head": ("GREEN", "NOT-GREEN")}[side]
    return ok, f"{good if ok else bad} {side} {sha} {label}: {state} (tests={r['tests']})", state


def _on_term(signum, frame):
    raise SystemExit(128 + signum)


def main():
    ap = argparse.ArgumentParser(prog="prove.sh", description="Prove changed tests are red on the base and green on HEAD.")
    ap.add_argument("--base-branch", required=True, help="target branch (develop / origin/develop) or a commit sha")
    ap.add_argument("--test-cmd", required=True, help="test command, run from the worktree root via bash -c")
    ap.add_argument("--repo", default=".", help="repository path (default: cwd)")
    ap.add_argument("--label", help="test label in verdict lines (default: -Dtest= value or changed test file stems)")
    ap.add_argument("--head-ref", default="HEAD", help="commit under test, for replaying other branches")
    ap.add_argument("--timeout", type=int, default=1800, help="per-side timeout in seconds (0 = no limit; default: 1800)")
    a = ap.parse_args()
    if a.timeout < 0:
        die("--timeout must be >= 0")
    signal.signal(signal.SIGTERM, _on_term)
    repo = Path(a.repo)
    head = resolve(repo, a.head_ref)
    base = git(repo, "merge-base", resolve(repo, a.base_branch), head)
    files = [f for f in git(repo, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM", base, head).split("\0")
             if f and TEST_FILE.search(f)]
    if not files:
        die(f"no changed test files in {base[:12]}..{head[:12]}")
    stems = ",".join(os.path.basename(f).rsplit(".", 1)[0] for f in files[:3])
    if len(files) > 3:
        stems += f"+{len(files) - 3}"
    mvn = re.search(r"-Dtest=([\w.*$,]+)", a.test_cmd)
    label = re.sub(r"\s+", "-", a.label or (mvn[1] if mvn else stems))

    tmp = Path(tempfile.mkdtemp(prefix="factory-prove-"))
    try:
        # 检出时屏蔽 hook：post-checkout 等可能改写共享 .git/hooks 或触发安装。
        for side, sha in zip(SIDES, (base, head)):
            git(repo, "-c", "core.hooksPath=/dev/null", "worktree", "add", "--detach", str(tmp / side), sha)
        for f in files:
            copy_test(tmp / "head" / f, tmp / "base", f)
        runs, oks = {}, {}
        for side, sha in zip(SIDES, (base, head)):
            runs[side] = run_side(tmp / side, a.test_cmd, a.timeout)
            oks[side] = judge(side, sha, label, runs[side])
            print(oks[side][1], flush=True)
    finally:
        # 清理期间屏蔽 SIGTERM：迟到的信号在清理中抛 SystemExit 会留下 worktree/临时目录。
        old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
        try:
            for side in SIDES:
                git(repo, "worktree", "remove", "--force", str(tmp / side), check=False)
            git(repo, "worktree", "prune", check=False); shutil.rmtree(tmp, ignore_errors=True)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)

    print(f"# test files copied into base ({len(files)}): {', '.join(files)}  [path/name heuristic]")
    for side in SIDES:
        r = runs[side]
        flag = r["tests"] and (r["code"] == 0) != (r["failures"] + r["errors"] == 0)
        print(f"# {side}: " + " ".join(f"{k}={v}" for k, v in r.items())
              + ("  [warn: exit code disagrees with xml failures/errors]" if flag else ""))
    bad = [f"{s}: expected {'failure' if s == 'base' else 'success'}, got {oks[s][2]}" for s in SIDES if not oks[s][0]]
    print("# PROVED: base red, head green." if not bad else "# NOT PROVED: " + "; ".join(bad) + " (test output is on stderr)")
    sys.exit(1 if bad else 0)


main()
PY
