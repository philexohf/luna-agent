<img src="./resources/bg/luna_title.png"/>

# GleamLM 露娜智能体

> 独立运行的通用 LLM 教学助手：面向任意代码项目或学科，讲解概念、逐行读代码、诊断训练问题、出题测验、修改代码、沉淀经验。教学场景中替代 AI 编程助手和办公智能体，安全标准对齐商业产品。
>
> **当前版本 v2.31**（2026-09-14）。

## 特性一览

- **6 位导师人格**：一人一份 Manifest（`prompts/personas/{id}.md`），学科 / 口吻 / 工具白名单各自声明；前端自动发现、可导入自定义模板
- **两种教学模式**：项目教学（读真实代码：架构 / 逐行 / 调试 / 修改）与学科教学（基于 RAG 知识库讲授与出题）
- **会话模式：学习 / 聊天**（v2.31）：聊天模式**不写学习库**——画像 / 错题本 / 测验 / 学习路径都不变，教学与出题工具一并隐藏；输入栏一键切换
- **规划 / 执行双阶段**：plan 只读摸清问题 → execute 才可运行与修改，切换有审批
- **程序化出题判题**（治 LLM 自编题必错）：数学 sympy 精确生成与验证、语文受控题库、英语课标出题、编程代码运行判题
- **教学工具箱**（Web `/toolbox`）：成绩分析、教案生成、考试出卷、试卷批改（客观题程序化判定 + 主观题 AI 语义判分；出卷与教案支持 docx 模板驱动）
- **多层记忆**：L1 事件追踪 + L2 话题记忆（按导师 × 学员隔离）+ L3 学习者画像；**学情主体（画像 / 错题本 / 学习路径 / 轨迹）按学员跨导师共享**——换导师不断档；含间隔重复复习（1/3/7/30 天）
- **RAG 知识库**：结构分块 + BM25/bge 双路召回 + RRF 融合，本地 embedding 可跑
- **多学员账号 + 管理后台**：管理员注册学员、重置密码；`/admin` 管项目切换 / 教学链路 / 附件 / 导师模板 / 安全审计；档案与错题本跨导师共享
- **多模态问答**：上传 PDF / Word / 图片附件随问随答，视觉模型可识图（非视觉模型自动降级）
- **上下文压缩**：outbound 视图分离 + 锚定摘要，长对话不截断
- **工程护栏**：命令三态审批、路径作用域拦截、修改前快照回滚、审计日志、流量计量、认证限速
- **模型接入**：7 个远端 provider（OpenAI 兼容）+ Ollama 本地模型，对话中热切换

## 快速开始

### 环境要求

- Python 3.11+（建议 conda 独立环境，见 `pyproject.toml`）
- Node.js ≥ 20.19（构建前端，Vite 8 要求 ^20.19 或 ≥22.12）

> Windows 注意：若 `where python` 指向商店占位程序，请先激活 conda 环境（`conda activate <环境名>`），或直接用环境绝对路径运行。

### 1. 安装

```bash
pip install -e .                    # 安装本项目包（luna_agent，克隆目录名任意皆可）
pip install -r requirements.txt     # Python 后端依赖（含 RAG/工具箱可选依赖）
cd frontend && npm install && npm run build  # 前端构建（dist/ 由 server 托管）
```

### 2. 启动 Web

```bash
python server.py --port 8000     # 浏览器打开 http://127.0.0.1:8000
```

> 页面提示「前端未构建」= 缺 `frontend/dist`，先执行 `npm run build`。

### 3. 前端开发模式（热更新，可选）

```bash
# 终端 A：后端
python server.py --port 8000
# 终端 B：前端 dev server（/api 自动代理到 8000）
cd frontend && npm run dev       # 浏览器打开 http://127.0.0.1:5173
```

### 4. CLI

```bash
python cli.py                          # 终端对话（默认读 config.yaml，provider=deepseek）
python cli.py --provider qwen --model qwen-plus   # 覆盖配置
python cli.py --confirm                # run/edit 前弹确认
python cli.py --phase execute          # 指定初始阶段（默认 plan）
python cli.py --fresh                  # 不恢复上次自动保存的会话
```

命令均在仓库根目录执行。首次使用需配置 LLM API Key（环境变量或启动后在界面「设置 → 模型与 API Key」填写）。

### 数据与模型（首次使用前准备，缺一项只影响对应功能）

