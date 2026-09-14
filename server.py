"""GleamLM 露娜智能体 — Web 服务（FastAPI + SSE 流式）。

用法:
  python luna_agent/server.py --port 8000
  python luna_agent/server.py --provider qwen --model qwen-plus

前端: frontend/（React 18 + Vite 构建产物 frontend/dist），通过 SSE 接收流式响应。
"""

import argparse
import asyncio
import contextvars
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from luna_agent.teaching.agent import TeachingAgent
from luna_agent.teaching.chain_rules import validate_chain
from luna_agent.engine.auth import (
    AuthModeError,
    RateLimiter,
    TokenSigner,
    check_password,
    hash_password,
    resolve_auth_mode,
    verify_password_hash,
)
from luna_agent.teaching.user_store import UserStore
from luna_agent.engine.orchestration import Chain, ChainError, load_chain_yaml, parse_chain
from luna_agent.teaching.config import load_config
from luna_agent.engine.llm import LLMClient, LLMConfig
from luna_agent.engine.messages import content_text
from luna_agent.engine.uploads import (
    build_attachment_block,
    delete_upload,
    image_data_url,
    list_uploads,
    save_upload,
    upload_meta,
    upload_orig_path,
    upload_text_path,
    IMAGE_EXTS,
)
from luna_agent.teaching.grade_analysis import (
    build_report,
    compute_stats,
    conclude,
    parse_grade_table,
    render_grade_chart,
)
from luna_agent.teaching.lesson_plan import build_plan_prompt, wrap_lesson_plan
from luna_agent.teaching.exam_builder import build_exam
from luna_agent.teaching.exam_template import (
    collect_materials, generate_questions, load_spec, normalize_scores, write_answer, write_exam,
)
from luna_agent.teaching.lesson_plan_template import (
    collect_plan_materials, generate_plan, generate_plan_free, load_plan_spec,
    write_plan_docx, write_plan_free_docx,
)
from luna_agent.teaching.grader import (
    build_grade_report,
    build_scores_csv,
    grade_sheets,
    parse_answer_sheet,
    parse_standard,
)
from luna_agent.teaching.ai_grading import BATCH_SIZE, grade_essay_batch

logger = logging.getLogger(__name__)

app = FastAPI(title="GleamLM 露娜智能体")
_config_path: str | None = None
_base_overrides: dict = {}
_ollama_enabled = False  # 本地 Ollama 是否在 Web 界面可选（跑本地模型很占资源，默认关）
# 本地 Ollama 已安装模型枚举缓存（v2.28）：ollama list 经 HTTP /api/tags 动态获取，
# 模型列表变化不频繁，TTL 缓存避免每次 /api/settings 都探测本地服务
_ollama_models_cache: list[tuple[str, str]] = []
_ollama_models_cache_at = 0.0
_OLLAMA_MODELS_TTL = 30.0
# 多学员（2026-08-16，ADR #19）：agent 池按 user_id 分实例；请求用户经 contextvar 传递
# _agents_lock 防并发懒建竞态（同用户两请求同时 get_agent → 双实例分裂，2026-08-16 修复）
_agents: dict[str, TeachingAgent] = {}
_agents_lock = threading.Lock()
_AGENT_POOL_MAX = 20
_request_user: contextvars.ContextVar[str] = contextvars.ContextVar("luna_user_id", default="default")
_user_store: UserStore | None = None
_project_root: str | None = None

# ── 认证（v2.9）：密码登录 + HMAC token；三态 auto/true/false ──────────
_auth_mode = "disabled"  # enabled / disabled
_auth_password = ""  # 环境变量明文（启动时读入内存，不落盘）
_stored_password_hash = ""  # auth_secret.json 的 PBKDF2 hash（运行时改密码落盘）
_auth_signer: TokenSigner | None = None
_auth_token_ttl = 86400
# ── 安全加固（v2.9）：速率限制 + CSP ───────────────────────────────────
_rate_limiter = RateLimiter(60)
_csp = ""


def _runtime_root() -> Path:
    """实例级数据根：auth_users.json 跟随 --project-root（隔离实例账号表不串台，
    2026-08-16 事故修复）；缺省（None）时即脚本目录 = 包根，与旧行为一致。"""
    return Path(_project_root or Path(__file__).resolve().parent)


def _is_privileged(uid: str) -> bool:
    """default（单密码/认证关闭的默认档案）+ 管理员可查看全量计量与审计。"""
    return uid == "default" or bool(_user_store is not None and _user_store.is_admin(uid))


def _auth_secret_path() -> Path:
    return Path(__file__).resolve().parent / "auth_secret.json"

# 命令审批：run 工具命中「可审批」命令时，worker 线程发 SSE confirm 事件并阻塞，
# 前端弹窗后 POST /api/confirm 解锁。单用户场景，全局一份。
_pending_confirms: dict[str, dict] = {}
# 交互式提问：ask_user 工具调用时 worker 线程发 SSE ask 事件并阻塞，
# 前端弹卡后 POST /api/answer 解锁。单用户场景，全局一份。
_pending_asks: dict[str, dict] = {}
# 流队列绑定到 worker 线程（threading.local）：并发多个 /api/chat 请求时，
# 各 worker 线程的 confirm/ask 回调只推入自己请求的流，互不覆盖。
_stream_tls = threading.local()
_approve_timeout = 120.0
# 级联拒绝（v2.11）：每个 /api/chat 请求一个"拒绝组"——用户拒绝一次审批后，
# 该请求内后续 confirm 直接拒绝、ask 直接跳过，不再连环弹窗。
_request_groups: dict[str, dict] = {}
# 每用户活跃聊天流（2026-08-18 卡住修复）：uid → (gid, cancel_event)。
# 同用户新消息到达 = 旧流被放弃 → 立即解锁旧流 pending confirm/ask + 置旧 cancel。
_user_active: dict[str, tuple[str, threading.Event]] = {}

class ChatRequest(BaseModel):
    message: str
    attachments: list[str] = []  # 附件 file_id 列表（v2.13：注入提取文本，read_upload 读全文）


class PhaseRequest(BaseModel):
    phase: str  # plan | execute


class ModeRequest(BaseModel):
    mode: str  # teaching | casual（会话模式：是否写入学习库）


class StyleRequest(BaseModel):
    style: str  # luna | artemis | ishtar | aurora | ostara


class RagRequest(BaseModel):
    enabled: bool


class ToolsRequest(BaseModel):
    enabled: bool


class KeyRequest(BaseModel):
    api_key: str


class ProjectRequest(BaseModel):
    path: str


class ChainRequest(BaseModel):
    """教学链路激活请求（v2.16 底座）：chain = 链路表 dict；name = 从 chains/{name}.yaml 加载。"""
    chain: dict | None = None
    name: str | None = None


class ChainImportRequest(BaseModel):
    """链路表导入（v2.16）：name = 模板名（文件名 stem，要求与 id 一致）；yaml = 链路表原文。"""
    name: str
    yaml: str


class SaveSessionRequest(BaseModel):
    title: str = ""


class LoginRequest(BaseModel):
    username: str = ""
    password: str


class RegisterRequest(BaseModel):
    username: str
    password: str


class UserCreateRequest(BaseModel):
    username: str
    password: str


class UserPasswordRequest(BaseModel):
    new_password: str


class PasswordRequest(BaseModel):
    old_password: str = ""
    new_password: str = ""


class ModelRequest(BaseModel):
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    context_tokens: int | None = None


class OllamaRequest(BaseModel):
    enabled: bool


def get_agent() -> TeachingAgent:
    """按当前请求用户（登录 token → user_id）从 agent 池取实例；缺省 default。

    agent 池（2026-08-16，ADR #19 多学员）：每 user_id 一个完整 TeachingAgent
    （档案/会话/记忆互不干扰）；未登录或认证关闭时 user_id="default"。
    懒建走锁 + 双重检查——同用户并发首请求只建一个实例（否则消息落在两个实例上，
    档案/会话分裂）。
    """
    uid = _request_user.get()
    agent = _agents.get(uid)
    if agent is None:
        with _agents_lock:
            agent = _agents.get(uid)  # 双重检查：锁内可能有别的请求已建好
            if agent is None:
                if len(_agents) >= _AGENT_POOL_MAX:
                    raise HTTPException(status_code=503, detail=f"学员数已达上限（{_AGENT_POOL_MAX}）")
                agent = _build_agent(
                    project_root=_project_root,
                    phase="plan",
                    style=None,
                    api_key=None,
                    fresh=False,
                    user_id=uid,
                )
                _agents[uid] = agent
    return agent


# ── 文件上传（v2.13）：附件注入对话，read_upload 读全文 ──────────────────


def _upload_config() -> dict:
    cfg = load_config(_config_path, overrides=_base_overrides or None)
    return cfg.get("upload").to_dict()


def _uploads_dir() -> Path:
    rel = str(_upload_config().get("dir", "data/uploads"))
    p = Path(rel)
    return p if p.is_absolute() else Path(__file__).resolve().parent / p


def _compose_attachment_message(attachments: list[str], message: str) -> tuple[bool, str, list[str], str]:
    """附件注入：(ok, 文本消息, 图片 data-URL 列表, 错误信息)。

    v2.24 视觉模型：文本类附件照旧拼标记块注入正文；图片附件转为 base64 data URL，
    单独返回由 agent.chat(images=...) 组装成 user 消息的 image_url part（DeepSeek 限制
    图片只能放 user 消息，系统/助手消息保持纯文本）。
    """
    up_cfg = _upload_config()
    if not attachments:
        return True, message, [], ""
    max_count = int(up_cfg.get("max_count", 3))
    if len(attachments) > max_count:
        return False, message, [], f"附件数量超过上限（最多 {max_count} 个）"
    text_blocks: list[str] = []
    image_urls: list[str] = []
    up_dir = str(_uploads_dir())
    for fid in attachments:
        meta = upload_meta(up_dir, fid) or {}
        if meta.get("ext") in IMAGE_EXTS:
            url = image_data_url(up_dir, fid)
            if url:
                image_urls.append(url)
            else:
                text_blocks.append(f"[附件 {fid}]（图片读取失败或超出大小上限）")
        else:
            text_blocks.append(
                build_attachment_block(up_dir, fid, int(up_cfg.get("max_excerpt_chars", 2000)))
            )
    composed = ("\n\n".join(text_blocks) + "\n\n" + message).strip() if text_blocks else message
    return True, composed, image_urls, ""


# ── 安全中间件（v2.9）：速率限制 → token 认证 → CSP 头 ─────────────────

_AUTH_WHITELIST = {"/", "/api/login", "/api/register"}
# 批量上传豁免限流：试卷批改一次上传几十份，120/min 配额会被瞬间打满（429 静默丢文件）；
# 端点本身有特权门控，防滥用。2026-08-21 实测「几十人试卷只成功 4 人」根因。
_RATE_LIMIT_WHITELIST = {"/api/toolbox/upload-sheet"}


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.url.path
    ip = request.client.host if request.client else "unknown"
    uid: str | None = None

    # 1. 认证（先于限流，v2.17：限流 key 升级为「用户」维度——同 IP 的
    #    多用户/多标签页不再共享每分钟配额，学员间互不挤占）
    if _auth_mode == "enabled" and path.startswith("/api/") and path not in _AUTH_WHITELIST:
        header = request.headers.get("authorization", "")
        token = header[7:] if header.startswith("Bearer ") else ""
        uid = _auth_signer.verify_user(token) if _auth_signer else None
        # v2.14：账号删除即吊销——token 验签通过但用户已不存在（管理员删学员）时拒绝
        if uid is not None and _user_store is not None and uid != "default" and not _user_store.has_user(uid):
            uid = None
        _request_user.set(uid or "default")
        if uid is None:
            # 匿名/失效 token：按 IP 限流后 401（防爆破；正常用户不受拖累）
            if not _rate_limiter.allow(ip):
                return JSONResponse({"ok": False, "error": "请求过于频繁，请稍后再试"}, status_code=429)
            return JSONResponse({"ok": False, "error": "未认证或登录已过期"}, status_code=401)
    else:
        _request_user.set("default")

    # 2. 速率限制（仅 API；key：已认证用户 → uid，匿名/白名单 → IP）
    if path.startswith("/api/") and path not in _RATE_LIMIT_WHITELIST:
        key = uid or ip
        if not _rate_limiter.allow(key):
            return JSONResponse({"ok": False, "error": "请求过于频繁，请稍后再试"}, status_code=429)

    response = await call_next(request)

    # 3. CSP 安全头（所有响应）
    if _csp:
        response.headers.setdefault("Content-Security-Policy", _csp)
    return response


