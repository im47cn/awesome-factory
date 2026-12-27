#!/usr/bin/env python3
"""triage_mr_risk.py — 按 git diff 给合入队列的分支打 High / Medium / Low 风险标签（advisory，不阻断）。

用法: triage_mr_risk.py <repo> <branch> [base] [--json]      base 默认 develop；裸名先解析 origin/<名>
      再回退原名（防本地同名分支过期），HEAD 与 sha、refs/...、origin/... 原样解析。
口径: 行数取 git diff --numstat <merge-base>..<branch>；退出码 0 = 已出标签，2 = 用法错误或 git 失败。
标签（优先级 High > Low > Medium）:
  High   改动行数(+ 与 - 之和) > 400；删除测试行或测试文件；触碰敏感路径（忽略大小写）——鉴权: auth(放行
         author/authors)/token/login/permission/鉴权/令牌/登录/权限；XSS: xss/escape；支付: payment/settle/
         词边界 pay(含驼峰 PayXxx)/支付/结算；SQL: *.sql/migration；门禁: .factory/ .lefthook/ .github/
         .circleci/ .ci/ CODEOWNERS .gitlab-ci.yml Jenkinsfile azure-pipelines.yml
  Low    未命中 High，且改动文件非空、全部是文档(.md/.adoc/根 docs/)或测试文件（test/ tests/ __tests__/
         目录，或 test_* / *_test / *Test(s) / *.test.* / *.spec.* 文件名）
  Medium 其余；空 diff 也落 Medium，不把已合入分支标成 Low
shortcut: pay 不认左侧驼峰（WechatPayService），漏报多了再扩边界
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

HIGH_LINES = 400
_TEST_RE = re.compile(
    r"(^|/)(tests?|__tests__)(/|$)|(^|/)(test_\w*|\w+[._](test|spec)|\w+Tests?)\.\w+$")
_DOC_RE = re.compile(r"\.(md|adoc)$|^docs/", re.I)
_SENSITIVE = (
    ("鉴权/令牌/登录/权限", re.compile(r"auth(?!ors?\b)|token|login|permission|鉴权|令牌|登录|权限", re.I)),
    ("XSS/HTML转义", re.compile(r"xss|escape", re.I)),
    ("支付/结算", re.compile(r"(?i:payment|settle|支付|结算)|(^|[/_.\-])(?i:pay)(?=[A-Z]|[/_.\-]|$)")),
    ("SQL迁移", re.compile(r"\.sql$|migration", re.I)),
    ("门禁/CI", re.compile(
        r"(^|/)(\.factory|\.lefthook|\.github|\.circleci|\.ci)/"
        r"|(^|/)(CODEOWNERS|\.gitlab-ci\.ya?ml|Jenkinsfile|azure-pipelines\.ya?ml)$", re.I)),
)
# 同 .factory/tests/gitenv._STALE（工具不 import 测试代码）：钩子链泄漏的仓库定位变量会改写 git -C 的目标
_STALE_GIT_VARS = ("GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES "
                   "GIT_COMMON_DIR GIT_GRAFT_FILE GIT_INDEX_VERSION GIT_NAMESPACE GIT_CEILING_DIRECTORIES").split()


def _git(repo: str, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _STALE_GIT_VARS}
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, env=env)
    if r.returncode:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} 退出码 {r.returncode}")
    return r.stdout.decode("utf-8", "surrogateescape")


def _resolve(repo: str, ref: str) -> str:
    """名字 → commit sha。"""
    cands = (ref,) if ref.startswith(("origin/", "refs/", "HEAD")) else (f"origin/{ref}", ref)
    for cand in cands:
        try:
            return _git(repo, "rev-parse", "--verify", f"{cand}^{{commit}}").strip()
        except RuntimeError as e:
            err = e
    raise RuntimeError(f"无法解析 {ref}: {err}")


def _numstat(out: str) -> list[tuple[int, int, str]]:
    """`git diff --numstat -z`：`+\\t-\\t路径\\0`；重命名是 `+\\t-\\t\\0旧\\0新\\0`，二进制的 - 记 0。"""
    rows, toks, i = [], out.split("\0"), 0
    while toks[i]:
        added, deleted, path = toks[i].split("\t", 2)
        if not path:
            i += 2
            path = toks[i]
        rows.append((int(added) if added.isdigit() else 0, int(deleted) if deleted.isdigit() else 0, path))
        i += 1
    return rows


def classify(rows: list[tuple[int, int, str]], deleted: list[str]) -> tuple[str, list[str]]:
    """行数记录 + 被删路径 → (标签, 理由)。"""
    added, removed = sum(r[0] for r in rows), sum(r[1] for r in rows)
    paths = [r[2] for r in rows]
    high = [f"改动行数超 {HIGH_LINES}：+{added} / -{removed} = {added + removed}"] if added + removed > HIGH_LINES else []
    tests = [(d, p) for _, d, p in rows if _TEST_RE.search(p)]
    lost = [p for p in deleted if _TEST_RE.search(p)]
    if any(d for d, p in tests):
        high.append(f"删除测试行(-{sum(d for d, p in tests)}): " + ", ".join(f"{p}(-{d})" for d, p in tests if d))
    if lost:
        high.append("删除测试文件: " + ", ".join(lost))
    for cat, pattern in _SENSITIVE:
        hits = [f"{p}({m[0]})" for p in paths if (m := pattern.search(p))]
        if hits:
            high.append(f"敏感路径[{cat}]: " + ", ".join(hits))
    if high:
        return "High", high
    rest = [p for p in paths if not (_TEST_RE.search(p) or _DOC_RE.search(p))]
    if paths and not rest:
        return "Low", [f"仅文档/测试文件({len(paths)} 个): " + ", ".join(paths)]
    return "Medium", [f"未命中 High 的代码/配置改动({len(rest)} 个): " + ", ".join(rest) if paths
                      else "空 diff（分支相对 base 无净变更，可能已合入）"]


def triage(repo: str, branch: str, base: str = "develop") -> dict:
    """取数并分类；返回值与 --json 输出同构。"""
    tip, base_tip = _resolve(repo, branch), _resolve(repo, base)
    merge_base = _git(repo, "merge-base", base_tip, tip).strip()
    opts = ("-z", f"{merge_base}..{tip}")
    rows = _numstat(_git(repo, "diff", "--numstat", *opts))
    # --diff-filter=D 后每条都是 `D\0路径\0`（重命名由 git 识别，不算删除），奇数位即被删路径
    gone = _git(repo, "diff", "--name-status", "--diff-filter=D", *opts).split("\0")[1::2]
    label, reasons = classify(rows, gone)
    return {"repo": os.path.basename(os.path.abspath(repo)), "branch": branch, "base": base,
            "merge_base": merge_base, "label": label, "files": len(rows),
            "added": sum(r[0] for r in rows), "deleted": sum(r[1] for r in rows), "reasons": reasons}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="按 git diff 给合入队列的分支打 High / Medium / Low 风险标签")
    ap.add_argument("repo", help="本地 git 仓路径")
    ap.add_argument("branch", help="被评分的分支名 / refs 名 / commit sha")
    ap.add_argument("base", nargs="?", default="develop", help="基线分支（默认 develop）")
    ap.add_argument("--json", action="store_true", help="输出单行 JSON")
    args = ap.parse_args(argv[1:])
    try:
        r = triage(args.repo, args.branch, args.base)
    except (RuntimeError, OSError) as e:  # OSError: git 二进制不可用
        print(f"triage_mr_risk: {e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print(f"{r['repo']} {r['branch']} base={r['base']} merge_base={r['merge_base'][:7]}\nLabel: {r['label']}")
        print(f"Files: {r['files']} (+{r['added']} / -{r['deleted']}, total {r['added'] + r['deleted']} lines)"
              "\nReasons:")
        print("\n".join(f"  - {reason}" for reason in r["reasons"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