- **语文受控题库**（`data/chinese_words.json`）：五年级字词（多音字 / 形近字 / 易错成语）的程序化出题判题数据源，**不随代码分发**（`data/` 已 gitignore）。缺失时语文出题工具不可用；自行准备 JSON（`{"items": [{"kind": "polyphone|lookalike|idiom", "question", "options", "answer", "explanation"}]}`）放入 `data/`。
- **RAG embedding 权重**：`config.yaml` 默认 `rag.model: weights/bge-small-zh-v1.5`（本地目录，不入库）。两种方式二选一：改回 `BAAI/bge-small-zh-v1.5` → 首次检索自动从 Hugging Face 下载；或从 ModelScope 拉取 bge-small-zh-v1.5 权重放到 `weights/bge-small-zh-v1.5/`。未就绪时知识库自动降级纯 BM25 检索，不阻断主流程。
- **RAG 教材**：教材 md 放 `RAG/`（版权自理，自行导入；结构分块 + 章节溯源）。

## 使用

### 教学模式

- **项目教学**：先读 `CONTEXT.md`（若存在）了解全貌，再定位文件；回答引用真实 `文件:行号`，不确定时先读取资料验证、禁止编造。
- **学科教学**：优先检索 RAG 知识库，引用教材章节原文；不暴露代码编辑类工具。

教学原则：分层讲解（直觉 → 结构 → 实例）、苏格拉底式引导（明确要求直接回答时先满足再引导）、一次讲透一个点、中文为主（术语附英文）。

### 导师人格

每位导师一个文件 `prompts/personas/{id}.md`，该目录是导师的**单一真相来源**（清单 / 中文名 / 记忆命名空间 / 工具白名单均由 frontmatter 自动发现）：

```markdown
---
id: aurora                # 小写 slug，须与文件名一致
name: 欧若拉
role: 导师
subject: 通用              # 驱动下拉显示「欧若拉【通用 · 导师】」
tagline: 曙光女神——长期路线、瓶颈疏导、闭卷复盘
tools: [read, grep, list]  # 可选工具白名单；缺省=不限制（仍受阶段只读约束）
---
负责长期路线、瓶颈疏导、闭卷复盘。……
```

### 规划 / 执行双阶段

- **plan（默认）**：只读工具（`read` / `grep` / `list` / `memory_search`），先摸清问题禁止动手。
- **execute**：开放全部工具（含 `run` / `edit` / `memory_save`），可运行命令、改代码。
- 调试闭环：`run` 失败自动注入「换方案重试」纠正，最多 `agent.max_debug_rounds`（默认 3）轮。
- 切换：CLI `/plan` `/execute`（`/phase` 查看）；Web 右上角按钮；启动参数 `--phase`。

### CLI 内置命令

| 命令 | 说明 |
|---|---|
| `/quit` | 退出 |
| `/reset` `/clear` | 清空对话历史 |
| `/tools` | 查看可用工具 |
| `/history` | 查看上下文消息数 |
| `/snapshot [原因]` | 创建快照检查点（备份所有已修改文件） |
| `/snapshots` | 列出检查点 |
| `/rollback [id]` | 回滚到指定检查点；无 id 回滚初始状态 |
| `/undo <路径>` | 撤销单个文件修改 |
| `/memory` | 列出记忆库话题 |
| `/phase` | 查看当前阶段 |
| `/plan` `/execute` | 切换阶段 |

## Web 界面

- 标题栏**模型徽章**：点击弹出快速切换菜单（多 provider / 多模型），选中即保留对话热切换；未配置 Key 的 provider 自动禁用
- **思考折叠条**：模型思考过程默认收起，点击「思考中 ›」展开查看正文（随会话历史回显）
- **附件上传**：输入框可附图片 / PDF / Word / 文本；视觉模型直接识图，非视觉模型自动降级为 `[图片]` 占位
- 左上：会话面板（保存 / 加载 / 导出 Markdown / 删除）
- 输入栏右侧：**会话模式**（学习 / 聊天，单按钮轮流切换）与**阶段**（规划 / 执行）控件；设置 / 附件 / 语音 / 发送 亦在此栏
- 顶栏：教学工具箱 `/toolbox`（见下）；管理后台 `/admin`（项目切换 / 教学链路 / 上传附件 / 导师模板 / 安全审计）
- 语音输入：Web Speech API，Chrome/Edge/Safari 可用，零后端依赖

### 设置面板