@app.post("/api/login")
def login(req: LoginRequest) -> dict:
    """用户名+密码登录 → 签发 HMAC token（带 uid）。认证关闭时直接放行。

    兼容旧单密码流程：username 为空且旧密码匹配 → uid="default"。
    """
    if _auth_mode != "enabled":
        return {"ok": True, "token": None, "auth": "disabled"}
    uid = None
    if _user_store and req.username.strip() and _user_store.verify(req.username.strip(), req.password):
        uid = req.username.strip()
    elif not req.username.strip() and _verify_password(req.password):
        uid = "default"  # 旧单密码流程兼容
    if uid is None:
        return JSONResponse({"ok": False, "error": "用户名或密码错误"}, status_code=401)
    return {"ok": True, "token": _auth_signer.issue(_auth_token_ttl, user_id=uid), "auth": "enabled", "username": uid}


@app.post("/api/register")
def register(req: RegisterRequest) -> dict:
    """注册：首个用户 = 管理员（启用认证）；后续注册需管理员 token。

    权限判定与写入在 UserStore.register_user 的锁内原子完成，
    并发注册不会产生双管理员（TOCTOU 修复）。
    """
    global _auth_mode, _auth_signer
    if _user_store is None:
        return JSONResponse({"ok": False, "error": "用户存储未初始化"}, status_code=500)
    # 已有管理员 → 以当前 token 身份为 registrar（锁内校验是否管理员）；
    # 尚无管理员 → registrar=None 走「首个注册 = 管理员」路径（锁内判定）
    uid = _request_user.get() or "default"
    registrar = uid if _user_store.has_admin() else None
    ok, result = _user_store.register_user(req.username, req.password, registrar=registrar)
    if not ok:
        return JSONResponse({"ok": False, "error": result}, status_code=400)
    if _auth_mode != "enabled" or _auth_signer is None:
        # 首个用户注册即启用认证；signer 以管理员密码 hash 派生
        admin = _user_store.admin_username()
        data = _user_store.load_raw()
        _auth_signer = TokenSigner(data["users"][admin]["hash"])
        _auth_mode = "enabled"
    return {"ok": True, "username": result, "is_admin": _user_store.is_admin(result)}


@app.get("/api/users")
def list_users() -> dict:
    """学员列表（管理员）。"""
    if _user_store is None:
        return {"users": [], "admin": "", "is_admin": False}
    uid = _request_user.get()
    if not _user_store.is_admin(uid):
        return JSONResponse({"ok": False, "error": "仅管理员可查看学员列表"}, status_code=403)
    return {"users": _user_store.list_users(), "admin": _user_store.admin_username(), "is_admin": True}


@app.post("/api/users")
def create_user(req: UserCreateRequest) -> dict:
    """管理员创建学员。"""
    if _user_store is None or not _user_store.is_admin(_request_user.get()):
        return JSONResponse({"ok": False, "error": "仅管理员可创建学员"}, status_code=403)
    ok, result = _user_store.create_user(req.username, req.password)
    if not ok:
        return JSONResponse({"ok": False, "error": result}, status_code=400)
    return {"ok": True, "username": result}


@app.post("/api/users/{username}/password")
def reset_user_password(username: str, req: UserPasswordRequest) -> dict:
    """重置密码（管理员，或用户本人）。"""
    if _user_store is None:
        return JSONResponse({"ok": False, "error": "用户存储未初始化"}, status_code=500)
    uid = _request_user.get()
    if not (_user_store.is_admin(uid) or uid == username):
        return JSONResponse({"ok": False, "error": "无权操作"}, status_code=403)
    ok, result = _user_store.set_password(username, req.new_password)
    if not ok:
        return JSONResponse({"ok": False, "error": result}, status_code=400)
    if username == _user_store.admin_username():
        global _auth_signer
        data = _user_store.load_raw()
        _auth_signer = TokenSigner(data["users"][username]["hash"])
    return {"ok": True, "username": result}


@app.delete("/api/users/{username}")
def delete_user(username: str, purge: int = 0) -> dict:
    """删除学员（仅管理员）。purge=1 时连同学情档案彻底清除（v2.14）。

    账号与档案分离：仅删账号时档案保留，同名重注册即恢复学情；
    无论 purge 与否都释放 agent 池条目（账号已不可登录）。
    档案根 = 包根（LearnerStore 落盘 agent_root，与学员切换过的 project_root 无关——
    曾误用 project_root 导致切换过项目的学员档案静默残留，2026-08-16 修复）。
    """
    if _user_store is None:
        return JSONResponse({"ok": False, "error": "用户存储未初始化"}, status_code=500)
    if not _user_store.is_admin(_request_user.get()):
        return JSONResponse({"ok": False, "error": "仅管理员可删除学员"}, status_code=403)
    ok, result = _user_store.delete_user(username)
    if not ok:
        return JSONResponse({"ok": False, "error": result}, status_code=400)
    purged = None
    purge_error = ""
    if purge:
        from luna_agent.teaching.learner_store import purge_user_profile
        # 档案永远在包根（agent_root），不随教学项目切换移动
        root = str(Path(__file__).resolve().parent)
        try:
            purged = purge_user_profile(root, username)
        except OSError as e:  # rmtree 竞态等：账号已删，档案清除失败需如实告知
            purge_error = f"档案清除失败: {e}"
    _agents.pop(username, None)
    resp = {"ok": True, "username": result, "purged_files": purged or {"removed": 0}}
    if purge_error:
        resp["warning"] = purge_error
    return resp


def _ollama_installed_models() -> tuple[tuple[str, str], ...]:
    """本地 Ollama 已安装模型（HTTP /api/tags 枚举，name 即 id/label）。

    服务不可达（未启动/超时）回退预设 qwen3:8b，不阻断 settings；
    TTL 30s 缓存——模型列表变化不频繁，避免高频探测本地服务。
    """
    global _ollama_models_cache, _ollama_models_cache_at
    now = time.monotonic()
    if _ollama_models_cache and now - _ollama_models_cache_at < _OLLAMA_MODELS_TTL:
        return tuple(_ollama_models_cache)
    _ollama_models_cache = []
    try:
        with urlopen("http://127.0.0.1:11434/api/tags", timeout=2) as resp:
            data = json.load(resp)
        for m in data.get("models") or []:
            name = (m.get("name") or "").strip()
            if name:
                _ollama_models_cache.append((name, name))
    except Exception:  # 服务未启动/超时：回退预设，不阻断设置页
        pass
    _ollama_models_cache_at = now
    if not _ollama_models_cache:
        from luna_agent.engine.llm import _PRESET_MODELS  # 回退预设（qwen3:8b）

        return _PRESET_MODELS.get("ollama", ())
    return tuple(_ollama_models_cache)


@app.get("/api/settings")
def settings() -> dict:
    """设置页汇总：模型生效配置 / provider 目录 / API Key 状态 / 认证状态。外观设置走前端 localStorage。"""
    from luna_agent.engine.llm import _PRESET_MODELS, _PRESET_ROUTES

    agent = get_agent()
    route = agent.llm.config.resolve_route()
    saved_keys = load_saved_api_keys()
    return {
        "llm": {
            "provider": route.id,
            "model": route.model,
            "base_url": route.base_url,
            "context_tokens": route.context_tokens,
            "ollama_enabled": _ollama_enabled,
            # 标题栏快速切换用的 provider 目录：has_api_key 标记该 provider 是否已配置密钥。
            # Key 按 provider 多槽存储——各存各的，或该 provider 专属环境变量存在。
            # 多模型 provider（如 deepseek flash/pro）带 models 列表。
            # ollama 等本地免 Key provider（api_key_optional）视为可用；未启用的本地模型不列出。
            # ollama 的 models 动态枚举本地已安装模型（ollama list），服务不可达回退预设。
            "providers": [
                {
                    "id": r.id,
                    "model": r.model,
                    "context_tokens": r.context_tokens,
                    "has_api_key": r.api_key_optional or bool(saved_keys.get(r.id)) or bool(os.environ.get(r.api_key_env)),
                    "models": [
                        {"id": m, "label": lb}
                        for m, lb in (_ollama_installed_models() if r.id == "ollama" else _PRESET_MODELS.get(r.id, ()))
                    ],
                }
                for r in _PRESET_ROUTES.values()
                if r.id != "ollama" or _ollama_enabled
            ],
        },
        "has_api_key": bool(agent.llm.config.effective_api_key()) or route.api_key_optional,
        "auth": {
            "enabled": _auth_mode == "enabled",
            "has_password": bool(_auth_password or _stored_password_hash),
            "has_admin": bool(_user_store and _user_store.has_admin()),
            "username": _request_user.get(),
            "is_admin": bool(_user_store and _user_store.is_admin(_request_user.get())),
            # 与后端写操作门控（_is_privileged）一致的"特权"口径：
            # default 用户（认证关闭/默认档案）可管理——前端据此启停导入/删除按钮
            "privileged": _is_privileged(_request_user.get() or "default"),
        },
    }


@app.post("/api/model")
def set_model(req: ModelRequest) -> dict:
    """运行时切换模型：整体替换覆盖并重建 agent（保留人格/阶段/API Key/对话）。

    字段语义：非空 = 覆盖；null/空 = 清除覆盖（回退 provider 预设）。
    整体替换而非合并——否则旧 provider 的 model 覆盖会泄漏到新 provider
    （如 deepseek + 上次残留的 glm-4-flash，设置看似没生效）。
    """
    # 多学员（v2.14）：模型覆盖是全局配置且注入所有用户页面——学员不得修改
    # （认证关闭的本地模式 uid=default，保持原有全开放行为）
    if _auth_mode == "enabled" and _user_store is not None and _user_store.has_admin() \
            and not _user_store.is_admin(_request_user.get()):
        return JSONResponse({"ok": False, "error": "仅管理员可切换模型"}, status_code=403)
    # 本地 Ollama 未启用时禁止直切（v2.28）：界面列表已过滤 ollama，但 API 直调可绕过开关
    # 造成「选中却被隐藏」悬空态——与 POST /api/ollama 的关闭回退构成闭环
    if req.provider and str(req.provider).strip() == "ollama" and not _ollama_enabled:
        return JSONResponse({"ok": False, "error": "本地 Ollama 未启用，请先在设置面板开启"}, status_code=400)
    old = get_agent()
    overrides: dict = {}
    if req.provider:
        overrides["provider"] = str(req.provider).strip()
    if req.model:
        overrides["model"] = str(req.model).strip()
    if req.base_url:
        overrides["base_url"] = str(req.base_url).strip()
    if req.context_tokens:
        try:
            overrides["context_tokens"] = int(req.context_tokens)
        except (TypeError, ValueError):
            return {"ok": False, "error": "context_tokens 必须是数字"}
    if overrides:
        _base_overrides["llm"] = overrides
    else:
        _base_overrides.pop("llm", None)
    try:
        new_agent = _build_agent(
            project_root=old.project_root,
            phase=old.phase,
            mode=old.mode,
            style=old.style,
            api_key=None,  # _build_agent 按 provider 从 api_key.json 重新解析（Key 绑定 provider）
            user_id=_request_user.get(),
        )
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"模型切换失败: {e}"}
    # 继承 RAG 开关（v2.16 修复）：重建 agent 默认 rag_enabled=False，
    # 不继承会导致切模型后 RAG 按钮无故关闭；开启即后台预热
    if old.rag_enabled:
        new_agent.enable_rag(True)
    with _agents_lock:
        _agents[_request_user.get()] = new_agent
    route = new_agent.llm.config.resolve_route()
    return {
        "ok": True,
        "provider": route.id,
        "model": route.model,
        "base_url": route.base_url,
        "context_tokens": route.context_tokens,
    }


