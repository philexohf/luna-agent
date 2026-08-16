"""KaTeX 自托管资产完整性测试 — v2.15 LaTeX 公式渲染（CSP 'self'，不允许 CDN 回退）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

VENDOR = Path(__file__).resolve().parent.parent / "static" / "vendor" / "katex"
INDEX = Path(__file__).resolve().parent.parent / "static" / "index.html"


class TestKatexVendor:
    def test_core_files_exist(self):
        mins = {"katex.min.js": 100_000, "katex.min.css": 20_000, "auto-render.min.js": 2_000}
        for name, min_size in mins.items():
            p = VENDOR / name
            assert p.is_file(), f"缺失 vendor 资产: {name}"
            assert p.stat().st_size > min_size, f"{name} 体积异常（可能下载失败）"

    def test_fonts_bundled(self):
        fonts = list((VENDOR / "fonts").glob("*.woff2"))
        assert len(fonts) >= 20, f"KaTeX 字体不完整: {len(fonts)} 个 woff2"
        assert any("KaTeX_Main" in f.name for f in fonts)
        assert any("KaTeX_Math" in f.name for f in fonts)

    def test_index_html_references_vendor(self):
        html = INDEX.read_text(encoding="utf-8")
        assert "/static/vendor/katex/katex.min.css" in html
        assert "/static/vendor/katex/katex.min.js" in html
        assert "/static/vendor/katex/auto-render.min.js" in html

    def test_render_math_wired(self):
        html = INDEX.read_text(encoding="utf-8")
        assert "renderMathInElement" in html
        assert "renderMathIn(" in html
        assert "ignoredTags" in html  # 代码块内不渲染公式
