import { Fragment, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, Input, Popover, Segmented, Select, Tooltip, message } from 'antd'
import {
  SettingOutlined,
  HistoryOutlined,
  ApartmentOutlined,
  MessageOutlined,
  FolderOutlined,
  FolderOpenOutlined,
  AppstoreOutlined,
} from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'
import { setUnauthorizedHandler } from '../api/client'
import { useUIStore } from '../store/ui'
import { useChatStore } from '../store/chat'
import { useAuthStore } from '../store/auth'
import { useChatStream } from '../hooks/useChatStream'
import { ChatBubble } from '../components/ChatBubble'
import { MessageContent } from '../components/MessageContent'
import { ChainPicker } from '../components/ChainPicker'
import { ToolCard } from '../components/ToolCard'
import { TodoPanel } from '../components/TodoPanel'
import { UsageMeter } from '../components/UsageMeter'
import { ConfirmModal, AskModal } from '../components/Dialogs'
import { SettingsPanel } from '../components/SettingsPanel'
import { SessionsPanel } from '../components/SessionsPanel'
import { StatePanel, stateColor } from '../components/StatePanel'
import { ModelMenu } from '../components/ModelMenu'
import { AttachButton, type AttachmentChip } from '../components/AttachButton'
import { VoiceInput } from '../components/VoiceInput'
import { ChainStatusBadge } from '../components/ChainStatusBadge'
import type { Persona } from '../api/types'

// 导师头像：资源文件名首字母大写（Luna.png/Artemis.png），style id 全小写；
// 首字母大写映射兼容 Linux 大小写敏感文件系统（Windows 不敏感，曾靠此掩盖）
const AVATAR = (id: string) => `/resources/avatars/${id.charAt(0).toUpperCase()}${id.slice(1)}.png`

