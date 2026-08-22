import { useCallback, useRef, useState } from 'react'
import { chatStream, endpoints, steerChat } from '../api/endpoints'
import { notifyUnauthorized } from '../api/client'
import type { StreamEvent } from '../api/types'
import { useChatStore } from '../store/chat'

const QUEUE_MAX = 3

/** 聊天流驱动（v2.16 阶段 1）：SSE 解析 + 输入排队 + 取消 + 审批/提问分发。
 *  返回 { send, stop, pendingAsk, pendingConfirm, resolveAsk, resolveConfirm }。 */
export function useChatStream() {
  const [pendingConfirm, setPendingConfirm] = useState<{ id: string; detail: string } | null>(null)
  const [pendingAsk, setPendingAsk] = useState<{
    id: string
    question: string
    options: string[]
    multi: boolean
    allowSkip: boolean
  } | null>(null)

  const abortRef = useRef<AbortController | null>(null)
  const queueRef = useRef<Array<{ text: string; attachments: string[]; images?: string[] }>>([])

  const handleEvent = useCallback((ev: StreamEvent) => {
    const store = useChatStore.getState()
    if (ev._ev === 'reason' && ev.content) {
      // 思考过程（v2.26）：必须优先于 text 分支——reason 事件同样携带 content 字段，
      // 否则会被当成回复正文追加进消息（思考文本直接显示在气泡里）
      useChatStore.getState().appendReasoning(ev.content)
    } else if (ev.content !== undefined) {
      // 流式分片追加到最后一条 assistant 消息（旧前端累积进同一气泡——每个 chunk 新建气泡会变成一字一行）
      const last = store.messages[store.messages.length - 1]
      if (last && last.role === 'assistant') {
        store.setMessages([...store.messages.slice(0, -1), { ...last, content: last.content + ev.content }])
      } else {
        store.addAssistant(ev.content)
      }
    } else if (ev._ev === 'tool_start' && ev.id) {
      store.toolStart(ev.id, ev.name || '工具', ev.args || '{}')
    } else if (ev._ev === 'tool' && ev.id) {
      store.toolDone(ev.id, ev.status || 'success')
    } else if (ev._ev === 'todo' && ev.items) {
      store.setTodos(ev.items)
    } else if (ev._ev === 'image' && ev.urls) {
      // 图像以 markdown 引用并入最后一条 assistant 消息（若尚无则新建）
      const imgMd = ev.urls.map((u) => `![图](${u})`).join('\n')
      const { messages, addAssistant } = useChatStore.getState()
      const last = messages[messages.length - 1]
      if (last && last.role === 'assistant') {
        useChatStore.setState({
          messages: [...messages.slice(0, -1), { ...last, content: last.content + '\n' + imgMd }],
        })
      } else {
        addAssistant(imgMd)
      }
    } else if (ev._ev === 'confirm' && ev.id) {
      setPendingConfirm({ id: ev.id, detail: ev.detail || '' })
    } else if (ev._ev === 'ask' && ev.id) {
      setPendingAsk({
        id: ev.id,
        question: ev.question || '',
        options: ev.options || [],
        multi: !!ev.multi,
        allowSkip: ev.allow_skip !== false,
      })
    } else if (ev._ev === 'chain') {
      // 链路状态（v2.16 状态可感知）：步骤迁移实时推送；null = 链路结束
      const prev = useChatStore.getState().chain
      store.setChain(ev.chain ?? null)
      if (!ev.chain && prev) {
        // 软链路（v2.20）：结束≠清屏——提示可继续对话/切换，工具已恢复
        store.addNote('教学链路已结束，可继续对话（工具已恢复）或切换新链路', 'info')
      }
    } else if (ev.message) {
      const msg = ev.message
      // 视觉模型提示：图片发给不支持图片的模型 / 无效图片，DeepSeek 返回 400。
      const friendly = /does not support image|image_url|unsupported image|invalid.*image|不支持.*图片/i.test(msg)
        ? '当前模型不支持该图片（请切换视觉模型，或检查图片是否有效）'
        : msg
      store.addNote(friendly, 'error')
    } else if (ev.info) {
      store.addNote(ev.info, 'info')
    }
  }, [])

  const run = useCallback(
    async (item: { text: string; attachments: string[]; images?: string[] }) => {
      const store = useChatStore.getState()
      store.setBusy(true)
      store.setQueueLength(queueRef.current.length)
      store.addUser(item.text, item.images)
      store.addAssistant('')
      const controller = new AbortController()
      abortRef.current = controller
      try {
        const resp = await chatStream(item.text, item.attachments, controller.signal)
        if (resp.status === 401) {
          // 裸 fetch 不经过 api() 封装，手动触发登录遮罩（token 过期时对齐其他接口行为）
          notifyUnauthorized()
        }
        if (!resp.ok) {
          let errText = `服务异常（${resp.status}）`
          try {
            const d = await resp.json()
            errText = d.error || d.detail || errText
          } catch {
            /* 非 JSON */
          }
          const s = useChatStore.getState()
          s.addNote(errText, 'error')
          return
        }
        const reader = resp.body!.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const events = buffer.split('\n\n')
          buffer = events.pop()!
          for (const ev of events) {
            for (const line of ev.split('\n')) {
              if (!line.startsWith('data: ')) continue
              try {
                const data = JSON.parse(line.slice(6)) as StreamEvent
                handleEvent(data)
              } catch {
                /* 跳过坏行 */
              }
            }
          }
        }
      } catch (e) {
        if ((e as Error).name === 'AbortError') {
          // 用户主动停止：后端 worker 仍在收尾（工具可能已被中断）——前端把挂起的工具卡收尾
          const s = useChatStore.getState()
          s.interruptPendingTools()
          s.addNote('已中断', 'info')
        } else {
          useChatStore.getState().addNote((e as Error).message, 'error')
        }
      } finally {
        const s = useChatStore.getState()
        s.setBusy(false)
        abortRef.current = null
        queueRef.current.shift()
        s.setQueueLength(queueRef.current.length)
        // 队列清空：移除排队状态提示（queue 类型不自动消失）
        if (queueRef.current.length === 0) s.removeNotes('queue')
        // 兜底同步链路状态（SSE 事件为主，此处在流结束后对齐最终态——防丢包/手动 API 激活不同步）
        void endpoints
          .chainStatus()
          .then((r) => {
            if (r.ok) useChatStore.getState().setChain(r.chain ?? null)
          })
          .catch(() => {})
        // 队列继续
        const next = queueRef.current[0]
        if (next) void run(next)
      }
    },
    [handleEvent],
  )

  const send = useCallback(
    (text: string, attachments: string[] = [], images?: string[]) => {
      const item = { text, attachments, images }
      if (useChatStore.getState().busy) {
        // Steer 注入（v2.23）：turn 活跃时消息立即进入当前轮（旧流继续输出），替代排队
        void steerChat(text, attachments).then((r) => {
          if (r.steered) {
            useChatStore.getState().addUser(text, images)
            useChatStore.getState().removeNotes('queue')
            return
          }
          // 注入不可用（无活跃 turn / 阻塞期）：回退排队
          if (queueRef.current.length >= QUEUE_MAX) {
            useChatStore.getState().addNote(`排队已满（最多 ${QUEUE_MAX} 条），请等当前任务完成`, 'queue')
            return
          }
          queueRef.current.push(item)
          useChatStore.getState().setQueueLength(queueRef.current.length)
          useChatStore.getState().addNote(`⏳ 已排队（第 ${queueRef.current.length}/${QUEUE_MAX} 条）`, 'queue')
        })
        return
      }
      queueRef.current.push(item)
      void run(item)
    },
    [run],
  )

  const stop = useCallback(() => {
    abortRef.current?.abort()
  }, [])

  const resolveConfirm = useCallback(
    (allow: boolean) => {
      if (pendingConfirm) void endpoints.confirm(pendingConfirm.id, allow)
      setPendingConfirm(null)
    },
    [pendingConfirm],
  )

  const resolveAsk = useCallback(
    (answer: string | null, skipped: boolean) => {
      if (pendingAsk) void endpoints.answer(pendingAsk.id, answer, skipped)
      setPendingAsk(null)
    },
    [pendingAsk],
  )

  return { send, stop, pendingConfirm, resolveConfirm, pendingAsk, resolveAsk }
}
