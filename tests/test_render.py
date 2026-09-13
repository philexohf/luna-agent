"""render 绘图速写工具测试 — v2.15 赫尔墨斯速写（matplotlib → PNG 随聊展示）。"""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.render import (  # noqa: E402
    _cleanup_generated,
    _validate_plot_code,
    render_handler,
)


class TestStaticValidation:
    """ast 白名单：绘图域放行，文件/网络/系统调用全部拒绝。"""

    def test_simple_plot_allowed(self):
        assert _validate_plot_code("import matplotlib.pyplot as plt\nplt.plot([1,2,3])") is None

    def test_numpy_pandas_allowed(self):
        code = "import numpy as np\nimport pandas as pd\nx = np.arange(10)\ny = pd.Series(x ** 2)\nplt.plot(x, y)"
        assert _validate_plot_code(code) is None

    def test_os_import_rejected(self):
        assert "禁止导入" in _validate_plot_code("import os\nos.listdir('.')")

    def test_open_rejected(self):
        assert "禁止调用" in _validate_plot_code("open('secret.txt')")

    def test_subprocess_rejected(self):
        assert "禁止导入" in _validate_plot_code("import subprocess")

    def test_socket_rejected(self):
        assert "禁止" in _validate_plot_code("import socket")

    def test_system_call_rejected(self):
        err = _validate_plot_code("from os import system")
        assert err and "禁止导入" in err

    def test_savefig_rejected(self):
        # 产物保存由包装层统一执行——用户代码调 savefig 可写任意绝对路径，禁止
        assert "禁止调用" in _validate_plot_code("plt.savefig('C:/x.png')")


class TestDiskIORejected:
    """v2.15 补漏：pandas/numpy/scipy 磁盘读写可写任意绝对路径——全部拒绝。"""

    def test_pandas_to_csv_rejected(self):
        err = _validate_plot_code("import pandas as pd\npd.DataFrame({'a': [1]}).to_csv('x.csv')")
        assert "禁止调用" in err and "to_csv" in err

    def test_pandas_read_csv_rejected(self):
        assert "禁止调用" in _validate_plot_code("import pandas as pd\npd.read_csv('x.csv')")

    def test_numpy_savetxt_rejected(self):
        assert "禁止调用" in _validate_plot_code("import numpy as np\nnp.savetxt('x.txt', [1])")

    def test_numpy_load_rejected(self):
        assert "禁止调用" in _validate_plot_code("import numpy as np\nnp.load('x.npy')")

    def test_scipy_io_import_rejected(self):
        err = _validate_plot_code("from scipy.io import savemat")
        assert err and "scipy.io" in err

    def test_scipy_io_loadmat_rejected(self):
        assert "禁止调用" in _validate_plot_code("import scipy.io\nscipy.io.loadmat('x.mat')")

    def test_scipy_stats_allowed(self):
        code = (
            "import scipy.stats as st\n"
            "import numpy as np\n"
            "x = np.linspace(-4, 4, 100)\n"
            "y = st.norm.pdf(x)\n"
            "plt.plot(x, y)"
        )
        assert _validate_plot_code(code) is None

    def test_curve_fit_allowed(self):
        code = (
            "from scipy.optimize import curve_fit\n"
            "import numpy as np\n"
            "x = np.linspace(0, 5, 20)\n"
            "y = 2 * x + 1\n"
            "popt, _ = curve_fit(lambda t, a, b: a * t + b, x, y)\n"
            "plt.plot(x, popt[0] * x + popt[1])"
        )
        assert _validate_plot_code(code) is None


class TestCv2Whitelist:
    """v2.15 cv2 受限白名单：纯计算放行，IO/GUI/相机/模型加载全禁。"""

    def test_cv2_compute_allowed(self):
        code = (
            "import cv2\n"
            "blur = cv2.GaussianBlur(img, (3, 3), 0)\n"
            "gray = cv2.cvtColor(blur, cv2.COLOR_BGR2GRAY)\n"
            "edges = cv2.Canny(gray, 50, 150)\n"
            "plt.imshow(edges, cmap='gray')"
        )
        assert _validate_plot_code(code) is None

    def test_cv2_imread_rejected(self):
        assert "禁止调用" in _validate_plot_code("import cv2\ncv2.imread('x.png')")

    def test_cv2_imwrite_rejected(self):
        assert "禁止调用" in _validate_plot_code("import cv2\ncv2.imwrite('C:/x.png', img)")

    def test_cv2_imshow_rejected(self):
        assert "cv2.imshow" in _validate_plot_code("import cv2\ncv2.imshow('w', img)")

    def test_plt_imshow_allowed(self):
        assert _validate_plot_code("import matplotlib.pyplot as plt\nplt.imshow(img, cmap='gray')") is None

    def test_cv2_videocapture_rejected(self):
        assert "禁止调用" in _validate_plot_code("import cv2\ncv2.VideoCapture(0)")

    def test_cv2_dnn_rejected(self):
        assert "禁止" in _validate_plot_code("import cv2\ncv2.dnn.readNet('m.weights')")