| 分区 | 内容 |
|---|---|
| 模型与 API Key | provider / 模型 / Base URL / API Key 一次保存（持久化 `api_key.json`，绑定 provider） |
| 本地模型 | Ollama 开关（免 Key，默认关；启用后模型菜单可选本地已装模型） |
| 用户头像 | 按用户上传头像（PNG/JPG/WebP/GIF），聊天气泡跟随 |
| 外观 | 预设主题 + 背景颜色 / 图案 / 透明度（浏览器 localStorage，即时生效） |
| 账号设置 | 首次创建管理员；管理员增删学员 / 重置密码（PBKDF2，改密后旧 token 全失效） |
| 关于本项目 | GitHub / 作者 / 开源协议 + 管理后台入口按钮 |

## 教学能力与工具箱

### 核心教学能力

| 能力 | 说明 |
|---|---|
| 分层讲解 | 直觉 → 工程对应 → 代码定位，引用真实 `文件:行号` |
| 逐行读码 | 以项目训练 / 业务脚本为教学轨 |
| 运行诊断 | 报错 / loss 异常 / 过拟合等排查路径 |
| 出题测验 | 基于真实设计决策分层提问；`ask_user` 选项卡片交互 + 间隔重复复习 |
| 数学辅导 | sympy 精确计算 / 分步评阅带错因 / 按难度生成 LaTeX 题型 |
| 语文字词 | 受控题库程序化出题判题（多音字 / 形近字 / 易错成语），LLM 只当「念题人」 |
| 英语辅导 | 课标出题 + 参数校验 |
| 学习路径 | `learning_path` 评估水平并生成阶段计划 |
| 绘图速写 | `render` 执行 matplotlib/cv2 绘图直接展示（AST 白名单 + 子进程隔离） |

### 教学工具箱（/toolbox，教师工作台）

- **成绩分析**：上传 csv → 平均分 / 及格率 / 分数段 / 班级对比 + 图表 + 规则结论 + 报告下载
- **教案生成**：docx 模板驱动（上传教案模板 → 识别栏目自动填写）或快速五段式（学科 × 学段 × 课题 → markdown，可编辑下载）
- **考试出卷**：docx 模板驱动（完整样例卷或空模板 + 教学资料 → 试卷 / 答案，100 分约束归一）或程序化组装（math / chinese / code，零 LLM 编造）
- **试卷批改**：标准答案 + 班级答题卷文件夹 → 客观题程序化归一判定、主观题 AI 语义判分（分批 + 失败降级"待人工"）、成绩单 csv + 批改汇总 md；按学号姓名自动去重，专用上传端点豁免限流

所有统计 / 判题以**程序化真值为准**，主观题走 LLM 语义判分并诚实标注。

## 配置（config.yaml）

所有可调参数收敛到根目录 `config.yaml`，禁止代码硬编码：

```yaml
llm:          # provider / base_url / model / api_key_env / temperature / max_tokens / context_tokens / ollama_enabled
agent:        # max_turns / max_debug_rounds / debug_retry / max_history_chars（0=按模型上下文推导）/ doom_loop_threshold
context:      # 压缩 enabled / keep_recent / aux_model（后台任务用弱模型，null=主模型）
mentors:      # 导师 → skills 清单绑定
permissions:  # 命令白名单黑名单 / 审批超时与令牌 / 可编辑文件类型 / 受保护目录
snapshot:     # 快照开关 / 目录 / 最大保留数
memory:       # 记忆开关 / 目录 / 命中数
rag:          # 开关 / 教材目录 / embedding 模型 / top_k / 分块参数
render:       # 绘图速写代码上限（max_code_chars）
logging:      # 日志开关 / 目录 / 级别
session:      # 会话自动保存恢复（开关 / 上限 / file|sqlite）
quiz / english:  # 出题开关 / 英语分年级词汇语法基准（超纲判定唯一依据）
upload:       # 附件上传（单文件/数量上限 / 截断注入长度 / PDF 提取）
learning_path:  # 学习路径开关（评估水平 → 阶段计划）
traces / profile:  # L1 事件追踪保留天数 / L3 画像合成阈值
reflect:      # 反思 enabled / frequency（always|milestone|anomaly|never）/ sediment_every_n 沉淀提示间隔
meter:        # LLM 流量计量（SQLite）
audit:        # 安全审计轨迹（SQLite，30 天自动清理）
auth:         # enabled: auto|true|false / token_ttl
security:     # 速率限制 / CSP
```

优先级：`CLI 参数 > YAML > 内置默认值`；支持 `extends` 继承。

### API Key 与认证

