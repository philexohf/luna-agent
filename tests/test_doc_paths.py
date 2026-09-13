"""文档路径体检（scripts/check_doc_paths.py）的行为测试。

为什么要有这个测试
------------------
`check_doc_paths.py` 是「文档里的路径指不到代码」这类债的守卫。守卫本身也需要守卫——
一个判定放宽到"什么都查"的版本会满屏误报（实测 196 条里 177 条是裸文件名噪声），
而一个判定放宽到"什么都不查"的版本会静默失效。两种失效都不会自己报警。

因此这里用临时目录构造文档与文件系统，断言五件事：
  1. 旧路径（`core/tools.py`）会被报出      —— 正向能力
  2. 裸文件名（`quiz-session.json`）被跳过  —— 收窄规则生效
  3. 已登记豁免（`src/foo.py` 等）被跳过    —— 豁免真的接上了
  4. 行号后缀（`core/agent.py:964`）被剥离后仍按路径识别
  5. pytest 节点 id（`path.py::Node`）校验到**文件**部分，文件失效照样报出
     —— 见 2026-09-14：`docs/人物神话考据.md` 用节点 id 指向守卫测试，
     若整条被当占位符跳过，这份文档就等于没被守卫覆盖。

不依赖仓库真实的 docs/（该目录在 .gitignore 中，CI 里通常不存在）。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_doc_paths.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("check_doc_paths_under_test", SCRIPT)
    assert spec and spec.loader, f"无法加载 {SCRIPT}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def checker(tmp_path, monkeypatch):
    """把检查器的扫描范围指向临时工作区。"""
    mod = _load_module()
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "rag.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(mod, "DOCS", tmp_path)
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    return mod


def _missing(mod, monkeypatch, tmp_path, body: str) -> set[str]:
    (tmp_path / "doc.md").write_text(body, encoding="utf-8")
    out: set[str] = set()
    for item in mod.scan():
        out.update(item["missing"])  # type: ignore[arg-type]
    return out


def test_stale_path_is_reported(checker, monkeypatch, tmp_path):
    """正向能力：已退役的 core/ 前缀必须被报出，否则守卫等于装饰。"""
    missing = _missing(checker, monkeypatch, tmp_path, "见 `core/tools.py` 与 `core/rag.py`。\n")
    assert "core/tools.py" in missing
    assert "core/rag.py" in missing


def test_reachable_path_is_not_reported(checker, monkeypatch, tmp_path):
    """不误报：真实存在的路径必须安静。"""
    missing = _missing(checker, monkeypatch, tmp_path, "见 `engine/rag.py`。\n")
    assert missing == set()


def test_bare_filenames_are_skipped(checker, monkeypatch, tmp_path):
    """裸文件名不查——它们多为运行时产物，纳入会产生上百条噪声把真信号埋掉。"""
    body = "运行时产物：`quiz-session.json`、`mastery.json`、`tools.py`、`auth_secret.json`。\n"
    assert _missing(checker, monkeypatch, tmp_path, body) == set()


def test_placeholders_are_skipped(checker, monkeypatch, tmp_path):
    """占位符（含 <>*? 等）不是真路径。"""
    body = "新增 `tests/test_<功能>.py` 与 `chains/*.yaml`。\n"
    assert _missing(checker, monkeypatch, tmp_path, body) == set()


def test_line_number_suffix_is_stripped(checker, monkeypatch, tmp_path):
    """`core/agent.py:964` 这类带行号的引用也要按路径识别（先剥行号再判定）。"""
    missing = _missing(checker, monkeypatch, tmp_path, "见 `core/agent.py:964`。\n")
    assert "core/agent.py" in missing


def test_registered_exemptions_are_skipped(checker, monkeypatch, tmp_path):
    """豁免真的接上了：外部参考实现路径、已退役路径、无 Rust 代码库。"""
    body = (
        "对标：`src/path_scope.py`、`coworker/audit.py`、"
        "`rust/crates/runtime/src/sandbox.rs`。\n"
        "已退役：`static/index.html`。\n"
        "运行时：`data/approved_families.yaml`。\n"
    )
    assert _missing(checker, monkeypatch, tmp_path, body) == set()


def test_exempt_constants_carry_reasons(checker):
    """豁免清单必须带原因——没有原因的豁免就是"把检查关掉"，读的人无法判断是否合理。"""
    for const in ("IGNORE_DOCS", "IGNORE_SUFFIX", "IGNORE_PREFIXES", "IGNORE_EXACT"):
        table = getattr(checker, const)
        assert table, f"{const} 为空"
        for key, why in table.items():
            assert why and len(why) >= 6, f"{const}[{key!r}] 缺原因：{why!r}"


def test_real_docs_pass_when_present(checker):
    """仓库真实 docs/ 存在时顺带体检（CI 无 docs/ 则跳过）。

    注意这里必须用真实 ROOT/DOCS，不能用 fixture 的临时目录。
    """
    mod = _load_module()
    if not mod.DOCS.is_dir():
        pytest.skip("docs/ 不存在（.gitignore 目录，CI 常见）")
    bad = [f for f in mod.scan() if f["missing"]]
    assert not bad, f"文档中存在失效路径：{bad}"


def test_pytest_node_id_is_resolved_to_its_file(checker, monkeypatch, tmp_path):
    """节点 id 只剥 `::节点` 后缀，文件部分照常校验——不能整条当占位符跳过。

    2026-09-14 加：`docs/人物神话考据.md` 用 `tests/test_personas.py::TestMythologyClaims`
    指认守卫，若这类 token 不被识别，该文档「可达 0」——等于没被覆盖。
    """
    body = "守卫见 `engine/rag.py::TestX::test_y`。\n"
    assert _missing(checker, monkeypatch, tmp_path, body) == set()


def test_stale_pytest_node_id_is_reported(checker, monkeypatch, tmp_path):
    """节点 id 里的文件失效时必须报出，否则"指向具体测试"就成了绕过通道。"""
    missing = _missing(checker, monkeypatch, tmp_path, "见 `core/tools.py::TestX`。\n")
    assert "core/tools.py" in missing


def test_wildcard_tokens_stay_out_of_scope(checker, monkeypatch, tmp_path):
    """通配符 token 仍不查——这是**保留的判定边界**，不是遗漏。

    `chains/*.yaml` 既可读作"占位符"也可读作"目录主张"，纳入会同时引入误报与语义歧义。
    要让这条边界改主意，请先改这条测试，别只改检查器。
    """
    body = "目录约定：`chains/*.yaml`、`prompts/personas/*.md`。\n"
    assert _missing(checker, monkeypatch, tmp_path, body) == set()