/** 项目切换徽章（对齐旧版 meta 区）：点击弹路径表单。 */
function ProjectBadge({ projectRoot }: { projectRoot: string }) {
  const qc = useQueryClient()
  const resetChat = useChatStore((s) => s.reset)
  const [open, setOpen] = useState(false)
  const [path, setPath] = useState('')

  const browse = async () => {
    try {
      const d = await endpoints.browseFolder()
      if (d.ok && d.path) setPath(d.path)
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const apply = async () => {
    if (!path.trim()) {
      message.warning('请输入项目路径')
      return
    }
    try {
      await endpoints.setProject(path.trim())
      resetChat()  // 切换项目重建 agent，对话已重置（对齐旧版：清空界面+提示）
      message.success('项目已切换（对话已重置）')
      setPath('')
      setOpen(false)
      qc.invalidateQueries({ queryKey: ['info'] })
      qc.invalidateQueries({ queryKey: ['history'] })
      qc.invalidateQueries({ queryKey: ['sessions'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      content={
        <div className="flex w-[300px] flex-col gap-2">
          <Input size="small" value={path} onChange={(e) => setPath(e.target.value)} placeholder="项目路径" />
          <div className="flex justify-end gap-1">
            <Button size="small" icon={<FolderOpenOutlined />} onClick={() => void browse()}>
              浏览…
            </Button>
            <Button size="small" type="primary" onClick={() => void apply()}>
              切换
            </Button>
          </div>
        </div>
      }
    >
      <span
        className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border bg-control px-2.5 py-1 text-xs text-text hover:border-accent"
        title="点击切换项目"
      >
        <FolderOutlined className="text-[#8fb3ff]" />
        {projectRoot.split(/[\\/]/).pop() || projectRoot}
      </span>
    </Popover>
  )
}

export function LearnPage() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { style, setStyle, phase, setPhase, mode, setMode } = useUIStore()
  const { messages, tools, notes, busy, setMessages, addNote, reset: resetChat } = useChatStore()
  const chain = useChatStore((s) => s.chain)
  const setChain = useChatStore((s) => s.setChain)
const setShowLogin = useAuthStore((s) => s.setShowLogin)
const token = useAuthStore((s) => s.token)
const userAvatar = useAuthStore((s) => s.avatarUrl) ?? undefined
  const { send, stop, pendingConfirm, resolveConfirm, pendingAsk, resolveAsk } = useChatStream()
  const [input, setInput] = useState('')
  const [chips, setChips] = useState<AttachmentChip[]>([])
  const [ragOn, setRagOn] = useState(false)
  const [ragWarm, setRagWarm] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [sessionsOpen, setSessionsOpen] = useState(false)
  const [stateOpen, setStateOpen] = useState(false)
  const [toolsOpen, setToolsOpen] = useState(false)
  const scrollRef = useRef<HTMLDivElement>(null)

  // 401 → 登录遮罩
  useEffect(() => {
    setUnauthorizedHandler(() => setShowLogin(true))
    return () => setUnauthorizedHandler(() => {})
  }, [setShowLogin])

  const { data: info } = useQuery({ queryKey: ['info'], queryFn: endpoints.info })
  const { data: personasData } = useQuery({ queryKey: ['personas'], queryFn: endpoints.personas })
  const { data: history } = useQuery({ queryKey: ['history'], queryFn: endpoints.history })
  // 用户头像（v2.26）：可设置；未设置回退默认图
  const { data: avatarData } = useQuery({ queryKey: ['avatar'], queryFn: endpoints.avatar })
  useEffect(() => {
    if (avatarData && avatarData.url !== null) {
      useAuthStore.getState().setAvatarUrl(avatarData.url)
    } else if (avatarData && avatarData.url === null) {
      useAuthStore.getState().setAvatarUrl(null)
    }
  }, [avatarData])
  // 进页兜底同步链路状态（SSE 事件为主，此查询用于刷新后恢复徽章）
  const { data: chainStatusData } = useQuery({ queryKey: ['chainStatus'], queryFn: endpoints.chainStatus })
  useEffect(() => {
    if (chainStatusData) setChain(chainStatusData.chain ?? null)
  }, [chainStatusData, setChain])
  // 状态机当前状态：与状态面板共享缓存，3s 轮询驱动头部图标配色
  // （v2.17：后台标签页暂停轮询——不浪费限流配额）
  const { data: stateData } = useQuery({
    queryKey: ['state'],
    queryFn: endpoints.state,
    refetchInterval: () => (document.hidden ? false : 3000),
  })

  // 初始状态同步
  useEffect(() => {
    if (info) {
      setStyle(info.style)
      setPhase(info.phase)
      // 旧后端无 mode 字段 → 按 teaching 处理（不白屏、不误判成「不记录」）
      setMode(info.mode === 'casual' ? 'casual' : 'teaching')
      setRagOn(info.rag_enabled)
      setRagWarm(info.rag_warm)
      // v2.16 修复：已持有 token（登录态）时不弹遮罩——否则登录后 reload 又弹，形成循环；
      // 未登录时 info 请求本身已 401 触发 onUnauthorized 弹遮罩，此条件仅兜底
      if (info.auth_enabled && !token) setShowLogin(true)
    }
  }, [info, token, setStyle, setPhase, setMode, setShowLogin])

  // RAG 预热轮询（开启但未加载完 → 每 3s 探测，与旧版一致；
  // v2.17：后台标签页暂停，降频 2s→3s 与状态机轮询对齐以节省限流配额）
  useEffect(() => {
    if (!ragOn || ragWarm) return
    const timer = setInterval(() => {
      if (document.hidden) return
      endpoints
        .info()
        .then((d) => {
          if (d.rag_warm) setRagWarm(true)
        })
        .catch(() => {})
    }, 3000)
    return () => clearInterval(timer)
  }, [ragOn, ragWarm])

  // 历史回显（首次 + 会话加载后）
  useEffect(() => {
    if (history) setMessages(history.messages)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [history])

  // 自动滚底
  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight })
  }, [messages, tools, notes, busy])

  // Esc 关闭面板
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSettingsOpen(false)
        setSessionsOpen(false)
        setStateOpen(false)
        setToolsOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const personas: Persona[] = personasData?.personas ?? []

  const doSend = () => {
    const text = input.trim()
    if (!text) return
    setInput('')
    const attIds = chips.map((c) => c.file_id)
    const imageUrls = chips
      .filter((c) => c.file && /\.(png|jpe?g|webp|gif)$/i.test(c.name))
      .map((c) => (c.file ? URL.createObjectURL(c.file) : ''))
      .filter(Boolean)
    setChips([])
    send(text, attIds, imageUrls)
  }

  const onStyleChange = (s: string) => {
    const prev = style  // 失败回滚锚点（旧版失败会还原下拉值）
    setStyle(s)
    void endpoints
      .setStyle(s)
      .then(() => {
        // 后端 set_style 会重置对话历史（agent 层铁律：性格切换即重置）——
        // 前端同步清空并提示，否则界面显示旧对话而实际已清空（v2.16 迁移对齐）
        resetChat()
        qc.invalidateQueries({ queryKey: ['history'] })
        addNote('已切换导师，对话已重置，重新打个招呼吧~', 'info')
      })
      .catch((e) => {
        setStyle(prev)
        addNote(e.message, 'error')
      })
  }
  const onPhaseChange = (p: string) => {
    setPhase(p as 'plan' | 'execute')
    void endpoints.setPhase(p).then(() => qc.invalidateQueries({ queryKey: ['state'] })).catch((e) => addNote(e.message, 'error'))
  }
  // 会话模式切换（2026-09-14）：teaching=写学习库；casual=纯聊天不写。
  // 先乐观更新，失败回滚到旧值——模式是「是否记录我孩子说的话」，不能显示成成功却其实没切。
  const onModeChange = (m: string) => {
    const next = m === 'casual' ? 'casual' : 'teaching'
    if (next === mode) return
    const prev = mode
    setMode(next)
    void endpoints
      .setMode(next)
      .then((d) => {
        setMode(d.mode === 'casual' ? 'casual' : 'teaching')
        if (d.mode === 'casual') {
          message.info(
            d.chain_cleared
              ? '已切换到聊天模式：这次对话不写进学情，也不会出题考你；教学链路已退出'
              : '已切换到聊天模式：这次对话不写进学情，也不会出题考你',
          )
        } else {
          message.success('已切换到学习模式：学情恢复记录，导师会出题考察')
        }
        qc.invalidateQueries({ queryKey: ['info'] })
        qc.invalidateQueries({ queryKey: ['state'] })
        qc.invalidateQueries({ queryKey: ['chainStatus'] })
      })
      .catch((e) => {
        setMode(prev)
        addNote(e.message, 'error')
      })
  }
  const onRagToggle = (on: boolean) => {
    setRagOn(on)
    void endpoints
      .setRag(on)
      .then((d) => setRagWarm(!!d.rag_warm))
      .catch((e) => addNote(e.message, 'error'))
  }

  const newConversation = async () => {
    try {
      await endpoints.reset()
      resetChat()
      setChips([])
      qc.invalidateQueries({ queryKey: ['history'] })
      message.success('已开始新对话')
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  // 教学链路激活/卸载（v2.16 状态可感知；v2.20 软链路：切换保留对话上下文，不清屏）
  const onChainSelect = (name: string | undefined) => {
    if (!name) {
      void endpoints
        .deactivateChain()
        .then(() => setChain(null))
        .catch((e) => addNote(e.message, 'error'))
      return
    }
    void endpoints
      .activateChain(name)
      .then((r) => {
        if (!r.ok) {
          addNote(r.error ?? '链路激活失败', 'error')
          return
        }
        setChain(r.chain ?? null)
        qc.invalidateQueries({ queryKey: ['history'] })
        message.success(`教学链路「${r.chain?.name ?? name}」已激活，对话保留，随时可「退出链路」`, 4)
      })
      .catch((e) => addNote(e.message, 'error'))
  }

  return (
    <div className="flex h-full flex-col">
      {/* 头部（v2.16 对齐旧版布局）：标题 → 导师 → 警告 | 项目/模型徽章 → 新对话/会话/状态 → RAG → 工具 → 管理后台 */}
      <header className="flex flex-wrap items-center gap-2 border-b border-border bg-panel px-4 py-2">
        <h1 className="luna-title">GleamLM 露娜智能体</h1>
        <Select
          size="small"
          value={style}
          onChange={onStyleChange}
          style={{ width: 180 }}
          options={personas.map((p) => ({
            value: p.id,
            label: p.subject ? `${p.name}【${p.subject} · ${p.role}】` : `${p.name}【${p.role}】`,
          }))}
        />
        <div className="flex-1" />
        <ProjectBadge projectRoot={info?.project_root ?? '…'} />
        <Tooltip title="教学链路（软环节：对话保留，随时可退出）">
          <ChainPicker chain={chain} onActivate={(n) => onChainSelect(n)} onDeactivate={() => onChainSelect(undefined)} />
        </Tooltip>
        <ModelMenu />
        <Tooltip title="新对话">
          <Button size="small" icon={<MessageOutlined />} aria-label="新对话" onClick={() => void newConversation()} />
        </Tooltip>
        <Tooltip title="会话记录">
          <Button size="small" icon={<HistoryOutlined />} aria-label="会话记录" onClick={() => setSessionsOpen(true)} />
        </Tooltip>
        <Tooltip title="状态机">
          <button
            aria-label="状态机"
            onClick={() => setStateOpen(true)}
            style={{ color: stateColor(stateData?.current || 'idle') }}
            className="flex h-7 w-7 flex-none items-center justify-center rounded-md border border-border bg-panel text-sm transition-colors hover:border-accent"
          >
            <ApartmentOutlined />
          </button>
        </Tooltip>
        <Tooltip title="知识库检索">
          <button
            aria-label="知识库检索"
            onClick={() => onRagToggle(!ragOn)}
            className={`flex h-7 flex-none items-center rounded-md border border-border bg-panel px-2 text-xs font-bold transition-colors hover:border-accent ${
              !ragOn ? 'text-dim' : ragWarm ? 'text-[color:var(--execute)]' : 'animate-pulse text-[color:var(--plan)]'
            }`}
          >
            RAG
          </button>
        </Tooltip>
        <Tooltip title="教学工具箱">
          <button
            aria-label="教学工具箱"
            onClick={() => navigate('/toolbox')}
            className="flex h-7 w-7 flex-none items-center justify-center rounded-md border border-border bg-panel text-sm transition-colors hover:border-accent"
          >
            <AppstoreOutlined />
          </button>
        </Tooltip>
        {/* 调用记录：三角形展开/收起下拉（v2.16 对齐旧版 toolDropToggle） */}
        <div className="relative">
          <Tooltip title={toolsOpen ? '收起调用记录' : '展开调用记录'}>
            <button
              aria-label="调用记录"
              aria-expanded={toolsOpen}
              onClick={() => setToolsOpen((v) => !v)}
              className={`flex h-7 w-7 flex-none items-center justify-center rounded-md border border-border bg-panel text-xs transition-colors hover:border-accent ${
                toolsOpen ? 'text-accent border-accent' : 'text-dim'
              }`}
            >
              {toolsOpen ? '▼' : '▶'}
            </button>
          </Tooltip>
          {toolsOpen && (
            <div className="absolute right-0 top-full z-30 mt-1 flex max-h-[340px] w-[380px] flex-col overflow-hidden rounded-xl border border-border bg-panel shadow-lg">
              <div className="px-3 pt-2 text-xs font-bold text-dim">调用记录</div>
              <div className="overflow-y-auto px-3 py-2">
                {tools.length === 0 ? (
                  <div className="text-xs text-dim">（暂无工具调用）</div>
                ) : (
                  <div className="flex flex-col gap-1.5">
                    {tools.map((t) => (
                      <ToolCard key={t.id} entry={t} />
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </header>

      <main className="relative flex flex-1 overflow-hidden">
        <div ref={scrollRef} className="flex-1 overflow-y-auto px-5 py-4">
          <div className="mx-auto flex max-w-5xl flex-col gap-4">
            <ChainStatusBadge />
            {messages.map((m, i) => (
              <Fragment key={i}>
                {/* 思考内容独立折叠条（v2.26）：在气泡外、回答之前，「思考中 ›」收起，点击展开 */}
                {m.role === 'assistant' && m.reasoning && m.reasoning.trim() ? (
                  <details className="group w-fit max-w-[85%] rounded-lg border border-border/70 bg-bubble/50">
                    <summary className="flex cursor-pointer select-none list-none items-center gap-1.5 px-3 py-1.5 text-xs text-dim hover:text-text [&::-webkit-details-marker]:hidden">
                      思考中
                      <span className="text-[10px] leading-none transition-transform duration-150 group-open:rotate-90">›</span>
                    </summary>
                    <div className="max-h-72 overflow-y-auto whitespace-pre-wrap border-t border-border/60 px-3 py-2 font-mono text-xs leading-5 text-dim">
                      {m.reasoning}
                    </div>
                  </details>
                ) : null}
              <ChatBubble
                role={m.role === 'user' ? 'user' : 'bot'}
                avatar={m.role === 'assistant' ? AVATAR(style) : undefined}
                mentorName={personas.find((p) => p.id === style)?.name}
                phase={phase}
                style={style}
                userAvatar={userAvatar}
              >
                {m.role === 'user' ? (
                  <>
                    {m.images && m.images.length > 0 && (
                      <div className="mb-1.5 flex flex-wrap gap-2">
                        {m.images.map((src, idx) => (
                          <img
                            key={idx}
                            src={src}
                            alt="图片附件"
                            className="max-h-40 rounded-lg border border-accent/30 object-cover"
                          />
                        ))}
                      </div>
                    )}
                    {m.content}
                  </>
                ) : (
                  <MessageContent content={m.content} />
                )}
              </ChatBubble>
              </Fragment>
            ))}
            <TodoPanel />
          {notes.map((n) => (
            <div
              key={n.id}
              className={`rounded-lg px-3 py-1.5 text-xs ${
                n.kind === 'error'
                  ? 'luna-note-err bg-red-500/10'
                  : n.kind === 'queue'
                    ? 'luna-note-warn bg-amber-500/10'
                    : 'bg-accent/10 text-dim'
              }`}
            >
              {n.text}
            </div>
          ))}
          </div>
        </div>
      </main>

      {/* 已选附件小条（v2.16：随消息注入，输入栏上方） */}
      {chips.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border bg-panel px-4 py-1.5">
          <span className="text-xs text-dim">附件（随下条消息注入）：</span>
          {chips.map((c) => (
            <span
              key={c.file_id}
              className="inline-flex items-center gap-1 rounded-md border border-border bg-panel px-2 py-0.5 text-xs text-text"
            >
              {c.file && /\.(png|jpe?g|webp|gif)$/i.test(c.name) ? (
                <img
                  src={URL.createObjectURL(c.file)}
                  alt={c.name}
                  className="h-5 w-5 rounded object-cover"
                />
              ) : (
                <span aria-hidden>📎</span>
              )}
              {c.name}
              <button
                className="text-dim hover:text-text"
                onClick={() => setChips(chips.filter((x) => x.file_id !== c.file_id))}
                aria-label={`移除附件 ${c.name}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}

      {/* 聊天模式提示条（2026-09-14）：静默「不记录」比「记错了」更难被发现——
          这个提示条是设计的一部分，不是装饰，别为了整洁删掉。
          2026-09-14 文案修订：原句「教学工具已隐藏」**不属实**（当时出题/提问工具仍可见），
          且术语三套并存（学习库/学情/学习记录）、混入内部名词（画像/教法卡）。
          现改为承诺式，并统一用「学情」。 */}
      {mode === 'casual' && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-t border-border bg-panel px-4 py-1.5 text-xs text-dim">
          <span className="font-bold text-accent">聊天模式</span>
          <span>随便聊 —— 不考你、不催你学，这次对话也不会写进学情。</span>
          <span>想记录学情就切回「学习」。</span>
        </div>
      )}

      {/* 输入栏（v2.16 对齐旧版布局）：设置 → 输入框 → 模式 → 阶段 → 附件 → 语音 → 发送 → 计量条 */}
      <footer
        className={`flex items-center gap-2 border-t border-border bg-panel px-4 py-3 ${
          phase === 'plan' ? 'phase-plan' : 'phase-execute'
        } ${mode === 'casual' ? 'mode-casual' : 'mode-teaching'}`}
      >
        <Tooltip title="设置">
          <Button size="small" icon={<SettingOutlined />} aria-label="设置" onClick={() => setSettingsOpen(true)} />
        </Tooltip>
        <Input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onPressEnter={(e) => {
            if (!(e.nativeEvent as KeyboardEvent).isComposing) doSend()
          }}
          placeholder={
            busy
              ? '当前任务进行中，回车排队…'
              : mode === 'casual'
                ? '随便聊聊，不会写进学情…'
                : '问我任何问题…'
          }
          aria-label="消息输入"
          autoComplete="off"
        />
        {/* 会话模式：单按钮**轮流切换**（与头部 RAG 按钮同路数）。
            文案显示**当前**状态；tooltip 与 aria-label 用同一句、逐字一致 ——
            「现在是什么」与「点了会变成什么」都在这一句里说清，不靠用户猜，
            读屏/语音控制取到的也是同一句话。 */}
        <Tooltip
          title={
            mode === 'casual'
              ? '聊天模式不记录学情，点击切回学习模式'
              : '学习模式记录学情，点击切到聊天模式'
          }
        >
          <button
            type="button"
            aria-label={
              mode === 'casual'
                ? '聊天模式不记录学情，点击切回学习模式'
                : '学习模式记录学情，点击切到聊天模式'
            }
            aria-pressed={mode === 'casual'}
            onClick={() => onModeChange(mode === 'casual' ? 'teaching' : 'casual')}
            className={`flex flex-none items-center rounded-lg border border-border bg-panel px-3 py-2 text-xs font-bold transition-colors hover:border-accent ${
              mode === 'casual' ? 'text-dim' : 'text-accent'
            }`}
          >
            {mode === 'casual' ? '聊天' : '学习'}
          </button>
        </Tooltip>
        <div className={phase === 'plan' ? 'phase-seg-plan' : 'phase-seg-execute'}>
          <Segmented
            value={phase}
            onChange={(v) => onPhaseChange(v as string)}
            options={[
              { value: 'plan', label: '规划' },
              { value: 'execute', label: '执行' },
            ]}
          />
        </div>
        <AttachButton chips={chips} setChips={setChips} />
        <VoiceInput onText={(t) => setInput((v) => (v ? v + t : t))} />
        <button
          aria-label={busy ? '停止' : '发送'}
          title={busy ? '停止' : '发送'}
          onClick={busy ? stop : doSend}
          className={`flex h-10 w-10 flex-none items-center justify-center rounded-xl border border-border bg-panel text-xl font-black transition-colors hover:border-accent ${
            phase === 'plan' ? 'text-[color:var(--plan)]' : 'text-[color:var(--execute)]'
          }`}
        >
          {busy ? '⏹' : '⮝'}
        </button>
        <UsageMeter />
      </footer>

      <SettingsPanel open={settingsOpen} onClose={() => setSettingsOpen(false)} />
      <SessionsPanel open={sessionsOpen} onClose={() => setSessionsOpen(false)} />
      <StatePanel open={stateOpen} onClose={() => setStateOpen(false)} />

      {pendingConfirm && <ConfirmModal detail={pendingConfirm.detail} onResolve={resolveConfirm} />}
      {pendingAsk && (
        <AskModal
          question={pendingAsk.question}
          options={pendingAsk.options}
          multi={pendingAsk.multi}
          allowSkip={pendingAsk.allowSkip}
          onResolve={resolveAsk}
        />
      )}
    </div>
  )
}
