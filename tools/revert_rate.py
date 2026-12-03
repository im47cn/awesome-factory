#!/usr/bin/env python3
"""revert_rate.py — 近 N 天主干合并 PR 的回滚率分子/分母（reverted / merged）。

「生产速度」之外的验证质量信号：slop 随产量放大，回滚率是它漏到下游的
痕迹。本工具只出分子分母，比率由调用方（metrics 台账/报表）计算。

口径（--days N --branch B，均相对当前目录的仓）：
  merged   = git log --first-parent --merges --since=N.days.ago <B> 的行数
             （first-parent 链上的 merge commit ≈ 已合入 PR 数）
  reverted = git log --since=N.days.ago <B> 标题以 Git 默认 revert 文案
             'Revert "' 开头的 commit 数（不限定 first-parent：revert
             可能藏在后续被合并的 PR 分支里）
零合并窗口返回 {"reverted": 0, "merged": 0}——不产出一行本身就没有
可回滚对象，比率留给调用方按 merged==0 判空，本工具不做除法。

退出码：0 = 正常（含零合并）；2 = 门自身错误（git 失败/参数非法），
fail-closed，上层据此跳过该指标。
shortcut: 只识别 Git 默认 Revert 文案，自定义文案/压缩合并的历史识别不到，需要更准时改用 PR API
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

REVERT_PREFIX = 'Revert "'
# 仓库发现类变量（同 .factory/tests/gitenv 的 PR #71 教训）：从钩子等父
# 进程泄漏时会改写 git -C 的定位——子进程前剥除
_STALE_GIT_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


def _git_lines(repo: str, days: int, branch: str, extra: list[str]) -> list[str]:
    """跑一条 git log 取标题行；git 失败时抛 CalledProcessError（fail-closed）。"""
    env = {k: v for k, v in os.environ.items() if k not in _STALE_GIT_VARS}
    out = subprocess.run(
        ["git", "-C", repo, "log", *extra,
         f"--since={days}.days.ago", "--format=%s", branch],
        check=True, capture_output=True, text=True, env=env,
    )
    return out.stdout.splitlines()


def count(repo: str = ".", days: int = 30, branch: str = "main") -> dict:
    """统计近 days 天 branch 上 merged / reverted 的数量（见模块口径）。"""
    # shortcut: git --since 沿链遇到比窗口更老的提交即停遍历，first-parent
    # 日期乱序（时钟偏移/backdate）时分子分母都会少算，需要更准时改用 PR API
    merged = len(_git_lines(repo, days, branch, ["--first-parent", "--merges"]))
    if merged == 0:
        return {"reverted": 0, "merged": 0}
    reverted = sum(
        1 for subject in _git_lines(repo, days, branch, [])
        if subject.startswith(REVERT_PREFIX)
    )
    return {"reverted": reverted, "merged": merged}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="统计近 N 天主干合并 PR 的回滚率分子分母（一行 JSON）")
    ap.add_argument("--days", type=int, default=30, help="回看窗口天数（默认 30）")
    ap.add_argument("--branch", default="main", help="主干分支（默认 main）")
    # argv 含 argv[0]（脚本路径），须切片后交 argparse；ap.error 自身 exit 2
    args = ap.parse_args(argv[1:])
    if args.days < 1:
        ap.error("--days 须 ≥ 1")
    try:
        counts = count(days=args.days, branch=args.branch)
    except subprocess.CalledProcessError as e:
        print(f"revert_rate: git 失败：{e.stderr.strip()}", file=sys.stderr)
        return 2
    except OSError as e:  # git 二进制不可用：同样 fail-closed
        print(f"revert_rate: 无法执行 git：{e}", file=sys.stderr)
        return 2
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
