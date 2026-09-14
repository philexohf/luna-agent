#!/usr/bin/env python3
"""文档路径体检：扫描 docs/*.md 中反引号内的仓库相对路径，校验其是否真实存在。

背景
----
2026-08-19 的 P7 分层把 `core/` 整体退役为 `engine/`（领域无关）+ `teaching/`（教学应用层），
但 `docs/验收映射.md` 这类**活文档**（导航表 / 入口清单）仍写着 `core/tools.py` 等旧路径。
后果不是"错一个字"——验收映射的用途就是「按表直达代码」，路径失效则整张表失去导航能力，
而没人会主动去核对一张看起来完整的表。

本脚本把「文档里的路径是否可达」变成可机器校验的断言，防止迁移后文档静默腐烂。

用法
----
    python scripts/check_doc_paths.py          # 体检；有失效路径则退出码 1
    python scripts/check_doc_paths.py -v       # 同时列出豁免项与可达统计
    python scripts/check_doc_paths.py --json   # 机读输出

判定范围（为什么只查"带目录"的路径）
------------------------------------
只校验**含 `/` 的路径限定 token**，如 `core/tools.py`、`static/index.html`。
裸文件名（`tools.py`、`quiz-session.json`、`mastery.json`）一律不查——它们要么是运行时产物
（本就不该在仓库里），要么靠上下文即可定位。实测若把裸名一并纳入，`docs/` 下会多出 150+ 条
误报（196 → 19），而误报会把真信号埋掉：一个"到处报警"的守卫等于没有守卫。

另外支持 `tests/test_personas.py::TestMythologyClaims` 这类 **pytest 节点 id**：
先剥掉 `::节点` 部分、只校验文件，这样"文档指向某个具体测试"也算可校验的断言。

**不查通配符** token（`chains/*.yaml`、`prompts/personas/*.md`）——它有"占位符"与
"目录主张"两种读法，纳入会同时引入误报和语义歧义。要断言目录存在，请写具体文件名，
或在测试里直接断言目录。

已知豁免
--------
有些路径**按设计就是"文档里有、仓库里没有"**（外部参考仓库、尚未实现的设计提案、
gitignore 的运行时产物、已退役的旧路径）。它们逐条登记在下面的常量里，而不是靠放宽判定
来"看不见"——豁免清单本身就是文档资产：读它就知道每条例外为什么成立。
新增豁免请补进常量并写明原因。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"

# 含目录的仓库相对路径：`engine/rag.py` / `docs/验收映射.md` / `chains/code-debug.yaml`
PATH_RE = re.compile(r"^[A-Za-z0-9_./\u4e00-\u9fff-]+/[A-Za-z0-9_.\u4e00-\u9fff-]+\.[A-Za-z0-9]{1,6}$")
CODE_RE = re.compile(r"`([^`\n]+)`")
LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
NODE_SUFFIX_RE = re.compile(r"::.*$")  # pytest 节点 id：只保留文件部分

# 整篇在讲别的仓库（其中路径相对那个仓库，不是本仓库的）
IGNORE_DOCS: dict[str, str] = {
    "docs/crewAI分析.md": "整篇为 crewAI 仓库架构分析，路径相对 crewAI",
    "docs/hermes-agent分析.md": "整篇为 hermes-agent 仓库架构分析，路径相对 hermes-agent",
}

# 后缀豁免：本仓库无 Rust 代码（纯 Python + TS），`.rs` 路径必然指向外部参考实现
IGNORE_SUFFIX: dict[str, str] = {
    ".rs": "本仓库为 Python/TS，无 Rust 代码——`.rs` 路径必然是外部参考实现的 crate",
}

# 前缀豁免：被参考的外部实现 / 第三方包 / 外部参考实现的源码树
IGNORE_PREFIXES: dict[str, str] = {
    "docs/codex-main/": "外部参考仓库",
    "docs/opencode-dev/": "外部参考仓库",
    "docs/deepseek-harness-master/": "外部参考仓库",
    "docs/langchain-master/": "外部参考仓库",
    "docs/deepagents-main/": "外部参考仓库",
    "docs/claw-code/": "外部参考仓库",
    "docs/openworker/": "外部参考仓库（web_guard 对标的对象）",
    "coworker/": "外部参考实现（设计文档中的对标对象）",
    ".coworker/": "外部参考实现的配置路径",
    ".luna/": "外部参考实现的配置路径",
    "permission/": "外部参考实现（Claude Code 系）",
    "session/": "外部参考实现（Claude Code 系）",
    "tool/": "外部参考实现（Claude Code 系）",
    "web/": "外部参考实现（OpenWorker）",
    "packages/": "第三方 monorepo 路径",
    "src/": "外部参考实现的源码树（本仓库是包根布局，pyproject 明确「包根 = 项目根」，无 src/）",
}

# 精确豁免：本仓库路径，但按设计不存在于工作区中
IGNORE_EXACT: dict[str, str] = {
    "static/index.html": "v2.16 起前端重写为 frontend/，该单体页已退役；文档中仅作历史指称",
    "engine/sandbox.py": "设计文档标注「待开始」，尚未实现（执行器 seam 提案）",
    "engine/web_guard.py": "设计文档标注「待开始」，尚未实现（SSRF 防护层提案）",
    "data/approved_families.yaml": "运行时审批白名单，gitignore，只可能由用户审批写入",
    "CONTEXT.md": "运行时上下文文件，已在 .gitignore",
    "sessions/luna/default/autosave.json": (
        "运行时会话 autosave（gitignore，滚动覆盖）——文档引为事故证据；文件随会话生灭"
    ),
    "sessions/artemis/default/030b137a2922.json": (
        "运行时会话导出（gitignore，按会话 id 命名）——render 绘图指引引为证据；该会话不会重现"
    ),
}


def _exempt_reason(tok: str, doc_rel: str) -> str | None:
    """返回豁免原因；None 表示该 token 应当被校验。"""
    if doc_rel in IGNORE_DOCS:
        return IGNORE_DOCS[doc_rel]
    if tok in IGNORE_EXACT:
        return IGNORE_EXACT[tok]
    for suf, why in IGNORE_SUFFIX.items():
        if tok.endswith(suf):
            return why
    for pre, why in IGNORE_PREFIXES.items():
        if tok.startswith(pre):
            return why
    return None


def find_tokens(text: str) -> list[str]:
    """抽出所有疑似仓库路径的反引号 token（已剥行号与尾部标点）。"""
    out: list[str] = []
    for raw in CODE_RE.findall(text):
        tok = raw.strip()
        if any(ch in tok for ch in "<>*?| \t"):
            continue
        tok = NODE_SUFFIX_RE.sub("", tok)
        tok = LINE_SUFFIX_RE.sub("", tok)
        tok = tok.rstrip("，。、；：,;.")
        if not PATH_RE.match(tok):
            continue
        out.append(tok)
    return out


def scan() -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for doc in sorted(p for p in DOCS.glob("*.md") if p.is_file()):
        rel_doc = doc.relative_to(ROOT).as_posix()
        text = doc.read_text(encoding="utf-8", errors="replace")
        missing: set[str] = set()
        ok = exempt = 0
        for tok in find_tokens(text):
            if _exempt_reason(tok, rel_doc) is not None:
                exempt += 1
                continue
            if (ROOT / tok).exists():
                ok += 1
            else:
                missing.add(tok)
        findings.append(
            {
                "doc": rel_doc,
                "missing": sorted(missing),
                "ok": ok,
                "exempt": exempt,
            }
        )
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="校验 docs/*.md 中的仓库路径是否可达")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印每个文档的统计与豁免清单")
    ap.add_argument("--json", action="store_true", help="机读输出")
    args = ap.parse_args()

    if not DOCS.is_dir():
        print(f"[skip] 未找到 {DOCS}（docs/ 已在 .gitignore 中，CI 环境通常不存在）")
        return 0

    findings = scan()
    ok_n = sum(int(f["ok"]) for f in findings)  # type: ignore[arg-type]
    ex_n = sum(int(f["exempt"]) for f in findings)  # type: ignore[arg-type]
    bad = [f for f in findings if f["missing"]]

    if args.json:
        print(json.dumps(bad, ensure_ascii=False, indent=2))
        return 1 if bad else 0

    if args.verbose:
        for f in findings:
            print(f"  {f['doc']}: 可达 {f['ok']} / 豁免 {f['exempt']} / 失效 {len(f['missing'])}")  # type: ignore[arg-type]
        print("\n  已知豁免（按设计不在工作区中）:")
        for k, v in {**IGNORE_DOCS, **IGNORE_EXACT}.items():
            print(f"    - {k}：{v}")
        for k, v in IGNORE_SUFFIX.items():
            print(f"    - *{k}：{v}")
        for k, v in IGNORE_PREFIXES.items():
            print(f"    - {k}*：{v}")
        print()

    if not bad:
        print(
            f"[ok] 文档路径体检通过：{len(findings)} 个文档，{ok_n} 处路径可达，"
            f"{ex_n} 处命中已登记豁免。"
        )
        return 0

    total = sum(len(f["missing"]) for f in bad)  # type: ignore[arg-type]
    print(f"[FAIL] 文档路径体检：{total} 处失效（可达 {ok_n} 处，豁免 {ex_n} 处）\n")
    for f in bad:
        print(f"  {f['doc']}")
        for t in f["missing"]:  # type: ignore[union-attr]
            print(f"    ✗ {t}")
    print(
        "\n修复指引：代码在 2026-08-19 P7 后由 core/ 迁至 engine/（领域无关）"
        "与 teaching/（教学应用层），分层对照见 docs/验收映射.md。"
        "若确实不是本仓库路径，把它登记进本脚本的豁免常量并写明原因。"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
