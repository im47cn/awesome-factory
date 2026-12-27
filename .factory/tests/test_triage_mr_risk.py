"""triage_mr_risk.py：High / Medium / Low 规则、merge-base 口径与 CLI 端到端。"""

import importlib.util
import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from gitenv import git_env

_SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "triage_mr_risk.py"
_ID = ("-c", "user.email=test@example.com", "-c", "user.name=test", "-c", "commit.gpgsign=false")


def _load():
    spec = importlib.util.spec_from_file_location("_triage", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(repo, *args):
    r = subprocess.run(["git", *_ID, *args], cwd=repo, env=git_env(), check=True, capture_output=True)
    return r.stdout.decode()


def _commit(repo, files):
    """files: 路径 → 内容（str / bytes），None 表示删除；空 dict 不提交（分支与 base 同点）。"""
    for path, text in files.items():
        f = repo / path
        if text is None:
            f.unlink()
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(text if isinstance(text, bytes) else text.encode())
    if files:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c")


@pytest.fixture()
def repo(tmp_path):
    """develop 上一个基提交，已切到 feat（尚无改动）。"""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _commit(repo, {"app.py": "print(1)\n", "README.md": "# t\n", "docs/user guide.md": "g\n", "gen.py": "x\n" * 250,
                   "tests/test_app.py": "def test_a():\n    assert 1\n",
                   "tests/test_old.py": "def test_b():\n    assert 1\n"})
    _git(repo, "checkout", "-q", "-b", "feat")
    return repo


def _on_base(repo, files):
    """把文件提交到 develop 基线并让 feat 快进，用于构造基线已有、feat 上被删/改的场景。"""
    _git(repo, "checkout", "-q", "develop")
    _commit(repo, files)
    _git(repo, "checkout", "-q", "feat")
    _git(repo, "merge", "-q", "--ff-only", "develop")


def _run(repo, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = _load().main(["triage_mr_risk.py", str(repo), *args])
        except SystemExit as e:  # argparse 用法错误
            code = e.code
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("files,label,summary,reason", [
    ({"new.py": "x\n" * 401}, "High", "Files: 1 (+401 / -0, total 401 lines)", "改动行数超 400：+401 / -0 = 401"),
    ({"gen.py": "y\n" * 250}, "High", "Files: 1 (+250 / -250, total 500 lines)",  # 行数 = 新增 + 删除
     "改动行数超 400：+250 / -250 = 500"),
    ({"new.py": "x\n" * 400}, "Medium", "Files: 1 (+400 / -0, total 400 lines)", "未命中 High"),
    ({}, "Medium", "Files: 0 (+0 / -0, total 0 lines)", "空 diff（分支相对 base 无净变更，可能已合入）"),
    ({"README.md": "# t2\n", "docs/user guide.md": "g2\n"}, "Low", "Files: 2 (+2 / -2, total 4 lines)",
     "仅文档/测试文件(2 个)"),
    ({"tests/test_new.py": "def test_c():\n    assert 1\n"}, "Low", "Files: 1 (+2 / -0, total 2 lines)",
     "仅文档/测试文件(1 个)"),
    ({"docs/user guide.md": None, "docs/moved guide.md": "g\n", "tests/test_new.py": "def test_c():\n    assert 1\n"},
     "Low", "Files: 2 (+2 / -0, total 2 lines)", "仅文档/测试文件(2 个)"),  # docs+test 混合，重命名只算 1 个文件
    ({"app.py": "print(2)\n"}, "Medium", "Files: 1 (+1 / -1, total 2 lines)", "未命中 High"),
    ({"docs/user guide.md": "g2\n", "app.py": "print(2)\n"}, "Medium", "Files: 2 (+2 / -2, total 4 lines)",
     "未命中 High"),
    ({"logo.png": b"\x00\x01\xff"}, "Medium", "Files: 1 (+0 / -0, total 0 lines)", "未命中 High"),  # 二进制的 - 记 0
])
def test_labels(repo, files, label, summary, reason):
    _commit(repo, files)
    code, out, _ = _run(repo, "feat")
    assert code == 0 and f"Label: {label}\n{summary}\nReasons:\n  - {reason}" in out, out


def test_deleted_test_lines_and_files_are_high(repo):
    _commit(repo, {"docs/user guide.md": None, "docs/moved guide.md": "g\n",  # 重命名不算删除文件
                   "tests/test_app.py": "def test_a():\n    assert 2\n", "tests/test_old.py": None})
    code, out, _ = _run(repo, "feat")
    assert code == 0 and "Label: High\nFiles: 3 (+1 / -3, total 4 lines)\nReasons:\n" \
        "  - 删除测试行(-3): tests/test_app.py(-1), tests/test_old.py(-2)\n  - 删除测试文件: tests/test_old.py" in out, out


@pytest.mark.parametrize("path,old,new,label,reason", [
    ("tests/test_c.py", "def test_c():\n    # note\n    # note2\n\n    assert 1\n", "def test_c():\n    assert 1\n",
     "Low", "仅文档/测试文件(1 个): tests/test_c.py"),  # 只删注释和空行
    ("tests/TCheck.java", "/**\n * doc\n */\n// note\nclass T { void t() { assertTrue(true); } }\n",
     "class T { void t() { assertTrue(true); } }\n", "Low", "仅文档/测试文件(1 个): tests/TCheck.java"),
    ("tests/test_c.py", "def test_c():\n    # note\n    assert 1\n", "def test_c():\n",
     "High", "删除测试行(-1): tests/test_c.py(-1)"),  # 注释不计，断言照计
    ("tests/test_c.py", "def test_c():\n    # note\n    assert 1\n", None,
     "High", "删除测试行(-2): tests/test_c.py(-2)\n  - 删除测试文件: tests/test_c.py"),
])
def test_deleted_test_comments_are_not_high_but_code_lines_are(repo, path, old, new, label, reason):
    _on_base(repo, {path: old})
    _commit(repo, {path: new})
    code, out, _ = _run(repo, "feat")
    assert code == 0 and f"Label: {label}\n" in out and reason in out, out


def test_rename_source_paths_do_not_trigger_high(repo):
    _git(repo, "config", "diff.renames", "false")  # 仓库关掉重命名检测，脚本须显式 -M
    _on_base(repo, {"src/token.py": "x = 1\n"})
    _commit(repo, {"src/token.py": None, "src/helper.py": "x = 1\n",
                   "tests/test_old.py": None, "src/helper2.py": "def test_b():\n    assert 1\n"})
    code, out, _ = _run(repo, "feat")
    assert code == 0 and "Label: Medium\nFiles: 2 (+0 / -0, total 0 lines)\nReasons:\n" \
        "  - 未命中 High 的代码/配置改动(2 个): src/helper.py, src/helper2.py" in out, out


def test_renamed_test_file_with_edit_counts_deleted_lines(repo):
    _commit(repo, {"tests/test_old.py": None, "tests/test_new.py": "def test_b():\n    assert 2\n"})
    code, out, _ = _run(repo, "feat")
    assert code == 0 and "Label: High\nFiles: 1 (+1 / -1, total 2 lines)\nReasons:\n" \
        "  - 删除测试行(-1): tests/test_new.py(-1)" in out, out


@pytest.mark.parametrize("path,cat", [
    ("src/AuthService.py", "鉴权"), ("api/token.py", "鉴权"), ("Login.java", "鉴权"), ("权限.md", "鉴权"),
    ("user/permission.go", "鉴权"), ("鉴权.md", "鉴权"), ("令牌.ts", "鉴权"), ("登录.vue", "鉴权"),
    ("web/XssFilter.java", "XSS"), ("web/html-escape.ts", "XSS"),
    ("src/PaymentService.java", "支付"), ("src/PayOrder.java", "支付"), ("pay/order.go", "支付"), ("支付.md", "支付"),
    ("db/V1__init.sql", "SQL"), ("db/Migration/x.yml", "SQL"), ("settle/Job.java", "支付"), ("结算.ts", "支付"),
    (".factory/fix-issue.sh", "门禁"), (".lefthook/pre-commit", "门禁"), (".ci/run.sh", "门禁"), ("pkg/.ci/run.sh", "门禁"),
    (".circleci/config.yml", "门禁"), (".github/workflows/ci.yml", "门禁"), ("docs/CODEOWNERS", "门禁"),
    (".gitlab-ci.yml", "门禁"), ("JenkinsFile", "门禁"), ("azure-pipelines.yml", "门禁"),
])
def test_sensitive_paths_are_high(path, cat):
    label, reasons = _load().classify([(1, 0, path)], [])
    assert label == "High" and any(r.startswith(f"敏感路径[{cat}") and f"{path}(" in r for r in reasons), (path, cat)


@pytest.mark.parametrize("path,label", [  # 敏感词的近似词不升 High；测试/文档路径命名 → Low
    ("src/payload.txt", "Medium"), ("Payload.java", "Medium"), ("author/Author.java", "Medium"),
    ("db/schema.sqlite", "Medium"), ("test/a.py", "Low"), ("__tests__/a.js", "Low"), ("test_a.py", "Low"),
    ("a_test.go", "Low"), ("ATest.java", "Low"), ("a.test.js", "Low"), ("a.spec.ts", "Low"),
    ("README.adoc", "Low"), ("Docs/a.txt", "Low"), ("AUTHORS.md", "Low"),
])
def test_lookalike_test_and_doc_paths(path, label):
    assert _load().classify([(1, 0, path)], [])[0] == label


def test_base_advanced_after_fork_is_not_counted(repo):
    _commit(repo, {"app.py": "print(2)\n"})
    _git(repo, "checkout", "-q", "develop")
    _commit(repo, {"README.md": "# base moved\n"})
    code, out, _ = _run(repo, "feat", "develop")
    head = f"r feat base=develop merge_base={_git(repo, 'rev-parse', 'develop^').strip()[:7]}\n"  # 分叉点，不是 base 现在的位置
    assert code == 0 and head + "Label: Medium\nFiles: 1 (+1 / -1, total 2 lines)" in out, out


def test_bare_name_prefers_origin_except_head(repo):
    _commit(repo, {"app.py": "print(2)\n"})
    _git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")  # origin/develop 已含 feat，本地 develop 仍停在分叉点
    assert "空 diff（分支相对 base 无净变更，可能已合入）" in _run(repo, "feat")[1]
    _git(repo, "update-ref", "refs/remotes/origin/HEAD", "HEAD^")  # 克隆常见的 origin/HEAD 指向别的分支
    assert "Label: Medium\nFiles: 1 (+1 / -1, total 2 lines)" in _run(repo, "HEAD", "HEAD^")[1]


def test_bare_head_dash_branch_uses_origin(repo):
    _commit(repo, {"app.py": "print(2)\n"})
    _git(repo, "branch", "HEAD-fix", "HEAD^")  # 本地 HEAD-fix 停在分叉点
    _git(repo, "update-ref", "refs/remotes/origin/HEAD-fix", "HEAD")  # origin/HEAD-fix 已含 feat
    code, out, _ = _run(repo, "feat", "HEAD-fix")
    assert code == 0 and "空 diff（分支相对 base 无净变更，可能已合入）" in out, out
    _git(repo, "update-ref", "-d", "refs/remotes/origin/HEAD-fix")
    assert "Label: Medium\nFiles: 1 (+1 / -1, total 2 lines)" in _run(repo, "feat", "HEAD-fix")[1]


def test_same_name_tag_takes_priority_over_local_branch(repo):
    _commit(repo, {"app.py": "print(2)\n"})
    _git(repo, "-c", "tag.gpgsign=false", "tag", "feat", "develop")  # 同名 tag 指向分叉点，本地 feat 在 tip
    code, out, _ = _run(repo, "feat", "develop")
    assert code == 0 and "空 diff（分支相对 base 无净变更，可能已合入）" in out, out


def test_non_commit_tag_falls_back_to_local_branch(repo):
    _commit(repo, {"app.py": "print(2)\n"})
    blob = _git(repo, "rev-parse", "HEAD:README.md").strip()
    _git(repo, "-c", "tag.gpgsign=false", "tag", "feat", blob)  # 同名 tag 指向 blob，不是 commit
    code, out, _ = _run(repo, "feat", "develop")
    assert code == 0 and "Label: Medium\nFiles: 1 (+1 / -1, total 2 lines)" in out, out


@pytest.mark.parametrize("prefix", [[], [sys.executable]], ids=["shebang", "python"])
def test_json_cli_end_to_end(repo, prefix):
    _commit(repo, {"docs/user guide.md": "g2\n"})
    r = subprocess.run([*prefix, str(_SCRIPT), str(repo), "feat", "--json"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.count("\n") == 1, r.stderr
    assert json.loads(r.stdout) == {"repo": "r", "branch": "feat", "base": "develop", "label": "Low",
                                    "merge_base": _git(repo, "rev-parse", "HEAD^").strip(), "files": 1, "added": 1,
                                    "deleted": 1, "reasons": ["仅文档/测试文件(1 个): docs/user guide.md"]}


def test_non_utf8_path_json_is_valid(repo):
    # macOS 文件系统不接受非法 UTF-8 字节的路径，走 git plumbing 直接写 index/commit
    blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=b"x = 1\n",
                          capture_output=True, check=True).stdout.strip()
    info = b"100644 " + blob + b"\tsrc/bad_\xff.py\0"
    subprocess.run(["git", "-C", str(repo), "update-index", "-z", "--index-info"], input=info, check=True,
                   capture_output=True)
    _git(repo, "commit", "-q", "-m", "bad")
    bad = os.fsdecode(b"src/bad_\xff.py")
    r = subprocess.run([sys.executable, str(_SCRIPT), str(repo), "feat", "--json"], capture_output=True)
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout.decode("utf-8"))
    assert data["label"] == "Medium" and data["reasons"][0].endswith(bad), data
    r = subprocess.run([sys.executable, str(_SCRIPT), str(repo), "feat"], capture_output=True)
    assert r.returncode == 0 and r.stdout, r.stderr


def test_errors_exit_2(repo, tmp_path):
    for args in ([str(tmp_path / "missing"), "feat"], [str(repo)], [str(repo), "nope"], [str(repo), "feat", "--bogus"]):
        code, _, err = _run(repo, *args)
        assert code == 2 and err.strip(), (args, code)


def test_stale_git_env_is_scrubbed(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other" / ".git"))  # 不存在也无妨：没清掉就解析不出分支
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "other"))
    code, out, _ = _run(repo, "feat", "--json")
    assert code == 0 and json.loads(out)["label"] == "Medium", out