@app.post("/api/ollama")
def set_ollama(req: OllamaRequest) -> dict:
    """开关本地 Ollama：启用后在模型菜单可选；关闭时所有正选中 ollama 的 agent 回退默认 provider。

    跑本地模型很占显存/内存，故默认关闭（config.yaml llm.ollama_enabled），运行时开关不落盘。
    关闭是全局操作（本地模型消耗本机 GPU/显存）：逐用户回退，避免「选中却被隐藏」的悬空态。
    """
    global _ollama_enabled, _ollama_models_cache, _ollama_models_cache_at
    # 多学员（v2.14）：本地模型占用本机资源且影响所有用户——仅管理员可开关（本地模式保持开放）
    if _auth_mode == "enabled" and _user_store is not None and _user_store.has_admin() \
            and not _user_store.is_admin(_request_user.get()):
        return JSONResponse({"ok": False, "error": "仅管理员可开关本地 Ollama"}, status_code=403)
    _ollama_enabled = bool(req.enabled)
    if _ollama_enabled:
        _ollama_models_cache.clear()  # 开启后立即重新枚举已安装模型，不吃旧缓存
        _ollama_models_cache_at = 0.0
    if not _ollama_enabled:
        # 隐藏 ollama 但当前仍选中会陷入「选中却被隐藏」的悬空态：
        # 回退配置默认 provider，且所有受影响的用户 agent 一并回退（不只操作者自身）
        from luna_agent.teaching.config import load_config

        default_provider = str(load_config(_config_path).get("llm").provider)
        overrides = dict(_base_overrides.get("llm", {}))
        overrides["provider"] = default_provider
        overrides.pop("model", None)  # ollama 的模型名不适用于默认 provider
        _base_overrides["llm"] = overrides
        with _agents_lock:
            victims = [
                (uid, ag) for uid, ag in _agents.items()
                if ag.llm.config.resolve_route().id == "ollama"
            ]
        rebuilt = []
        for uid, ag in victims:
            try:
                new_agent = _build_agent(
                    project_root=ag.project_root,
                    phase=ag.phase,
                    style=ag.style,
                    api_key=None,
                    user_id=uid,
                    mode=ag.mode,  # 重建必须继承会话模式（2026-09-14）
                )
                if ag.rag_enabled:
                    new_agent.enable_rag(True)
                rebuilt.append((uid, new_agent))
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": f"回退默认模型失败: {e}"}
        with _agents_lock:
            for uid, new_agent in rebuilt:
                _agents[uid] = new_agent
    return {"ok": True, "ollama_enabled": _ollama_enabled}


@app.post("/api/password")
def set_password(req: PasswordRequest) -> dict:
    """设置/修改访问密码：PBKDF2 hash 落盘 auth_secret.json（明文不落盘），
    重建 signer（旧 token 全失效）。已启用认证时需旧密码验证。"""
    global _auth_mode, _auth_signer, _stored_password_hash
    new_pw = (req.new_password or "").strip()
    if len(new_pw) < 6:
        return {"ok": False, "error": "密码至少 6 位"}
    if _auth_mode == "enabled" and not _verify_password(req.old_password or ""):
        return {"ok": False, "error": "旧密码错误"}
    stored = hash_password(new_pw)
    try:
        # 原子写：临时文件 + os.replace（中途崩溃不留半截 JSON）
        path = _auth_secret_path()
        tmp = str(path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"hash": stored}, f)
        os.replace(tmp, path)
    except OSError as e:
        return {"ok": False, "error": f"密码保存失败: {e}"}
    _stored_password_hash = stored
    _auth_password = ""  # 文件为准（env 在下次启动仍优先）
    _auth_mode = "enabled"
    _auth_signer = TokenSigner(stored)
    return {"ok": True, "auth": "enabled"}


def _key_file() -> Path:
    root = Path(__file__).resolve().parent
    return root / "api_key.json"


def load_saved_api_keys() -> dict[str, str]:
    """多槽读取（2026-08-18）：{provider: key}——各 provider 各存各的 Key，切 provider 自动取用，
    互不覆盖（旧单槽设计曾覆盖掉 DeepSeek 的 Key）。

    兼容旧格式：{"api_key": ..., "provider": ...} 按绑定迁移；仅 {"api_key": ...} 按 deepseek 兼容。
    """
    try:
        path = _key_file()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            keys = data.get("keys")
            if isinstance(keys, dict):
                return {
                    str(p).strip(): str(k).strip()
                    for p, k in keys.items()
                    if str(k).strip()
                }
            key = str(data.get("api_key", "")).strip()
            if key:
                provider = str(data.get("provider") or "deepseek").strip()
                return {provider: key}
    except (OSError, ValueError):
        pass
    return {}


def save_api_key(api_key: str, provider: str) -> None:
    """按 provider 槽位保存/更新 Key（空串 = 移除该槽位），其余 provider 的 Key 不动。"""
    keys = load_saved_api_keys()
    key = api_key.strip()
    if key:
        keys[provider] = key
    else:
        keys.pop(provider, None)
    path = _key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"keys": keys}, ensure_ascii=False),
        encoding="utf-8",
    )


def init_agent(args: argparse.Namespace) -> None:
    global _config_path, _base_overrides, _approve_timeout, _user_store, _project_root, _ollama_enabled
    global _auth_mode, _auth_password, _stored_password_hash, _auth_signer, _auth_token_ttl, _rate_limiter, _csp
    from luna_agent.teaching.config import load_config

    _config_path = args.config or str(Path(__file__).resolve().parent / "config.yaml")
    _base_overrides = {}
    _project_root = args.project_root
    cfg = load_config(_config_path, overrides=None)
    _approve_timeout = float(cfg.get("permissions").get("approve_timeout", 120.0))
    _ollama_enabled = bool(cfg.get("llm").get("ollama_enabled", False))
    if args.provider:
        _base_overrides["llm"] = {"provider": args.provider}
    if args.base_url:
        _base_overrides.setdefault("llm", {})["base_url"] = args.base_url
    if args.model:
        _base_overrides.setdefault("llm", {})["model"] = args.model
    if args.api_key_env:
        _base_overrides.setdefault("llm", {})["api_key_env"] = args.api_key_env

    # 多学员用户存储（2026-08-16，ADR #19）：auth_users.json——首个注册用户 = 管理员
    # 跟随 project_root（否则 --project-root 隔离实例会共享全局账号表，测试/部署串台）
    _user_store = UserStore(str(Path(_project_root or Path(__file__).resolve().parent) / "auth_users.json"))

    # 认证初始化（v2.9）：密码来源 env 优先，其次 auth_secret.json 的 PBKDF2 hash
    auth_cfg = cfg.get("auth").to_dict()
    sec_cfg = cfg.get("security").to_dict()
    _auth_password = os.environ.get("LUNA_AGENT_PASSWORD", "")
    _stored_password_hash = "" if _auth_password else _load_stored_password_hash()
    has_cred = bool(_auth_password or _stored_password_hash)
    users_admin = _user_store.has_admin()
    try:
        _auth_mode = resolve_auth_mode(auth_cfg.get("enabled", "auto"), "x" if (has_cred or users_admin) else "")
    except AuthModeError as e:
        raise RuntimeError(f"认证配置错误: {e}") from e
    if _auth_mode == "enabled":
        if users_admin:
            data = _user_store._load()
            _auth_signer = TokenSigner(data["users"][_user_store.admin_username()]["hash"])
        else:
            _auth_signer = TokenSigner(_auth_password or _stored_password_hash)
        _auth_token_ttl = int(auth_cfg.get("token_ttl", 86400))
    else:
        logger.warning("认证未启用（未设置 LUNA_AGENT_PASSWORD / auth_secret.json / auth_users.json，auth.enabled=auto）——本地模式，勿暴露公网")
    _rate_limiter = RateLimiter(int(sec_cfg.get("rate_limit_per_minute", 60)))
    _csp = str(sec_cfg.get("csp", ""))

    # agent 池懒建：get_agent() 按请求用户创建（default 兜底）


def _load_stored_password_hash() -> str:
    """读取 auth_secret.json 里的 PBKDF2 hash；缺失/损坏返回空串。"""
    try:
        with open(_auth_secret_path(), encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("hash", "")).strip()
    except (OSError, ValueError):
        return ""


def _verify_password(provided: str) -> bool:
    """按当前密码来源校验：env 明文恒定时间比较 / 落盘 hash PBKDF2 校验。"""
    if _auth_password:
        return check_password(provided, _auth_password)
    if _stored_password_hash:
        return verify_password_hash(provided, _stored_password_hash)
    return False


def _build_agent(
    project_root: str | None,
    phase: str,
    style: str | None,
    api_key: str | None,
    fresh: bool = False,
    user_id: str = "default",
    mode: str = "teaching",
) -> TeachingAgent:
    """构建/重建 TeachingAgent。project_root/style/api_key/user_id 可覆盖旧值。

    Web 入口默认开启工具调用（read/grep/memory_search 等检索能力），
    仅默认关闭 RAG（避免页面加载即触发 embedding 模型加载），均由用户在界面手动开关。

    mode：会话模式（teaching / casual）。切模型等重建场景必须**继承**旧值，
    否则一次「切换模型」会把 casual 静默退回教学（2026-09-14）。
    """
    from luna_agent.teaching.config import load_config

    cfg = load_config(_config_path, overrides=_base_overrides or None)
    provider = str(cfg.get("llm").provider)
    # Key 按 provider 多槽存储：当前 provider 有槽位即用（缺省走环境变量/缺 Key 快速失败）
    saved_keys = load_saved_api_keys()
    key = api_key if api_key else saved_keys.get(provider, "")
    llm_cfg = LLMConfig(
        provider=provider,
        base_url=cfg.get("llm").base_url,
        model=cfg.get("llm").model,
        api_key=key or None,
        api_key_env=cfg.get("llm").api_key_env,
        temperature=cfg.get("llm").temperature,
        max_tokens=cfg.get("llm").max_tokens,
        context_tokens=cfg.get("llm").context_tokens,
    )
    return TeachingAgent(
        llm=LLMClient(llm_cfg),
        project_root=project_root,
        config_path=_config_path,
        interactive_confirm=False,
        phase=phase,
        mode=mode,
        style=style or "luna",
        tools_enabled=True,
        rag_enabled=False,
        fresh=fresh,
        confirm_callback=_web_confirm,
        ask_callback=_web_ask,
        user_id=user_id,
    )


def sse_pack(event: str, data: dict) -> str:
    # v2.5: 前端需要区分事件类型，在 data 中注入 _ev 标记
    data["_ev"] = event
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


_FRONTEND_DIST = Path(__file__).resolve().parent / "frontend" / "dist"

_BUILD_HINT_HTML = """<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8"><title>露娜智能体</title></head>
<body style="background:#0f1117;color:#e6e9f0;font-family:Segoe UI,Microsoft YaHei,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh">
<div style="text-align:center"><h2>前端未构建</h2><p style="color:#8b93a7">请运行：<code>cd frontend && npm install && npm run build</code></p></div>
</body></html>"""


def _frontend_index() -> Response:
    """根页面：React 构建产物；未构建时给出构建指引（旧静态页已于 v2.16 移除）。"""
    dist_index = _FRONTEND_DIST / "index.html"
    if dist_index.is_file():
        return FileResponse(dist_index, headers={"Cache-Control": "no-store"})
    return Response(content=_BUILD_HINT_HTML, media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/")
def index() -> Response:
    return _frontend_index()


# v2.16 修复：dist 存在但未构建（无 assets 子目录）时 StaticFiles 初始化即崩——
# 条件必须检查 assets 目录本身，而非 dist
if (_FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=_FRONTEND_DIST / "assets"), name="assets")


@app.get("/favicon.ico")
def favicon_ico() -> FileResponse:
    """站点图标 .ico（多尺寸 16/32/48，v2.16 品牌 logo 版）。"""
    for p in (_FRONTEND_DIST / "favicon.ico", Path(__file__).resolve().parent / "frontend" / "public" / "favicon.ico"):
        if p.is_file():
            return FileResponse(p)
    raise HTTPException(status_code=404)


@app.get("/favicon.png")
def favicon_png() -> FileResponse:
    """站点图标 png（v2.16 品牌 logo 版）。"""
    for p in (_FRONTEND_DIST / "favicon.png", Path(__file__).resolve().parent / "frontend" / "public" / "favicon.png"):
        if p.is_file():
            return FileResponse(p)
    raise HTTPException(status_code=404)

_IMAGES_DIR = Path(__file__).resolve().parent / "images"
if _IMAGES_DIR.is_dir():
    app.mount("/images", StaticFiles(directory=_IMAGES_DIR), name="images")

