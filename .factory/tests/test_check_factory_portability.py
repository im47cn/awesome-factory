"""check_factory_portability P4（bash 3.2）探针。

WATCHDOG「bash 3.2 兼容」条此前无机械载体（2026-12 面向智能体文本审计）：
本门只在链脚本运行时基线（macOS /bin/bash 3.2）才暴露问题，默认 Linux CI
的 bash 4+ 永不报错。锚定两件事：植入 bash 4+ 构造必被拦；3.2 合法构造与
解释性注释不误报（历史两处 mapfile 命中都是注释）。"""

import functools
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_CHECKER = _ROOT / "tools" / "check_factory_portability.py"


@functools.lru_cache
def _load():
    spec = importlib.util.spec_from_file_location("_portability", _CHECKER)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("src", [
    "mapfile -t arr < f\n",
    "readarray -t arr < f\n",
    "declare -A m\n",
    "local -A m\n",
    "declare -gA m\n",
    'echo "${x,,}"\n',
    'echo "${x^^}"\n',
    'echo "${x,}"\n',
    "cmd &>> log\n",
    "case $x in a) ;;& esac\n",
    "coproc foo\n",
    "wait -n\n",
    "[[ -v x ]]\n",
    "shopt -s globstar\n",
])
def test_planted_bashism_is_caught(src):
    assert _load().bash32_hits(src), f"未拦截 bash4+ 构造: {src!r}"


@pytest.mark.parametrize("src", [
    "# bash 3.2 无 mapfile\n",
    "  # 曾误用 declare -A\n",
    'echo "${x#prefix}"\n',   # 参数截断，非大小写转换
    'echo "foo#bar"\n',
    "local -a arr\n",         # 3.2 合法（小写 = 索引数组）
    '[[ "$x" =~ ^a ]]  # =~ 在 3.2 合法\n',
])
def test_legal_or_comment_is_clean(src):
    assert _load().bash32_hits(src) == []


def test_repo_scan_clean():
    r = subprocess.run([sys.executable, str(_CHECKER), str(_ROOT)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr