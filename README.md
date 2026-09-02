<img src="./resources/bg/luna_title.png"/>

# GleamLM 露娜智能体

> **v2.28** · 本地模型 Ollama 支持（默认关·界面开关·免 API Key·关闭自动回退·仅管理员可开关）· **v2.27** · hermes P2 吸收：**N 轮反思钩子**（主动沉淀 nudge）+ **压缩召回评测**（scripts/compression_recall_eval.py，金标事实 2/1/0 判分）+ **工具可用性门控**（check_fn，依赖未装配的工具 schema 零占用）+ **审批作用域三档**（本次/本会话/永久白名单 data/approved_families.yaml）+ prompt caching 量化（scripts/prompt_cache_ledger.py，静态块 97-99%，无需重构）· **v2.26** · 视觉模型（**V4-Flash 视觉·可识图**：图片附件上传/历史降级）+ 思考过程**折叠展示**（「思考中 ›」点击展开，历史回显）+ 教学工具箱**模板驱动出卷/教案生成**（docx 模板 + 资料 → 试卷/答案/教案 docx，100 分约束、课题自动填）+ 用户头像可设置 + max-tokens 截断自动续写（sticky）+ 语文字词泄底题挖空 + reflect anomaly 反思档 · 引擎能力吸收（对齐 Codex：**Steer 注入**——对话中追问/纠正立即进入当前轮不打断流程、**中断标记**模型可见、**token 账本** prefill 基线压缩触发、**Turn 恢复接续**）+ 教学链路软环节（**切换/结束保留上下文**、跳出口令「退出链路/跳出环节」、卡片式选择器）+ 引擎澄清协议（工具缺参数主动提问）+ 教学工具箱（成绩分析/教案生成/考试出卷/**试卷批改**——主观题 AI 语义判分、Word 答题卷直读）+ 教学链路（老师可编辑的链路表 + 信号驱动引擎：complete_on / on_outcome / 超时 / **delay_s 定时停顿** / **loop 真循环"直到全对"**，模板导入与实时状态徽章）+ React 前端 + 火山方舟(豆包)等多 provider · 21+ 工具（含 render 赫尔墨斯速写绘图 / english_quiz 英语课标出题）· 6 位导师人格 + 学科首席工具加载 + 自定义导师模板导入 · 多学员账号（管理员/学员独立档案，双层存储）· 三层记忆 · RAG 知识库 · 上下文压缩（对齐 OpenCode）· 会话自动保存/恢复 + 历史回显 · 命令分类+审批令牌 · 路径作用域拦截 · 认证+速率限制+CSP · 设置页面（模型/API Key 多槽/密码/外观/账号与学员/导师模板）· 语文字词程序化出题 · 计量/审计 SQLite · 模型切换菜单 + 思考模式三档（chat 快 / v4 深度推理）· 上下文计量器 · 主循环 hook 热插拔 · 输入排队（P1）· 验收映射

独立运行的通用 LLM 教学助手（不依赖 opencode）。面向任意代码项目或学科知识，可讲解概念、逐行读代码、诊断训练问题、出题测验（数学/语文字词/英语课标）、修改代码、沉淀经验。支持多学员独立档案（管理员注册学员，学员档案/错题本/学习路径跨导师共享）、自定义导师模板导入（JSON/md 双格式，仅管理员）。最终目标：教学场景中替代 OpenCode / Trae 等商业 AI 编程助手，安全标准对齐商业产品。

> 变更历史见 [CHANGELOG.md](CHANGELOG.md)，架构细节见 `docs/露娜智能体设计文档.md`。

> **项目信息**：GitHub [github.com/philexohf/luna_agent](https://github.com/philexohf/luna_agent) · 作者 Zhang Fei · 开源协议 [Apache 2.0](LICENSE)（设置面板「关于本项目」同步展示）

## 快速开始

### 环境要求

- **Python** 3.10+（建议 conda 独立环境）
- **Node.js** ≥ 18（含 npm，构建前端用；Vite 需要）

> ⚠️ Windows 注意：若 `where python` 指向 `WindowsApps\python.exe`（商店占位），先激活 conda 环境再执行命令：`conda activate <你的环境>`（如 `gleamlm`），或直接用环境绝对路径 `C:\Users\<user>\.conda\envs\gleamlm\python.exe server.py`。

### 1. 安装依赖

```bash
pip install -r requirements.txt        # Python 后端依赖
cd frontend && npm install && npm run build   # 前端依赖 + 构建产物 dist/（改前端后需重跑 npm run build）
```

### 2. 启动 Web

```bash
python server.py --port 8000
# 浏览器打开 http://127.0.0.1:8000
```

> 若 8000 显示「前端未构建」提示页 = `frontend/dist` 缺失，先执行 `cd frontend && npm run build`。

### 3. 前端开发模式（热更新，可选）

```bash
# 终端 A：后端
python server.py --port 8000
# 终端 B：前端 dev server（改代码即时生效，/api 自动代理到 8000）
cd frontend && npm run dev
# 浏览器打开 http://127.0.0.1:5173
```

### 4. 命令行（CLI）

```bash
python cli.py --provider deepseek   # 终端对话（默认读 config.yaml）
```

> 命令均在**本仓库根目录**下执行（`server.py`/`cli.py` 位于根目录）；首次使用需配置 LLM API Key（环境变量 `DEEPSEEK_API_KEY` 等，或启动后在界面「设置 → 模型与 API Key」填写）。

## 架构

```
luna_agent/
├── cli.py                  # CLI 终端对话入口
├── server.py               # Web 服务（FastAPI + SSE 流式 + 会话 CRUD + 认证中间件 + 多学员 agent 池 + 设置/计量/审计 API）
├── config.yaml             # 单一 YAML 配置（模型/权限/快照/记忆/日志/认证/安全）
├── auth_users.json         # 多学员账号（运行时生成；首个注册用户=管理员）
├── imported_personas/      # 自定义导师模板（导入生成，仅管理员；热刷新免重启）
├── chains/                 # 教学链路模板（YAML 声明式：decompose/explain/quiz/review 阶段流转 + 信号驱动迁移；5 内置模板）
├── frontend/                # React 18 + Vite + TS 前端（v2.17 重写；npm run build → dist/ 由 server 托管）
├── data/
│   └── chinese_words.json  # 语文字词受控题库（多音字/形近字/易错成语，人工核对；知识库不随代码分发，实际使用请放置/替换自有题库）
├── RAG/                    # 教学教材知识库（md/txt；索引缓存 rag_index/）
├── prompts/
│   ├── system.md           # 教学人设总纲（角色/原则/知识边界/人格纪律）
│   ├── personas/           # 导师人格清单（前端注册表自动发现；manifest 带 subject 学科 + tools 白名单）
│   ├── styles.md           # 旧人格文件（仅作缺失 personas/ 时的兼容回退）
│   ├── phases.md           # 规划/执行双阶段指令（plan 只读 / execute 全部工具）
│   └── skills/             # 教学方法 25+ 个（讲解/逐行/诊断/出题/数学/语文字词/测验间隔重复）
├── engine/                 # 露娜引擎（领域无关，零教学词；Phase B 分层，2026-08-19）
│   ├── agent.py            # AgentCore 主循环（对话 + Function Calling + 流式 + 调试闭环 + 压缩 + 流程编排集成 + Steer 注入/中断标记/token 账本）
│   ├── orchestration.py    # 声明式流程编排（链路表：complete_on/on_outcome/超时/delay/loop）
│   ├── tools.py            # 通用工具框架（read/grep/list/run/edit/write/memory_*/todo_write/rag_search）
│   ├── llm.py              # LLM 后端抽象（Route 协议/端点分离，7 provider + 连接重试 + 用量计量）
│   ├── path_scope.py       # 路径作用域验证（命令路径候选提取 + realpath 规范化 + Windows 盘符/UNC）
│   ├── safety.py           # SafetyPolicy 命令族分类 + token 级危险模式 + 审批（allow/deny/ask 三态）
│   ├── auth.py             # 通用认证（HMAC token + PBKDF2 密码哈希 + 速率限制 + 三态解析）
│   ├── db.py               # SQLite 基础设施（WAL + schema 幂等初始化）
│   ├── events.py           # EventBus 事件总线（工具/阶段/人格/审批事件发射订阅）
│   ├── meter.py            # 流量计量（LLM 用量落 SQLite，商业计费打底）
│   ├── audit.py            # 审计日志（工具/审批/错误轨迹落 SQLite，自动清理）
│   ├── storage.py          # 存储后端 ABC（MemoryBackend / SessionBackend 协议）
│   ├── snapshot.py         # 快照回滚（修改前备份 + 检查点 + 一键回滚）
│   ├── rag.py              # RAG 知识库（结构分块 + BM25 + bge 向量 + RRF 融合 + 索引持久化）
│   ├── context.py          # 上下文装配通用骨架（CONTEXT.md + docs/ 索引）
│   ├── state.py            # 显式任务状态机（idle/planning/executing/pending_confirm/rollback）
│   ├── uploads.py          # 附件上传（文本/PDF/Word .docx 提取，python-docx 按 body 顺序取段落+表格）
│   ├── process_guard.py    # 子进程内存防护（Windows Job Object，渲染/代码执行共用）
│   └── logging_setup.py    # 操作日志（按天轮转）
├── teaching/               # 教学应用层（全部教学逻辑正典位置）
│   ├── agent.py            # TeachingAgent = AgentCore + 教学装配（人格/学情/阶段/会话）
│   ├── tools.py            # 教学工具（ask_user/quiz_*/learning_path/math_*/chinese_*/english_*/code_*/render）+ make_tools 组合工厂
│   ├── config.py           # 教学应用配置（mentors/quiz/english 等教学段数据）
│   ├── compressor.py       # 上下文压缩（LLM 摘要 + 锚定摘要更新式合并，教学提示词）
│   ├── session.py          # 会话持久化（文件/SQLite 双后端 + autosave 滚动）
│   ├── persona.py          # 导师注册表（PersonaManifest 校验 + 官方/导入双目录自动发现）
│   ├── learner_store.py    # 用户层学情（memory/learner/{user}/：画像/错题本/学习路径/测验会话）
│   ├── memory.py           # 长记忆沉淀（高频报错/新手坑/案例，导师×学员 learner/ 隔离）
│   ├── memory_v2.py        # 三层记忆体系（L1 事件追踪 + L2 记忆库 + L3 学习者画像）
│   ├── user_store.py       # 多学员账号（auth_users.json；首个注册用户=管理员）
│   ├── math.py             # 数学分科（sympy 精确计算/验证/模板出题）
│   ├── chinese.py          # 语文分科（受控题库出题/程序化判题）
│   ├── english.py          # 英语分科（课标出题 + 参数校验）
│   ├── code.py             # 编程分科（出题 + 代码运行判题）
│   ├── render.py           # 绘图速写（matplotlib/cv2 → PNG）
│   ├── grade_analysis.py   # 工具箱·成绩分析（csv 解析/统计/图表/规则结论/报告）
│   ├── lesson_plan.py      # 工具箱·教案生成（五段式模板 → 服务端单次 LLM）
│   ├── exam_builder.py     # 工具箱·考试出卷（math/chinese/code 程序化真值组装试卷）
│   ├── grader.py           # 工具箱·试卷批改（卷面扫描器 + 客观题程序化判定）
│   └── ai_grading.py       # 工具箱·主观题 AI 判分（LLM 语义对比标准答案，分批/降级）
tests/                     # 单元测试（验收映射，见 docs/验收映射.md）
```

## 配置管理（单一 YAML）

所有可调参数收敛到 `luna_agent/config.yaml`，禁止代码硬编码：

```yaml
llm:          # provider / base_url / model / api_key_env / temperature / max_tokens / context_tokens（deepseek: chat=快·默认 / v4=思考模型）
agent:        # max_turns / persona_path / skills_dir / max_debug_rounds / max_history_chars（0=按模型上下文推导）
permissions:  # 命令白名单黑名单 / 审批开关与超时 / 审批令牌 ttl / 可编辑文件类型 / 受保护目录
snapshot:     # 快照开关 / 目录 / 最大保留数
memory:       # 记忆开关 / 目录 / 命中数（三层记忆体系）
rag:          # RAG 开关 / 教程目录 / embedding 模型 / top_k / 分块参数
context:      # 上下文压缩（enabled / keep_recent）
session:      # 会话自动保存/恢复（autosave 开关 / 每导师会话数上限 / 后端 file|sqlite）
logging:      # 日志开关 / 目录 / 级别
auth:         # 认证（enabled: auto|true|false / token_ttl）
security:     # 速率限制（rate_limit_per_minute）/ CSP 安全头
meter:        # LLM 流量计量（SQLite）
audit:        # 安全审计轨迹（SQLite，keep_days 自动清理）
```

优先级：`CLI 参数 > YAML > 内置默认值`。支持 `extends` 继承。

## 用法

> 环境安装与 Web 启动见上文「快速开始」。以下为常用选项。

```bash
# CLI（默认读 config.yaml，provider=deepseek）
python cli.py

# 覆盖配置
python cli.py --provider qwen --model qwen-plus
python cli.py --confirm        # run/edit 前弹确认
python cli.py --phase execute  # 指定初始阶段（默认 plan）
python cli.py --fresh          # 不恢复上次自动保存的会话（全新开始）

# Web 端（前端需已构建：cd frontend && npm run build）
python server.py --port 8000 --phase execute
python server.py --fresh       # 不恢复上次会话
# 浏览器打开 http://127.0.0.1:8000
```

## 导师人格（Persona Manifest）

每位导师一个独立文件 `prompts/personas/{id}.md`，**该目录是导师的单一真相来源**（导师清单/中文名/记忆命名空间/工具白名单全部由此发现，无硬编码）：

```markdown
---
id: aurora                    # 小写 slug，须与文件名一致
name: 欧若拉
role: 导师
subject: 通用                 # 学科标注（编程/数学/语文/英语/通用），驱动下拉显示「欧若拉【通用 · 导师】」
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
  2. Web 界面/设置面板输入（持久化到 `api_key.json`）—— 重启仍生效，已加入 `.gitignore`
  请勿将 `api_key.json` 提交到仓库或共享给他人。
- **访问密码（认证）**：设置面板里直接设置（PBKDF2 哈希落盘 `auth_secret.json`，明文不落盘），或启动前设环境变量 `LUNA_AGENT_PASSWORD`（优先）。`auth.enabled` 三态：`auto`（有密码则启用）/ `true`（强制，无密码拒绝启动）/ `false`（显式关闭）。启用后浏览器需登录（token 24h）。
- 项目环境：conda `gleamlm` 环境（`C:\Users\81502\.conda\envs\gleamlm`）。
- 依赖：`openai`（Function Calling + 流式）、`fastapi`/`uvicorn`（Web 端，可选）。

## 设置页面（v2.10）与模型快速切换（v2.11/v2.12）

Web 顶栏圆形人形按钮打开左侧设置面板，四分区；标题栏**模型徽章点击弹出快速切换菜单**（多模型 provider 展开多条，如 deepseek 的 v4-flash/v4-pro），选中即保留对话热切换：

| 分区 | 内容 |
|------|------|
| **模型** | provider 下拉（deepseek/kimi/qwen/glm/minimax/openai）+ 模型名/Base URL/上下文窗口（留空=预设）；保存后**保留对话**热切换（重建 agent + 会话自动恢复）；**未配置 Key 的 provider 禁用**（Key 绑定 provider，DeepSeek 的 Key 不能用于 qwen） |
| **API** | API Key 表单（持久化 api_key.json，绑定当前 provider） |
| **认证** | 状态显示 + 修改密码（PBKDF2 落盘，改密后旧 token 全失效） |
| **外观** | 背景颜色 + 图案（images/ 5 张图）+ 图案透明度滑块 + 预设主题（月夜/晨曦/森林/简约）；localStorage 持久化即时生效 |

## Provider 速查

| provider | base_url | 默认模型 | 上下文 |
|---|---|---|---|
| deepseek | https://api.deepseek.com | deepseek-v4-pro（另有 v4-flash 可选） | 1M |
| kimi | https://api.moonshot.cn/v1 | moonshot-v1-8k | 8K |
| qwen | https://dashscope.aliyuncs.com/compatible-mode/v1 | qwen-plus | 128K |
| glm | https://open.bigmodel.cn/api/paas/v4 | glm-4-plus | 128K |
| minimax | https://api.minimax.io/v1 | MiniMax-Text-01 | 128K |
| openai | https://api.openai.com/v1 | gpt-4o-mini | 128K |

全部 OpenAI 兼容协议，新增 provider = `engine/llm.py` 的 `_PRESET_ROUTES` 加一行。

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

## 工具安全（五层防线）

1. **路径作用域验证**（`engine/path_scope.py`）：read/grep/list/edit 与 run 命令引用的路径全部 realpath 规范化校验——`..` 穿越、symlink/junction 逃逸、Windows 盘符/UNC 越界一律拦截；run 命令的路径越界即使审批通过也不放行（硬边界）。
2. **命令三态分类**（`engine/safety.py`）：`allow`（git 只读子命令表 / 白名单前缀 / 精确命令）直接执行 / `deny`（token 级危险模式：`rm -rf`、重定向、管道、`&&` 等，**永不可审批**）/ `ask`（其余一切，含 git 写子命令与写类命令）走审批。token 级匹配消除误伤（`format` 不拦 `git format-patch`，`echo "a>b"` 不触发 `>`）；stash 仅 list/show 只读（裸 `git stash`=push 是写）。
3. **命令审批 + 审批令牌**：ask 级命令在执行阶段弹窗确认（120s 超时默认拒绝）；批准后 **60 秒内同类命令免确认**（`permissions.approve_token_ttl`，0=逐条确认；git 精确到子命令，`git commit` 的授权不连累 `git reset`）。
4. **编辑权限分级 + 快照**：`edit` 只允许 `permissions.editable_exts` 内类型，受保护目录（checkpoints/data/.git…）禁止修改；**每次修改前自动快照备份**，可一键回滚。
5. **前端 XSS 消毒**：聊天内容经 DOMPurify 白名单过滤（降级正则 + 文本转义兜底），会话标题 escHtml 转义——学生粘贴的 HTML/payload 不会被执行。

## 记忆沉淀

- `memory_save` 工具：agent 解决有价值的报错/坑后自动沉淀到 `luna_agent/memory/`。
- `memory_search` 工具：同类问题先检索记忆，不凭空猜测。
- 记忆话题索引注入 system prompt，agent 解读代码前优先查记忆。

## RAG 知识库（教程检索增强）

- `luna_agent/RAG/` 存放教材 markdown（如《第6章 大语言模型》），`rag_search` 工具检索对应章节辅助讲解。
- **知识库由使用者自行导入，不随代码分发**（`RAG/`、`data/` 同理）——教学素材版权自理，仅代码框架随仓库发布。
- 对齐工业级链路：**结构感知分块（带章节溯源）→ BM25 + bge 向量双路召回 → RRF 融合**。
- embedding 用 `BAAI/bge-small-zh-v1.5`（本地缓存，CPU 可跑）；首次构建索引落盘 `luna_agent/rag_index/`，源文档变更自动重建。
- 关停：`config.yaml` 设 `rag.enabled: false` 即隐藏 `rag_search` 工具。

## 上下文压缩（对齐 OpenCode/OpenWorker）

- **outbound view 分离**：落盘历史（canonical）永不裁剪；压缩只推进折叠边界 + 生成摘要块，发送给模型的视图 = 摘要 + 原文尾部。
- **锚定摘要**：重复压缩时旧摘要作为 `<previous-summary>` 输入，要求 LLM"更新合并"（保留仍真实/删除过时/合并新事实），摘要恒长不随压缩次数增长。
- **prune 免费清理**：压缩前机械清空最近 2 轮之外的旧工具结果（发送视图里替换为占位标记），通常能免掉一半 LLM 压缩调用。
- **双通道触发**：字符超限（上限按模型上下文窗口推导：`context_tokens × 1.2 × 0.8`，deepseek 1M → 96 万字符）或**上次实测 prompt_tokens 达预算**（provider usage 上报，比字符启发式准确）。
- LLM 压缩前推送"正在整理历史记录"提示；启动恢复时走无 LLM 的边界推进（不阻塞启动）。