# 系统资源（v2.24 分类迁移）：头像/背景等程序引用图 → resources/（images/ 留给内容类图像）。
# HTTP 路径 /resources 与磁盘同名；/assets 被前端构建产物（dist/assets）占用，不可复用
_RESOURCES_DIR = Path(__file__).resolve().parent / "resources"
if _RESOURCES_DIR.is_dir():
    app.mount("/resources", StaticFiles(directory=_RESOURCES_DIR), name="resources")

# render 工具产物（v2.15 赫尔墨斯速写）：matplotlib PNG 随聊展示
_GENERATED_DIR = Path(__file__).resolve().parent / "data" / "generated"
_GENERATED_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/data/generated", StaticFiles(directory=_GENERATED_DIR), name="generated")

# 用户头像（v2.26）：按用户隔离存 data/avatars/{uid}.png（认证关闭时 uid=default）
_AVATARS_DIR = Path(__file__).resolve().parent / "data" / "avatars"
_AVATARS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/data/avatars", StaticFiles(directory=_AVATARS_DIR), name="avatars")

_AVATAR_EXT = ".png"
_AVATAR_UID_RE = re.compile(r"^[\w\-]{1,64}$")


def _avatar_uid() -> str:
    """当前用户的头像归属 uid（清洗防路径穿越；认证关闭/匿名 → default）。"""
    uid = _request_user.get() or "default"
    return uid if _AVATAR_UID_RE.match(uid) else "default"


def _avatar_path(uid: str) -> Path:
    return _AVATARS_DIR / f"{uid}{_AVATAR_EXT}"


@app.post("/api/avatar")
async def set_avatar(file: UploadFile = File(...)) -> dict:
    """上传当前用户头像（v2.26）：校验图片魔数 → 原子写 data/avatars/{uid}.png。

    覆盖式更新（不做删除）；按用户隔离（学员各自头像，认证关闭时 default 独立头像）。
    """
    data = await file.read()
    ext = Path(file.filename or "").suffix.lower()
    if ext not in IMAGE_EXTS:
        return {"ok": False, "error": "头像仅支持 PNG/JPG/WebP/GIF"}
    from luna_agent.engine.uploads import _is_valid_image

    if not _is_valid_image(data, ext):
        return {"ok": False, "error": "图片文件无效或已损坏"}
    uid = _avatar_uid()
    if ext != _AVATAR_EXT:
        # 归一为 PNG 需 Pillow；无 Pillow 时拒绝（保持文件名统一——简单起见仅接受 PNG）
        try:
            from PIL import Image
            import io as _io

            img = Image.open(_io.BytesIO(data))
            img = img.convert("RGB")
            buf = _io.BytesIO()
            img.save(buf, format="PNG")
            data = buf.getvalue()
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "头像格式转换失败（仅支持 PNG）"}
    target = _avatar_path(uid)
    tmp = target.with_suffix(".png.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)  # 原子替换：中途崩溃不留半截
    get_agent()._audit.record("avatar_set", target=uid, detail={"size": len(data)})
    return {"ok": True, "url": f"/data/avatars/{uid}{_AVATAR_EXT}?v={int(time.time())}"}


@app.get("/api/avatar")
def get_avatar() -> dict:
    """当前用户头像 URL；未设置返回 url=null（前端回退默认头像）。"""
    uid = _avatar_uid()
    p = _avatar_path(uid)
    if not p.is_file():
        return {"ok": True, "url": None}
    return {"ok": True, "url": f"/data/avatars/{uid}{_AVATAR_EXT}?v={int(p.stat().st_mtime)}"}


@app.middleware("http")
async def no_cache_static(request, call_next):
    """静态资源（头像/背景等）一律 no-store，避免浏览器缓存旧文件。"""
    response = await call_next(request)
    if request.url.path.startswith(("/images/", "/resources/", "/data/avatars/")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/resources/bg")
def resources_bg_list() -> dict:
    """背景图案清单（v2.24）：列出 resources/bg/ 下的 .png 文件名（不含扩展名）。

    前端外观面板据此动态渲染——新增背景图放入 resources/bg/ 即自动出现，无需改代码。
    """
    bg_dir = _RESOURCES_DIR / "bg"
    names = sorted(
        p.stem for p in bg_dir.glob("*.png")
    ) if bg_dir.is_dir() else []
    return {"ok": True, "backgrounds": names}


@app.get("/api/info")
def info() -> dict:
    agent = get_agent()
    last = agent.llm.last_usage
    return {
        "project_root": agent.project_root,
        "model": agent.llm.config.effective_model(),
        "has_api_key": bool(agent.llm.config.effective_api_key()),
        "auth_enabled": _auth_mode == "enabled",
        "tools": list(agent.tool_map.keys()),
        "phase": agent.phase,
        "mode": agent.mode,
        "style": agent.style,
        "state": agent.state,
        "tools_enabled": agent.tools_enabled,
        "rag_enabled": agent.rag_enabled,
        "rag_warm": bool(agent.rag and agent.rag.is_warm()),
        "active_tools": [t.name for t in agent.tools],
        # UI 计量条（v2.11）：上下文占用 + 上一轮请求 token
        "context": agent.context_usage(),
        "last_usage": {
            "prompt_tokens": last.prompt_tokens,
            "completion_tokens": last.completion_tokens,
            "total_tokens": last.total_tokens,
        } if last is not None else None,
    }


@app.get("/api/state")
def state_history() -> dict:
    """可观测：返回任务状态机流转历史。"""
    agent = get_agent()
    return {
        "current": agent.state,
        "history": [
            {"from": f.value, "to": t.value, "reason": r}
            for f, t, r in agent.state_machine.history
        ],
    }


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)) -> dict:
    """上传附件（v2.13）：校验 → 提取文本 → 落盘 uploads/，返回 file_id 与预览。"""
    up_cfg = _upload_config()
    if not up_cfg.get("enabled", True):
        return {"ok": False, "error": "上传功能未启用（config.yaml upload.enabled）"}
    data = await file.read()
    ok, result, meta = save_upload(str(_uploads_dir()), file.filename or "未命名", data, up_cfg)
    if not ok:
        return {"ok": False, "error": result}
    return {"ok": True, **meta}


@app.get("/api/uploads")
def upload_list() -> dict:
    """附件管理区列表（设置面板）。"""
    return {"uploads": list_uploads(str(_uploads_dir()))}


@app.delete("/api/uploads/{file_id}")
def upload_delete(file_id: str) -> dict:
    ok = delete_upload(str(_uploads_dir()), file_id)
    return {"ok": True} if ok else {"ok": False, "error": "附件不存在"}


class UploadBatchDeleteRequest(BaseModel):
    file_ids: list[str] = []


@app.post("/api/uploads/batch-delete")
def upload_batch_delete(req: UploadBatchDeleteRequest) -> dict:
    """批量删除附件（v2.24）：一次请求删多个（附件多了逐个删不完）。

    循环走 delete_upload（同校验/清理逻辑），单请求完成——避免几十个删除请求
    打满 120/min 全局限流。仅特权用户。返回逐项结果。
    """
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可删除附件"}
    ids = [fid for fid in req.file_ids if fid]
    if not ids:
        return {"ok": False, "error": "file_ids 不能为空"}
    deleted: list[str] = []
    failed: list[str] = []
    for fid in ids:
        if delete_upload(str(_uploads_dir()), fid):
            deleted.append(fid)
        else:
            failed.append(fid)
    get_agent()._audit.record(
        "upload_batch_delete", target=f"{len(deleted)} 个",
        detail={"deleted": len(deleted), "failed": len(failed)},
    )
    return {"ok": True, "deleted": len(deleted), "failed": failed}


# ── 教学工具箱 API（v2.18）：学情分析 / 制式教案 / 考试出卷 ─────────────


class LessonPlanRequest(BaseModel):
    subject: str = "通用"
    stage: str = "初中"
    topic: str = ""


class ExamRequest(BaseModel):
    subject: str = "math"
    count: int = 5
    kind: str = "all"


class ExamTemplateAnalyzeRequest(BaseModel):
    template_file_id: str


class ExamTemplateGenerateRequest(BaseModel):
    template_file_id: str
    material_file_ids: list[str] = []


class LessonPlanTemplateAnalyzeRequest(BaseModel):
    template_file_id: str


class LessonPlanTemplateGenerateRequest(BaseModel):
    template_file_id: str
    course_name: str
    material_file_ids: list[str] = []


class GradeFileRef(BaseModel):
    file_id: str
    name: str = ""


class GradeRequest(BaseModel):
    answer: str = ""  # 标准答案文本（旧编辑框格式，兼容）；answer_file_id 优先
    answer_file_id: str = ""  # 标准答案文件（答题卷同款 md 格式）
    files: list[GradeFileRef] = []  # 班级答题卷（每生一份 md）


@app.post("/api/toolbox/analyze-grades")
async def toolbox_analyze_grades(file: UploadFile = File(...)) -> dict:
    """学情分析：成绩表 csv → 程序化统计 + 图表 + 规则结论 + 报告下载。仅特权用户。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    up_cfg = _upload_config()
    if not up_cfg.get("enabled", True):
        return {"ok": False, "error": "上传功能未启用（config.yaml upload.enabled）"}
    data = await file.read()
    ok, result, meta = save_upload(str(_uploads_dir()), file.filename or "未命名", data, up_cfg)
    if not ok:
        return {"ok": False, "error": result}
    file_id = meta.get("file_id", "")
    text_path = upload_text_path(str(_uploads_dir()), file_id)
    if text_path is None:
        return {"ok": False, "error": "成绩表解析失败（仅支持 csv/txt）"}
    try:
        text = text_path.read_text(encoding="utf-8")
    except OSError as e:
        return {"ok": False, "error": f"读取成绩表失败: {e}"}
    rows, score_col, class_col = parse_grade_table(text)
    stats = compute_stats(rows, score_col, class_col)
    if stats.get("error"):
        return {"ok": False, "error": stats["error"]}
    chart = render_grade_chart(stats, str(_GENERATED_DIR))
    chart_url = f"/data/generated/{chart}" if chart else ""
    conclusion = conclude(stats)
    report = build_report(stats, chart_url, conclusion, file.filename or "")
    report_name = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.md"
    try:
        (_GENERATED_DIR / report_name).write_text(report, encoding="utf-8")
    except OSError:
        report_name = ""
    get_agent()._audit.record(
        "toolbox_analyze", target=file_id,
        detail={"score_col": score_col, "n": stats.get("n", 0), "source": file.filename or ""},
    )
    return {
        "ok": True,
        "stats": stats,
        "chart_url": chart_url,
        "conclusion": conclusion,
        "report_url": f"/data/generated/{report_name}" if report_name else "",
    }


@app.post("/api/toolbox/lesson-plan")
def toolbox_lesson_plan(req: LessonPlanRequest) -> dict:
    """制式教案：五段式模板注入 → 服务端单次 LLM 调用（不经 agent 主循环）。仅特权用户。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    topic = req.topic.strip()
    if not topic:
        return {"ok": False, "error": "课题不能为空"}
    if len(topic) > 100:
        return {"ok": False, "error": "课题过长（≤100 字符）"}
    prompt = build_plan_prompt(req.subject.strip() or "通用", req.stage.strip() or "初中", topic)
    try:
        text = get_agent().llm.chat([
            {"role": "system", "content": "你是一位经验丰富的一线教师，擅长编写规范、可执行的教案。"},
            {"role": "user", "content": prompt},
        ])
        plan = wrap_lesson_plan(req.subject.strip() or "通用", req.stage.strip() or "初中", topic, text)
    except Exception as e:  # noqa: BLE001 - LLM 失败给用户明确错误
        return {"ok": False, "error": f"教案生成失败: {e}"}
    get_agent()._audit.record(
        "toolbox_lesson_plan", target=topic[:60],
        detail={"subject": req.subject, "stage": req.stage},
    )
    return {"ok": True, "plan": plan}


