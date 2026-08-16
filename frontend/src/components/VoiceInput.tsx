import { useEffect, useRef, useState } from 'react'
import { Button, Tooltip } from 'antd'
import { AudioOutlined } from '@ant-design/icons'

/** 语音输入（v2.16 阶段 2）：Web Speech API，Chrome/Edge 内置引擎；不支持自动置灰。 */
export function VoiceInput({ onText }: { onText: (text: string) => void }) {
  const [supported] = useState<boolean>(
    () => typeof window !== 'undefined' && !!(window as any).webkitSpeechRecognition,
  )
  const [listening, setListening] = useState(false)
  const [hint, setHint] = useState('')
  const recRef = useRef<any>(null)

  useEffect(() => {
    return () => {
      try {
        recRef.current?.stop()
      } catch {
        /* ignore */
      }
    }
  }, [])

  const toggle = () => {
    if (listening) {
      recRef.current?.stop()
      setListening(false)
      return
    }
    const SR = (window as any).webkitSpeechRecognition
    const rec = new SR()
    rec.lang = 'zh-CN'
    rec.continuous = false
    rec.interimResults = true
    let finalText = ''
    rec.onresult = (e: any) => {
      let interim = ''
      for (let i = e.resultIndex; i < e.results.length; i++) {
        if (e.results[i].isFinal) finalText += e.results[i][0].transcript
        else interim += e.results[i][0].transcript
      }
      setHint(finalText + interim)
    }
    rec.onend = () => {
      setListening(false)
      if (finalText.trim()) onText(finalText.trim())
      setHint('')
    }
    rec.onerror = (e: any) => {
      setListening(false)
      setHint(e.error === 'not-allowed' ? '麦克风权限未授权' : `语音不可达: ${e.error}`)
    }
    recRef.current = rec
    try {
      rec.start()
      setListening(true)
    } catch {
      setListening(false)
      setHint('启动失败')
    }
  }

  if (!supported) return null

  return (
    <Tooltip title={listening ? '停止录音' : '语音输入（说话自动转文字）'}>
      <span>
        <Button
          icon={<AudioOutlined spin={listening} />}
          onClick={toggle}
          type={listening ? 'primary' : 'default'}
          aria-label="语音输入"
        />
        {hint && <span className="ml-1 text-xs text-dim">{hint}</span>}
      </span>
    </Tooltip>
  )
}
