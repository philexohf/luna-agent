/** 数学保护管道（v2.16 移植自老前端 static/index.html，逻辑与 tests/test_math_delims.py 规格一致）。
 *
 * 管线：normalizeBrackets（孤立 [ ] 行 → $$）→ extractMath（抽出公式，内部换行压空格；
 * 围栏代码块整体保护；裸圆括号按 LaTeX 命令白名单容错）→ marked（调用方）→ restore。
 *
 * 背景事故：模型把公式写成多行（分隔符内换行），marked breaks:true 拆成 <br>，
 * 分隔符落在不同文本节点 → KaTeX 无法匹配、每个符号挤一行。 */

const PH_START = '\uE000'
const PH_END = '\uE001'

export function normalizeMathBrackets(md: string): string {
  return md
    .replace(/^[ \t]*\[[ \t]*$/gm, () => '$$') // 回调：String.replace 的 '$$' 会被当成转义
    .replace(/^[ \t]*\][ \t]*$/gm, () => '$$')
}

/** 反引号包裹的公式解包（v2.16）：模型常把 `\(...\)`/`$$...$$` 塞进行内代码反引号，
 *  marked 会渲染成 <code>，而 KaTeX walker 刻意跳过代码（防误渲染）→ 公式不显示。
 *  仅当反引号内容本身就是数学分隔符（\( \) / \[ \] / $$ $$）才解包，普通代码不动。 */
export function unwrapBacktickMath(md: string): string {
  return md
    .replace(/`\\\(([\s\S]*?)\\\)`/g, (_, g: string) => `\\(${g}\\)`)
    .replace(/`\\\[([\s\S]*?)\\\]`/g, (_, g: string) => `$$${g}$$`)
    .replace(/`\$\$([\s\S]*?)\$\$`/g, (_, g: string) => `$$${g}$$`)
}

type MathToken =
  | { kind: 'raw'; payload: string }
  | { kind: 'math'; payload: string; display: boolean }

const INLINE_CMD =
  '\\\\(?:sin|cos|tan|cot|sec|csc|arcsin|arccos|arctan|sinh|cosh|tanh|log|ln|exp|lim|max|min' +
  '|inf|sup|deg|circ|sqrt|frac|pi|theta|alpha|beta|gamma|delta|lambda|mu|sigma|omega|Phi|Psi' +
  '|Delta|Sigma|Omega|infty|cdot|cdots|ldots|times|div|pm|mp|leq|geq|neq|approx|equiv|sum|prod' +
  '|int|partial|nabla|to|rightarrow|leftarrow|Rightarrow|Leftarrow|Leftrightarrow' +
  '|Longrightarrow|quad|qquad|left|right|langle|rangle|vert|bar|hat|vec|dot|prime|text|begin|end' +
  '|align|over|choose)\\b'

const FENCE_RE = /```[\s\S]*?(?:```|$)/
const FENCE_G = new RegExp(FENCE_RE.source, 'g')

// JS 正则字面量里未转义括号是字面量、无法作捕获组——分隔符正则用字符串显式构造
const BS = '\\\\'
const DELIM_RE = new RegExp(
  `${BS}\\(([\\s\\S]*?)${BS}\\)` + // \( ... \)  行内（组 1）
    `|${BS}\\[([\\s\\S]*?)${BS}\\]` + // \[ ... \]  块级（组 2）
    `|\\$\\$([\\s\\S]*?)\\$\\$`, // $$ ... $$  块级（组 3）
  'g',
)
const BARE_PAREN_RE = new RegExp(`\\(([^()]*${INLINE_CMD}[^()]*)\\)`, 'g')

export function extractMath(md: string): { text: string; tokens: MathToken[] } {
  const tokens: MathToken[] = []
  // 围栏内容原样保留（marked 正常渲染 <pre><code>，KaTeX 跳过 pre/code），
  // 围栏外才做数学抽取。旧实现把围栏当 raw token 还原到 HTML——marked 永远看不到 ```，
  // 代码块全部退化成字面反引号文本（v2.16 修复）。
  const extractOutside = (seg: string): string => {
    seg = seg.replace(DELIM_RE, (m, inlineBody, bracketBody, dollarBody) => {
      const raw = inlineBody ?? bracketBody ?? dollarBody ?? ''
      const body = raw.replace(/\s+/g, ' ').trim()
      if (!body) return m
      tokens.push({ kind: 'math', payload: body, display: bracketBody !== undefined || dollarBody !== undefined })
      return `${PH_START}${tokens.length - 1}${PH_END}`
    })
    seg = seg.replace(BARE_PAREN_RE, (m, body) => {
      const b = (body ?? '').replace(/\s+/g, ' ').trim()
      if (!b) return m
      tokens.push({ kind: 'math', payload: b, display: false })
      return `${PH_START}${tokens.length - 1}${PH_END}`
    })
    return seg
  }

  let out = ''
  let last = 0
  for (const m of md.matchAll(FENCE_G)) {
    const idx = m.index ?? 0
    out += extractOutside(md.slice(last, idx))
    out += m[0] // 围栏原样
    last = idx + m[0].length
  }
  out += extractOutside(md.slice(last))
  return { text: out, tokens }
}

export function restoreMath(html: string, tokens: MathToken[]): string {
  let out = html
  tokens.forEach((t, i) => {
    const repl =
      t.kind === 'raw'
        ? t.payload
        : t.display
          ? `$$${t.payload}$$`
          : `\\(${t.payload}\\)`
    out = out.split(`${PH_START}${i}${PH_END}`).join(repl)
  })
  return out
}
