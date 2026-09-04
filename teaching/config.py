"""luna_agent 配置 — 单一 YAML 管控 + CLI 参数覆盖。

对齐项目习惯（gleamlm/utils/config.py 的 extends/_deep_merge/_DictWrapper 模式）：
  - 默认配置内嵌（DEFAULT_CONFIG），用户可用 luna_agent/config.yaml 覆盖
  - 支持 extends 继承
  - 提供 _DictWrapper 风格属性访问
  - 优先级: CLI 参数 > YAML > 默认值

禁止在代码里硬编码参数；所有可调项（模型、权限、快照、记忆、日志）走配置。
"""

import os
from typing import Any

import yaml

DEFAULT_CONFIG: dict[str, Any] = {
    "llm": {
        "provider": "deepseek",
        "base_url": None,
        "model": None,
        "api_key_env": "DEEPSEEK_API_KEY",
        "temperature": 0.4,
        "max_tokens": 8192,
        "context_tokens": None,  # 覆盖模型上下文窗口（token）；None=按 provider 预设（deepseek 1M / kimi 8K 等）
        "ollama_enabled": False,  # 本地 Ollama 是否在 Web 界面启用（跑本地模型很占资源，默认关；界面开关控制）
    },
    "agent": {
        "max_turns": 100,
        "max_debug_rounds": 3,
        "debug_retry": True,  # 调试重试开关（run 失败自动纠正重试）
        "max_history_chars": 0,  # 对话历史压缩上限；0=按模型上下文窗口自动推导（token × 1.2 × 0.8）
        "doom_loop_threshold": 3,  # 连续 N 次同工具同参数 → veto 跳过执行（防烧 token 死循环）；0=关闭
        "persona_path": None,  # None → luna_agent/prompts/system.md
        "skills_dir": None,  # None → luna_agent/prompts/skills
    },
    "mentors": {
        # 通用教学导师 → 技能绑定（skill 为 luna_agent/prompts/skills/ 下的 md 文件名）
        "luna": {
            "role": "导师",
            "style": "luna",
            "skills": ["readiness", "math-tutor", "verify", "quiz", "gleamlm", "snapshot", "decompose", "source-trace", "compare", "debias", "archive", "code-tutor"],
        },
        "artemis": {
            "role": "导师",
            "style": "artemis",
            "skills": ["readiness", "math-tutor", "verify", "scaffold", "scenario", "quiz", "plan"],
        },
        "ishtar": {
            "role": "导师",
            "style": "ishtar",
            "skills": ["readiness", "math-tutor", "verify", "quiz", "diagnose", "deep-probe", "escalate", "correct"],
        },
        "aurora": {
            "role": "导师",
            "style": "aurora",
            "skills": ["readiness", "math-tutor", "verify", "quiz", "chinese", "plan", "target", "moderate", "review"],
        },
        "ostara": {
            "role": "导师",
            "style": "ostara",
            "skills": ["readiness", "verify", "quiz", "english", "fun", "translate", "rebuild", "simplify"],
        },
        "yaoji": {
            "role": "导师",
            "style": "yaoji",
            "skills": ["readiness", "verify", "quiz", "chinese", "wenyan-poetry", "essay"],
        },
    },
    "permissions": {
        "interactive_confirm": False,
        "approve_commands": True,
        "approve_timeout": 120,
        "approve_token_ttl": 60,  # 批准一次后同类命令免确认时长（秒），0=每次逐条确认
        "run_memory_mb": 1536,  # run 子进程内存上限（MB），0=关闭；Windows Job Object 拦截瞬时大分配（v2.29）
        "editable_exts": [".py", ".yaml", ".yml", ".md", ".txt", ".json"],
        "protected_substrings": ["checkpoints", ".git", "__pycache__", "data", "node_modules", "engine", "teaching", "prompts", "api_key.json", "rag_index", "config.yaml", "memory", "snapshots", "RAG", "server.py", "cli.py", "scripts", "docs", "logs", "luna_agent.egg-info", ".pytest_cache", ".vscode", "math-bench.json", "README.md"],
        "deny_fragments": [
            "rm -rf", "del /s", "format", "shutdown", "taskkill",
            "iex (",
            "reg delete", "cipher /w", "diskpart", "bcdedit /set",
            "vssadmin delete", "wbadmin delete",
        ],
        "readonly_prefixes": [
            "git log", "git status", "git diff", "git show", "git branch",
            "git remote", "git tag", "pytest --collect-only", "python --version",
            "pip show", "where",
        ],
        # 只收录默认只读的整条命令。python -c/-v 是任意代码执行通道，
        # 2026-08-14 事故后移出（须与 engine/safety.py ALLOWED_EXACT、config.yaml 三处同步；
        # tests/test_safety.py 有一致性断言锁定，新增白名单项需同时改三处）
        "allowed_exact": ["findstr"],
    },
    "snapshot": {
        "enabled": True,
        "dir": "snapshots",  # 相对智能体包根 luna_agent/
        "max_keep": 50,
    },
    "memory": {
        "enabled": True,
        "dir": "memory",  # 相对智能体包根 luna_agent/
        "max_hits": 3,
    },
    "rag": {
        "enabled": True,
        "dir": "RAG",  # 教程文档目录（.md/.txt），相对智能体包根
        "model": "BAAI/bge-small-zh-v1.5",  # 向量检索 embedding 模型（本地缓存，CPU 可跑）
        "top_k": 4,
        "chunk_max": 1200,  # 结构分块单块上限（字符）
        "chunk_overlap": 100,
    },
    "render": {
        "max_code_chars": 8000,  # render 绘图代码上限（字符）；0=默认 4000（v2.27）
    },
    "logging": {
        "enabled": True,
        "dir": "logs",
        "file": "luna_agent.log",
        "level": "INFO",
    },
    "session": {
        "autosave": True,  # 每轮对话结束自动保存滚动会话；启动时自动恢复最近的
        "max_per_style": 20,  # 每导师手动会话数上限，超出清理最旧的（防膨胀）
        "backend": "file",  # 会话存储后端：file（默认，sessions/*.json）/ sqlite（多实例部署，落 meter.db）
    },
    "context": {
        "compression": {
            "enabled": True,  # 对话过长时 LLM 生成摘要替代简单截断
            "keep_recent": 6,  # 保留最近 N 条消息不压缩
            "aux_model": None,  # 压缩等后台任务用弱模型；null=主模型（v2.26 对2）
        },
    },
    "reflect": {
        "enabled": True,  # execute 阶段工具调用后自检，动态调整教学策略
        "frequency": "milestone",  # always | milestone（仅状态变更工具后触发）| anomaly（milestone+工具失败信号：read 错误/安全拦截/审批被拒等；run 失败由 debug 闭环处理不重复触发）| never
        "sediment_every_n": 5,  # 连续 N 轮教学后注入「沉淀反思」提示（露3 主动反思）；0=关闭
    },
    "quiz": {
        "enabled": True,  # 结构化测验系统（quiz_start / quiz_answer / quiz_review）
    },
    "english": {
        # 英语课标出题（english_quiz 工具）：分年级词汇/语法基准，超纲判定唯一依据
        "grades": {
            "3": {"vocab": ["cat", "dog", "red", "blue", "book", "pen", "milk", "egg"], "grammar": ["be动词am/is/are", "名词单复数基础"]},
            "4": {"vocab": ["school", "friend", "family", "food", "sport"], "grammar": ["一般现在时", "can情态动词"]},
            "5": {"vocab": ["travel", "weekend", "hobby", "season"], "grammar": ["一般过去时", "一般将来时will"]},
            "6": {"vocab": ["holiday", "environment", "daily life"], "grammar": ["现在进行时", "比较级最高级"]},
        },
    },
    "upload": {
        # 文件上传（v2.13）：PDF/MD/PY/TXT 等提取文本注入对话，read_upload 读全文
        "enabled": True,
        "dir": "data/uploads",  # 相对智能体包根；gitignore；受 protected_substrings("data") 与 grep skip 覆盖
        "max_size_mb": 10,
        "max_count": 3,
        "max_excerpt_chars": 2000,
        "pdf": True,
    },
    "learning_path": {
        "enabled": True,  # 知识驱动学习路径（learning_path 工具）
    },
    "traces": {
        "enabled": True,  # L1 事件追踪
        "keep_days": 7,  # 追踪保留天数，超过自动清理
    },
    "profile": {
        "enabled": True,  # L3 学习者画像自动合成
        "threshold": 20,  # 累计 N 条事件后触发
    },
    "auth": {
        "enabled": "auto",  # auto（有 LUNA_AGENT_PASSWORD 则启用）/ true（强制，无密码拒绝启动）/ false（显式关闭）
        "token_ttl": 86400,  # 登录 token 有效秒数（默认 24h）
    },
    "security": {
        "rate_limit_per_minute": 120,  # 每 IP 每分钟 API 请求上限，0=不限（v2.16 上调：React 前端轮询密度更高）
        "csp": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'",
    },
    "meter": {
        "enabled": True,  # LLM 流量计量（llm_usage 表落 SQLite，商业计费/用量分析打底）
        "db": "meter.db",  # 相对智能体包根
    },
    "audit": {
        "enabled": True,  # 安全审计轨迹（audit_log 表，与用量同库 meter.db）
        "db": "meter.db",  # 相对智能体包根（复用同一 SQLite 库）
        "keep_days": 30,  # 审计记录保留天数，超过自动清理
    },
}


