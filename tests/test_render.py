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

class TestLayerStackPrimitive:
    """分层架构图原语：标题与正文按构造不重叠（v2.30）。

    真实事故：2026-09-14 08:31 用户要「项目智能体架构图」，模型手算排版——
    标题写 y+H-0.4、正文 va="bottom" 锚在 y+0.28H 且 linespacing=2.2，
    正文整块向上长进标题带，实测 5 层标题 **5/5** 压住正文（垂直重叠 0.25-0.32 单位）。
    本组用例把「不重叠」变成可测的**几何不变量**，并留一份手算排版的**反证**，
    确保测量装置本身能分辨好坏（不是空转断言）。
    """

    LAYERS = [
        ("① 入口层 Entry", ["cli.py 终端对话   ｜   server.py FastAPI + SSE 流式",
                            "frontend/ React 18 + Vite + TS  →  Web UI"], "#dce9fb", "#2f5b9e"),
        ("② 教学应用层 teaching/", ["TeachingAgent ｜ persona 导师注册表 ｜ 教学工具工厂",
                                    "三层记忆 learner_store ｜ 分科 math·chinese·english·code·render",
                                    "教师工具箱 grader / exam_template / lesson_plan"], "#dff2e3", "#2e7d4f"),
        ("③ 引擎层 engine/（领域无关·零教学词）",
         ["AgentCore 主循环 ｜ orchestration 链路编排 ｜ tools 框架",
          "llm 7 provider + ollama ｜ rag BM25+BGE+RRF ｜ safety/path_scope",
          "snapshot 回滚 ｜ auth·db·meter·audit·events"], "#e6e0f5", "#5b4a94"),
        ("④ Prompt 体系 prompts/", ["system.md 教学总纲 ｜ personas/ 六导师 Manifest",
                                    "phases.md 双阶段 ｜ skills/ 30 个教法"], "#fde8d0", "#b5651d"),
        ("⑤ 数据与配置", ["config.yaml ｜ RAG/ 知识库 ｜ chains/ 链路模板",
                          "memory/ 双层记忆 ｜ data/ 上传与产物"], "#e8e8ea", "#555555"),
    ]

    # 手算版：与真实事故代码（sessions 消息[20]）同款排版数学
    HAND = '''
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch
fig, ax = plt.subplots(figsize=(11, 13))
ax.set_xlim(0, 12)
ax.set_ylim(0, 15)
ax.axis("off")
X0, W, H = 0.8, 10.0, 1.85
CX = X0 + W / 2
rows = "TeachingAgent ｜ persona 导师注册表 ｜ 教学工具工厂\\n三层记忆 learner_store ｜ 分科 math·chinese·english·code·render\\n教师工具箱 grader / exam_template / lesson_plan"
ax.add_patch(FancyBboxPatch((X0, 9.45), W, H, boxstyle="round,pad=0,rounding_size=0.15"))
ax.text(CX, 9.45 + H - 0.4, "② 教学应用层 teaching/", ha="center", va="center",
        fontsize=13.5, fontweight="bold")
ax.text(X0 + 0.35, 9.45 + H * 0.28, rows, ha="left", va="bottom", fontsize=10.5,
        linespacing=2.2)
'''

    def _exec(self, code):
        """在进程内跑绘图代码（render_handler 走子进程，测不到 artist，故此处直跑）。"""
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        from luna_agent.teaching.render import _LAYER_HELPER_SRC

        plt.close("all")
        ns = {"__name__": "plot_probe"}
        exec(
            "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
            # 字体必须与生产包装模板一致：换字体就会换文字宽度，几何断言随之失真
            "plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei',"
            " 'Noto Sans CJK SC', 'WenQuanYi Micro Hei', 'PingFang SC',"
            " 'Arial Unicode MS', 'DejaVu Sans']\n"
            "plt.rcParams['axes.unicode_minus'] = False\n"
            "import numpy as np\n" + _LAYER_HELPER_SRC + "\n" + code,
            ns,
        )
        return plt.gcf(), ns

    def _texts(self, fig, ax):
        """所有可见文字的 (文本, 数据坐标 bbox)。"""
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        inv = ax.transData.inverted()
        out = []
        for t in ax.texts:
            if not t.get_text().strip():
                continue
            bb = t.get_window_extent(renderer=rend)
            (x0, y0), (x1, y1) = inv.transform([[bb.x0, bb.y0], [bb.x1, bb.y1]])
            out.append((t.get_text(), (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))))
        return out

    @staticmethod
    def _overlaps(items):
        hits = []
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1) = items[i][1], items[j][1]
                ox = min(ax1, bx1) - max(ax0, bx0)
                oy = min(ay1, by1) - max(ay0, by0)
                if ox > 0 and oy > 0:
                    hits.append((items[i][0], items[j][0], ox, oy))
        return hits

    def _layer_code(self):
        spec = ",\n    ".join(
            "(" + repr(t) + ", [" + ", ".join(repr(r) for r in rws) + "], "
            + repr(f) + ", " + repr(e) + ")"
            for t, rws, f, e in self.LAYERS)
        return (
            "fig, ax = plt.subplots(figsize=(11, 13))\n"
            "boxes = layer_stack(ax, [\n    " + spec + ",\n], "
            "arrow_labels=['CLI 参数 / HTTP + SSE', 'chat() 调用', '装配注入', '配置 / 知识库'], "
            "width_pt=760.0)\n"
        )

    # ---- 模板契约 ----

    def test_helper_source_is_safe_for_template_format(self):
        """原语源码要拼进渲染模板过 .format()，出现花括号会把模板打崩。"""
        from luna_agent.teaching.render import _LAYER_HELPER_SRC

        assert "{" not in _LAYER_HELPER_SRC and "}" not in _LAYER_HELPER_SRC

    # ---- 核心不变量 ----

    def test_five_layers_have_no_text_overlap(self):
        fig, ns = self._exec(self._layer_code())
        hits = self._overlaps(self._texts(fig, ns["ax"]))
        assert not hits, "标题/正文重叠：\n" + "\n".join(
            f"  {a[:24]!r} ⨯ {b[:24]!r}  {ox:.2f}×{oy:.2f}" for a, b, ox, oy in hits)

    def test_each_layer_text_sits_inside_its_own_box(self):
        fig, ns = self._exec(self._layer_code())
        got = dict(self._texts(fig, ns["ax"]))
        for idx, (title, rows, _, _) in enumerate(self.LAYERS):
            bx, by, bw, bh = ns["boxes"][idx]
            for label in [title] + list(rows):
                x0, y0, x1, y1 = got[label]
                assert bx - 0.01 <= x0 and x1 <= bx + bw + 0.01, f"{label!r} 横向出框"
                assert by - 0.01 <= y0 and y1 <= by + bh + 0.01, f"{label!r} 纵向出框"

    def test_text_never_leaves_the_canvas(self):
        """画布必须按内容算出来——否则长标题会被裁掉半截。"""
        fig, ns = self._exec(self._layer_code())
        x_lo, x_hi = ns["ax"].get_xlim()
        y_lo, y_hi = ns["ax"].get_ylim()
        for txt, (x0, y0, x1, y1) in self._texts(fig, ns["ax"]):
            assert x_lo - 0.01 <= x0 and x1 <= x_hi + 0.01, f"{txt!r} 越出画布横向"
            assert y_lo - 0.01 <= y0 and y1 <= y_hi + 0.01, f"{txt!r} 越出画布纵向"

    # ---- 结构与返回值 ----

    def test_boxes_are_returned_top_to_bottom(self):
        fig, ns = self._exec(self._layer_code())
        tops = [y + h for _, y, _, h in ns["boxes"]]
        assert len(tops) == len(self.LAYERS)
        assert tops == sorted(tops, reverse=True), "返回顺序必须是自上而下"

    def test_more_rows_get_a_taller_box(self):
        """框高必须由行数算出：3 行的层要比 2 行的层高。"""
        fig, ns = self._exec(self._layer_code())
        heights = [h for _, _, _, h in ns["boxes"]]
        assert heights[1] > heights[0], "3 行层的框没有比 2 行层高"
        assert abs(heights[0] - heights[3]) < 1e-6, "行数相同的层高应一致"

    def test_rows_keep_reading_order(self):
        """第 0 行在最上——行序反了读起来就是错的（本原语初版就踩过）。"""
        fig, ns = self._exec(self._layer_code())
        got = dict(self._texts(fig, ns["ax"]))
        rows = self.LAYERS[1][1]
        ys = [got[r][3] for r in rows]
        assert ys == sorted(ys, reverse=True), f"正文行序反了: {ys}"

    def test_arrow_labels_land_between_layers(self):
        fig, ns = self._exec(self._layer_code())
        got = dict(self._texts(fig, ns["ax"]))
        gap_low = ns["boxes"][1][1] + ns["boxes"][1][3]
        gap_high = ns["boxes"][0][1]
        y0, y1 = got["CLI 参数 / HTTP + SSE"][1], got["CLI 参数 / HTTP + SSE"][3]
        assert gap_low <= y0 and y1 <= gap_high, "箭头标签没落在两层之间的空隙"

    # ---- 反证：测量装置必须能分辨好坏 ----

    def test_hand_computed_layout_still_overlaps(self):
        """手算排版（真实事故同款数学）必须被测出重叠——否则上面的断言是空转。"""
        fig, ns = self._exec(self.HAND)
        hits = self._overlaps(self._texts(fig, ns["ax"]))
        assert hits, "手算排版竟测不出重叠，说明测量装置失效"
        assert any(a.startswith("②") for a, _, _, _ in hits), f"重叠的不是标题与正文: {hits}"


