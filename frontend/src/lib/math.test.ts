import { describe, expect, test } from 'vitest'
import { extractMath, normalizeMathBrackets, restoreMath, unwrapBacktickMath } from './math'

describe('unwrapBacktickMath', () => {
  test('反引号包裹的 \\(...\\) 解包', () => {
    expect(unwrapBacktickMath('公式 `\\(y = \\sin x\\)` 好')).toBe('公式 \\(y = \\sin x\\) 好')
  })

  test('反引号包裹的 $$...$$ 解包', () => {
    expect(unwrapBacktickMath('块级 `$$\\frac{\\pi}{2}$$` 结束')).toBe('块级 $$\\frac{\\pi}{2}$$ 结束')
  })

  test('反引号包裹的 \\[...\\] 解包为块级', () => {
    expect(unwrapBacktickMath('`\\[\\sin x\\]`')).toBe('$$\\sin x$$')
  })

  test('普通行内代码不动', () => {
    expect(unwrapBacktickMath('`print(x)` 和 `a = b`')).toBe('`print(x)` 和 `a = b`')
  })

  test('多行反引号公式解包（换行保留，extractMath 阶段再压空格）', () => {
    expect(unwrapBacktickMath('`\\(y\n=\n\\cos x\\)`')).toBe('\\(y\n=\n\\cos x\\)')
  })
})

describe('normalizeMathBrackets', () => {
  test('孤立 [ ] 行 → $$', () => {
    const md = '推导：\n[\n\\cos x = \\sin\\left(x + \\frac{\\pi}{2}\\right)\n]\n验证'
    expect(normalizeMathBrackets(md)).toBe(
      '推导：\n$$\n\\cos x = \\sin\\left(x + \\frac{\\pi}{2}\\right)\n$$\n验证',
    )
  })

  test('列表和行内方括号不动', () => {
    expect(normalizeMathBrackets('- [ ] 待办')).toBe('- [ ] 待办')
    expect(normalizeMathBrackets('见图[1]所示')).toBe('见图[1]所示')
  })
})

describe('math 保护管道（与 tests/test_math_delims.py 规格一致）', () => {
  test('多行块级公式换行压空格', () => {
    const md = '蓝色是 $$\ny\n=\n\\cos x\n$$ 哦'
    const { text, tokens } = extractMath(normalizeMathBrackets(md))
    expect(tokens[0]).toEqual({ kind: 'math', payload: 'y = \\cos x', display: true })
    expect(restoreMath(`<p>${text}</p>`, tokens)).toBe('<p>蓝色是 $$y = \\cos x$$ 哦</p>')
  })

  test('多行裸圆括号 → 行内公式', () => {
    const md = '把 (\n\\cos x = \\sin\nx\n+\n\\frac{\\pi}{2}\n) 代入'
    const { text, tokens } = extractMath(normalizeMathBrackets(md))
    expect(tokens[0]).toEqual({ kind: 'math', payload: '\\cos x = \\sin x + \\frac{\\pi}{2}', display: false })
    expect(restoreMath(text, tokens)).toBe('把 \\(\\cos x = \\sin x + \\frac{\\pi}{2}\\) 代入')
  })

  test('标准分隔符单行原样', () => {
    const { text, tokens } = extractMath('公式 \\(\\pi\\) 和 \\[\\sin x\\]')
    expect(tokens.map((t) => t.kind === 'math' && t.payload)).toEqual(['\\pi', '\\sin x'])
    expect(restoreMath(text, tokens)).toBe('公式 \\(\\pi\\) 和 $$\\sin x$$')
  })

  test('Windows 路径不误包', () => {
    const path = '(C:\\Users\\81502\\app.py)'
    const { text, tokens } = extractMath(path)
    expect(tokens).toEqual([])
    expect(text).toBe(path)
  })

  test('围栏代码块原样保留、外部公式正常抽取', () => {
    const md = '上文 ```python\nprint("\\frac{1}{2}")\n``` 下文 \\(x\\)'
    const { text, tokens } = extractMath(md)
    // 围栏不再 token 化：原样留在 text 里（marked 才能渲染成 <pre><code>）
    expect(text).toContain('```python')
    expect(text).toContain('print("\\frac{1}{2}")')
    // 只抽取围栏外的公式
    expect(tokens).toEqual([{ kind: 'math', payload: 'x', display: false }])
    const restored = restoreMath(text, tokens)
    expect(restored).toContain('```python')
    expect(restored).toContain('\\(x\\)')
  })
})