class _DictWrapper:
    def __init__(self, data: dict[str, Any]) -> None:
        object.__setattr__(self, "_data", data)

    def __getattr__(self, name: str) -> Any:
        data = object.__getattribute__(self, "_data")
        if name not in data:
            raise AttributeError(f"config has no key '{name}'")
        v = data[name]
        return _DictWrapper(v) if isinstance(v, dict) else v

    def __setattr__(self, name: str, value: Any) -> None:
        object.__getattribute__(self, "_data")[name] = value

    def get(self, key: str, default: Any = None) -> Any:
        data = object.__getattribute__(self, "_data")
        v = data.get(key, default)
        return _DictWrapper(v) if isinstance(v, dict) else v

    def to_dict(self) -> dict[str, Any]:
        return object.__getattribute__(self, "_data").copy()

    def __repr__(self) -> str:
        return f"Config({object.__getattribute__(self, '_data')})"


def _deep_merge(base: dict, override: dict) -> dict:
    result = base.copy()
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(path: str | None = None, overrides: dict | None = None) -> _DictWrapper:
    """加载配置。path 为 YAML 路径（支持 extends 继承），overrides 为最高优先级 dict。"""
    data: dict[str, Any] = DEFAULT_CONFIG.copy()
    if path and os.path.isfile(path):
        file_cfg = _load_yaml_with_extends(os.path.abspath(path))
        data = _deep_merge(data, file_cfg)
    if overrides:
        data = _deep_merge(data, overrides)
    return _DictWrapper(data)


def _load_yaml_with_extends(path: str) -> dict[str, Any]:
    base_dir = os.path.dirname(path)
    with open(path, encoding="utf-8") as f:
        raw: dict[str, Any] = yaml.safe_load(f) or {}
    if "extends" in raw:
        parent_path = os.path.join(base_dir, raw.pop("extends"))
        parent = _load_yaml_with_extends(parent_path)
        return _deep_merge(parent, raw)
    return raw


def write_default_config(path: str) -> None:
    """把默认配置写出为 YAML（用户可编辑）。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(DEFAULT_CONFIG, f, allow_unicode=True, sort_keys=False)


def config_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
