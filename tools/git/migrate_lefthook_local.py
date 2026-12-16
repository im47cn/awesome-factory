#!/usr/bin/env python3
"""install.sh 覆盖 lefthook.yml 前，把目标仓「模板外」hook 命令迁入 .lefthook/lefthook-local.yml。

机制（2026-12-06 再注入修复）：上游模板 lefthook.yml 顶部 extends 本文件，lefthook 深合并两文件；
--update 覆盖 lefthook.yml 不再丢仓自有命令（eslint/sca-gate/custom tests 等，
2026-10-13 admin 仓 pre-commit 失去 eslint --fix 即本类事故）。

极性（lefthook 2.2.2 真机 dump/commit 实测，勿凭文档改）：
- job 同名冲突 → extends（local）胜 → 模板已含的同名 job 禁止迁移，只告警
  （迁了会永久遮蔽上游对该 job 的更新）
- hook 级标量冲突 → 主文件胜 → 仅迁移模板缺失的键（如 parallel: true），
  同名键不迁移（迁了也是死键）
- gates-install 注入的 mutation-gate / comment-gate / comment-sync 不迁移
  （它们由 install.sh §4b 重注入，保持与 GATES_WAS_INSTALLED 探测同一三件套）
- 已下线的上游模板 job（RETIRED_JOBS，按 hook + job 名）不迁移：旧 lefthook.yml 里是上游
  模板旧版分发的副本，不是仓自有命令——迁入 local 会让已下线门禁经深合并继续生效；
  其他 hook 下的同名 job 是仓自有命令，照常迁移

退出码：0 成功或无事可做；1 结构守卫失败（调用方必须中止覆盖，原文件未动）。
守卫：tab 缩进、多行块标量（|/>）、无法归类的行——本仓无 YAML 库，解析按缩进逐行归类，
宁可不迁移也不产出坏文件。

用法：
  migrate_lefthook_local.py --template <上游模板> --old <目标仓现有yml> --local <local文件>
  migrate_lefthook_local.py --audit --template <上游模板> --local <local文件>   # --check 用，零写入
"""
import argparse
import os
import re
import sys

GATES_JOBS = ("mutation-gate", "comment-gate", "comment-sync")
RETIRED_JOBS = (("pre-push", "sourcery-gate"),)
HOOK_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*):\s*$")
SCALAR_RE = re.compile(r"^  ([A-Za-z][A-Za-z0-9_-]*):")
JOB_RE = re.compile(r"^    ([A-Za-z][A-Za-z0-9_-]*):")
BLOCK_SCALAR_RE = re.compile(r"^\s+[A-Za-z0-9_-]+:\s*[|>](?:\s|$)")


def fail(msg):
    sys.stderr.write("migrate_lefthook_local: ✘ %s\n" % msg)
    sys.exit(1)


class Hook:
    __slots__ = ("name", "pre", "jobs")

    def __init__(self, name):
        self.name = name
        # pre: [(key|None, [行])] —— key=None 是挂在 hook 头上的注释/空行组；commands: 不入此列
        self.pre = []
        # jobs: [(name, [行])]，行含 4 空格缩进的头行、挂其上的注释与 6 空格体行，逐字保真
        self.jobs = []


def parse(text, label):
    hooks = []
    cur = None
    cur_job = None  # (name, lines) 引用，body 行直接 append
    pend = []       # 结构层注释/空行，归给下一个标量组或 job
    skip_block = False  # extends: 块（安装器自有件，不参与迁移）

    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if skip_block:
            if not line.strip() or (line.startswith("  ") and not line.startswith("   ")):
                continue  # 块内列表行/空行/注释
            skip_block = False
        if line.startswith("\t") or re.match(r"^ +\t", line):
            fail("%s:%d tab 缩进不支持" % (label, lineno))
        if BLOCK_SCALAR_RE.match(line):
            fail("%s:%d 多行块标量(|/>)不支持: %r" % (label, lineno, line))
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if not stripped:
            continue  # 空行无语义（块标量已被守卫拒绝），不入存储面保持重解析对称
        if stripped.startswith("#"):
            if cur_job is not None and indent >= 6:
                cur_job[1].append(line)  # job 体内注释
            else:
                pend.append(line)
            continue
        m = HOOK_RE.match(line)
        if m and indent == 0:
            if m.group(1) == "extends":
                skip_block = True
                pend = []
                continue
            cur = Hook(m.group(1))
            hooks.append(cur)
            cur.pre.append((None, pend))
            pend = []
            cur_job = None
            continue
        m = SCALAR_RE.match(line)
        if m and indent == 2 and cur is not None:
            cur.pre.append((m.group(1), pend + [line]))
            pend = []
            cur_job = None
            continue
        m = JOB_RE.match(line)
        if m and indent == 4 and cur is not None:
            cur_job = (m.group(1), pend + [line])
            pend = []
            cur.jobs.append(cur_job)
            continue
        if cur_job is not None and indent >= 6:
            cur_job[1].append(line)
            continue
        fail("%s:%d 无法归类的行: %r" % (label, lineno, line))
    if pend and cur_job is not None:
        cur_job[1].extend(pend)  # 文件尾悬挂注释归最后一个 job
    return hooks


