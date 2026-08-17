r"""公式保护管道规格测试 — v2.15（与 frontend/src/lib/math.ts 中正则保持同步）。

管线：normalizeBrackets（孤立 [ ] 行 → $$）→ extractMath（抽出公式，内部换行压空格；
围栏代码块整体保护；裸圆括号按 LaTeX 命令白名单容错）→ marked（此处仅模拟占位）→ restore。

背景事故：模型把公式写成多行（分隔符内换行），marked breaks:true 拆成 <br>，
分隔符落在不同文本节点 → KaTeX 无法匹配，每个符号挤一行。
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 与 frontend/src/lib/math.ts 的 normalizeMathBrackets 完全一致
_BRACKET_LINES = [(re.compile(r"^[ \t]*\[[ \t]*$", re.M), "$$"),
                  (re.compile(r"^[ \t]*\][ \t]*$", re.M), "$$")]

# 与 frontend/src/lib/math.ts 的 extractMath 完全一致
_FENCE_RE = re.compile(r"```[\s\S]*?(?:```|$)")
_DELIM_RE = re.compile(r"\\\(([\s\S]*?)\\\)|\\\[([\s\S]*?)\\\]|\$\$([\s\S]*?)\$\$")
_INLINE_CMD = (
    r"\\(?:sin|cos|tan|cot|sec|csc|arcsin|arccos|arctan|sinh|cosh|tanh|log|ln|exp|lim|max|min"
    r"|inf|sup|deg|circ|sqrt|frac|pi|theta|alpha|beta|gamma|delta|lambda|mu|sigma|omega|Phi|Psi"
    r"|Delta|Sigma|Omega|infty|cdot|cdots|ldots|times|div|pm|mp|leq|geq|neq|approx|equiv|sum|prod"
    r"|int|partial|nabla|to|rightarrow|leftarrow|Rightarrow|Leftarrow|Leftrightarrow"
    r"|Longrightarrow|quad|qquad|left|right|langle|rangle|vert|bar|hat|vec|dot|prime|text|begin|end"
    r"|align|over|choose)\b"
)
_BARE_PAREN_RE = re.compile(rf"\(([^()]*{_INLINE_CMD}[^()]*)\)")


def _ph(i: int) -> str:
    return f"\ue000{i}\ue001"


def normalize_brackets(md: str) -> str:
    out = md
    for pat, sub in _BRACKET_LINES:
        out = pat.sub(sub, out)
    return out


class _Pipeline:
    def __init__(self):
        self.tokens: list[dict] = []

    def extract(self, md: str) -> str:
        self.tokens = []
        # v2.16：围栏内容原样保留（marked 才能渲染 <pre><code>），仅围栏外做数学抽取
        parts = []
        last = 0
        for m in _FENCE_RE.finditer(md):
            parts.append((md[last : m.start()], False))
            parts.append((m.group(0), True))
            last = m.end()
        parts.append((md[last:], False))
        out = []
        for seg, is_fence in parts:
            if is_fence:
                out.append(seg)
                continue
            seg = _DELIM_RE.sub(self._delim, seg)
            seg = _BARE_PAREN_RE.sub(self._paren, seg)
            out.append(seg)
        return "".join(out)

    def _push(self, payload: str, **kw) -> str:
        self.tokens.append({"payload": payload, **kw})
        return _ph(len(self.tokens) - 1)

    def _delim(self, m: re.Match) -> str:
        a, b, c = m.groups()
        body = ((a if a is not None else (b if b is not None else c)) or "").strip()
        body = re.sub(r"\s+", " ", body)
        if not body:
            return m.group(0)
        return self._push(body, disp=(b is not None or c is not None))

    def _paren(self, m: re.Match) -> str:
        body = re.sub(r"\s+", " ", m.group(1) or "").strip()
        if not body:
            return m.group(0)
        return self._push(body, disp=False)

    def restore(self, html: str) -> str:
        out = html
        for i, t in enumerate(self.tokens):
            repl = t["payload"] if t.get("raw") else ("$$" + t["payload"] + "$$" if t["disp"] else r"\(" + t["payload"] + r"\)")
            out = out.replace(_ph(i), repl)
        return out


class TestBracketNormalization:
    def test_isolated_bracket_lines_to_dollar(self):
        md = "推导：\n[\n\\cos x = \\sin\\left(x + \\frac{\\pi}{2}\\right)\n]\n验证"
        out = normalize_brackets(md)
        assert out == "推导：\n$$\n\\cos x = \\sin\\left(x + \\frac{\\pi}{2}\\right)\n$$\n验证"

    def test_list_brackets_untouched(self):
        md = "- [ ] 待办事项"
        assert normalize_brackets(md) == md


class TestMathProtection:
    """核心：公式内换行不得被 marked 拆散（抽出时压缩为空格）。"""

    def test_multiline_display_math_collapsed(self):
        md = "蓝色是 $$\ny\n=\n\\cos x\n$$ 哦"
        p = _Pipeline()
        out = p.extract(normalize_brackets(md))
        assert "\n" not in out.replace(_ph(0), "")  # 公式区被占位，正文无换行公式残留
        assert p.tokens[0]["payload"] == "y = \\cos x"
        assert p.tokens[0]["disp"] is True
        assert p.restore("<p>" + out + "</p>") == "<p>蓝色是 $$y = \\cos x$$ 哦</p>"

    def test_multiline_inline_paren_wrapped(self):
        md = "把 (\n\\cos x = \\sin\nx\n+\n\\frac{\\pi}{2}\n) 代入"
        p = _Pipeline()
        out = p.extract(normalize_brackets(md))
        assert p.tokens[0]["payload"] == "\\cos x = \\sin x + \\frac{\\pi}{2}"
        assert p.tokens[0]["disp"] is False
        assert p.restore(out) == r"把 \(\cos x = \sin x + \frac{\pi}{2}\) 代入"

    def test_standard_delims_untouched_single_line(self):
        p = _Pipeline()
        out = p.extract(r"公式 \(\pi\) 和 \[\sin x\]")
        assert p.tokens[0]["payload"] == "\\pi"
        assert p.restore(out) == r"公式 \(\pi\) 和 $$\sin x$$"

    def test_windows_path_not_wrapped(self):
        path = r"(C:\Users\81502\app.py)"
        p = _Pipeline()
        out = p.extract(path)
        assert p.tokens == [] and out == path  # \U 不在命令白名单

    def test_code_fence_protected(self):
        # v2.16：围栏不再 token 化——围栏内容原样留在源文本里（marked 才能渲染成 <pre><code>），
        # 只抽取围栏外的数学；围栏内的 \frac 不被当公式（KaTeX 跳过 pre/code）。
        md = '上文 ```python\nprint("\\frac{1}{2}")\n``` 下文 \\(x\\)'
        p = _Pipeline()
        out = p.extract(md)
        assert "```python" in out and 'print("\\frac{1}{2}")' in out  # 围栏原样保留
        assert len(p.tokens) == 1 and not p.tokens[0].get("raw")
        assert p.tokens[0]["payload"] == "x"
        restored = p.restore(out)
        assert 'print("\\frac{1}{2}")' in restored  # 代码块原样还原
        assert r"\(x\)" in restored  # 代码块外的公式正常
