import { useEffect, useMemo, useRef } from 'react'
import { highlightCode, renderMarkdownHtml, renderMathInElement } from '../lib/markdown'

/** 消息内容渲染（v2.16）：markdown + 数学保护管道 + 代码高亮 + 图像直通。 */
export function MessageContent({ content }: { content: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const html = useMemo(() => renderMarkdownHtml(content), [content])

  useEffect(() => {
    if (ref.current) {
      renderMathInElement(ref.current)
      highlightCode(ref.current)
    }
  }, [html])

  return <div ref={ref} className="break-words" dangerouslySetInnerHTML={{ __html: html }} />
}