class TestImagePath:
    """v2.15 image_path：项目图校验注入 + 直接展示 + 越界/魔数拒绝。"""

    def _mk_image(self, root: Path, rel: str = "image/photo.png") -> Path:
        import cv2
        import numpy as np

        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        img = np.zeros((60, 80, 3), dtype="uint8")
        cv2.rectangle(img, (10, 10), (70, 50), (0, 200, 0), 3)
        cv2.imwrite(str(p), img)
        return p

    def test_display_image_only(self, tmp_path):
        root = tmp_path / "proj"
        self._mk_image(root)
        gdir = str(tmp_path / "generated")
        result = render_handler({"image_path": "image/photo.png"}, generated_dir=gdir, project_root=str(root))
        assert result.startswith("[render] 已展示图片")
        assert result.endswith(".png)")

    def test_canny_end_to_end(self, tmp_path):
        root = tmp_path / "proj"
        self._mk_image(root)
        gdir = str(tmp_path / "generated")
        code = (
            "blur = cv2.GaussianBlur(img, (3, 3), 0)\n"
            "gray = cv2.cvtColor(blur, cv2.COLOR_BGR2GRAY)\n"
            "edges = cv2.Canny(gray, 50, 150)\n"
            "plt.imshow(edges, cmap='gray')"
        )
        result = render_handler({"image_path": "image/photo.png", "code": code},
                                generated_dir=gdir, project_root=str(root))
        assert result.startswith("[render] 已生成图像")
        fname = result.split("![", 1)[1].split("]", 1)[0]
        p = Path(gdir) / fname
        assert p.is_file() and p.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    def test_path_traversal_rejected(self, tmp_path):
        root = tmp_path / "proj"
        self._mk_image(root)
        gdir = str(tmp_path / "generated")
        result = render_handler({"image_path": "../outside.png", "code": "plt.plot([1])"},
                                generated_dir=gdir, project_root=str(root))
        assert "越出项目作用域" in result

    def test_bad_extension_rejected(self, tmp_path):
        root = tmp_path / "proj"
        (root / "f.txt").parent.mkdir(parents=True, exist_ok=True)
        (root / "f.txt").write_text("hello", encoding="utf-8")
        result = render_handler({"image_path": "f.txt", "code": "plt.plot([1])"},
                                generated_dir=str(tmp_path / "g"), project_root=str(root))
        assert "不支持的图片格式" in result

    def test_magic_mismatch_rejected(self, tmp_path):
        root = tmp_path / "proj"
        p = root / "fake.png"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"this is not a png at all, just text")
        result = render_handler({"image_path": "fake.png", "code": "plt.plot([1])"},
                                generated_dir=str(tmp_path / "g"), project_root=str(root))
        assert "魔数嗅探拒绝" in result

    def test_missing_file_without_code_reported(self, tmp_path):
        """只有 image_path、没有 code：读不到就是真失败。"""
        root = tmp_path / "proj"
        root.mkdir(parents=True, exist_ok=True)
        result = render_handler({"image_path": "nope.png"},
                                generated_dir=str(tmp_path / "g"), project_root=str(root))
        assert "不存在" in result

    def test_no_code_no_image_reported(self, tmp_path):
        result = render_handler({}, generated_dir=str(tmp_path / "g"), project_root=str(tmp_path / "p"))
        assert "缺少 code" in result

    def test_eval_exec_rejected(self):
        assert "禁止调用" in _validate_plot_code("eval('1+1')")
        assert "禁止调用" in _validate_plot_code("exec('x=1')")

    def test_builtins_danger_rejected(self):
        assert "禁止" in _validate_plot_code("print(__import__('os'))")

    def test_syntax_error_reported(self):
        assert "语法错误" in _validate_plot_code("def broken(:")


