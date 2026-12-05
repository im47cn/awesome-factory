"""失败账本按轮记账 + 指标故障留痕——提取脚本里的真实函数在沙箱中跑。

锚定 PR #26 的 Sourcery 评审：
- #3 同日同 issue 多轮 holdout FAIL 需各记一行（对齐 chain-history 每轮
  `holdout round=` 的分母粒度）；
- #13 账本追加失败不得置 IMPOSSIBLE_LOGGED，留给 EXIT trap 重试；
- #14 指标工具缺失/失败/输出非法时不静默——输出 {"error":…} 并留痕。
"""

import subprocess
from pathlib import Path

FACTORY = Path(__file__).resolve().parents[1]


def _extract(path: Path, header: str) -> str:
    """取 `header {` 起到列 0 的 `}` 为止的函数原文（同 test_fix_issue_trap 的提取法）。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index(header)
    end = lines.index("}", start)
    return "\n".join(lines[start:end + 1])


APPEND = _extract(FACTORY / "fix-issue.sh", "append_impossible() {")
METRIC = _extract(FACTORY / "regression" / "daily-regression.sh", "_metric_json() {")


def _run(tmp: Path, script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                          env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                               "HOME": str(tmp)})


def _ledger_sandbox(tmp: Path, round_no: int, ledger_writable: bool = True) -> str:
    ledger = tmp / "docs" / "factory-impossible.md"
    ledger.parent.mkdir(exist_ok=True)
    ledger.write_text("# ledger\n", encoding="utf-8") if not ledger.exists() else None
    if not ledger_writable:
        ledger.chmod(0o444)
    issue = tmp / "issue"
    issue.mkdir(exist_ok=True)
    (issue / "issue.json").write_text('{"title": "坏掉的 X"}', encoding="utf-8")
    (issue / "holdout.json").write_text('{"evidence": "用例失败"}', encoding="utf-8")
    return f"""
set -uo pipefail
REPO={tmp}; DIR={issue}; ISSUE=5; ROUND={round_no}
json_field() {{ python3 "$REPO/jfield.py" "$@"; }}
{APPEND}
append_impossible "holdout FAIL" || true
echo "logged=${{IMPOSSIBLE_LOGGED:-0}}"
"""


def _write_jfield(tmp: Path) -> None:
    # 真实现体（factory_lib.jfield），避免测试里再写一份语义
    import sys
    sys.path.insert(0, str(FACTORY))
    import factory_lib
    from factory_lib import jfield
    (tmp / "jfield.py").write_text(
        "import sys\nsys.path.insert(0, %r)\nfrom factory_lib import jfield\nsys.exit(jfield(*sys.argv[1:]))\n"
        % str(FACTORY), encoding="utf-8")
    assert jfield  # 仅确保导入成功


def test_holdout_fail_logged_once_per_round(tmp_path):
    _write_jfield(tmp_path)
    ledger = tmp_path / "docs" / "factory-impossible.md"
    for _ in range(2):  # 同轮重复调用 → 去重
        out = _run(tmp_path, _ledger_sandbox(tmp_path, round_no=2))
        assert out.returncode == 0, out.stderr
        assert "logged=1" in out.stdout
    assert ledger.read_text(encoding="utf-8").count("| holdout FAIL |") == 1
    out = _run(tmp_path, _ledger_sandbox(tmp_path, round_no=3))
    assert "logged=1" in out.stdout
    rows = [l for l in ledger.read_text(encoding="utf-8").splitlines() if "holdout FAIL" in l]
    assert len(rows) == 2  # 每轮各一行（Sourcery #3）
    assert "round=2" in rows[0] and "round=3" in rows[1]


def test_append_failure_leaves_flag_unset_for_trap_retry(tmp_path):
    # 账本只读 → 追加失败；IMPOSSIBLE_LOGGED 必须留 0，trap 的 chain-abort 才能再试（#13）
    _write_jfield(tmp_path)
    out = _run(tmp_path, _ledger_sandbox(tmp_path, round_no=1, ledger_writable=False))
    assert out.returncode == 0
    assert "logged=0" in out.stdout, out.stdout
    assert "写入失败" in out.stderr


def _metric_sandbox(tmp_path: Path, script_body: str) -> str:
    return f"""
set -uo pipefail
LOG_DIR={tmp_path}
ts() {{ echo t; }}
{METRIC}
cat > {tmp_path}/tool.py <<'TOOL'
{script_body}
TOOL
echo "OUT=$(_metric_json 'reverted merged' {tmp_path}/tool.py)"
"""


def test_metric_ok_passthrough(tmp_path):
    out = _run(tmp_path, _metric_sandbox(tmp_path, 'print(\'{"reverted": 1, "merged": 4}\')'))
    assert 'OUT={"reverted": 1, "merged": 4}' in out.stdout, out.stderr
    assert not (tmp_path / "metrics.log").exists()


def test_metric_failures_are_visible_not_silent(tmp_path):
    cases = {
        "tool-failed": 'import sys; sys.exit(2)',
        "bad-output": 'print("not json")',
    }
    for why, body in cases.items():
        out = _run(tmp_path, _metric_sandbox(tmp_path, body))
        assert f'OUT={{"error":"{why}"}}' in out.stdout, (why, out.stdout, out.stderr)
        assert why in out.stderr  # 故障不静默（Sourcery #14）
        assert why in (tmp_path / "metrics.log").read_text(encoding="utf-8")


def test_metric_missing_tool(tmp_path):
    script = f"""
set -uo pipefail
LOG_DIR={tmp_path}
ts() {{ echo t; }}
{METRIC}
echo "OUT=$(_metric_json 'reverted merged' {tmp_path}/nope.py)"
"""
    out = _run(tmp_path, script)
    assert 'OUT={"error":"tool-missing"}' in out.stdout, out.stderr