## 认证与安全加固（v2.9）

- **密码登录 + HMAC token**（stdlib 自实现，零依赖）：`POST /api/login` 签发 token（TTL 24h），所有 `/api/*` 经中间件校验 `Authorization: Bearer`；密码校验用恒定时间比较防时序攻击。
- **密码存储**：PBKDF2-HMAC-SHA256（10 万次迭代 + 随机盐）哈希落盘 `auth_secret.json`（gitignored），明文不落盘；启动优先级 env > 文件。改密重建签名密钥 → 旧 token 全失效。
- **三态配置** `auth.enabled`：`auto`（有密码则启用，无则禁用+警告）/ `true`（强制，无密码拒绝启动）/ `false`（显式关闭）。
- **速率限制**：每 IP 每分钟 API 请求上限（默认 60，超限 429），内存滑动窗口实现。
- **CSP 安全头**：中间件统一注入，阻断外部脚本/图片加载；前端另有三层 XSS 消毒（DOMPurify 白名单 + 正则降级 + 文本转义兜底）。
- 未启用认证时界面显示"⚠️ 未启用认证"角标。

## 语文字词教学（程序化出题，治 LLM 自编题必错）

数学靠 sympy 程序化出题判题；语文同思路：**受控题库 `data/chinese_words.json`（人工核对，37 题）+ `chinese_quiz` 出题（不泄答案）+ `chinese_verify` 判题（按 id 比对标准答案）**。LLM 只当"念题人"——历史上自编字词题曾出现选项全对、判错正确答案的事故。技能铁律：禁止自编题、禁止自己判对错、只出"哪个正确"题。覆盖五年级高频陷阱：多音字（强/处/朝/迫/重等）、形近字（辨辩辫瓣、厉励历）、易错成语（再接再厉、迫不及待、病入膏肓等）。

## 计量与审计（v2.7/v2.8）

- **流量计量**：每次 LLM 请求落 SQLite（`meter.db` 的 `llm_usage` 表，token 统计），`GET /api/usage` 按日聚合——商业计费/用量分析打底。
- **审计日志**：工具执行结果（含 veto 拒绝）、审批请求、阶段/人格切换、错误全留痕（`audit_log` 表），`GET /api/audit` 查询；30 天自动清理。写失败静默跳过，不阻断教学。

## 会话持久化与自动恢复（v2.4/v2.5）

- 前端左侧滑入面板管理所有会话（💬 按钮打开）：一键保存为 JSON（落盘 `sessions/<导师>/<uuid>.json`）、加载历史会话、删除、导出 Markdown。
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

## 教学工具箱（v2.18/v2.19）

独立页面 `/toolbox`（学习页顶栏 🧰 入口），教师事务工作台——统计/判题全部**程序化真值**（pandas/sympy/代码执行），主观题走 LLM 语义判分并诚实标注：

- **成绩分析**：上传成绩表 csv → 自动识别分数/班级列 → 平均分/及格率/分数段/班级对比 + matplotlib 图表 + 规则结论文案 + 学情报告 .md 下载。
- **教案生成**：学科 × 学段 × 课题 → 五段式教案（教学目标/重难点/教学过程/作业/反思），服务端单次 LLM 调用，可编辑/复制/下载。
- **考试出卷**：math（模板计算）/ chinese（受控题库）/ code（模板执行）程序化组装试卷 + 答案与解析（题号连续、答案零 LLM 编造），可打印 markdown。
- **试卷批改**：标准答案文件 + 班级答题卷**文件夹**（每生一份 .md/.txt/.docx，浏览器递归遍历子目录）→
  - 卷面扫描器：真实试卷结构解析（大题标题/`标准答案：` 标记/题注分值/答案区分点防误切/全局续号对齐）
  - 客观题（选择/判断/填空）程序化归一判定（全半角/数值/对错映射、多可接受 `/`、多空 `;`）
  - 主观题（简答/程序）**AI 语义判分**：分批（10 人/批）LLM 对照标准答案要点给整数分 + 评分理由，失败降级"待人工"；截图/空白作答自动识别标 ⏳
  - 产物：成绩单 .csv（UTF-8 BOM，Excel 直开：学生×每题得分+总分+正确率）+ 批改汇总 .md（明细表 + 高频错题 + 主观题评分理由）
  - 上传走专用端点 `/api/toolbox/upload-sheet`（豁免全局限流，几十份一次传）；按学号+姓名自动去重
