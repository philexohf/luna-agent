import DOMPurify from 'dompurify'
import { marked } from 'marked'
import katex from 'katex'
import 'katex/dist/katex.min.css'
import hljs from 'highlight.js/lib/core'
import python from 'highlight.js/lib/languages/python'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import 'highlight.js/styles/github-dark.min.css'
import { extractMath, normalizeMathBrackets, restoreMath, unwrapBacktickMath } from './math'

hljs.registerLanguage('python', python)
hljs.registerLanguage('javascript', javascript)
hljs.registerLanguage('json', json)

marked.setOptions({ breaks: true })

/** markdown → 安全 HTML（数学保护管道 + DOMPurify）。 */
export function renderMarkdownHtml(md: string): string {
  md = unwrapBacktickMath(md) // 模型常用反引号包公式 → 先解包走正常管道
  const normalized = normalizeMathBrackets(md)
  const { text, tokens } = extractMath(normalized)
  let html: string
  try {
    html = marked.parse(text) as string
  } catch {
    return DOMPurify.sanitize(md.replace(/</g, '&lt;'))
  }
  html = restoreMath(html, tokens)
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } })
}

/** 在已插入 DOM 的容器上渲染 KaTeX（\\( \\)、$$，代码块排除，坏公式不崩）。 */
export function renderMathInElement(el: HTMLElement) {
  try {
    katex.render
    el.querySelectorAll<HTMLElement>('span.katex').length // noop：确认 katex 可用
  } catch {
    return
  }
  const walker = (node: Node) => {
    const children = Array.from(node.childNodes)
    children.forEach((child) => {
      if (child.nodeType === Node.TEXT_NODE && child.textContent) {
        const parent = child.parentElement
        if (parent && !parent.closest('pre,code')) {
          const text = child.textContent
          if (text.includes('\\(') || text.includes('$$') || text.includes('\\[')) {
            renderDelimsInto(child as Text)
          }
        }
      } else if (child.nodeType === Node.ELEMENT_NODE) {
        const el2 = child as HTMLElement
        if (!el2.closest('pre,code')) walker(el2)
      }
    })
  }
  walker(el)
}

/** 逐段替换文本节点内的数学分隔符为 KaTeX 输出（成对才替换，坏公式渲染红色原文）。 */
function renderDelimsInto(textNode: Text) {
  const parent = textNode.parentElement
  if (!parent) return
  const text = textNode.textContent || ''
  const parts: Array<string | { math: string; display: boolean }> = []
  // 只处理成对分隔符；不成对保持原文（流式中常见）。
  // 与 math.ts 同款字符串构造（String.raw 的转义层级和正则解析差一层，组会失效）
  const BS = '\\\\'
  const DELIM = new RegExp(
    `${BS}\\(([\\s\\S]*?)${BS}\\)|\\$\\$([\\s\\S]*?)\\$\\$`,
    'g',
  )
  let last = 0
  let m: RegExpExecArray | null
  while ((m = DELIM.exec(text))) {
    parts.push(text.slice(last, m.index))
    const body = (m[1] ?? m[2] ?? '').trim()
    if (body) parts.push({ math: body, display: m[2] !== undefined })
    else parts.push(m[0])
    last = m.index + m[0].length
  }
  if (last === 0) return
  parts.push(text.slice(last))

  const frag = document.createDocumentFragment()
  parts.forEach((p) => {
    if (typeof p === 'string') {
      frag.appendChild(document.createTextNode(p))
    } else {
      const span = document.createElement('span')
      try {
        span.innerHTML = katex.renderToString(p.math, {
          displayMode: p.display,
          throwOnError: false,
        })
      } catch {
        span.textContent = p.display ? `$$${p.math}$$` : `\\(${p.math}\\)`
      }
      frag.appendChild(span)
    }
  })
  parent.replaceChild(frag, textNode)
}

/** 代码高亮（hljs 仅注册常用语言）。含「中文+框线」的图解块用专用字体（CJK 双宽/框线单宽对齐），
 *  否则竖线错位；这类块跳过 hljs（高亮无意义且可能加 span 干扰对齐）。 */
export function highlightCode(el: HTMLElement) {
  el.querySelectorAll<HTMLElement>('pre code').forEach((block) => {
    const text = block.textContent || ''
    const isCjkDiagram = /[│┌┐└┘─├┤┬┴▼▲◆]/.test(text) && /[\u4e00-\u9fff]/.test(text)
    if (isCjkDiagram) {
      block.classList.add('code-diagram')
      return
    }
    try {
      hljs.highlightElement(block)
    } catch {
      /* 未注册语言跳过 */
    }
  })
}