class TestRenderHandler:
    """端到端：真实 matplotlib 执行 → PNG 产物 + markdown 引用。"""

    def test_renders_line_plot(self, tmp_path):
        gdir = str(tmp_path / "generated")
        result = render_handler({"code": "plt.plot([0,1,4,9])\nplt.title('平方')"}, generated_dir=gdir)
        assert result.startswith("[render] 已生成图像")
        assert "![20" in result and result.endswith(".png)")
        fname = result.split("!")[1].split("]")[0].strip("[]")
        path = Path(gdir) / fname
        assert path.is_file() and path.stat().st_size > 0
        assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"  # PNG 魔数

    def test_math_function_plot(self, tmp_path):
        result = render_handler(
            {"code": "import numpy as np\nx = np.linspace(-3.14, 3.14, 200)\nplt.plot(x, np.sin(x))\nplt.grid(True)"},
            generated_dir=str(tmp_path / "generated"),
        )
        assert "[render] 已生成图像" in result

    def test_no_figure_reported(self, tmp_path):
        result = render_handler({"code": "x = 1 + 1"}, generated_dir=str(tmp_path / "generated"))
        assert "未创建任何图形" in result

    def test_blocked_code_reported(self, tmp_path):
        result = render_handler(
            {"code": "import os\nos.listdir('.')"}, generated_dir=str(tmp_path / "generated")
        )
        assert "未通过安全校验" in result

    def test_syntax_error_guided(self, tmp_path):
        result = render_handler({"code": "def broken(:"}, generated_dir=str(tmp_path / "generated"))
        assert "语法错误" in result

    def test_missing_code(self, tmp_path):
        assert "缺少 code" in render_handler({}, generated_dir=str(tmp_path / "g"))

    def test_timeout_kills_runaway(self, tmp_path):
        result = render_handler(
            {"code": "while True: pass", "timeout": 3}, generated_dir=str(tmp_path / "generated")
        )
        assert "超时" in result or "安全校验" in result


