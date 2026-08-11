<img src="./images/luna_title.png"/>

# GleamLM 露娜智能体

> **v2.5** · 18 个工具 · 5 位导师人格 · 三层记忆 · RAG 知识库 · 上下文压缩 · 会话持久化 · 流式工具展示 · 语音输入 · 间隔重复

独立运行的通用 LLM 教学助手（不依赖 opencode）。面向任意代码项目或学科知识，可讲解概念、逐行读代码、诊断训练问题、出题测验、修改代码、沉淀经验。

> 变更历史见 [CHANGELOG.md](CHANGELOG.md)。

## 架构

```
luna_agent/
├── cli.py                  # CLI 终端对话入口
├── server.py               # Web 服务（FastAPI + SSE 流式 + 会话 CRUD）
├── config.yaml             # 单一 YAML 配置（模型/权限/快照/记忆/日志）
├── static/index.html       # 单页前端（无构建工具，SSE 流式 + 语音输入 + 工具 pending 动画）
├── prompts/
│   ├── system.md           # 教学人设总纲（角色/原则/知识边界/人格纪律）
│   ├── personas/           # 导师人格清单（前端注册表自动发现）
│   ├── styles.md           # 旧人格文件（仅作缺失 personas/ 时的兼容回退）
│   ├── phases.md           # 规划/执行双阶段指令（plan 只读 / execute 全部工具）
│   └── skills/             # 教学方法 25 个（讲解/逐行/诊断/出题/数学/测验间隔重复）
└── core/
    ├── config.py           # 配置加载（extends 继承 + 深度合并 + CLI 覆盖）
    ├── llm.py              # LLM 后端抽象（OpenAI 兼容，支持多 provider）
    ├── agent.py            # 主循环（对话 + Function Calling + 流式 + 调试闭环 + 上下文压缩 + Reflect 自检）
    ├── tools.py            # 工具 18 个（read/grep/list/run/edit/memory_*/rag_search/quiz_*/ask_user/todo_write/math_*）+ 路径越界保护
    ├── compressor.py       # 上下文压缩（LLM 驱动的对话摘要压缩，替代简单截断）
    ├── session.py           # 会话持久化（保存/加载/删除/列表/Markdown 导出）
    ├── persona.py           # 导师注册表（PersonaManifest 校验 + 自动发现）
    ├── state.py             # 显式任务状态机（idle/planning/executing/paused/error）
    ├── rag.py              # RAG 知识库（结构分块 + BM25 + bge 向量 + RRF 融合 + 索引持久化）
    ├── safety.py           # SafetyPolicy 命令白名单 + 超时（可配置化）
    ├── snapshot.py         # 快照回滚（修改前备份 + 检查点 + 一键回滚）
    ├── memory.py           # 长记忆沉淀（高频报错/新手坑/案例，v1）
    ├── memory_v2.py        # 三层记忆体系（表层/中层/深层，v2 升级）
    ├── context.py          # 上下文装配（CONTEXT.md + docs/ 索引 + 记忆索引）
    └── logging_setup.py    # 操作日志（按天轮转）
```

## 配置管理（单一 YAML）

所有可调参数收敛到 `luna_agent/config.yaml`，禁止代码硬编码：

```yaml
llm:          # provider / base_url / model / api_key_env / temperature / max_tokens
agent:        # max_turns / persona_path / skills_dir / max_debug_rounds / reflect_enabled
permissions:  # 命令白名单黑名单 / 可编辑文件类型 / 受保护目录
snapshot:     # 快照开关 / 目录 / 最大保留数
memory:       # 记忆开关 / 目录 / 命中数（三层记忆体系）
rag:          # RAG 开关 / 教程目录 / embedding 模型 / top_k / 分块参数
compressor:   # 上下文压缩（enabled / max_chars / model / prompt）
session:      # 会话持久化（enabled / directory / max_per_style）
logging:      # 日志开关 / 目录 / 级别
```

优先级：`CLI 参数 > YAML > 内置默认值`。支持 `extends` 继承。

## 用法

