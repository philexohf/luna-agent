"""GleamLM 露娜智能体 — CLI 入口。

用法:
  python luna_agent/cli.py                          # 使用默认 DeepSeek 配置
  python luna_agent/cli.py --provider qwen          # 换 provider（覆盖 YAML）
  python luna_agent/cli.py --config luna_agent/config.yaml
  python luna_agent/cli.py --confirm                # run/edit 工具执行前弹确认

内置命令:
  /quit 退出
  /reset 清空对话历史
  /tools 查看可用工具
  /history 查看上下文消息数
  /snapshot [原因]  创建快照检查点（备份所有已修改文件）
  /snapshots         列出检查点
  /rollback [id]     回滚到指定检查点；无 id 回滚到初始状态（所有文件改前版本）
  /undo <路径>       撤销对单个文件的修改
  /memory 列出记忆库话题
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.agent import TeachingAgent
from luna_agent.engine.llm import LLMClient, LLMConfig


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="GleamLM 露娜智能体 CLI")
    parser.add_argument("--provider", default=None, help="覆盖 YAML 的 LLM provider")
    parser.add_argument("--base-url", default=None, help="覆盖 OpenAI 兼容 base_url")
    parser.add_argument("--model", default=None, help="覆盖模型名")
    parser.add_argument("--api-key-env", default=None, help="覆盖 API Key 环境变量名")
    parser.add_argument("--config", default=None, help="YAML 配置文件路径（默认 luna_agent/config.yaml）")
    parser.add_argument("--confirm", action="store_true", help="run/edit 工具执行前弹确认")
    parser.add_argument("--phase", default=None, choices=["plan", "execute"], help="初始阶段（默认 plan）")
    parser.add_argument(
        "--mode", default=None, choices=["teaching", "casual"],
        help="会话模式：teaching（默认，写学习库）| casual（闲聊，不写学习库）",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认向上查找 CONTEXT.md）")
    parser.add_argument("--fresh", action="store_true", help="不恢复上次自动保存的会话（全新开始）")
    return parser.parse_args()


def default_config_path() -> str:
    here = Path(__file__).resolve().parent
    return str(here / "config.yaml")


def build_agent(args: argparse.Namespace) -> TeachingAgent:
    config_path = args.config or default_config_path()
    overrides: dict = {}
    if args.provider:
        overrides["llm"] = {"provider": args.provider}
    if args.base_url:
        overrides.setdefault("llm", {})["base_url"] = args.base_url
    if args.model:
        overrides.setdefault("llm", {})["model"] = args.model
    if args.api_key_env:
        overrides.setdefault("llm", {})["api_key_env"] = args.api_key_env

    from luna_agent.teaching.config import load_config

    cfg = load_config(config_path, overrides=overrides or None)
    llm_cfg = LLMConfig(
        provider=cfg.get("llm").provider,
        base_url=cfg.get("llm").base_url,
        model=cfg.get("llm").model,
        api_key_env=cfg.get("llm").api_key_env,
        temperature=cfg.get("llm").temperature,
        max_tokens=cfg.get("llm").max_tokens,
        context_tokens=cfg.get("llm").context_tokens,
    )
    return TeachingAgent(
        llm=LLMClient(llm_cfg),
        project_root=args.project_root,
        config_path=config_path,
        interactive_confirm=args.confirm,
        phase=args.phase or "plan",
        mode=getattr(args, "mode", None) or "teaching",
        fresh=getattr(args, "fresh", False),
    )


def print_banner(agent: TeachingAgent) -> None:
    print("=" * 60)
    print("GleamLM 露娜智能体")
    print(f"  项目根目录 : {agent.project_root}")
    print(f"  模型        : {agent.llm.config.effective_model()}")
    print(f"  阶段        : {agent.phase}（/plan 规划 | /execute 执行）")
    print(f"  模式        : {agent.mode}（/casual 闲聊不写学习库 | /teach 教学模式）")
    print(f"  可用工具    : {', '.join(t.name for t in agent.tools)}")
    print("  输入 /quit 退出 | /snapshot 快照 | /rollback 回滚 | /memory 记忆")
    print("=" * 60)


def handle_snapshot(agent: TeachingAgent, arg: str) -> None:
    reason = arg or "manual"
    cp = agent.snapshot.snapshot(reason)
    edited = agent.snapshot.list_edited()
    if not edited:
        print("没有已修改的文件，无需快照。")
        return
    print(f"检查点已创建: {cp.id}（{cp.reason}）")
    print(f"  覆盖 {len(edited)} 个文件: {', '.join(edited[:8])}{'…' if len(edited) > 8 else ''}")


def handle_snapshots(agent: TeachingAgent) -> None:
    cps = agent.snapshot.list_checkpoints()
    if not cps:
        print("暂无检查点。")
        return
    for cp in cps:
        print(f"  {cp.id}  {cp.time}  {cp.reason}  ({len(cp.files)} 文件)")


def handle_rollback(agent: TeachingAgent, arg: str) -> None:
    if arg:
        try:
            restored = agent.snapshot.rollback_checkpoint(arg)
        except ValueError as e:
            print(f"[出错] {e}")
            return
        if not restored:
            print(f"检查点 {arg} 无文件可恢复。")
            return
        print(f"已从检查点 {arg} 恢复 {len(restored)} 个文件:")
        for rel in restored:
            print(f"  {rel}")
    else:
        restored = agent.snapshot.rollback_to_initial()
        if not restored:
            print("没有可回滚的已备份文件。")
            return
        print(f"已回滚到初始状态，恢复 {len(restored)} 个文件:")
        for rel in restored:
            print(f"  {rel}")
    agent.logger.info("rollback 执行: %s", arg or "(initial)")


def handle_undo(agent: TeachingAgent, arg: str) -> None:
    if not arg:
        print("用法: /undo <相对路径>")
        return
    if agent.snapshot.undo_last_edit(arg):
        print(f"已撤销 {arg} 的修改。")
    else:
        print(f"没有 {arg} 的备份可撤销。")


def handle_memory(agent: TeachingAgent) -> None:
    topics = agent.memory.topics()
    if not topics:
        print("记忆库为空。可在对话中说「记住这个问题」让 agent 沉淀。")
        return
    print("记忆库话题:")
    for t in topics:
        print(f"  {t}")


def main() -> None:
    args = parse_args()
    agent = build_agent(args)
    print_banner(agent)

    while True:
        try:
            user_input = input("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见！")
            break
        if not user_input:
            continue

        cmd, _, rest = user_input.partition(" ")

        if cmd == "/quit":
            print("再见！")
            break
        if cmd == "/reset" or cmd == "/clear":
            agent.reset()
            print("对话历史已清空。")
            continue
        if cmd == "/tools":
            for t in agent.tools:
                print(f"  {t.name}: {t.description}")
            continue
        if cmd == "/history":
            print(f"  消息数: {len(agent.messages)}")
            continue
        if cmd == "/snapshot":
            handle_snapshot(agent, rest)
            continue
        if cmd == "/snapshots":
            handle_snapshots(agent)
            continue
        if cmd == "/rollback":
            handle_rollback(agent, rest.strip())
            continue
        if cmd == "/undo":
            handle_undo(agent, rest.strip())
            continue
        if cmd == "/memory":
            handle_memory(agent)
            continue
        if cmd == "/phase":
            print(f"  当前阶段: {agent.phase}（plan=只读规划 | execute=全部工具）")
            continue
        if cmd == "/plan":
            agent.set_phase("plan")
            print("已切换到规划阶段（只读：read/grep/list/memory_search）")
            continue
        if cmd == "/execute":
            agent.set_phase("execute")
            print("已切换到执行阶段（全部工具可用）")
            continue
        if cmd == "/mode":
            print(f"  当前模式: {agent.mode}（teaching=写学习库 | casual=闲聊不写）")
            continue
        if cmd == "/casual":
            agent.set_mode("casual")
            print("已切换到闲聊模式：不写学习库（画像/错题/测验/学习路径/教法卡），"
                  "教学工具已隐藏")
            continue
        if cmd == "/teach":
            agent.set_mode("teaching")
            print("已切换到教学模式：学习库写入恢复，教学工具可见")
            continue

        print("\n导师> ", end="", flush=True)
        start = time.time()
        try:
            text = agent.chat(user_input, on_stream=lambda t: print(t, end="", flush=True))
        except Exception as e:  # noqa: BLE001 - CLI 兜底
            print(f"\n[出错] {e}")
            continue
        elapsed = time.time() - start
        print(f"\n\n（耗时 {elapsed:.1f}s）")


if __name__ == "__main__":
    main()
