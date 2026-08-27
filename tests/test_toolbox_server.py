"""教学工具箱 server 端点测试 — analyze-grades / lesson-plan / exam（v2.18）。"""

import asyncio
import io
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.server as server_mod  # noqa: E402

CSV = "姓名,班级,分数\n张三,一班,85\n李四,一班,72\n王五,二班,58\n赵六,二班,90\n"

_FIVE_SECTION_PLAN = (
    "# 一、教学目标\n目标\n\n"
    "# 二、教学重难点\n重点\n\n"
    "# 三、教学过程\n导入\n\n"
    "# 四、作业布置\n作业\n\n"
    "# 五、教学反思\n反思"
)


def _fake_agent(plan_text: str = _FIVE_SECTION_PLAN):
    fake = Mock()
    fake._audit = Mock()
    fake._audit.record = Mock()
    fake.llm = Mock()
    fake.llm.chat = Mock(return_value=plan_text)
    return fake


def _patch_env(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_upload_config", lambda: {"enabled": True})
    monkeypatch.setattr(server_mod, "_uploads_dir", lambda: str(tmp_path / "uploads"))
    (tmp_path / "uploads").mkdir(exist_ok=True)


def test_analyze_grades_endpoint(monkeypatch, tmp_path):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    _patch_env(monkeypatch, tmp_path)
    from starlette.datastructures import UploadFile

    upload = UploadFile(filename="grades.csv", file=io.BytesIO(CSV.encode("utf-8")))
    resp = asyncio.run(server_mod.toolbox_analyze_grades(upload))
    assert resp["ok"] is True
    assert resp["stats"]["n"] == 4
    assert resp["stats"]["avg"] == 76.2
    assert resp["chart_url"].startswith("/data/generated/")
    assert "76.2" in resp["conclusion"]
    assert resp["report_url"].endswith(".md")
    fake._audit.record.assert_called_once()


def test_analyze_grades_bad_file(monkeypatch, tmp_path):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    _patch_env(monkeypatch, tmp_path)
    from starlette.datastructures import UploadFile

    upload = UploadFile(filename="g.txt", file=io.BytesIO("没有分数数据\n只有文字".encode("utf-8")))
    resp = asyncio.run(server_mod.toolbox_analyze_grades(upload))
    assert resp["ok"] is False


def test_lesson_plan_endpoint(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    req = server_mod.LessonPlanRequest(subject="数学", stage="初中", topic="一元二次方程")
    resp = server_mod.toolbox_lesson_plan(req)
    assert resp["ok"] is True
    assert "《一元二次方程》教案" in resp["plan"]
    for s in ("一、教学目标", "二、教学重难点", "三、教学过程", "四、作业布置", "五、教学反思"):
        assert s in resp["plan"]
    fake.llm.chat.assert_called_once()
    fake._audit.record.assert_called_once()


def test_lesson_plan_empty_topic(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.toolbox_lesson_plan(server_mod.LessonPlanRequest(topic="  "))
    assert resp["ok"] is False
    fake.llm.chat.assert_not_called()


def test_lesson_plan_llm_failure(monkeypatch):
    fake = _fake_agent()
    fake.llm.chat = Mock(side_effect=RuntimeError("provider down"))
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.toolbox_lesson_plan(server_mod.LessonPlanRequest(topic="勾股定理"))
    assert resp["ok"] is False
    assert "provider down" in resp["error"]


def test_exam_endpoint(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.toolbox_exam(server_mod.ExamRequest(subject="math", count=2, kind="all"))
    assert resp["ok"] is True
    assert "# 数学试卷" in resp["exam"]
    assert "参考答案与解析" in resp["answer"]
    fake._audit.record.assert_called_once()


def test_exam_endpoint_invalid_subject(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.toolbox_exam(server_mod.ExamRequest(subject="english"))
    assert resp["ok"] is False
    fake._audit.record.assert_not_called()


def test_grade_endpoint_full(monkeypatch, tmp_path):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    _patch_env(monkeypatch, tmp_path)
    uploads = Path(str(tmp_path / "uploads"))
    up_cfg = {"enabled": True}
    from luna_agent.engine.uploads import save_upload

    ok, _, meta = save_upload(str(uploads), "张三.md", "1. A\n2. 对\n3. 3.14\n".encode("utf-8"), up_cfg)
    assert ok
    req = server_mod.GradeRequest(
        answer="1|choice|A\n2|judge|对\n3|blank|3.14|π\n",
        files=[server_mod.GradeFileRef(file_id=meta["file_id"], name="张三.md")],
    )
    resp = server_mod.toolbox_grade(req)
    assert resp["ok"] is True
    assert resp["stats"]["n"] == 1
    assert resp["rows"][0]["score"] == 3
    assert resp["score_url"].endswith(".csv")
    assert resp["report_url"].endswith(".md")
    fake._audit.record.assert_called_once()


def test_grade_endpoint_no_files(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.toolbox_grade(server_mod.GradeRequest(answer="1|choice|A", files=[]))
    assert resp["ok"] is False
    assert "答题卷" in resp["error"]


def test_grade_endpoint_bad_answer(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.toolbox_grade(
        server_mod.GradeRequest(answer="坏格式", files=[server_mod.GradeFileRef(file_id="x", name="a.md")])
    )
    assert resp["ok"] is False
    assert "标准答案" in resp["error"]


def test_upload_sheet_endpoint(monkeypatch, tmp_path):
    """v2.19：批改专用上传不占附件语义、走特权门控与校验链。"""
    from starlette.datastructures import UploadFile

    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    _patch_env(monkeypatch, tmp_path)

    up = UploadFile(filename="张三.md", file=io.BytesIO("1. A\n".encode("utf-8")))
    resp = asyncio.run(server_mod.toolbox_upload_sheet(up))
    assert resp["ok"] is True
    assert resp["file_id"]
    # 重复上传多份不检查数量（批改场景）
    for i in range(5):
        up = UploadFile(filename=f"学生{i}.md", file=io.BytesIO("1. B\n".encode("utf-8")))
        resp = asyncio.run(server_mod.toolbox_upload_sheet(up))
        assert resp["ok"] is True


def test_upload_batch_delete(monkeypatch, tmp_path):
    """v2.24：批量删除端点（一次请求删多个，避免几十个删除请求打满限流）。"""
    from luna_agent.engine.uploads import save_upload

    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    _patch_env(monkeypatch, tmp_path)
    uploads = Path(str(tmp_path / "uploads"))

    fids = []
    for i in range(4):
        ok, _, meta = save_upload(str(uploads), f"附件{i}.md", f"内容{i}".encode("utf-8"), {"enabled": True})
        assert ok
        fids.append(meta["file_id"])
    # 混合一个不存在的 id
    resp = server_mod.upload_batch_delete(server_mod.UploadBatchDeleteRequest(file_ids=[*fids, "deadbeef0000"]))
    assert resp["ok"] is True
    assert resp["deleted"] == 4
    assert resp["failed"] == ["deadbeef0000"]
    fake._audit.record.assert_called_once()


def test_upload_batch_delete_empty(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.upload_batch_delete(server_mod.UploadBatchDeleteRequest(file_ids=[]))
    assert resp["ok"] is False


def test_exam_template_generate_normalizes_100(monkeypatch, tmp_path):
    """v2.27 P0 回归锁：模板出卷端点生成成功路径必须执行 100 分归一化。

    曾因改名 normalize_scores 时缩进错位（调用落入 if not ok: 块内 return 之后、
    不可达），100 分约束静默失效——单测函数本身测不到端点链，本用例在端点层锁定。
    """
    from types import SimpleNamespace

    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    monkeypatch.setattr(server_mod, "_is_privileged", lambda u: True)
    monkeypatch.setattr(server_mod, "_template_orig", lambda fid: (True, "", Path(tmp_path / "t.docx")))
    spec = SimpleNamespace(sections=[
        SimpleNamespace(title="一、选择题", type="choice", score_total=12, count=2),
        SimpleNamespace(title="二、简答题", type="essay", score_total=6, count=1),
    ])
    monkeypatch.setattr(server_mod, "load_spec", lambda path: spec)
    monkeypatch.setattr(server_mod, "collect_materials", lambda up_dir, ids: "教学资料文本")
    data_18 = {"sections": [
        {"title": "一、选择题", "score_total": 12, "questions": [{"question": "q1", "answer": "a1"}]},
        {"title": "二、简答题", "score_total": 6, "questions": [{"question": "q2", "answer": "a2"}]},
    ]}
    monkeypatch.setattr(server_mod, "generate_questions", lambda llm, spec, materials: (True, data_18, ""))
    monkeypatch.setattr(server_mod, "write_exam", Mock())
    monkeypatch.setattr(server_mod, "write_answer", Mock())
    gen = tmp_path / "generated"
    gen.mkdir()
    monkeypatch.setattr(server_mod, "_GENERATED_DIR", gen)

    req = server_mod.ExamTemplateGenerateRequest(template_file_id="t1", material_file_ids=["m1"])
    resp = server_mod.toolbox_exam_template_generate(req)
    assert resp["ok"] is True
    assert resp["total_score"] == 100, "端点生成成功必须归一化到 100 分"
    assert sum(int(s["score_total"]) for s in resp["sections"]) == 100


def test_resources_bg_list(monkeypatch, tmp_path):
    """v2.24：背景图案动态清单端点——列出 resources/bg/ 下 .png（新增图免改前端代码）。"""
    bg_dir = tmp_path / "resources" / "bg"
    bg_dir.mkdir(parents=True)
    (bg_dir / "moon.png").write_bytes(b"x")
    (bg_dir / "森林.png").write_bytes(b"x")
    (bg_dir / "note.txt").write_bytes(b"x")  # 非 png 忽略
    monkeypatch.setattr(server_mod, "_RESOURCES_DIR", tmp_path / "resources")
    resp = server_mod.resources_bg_list()
    assert resp["ok"] is True
    assert resp["backgrounds"] == ["moon", "森林"]


def test_resources_bg_list_missing_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_RESOURCES_DIR", tmp_path / "不存在")
    resp = server_mod.resources_bg_list()
    assert resp["ok"] is True and resp["backgrounds"] == []


def test_toolbox_endpoints_privilege_gate(monkeypatch):
    """审核 P2-1：非特权用户（非 default/非管理员）被门控拒绝，不消耗 LLM/不触碰文件。"""
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    monkeypatch.setattr(server_mod, "_request_user", __import__("contextvars").ContextVar("u", default="learner01"))
    monkeypatch.setattr(server_mod, "_user_store", None)  # 无用户存储 → 非管理员
    # 需确保 _is_privileged 判定为非特权：learner01 且无 user_store
    assert server_mod._is_privileged("learner01") is False

    resp = server_mod.toolbox_exam(server_mod.ExamRequest(subject="math", count=2))
    assert resp["ok"] is False and "仅管理员" in resp["error"]
    resp = server_mod.toolbox_lesson_plan(server_mod.LessonPlanRequest(topic="勾股定理"))
    assert resp["ok"] is False and "仅管理员" in resp["error"]
    resp = server_mod.toolbox_grade(server_mod.GradeRequest(answer="1|choice|A", files=[server_mod.GradeFileRef(file_id="x", name="a.md")]))
    assert resp["ok"] is False and "仅管理员" in resp["error"]
    fake.llm.chat.assert_not_called()


def test_analyze_grades_privilege_gate(monkeypatch):
    """审核 P2-1 补全：analyze-grades（async multipart）同样被门控拒绝，不触文件管道/审计。"""
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    monkeypatch.setattr(server_mod, "_request_user", __import__("contextvars").ContextVar("u", default="learner01"))
    monkeypatch.setattr(server_mod, "_user_store", None)
    from starlette.datastructures import UploadFile

    upload = UploadFile(filename="grades.csv", file=io.BytesIO(CSV.encode("utf-8")))
    resp = asyncio.run(server_mod.toolbox_analyze_grades(upload))
    assert resp["ok"] is False and "仅管理员" in resp["error"]
    fake._audit.record.assert_not_called()


def test_grade_endpoint_answer_file(monkeypatch, tmp_path):
    """标准答案走文件导入（答题卷同款 md 格式 + 类型推导）。"""
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    _patch_env(monkeypatch, tmp_path)
    uploads = Path(str(tmp_path / "uploads"))
    up_cfg = {"enabled": True}
    from luna_agent.engine.uploads import save_upload

    _, _, ans_meta = save_upload(str(uploads), "标准答案.md",
                                 "1. A\n2. 对\n3. 3.14\n".encode("utf-8"), up_cfg)
    _, _, sheet_meta = save_upload(str(uploads), "张三.md",
                                   "1. A\n2. 对\n3. 3.140\n".encode("utf-8"), up_cfg)
    req = server_mod.GradeRequest(
        answer_file_id=ans_meta["file_id"],
        files=[server_mod.GradeFileRef(file_id=sheet_meta["file_id"], name="张三.md")],
    )
    resp = server_mod.toolbox_grade(req)
    assert resp["ok"] is True
    assert resp["rows"][0]["score"] == 3
    assert resp["qmap"]["1"] == "choice"  # 推导生效
