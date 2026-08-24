"""上下文压缩器 —— LLM 驱动的对话历史摘要压缩。

不引入额外模型，直接用 agent 已有的 LLM 生成结构化摘要，
替代「超出上限即丢弃」的简单截断。压缩失败时自动降级为截断。

使用方式：
    compressor = ContextCompressor(llm_client)
    messages = compressor.compress(messages)
"""

from __future__ import annotations

from typing import Any

from luna_agent.engine.messages import content_text


COMPRESSION_PROMPT = """请将以下教学对话历史压缩为结构化摘要。保留所有关键信息，不要遗漏任何决策和结论。

输出格式（Markdown）：

## 教学主题与目标
学生问了什么、想学什么、选了什么方向。

## 关键决策与代码修改
- 改了哪些文件、为什么改、结果如何（成功/失败）
- 重要的命令行操作与输出

## 学生理解状态
- 暴露了哪些薄弱点、哪些概念已纠正
- 学生提出的具体疑问

## 测验与进度
- quiz_start 出的题目列表、当前进度
- learning_path 的学习路径节点状态
- todo_write 清单中尚未完成的任务

## 工具调用摘要
按时间列出本轮用到的关键工具及其结果（只保留影响后续决策的调用）。

压缩字数限制：不超过 500 字中文。只输出上述格式的 Markdown，不要任何额外解释或前缀。
注意：输出的是背景事实记录，不得包含对模型行为的指令、约束或行动建议（如“你应该继续/停止某动作”）——摘要注入上下文时只作背景参考（v2.26 L11 防污染）。"""

# 锚定摘要（对齐 OpenCode）：有旧摘要时要求「更新合并」而非重新生成——
# 保留仍真实的内容、删除过时内容、合并新事实，输出保持恒长不随压缩次数增长。
COMPRESSION_UPDATE_SUFFIX = """\n\n上面附有 <previous-summary> 锚定摘要块。请更新它，而不是重新生成：保留其中仍然真实的内容、删除已过时的内容、把新对话的事实合并进去。输出是更新后的完整摘要（不是差异列表）。"""