- 各功能卡状态在切换间保留，退出工具箱页面才释放。
- 端点（仅管理员）：`/api/toolbox/{analyze-grades, lesson-plan, exam, grade, upload-sheet}`，全部带审计。

## 引擎能力（v2.22/v2.23，对齐 Codex）

引擎层（`engine/`）领域无关的通用能力，任何领域 Agent 复用：

- **Steer 注入**：对话进行中（导师长任务执行时）直接发消息——消息进入 pending 队列，采样边界并入当前轮（顺序保持），**不再打断或排队等待**；`POST /api/steer`（无活跃 turn / 审批提问阻塞期自动回退新轮）
- **中断标记**：真正取消（断开/超时）时写入模型可见的 `[对话中断]` system 消息——模型下轮/恢复后知道上轮为何中断
- **token 账本**：上下文压缩触发用增量口径（`prompt - prefill基线 >= 可用窗口×0.8`）——大上下文模型不因固定系统开销误触发早期压缩
- **Turn 恢复接续**：自动恢复会话检测尾部中断标记 → 追加接续提示（"接着干"而非从头来）
- **澄清协议**：工具缺参数（run 缺命令/read 缺路径）主动提问（复用 ask 弹卡通道）而非瞎猜

## 教学能力

- **分层讲解**：直觉 → 工程对应 → 代码定位，回答引用真实 `文件:行号`。
- **逐行读码**：以项目训练/业务脚本为教学轨。
- **运行诊断**：报错 / loss 异常 / 过拟合等排查路径。
- **出题测验**：基于真实设计决策（如架构选型、参数取舍）分层提问；支持交互式选项（`ask_user`）和间隔重复复习（`quiz_review`）。
- **数学辅导**：`math_problem` 按难度生成 LaTeX 题型，`math_verify` 分步评阅 + 错因标注，`math_calc` 符号计算（WolframAlpha 风格）。
- **学习路径**：`learning_path` 评估当前水平，生成阶段性学习计划。
- **结构化任务**：`todo_write` 创建/更新任务列表，前端 #todoPanel 实时同步。
- **代码修改**：edit 工具修改后自动快照，回滚无忧。
- **绘图速写（v2.15）**：`render`（赫尔墨斯速写）执行 matplotlib/cv2 绘图代码并直接把图像展示在聊天里——数学函数图像、物理曲线、科学可视化、编程数据图、OpenCV 图像处理演示。`image_path` 可加载教学项目内图片（服务端校验注入变量 `img`），`code` 留空即直接展示图片。仅接受纯绘图/图像处理代码（ast 白名单：禁文件/网络/子进程/系统调用/cv2.imread/imwrite/imshow），subprocess 隔离 + 超时终止，产物落 `data/generated/`（TTL 24h 自动清理）。

## 测试与验收映射

```bash
python -m pytest tests/ -q                  # 全量单元测试（用例数以 CHANGELOG 最新条目为准，避免数字腐烂）
python scripts/persona_eval.py --check-only # Persona Manifest 静态体检
python scripts/math_bench.py --fast         # 数学工具基准
```

每个功能对应「代码面 → 验收命令」的映射表见 `docs/验收映射.md`——审计/复习直达，含真实链路抽查场景（命令越界拦截、审批令牌、会话自动恢复、导师身份切换、认证 401、语文字词题库完整性）。

<img src="./resources/bg/luna_end.png"/>