```bash
# CLI（默认读 luna_agent/config.yaml，provider=deepseek）
python luna_agent/cli.py

# 覆盖配置
python luna_agent/cli.py --provider qwen --model qwen-plus
python luna_agent/cli.py --confirm        # run/edit 前弹确认
python luna_agent/cli.py --phase execute  # 指定初始阶段（默认 plan）

# Web 端
python luna_agent/server.py --port 8000 --phase execute
# 浏览器打开 http://127.0.0.1:8000（页面右上角按钮可切换阶段）
```

## 导师人格（Persona Manifest）

每位导师一个独立文件 `prompts/personas/{id}.md`，**该目录是导师的单一真相来源**（导师清单/中文名/记忆命名空间/工具白名单全部由此发现，无硬编码）：

```markdown
---
id: aurora                    # 小写 slug，须与文件名一致
name: 欧若拉
role: 远景规划
tagline: 曙光女神——长期路线、瓶颈疏导、闭卷复盘
tools: [read, grep, list]     # 可选：工具白名单；缺省=不限制（仍受阶段只读规则约束）
---
负责长期路线、瓶颈疏导、闭卷复盘。
...
```

**新增导师 = 三步**（复制任一文件改 frontmatter + 正文即可）：
1. 新建 `prompts/personas/{id}.md`（frontmatter 校验：`name`/`role`/`tagline` 必填、`tools` 必须在已知工具集内、id 与文件名一致）。
2. `config.yaml` 的 `mentors:` 段加一条（绑定 skills 清单）。
3. `scripts/persona_eval.py` 自动发现新导师；`prompts/styles.md` 无需改动（仅回退用）。

校验命令：`python scripts/persona_eval.py --check-only`（frontmatter 合法性 + id 唯一性 + tools 白名单 + 与 mentors 段一致性）。

## 规划/执行双阶段

- **规划阶段（plan）**：只读工具（`read`/`grep`/`list`/`memory_search`），agent 先摸清代码结构、理解问题，禁止动手。默认阶段。
- **执行阶段（execute）**：开放全部工具（含 `run`/`edit`/`memory_save`），可运行命令、改代码。
- **调试闭环**：`run` 工具执行失败（报错/超时/安全拒绝）时，系统自动注入「换方案重试」指令，最多 `agent.max_debug_rounds`（默认 3）轮；达上限后停止重试并要求总结。
- 切换方式：CLI `/plan` `/execute`（`/phase` 查看当前）；Web 右上角按钮；启动参数 `--phase`。

## 环境配置

- API Key 通过环境变量传入（默认 `DEEPSEEK_API_KEY`），不硬编码、不落盘。
- 项目环境：conda `gleamlm` 环境（`C:\Users\81502\.conda\envs\gleamlm`）。
- 依赖：`openai`（Function Calling + 流式）、`fastapi`/`uvicorn`（Web 端，可选）。

## Provider 速查

| provider | base_url | 模型 |
|---|---|---|
| deepseek | https://api.deepseek.com | deepseek-chat |
| kimi | https://api.moonshot.cn/v1 | moonshot-v1-8k |
| qwen | https://dashscope.aliyuncs.com/compatible-mode/v1 | qwen-plus |
| openai | https://api.openai.com/v1 | gpt-4o-mini |

## CLI 内置命令

| 命令 | 说明 |
|---|---|
| `/quit` | 退出 |
| `/reset` `/clear` | 清空对话历史 |
| `/tools` | 查看可用工具 |
| `/history` | 查看上下文消息数 |
| `/snapshot [原因]` | 创建快照检查点（备份所有已修改文件） |
| `/snapshots` | 列出检查点 |
| `/rollback [id]` | 回滚到指定检查点；无 id 回滚到初始状态 |
| `/undo <路径>` | 撤销单个文件的修改 |
| `/memory` | 列出记忆库话题 |
| `/phase` | 查看当前阶段（plan/execute） |
| `/plan` | 切换到规划阶段（只读工具） |
| `/execute` | 切换到执行阶段（全部工具） |

## 工具安全（三层防护）