class TestRenderSourceIsKept:
    """出图时把绘图源码落在 PNG 旁（v2.30）。

    两次绘图事故都取不到当时的代码——会话是滚动 autosave（事后被新会话覆盖），
    日志只记 edit/run/memory_save。没有代码就无法回放、无法照原样改，只能重画。
    """

    CODE = "import matplotlib.pyplot as plt\nplt.plot([3, 1, 2])\nplt.title('probe')\n"

    def test_source_saved_next_to_png(self, tmp_path):
        gdir = tmp_path / "g"
        result = render_handler({"code": self.CODE}, generated_dir=str(gdir))
        assert result.startswith("[render] 已生成图像"), result
        pngs = sorted(gdir.glob("*.png"))
        assert len(pngs) == 1, sorted(x.name for x in gdir.iterdir())
        src = pngs[0].with_suffix(".py")
        assert src.is_file(), f"PNG 旁没有源码文件：{sorted(x.name for x in gdir.iterdir())}"
        # render_handler 会 strip 代码，落档的是**实际被执行**的那份（去掉首尾空行）
        assert src.read_text(encoding="utf-8") == self.CODE.strip(), "落档的源码与执行的不一致"

    def test_relative_generated_dir_is_absolutized(self, tmp_path, monkeypatch):
        """子进程 cwd 是临时目录：相对产物目录必须绝对化，否则报没头没尾的 FileNotFoundError。"""
        monkeypatch.chdir(tmp_path)
        result = render_handler({"code": self.CODE}, generated_dir="out")
        assert result.startswith("[render] 已生成图像"), result
        assert list((tmp_path / "out").glob("*.png")), "相对产物目录下没有图"

    def test_no_source_file_for_pure_image_display(self, tmp_path):
        """纯展示图片（只有 image_path）不该落空源码。"""
        proj = tmp_path / "proj"
        proj.mkdir()
        (proj / "a.png").write_bytes(
            bytes([137, 80, 78, 71, 13, 10, 26, 10]) + b"0" * 64)
        gdir = tmp_path / "g"
        result = render_handler({"image_path": "a.png"}, generated_dir=str(gdir),
                                project_root=str(proj))
        assert result.startswith("[render] 已展示图片"), result
        assert list(gdir.glob("*.py")) == [], "纯展示路径不该产生源码文件"
