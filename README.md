<img src="./images/luna_title.png"/>

# GleamLM 露娜智能体

> **v2.6** · 18 个工具 · 5 位导师人格 · 三层记忆 · RAG 知识库 · 上下文压缩 · 会话自动保存/恢复 · 命令分类+审批令牌 · 路径作用域拦截 · 验收映射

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
    ├── agent.py            # 主循环（对话 + Function Calling + 流式 + 调试闭环 + 上下文压缩 + Reflect 自检 + 会话自动恢复）
    ├── tools.py            # 工具 18 个（read/grep/list/run/edit/memory_*/rag_search/quiz_*/ask_user/todo_write/math_*）+ 路径越界保护 + 审批令牌
    ├── path_scope.py       # 路径作用域验证（命令路径候选提取 + realpath 规范化 + Windows 盘符/UNC）
    ├── safety.py           # SafetyPolicy 命令族分类 + token 级危险模式 + 审批（allow/deny/ask 三态）
    ├── compressor.py       # 上下文压缩（LLM 驱动的对话摘要压缩，替代简单截断）
    ├── session.py           # 会话持久化（保存/加载/删除/列表/Markdown 导出 + autosave 滚动）
    ├── persona.py           # 导师注册表（PersonaManifest 校验 + 自动发现）
    ├── state.py             # 显式任务状态机（idle/planning/executing/paused/error）
    ├── rag.py              # RAG 知识库（结构分块 + BM25 + bge 向量 + RRF 融合 + 索引持久化）
    ├── snapshot.py         # 快照回滚（修改前备份 + 检查点 + 一键回滚）
    ├── memory.py           # 长记忆沉淀（高频报错/新手坑/案例，v1）
    ├── memory_v2.py        # 三层记忆体系（表层/中层/深层，v2 升级）
    ├── context.py          # 上下文装配（CONTEXT.md + docs/ 索引 + 记忆索引）
    └── logging_setup.py    # 操作日志（按天轮转）
tests/                     # 单元测试（验收映射，见 docs/验收映射.md）
```

## 配置管理（单一 YAML）

所有可调参数收敛到 `luna_agent/config.yaml`，禁止代码硬编码：

```yaml
llm:          # provider / base_url / model / api_key_env / temperature / max_tokens
agent:        # max_turns / persona_path / skills_dir / max_debug_rounds / reflect_enabled
permissions:  # 命令白名单黑名单 / 审批开关与超时 / 审批令牌 ttl / 可编辑文件类型 / 受保护目录
snapshot:     # 快照开关 / 目录 / 最大保留数
memory:       # 记忆开关 / 目录 / 命中数（三层记忆体系）
rag:          # RAG 开关 / 教程目录 / embedding 模型 / top_k / 分块参数
context:      # 上下文压缩（enabled / keep_recent）
session:      # 会话自动保存/恢复（autosave 开关 / 每导师会话数上限）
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
python luna_agent/cli.py --fresh          # 不恢复上次自动保存的会话（全新开始）

# Web 端
python luna_agent/server.py --port 8000 --phase execute
python luna_agent/server.py --fresh       # 不恢复上次会话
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

- **API Key**：支持两种方式，按优先级生效：
  1. 环境变量（默认 `DEEPSEEK_API_KEY`）—— CLI 模式推荐
  2. Web 界面输入（持久化到 `api_key.json`）—— 重启仍生效，已加入 `.gitignore`
  请勿将 `api_key.json` 提交到仓库或共享给他人。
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

## 工具安全（四层防线）

1. **路径作用域验证**（`core/path_scope.py`）：read/grep/list/edit 与 run 命令引用的路径全部 realpath 规范化校验——`..` 穿越、symlink/junction 逃逸、Windows 盘符/UNC 越界一律拦截；run 命令的路径越界即使审批通过也不放行（硬边界）。
2. **命令三态分类**（`core/safety.py`）：`allow`（git 只读子命令表 / 白名单前缀 / 精确命令）直接执行 / `deny`（token 级危险模式：`rm -rf`、重定向、管道、`&&` 等，**永不可审批**）/ `ask`（其余一切，含 git 写子命令与写类命令）走审批。token 级匹配消除误伤（`format` 不拦 `git format-patch`，`echo "a>b"` 不触发 `>`）。
3. **命令审批 + 审批令牌**：ask 级命令在执行阶段弹窗确认（120s 超时默认拒绝）；批准后 **60 秒内同类命令免确认**（`permissions.approve_token_ttl`，0=逐条确认；git 精确到子命令，`git commit` 的授权不连累 `git reset`）。
4. **编辑权限分级 + 快照**：`edit` 只允许 `permissions.editable_exts` 内类型，受保护目录（checkpoints/data/.git…）禁止修改；**每次修改前自动快照备份**，可一键回滚。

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

## 会话持久化与自动恢复（v2.4/v2.5）

- 前端左侧滑入面板管理所有会话（📂 按钮打开）：一键保存为 JSON（落盘 `sessions/<导师>/<uuid>.json`）、加载历史会话、删除、导出 Markdown。
- 后端 5 个 CRUD 端点：`GET/POST /api/sessions`、`POST /:sid/load`、`DELETE /:sid`、`GET /:sid/export`。
- **自动保存（v2.5）**：每轮对话结束自动写入滚动文件 `sessions/<导师>/autosave.json`（消息无变化不重复写盘）。
- **自动恢复（v2.5）**：服务重启后自动恢复最近会话（消息 + 阶段 + 导师；跨导师查找），并注入「能力以当前工具清单为准」提示破除历史自我锚定；恢复后自动做消息一致性修复与超长压缩。`--fresh` 参数或 `session.autosave: false` 可关闭；`/reset` 会清空自动保存。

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

## 测试与验收映射（v2.6）

```bash
python -m pytest tests/ -q                  # 全量单元测试（117 用例）
python scripts/persona_eval.py --check-only # Persona Manifest 静态体检
python scripts/math_bench.py --fast         # 数学工具基准
```

每个功能对应「代码面 → 验收命令」的映射表见 `docs/验收映射.md`——审计/复习直达，含真实链路抽查场景（命令越界拦截、审批令牌、会话自动恢复、导师身份切换）。
<img src="./images/luna_end.png"/>