def scalars_of(hook):
    """可迁移的 hook 级标量组（注释组与 commands: 结构件除外）。"""
    return [(k, lines) for k, lines in hook.pre
            if k is not None and k != "commands"]


def bodynorm(lines):
    """同名 job 体对比口径：去尾随空白、去空行与纯注释行（挂靠注释不构成体差异）。"""
    keep = [ln.rstrip() for ln in lines]
    return [ln for ln in keep
            if ln and not ln.strip().startswith("#")]


def tpl_index(tpl_hooks):
    jobs = {}   # (hook, job) -> [行]
    keys = {}   # hook -> {标量键}
    names = set()
    for h in tpl_hooks:
        names.add(h.name)
        keys[h.name] = set(k for k, _ in scalars_of(h))
        for jn, lines in h.jobs:
            jobs[(h.name, jn)] = lines
    return names, jobs, keys


def read_text(path, what):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        fail("%s 读取失败: %s" % (what, e))


def leading_comments(text):
    """文件头的注释块（重新渲染时保真保留）。"""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#") or not s:
            out.append(line.rstrip("\r"))
        else:
            break
    return out


def cmd_audit(tpl_hooks, local_path):
    names, jobs, keys = tpl_index(tpl_hooks)
    local = parse(read_text(local_path, "local 文件"), os.path.basename(local_path))
    n = 0
    for h in local:
        for k, _ in scalars_of(h):
            if h.name in keys and k in keys[h.name]:
                print("提示  %s.%s 与上游模板同名同位（主文件胜，local 值不生效）" % (h.name, k))
                n += 1
        for jn, _ in h.jobs:
            if (h.name, jn) in jobs:
                print("冲突  %s.%s 与上游模板同名（local 胜，遮蔽上游更新——确认是否仍需自有实现）" % (h.name, jn))
                n += 1
    if n:
        print("提示  .lefthook/lefthook-local.yml 与上游模板同名 %d 处（信息项，不影响巡检结论）" % n)
    sys.exit(0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", required=True)
    ap.add_argument("--old")
    ap.add_argument("--local", required=True)
    ap.add_argument("--audit", action="store_true")
    args = ap.parse_args()

    tpl_hooks = parse(read_text(args.template, "上游模板"), "template")

    if args.audit:
        if not os.path.exists(args.local):
            sys.exit(0)
        cmd_audit(tpl_hooks, args.local)

    if not args.old or not os.path.exists(args.old):
        sys.exit(0)  # 无现有文件即纯首装，无需迁移
    old_hooks = parse(read_text(args.old, "目标仓 lefthook.yml"), "old")
    tpl_names, tpl_jobs, tpl_keys = tpl_index(tpl_hooks)

    # —— 计划迁移面（job + hook 级标量），逐项产出报告 ——
    plan_jobs = {}   # (hook, job) -> [行]
    plan_scalars = {}  # hook -> [(key, [行])]
    existing = {}
    local_exists = os.path.exists(args.local)
    if local_exists:
        local_text = read_text(args.local, "local 文件")
        for h in parse(local_text, "local"):
            for jn, lines in h.jobs:
                existing[(h.name, jn)] = lines

    existing_hooks = {}
    if local_exists:
        for h in parse(read_text(args.local, "local 文件"), "local"):
            existing_hooks[h.name] = h

    report = []
    for h in old_hooks:
        tpl_keys_h = tpl_keys.get(h.name, set())
        ex = existing_hooks.get(h.name)
        for jn, lines in h.jobs:
            if jn in GATES_JOBS:
                report.append("  ↳ %s.%s 为 gates 注入件，留待 install.sh 重注入" % (h.name, jn))
                continue
            key = (h.name, jn)
            if key in RETIRED_JOBS:
                report.append("  ↳ %s.%s 为已下线上游模板 job，不迁移（覆盖后移除）" % (h.name, jn))
                continue
            if key in tpl_jobs:
                if bodynorm(lines) != bodynorm(tpl_jobs[key]) and key not in existing:
                    report.append("  ⚠ %s.%s 与上游同名不同体，不迁移（覆盖后以上游版本生效；"
                                  "如需保留自有实现请手工并入 %s）" % (h.name, jn, args.local))
                continue
            if key in existing:
                if bodynorm(existing[key]) != bodynorm(lines):
                    report.append("  ⚠ %s.%s 已在 local 文件且内容不同，保留现值" % (h.name, jn))
                continue
            plan_jobs[key] = lines
            report.append("  ↳ 迁移 %s.%s → %s" % (h.name, jn, args.local))
        for k, lines in scalars_of(h):
            if k in tpl_keys_h:
                continue  # 同名键主文件胜，迁过去也是死键
            if ex is not None and any(k == kk for kk, _ in scalars_of(ex)):
                continue  # local 已有同名标量，保留现值
            bucket = plan_scalars.setdefault(h.name, [])
            if all(k != kk for kk, _ in bucket):
                bucket.append((k, lines))
                report.append("  ↳ 迁移 %s.%s（hook 级标量）" % (h.name, k))

    if not plan_jobs and not plan_scalars:
        for line in report:
            print(line)
        sys.exit(0)

    # —— 合并渲染：existing 内容保真在前，迁移件并入（同 hook 归并，不重复键）——
    merged = []  # [(hook, {scalars:[(k,[行])], jobs:[(jn,[行])]})]
    pos = {}

    def hook_slot(name):
        if name not in pos:
            pos[name] = len(merged)
            merged.append((name, {"scalars": [], "jobs": []}))
        return merged[pos[name]][1]

    if local_exists:
        for name, h in existing_hooks.items():
            slot = hook_slot(name)
            slot["scalars"] = scalars_of(h)
            slot["jobs"] = list(h.jobs)
    for h in old_hooks:
        for jn, lines in h.jobs:
            key = (h.name, jn)
            if key not in tpl_jobs and jn not in GATES_JOBS and key not in RETIRED_JOBS \
                    and key not in existing:
                hook_slot(h.name)["jobs"].append((jn, lines))
        if h.name in plan_scalars:
            slot = hook_slot(h.name)
            for k, lines in plan_scalars[h.name]:
                if all(k != kk for kk, _ in slot["scalars"]):
                    slot["scalars"].append((k, lines))

    header = []
    if local_exists:
        header = leading_comments(read_text(args.local, "local 文件"))
    else:
        header = [
            "# 本文件由 awesome-factory install.sh 生成：仓自有 hook 命令集中于此。",
            "# install.sh --update 不覆盖本文件；上游模板 lefthook.yml extends 本文件深合并。",
            "# 注意：勿在本文件重定义上游模板已有的 job 名（同名以本文件为准，会遮蔽上游更新）。",
        ]
    out = list(header)
    for name, slot in merged:
        if not slot["scalars"] and not slot["jobs"]:
            continue
        out.append("%s:" % name)
        for k, lines in slot["scalars"]:
            out.extend(lines)
        if slot["jobs"]:
            out.append("  commands:")
            for jn, lines in slot["jobs"]:
                out.extend(lines)
        out.append("")
    text = "\n".join(out).rstrip("\n") + "\n"

    # —— 自校验：重解析产物，迁移件逐字节回对（防渲染缩进/归类回归）——
    got = {}
    for h in parse(text, "迁移产物"):
        for jn, lines in h.jobs:
            got[(h.name, jn)] = lines
    want = dict(existing)
    want.update(plan_jobs)
    if got != want:
        fail("迁移产物自校验不一致（job 集/内容与计划不符），已放弃写入")

    d = os.path.dirname(args.local)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with open(args.local, "w", encoding="utf-8") as f:
        f.write(text)

    print("▸ lefthook.yml 仓自有命令迁移 → %s（--update 不再覆盖本文件）" % args.local)
    for line in report:
        print(line)


if __name__ == "__main__":
    main()