- **API Key**：环境变量（默认 `DEEPSEEK_API_KEY`）优先；或在 Web 设置面板填写（持久化 `api_key.json`，已 gitignore）。请勿将 `api_key.json` 提交仓库。
- **访问密码**：设置面板设置（PBKDF2 哈希落盘，明文不落盘）或环境变量 `LUNA_AGENT_PASSWORD`（优先）。`auth.enabled` 三态：`auto`（有密码则启用）/ `true`（强制）/ `false`（关闭）。启用后浏览器登录，token 24h。

### 模型 Provider

支持全部 OpenAI 兼容协议：**deepseek / kimi / qwen / glm / minimax / openai / volcengine**，另有 **ollama** 本地模型（默认关，设置面板「本地模型」分区启用）。模型名含 `vision` 自动具备识图能力（如 deepseek-v4-flash-vision-exp），可带图提问。默认模型与上下文窗口见 `config.yaml` 注释；新增 provider = `engine/llm.py` 的 `_PRESET_ROUTES` 加一行。

## 安全设计（五层防线）

1. **路径作用域**：read / grep / edit 及 run 命令引用的路径 realpath 规范化校验——`..` 穿越、symlink 逃逸、跨盘符一律拦截；run 越界即使审批通过也不放行（硬边界）。
2. **命令三态分类**：`allow`（只读白名单）直行 / `deny`（`rm -rf`、重定向、管道、`&&` 等 token 级危险模式，永不可审批）/ `ask`（其余）走审批。token 级匹配消除误伤。
3. **命令审批**：ask 级弹窗确认（120s 超时默认拒绝）；批准后 60s 同类命令免确认（git 精确到子命令）。
4. **编辑保护 + 快照**：`edit` 限 `permissions.editable_exts`，受保护目录禁止修改；每次修改前自动快照备份，可一键回滚。
5. **前端消毒**：聊天内容 DOMPurify 白名单 + 正则降级 + 转义兜底，粘贴的 HTML 不执行。

另：认证（HMAC token + PBKDF2 + 恒定时间比较 + 速率限制 + CSP 头）、审计日志（工具 / 审批 / 错误全留痕，30 天清理）、流量计量（每次 LLM 请求落 SQLite）——写失败静默跳过，不阻断教学。

## 记忆与知识库

- **记忆沉淀**：`memory_save` 沉淀典型报错与坑到 `memory/`；`memory_search` 先检索复用，话题索引注入 system prompt。
- **三层记忆**：L1 事件追踪 + L2 记忆库 + L3 学习者画像（画像含强弱项与偏好，开讲前注入）。
- **教学技能卡**：`teaching_skill_save` 沉淀经验型教学策略（学生 × 知识点维度），会话开始时注入 system prompt，回复引用即保活。
- **错题间隔重复**：`quiz_review` 按 1/3/7/30 天遗忘曲线自动召回错题重问。
- **RAG 知识库**：教材 md 放 `RAG/`，`rag_search` 检索；结构感知分块（带章节溯源）→ BM25 + bge 双路召回 → RRF 融合；索引落盘 `rag_index/`，源变更自动重建。**教材自行导入，不随代码分发**（版权自理）。
- **上下文压缩**：落盘历史永不裁剪，发送视图 = 锚定摘要 + 原文尾部；prune 免费清理旧工具结果；字符超限或实测 prompt_tokens 达预算双通道触发。

## 架构