@app.post("/api/toolbox/exam")
def toolbox_exam(req: ExamRequest) -> dict:
    """考试出卷：程序化真值组装试卷 + 答案与解析（math/chinese/code）。仅特权用户。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    exam, answer = build_exam(req.subject, req.count, req.kind)
    if not exam.startswith("参数错误") and answer and "参考答案" in answer:
        get_agent()._audit.record(
            "toolbox_exam", target=req.subject,
            detail={"count": req.count, "kind": req.kind},
        )
        return {"ok": True, "exam": exam, "answer": answer}
    return {"ok": False, "error": exam}


def _template_orig(req_file_id: str) -> tuple[bool, str, Path | None]:
    """定位模板原文件：必须是已上传的 .docx（需要二进制原文件，不能走提取文本）。"""
    up_dir = str(_uploads_dir())
    orig = upload_orig_path(up_dir, req_file_id)
    if orig is None:
        return False, "模板文件不存在或已删除", None
    if orig.suffix.lower() != ".docx":
        return False, "模板必须是 .docx 文件（请上传 Word 试卷模板）", None
    return True, "", orig


@app.post("/api/toolbox/exam-template/analyze")
def toolbox_exam_template_analyze(req: ExamTemplateAnalyzeRequest) -> dict:
    """模板出卷（v2.26）·结构预览：解析模板分节/题型/示例题数（不调用 LLM）。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    ok, err, orig = _template_orig(req.template_file_id)
    if not ok:
        return {"ok": False, "error": err}
    try:
        spec = load_spec(str(orig))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"模板解析失败: {e}（请确认是有效的 .docx 且未加密）"}
    if not spec.sections:
        return {"ok": False, "error": "模板中未识别到题型分节（如「一、选择题」），请检查模板"}
    get_agent()._audit.record(
        "toolbox_exam_template_analyze", target=orig.name, detail=spec.to_preview(),
    )
    return {"ok": True, "preview": spec.to_preview()}


@app.post("/api/toolbox/exam-template/generate")
def toolbox_exam_template_generate(req: ExamTemplateGenerateRequest) -> dict:
    """模板出卷（v2.26）：模板结构 + 资料 → LLM 出题 → 试卷/答案 docx（存 data/generated）。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    ok, err, orig = _template_orig(req.template_file_id)
    if not ok:
        return {"ok": False, "error": err}
    try:
        spec = load_spec(str(orig))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"模板解析失败: {e}（请确认是有效的 .docx 且未加密）"}
    if not spec.sections:
        return {"ok": False, "error": "模板中未识别到题型分节（如「一、选择题」），请检查模板"}
    agent = get_agent()
    materials = collect_materials(str(_uploads_dir()), req.material_file_ids)
    if not materials.strip():
        return {"ok": False, "error": "请至少提供一个教学资料附件（教程/题库等）"}
    ok, data, gen_err = generate_questions(agent.llm, spec, materials)
    if not ok:
        return {"ok": False, "error": gen_err}
    normalize_scores(data, spec)  # 100 分约束（模板注分=权威；空模板按比例归一）
    sections = data["sections"]
    if any(not s.get("questions") for s in sections):
        return {"ok": False, "error": "部分分节没有生成题目，请重试"}
    try:
        stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}"
        exam_path = _GENERATED_DIR / f"{stem}-exam.docx"
        answer_path = _GENERATED_DIR / f"{stem}-answer.docx"
        write_exam(spec, sections, exam_path)
        write_answer(spec, sections, answer_path)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"试卷文档生成失败: {e}"}
    total = sum(int(s["score_total"]) for s in sections)
    agent._audit.record(
        "toolbox_exam_template_generate", target=orig.name,
        detail={"materials": len(req.material_file_ids), "total": total,
                "sections": [{"title": s["title"], "n": len(s["questions"])} for s in sections]},
    )
    return {
        "ok": True,
        "exam_url": f"/data/generated/{exam_path.name}",
        "answer_url": f"/data/generated/{answer_path.name}",
        "total_score": total,
        "sections": [{"title": s["title"], "type": _section_type(s["title"], spec),
                      "count": len(s["questions"]), "score_total": int(s["score_total"])}
                     for s in sections],
    }


def _section_type(title: str, spec) -> str:
    for s in spec.sections:
        if s.title == title:
            return s.type
    return "essay"


def _template_orig_docx(req_file_id: str) -> tuple[bool, str, Path | None]:
    """定位 .docx 模板原文件（analyze/generate 共用）。"""
    ok, err, orig = _template_orig(req_file_id)
    if not ok:
        return ok, err, None
    return True, "", orig


@app.post("/api/toolbox/lesson-plan-template/analyze")
def toolbox_lesson_plan_analyze(req: LessonPlanTemplateAnalyzeRequest) -> dict:
    """教案生成（v2.26）·模板结构预览：识别栏目（教学目标/重难点/过程/作业/反思等）。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    ok, err, orig = _template_orig(req.template_file_id)
    if not ok:
        return {"ok": False, "error": err}
    try:
        spec = load_plan_spec(str(orig))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"模板解析失败: {e}（请确认是有效的 .docx 且未加密）"}
    get_agent()._audit.record(
        "toolbox_lesson_plan_template_analyze", target=orig.name, detail=spec.to_preview(),
    )
    return {"ok": True, "preview": spec.to_preview()}


@app.post("/api/toolbox/lesson-plan-template/generate")
def toolbox_lesson_plan_generate(req: LessonPlanTemplateGenerateRequest) -> dict:
    """教案生成（v2.26）：模板 + 课程名称 + 可选大纲/资料 → 按模板结构生成 docx 教案。

    有资料按资料内容编写；无资料由 LLM 按课程名称自动生成（老师自行审核）。
    """
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    course_name = (req.course_name or "").strip()
    if not course_name:
        return {"ok": False, "error": "请填写课程名称"}
    ok, err, orig = _template_orig(req.template_file_id)
    if not ok:
        return {"ok": False, "error": err}
    try:
        spec = load_plan_spec(str(orig))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"模板解析失败: {e}（请确认是有效的 .docx 且未加密）"}
    agent = get_agent()
    materials = collect_plan_materials(str(_uploads_dir()), req.material_file_ids)
    try:
        stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}"
        plan_path = _GENERATED_DIR / f"{stem}-lesson-plan.docx"
        if spec.mode == "template":
            ok_gen, data, gen_err = generate_plan(agent.llm, spec, course_name, materials)
            if not ok_gen:
                return {"ok": False, "error": gen_err}
            write_plan_docx(spec, data, course_name, plan_path)
            summary = [{"title": s.get("title"), "has_table": False} for s in data.get("sections") or []]
        else:
            ok_gen, plan_md, gen_err = generate_plan_free(agent.llm, course_name)
            if not ok_gen:
                return {"ok": False, "error": gen_err}
            write_plan_free_docx(spec, plan_md, course_name, plan_path)
            summary = [{"title": "自由版式教案（全文）", "has_table": False}]
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"教案文档生成失败: {e}"}
    agent._audit.record(
        "toolbox_lesson_plan_template_generate", target=orig.name,
        detail={"course": course_name, "materials": len(req.material_file_ids), "mode": spec.mode},
    )
    return {"ok": True, "plan_url": f"/data/generated/{plan_path.name}", "sections": summary}


def _short_student_name(fname: str) -> str:
    """学生名规范化（AI 判分需短名）：提取「学号+姓名」；失败截断文件名。"""
    stem = fname.rsplit(".", 1)[0]
    m = re.search(r"(\d{6,}[\u4e00-\u9fa5]+)", stem)
    if m:
        return m.group(1)
    m2 = re.search(r"([\u4e00-\u9fa5]{2,4})$", stem)
    if m2:
        return m2.group(1)
    return stem[:24]


@app.post("/api/toolbox/upload-sheet")
async def toolbox_upload_sheet(file: UploadFile = File(...)) -> dict:
    """试卷批改专用上传（v2.19）：班级答题卷/标准答案批量导入。

    与 /api/upload 的区别：豁免全局限流（一次上传几十份，120/min 配额会被打满），
    且不占用「单条消息附件」语义；特权门控防滥用；校验链（扩展名/大小/提取）复用。
    """
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    up_cfg = _upload_config()
    if not up_cfg.get("enabled", True):
        return {"ok": False, "error": "上传功能未启用（config.yaml upload.enabled）"}
    data = await file.read()
    ok, result, meta = save_upload(str(_uploads_dir()), file.filename or "未命名", data, up_cfg)
    if not ok:
        return {"ok": False, "error": result}
    return {"ok": True, **meta}


