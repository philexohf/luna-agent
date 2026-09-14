"""Persona Manifest 解析 — YAML frontmatter + markdown body（对齐 OpenWorker personas/manifest.py）。

每个导师一个 prompts/personas/{id}.md：
  ---
  id: aurora
  name: 欧若拉
  role: 导师
  subject: 通用
  tagline: 曙光女神——长期路线、瓶颈疏导、闭卷复盘
  tools: [read, grep, list, memory_search, rag_search]   # 可选，白名单；缺省=不限制
  ---
  人格指令正文（作为当前人格段注入 system prompt）

校验规则镜像 OpenWorker：
  - id 必须小写 slug，与文件名一致
  - name / role / tagline 必填
  - tools 必须在已知工具名集合内，未知名称直接报错（防拼写静默失效）

**KNOWN_TOOL_NAMES 必须与 teaching/tools.py 的 `_TOOL_ORDER` 逐项一致**
（后者是装配期的工具全集；本表是 manifest 的校验门槛）。
两处不一致的后果不对称，都很隐蔽：
  - 本表少一项 → 导师**写不进**该工具（写了整份人格被拒、导师从注册表消失，只有一行 warning）
  - 本表多一项 → 白名单里出现幽灵工具，静默无效果
由 `tests/test_personas.py::TestToolNameRegistry` 双向锁死，新增工具忘同步会直接报红。
"""

import os
import re

import yaml


class ManifestError(ValueError):
    """Persona manifest 格式或内容非法。"""


KNOWN_TOOL_NAMES = (
    "ask_user",
    "read",
    "grep",
    "list",
    "run",
    "edit",
    "write",
    "todo_write",
    "memory_search",
    "memory_save",
    "quiz_start",
    "quiz_answer",
    "quiz_review",
    "learning_path",
    "math_calc",
    "math_verify",
    "math_problem",
    "chinese_quiz",
    "chinese_verify",
    "english_quiz",
    "english_verify",
    "read_upload",
    "code_run",
    "code_quiz",
    "render",
    "rag_search",
    "teaching_skill_save",
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class PersonaManifest:
    """单份导师人格：元数据 + 指令正文。

    v2.14 扩展：subject（主修学科，前端展示/学科首席映射）、
    skills（manifest 级技能绑定——自定义导师导入不走 config.yaml 时用；缺省回退 config）。
    """

    __slots__ = ("id", "name", "role", "tagline", "tools", "skills", "subject", "body", "source")

    def __init__(self, persona_id, name, role, tagline, tools, body, source,
                 skills=(), subject=""):
        self.id = persona_id
        self.name = name
        self.role = role
        self.tagline = tagline
        self.tools = tuple(tools) if tools else ()
        self.skills = tuple(skills) if skills else ()
        self.subject = subject
        self.body = body
        self.source = source


def parse_persona(text: str, fallback_id: str = "", source: str = "<string>") -> PersonaManifest:
    """解析单个 manifest 文本；非法结构抛 ManifestError。"""
    if text.startswith("\ufeff"):  # 容忍 Windows 编辑器写入的 UTF-8 BOM
        text = text[1:]
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text, re.S)
    if not m:
        raise ManifestError(f"{source}: 缺少 YAML frontmatter（文件必须以 --- 开头）")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ManifestError(f"{source}: frontmatter YAML 解析失败: {e}") from e
    if not isinstance(meta, dict):
        raise ManifestError(f"{source}: frontmatter 必须是映射")

    persona_id = str(meta.get("id") or fallback_id or "").strip()
    if not _ID_RE.match(persona_id):
        raise ManifestError(f"{source}: id 非法（需小写字母/数字/下划线/连字符）: {persona_id!r}")

    name = str(meta.get("name") or "").strip()
    role = str(meta.get("role") or "").strip()
    tagline = str(meta.get("tagline") or "").strip()
    if not (name and role and tagline):
        raise ManifestError(f"{source}: name / role / tagline 必填")

    tools = meta.get("tools") or []
    if not isinstance(tools, list):
        raise ManifestError(f"{source}: tools 必须是列表")
    unknown = [t for t in tools if t not in KNOWN_TOOL_NAMES]
    if unknown:
        raise ManifestError(
            f"{source}: 未知工具名 {unknown}——整份人格将被拒绝，该导师从注册表消失。"
            f"若该工具确实已装配，请同步 KNOWN_TOOL_NAMES（见本模块 docstring）。"
            f"当前可选: {', '.join(KNOWN_TOOL_NAMES)}"
        )

    skills = meta.get("skills") or []
    if not isinstance(skills, list):
        raise ManifestError(f"{source}: skills 必须是列表")
    bad_skills = [s for s in skills if not _ID_RE.match(str(s))]
    if bad_skills:
        raise ManifestError(f"{source}: skills 名非法 {bad_skills}")

    subject = str(meta.get("subject") or "").strip()

    body = m.group(2).strip()
    if not body:
        raise ManifestError(f"{source}: 人格指令正文为空")

    return PersonaManifest(persona_id, name, role, tagline, tools, body, source,
                           skills=skills, subject=subject)