```
luna_agent/
├── cli.py / server.py       # CLI 入口 / Web 服务（FastAPI + SSE 流式 + 会话 / 上传 / 工具箱 / 管理后台 API + 认证 + 多学员 agent 池）
├── config.yaml              # 单一 YAML 配置（优先级：CLI > YAML > 默认）
├── engine/                  # 露娜引擎（领域无关，零教学词汇；AgentCore + 主循环 hook 热插拔）
│   ├── agent.py             # AgentCore：对话 + 工具调用 + 流式 + 调试闭环 + 压缩 + Steer 注入/中断标记/token 账本
│   ├── orchestration.py     # 声明式流程编排（complete_on / on_outcome / 超时 / delay / loop）
│   ├── tools.py             # 通用工具框架
│   ├── llm.py               # LLM 后端抽象（7 provider + ollama，用量计量）
│   ├── safety.py / path_scope.py   # 命令三态审批 / 路径越界拦截
│   ├── auth.py / db.py      # 认证（HMAC + PBKDF2）/ SQLite 基础设施
│   ├── rag.py / context.py  # RAG（分块+BM25+bge+RRF）/ 上下文骨架
│   ├── snapshot.py / storage.py    # 快照回滚 / 会话存储后端协议
│   ├── uploads.py / messages.py    # 附件落盘校验（PDF/Word/图片）/ 多模态消息组装与降级
│   ├── state.py / process_guard.py # 显式任务状态机 / 子进程内存防护（Windows Job Object）
│   └── meter.py / audit.py / events.py  # 计量 / 审计 / 事件总线
├── teaching/                # 教学应用层（全部教学逻辑；通过 AgentCore 接缝注入，引擎零教学词）
│   ├── agent.py             # TeachingAgent = AgentCore + 人格/学情/阶段装配
│   ├── tools.py             # 教学工具组合工厂（ask_user / quiz_* / learning_path / 分科工具）
│   ├── math.py / chinese.py / english.py / code.py   # 分科：sympy 出题 / 受控题库 / 课标 / 运行判题
│   ├── memory_v2.py / learner_store.py   # 三层记忆 / 学员画像与错题本
│   ├── teaching_skill.py    # 教学技能卡（沉淀 / system 注入 / 运行时命中保活）
│   ├── session.py / persona.py           # 会话持久化（file/sqlite）/ 导师注册表
│   ├── render.py            # 绘图速写（matplotlib/cv2 → PNG，AST 白名单 + 内存防护）
│   ├── lesson_plan.py / lesson_plan_template.py / docx_util.py   # 教案：快速五段式 / docx 模板驱动
│   ├── exam_builder.py / exam_template.py   # 出卷：程序化组装 / docx 模板驱动（100 分归一）
│   └── grader.py / ai_grading.py / grade_analysis.py  # 客观题归一判定 / AI 语义判分 / 成绩分析
├── chains/                  # 内置教学链路模板（YAML：decompose/explain/quiz/review 信号驱动迁移）
├── data/chains/             # 用户导入的链路（管理后台写入；gitignored，按 --project-root 隔离）
├── prompts/
│   ├── system.md            # 教学总纲（人设/原则/红线/排版纪律）
│   ├── personas/            # 6 位导师（frontmatter 自动发现）
│   ├── phases.md            # 规划/执行双阶段指令
│   └── skills/              # 教学方法 30（讲解/逐行/诊断/出题/…）
├── RAG/ data/               # 教材知识库 / 题库（自行导入，不随代码分发）
├── frontend/                # React 18 + Vite + TS（npm run build → dist/ 托管）
└── tests/                   # 单元测试（pytest 全量，覆盖验收场景）
```

设计要点：**引擎与教学严格分层**——`AgentCore` 不含任何领域专属逻辑，教学行为全部通过工具装配（`tools` 属性）、系统提示与接缝钩子（turn 开始/结束、链路结束、确认进出等 no-op 覆写点）注入；教学"链"（讲解链路、测验直到全对）由声明式 YAML 驱动，非硬编码状态机。

## 扩展开发

**新增导师 = 三步**：① 新建 `prompts/personas/{id}.md`（frontmatter：`name/role/tagline/subject` 必填，`tools` 须在已知工具集内，id 与文件名一致）；② `config.yaml` 的 `mentors:` 段加一条绑定 skills；③ 运行 `python scripts/persona_eval.py --check-only` 校验（frontmatter + id 唯一性 + 白名单 + mentors 一致性）。

**新增 provider**：`engine/llm.py` 的 `_PRESET_ROUTES` 加一行。

**新增教学链路**：内置模板在 `chains/`（5 个：project-intro / concept-lesson / drill-choice / code-debug / review-srs）；**老师自己的链路**放 `data/chains/`——管理后台「教学链路管理」粘贴 YAML → 校验并预览生效内容 → 确认导入。不会写 YAML 的老师用 `docs/老师备课卡.md` 填一页纸，再跑 `python scripts/lesson_card.py <卡片文件> --id <英文名>` 确定性生成（quiz 必绑信号 / tool 步必带 on_fail / 备课步绑检索，三条硬规则由构造保证，不依赖模型）。

## 测试与验收

```bash
python -m pytest tests/ -q                  # 全量单元测试
python scripts/persona_eval.py --check-only # Persona Manifest 静态体检
python scripts/math_bench.py --fast         # 数学工具基准
python scripts/english_bench.py             # 英语出题基准（词形规则 + 结构断言）
python scripts/check_doc_paths.py           # 文档路径体检（docs/ 中仓库路径是否可达）
```

- 开源协议： Apache-2.0

<img src="./resources/bg/luna_end.png"/>
