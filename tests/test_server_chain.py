"""教学链路 server 端点测试 — /api/chain 激活/状态/卸载。"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.server as server_mod  # noqa: E402


def _fake_agent():
    fake = Mock()
    fake.tools = []
    fake.set_chain = Mock()
    fake.clear_chain = Mock()
    fake.reset = Mock()
    fake.purge_system_messages = Mock()
    fake.chain_status = Mock(return_value={"id": "test", "name": "测试", "active": True, "current": "s1", "step": "explain"})
    return fake


def _req(**kw):
    r = Mock()
    r.chain = kw.get("chain")
    r.name = kw.get("name")
    return r


def test_activate_chain_by_dict(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.activate_chain(_req(chain={
        "id": "c", "name": "n", "entry": "s1",
        "steps": [{"id": "s1", "step": "explain", "tools": ["read"], "prompt": "讲", "exit": True}],
    }))
    assert resp["ok"] is True
    # 软链路（v2.20）：激活不再 reset（保留对话上下文），仅清旧链路提示 + 装载新链
    fake.reset.assert_not_called()
    fake.clear_chain.assert_called()
    fake.purge_system_messages.assert_called_once()
    assert fake.set_chain.call_count == 1
    chain = fake.set_chain.call_args[0][0]
    assert chain.id == "c" and chain.entry == "s1"
    assert resp["chain"]["active"] is True


def test_activate_chain_invalid_dict(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.activate_chain(_req(chain={"id": "c", "name": "n", "entry": "ghost", "steps": []}))
    assert resp["ok"] is False
    assert "steps" in resp["error"]
    assert fake.set_chain.call_count == 0  # 非法链路不落 agent


def test_activate_chain_by_name(tmp_path, monkeypatch):
    chains_dir = tmp_path / "chains"
    chains_dir.mkdir()
    (chains_dir / "demo.yaml").write_text(
        "id: demo\nname: 演示\nentry: s1\nsteps:\n"
        "  - id: s1\n    step: explain\n    exit: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.activate_chain(_req(name="demo"))
    assert resp["ok"] is True
    assert fake.set_chain.call_count == 1
    assert fake.set_chain.call_args[0][0].id == "demo"


def test_activate_chain_unknown_name(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.activate_chain(_req(name="ghost"))
    assert resp["ok"] is False
    assert fake.set_chain.call_count == 0


def test_chain_status_endpoint(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.chain_status()
    assert resp["ok"] is True
    assert resp["chain"]["current"] == "s1"
    fake.chain_status.assert_called_once()


def test_clear_chain_endpoint(monkeypatch):
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.clear_chain()
    assert resp["ok"] is True
    assert resp["chain"] is None
    fake.clear_chain.assert_called_once()


def test_chain_templates_endpoint_lists_templates(monkeypatch):
    from pathlib import Path

    import luna_agent.server as sm

    root = Path(sm.__file__).resolve().parent
    monkeypatch.setattr(sm, "_runtime_root", lambda: root)
    resp = sm.chain_templates()
    assert resp["ok"] is True
    names = [t["name"] for t in resp["templates"]]
    assert "project-intro" in names
    assert all(t.get("error") is None for t in resp["templates"])  # 模板永不腐化


# 导入样例：必须是**合规链** —— 导入确认现在会跑 teaching/chain_rules.py 的 R1~R4，
# 不合规一律拒绝（这个样例以前缺 s1 的 on_fail，正好踩中 R3，去掉它测试会立刻翻红）。
SAMPLE_YAML = """id: my-drill
name: 我的练习
subject: 数学
entry: s1
steps:
  - id: s1
    step: quiz
    tools: [ask_user, ghost_tool]
    complete_on: tool:ask_user
    on_outcome:
      correct: s2
      wrong: s2
    timeout_s: 60
    on_timeout: s2
    on_fail: s2
    prompt: |-
      出题并等待作答。
  - id: s2
    step: review
    tools: [read]
    prompt: |-
      总结。
    exit: true