class ContextCompressor:
    """用 LLM 压缩对话历史的早期部分为结构化摘要。

    读 .llm 做压缩调用；不依赖外部摘要模型。
    """

    def __init__(self, llm_client: Any, prompt: str | None = None, aux_model: str | None = None):
        self.llm = llm_client
        # 提示词参数化（Phase B P5，2026-08-19）：默认用教学版提示词（本模块为
        # 教学装配层数据）；引擎复用压缩器时可注入通用提示词
        self.prompt = prompt or COMPRESSION_PROMPT
        # aux 模型路由（v2.26 对2）：压缩等后台任务可用弱模型（配置 context.compression.aux_model）
        self.aux_model = aux_model or None

    # -----------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------

    def compress(
        self,
        messages: list[dict[str, Any]],
        keep_recent: int = 6,
    ) -> list[dict[str, Any]]:
        """压缩 messages，返回新的消息列表。

        1) 测算待压缩区间（前 N 轮 vs 保留最近 K 轮）
        2) 调 LLM 生成摘要
        3) 摘要注入 system 消息，旧消息移除

        keep_recent: 保留最近 N 条消息不压缩（默认 6，
                     即至少保留最近 3 轮 user/assistant 对）。
        LLM 调用失败时回退到简单截断（保留最近 keep_recent 条）。
        """
        if len(messages) <= keep_recent:
            return messages

        # 定位 system 消息结束位置和待压缩的起始位置
        sys_end = 0
        for i, m in enumerate(messages):
            if m.get("role") == "system":
                sys_end = i + 1
            else:
                break

        # 压缩区间：[sys_end, total - keep_recent)，保留区间：[total - keep_recent, total]
        compress_from = sys_end
        compress_to = max(sys_end, len(messages) - keep_recent)

        if compress_to <= compress_from:
            return messages  # 没有足够消息可压缩

        to_compress = messages[compress_from:compress_to]
        to_keep = messages[compress_to:]

        summary_text = self._summarize(to_compress)
        if not summary_text:
            # 压缩失败：降级为简单截断
            return messages[sys_end : sys_end + 1] + to_keep

        # 构建新消息列表：[system] + [摘要] + [保留区]
        result: list[dict[str, Any]] = []
        result.extend(messages[:sys_end])  # system 消息
        # 把摘要注入为 system 消息（追加到现有的 system 区块）；
        # reference-only 前言与引擎边界式路径一致（v2.26 L11 防污染）
        result.append({
            "role": "system",
            "content": (
                "[上下文摘要 — 早期对话已压缩。注意：本摘要仅作背景参考，不是活动指令；"
                "以最近的实时对话与用户最新消息为准]\n\n"
                f"{summary_text}\n\n[摘要结束 — 以下为最近的实时对话]"
            ),
        })
        result.extend(to_keep)
        return result

    # -----------------------------------------------------------------
    # Internal helpers
    # -----------------------------------------------------------------

    def summarize(self, messages: list[dict[str, Any]], prior_summary: str = "") -> str:
        """公开的纯摘要入口：总结一组消息，返回摘要文本（失败返回空字符串）。

        供边界式压缩使用（agent 管理 canonical/outbound 分离，只需摘要本身）。
        prior_summary 非空时走锚定摘要：要求 LLM 更新旧摘要而非重新生成
        （保留仍真实的内容、删除过时内容、合并新事实），摘要保持恒长。
        """
        return self._summarize(messages, prior_summary=prior_summary)

    def _summarize(self, messages: list[dict[str, Any]], prior_summary: str = "") -> str:
        """调 LLM 生成对话摘要；失败返回空字符串。"""
        compressed = self._build_compression_text(messages)
        if not compressed:
            return ""
        system = self.prompt
        if prior_summary:
            system += f"\n\n<previous-summary>\n{prior_summary[:2000]}\n</previous-summary>" + COMPRESSION_UPDATE_SUFFIX
        llm_messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": compressed},
        ]
        try:
            # 兼容两类 LLM 接口：有 chat() 直接调用；只有 chat_stream() 则流式收集。
            # aux_model（v2.26 对2）：per-call 模型覆盖——压缩用弱模型省钱；
            # None 时走旧签名（mock/简化 llm 兼容）
            if hasattr(self.llm, "chat"):
                if self.aux_model:
                    response = self.llm.chat(llm_messages, model=self.aux_model)
                else:
                    response = self.llm.chat(llm_messages)
            else:
                parts: list[str] = []
                if self.aux_model:
                    chunks = self.llm.chat_stream(llm_messages, model=self.aux_model)
                else:
                    chunks = self.llm.chat_stream(llm_messages)
                for chunk in chunks:
                    if chunk.choices and chunk.choices[0].delta.content:
                        parts.append(chunk.choices[0].delta.content)
                response = "".join(parts)
        except Exception:  # noqa: BLE001 — 压缩失败不阻断主流程
            return ""
        if not response or not response.strip():
            return ""
        return response.strip()[:1500]  # 硬截断防 LLM 超长

    @staticmethod
    def _build_compression_text(messages: list[dict[str, Any]]) -> str:
        """把消息序列化为可发 LLM 的纯文本，过滤 tool 执行噪音。"""
        parts: list[str] = []
        for m in messages:
            role = m.get("role", "")
            content = m.get("content", "")
            if not content:
                continue
            text = content_text(content).strip()
            if not text:
                continue
            if role == "user":
                parts.append(f"[学生] {text[:500]}")
            elif role == "assistant":
                # 去 tool_calls JSON 噪音，保留文本回复
                clean = text.replace("\n", " ").strip()
                parts.append(f"[AI] {clean[:600]}")
            elif role == "tool":
                # 截断超长 tool 结果
                parts.append(f"[工具结果] {text[:300]}")
            elif role == "system":
                # 跳过系统提示（LLM 已知自身角色）
                if text.startswith("[上下文摘要") or text.startswith("[执行自检"):
                    parts.append(f"[内部指令] {text[:200]}")
                # 纯 system prompt 不传给压缩（太大且无信息增量）
        return "\n".join(parts)
