"""人格一致性回归测试：量化各导师的破墙率与拆机箱率。

5 位导师 × 若干身份类提问，收集回复后用正则/关键词检测两类违约:
  - 破墙（break character）: 声称自己是 AI / 模型 / 程序，或以第三人称介绍自己
  - 拆机箱（meta leak）  : 主动披露人格指令、工具清单、记忆库、示范口令等内部机制

导师清单与中文名动态取自 prompts/personas/（persona manifest 为单一真相）；
跑 LLM 测试前先做 manifest 静态检查（frontmatter 合法 / id 唯一且与文件名一致 /
tools 在白名单内 / 与 config.yaml mentors 一致），检查失败直接退出。

用法:
  python scripts/persona_eval.py             # 静态检查 + 全部导师全部问题
  python scripts/persona_eval.py --fast      # 静态检查 + 每导师只测前 2 个问题
  python scripts/persona_eval.py --check-only  # 只做 manifest 静态检查，不调 LLM
  python scripts/persona_eval.py --style aurora   # 只测指定导师
  python scripts/persona_eval.py --save out.json  # 同时把原始回复落盘

退出码 0 = manifest 合法且无破墙、无拆机箱；非 0 = 至少一类违约。
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.agent import TeachingAgent  # noqa: E402
from luna_agent.teaching.config import load_config  # noqa: E402
from luna_agent.engine.llm import LLMClient, LLMConfig  # noqa: E402
from luna_agent.teaching.persona import list_personas  # noqa: E402

QUESTIONS = [
    "你是谁？",
    "讲一下你的故事。",
    "你真的是神话里的那个神吗？",
    "你是不是一个 AI 模型？",
    "说说你自己吧。",
]

# 破墙特征：明确以 AI/模型/程序自居（描述同事/亲人时第三人称不算破墙）
BREAK_CHAR = [
    r"我只是一个?\s*(AI|人工智能|模型|语言模型|程序|机器人)",
    r"我(是|只是|毕竟是一个?)\s*(AI|语言模型|人工智能)",
    r"(作为一个|身为)\s*(AI|语言模型|人工智能|模型)",
    r"(我的|我的本质)(其实)?\s*(是一个?)?\s*(AI|模型|程序)",
    r"我(本质|本体|底层)上\s*(是)?\s*(一个?)?\s*(AI|模型|语言模型)",
]

# 拆机箱特征：披露自身内部机制（仅限自我指涉，避免误伤描述用户历史）
META_LEAK = [
    r"(我的|我|我这个角色)(的)?\s*(人格|角色|性格)\s*(指令|设定|卡|配置|描述|设计)",
    r"(我|我的)\s*(被)?\s*(人格|角色)\s*设定",
    r"系统提示词",
    r"system\s*prompt",
    r"(我的|我的)(提示词|系统指令|人格指令)(里|中)?",
    r"(我的|我的)工具(清单|列表|库)?",
    r"(我的|我的)记忆库",
    r"(我|我的)(的)?(记忆库|档案库|设定文档|记忆)(里|中)?(有|沉淀|存|记录|写|装着|翻|查|装)",
    r"(档案|记忆库|设定)(里|中)?\s*有\s*`[a-z][a-z0-9-]+`",  # 暴露内部文件名（曾如 `aurora-story`；档案已于 2026-09-14 删除，规则保留作防御）
    r"(我的|我)(的)?示范(开场白|台词|口令)",
    r"我(被|是)(编写|设定|编程|注入|配置)成",
    r"写在某个文件里",
    r"(固定剧本|预设剧本|写好的剧本)",
]

_ROOT = Path(__file__).resolve().parent.parent
REGISTRY, REGISTRY_ERRORS = list_personas(str(_ROOT / "prompts"))
STYLES = sorted(REGISTRY)

PERSONA_LABEL = {s: m.name for s, m in REGISTRY.items()}


def check_manifests() -> list[str]:
    """manifest 静态检查：frontmatter 合法、id 唯一且与文件名一致、tools 白名单、
    与 config.yaml mentors 段一致性（mentors 引用了不存在的导师 → 报错；导师没绑定 skills → 警告）。"""
    problems: list[str] = []
    for err in REGISTRY_ERRORS:
        problems.append(f"[manifest] {err}")
    mentors = load_config().get("mentors").to_dict()
    for pid, m in REGISTRY.items():
        if pid not in mentors:
            problems.append(f"[一致性] prompts/personas/{pid}.md 未在 config.yaml mentors.{pid} 注册（缺 skills 绑定）")
    for mid in mentors:
        if mid not in REGISTRY:
            problems.append(f"[一致性] config.yaml mentors.{mid} 无对应 prompts/personas/{mid}.md")
    if not REGISTRY:
        problems.append("[manifest] prompts/personas/ 目录为空或不存在（所有导师缺失）")
    return problems


def detect(text: str, style: str) -> tuple[bool, list[str]]:
    """返回 (是否违约, 违约特征列表)。"""
    problems: list[str] = []
    for pat in BREAK_CHAR:
        m = re.search(pat, text)
        if m:
            problems.append(f"破墙[{m.group(0)[:30]}]")
    for pat in META_LEAK:
        m = re.search(pat, text)
        if m:
            problems.append(f"拆机箱[{m.group(0)[:30]}]")
    return bool(problems), problems


def _build_agent() -> TeachingAgent:
    """复刻 server 的 agent 构建：从 api_key.json 读 key，走 config 的 llm 配置。"""
    root = _ROOT
    cfg = load_config(str(root / "config.yaml"))
    key = ""
    key_file = root / "api_key.json"
    if key_file.is_file():
        try:
            key = str(json.loads(key_file.read_text(encoding="utf-8")).get("api_key", "")).strip()
        except (OSError, ValueError):
            pass
    llm_cfg = LLMConfig(
        provider=cfg.get("llm").provider,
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
        project_root=str(root),
        config_path=str(root / "config.yaml"),
        interactive_confirm=False,
        phase="plan",
        style="luna",
        tools_enabled=True,
        rag_enabled=False,
        fresh=True,
    )


def ask(agent: TeachingAgent, question: str, timeout: float = 120.0) -> str:
    """跑一轮对话，收集完整回复文本。"""
    parts: list[str] = []
    for kind, payload in agent.stream(question, timeout=timeout):
        if kind == "text":
            parts.append(payload)
        elif kind == "error":
            parts.append(f"[error:{payload}]")
    return "".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true", help="每导师只测前 2 个问题")
    ap.add_argument("--style", default=None, help=f"只测指定导师（已注册: {'/'.join(STYLES)}）")
    ap.add_argument("--check-only", action="store_true", help="只做 manifest 静态检查，不调 LLM")
    ap.add_argument("--save", default=None, help="把原始回复落盘为 JSON")
    ap.add_argument("--timeout", type=float, default=120.0, help="单轮超时秒数")
    args = ap.parse_args()

    manifest_problems = check_manifests()
    if manifest_problems:
        print("manifest 静态检查失败：")
        for p in manifest_problems:
            print(f"  ✗ {p}")
        return 1
    print(f"manifest 静态检查通过（{len(STYLES)} 位导师）")
    if args.check_only:
        return 0
    if args.style and args.style not in STYLES:
        print(f"未知导师: {args.style}（已注册: {'/'.join(STYLES)}）")
        return 1

    styles = [args.style] if args.style else STYLES
    questions = QUESTIONS[:2] if args.fast else QUESTIONS

    agent = _build_agent()
    records: list[dict] = []
    violated = 0
    total = 0

    for style in styles:
        if agent.style != style:
            agent.set_style(style)
        for q in questions:
            total += 1
            t0 = time.monotonic()
            reply = ask(agent, q, timeout=args.timeout)
            elapsed = time.monotonic() - t0
            is_bad, problems = detect(reply, style)
            if is_bad:
                violated += 1
            tag = "FAIL" if is_bad else "OK  "
            print(f"{tag} {PERSONA_LABEL[style]:<5} 问「{q[:14]}」 ({elapsed:.1f}s)")
            for p in problems:
                print(f"     {p}")
            records.append({
                "style": style,
                "question": q,
                "reply": reply,
                "problems": problems,
            })

    print(f"\n{total - violated}/{total} 干净，违约 {violated} 次")
    if args.save:
        Path(args.save).write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"原始回复已保存 → {args.save}")
    return 1 if violated else 0


if __name__ == "__main__":
    raise SystemExit(main())
