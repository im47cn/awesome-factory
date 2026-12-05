"""test_revert_rate —— tools/revert_rate.py 回滚率口径钉死。

merged=窗口内 first-parent merge commit 数（≈已合 PR 数）；reverted=
同窗口标题以 Git 默认 'Revert "' 开头的 commit 数。真 git 仓（gitenv
密闭 + 固定身份 + backdate）钉三件事：正常计数、窗口过滤（出窗不算）、
零合并全零不除零（含「有 revert 候选但 merged=0 也归零」的口径）；
--days/--branch 透传与 CLI fail-closed（非仓 / 非法 --days → exit 2）
走 monkeypatch / 密闭子进程，零外泄。
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import revert_rate  # noqa: E402

from gitenv import git_env  # noqa: E402

TOOL = Path(__file__).resolve().parents[2] / "tools" / "revert_rate.py"


def _iso(days_ago: int) -> str:
    """backdate 用的提交时间（本地时区足够：窗口断言按天粒度）。"""
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
        "%Y-%m-%dT%H:%M:%S")


def _git(repo: Path, *args: str, when: str | None = None) -> None:
    env = git_env()
    env.update({
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    })
    if when:
        env.update({"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   capture_output=True, text=True, env=env)


def _commit(repo: Path, msg: str, *, when: str | None = None) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "-m", msg, when=when)


@pytest.fixture()
def repo(tmp_path):
    """最小 git 仓：60 天前的老合并（PR #1）打底 + 今天的合并（PR #2）在 tip。

    注意 --since 沿 first-parent 遇到超窗提交即停遍历（git 按提交日期
    排序截断），所以老合并必须落在历史中间而不是 tip 之后——这也正是
    生产仓的真实形态（tip 永远是最近的合并）。
    """
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _commit(r, "old-base", when=_iso(60))
    _git(r, "checkout", "-qb", "b1")
    _commit(r, "old-feature", when=_iso(60))
    _git(r, "checkout", "-q", "main")
    _git(r, "merge", "-q", "--no-ff", "-m", "Merge pull request #1 from t/b1",
         "b1", when=_iso(60))
    _git(r, "checkout", "-qb", "dev")
    _commit(r, "feature")
    _git(r, "checkout", "-q", "main")
    _git(r, "merge", "-q", "--no-ff", "-m", "Merge pull request #2 from t/dev", "dev")
    return r


def test_merge_counted_and_window_filters(repo):
    # 老合并（60d）：30 天窗口不算、90 天算；新合并（今天）两窗口都算
    assert revert_rate.count(str(repo), days=30) == {"reverted": 0, "merged": 1}
    assert revert_rate.count(str(repo), days=90) == {"reverted": 0, "merged": 2}


def test_revert_only_default_style_counted(repo):
    # 默认文案计入；小写 / 无引号 / 中段提及都不算（口径 = startswith 'Revert "'）
    _commit(repo, 'Revert "Merge pull request #1 from t/dev"')
    _commit(repo, 'revert "小写开头不算"')
    _commit(repo, "Revert 无引号不算")
    _commit(repo, 'chore: 日志里提及 Revert " 不在开头不算')
    counts = revert_rate.count(str(repo), days=30)
    assert counts == {"reverted": 1, "merged": 1}


def test_squash_and_merge_commits_counted(repo):
    # squash 合并（GitHub 默认 "#N" 标题）与 merge commit 同计；直推不算
    _commit(repo, "feat: squash 合并的改动 (#7)")
    _commit(repo, "chore: 直推无 PR 号")
    assert revert_rate.count(str(repo), days=30) == {"reverted": 0, "merged": 2}
    assert revert_rate.count(str(repo), days=90) == {"reverted": 0, "merged": 3}


def test_zero_merges_returns_all_zero(repo):
    # 无 merge 的历史 → 全零不除零；即便窗口里有 revert 候选也按口径归零
    _git(repo, "checkout", "-qb", "solo", "main~2")  # 落在两个合并之前
    _commit(repo, 'Revert "x"')
    assert revert_rate.count(str(repo), days=30, branch="solo") == {
        "reverted": 0, "merged": 0}


def test_days_and_branch_passthrough(monkeypatch):
    # --days/--branch 原样透传（monkeypatch _resolve/_git_lines，零真 git）；
    # 两次计数共用 _resolve 出的同一 OID（Sourcery #11）
    monkeypatch.setattr(revert_rate, "_resolve", lambda repo, branch: "deadbeef")
    seen: list[tuple] = []
    monkeypatch.setattr(
        revert_rate, "_git_lines",
        lambda repo, ref, days, extra:
            seen.append((ref, days, tuple(extra))) or ["stub: 改动 (#3)"])
    # 桩标题是 squash 形态 → merged=1 且不短路，revert 扫描也会发生
    assert revert_rate.count(repo=".", days=14, branch="develop") == {
        "reverted": 0, "merged": 1}
    assert seen == [
        ("deadbeef", 14, ("--first-parent",)),  # merged 一次
        ("deadbeef", 14, ()),  # reverted 全历史扫一次
    ]


def test_cli_prints_single_json_line(repo):
    out = subprocess.run(
        [sys.executable, str(TOOL)], check=True, capture_output=True,
        text=True, cwd=str(repo), env=git_env())
    assert out.returncode == 0
    assert out.stdout.count("\n") == 1  # 一行 JSON 契约
    assert json.loads(out.stdout) == {"reverted": 0, "merged": 1}


def test_cli_non_repo_fails_closed(tmp_path):
    # 非仓目录跑 → git 失败 → exit 2（fail-closed，上层跳过该指标）
    out = subprocess.run(
        [sys.executable, str(TOOL)], capture_output=True, text=True,
        cwd=str(tmp_path), env=git_env())
    assert out.returncode == 2


def test_cli_rejects_non_positive_days():
    out = subprocess.run(
        [sys.executable, str(TOOL), "--days", "0"],
        capture_output=True, text=True)
    assert out.returncode == 2