"""


def _fake_agent_tools():
    fake = _fake_agent()
    fake.tool_map = {"read": None, "ask_user": None}
    return fake


def _import_req(name="my-drill", yaml=SAMPLE_YAML):
    return server_mod.ChainImportRequest(name=name, yaml=yaml)


def test_chain_templates_merge_user_dir(monkeypatch, tmp_path):
    chains_dir = tmp_path / "chains"
    chains_dir.mkdir()
    (chains_dir / "builtin-demo.yaml").write_text(
        "id: builtin-demo\nname: 内置\nentry: s1\nsteps:\n  - id: s1\n    step: explain\n    exit: true\n",
        encoding="utf-8",
    )
    user_dir = tmp_path / "data" / "chains"
    user_dir.mkdir(parents=True)
    (user_dir / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    (user_dir / "broken.yaml").write_text("id: broken\nname: 坏\nentry: ghost\nsteps: []\n", encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    resp = server_mod.chain_templates()
    assert resp["ok"] is True
    by_name = {t["name"]: t for t in resp["templates"]}
    assert by_name["builtin-demo"]["source"] == "builtin"
    assert by_name["my-drill"]["source"] == "user"
    assert by_name["my-drill"]["id"] == "my-drill"
    assert by_name["broken"]["source"] == "user"
    assert "steps" in by_name["broken"]["error"]  # 解析失败仍列出 + error


def test_chain_template_raw(monkeypatch, tmp_path):
    user_dir = tmp_path / "data" / "chains"
    user_dir.mkdir(parents=True)
    (user_dir / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    resp = server_mod.chain_template_raw("my-drill")
    assert resp["ok"] is True
    assert resp["yaml"] == SAMPLE_YAML
    assert resp["source"] == "user"
    assert server_mod.chain_template_raw("ghost")["ok"] is False


def test_chain_import_preview_valid(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    resp = server_mod.chain_import_preview(_import_req())
    assert resp["ok"] is True
    assert resp["exists"] is False
    assert resp["conflict_builtin"] is False
    p = resp["preview"]
    assert p["entry"] == "s1"
    assert [s["id"] for s in p["steps"]] == ["s1", "s2"]
    assert p["steps"][0]["prompt"] == "出题并等待作答。"
    assert p["steps"][0]["complete_on"] == "tool:ask_user"
    assert p["steps"][0]["on_outcome"] == {"correct": "s2", "wrong": "s2"}
    assert p["missing_tools"] == ["ghost_tool"]
    assert not (tmp_path / "data" / "chains" / "my-drill.yaml").exists()  # 预览不落盘


def test_chain_import_preview_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    assert server_mod.chain_import_preview(_import_req(name="bad/name"))["ok"] is False  # name 白名单
    bad_yaml = "id: x\nname: x\nentry: s1\nsteps: [\n"
    resp = server_mod.chain_import_preview(_import_req(yaml=bad_yaml))
    assert resp["ok"] is False and "YAML" in resp["error"]
    resp = server_mod.chain_import_preview(_import_req(yaml="id: x\nname: x\nentry: ghost\nsteps: []\n"))
    assert resp["ok"] is False and "steps" in resp["error"]
    resp = server_mod.chain_import_preview(_import_req(name="other-name"))
    assert resp["ok"] is False and "不一致" in resp["error"]  # id 必须与 name 一致


def test_chain_import_preview_conflicts(monkeypatch, tmp_path):
    builtin = tmp_path / "chains"
    builtin.mkdir()
    (builtin / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    user_dir = tmp_path / "data" / "chains"
    user_dir.mkdir(parents=True)
    (user_dir / "mine.yaml").write_text(SAMPLE_YAML.replace("my-drill", "mine"), encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    resp = server_mod.chain_import_preview(_import_req())
    assert resp["ok"] is True and resp["conflict_builtin"] is True
    resp = server_mod.chain_import_preview(_import_req(name="mine", yaml=SAMPLE_YAML.replace("my-drill", "mine")))
    assert resp["ok"] is True and resp["exists"] is True


def test_chain_import_confirm_writes_file(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    resp = server_mod.chain_import_confirm(_import_req())
    assert resp["ok"] is True and resp["name"] == "my-drill"
    written = tmp_path / "data" / "chains" / "my-drill.yaml"
    assert written.exists()
    assert written.read_text(encoding="utf-8") == SAMPLE_YAML


def test_chain_import_confirm_revalidates(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    resp = server_mod.chain_import_confirm(_import_req(yaml="id: x\nname: x\nentry: ghost\nsteps: []\n"))
    assert resp["ok"] is False
    assert not (tmp_path / "data" / "chains" / "x.yaml").exists()  # 二次校验失败不落盘


def test_chain_import_confirm_builtin_conflict(monkeypatch, tmp_path):
    builtin = tmp_path / "chains"
    builtin.mkdir()
    (builtin / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    resp = server_mod.chain_import_confirm(_import_req())
    assert resp["ok"] is False and "内置" in resp["error"]


def test_chain_import_confirm_privilege(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent_tools())
    tok = server_mod._request_user.set("student")
    try:
        resp = server_mod.chain_import_confirm(_import_req())
        assert resp["ok"] is False and "管理员" in resp["error"]
    finally:
        server_mod._request_user.reset(tok)
    assert not (tmp_path / "data" / "chains" / "my-drill.yaml").exists()


def test_chain_template_delete(monkeypatch, tmp_path):
    builtin = tmp_path / "chains"
    builtin.mkdir()
    (builtin / "builtin-demo.yaml").write_text(
        "id: builtin-demo\nname: 内置\nentry: s1\nsteps:\n  - id: s1\n    step: explain\n    exit: true\n",
        encoding="utf-8",
    )
    user_dir = tmp_path / "data" / "chains"
    user_dir.mkdir(parents=True)
    (user_dir / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    assert server_mod.chain_template_delete("builtin-demo")["ok"] is False  # 内置只读
    assert server_mod.chain_template_delete("ghost")["ok"] is False
    assert server_mod.chain_template_delete("my-drill")["ok"] is True
    assert not (user_dir / "my-drill.yaml").exists()


def test_activate_chain_by_user_template(monkeypatch, tmp_path):
    user_dir = tmp_path / "data" / "chains"
    user_dir.mkdir(parents=True)
    (user_dir / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.activate_chain(_req(name="my-drill"))
    assert resp["ok"] is True
    assert fake.set_chain.call_args[0][0].id == "my-drill"


def test_chain_template_raw_blocks_traversal(monkeypatch, tmp_path):
    """路径穿越防护（2026-08-18 安全评审）：name 白名单在 _chain_yaml_path 入口统一拦截。"""
    (tmp_path / "config.yaml").write_text("secret: x", encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    resp = server_mod.chain_template_raw("../config")
    assert resp["ok"] is False and "不存在" in resp["error"]
    resp = server_mod.chain_template_raw("..%2Fconfig")
    assert resp["ok"] is False
    resp = server_mod.chain_template_raw("a/b")
    assert resp["ok"] is False
    resp = server_mod.chain_template_raw("..")
    assert resp["ok"] is False


def test_activate_chain_name_traversal_blocked(monkeypatch, tmp_path):
    (tmp_path / "config.yaml").write_text("secret: x", encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    fake = _fake_agent()
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.activate_chain(_req(name="../config"))
    assert resp["ok"] is False
    assert fake.set_chain.call_count == 0
    assert fake.reset.call_count == 0  # 校验失败不得动上下文


def test_chain_template_delete_traversal_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    resp = server_mod.chain_template_delete("../config")
    assert resp["ok"] is False and "非法" in resp["error"]


def test_chain_template_raw_blocks_backslash_variants(monkeypatch, tmp_path):
    """Windows 平台变体（2026-08-18 安全评审）：反斜杠同样不在 name 白名单内。"""
    (tmp_path / "config.yaml").write_text("secret: x", encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    for bad in ("..\\config", "a\\..\\config", "..\\..\\config"):
        resp = server_mod.chain_template_raw(bad)
        assert resp["ok"] is False, bad
        assert "secret" not in resp.get("yaml", ""), bad


def test_chain_template_raw_http_encoded_traversal(monkeypatch, tmp_path):
    """HTTP 集成（2026-08-18 安全评审）：Starlette 对路径参数 percent-decode 后入 handler，
    编码穿越变体必须在解码后仍被白名单拦截，不得读到任意 .yaml 内容。"""
    import json

    from fastapi.testclient import TestClient

    (tmp_path / "config.yaml").write_text("secret: x", encoding="utf-8")
    user_dir = tmp_path / "data" / "chains"
    user_dir.mkdir(parents=True)
    (user_dir / "my-drill.yaml").write_text(SAMPLE_YAML, encoding="utf-8")
    monkeypatch.setattr(server_mod, "_runtime_root", lambda: tmp_path)
    client = TestClient(server_mod.app)
    try:
        # 正对照：合法模板名经路由解码后正常返回
        ok_resp = client.get("/api/chain/templates/my-drill")
        assert ok_resp.status_code == 200 and ok_resp.json()["ok"] is True
        # 正斜杠编码变体：解码后含 / → 破坏 {name} 段匹配，路由层 404 拒绝
        for payload in ("..%2Fconfig", "%2e%2e%2fconfig"):
            r = client.get(f"/api/chain/templates/{payload}")
            assert r.status_code == 404, payload
        # 反斜杠变体：反斜杠非 URL 路径分隔符 → 路由放行直落 handler，
        # 必须由 name 白名单拦截（Windows 上 \ 是真实路径分隔符，可达穿越）
        for payload in ("..%5Cconfig", "%2e%2e%5cconfig", "..%5c..%5cconfig"):
            r = client.get(f"/api/chain/templates/{payload}")
            assert r.status_code == 200, payload
            body = r.json()
            assert body["ok"] is False, f"{payload} 未被拦截"
            assert "secret" not in json.dumps(body, ensure_ascii=False), payload
        # 字面 / 破坏 {name} 段匹配 → 路由层 404，不落 handler
        r = client.get("/api/chain/templates/../config")
        assert r.status_code == 404
    finally:
        client.close()