class TestChineseFont:
    """v2.15 中文字体：标题/坐标轴中文正常渲染（Windows 雅黑/黑体 → Linux Noto 回退）。"""

    def test_cjk_font_available(self):
        from matplotlib import font_manager

        names = {f.name for f in font_manager.fontManager.ttflist}
        hits = names & {"Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "WenQuanYi Micro Hei", "PingFang SC"}
        assert hits, f"环境中无可用中文字体（候选: {sorted(names)[:20]}）"

    def test_chinese_title_renders(self, tmp_path):
        result = render_handler(
            {
                "code": (
                    "x = [1, 2, 3, 4]\n"
                    "y = [1, 4, 9, 16]\n"
                    'plt.plot(x, y)\n'
                    'plt.title("平方函数图像")\n'
                    'plt.xlabel("横轴")\n'
                    'plt.ylabel("纵轴")'
                )
            },
            generated_dir=str(tmp_path / "generated"),
        )
        assert "[render] 已生成图像" in result
        fname = result.split("![", 1)[1].split("]", 1)[0]
        p = Path(tmp_path / "generated") / fname
        assert p.is_file() and p.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


class TestImageEvent:
    """v2.15 图像推送：render 结果中的 /data/generated/ 引用在执行时即推送前端。"""

    def _stub_agent(self):
        import collections

        from luna_agent.teaching.agent import TeachingAgent
        from luna_agent.engine.events import EventBus
        from luna_agent.teaching.tools import Tool

        agent = TeachingAgent.__new__(TeachingAgent)
        agent.events = EventBus()
        agent.logger = type("L", (), {"warning": lambda *a, **k: None, "info": lambda *a, **k: None})()
        agent.tracer = type("T", (), {"append": lambda *a, **k: None})()
        agent.interactive_confirm = False
        agent.approve_commands = False
        agent.phase = "execute"
        agent._rag_enabled = False
        agent.doom_loop_threshold = 0
        agent._tool_call_history = collections.deque(maxlen=10)
        agent._pending_correction = None
        agent._tool_hooks_pre = {}
        agent._tool_hooks_post = {}
        agent.state_machine = type("S", (), {"can_transit": lambda self, t: True, "transit": lambda self, t, reason="": t})()
        agent.messages = []
        agent.tool_map = {
            "render": Tool(
                name="render", description="d",
                parameters={"code": {"type": "string"}},
                handler=lambda args: "[render] 已生成图像：\n![x.png](/data/generated/abc.png)",
            ),
        }
        return agent

    def test_render_result_emits_image_event(self):
        agent = self._stub_agent()
        captured = []
        calls = {1: {"id": "t1", "name": "render", "arguments": "{\"code\": \"plt.plot([1])\"}"}}
        agent._append_tool_results(calls, on_image=lambda tcid, urls: captured.append((tcid, urls)))
        assert captured == [("t1", ["/data/generated/abc.png"])]

    def test_non_render_result_no_image_event(self):
        from luna_agent.teaching.tools import Tool

        agent = self._stub_agent()
        agent.tool_map["render"] = Tool(
            name="render", description="d",
            parameters={},
            handler=lambda args: "普通文本结果，无图像",
        )
        captured = []
        calls = {1: {"id": "t1", "name": "render", "arguments": "{}"}}
        agent._append_tool_results(calls, on_image=lambda tcid, urls: captured.append((tcid, urls)))
        assert captured == []


class TestCleanup:
    """TTL 清理：过期删除、超量淘汰最旧、非文件跳过。"""

    def test_ttl_removes_expired(self, tmp_path):
        old = tmp_path / "old.png"
        old.write_bytes(b"x")
        past = time.time() - 48 * 3600
        os.utime(old, (past, past))
        fresh = tmp_path / "new.png"
        fresh.write_bytes(b"y")
        removed = _cleanup_generated(str(tmp_path))
        assert removed == 1
        assert fresh.is_file()

    def test_cap_evicts_oldest(self, tmp_path):
        for i in range(105):
            p = tmp_path / f"f{i:03d}.png"
            p.write_bytes(b"x")
            os.utime(p, (time.time() - (105 - i),) * 2)
        removed = _cleanup_generated(str(tmp_path))
        assert removed >= 5
        assert len(list(tmp_path.iterdir())) == 100

    def test_missing_dir_ok(self, tmp_path):
        assert _cleanup_generated(str(tmp_path / "nope")) == 0


class TestImagePathDegrade:
    """v2.28：image_path 读不到不该连累绘图——有 code 时就该照画不误。"""

    def test_bogus_image_path_still_renders_when_code_present(self, tmp_path):
        root = tmp_path / "proj"
        root.mkdir(parents=True, exist_ok=True)
        gdir = tmp_path / "g"
        result = render_handler({"image_path": "nope.png", "code": "plt.plot([1, 2, 3])"},
                                generated_dir=str(gdir), project_root=str(root))
        assert result.startswith("[render] 已生成图像"), result
        fname = result.split("!")[1].split("]")[0].strip("[]")
        assert (gdir / fname).is_file() and (gdir / fname).stat().st_size > 0

    def test_degrade_warns_that_img_was_not_injected(self, tmp_path):
        root = tmp_path / "proj"
        root.mkdir(parents=True, exist_ok=True)
        result = render_handler({"image_path": "nope.png", "code": "plt.plot([1, 2, 3])"},
                                generated_dir=str(tmp_path / "g"), project_root=str(root))
        assert "未注入 img" in result, "降级后必须告诉模型 img 变量不存在，否则代码里引用 img 会 NameError"


class TestEnvPreflight:
    """启动服务用的解释器直接决定绘图成败——缺依赖要给可执行文案，不能只回裸 ModuleNotFoundError。"""

    def test_missing_dep_gives_actionable_message(self, tmp_path, monkeypatch):
        import luna_agent.teaching.render as render_mod
        monkeypatch.setattr(render_mod, "_missing_plot_deps", lambda: ["matplotlib"])
        result = render_handler({"code": "plt.plot([1, 2, 3])"}, generated_dir=str(tmp_path / "g"))
        assert "matplotlib" in result
        assert "解释器" in result and "安装" in result, f"文案要给出可执行动作：{result}"

    def test_preflight_passes_when_deps_present(self, tmp_path):
        result = render_handler({"code": "plt.plot([1, 2, 3])"}, generated_dir=str(tmp_path / "g"))
        assert result.startswith("[render] 已生成图像")

    def test_preflight_skipped_for_pure_image_display(self, tmp_path, monkeypatch):
        """纯展示图片不需要 matplotlib，不该被依赖检查拦住。"""
        import luna_agent.teaching.render as render_mod
        proj = tmp_path / "proj"
        proj.mkdir(parents=True, exist_ok=True)
        png = proj / "a.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        monkeypatch.setattr(render_mod, "_missing_plot_deps", lambda: ["matplotlib"])
        result = render_handler({"image_path": "a.png"}, generated_dir=str(tmp_path / "g"),
                                project_root=str(proj))
        assert result.startswith("[render] 已展示图片"), result


class TestDunderMessage:
    """dunder 拦截的**文案**要指向真正的修法；判定逻辑一个字不改。"""

    def test_dunder_message_names_the_real_fix(self):
        err = _validate_plot_code("class A(FancyArrowPatch):\n    def __init__(self):\n        super().__init__()\n")
        assert err and "__init__" in err
        assert "class" in err or "FancyArrowPatch" in err, f"文案要指向真修法：{err}"
        assert "文件读写" not in err, f"把 dunder 拦截说成文件/网络操作，模型无从自查：{err}"

    def test_escape_chain_still_blocked(self):
        """安全基线：任何改动都不许放过反射逃逸链。"""
        assert "禁止" in _validate_plot_code("x = (1).__class__.__mro__[1].__subclasses__()")

    def test_safe_calls_still_blocked(self):
        assert "禁止" in _validate_plot_code("open('a.txt')")
        assert "禁止" in _validate_plot_code("plt.savefig('a.png')")