def load_persona(style: str, prompts_dir: str) -> PersonaManifest | None:
    """按 style 读 prompts/personas/{style}.md；文件不存在返回 None（调用方回退）。"""
    path = os.path.join(prompts_dir, "personas", f"{style}.md")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    manifest = parse_persona(text, fallback_id=style, source=path)
    if manifest.id != style:
        raise ManifestError(f"{path}: frontmatter id（{manifest.id}）与文件名（{style}）不一致")
    return manifest


def list_personas(prompts_dir: str, imported_dir: str | None = None) -> tuple[dict[str, PersonaManifest], list[str]]:
    """扫描 prompts/personas/*.md（官方）+ imported_personas/*.md（自定义导入）建注册表。

    imported_dir 可注入（测试隔离）；缺省用智能体包根 imported_personas。
    返回 (registry, errors)：解析失败或 id 不一致的文件进 errors（跳过，不阻断其余导师），
    调用方负责记录日志/决定是否报错。
    """
    registry: dict[str, PersonaManifest] = {}
    errors: list[str] = []
    # 官方目录 + 导入目录（v2.14：自定义导师仅当前实例生效，不污染官方目录）
    if imported_dir is None:
        imported_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "imported_personas")
    dirs = [
        ("prompts", os.path.join(prompts_dir, "personas")),
        ("imported", imported_dir),
    ]
    for kind, d in dirs:
        if not os.path.isdir(d):
            continue
        for fname in sorted(os.listdir(d)):
            if not fname.endswith(".md"):
                continue
            path = os.path.join(d, fname)
            try:
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                manifest = parse_persona(text, fallback_id=fname[:-3], source=path)
            except (ManifestError, OSError) as e:
                errors.append(str(e))
                continue
            if manifest.id != fname[:-3]:
                errors.append(f"{path}: frontmatter id（{manifest.id}）与文件名（{fname[:-3]}）不一致")
                continue
            if manifest.id in registry:
                errors.append(f"{path}: id 重复（{manifest.id}）——{manifest.source} 与既有文件冲突")
                continue
            registry[manifest.id] = manifest
    return registry, errors


def format_persona_block(manifest: PersonaManifest, tools: list[str] | None = None) -> str:
    """manifest → 可注入 system prompt 的「当前人格」段。

    tools：**生效**工具集（会话模式 / 阶段只读 / 可用性 / 链路环节四层过滤后的结果）。
    不传则退回 manifest 声明的原始清单 —— 但那样在 casual 下会把已隐藏的写库工具
    照旧广告出去（实测广告 7 个不可见工具），等于提示模型调用看不见的工具。
    调用方（teaching/agent.py）一律传生效集。
    """
    head = f"## 当前人格：{manifest.name}（{manifest.role}）"
    parts = [f"{manifest.tagline}。", manifest.body]
    effective = list(manifest.tools) if tools is None else list(tools)
    if effective:
        note = "工具白名单：" + " / ".join(effective) + "（已按当前模式与阶段过滤，以工具列表为准）"
        parts.append(note)
    return f"\n\n{head}\n\n" + "\n\n".join(parts)