@app.post("/api/toolbox/grade")
def toolbox_grade(req: GradeRequest) -> dict:
    """批量批改：标准答案（文件或文本）+ 班级答题卷文件夹（每生一份 md）→ 判定 + 成绩单 + 报告。仅特权用户。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可使用教学工具箱"}
    if not req.files:
        return {"ok": False, "error": "请先上传班级答题卷文件夹（每生一份 .md）"}
    answer_text = req.answer
    if req.answer_file_id:
        ans_path = upload_text_path(str(_uploads_dir()), req.answer_file_id)
        if ans_path is None:
            return {"ok": False, "error": "标准答案文件缺失或格式不支持（仅支持 md/txt）"}
        try:
            answer_text = ans_path.read_text(encoding="utf-8")
        except OSError as e:
            return {"ok": False, "error": f"读取标准答案失败: {e}"}
    standard = parse_standard(answer_text)
    if not standard:
        return {"ok": False, "error": "标准答案为空或格式不正确（答题卷同款：1. A；可选 |choice 等类型标注）"}
    sheets = []
    seen_names: set[str] = set()
    for f in req.files:
        path = upload_text_path(str(_uploads_dir()), f.file_id)
        if path is None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        name = _short_student_name(f.name or f.file_id)
        if name in seen_names:
            continue  # 同名答题卷只判一次（前端重复选择文件夹/子目录递归的防御）
        seen_names.add(name)
        sheets.append({"name": name,
                       "raw_name": f.name or f.file_id,
                       "answers": parse_answer_sheet(text)})
    if not sheets:
        return {"ok": False, "error": "没有可批改的答题卷（文件缺失或格式不支持）"}
    # 客观/主观分流：客观程序化真值；主观（essay/code）LLM 语义判分
    subjective = [it for it in standard if it["type"] in ("essay", "code")]
    objective = [it for it in standard if it["type"] not in ("essay", "code")]
    obj_map: dict[str, dict[int, bool]] = {}
    obj_stats: dict = {"top_wrong": []}
    if objective:
        obj_result = grade_sheets(objective, sheets)
        obj_map = {r["name"]: r["answers"] for r in obj_result["rows"]}
        obj_stats = obj_result["stats"]
    subj_result: dict[str, dict[int, dict]] = {}
    if subjective:
        subj_result = grade_essay_batch(get_agent().llm, subjective, sheets)
    # 合并得分矩阵（每题得分制：客观 0/分值，主观 0..分值）
    score_rows: list[dict[str, Any]] = []
    for sheet in sheets:
        name = sheet["name"]
        cells: dict[int, dict[str, Any]] = {}
        total = 0
        max_total = 0
        for it in standard:
            max_total += it["score"]
            if it["type"] in ("essay", "code"):
                g = subj_result.get(name, {}).get(it["no"], {"score": 0, "reason": "待人工", "graded": False})
                cells[it["no"]] = g
                total += g.get("score", 0)
            else:
                ok = bool(obj_map.get(name, {}).get(it["no"], False))
                cells[it["no"]] = {"score": it["score"] if ok else 0, "max": it["score"], "graded": True}
                total += it["score"] if ok else 0
        score_rows.append({"name": name, "answers": cells, "score": total, "max": max_total})
    score_rows.sort(key=lambda r: -r["score"])
    n = len(score_rows)
    max_total = max((r["max"] for r in score_rows), default=1)
    manual_cnt = sum(
        1 for r in score_rows for v in r["answers"].values()
        if isinstance(v, dict) and v.get("graded") is False
    )
    stats = {
        "n": n,
        "avg_score": round(sum(r["score"] for r in score_rows) / n, 1) if n else 0,
        "max_score": max_total,
        "full_marks": sum(1 for r in score_rows if r["max"] and r["score"] >= r["max"]),
        "pass_rate": round(sum(1 for r in score_rows if r["score"] >= max_total * 0.6) / n * 100, 1) if n else 0,
        "top_wrong": obj_stats.get("top_wrong", []),
        "manual_count": manual_cnt,
        "subjective_count": len(subjective) * n,
    }
    result = {"rows": score_rows, "stats": stats}
    csv_text = build_scores_csv(standard, {"rows": score_rows})
    report = build_grade_report(standard, {"rows": score_rows, "stats": stats})
    csv_name = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.csv"
    report_name = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.md"
    # 双产物原子写：report 失败时清理已落盘的 CSV，不留孤儿产物
    try:
        (_GENERATED_DIR / csv_name).write_text(csv_text, encoding="utf-8")
        (_GENERATED_DIR / report_name).write_text(report, encoding="utf-8")
    except OSError as e:
        for orphan in (csv_name, report_name):
            try:
                (_GENERATED_DIR / orphan).unlink(missing_ok=True)
            except OSError:
                pass
        return {"ok": False, "error": f"产物落盘失败: {e}"}
    get_agent()._audit.record(
        "toolbox_grade", target=f"{len(sheets)} 人",
        detail={"n": stats["n"], "questions": len(standard),
                "subjective_calls": ((len(sheets) + BATCH_SIZE - 1) // BATCH_SIZE) if subjective else 0,
                "manual": manual_cnt},
    )
    return {
        "ok": True,
        "stats": stats,
        "rows": [
            {
                "name": r["name"],
                "answers": {str(k): {"score": v.get("score", 0), "graded": v.get("graded", True),
                                     "reason": v.get("reason", "")}
                            for k, v in r["answers"].items()},
                "score": r["score"],
                "max": r["max"],
            }
            for r in score_rows
        ],
        "qmap": {str(it["no"]): it["type"] for it in standard},
        "score_url": f"/data/generated/{csv_name}",
        "report_url": f"/data/generated/{report_name}",
    }


@app.get("/api/history")
def chat_history() -> dict:
    """当前会话的用户/助手消息（前端渲染聊天历史用）。

    会话加载（/api/sessions/{id}/load）与重启自动恢复后，前端靠本接口把
    历史渲染进聊天区；system/tool 内部消息（恢复提示/纠正/自检/工具结果）不外泄。
    """
    agent = get_agent()
    visible = [
        {
            "role": m.get("role"),
            # v2.25：content 可为 parts 数组（图片消息）——content_text 抽取文本，避免 str() 出 repr
            "content": content_text(m.get("content")),
            # v2.26：思考内容透传前端（历史回显可展开）
            "reasoning": m.get("reasoning_content") if m.get("role") == "assistant" else None,
        }
        for m in agent.messages
        if m.get("role") in ("user", "assistant") and content_text(m.get("content")).strip()
    ]
    return {"messages": visible, "style": agent.style, "phase": agent.phase}


@app.get("/api/usage")
def usage_summary(days: int = 7, today: bool = False) -> dict:
    """可观测/计费：LLM 流量用量按日聚合（请求数 / token）。

    today=true：返回今日自然日聚合（午夜自动归零，UI「今日Token总量」数据源）；
    否则为滚动 days 天窗口聚合（运营分析用）。
    v2.14：学员仅见本人用量，管理员/default 见全量。
    """
    agent = get_agent()
    all_users = _is_privileged(_request_user.get() or "default")
    if today:
        return agent.usage_today(all_users=all_users)
    return agent.usage_summary(days=days, all_users=all_users)


@app.get("/api/audit")
def audit_logs(days: int = 7, limit: int = 200, event_type: str = "") -> dict:
    """安全审计轨迹查询（最新在前）：工具调用/veto 拒绝/阶段切换/审批/错误。

    v2.14：学员仅见本人记录，管理员/default 见全量（审计 detail 含工具参数）。
    """
    agent = get_agent()
    all_users = _is_privileged(_request_user.get() or "default")
    items = agent.audit_query(days=days, limit=limit, event_type=event_type, all_users=all_users)
    return {"total": len(items), "items": items}


@app.get("/api/personas")
def list_personas_api() -> dict:
    """返回导师注册表（v2.3：前端动态渲染，移除硬编码；v2.14 带 subject 学科首席标注）。"""
    agent = get_agent()
    personas = []
    for pid, m in (agent._persona_registry or {}).items():
        personas.append({
            "id": pid,
            "name": m.name,
            "role": m.role,
            "tagline": m.tagline,
            "subject": m.subject,
        })
    if not personas:
        # 回退：无注册表时至少返回当前导师
        personas.append({"id": agent.style, "name": agent.style.capitalize(), "role": "", "tagline": "", "subject": ""})
    return {"personas": personas, "current": agent.style}


class PersonaImportRequest(BaseModel):
    """自定义导师导入（v2.14）：JSON 模板或完整 persona md 文本。"""
    json_template: str = ""   # JSON 模板（结构化字段）
    markdown: str = ""        # 或直接粘贴 persona md 全文


@app.post("/api/personas/import")
def import_persona(req: PersonaImportRequest) -> dict:
    """导入自定义导师：校验 → 生成 md → 写入 imported_personas/（当前实例生效，不污染官方）。

    规则：id 不得与官方 6 位冲突；tools 必须全在 KNOWN_TOOL_NAMES；
    skills 只允许文件名格式（存在性不强制，缺失技能静默跳过）；写入后需刷新注册表。
    权限：仅管理员（写入全局导入目录 + 热刷新所有用户实例——多账号体系下必须限权，v2.16 加固）。
    """
    from luna_agent.teaching.persona import KNOWN_TOOL_NAMES, parse_persona

    if _user_store is None or not _user_store.is_admin(_request_user.get()):
        return JSONResponse({"ok": False, "error": "仅管理员可导入导师模板"}, status_code=403)

    here = Path(__file__).resolve().parent
    imported_dir = here / "imported_personas"
    agent = get_agent()
    official_ids = {pid for pid, m in (agent._persona_registry or {}).items()
                    if "imported_personas" not in (m.source or "")}

    if req.markdown.strip():
        md_text = req.markdown.strip()
        try:
            manifest = parse_persona(md_text, source="<import>")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"模板解析失败: {e}"}
    else:
        try:
            tpl = json.loads(req.json_template or "{}")
        except json.JSONDecodeError as e:
            return {"ok": False, "error": f"JSON 模板解析失败: {e}"}
        required = ("id", "name", "role", "tagline", "body")
        missing = [k for k in required if not str(tpl.get(k, "")).strip()]
        if missing:
            return {"ok": False, "error": f"JSON 模板缺少字段: {', '.join(missing)}"}
        pid = str(tpl["id"]).strip()
        tools = tpl.get("tools") or []
        skills = tpl.get("skills") or []
        subject = str(tpl.get("subject") or "").strip()[:64]
        lines = ["---", f"id: {pid}", f"name: {tpl['name']}", f"role: {tpl['role']}",
                 f"tagline: {tpl['tagline']}"]
        if subject:
            lines.append(f"subject: {subject}")
        if skills:
            lines.append("skills: [" + ", ".join(str(s) for s in skills) + "]")
        if tools:
            lines.append("tools: [" + ", ".join(str(t) for t in tools) + "]")
        lines.append("---")
        md_text = "\n".join(lines) + "\n\n" + str(tpl["body"]).strip() + "\n"
        try:
            manifest = parse_persona(md_text, source="<import>")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"模板生成失败: {e}"}

    if manifest.id in official_ids:
        return {"ok": False, "error": f"id 与官方导师冲突: {manifest.id}（官方: {', '.join(sorted(official_ids))}）"}
    imported_dir.mkdir(parents=True, exist_ok=True)
    target = imported_dir / f"{manifest.id}.md"
    target.write_text(md_text + "\n", encoding="utf-8")
    # 热刷新：已存在的 agent 实例同步更新注册表（无需重启）；目录只扫一次
    from luna_agent.teaching.persona import list_personas as _list
    prompts_dir = str(Path(__file__).resolve().parent / "prompts")
    reg, errs = _list(prompts_dir)
    for a in _agents.values():
        a._persona_registry = reg
        a.valid_styles = set(reg) or {"luna"}
    return {
        "ok": True,
        "id": manifest.id,
        "name": manifest.name,
        "subject": manifest.subject,
        "note": "已写入 imported_personas/（当前实例生效），导师列表已热刷新",
    }


@app.get("/api/personas/export/{pid}")
def export_persona(pid: str) -> dict:
    """导出导师模板（官方或已导入的均可）：返回 persona md 全文，供二次修改再导入。"""
    from luna_agent.teaching.persona import _ID_RE
    if not _ID_RE.match(pid):
        return {"ok": False, "error": f"导师 id 非法: {pid!r}"}
    agent = get_agent()
    manifest = (agent._persona_registry or {}).get(pid)
    if manifest is None:
        return {"ok": False, "error": f"导师不存在: {pid}"}
    here = Path(__file__).resolve().parent
    # 官方在 prompts/personas/，导入的在 imported_personas/
    for base in (here / "prompts" / "personas", here / "imported_personas"):
        p = base / f"{pid}.md"
        if p.is_file():
            return {"ok": True, "id": pid, "markdown": p.read_text(encoding="utf-8")}
    return {"ok": False, "error": f"模板文件缺失: {pid}"}


@app.post("/api/phase")
def set_phase(req: PhaseRequest) -> dict:
    agent = get_agent()
    try:
        agent.set_phase(req.phase)
    except ValueError as e:
        return {"ok": False, "error": str(e), "phase": agent.phase}
    return {
        "ok": True,
        "phase": agent.phase,
        "state": agent.state,
        "active_tools": [t.name for t in agent.tools],
    }


@app.post("/api/mode")
def set_mode(req: ModeRequest) -> dict:
    """切换会话模式（teaching / casual）—— 记忆门控总开关（2026-09-14）。

    casual 下不写学习库（画像 / 错题 / 测验 / 学习路径 / 教法卡 / 链路记录），
    教学工具从可见集剔除，事件只落 traces/casual/。默认 teaching。
    """
    agent = get_agent()
    # 切到 casual 会**自动卸载教学链路**（链路环节白名单可能只含被 casual 剔除的工具，
    # 留着会让可见工具归零）。这里把它作为事实回传给前端 —— 「链路被退出了」不该是个
    # 静默副作用，用户得知道刚才那个环节没了。
    had_chain = agent.chain_status() is not None
    try:
        agent.set_mode(req.mode)
    except ValueError as e:
        return {"ok": False, "error": str(e), "mode": agent.mode}
    return {
        "ok": True,
        "mode": agent.mode,
        "active_tools": [t.name for t in agent.tools],
        "chain_cleared": bool(had_chain and agent.chain_status() is None),
    }


@app.post("/api/style")
def set_style(req: StyleRequest) -> dict:
    agent = get_agent()
    try:
        agent.set_style(req.style)
    except ValueError as e:
        return {"ok": False, "error": str(e), "style": agent.style}
    return {
        "ok": True,
        "style": agent.style,
    }


@app.get("/api/chain")
def chain_status() -> dict:
    """当前教学链路状态（未激活返回 ok:True + active:False）。"""
    agent = get_agent()
    status = agent.chain_status()
    return {"ok": True, "chain": status}


@app.post("/api/chain")
def activate_chain(req: ChainRequest) -> dict:
    """激活教学链路（v2.16 底座）：接受链路表 dict 或按 name 加载（内置优先，其次用户层）。

    软链路（v2.20 方向 A，2026-08-21）：切换/激活**保留对话上下文**（长课程中途衔接），
    仅清除旧链路注入的 system 提示（purge_system_messages——毒化源精确裁剪，
    原「激活即重置」实测教训：模型看到历史里"第 1 题"已问过就不再出题）。
    用户仍可用「退出链路」口令随时回自由模式，或「新对话」按钮完全重置。
    """
    agent = get_agent()
    try:
        if req.chain is not None:
            chain = parse_chain(req.chain)
        elif req.name:
            located = _chain_yaml_path(req.name)
            if located is None:
                return {"ok": False, "error": f"链路模板 {req.name} 不存在"}
            chain = load_chain_yaml(located[0])
        else:
            return {"ok": False, "error": "需要 chain dict 或 name"}
        agent.clear_chain()
        agent.purge_system_messages()
        agent.set_chain(chain)
    except (ChainError, OSError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "chain": agent.chain_status(), "active_tools": [t.name for t in agent.tools]}


@app.delete("/api/chain")
def clear_chain() -> dict:
    """卸载教学链路（组件清零）。"""
    agent = get_agent()
    agent.clear_chain()
    return {"ok": True, "chain": None}


_CHAIN_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def _builtin_chains_dir() -> Path:
    return Path(_runtime_root()) / "chains"


def _user_chains_dir() -> Path:
    """用户私有链路表目录（data/ 已 gitignored，跟随 --project-root 实例隔离）。"""
    return Path(_runtime_root()) / "data" / "chains"


def _chain_yaml_path(name: str) -> tuple[Path, str] | None:
    """按 name 定位链路表文件（内置优先，其次用户层）。返回 (路径, source) 或 None。

    入口统一 name 白名单校验（2026-08-18 安全评审修复）：防止 `../config` 之类
    路径穿越读任意 .yaml 文件——一处修复闭环 chain_template_raw（读）/
    activate_chain（激活）两处调用点；delete 端点已有校验，此处成双保险。
    """
    if not _CHAIN_NAME_RE.match(name):
        return None
    for d, source in ((_builtin_chains_dir(), "builtin"), (_user_chains_dir(), "user")):
        p = d / f"{name}.yaml"
        if p.is_file():
            return p, source
    return None


def _list_chain_dir(d: Path, source: str, templates: list[dict]) -> None:
    if not d.is_dir():
        return
    for p in sorted(d.glob("*.yaml")):
        try:
            c = load_chain_yaml(p)
            templates.append({"name": p.stem, "id": c.id, "subject": c.subject,
                              "steps": len(c.steps), "source": source,
                              "issues": validate_chain(c)})
        except ChainError as e:
            templates.append({"name": p.stem, "id": None, "source": source, "error": str(e)})


def _parse_chain_text(yaml_text: str) -> Chain:
    """YAML 文本 → 校验后的链路表（语法/结构错误统一为 ChainError）。"""
    import yaml

    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError as e:
        raise ChainError(f"YAML 语法错误: {e}") from e
    if not isinstance(data, dict):
        raise ChainError("YAML 顶层必须是链路 object")
    return parse_chain(data)


@app.get("/api/chain/templates")
def chain_templates() -> dict:
    """可用链路模板清单（内置 chains/*.yaml + 用户 data/chains/*.yaml 合并；
    解析失败也列出并带 error——模板永不腐化）。"""
    templates: list[dict] = []
    _list_chain_dir(_builtin_chains_dir(), "builtin", templates)
    _list_chain_dir(_user_chains_dir(), "user", templates)
    return {"ok": True, "templates": templates}


@app.get("/api/chain/templates/{name}")
def chain_template_raw(name: str) -> dict:
    """单模板 YAML 原文（复制/导出用），内置或用户层。"""
    located = _chain_yaml_path(name)
    if located is None:
        return {"ok": False, "error": f"模板 {name} 不存在"}
    path, source = located
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "name": name, "yaml": text, "source": source}


@app.post("/api/chain/import")
def chain_import_preview(req: ChainImportRequest) -> dict:
    """链路表导入预览（v2.16，不落盘）：YAML 校验 + 完整生效内容展开 + 工具注册表核对。

    安全：链路表 prompt 段会注入 system——强制完整预览（含每步 prompt 全文）后方可确认导入。
    """
    if not _CHAIN_NAME_RE.match(req.name):
        return {"ok": False, "error": "name 仅允许字母/数字/下划线/连字符"}
    try:
        chain = _parse_chain_text(req.yaml)
    except ChainError as e:
        return {"ok": False, "error": str(e)}
    if chain.id != req.name:
        return {"ok": False, "error": f"id「{chain.id}」与 name「{req.name}」不一致，请保持一致"}
    known = frozenset(get_agent().tool_map)
    missing = sorted({t for s in chain.steps.values() for t in (s.tools or [])} - known)
    # 教学规则（拒绝级）：结构过了不等于能上好一节课 —— 见 teaching/chain_rules.py
    issues = validate_chain(chain)
    exists = (_user_chains_dir() / f"{req.name}.yaml").is_file()
    conflict_builtin = (_builtin_chains_dir() / f"{req.name}.yaml").is_file()
    return {
        "ok": True,
        "exists": exists,
        "conflict_builtin": conflict_builtin,
        "preview": {
            "name": chain.name,
            "subject": chain.subject,
            "entry": chain.entry,
            "warnings": chain.warnings,
            "missing_tools": missing,
            "issues": issues,
            "steps": [
                {
                    "id": s.id, "step": s.step, "tools": s.tools, "prompt": s.prompt,
                    "complete_on": s.complete_on, "on_outcome": s.on_outcome,
                    "timeout_s": s.timeout_s, "on_timeout": s.on_timeout,
                    "next": s.next, "on_fail": s.on_fail, "exit": s.exit,
                    "delay_s": s.delay_s, "loop": s.loop,
                }
                for s in chain.ordered_steps()
            ],
        },
    }


@app.post("/api/chain/import/confirm")
def chain_import_confirm(req: ChainImportRequest) -> dict:
    """链路表导入确认（v2.16）：重新校验（防 TOCTOU）后落盘 data/chains/{name}.yaml。仅特权用户。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可导入链路"}
    if not _CHAIN_NAME_RE.match(req.name):
        return {"ok": False, "error": "name 仅允许字母/数字/下划线/连字符"}
    if (_builtin_chains_dir() / f"{req.name}.yaml").is_file():
        return {"ok": False, "error": "与内置模板同名，请换一个 name（内置只读）"}
    try:
        chain = _parse_chain_text(req.yaml)
    except ChainError as e:
        return {"ok": False, "error": str(e)}
    if chain.id != req.name:
        return {"ok": False, "error": f"id「{chain.id}」与 name「{req.name}」不一致，请保持一致"}
    issues = validate_chain(chain)
    if issues:
        return {
            "ok": False,
            "error": "教学规则校验未通过，已拒绝导入（每条都对应一次实测事故）：\n"
                     + "\n".join(f"  {i}" for i in issues),
            "issues": issues,
        }
    chains_dir = _user_chains_dir()
    target = chains_dir / f"{req.name}.yaml"
    tmp = chains_dir / f"{req.name}.yaml.tmp-{uuid.uuid4().hex[:8]}"
    try:
        chains_dir.mkdir(parents=True, exist_ok=True)
        tmp.write_text(req.yaml, encoding="utf-8")
        os.replace(tmp, target)  # 原子替换：同目录 rename，读者永远看到完整旧/新文件（2026-08-18 安全评审）
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        return {"ok": False, "error": f"写入失败: {e}"}
    return {"ok": True, "name": req.name}


@app.delete("/api/chain/templates/{name}")
def chain_template_delete(name: str) -> dict:
    """删除用户链路模板（v2.16；内置只读，仅特权用户）。"""
    if not _is_privileged(_request_user.get() or "default"):
        return {"ok": False, "error": "仅管理员可删除链路"}
    if not _CHAIN_NAME_RE.match(name):
        return {"ok": False, "error": "name 非法"}
    located = _chain_yaml_path(name)
    if located is None:
        return {"ok": False, "error": f"模板 {name} 不存在"}
    path, source = located
    if source == "builtin":
        return {"ok": False, "error": "内置模板只读，不可删除"}
    try:
        path.unlink()
    except OSError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "name": name}


@app.post("/api/reset")
def reset_conversation() -> dict:
    """清空对话历史（保留人格/阶段/记忆库）。用于失败污染或重新开始。"""
    agent = get_agent()
    agent.reset()
    return {"ok": True, "phase": agent.phase, "style": agent.style}


@app.post("/api/browse-folder")
def browse_folder() -> dict:
    """打开原生文件夹选择器，返回完整绝对路径。"""
    import tkinter as tk
    from tkinter import filedialog
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title="选择项目目录")
        root.destroy()
    except Exception:
        folder = None
    if folder:
        return {"ok": True, "path": folder}
    return {"ok": False, "path": None}


@app.post("/api/project")
def set_project(req: ProjectRequest) -> dict:
    """切换教学项目：重建 agent（保留人格/阶段/API Key），对话与 RAG 索引重置。

    v2.26 评审修复（P1-1）：补管理员门控——此前任何学员可把 project_root 切到
    服务器任意目录（含包根）再经 read/grep 读取 api_key.json 等敏感文件；
    对齐 /api/model、/api/key、batch-delete 的口径。认证关闭时 default 恒特权（单用户零影响）。
    """
    if not _is_privileged(_request_user.get() or "default"):
        return JSONResponse({"ok": False, "error": "仅管理员可切换项目"}, status_code=403)
    path = (req.path or "").strip().strip('"').strip("'")
    if not path:
        return {"ok": False, "error": "项目路径不能为空"}
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if not p.is_dir():
        return {"ok": False, "error": f"路径不存在或不是目录: {p}"}
    old = get_agent()
    try:
        new_agent = _build_agent(
            project_root=str(p),  # 用新路径重建（曾误传 old.project_root → 切换永远不生效）
            phase=old.phase,
            style=old.style,
            api_key=None,  # _build_agent 按 provider 从 api_key.json 重新解析（Key 绑定 provider）
            user_id=_request_user.get(),
            mode=old.mode,  # 重建必须继承会话模式（2026-09-14）
        )
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"项目加载失败: {e}"}
    # 继承 RAG 开关（v2.16 修复）：切换项目不无故关闭 RAG（重建后重新预热）
    if old.rag_enabled:
        new_agent.enable_rag(True)
    _agents[_request_user.get()] = new_agent
    return {
        "ok": True,
        "project_root": new_agent.project_root,
        "phase": new_agent.phase,
        "mode": new_agent.mode,
        "style": new_agent.style,
        "tools_enabled": new_agent.tools_enabled,
        "rag_enabled": new_agent.rag_enabled,
        "active_tools": [t.name for t in new_agent.tools],
    }


@app.post("/api/key")
def set_api_key(req: KeyRequest) -> dict:
    """设置 LLM API Key：写入当前客户端并持久化到本地（绑定当前 provider），重启仍生效。"""
    # 多学员（v2.14）：API Key 是全局计费凭据——仅管理员可写（本地模式保持开放）
    if _auth_mode == "enabled" and _user_store is not None and _user_store.has_admin() \
            and not _user_store.is_admin(_request_user.get()):
        return JSONResponse({"ok": False, "error": "仅管理员可设置 API Key"}, status_code=403)
    agent = get_agent()
    try:
        agent.llm.set_api_key(req.api_key)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    provider = agent.llm.config.resolve_route().id
    save_api_key(req.api_key.strip(), provider)
    return {
        "ok": True, "has_api_key": True,
        "model": agent.llm.config.effective_model(), "provider": provider,
    }


@app.post("/api/rag")
def set_rag(req: RagRequest) -> dict:
    """运行时开关 RAG 检索：关闭后 rag_search 工具隐藏、prompt 去掉 RAG 引导。"""
    agent = get_agent()
    if agent.enable_rag(req.enabled):
        return {
            "ok": True,
            "rag_enabled": agent.rag_enabled,
            "rag_warm": bool(agent.rag and agent.rag.is_warm()),
            "active_tools": [t.name for t in agent.tools],
        }
    return {"ok": False, "error": "RAG 知识库在配置层已禁用，无法开启", "rag_enabled": False, "rag_warm": False}


@app.post("/api/tools")
def set_tools(req: ToolsRequest) -> dict:
    """运行时开关工具调用：关闭后 LLM 以纯文本回答，不调用任何工具。"""
    agent = get_agent()
    agent.enable_tools(req.enabled)
    return {
        "ok": True,
        "tools_enabled": agent.tools_enabled,
        "active_tools": [t.name for t in agent.tools],
    }


def _reject_group(group_id: str) -> None:
    """级联拒绝（v2.11）：用户拒绝一次审批后，本请求内后续 confirm 直接拒绝、
    ask 直接跳过——已 pending 的同组条目全部解锁，未发生的入口检查直接短路。"""
    if not group_id:
        return
    group = _request_groups.get(group_id)
    if group is not None:
        group["denied"] = True
    for entry in list(_pending_confirms.values()):
        if entry.get("group") == group_id:
            entry["allow"] = False
            entry["event"].set()
    for entry in list(_pending_asks.values()):
        if entry.get("group") == group_id:
            entry["skipped"] = True
            entry["answer"] = None
            entry["event"].set()


def _web_confirm(name: str, args: dict) -> bool:
    """Web 确认回调（在 agent 的 worker 线程执行）：发 SSE confirm 事件并阻塞等用户决策。

    超时未决策默认拒绝；批准后 run 工具才真正执行（ask 级别命令）。
    请求组已级联拒绝时直接短路（不推事件、不等待）。
    """
    import time

    gid = getattr(_stream_tls, "group_id", "")
    if gid and _request_groups.get(gid, {}).get("denied"):
        return False
    req_id = uuid.uuid4().hex[:12]
    detail = args.get("command") or args.get("path") or json.dumps(args, ensure_ascii=False)
    event = threading.Event()
    q = getattr(_stream_tls, "queue", None)
    loop = getattr(_stream_tls, "loop", None)
    # 队列绑定到本次请求的 worker 线程：并发请求互不覆盖，事件只推入本请求的流；
    # user 归属本请求发起者（v2.14：/api/confirm 校验响应者身份，他人不得代为批准）
    _pending_confirms[req_id] = {"event": event, "allow": False, "q": q, "loop": loop, "group": gid,
                                 "user": getattr(_stream_tls, "user", "")}
    if q is not None and loop is not None:
        loop.call_soon_threadsafe(
            q.put_nowait, ("confirm", {"id": req_id, "name": name, "detail": detail})
        )
    event.wait(timeout=_approve_timeout)
    allow = _pending_confirms.get(req_id, {}).get("allow", False)
    _pending_confirms.pop(req_id, None)
    return allow


def _web_ask(question: str, options: list[str], multi: bool, allow_skip: bool) -> dict:
    """Web 提问回调（在 agent 的 worker 线程执行）：发 SSE ask 事件并阻塞等用户作答。

    超时未作答默认跳过；用户作答后 POST /api/answer 解锁。
    请求组已级联拒绝时直接跳过（不推事件、不等待）。
    """
    gid = getattr(_stream_tls, "group_id", "")
    if gid and _request_groups.get(gid, {}).get("denied"):
        return {"skipped": True}
    req_id = uuid.uuid4().hex[:12]
    event = threading.Event()
    q = getattr(_stream_tls, "queue", None)
    loop = getattr(_stream_tls, "loop", None)
    # 队列绑定到本次请求的 worker 线程：并发请求互不覆盖，事件只推入本请求的流；
    # user 归属本请求发起者（v2.14：/api/answer 校验响应者身份）
    _pending_asks[req_id] = {"event": event, "answer": None, "skipped": False, "q": q, "loop": loop, "group": gid,
                             "user": getattr(_stream_tls, "user", "")}
    if q is not None and loop is not None:
        loop.call_soon_threadsafe(
            q.put_nowait, ("ask", {"id": req_id, "question": question, "options": options, "multi": multi, "allow_skip": allow_skip})
        )
    event.wait(timeout=_approve_timeout)
    entry = _pending_asks.pop(req_id, None)
    if entry is None or entry.get("answer") is None:
        return {"skipped": True}
    return {"answer": entry["answer"], "skipped": entry.get("skipped", False)}


class ConfirmRequest(BaseModel):
    id: str
    allow: bool


@app.post("/api/confirm")
def confirm_decision(req: ConfirmRequest) -> dict:
    """前端弹窗后回传审批决策；解锁等待中的 run 工具。拒绝时级联取消本请求内其余审批/提问。

    v2.14：校验响应者与审批发起者一致——他人（其他学员/未认证会话）不得代为批准或拒绝。
    """
    pending = _pending_confirms.get(req.id)
    if pending is None:
        return {"ok": False, "error": f"未知或已超时的审批请求: {req.id}"}
    owner = pending.get("user", "")
    if owner and _request_user.get() != owner:
        return JSONResponse({"ok": False, "error": "该审批不属于当前用户"}, status_code=403)
    pending["allow"] = req.allow
    pending["event"].set()
    if not req.allow:
        _reject_group(pending.get("group", ""))
    return {"ok": True, "allow": req.allow}


class AnswerRequest(BaseModel):
    id: str
    answer: str | None = None  # None 或空字符串表示跳过
    skipped: bool = False


@app.post("/api/answer")
def submit_answer(req: AnswerRequest) -> dict:
    """前端弹卡后回传作答；解锁等待中的 ask_user 工具。跳过时级联取消本请求内其余审批/提问。

    v2.14：校验响应者与提问发起者一致——他人不得代为作答或跳过。
    """
    pending = _pending_asks.get(req.id)
    if pending is None:
        return {"ok": False, "error": f"未知或已超时的提问: {req.id}"}
    owner = pending.get("user", "")
    if owner and _request_user.get() != owner:
        return JSONResponse({"ok": False, "error": "该提问不属于当前用户"}, status_code=403)
    if req.skipped:
        pending["skipped"] = True
        pending["event"].set()
        _reject_group(pending.get("group", ""))
    else:
        pending["answer"] = req.answer
        pending["skipped"] = req.skipped
        pending["event"].set()
    return {"ok": True, "skipped": req.skipped}


@app.post("/api/steer")
def steer(req: ChatRequest, request: Request) -> dict:
    """Steer 注入（v2.23）：turn 活跃时把用户消息注入当前轮（采样边界并入），
    替代"同用户新消息=放弃旧流"——学生追问/纠正不再打断进行中的流程。

    判定：turn 不活跃 → steered:false（前端回退正常 chat 新轮）；
    pending ask/confirm 阻塞期 → steered:false（AskModal/审批弹卡是阻塞期主通道，
    保持"新消息解锁旧组"旧语义）；否则注入。仅对活跃用户生效（认证中间件已处理）。
    """
    agent = get_agent()
    if not agent.is_turn_active():
        return {"ok": False, "steered": False, "reason": "no_active_turn"}
    if _pending_asks or _pending_confirms:
        return {"ok": False, "steered": False, "reason": "blocked_prompt"}
    ok, composed, image_urls, err = _compose_attachment_message(req.attachments, req.message)
    if not ok:
        return {"ok": False, "steered": False, "reason": "bad_attachment", "error": err}
    agent.steer_input(composed, images=image_urls)
    agent._audit.record("steer_inject", target=_request_user.get() or "default",
                        detail={"len": len(composed), "images": len(image_urls)})
    return {"ok": True, "steered": True}


@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    agent = get_agent()
    ok, composed, image_urls, err = _compose_attachment_message(req.attachments, req.message)
    if not ok:
        return JSONResponse({"error": err}, status_code=400)
    cancel = threading.Event()
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    # 级联拒绝组：本请求内拒绝/断开一次 → 后续 confirm/ask 全短路。
    # 提权到 chat() 作用域——断开检测与同用户新请求都要用它解锁 pending confirm/ask
    # （2026-08-18 修复：客户端断开只置 cancel 不解锁 → worker 在 event.wait(120s) 干等、
    # _chat_lock 被占住，新消息全部排队，"聊天卡住进行不了"）。
    gid = uuid.uuid4().hex
    _request_groups[gid] = {"denied": False}

    # 同用户新消息到达 = 旧流被放弃（浏览器单流排队模型）：立即解锁旧请求组的
    # pending confirm/ask 并置旧 cancel——不依赖 is_disconnected（实测 uvicorn 在
    # 流式期间不投递 http.disconnect，纯断连检测不可靠）。
    uid = _request_user.get() or "default"
    prev = _user_active.get(uid)
    if prev is not None:
        prev_gid, prev_cancel = prev
        logger.info("同用户新消息到达：解锁旧请求组 %s（pending confirm/ask 跳过）", prev_gid[:8])
        _reject_group(prev_gid)
        prev_cancel.set()
    _user_active[uid] = (gid, cancel)

    # 同步生成器迭代放独立线程，事件经 asyncio.Queue 桥接；
    # 否则 agent.stream 内部忙循环会锁死事件循环（如 RAG 首次加载模型期间无事件产出）。
    def worker() -> None:
        # 线程本地变量必须注入到「执行工具的线程」——agent.stream 内部又开了一个
        # 线程跑 chat()，confirm/ask 回调在那里执行；threading.local 不跨线程传播，
        # 直接设在本线程会导致回调读不到队列、SSE 弹窗永远不出现。
        # contextvar 不随线程自动传播：uid 在 async 上下文取出，经 thread_setup
        # 注入执行工具的内部线程，供 confirm/ask 归属与响应者校验（v2.14）
        uid = _request_user.get() or "default"

        def setup():
            _stream_tls.queue = q
            _stream_tls.loop = loop
            _stream_tls.group_id = gid
            _stream_tls.user = uid

        try:
            for kind, payload in agent.stream(composed, images=image_urls, cancel_event=cancel, thread_setup=setup):
                loop.call_soon_threadsafe(q.put_nowait, (kind, payload))
        except Exception as e:  # noqa: BLE001
            loop.call_soon_threadsafe(q.put_nowait, ("error", str(e)))
        finally:
            _request_groups.pop(gid, None)
            if _user_active.get(uid) == (gid, cancel):
                _user_active.pop(uid, None)
            loop.call_soon_threadsafe(q.put_nowait, ("done", ""))

    threading.Thread(target=worker, daemon=True).start()

    async def event_stream():
        while True:
            if await request.is_disconnected():
                # 断开即级联解锁 pending confirm/ask（跳过/拒绝）——否则 worker 在
                # event.wait 里干等审批超时，占住 _chat_lock，后续消息全部排队
                logger.info("SSE 客户端断开检测：级联解锁请求组 %s（pending confirm/ask 跳过）", gid[:8])
                _reject_group(gid)
                cancel.set()
                break
            try:
                kind, payload = await asyncio.wait_for(q.get(), timeout=0.1)
            except asyncio.TimeoutError:
                continue
            if kind == "text":
                yield sse_pack("text", {"content": payload})
            elif kind == "reason":
                yield sse_pack("reason", {"content": payload})  # v2.26：携带思考正文（前端折叠展示）
            elif kind == "tool_start":
                yield sse_pack("tool_start", payload)
            elif kind == "tool":
                yield sse_pack("tool", payload)
            elif kind == "image":
                yield sse_pack("image", payload)
            elif kind == "confirm":
                yield sse_pack("confirm", payload)
            elif kind == "todo":
                yield sse_pack("todo", {"items": payload})
            elif kind == "ask":
                yield sse_pack("ask", payload)
            elif kind == "chain":
                yield sse_pack("chain", payload)
            elif kind == "error":
                yield sse_pack("error", {"message": payload})
            elif kind == "done":
                break
        yield sse_pack("done", {})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ── 会话持久化 API（v2.4） ──────────────────────────────────


@app.get("/api/sessions")
def list_sessions(style: str = "") -> dict:
    """列出所有已保存的会话摘要。可筛选导师。"""
    agent = get_agent()
    mgr = agent._session_mgr
    sessions = mgr.list_sessions(style or None)
    return {"sessions": sessions, "current_style": agent.style}


@app.post("/api/sessions")
def save_session(req: SaveSessionRequest) -> dict:
    """保存当前对话为会话。可选 {title: str}。"""
    agent = get_agent()
    sid = agent.save_session(req.title or "")
    return {"ok": True, "session_id": sid}


@app.post("/api/sessions/{session_id}/load")
def load_session(session_id: str) -> dict:
    """加载指定会话，恢复 messages + phase + style。"""
    agent = get_agent()
    ok = agent.load_session(session_id)
    return {"ok": ok, "phase": agent.phase, "style": agent.style}


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str) -> dict:
    """删除指定会话。"""
    agent = get_agent()
    ok = agent._session_mgr.delete(session_id)
    return {"ok": ok}


@app.get("/api/sessions/{session_id}/export")
def export_session(session_id: str) -> Response:
    """导出会话为 Markdown 文件下载。"""
    agent = get_agent()
    md = agent._session_mgr.export_markdown(session_id)
    if md is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return Response(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=luna_chat_{session_id}.md"},
    )


# ────────────────────────────────────────────


@app.get("/{full_path:path}")
def spa_fallback(full_path: str) -> Response:
    """SPA 路由回退（v2.16）：/learn、/admin 等前端路由直达 React 壳。

    /api 前缀保持 API 语义（404 而非页面）；静态挂载（/assets、
    /images、/data/generated）先于本路由注册，不会被吞。
    """
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail=f"接口不存在: {full_path}")
    dist_index = _FRONTEND_DIST / "index.html"
    if dist_index.is_file():
        return FileResponse(dist_index, headers={"Cache-Control": "no-store"})
    return Response(content=_BUILD_HINT_HTML, media_type="text/html", headers={"Cache-Control": "no-store"})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GleamLM 露娜智能体 Web")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--provider", default=None)
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--api-key-env", default=None)
    parser.add_argument("--config", default=None)
    parser.add_argument("--phase", default=None, choices=["plan", "execute"])
    parser.add_argument("--project-root", default=None)
    parser.add_argument("--fresh", action="store_true", help="不恢复上次自动保存的会话（全新开始）")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    init_agent(args)
    print(f"GleamLM 露娜智能体 Web 服务: http://{args.host}:{args.port}")
    agent = get_agent()
    print(f"  模型: {agent.llm.config.effective_model()}（{args.provider}）")
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