1. **路径越界保护**：read/grep/list/edit 全部锁定在项目根内，越界抛错。
2. **命令白名单**：`SafetyPolicy` 只允许只读前缀 + 精确命令，禁止 `rm -rf`、重定向、管道、`&&` 等，默认 10s 超时。
3. **编辑权限分级**：`edit` 只允许 `permissions.editable_exts` 内类型（.py/.yaml/.md…），受保护目录（checkpoints/data/.git…）禁止修改；**每次修改前自动快照备份**，可一键回滚。

## 记忆沉淀

- `memory_save` 工具：agent 解决有价值的报错/坑后自动沉淀到 `luna_agent/memory/`。
- `memory_search` 工具：同类问题先检索记忆，不凭空猜测。
- 记忆话题索引注入 system prompt，agent 解读代码前优先查记忆。

## RAG 知识库（教程检索增强）

- `luna_agent/RAG/` 存放教材 markdown（如《第6章 大语言模型》），`rag_search` 工具检索对应章节辅助讲解。
- 对齐工业级链路：**结构感知分块（带章节溯源）→ BM25 + bge 向量双路召回 → RRF 融合**。
- embedding 用 `BAAI/bge-small-zh-v1.5`（本地缓存，CPU 可跑）；首次构建索引落盘 `luna_agent/rag_index/`，源文档变更自动重建。
- 关停：`config.yaml` 设 `rag.enabled: false` 即隐藏 `rag_search` 工具。

## 上下文压缩（v2.3）

替代简单截断：当对话累积超过阈值（默认 16000 字符）时，由 LLM 将历史消息压缩为结构化摘要（保留关键事实/决策/错误信息），压缩比约 10:1。压缩过程对用户透明，不丢失上下文。

## 会话持久化与导出（v2.4）

- 前端左侧滑入面板管理所有会话（📂 按钮打开）。
- 一键保存当前对话为 JSON（落盘 `sessions/<导师>/<uuid>.json`），含标题/时间/消息数。
- 支持加载历史会话覆盖当前对话、删除会话、导出为 Markdown（带元信息头）。
- 后端 5 个 CRUD 端点：`GET/POST /api/sessions`、`POST /:sid/load`、`DELETE /:sid`、`GET /:sid/export`。

## 工具调用流式展示（v2.5）

工具执行前立即推送 `tool_start` SSE 事件，前端渲染 ⏳ 加载骨架（呼吸动画）；执行完成后 `tool` 事件替换为 ▶ 可展开条目。用户可实时看到 agent 正在调用哪个工具、传了什么参数。

## 语音输入（v2.5）

纯前端 Web Speech API（`SpeechRecognition`），Chrome/Edge/Safari 内置引擎，零后端依赖、零 API Key：
- Toggle 模式：点击 🎤 开始 → 说话 → 中间结果实时显示 → 3s 静默自动停止。
- 文字追加到输入框，不覆盖已有内容；不支持的浏览器按钮自动置灰。
- 初始化包在 try/catch 内，构造失败不阻断主脚本运行。

## 错题间隔重复（v2.4）

`quiz_review` 工具按艾宾浩斯遗忘曲线（1/3/7/30 天间隔）自动检测到期错题，从 `quiz-wrong-*` 记忆读取原题重新提问，强化长期记忆。

## 教学能力

- **分层讲解**：直觉 → 工程对应 → 代码定位，回答引用真实 `文件:行号`。
- **逐行读码**：以项目训练/业务脚本为教学轨。
- **运行诊断**：报错 / loss 异常 / 过拟合等排查路径。
- **出题测验**：基于真实设计决策（如架构选型、参数取舍）分层提问；支持交互式选项（`ask_user`）和间隔重复复习（`quiz_review`）。
- **数学辅导**：`math_problem` 按难度生成 LaTeX 题型，`math_verify` 分步评阅 + 错因标注，`math_calc` 符号计算（WolframAlpha 风格）。
- **学习路径**：`learning_path` 评估当前水平，生成阶段性学习计划。
- **结构化任务**：`todo_write` 创建/更新任务列表，前端 #todoPanel 实时同步。
- **代码修改**：edit 工具修改后自动快照，回滚无忧。

## 测试

```bash
python -m pytest tests/test_teach_core.py tests/test_teach_p01.py tests/test_teach_p2.py tests/test_teach_p3.py tests/test_teach_rag.py -v
```
<img src="./images/luna_end.png"/>
