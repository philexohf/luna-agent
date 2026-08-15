"""Persona Manifest 解析 — YAML frontmatter + markdown body（对齐 OpenWorker personas/manifest.py）。

每个导师一个 prompts/personas/{id}.md：
  ---
  id: aurora
  name: 欧若拉
  role: 远景规划
  tagline: 曙光女神——长期路线、瓶颈疏导、闭卷复盘
  tools: [read, grep, list, memory_search, rag_search]   # 可选，白名单；缺省=不限制
  ---
  人格指令正文（作为当前人格段注入 system prompt）

校验规则镜像 OpenWorker：
  - id 必须小写 slug，与文件名一致
  - name / role / tagline 必填
  - tools 必须在已知工具名集合内，未知名称直接报错（防拼写静默失效）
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
    "read_upload",
    "code_run",
    "code_quiz",
    "rag_search",
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class PersonaManifest:
    """单份导师人格：元数据 + 指令正文。"""

    __slots__ = ("id", "name", "role", "tagline", "tools", "body", "source")

    def __init__(self, persona_id, name, role, tagline, tools, body, source):
        self.id = persona_id
        self.name = name
        self.role = role
        self.tagline = tagline
        self.tools = tuple(tools) if tools else ()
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
        raise ManifestError(f"{source}: 未知工具名 {unknown}（可选: {', '.join(KNOWN_TOOL_NAMES)}）")

    body = m.group(2).strip()
    if not body:
        raise ManifestError(f"{source}: 人格指令正文为空")

    return PersonaManifest(persona_id, name, role, tagline, tools, body, source)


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


def list_personas(prompts_dir: str) -> tuple[dict[str, PersonaManifest], list[str]]:
    """扫描 prompts/personas/*.md 建立注册表 {id: manifest}。

    返回 (registry, errors)：解析失败或 id 不一致的文件进 errors（跳过，不阻断其余导师），
    调用方负责记录日志/决定是否报错。
    """
    d = os.path.join(prompts_dir, "personas")
    registry: dict[str, PersonaManifest] = {}
    errors: list[str] = []
    if not os.path.isdir(d):
        return registry, errors
    for fname in sorted(os.listdir(d)):
        if not fname.endswith(".md"):
            continue
        try:
            manifest = load_persona(fname[:-3], prompts_dir)
        except ManifestError as e:
            errors.append(str(e))
            continue
        if manifest is None:
            continue
        if manifest.id in registry:
            errors.append(f"{prompts_dir}/personas/: id 重复（{manifest.id}）——{manifest.source} 与既有文件冲突")
            continue
        registry[manifest.id] = manifest
    return registry, errors


def format_persona_block(manifest: PersonaManifest) -> str:
    """manifest → 可注入 system prompt 的「当前人格」段。"""
    head = f"## 当前人格：{manifest.name}（{manifest.role}）"
    parts = [f"{manifest.tagline}。", manifest.body]
    if manifest.tools:
        note = "工具白名单：" + " / ".join(manifest.tools) + "（阶段只读规则仍然生效）"
        parts.append(note)
    return f"\n\n{head}\n\n" + "\n\n".join(parts)