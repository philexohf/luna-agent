import { useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Alert, Button, Input, Select, Statistic, Table, Tooltip, Upload } from 'antd'
import { BarChartOutlined, CloseOutlined, CopyOutlined, DownloadOutlined, FilePptOutlined, FileTextOutlined, ReadOutlined, SolutionOutlined, ToolOutlined } from '@ant-design/icons'
import { message } from 'antd'
import { analyzeGrades, examTemplateAnalyze, examTemplateGenerate, lessonPlanTemplateAnalyze, lessonPlanTemplateGenerate, toolboxGrade, toolboxLessonPlan, uploadFile, uploadSheet, type ExamTemplatePreview, type ExamTemplateSection, type GradeAnalysisStats, type GradeRow, type GradeStats, type PlanSectionInfo, type PlanTemplatePreview } from '../api/endpoints'
import { renderMarkdownHtml } from '../lib/markdown'

const TOOLS = [
  { key: 'plan', label: '教案生成', icon: <ReadOutlined /> },
  { key: 'exam', label: '考试出卷', icon: <SolutionOutlined /> },
  { key: 'grade', label: '试卷批改', icon: <ToolOutlined /> },
  { key: 'grades', label: '成绩分析', icon: <BarChartOutlined /> },
  { key: 'ppt', label: '教案 → PPT', icon: <FilePptOutlined />, soon: true },
  { key: 'html', label: '文档 → HTML', icon: <FileTextOutlined />, soon: true },
]

const SUBJECTS = ['数学', '语文', '英语', '编程', '通用']
const STAGES = ['小学', '初中', '高中', '大学']

function downloadText(filename: string, text: string) {
  const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  a.click()
  URL.revokeObjectURL(a.href)
}

function copyText(text: string) {
  void navigator.clipboard?.writeText(text).then(
    () => message.success('已复制'),
    () => message.error('复制失败'),
  )
}

/** 学情分析：上传 csv → 统计 + 图表 + 结论。 */
function GradeAnalysisCard() {
  const [stats, setStats] = useState<GradeAnalysisStats | null>(null)
  const [chartUrl, setChartUrl] = useState('')
  const [conclusion, setConclusion] = useState('')
  const [reportUrl, setReportUrl] = useState('')
  const [loading, setLoading] = useState(false)

  const run = async (file: File) => {
    setLoading(true)
    try {
      const r = await analyzeGrades(file)
      if (!r.ok) {
        message.error(r.error || '分析失败')
        return
      }
      setStats(r.stats ?? null)
      setChartUrl(r.chart_url ?? '')
      setConclusion(r.conclusion ?? '')
      setReportUrl(r.report_url ?? '')
      message.success(`分析完成：共 ${r.stats?.n ?? 0} 人`)
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="space-y-4">
      <Upload.Dragger
        accept=".csv,.txt"
        maxCount={1}
        disabled={loading}
        showUploadList={false}
        beforeUpload={(file) => {
          void run(file)
          return false
        }}
      >
        <p className="text-3xl">📊</p>
        <p className="text-text">点击或拖拽成绩表到此处（.csv/.txt）</p>
        <p className="text-xs text-dim">首行为表头时自动识别分数/班级列；无表头默认最后一列为分数</p>
      </Upload.Dragger>
      {stats && (
        <div className="space-y-3 rounded-lg border border-border bg-panel p-4">
          <div className="grid grid-cols-3 gap-3 sm:grid-cols-5">
            <Statistic title="人数" value={stats.n} />
            <Statistic title="平均分" value={stats.avg} />
            <Statistic title="及格率" value={stats.pass_rate} suffix="%" />
            <Statistic title="最高分" value={stats.max} />
            <Statistic title="最低分" value={stats.min} />
          </div>
          {chartUrl && <img src={chartUrl} alt="分数段分布" className="w-full rounded-md border border-border" />}
          {conclusion && (
            <Alert type="info" showIcon message="分析结论" description={<div className="whitespace-pre-line">{conclusion}</div>} />
          )}
          {stats.classes && stats.classes.length > 0 && (
            <table className="w-full border-collapse text-sm">
              <thead>
                <tr className="bg-panel text-left text-dim">
                  <th className="border border-border px-2 py-1">班级</th>
                  <th className="border border-border px-2 py-1">人数</th>
                  <th className="border border-border px-2 py-1">平均分</th>
                  <th className="border border-border px-2 py-1">及格率</th>
                </tr>
              </thead>
              <tbody>
                {stats.classes.map((c) => (
                  <tr key={c.class}>
                    <td className="border border-border px-2 py-1">{c.class}</td>
                    <td className="border border-border px-2 py-1">{c.n}</td>
                    <td className="border border-border px-2 py-1">{c.avg}</td>
                    <td className="border border-border px-2 py-1">{c.pass_rate}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {reportUrl && (
            <div className="flex gap-2">
              <Button icon={<DownloadOutlined />} href={reportUrl} download>
                下载学情报告.md
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/** 教案生成（v2.26）：Tab 1 模板驱动（docx 模板 + 课程大纲/资料 → docx 教案）；Tab 2 快速生成（markdown）。 */
function LessonPlanCard() {
  const [tab, setTab] = useState<'template' | 'quick'>('template')
  // 快速生成（markdown，保留旧能力）
  const [subject, setSubject] = useState('数学')
  const [stage, setStage] = useState('初中')
  const [topic, setTopic] = useState('')
  const [plan, setPlan] = useState('')
  const [editing, setEditing] = useState('')
  const [loading, setLoading] = useState(false)
  // 模板生成（docx）
  const [tpl, setTpl] = useState<{ file_id: string; name: string } | null>(null)
  const [mats, setMats] = useState<Array<{ file_id: string; name: string }>>([])
  const [courseName, setCourseName] = useState('')
  const [preview, setPreview] = useState<PlanTemplatePreview | null>(null)
  const [result, setResult] = useState<{ plan_url?: string; sections?: PlanSectionInfo[] } | null>(null)
  const [analyzing, setAnalyzing] = useState(false)
  const [generating, setGenerating] = useState(false)
  const tplRef = useRef<HTMLInputElement>(null)
  const matRef = useRef<HTMLInputElement>(null)

  const genQuick = async () => {
    if (!topic.trim()) {
      message.warning('请先填写课题')
      return
    }
    setLoading(true)
    try {
      const r = await toolboxLessonPlan({ subject, stage, topic: topic.trim() })
      if (!r.ok || !r.plan) {
        message.error(r.error || '生成失败')
        return
      }
      setPlan(r.plan)
      setEditing(r.plan)
      message.success('教案已生成')
    } finally {
      setLoading(false)
    }
  }

  const pickTpl = async (files: FileList | null) => {
    if (!files || !files.length) return
    const d = await uploadFile(files[0])
    if (d.ok && d.file_id) setTpl({ file_id: d.file_id, name: d.name || files[0].name })
    else message.error(`模板上传失败: ${d.error || '未知错误'}`)
    if (tplRef.current) tplRef.current.value = ''
    setPreview(null)
    setResult(null)
  }

  const pickMats = async (files: FileList | null) => {
    if (!files || !files.length) return
    for (const f of Array.from(files)) {
      const d = await uploadFile(f)
      if (d.ok && d.file_id) {
        const chip = { file_id: d.file_id, name: d.name || f.name }
        setMats((m) => [...m, chip])
      } else message.error(`${f.name} 上传失败: ${d.error || '未知错误'}`)
    }
    if (matRef.current) matRef.current.value = ''
  }

  const analyze = async () => {
    if (!tpl) return
    setAnalyzing(true)
    try {
      const r = await lessonPlanTemplateAnalyze({ template_file_id: tpl.file_id })
      if (!r.ok || !r.preview) {
        message.error(r.error || '模板解析失败')
        return
      }
      setPreview(r.preview)
      setResult(null)
      message.success('模板栏目解析完成')
    } finally {
      setAnalyzing(false)
    }
  }

  const generate = async () => {
    if (!tpl) return
    if (!courseName.trim()) {
      message.warning('请填写课程名称')
      return
    }
    setGenerating(true)
    try {
      const r = await lessonPlanTemplateGenerate({
        template_file_id: tpl.file_id,
        course_name: courseName.trim(),
        material_file_ids: mats.map((m) => m.file_id),
      })
      if (!r.ok) {
        message.error(r.error || '生成失败')
        return
      }
      setResult({ plan_url: r.plan_url, sections: r.sections })
      message.success('教案已生成')
    } finally {
      setGenerating(false)
    }
  }

  const previewHtml = useMemo(() => (editing ? renderMarkdownHtml(editing) : ''), [editing])

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2">
        <span className="text-xs font-medium text-dim">生成方式：</span>
        {(
          [
            { key: 'template', label: '模板生成（docx）' },
            { key: 'quick', label: '快速生成（markdown）' },
          ] as const
        ).map((t) => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={`rounded-md px-2.5 py-1 text-xs ${tab === t.key ? 'bg-accent/20 text-text' : 'text-dim hover:text-text'}`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === 'template' ? (
        <>
          {/* ① 模板 */}
          <div className="rounded-lg border border-border bg-panel p-3">
            <div className="mb-2 text-sm font-medium">① 教案模板（.docx）</div>
            <div className="flex flex-wrap items-center gap-2">
              <Button icon={<DownloadOutlined />} onClick={() => tplRef.current?.click()}>上传模板</Button>
              <input ref={tplRef} type="file" accept=".docx" hidden onChange={(e) => void pickTpl(e.target.files)} />
              {tpl && (
                <span className="inline-flex items-center gap-1.5 rounded-md border border-border bg-panel px-2 py-0.5 text-xs">
                  📄 {tpl.name}
                  <button className="text-dim hover:text-text" onClick={() => { setTpl(null); setPreview(null); setResult(null) }} aria-label="移除模板">×</button>
                </span>
              )}
              <span className="text-xs text-dim">识别「教学目标/重难点/教学过程/作业/反思」等栏目；表格栏目保留原样</span>
            </div>
          </div>

          {/* ② 课程与资料 */}
          <div className="rounded-lg border border-border bg-panel p-3">
            <div className="mb-2 text-sm font-medium">② 课程名称（必填）+ 大纲/课程资料（可选）</div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                placeholder="课程名称，如：一元二次方程 / 大语言模型原理"
                value={courseName}
                onChange={(e) => setCourseName(e.target.value)}
                style={{ width: 260 }}
                aria-label="课程名称"
              />
              <Button icon={<DownloadOutlined />} onClick={() => matRef.current?.click()}>上传大纲/资料</Button>
              <input ref={matRef} type="file" multiple accept=".txt,.md,.pdf,.docx,.json,.yaml,.yml,.csv,.log" hidden onChange={(e) => void pickMats(e.target.files)} />
              {mats.map((m) => (
                <span key={m.file_id} className="inline-flex items-center gap-1 rounded-md border border-border bg-panel px-2 py-0.5 text-xs">
                  📎 {m.name}
                  <button className="text-dim hover:text-text" onClick={() => setMats(mats.filter((x) => x.file_id !== m.file_id))} aria-label={`移除资料 ${m.name}`}>×</button>
                </span>
              ))}
              <span className="text-xs text-dim">无资料时由 AI 按课程名称自动生成（内容供教师审核）</span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button type="primary" icon={<ReadOutlined />} loading={analyzing} disabled={!tpl} onClick={() => void analyze()}>
              解析模板栏目
            </Button>
            <Button type="primary" loading={generating} disabled={!tpl || !courseName.trim()} onClick={() => void generate()}>
              生成教案（docx）
            </Button>
          </div>

          {/* 栏目预览 */}
          {preview && (
            <div className="rounded-lg border border-border bg-panel p-4">
              <div className="mb-2 text-sm font-medium">
                {preview.title}（{preview.mode === 'template' ? `${preview.sections.length} 个栏目` : '自由版式（AI 全文生成）'}）
              </div>
              {preview.mode === 'template' && (
                <table className="w-full text-xs">
                  <thead>
                    <tr className="border-b border-border text-left text-dim">
                      <th className="py-1">栏目</th><th>处理方式</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.sections.map((s) => (
                      <tr key={s.title} className="border-b border-border/50">
                        <td className="py-1">{s.title}</td>
                        <td>{s.has_table ? '保留模板（表格）' : 'AI 生成内容'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}

          {/* 结果 */}
          {result && result.plan_url && (
            <div className="rounded-lg border border-border bg-panel p-4">
              <div className="mb-2 text-sm font-medium">生成完成</div>
              <Button type="primary" size="small" icon={<DownloadOutlined />} href={result.plan_url} download>
                下载教案 .docx
              </Button>
              <div className="mt-2 text-xs text-dim">
                {result.sections?.map((s) => s.title).join(' ｜ ')}
              </div>
            </div>
          )}
        </>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <Select value={subject} onChange={setSubject} style={{ width: 100 }} options={SUBJECTS.map((s) => ({ value: s, label: s }))} />
            <Select value={stage} onChange={setStage} style={{ width: 90 }} options={STAGES.map((s) => ({ value: s, label: s }))} />
            <Input
              placeholder="输入课题，如：一元二次方程 / 阅读理解策略"
              value={topic}
              onChange={(e) => setTopic(e.target.value)}
              onPressEnter={() => void genQuick()}
              style={{ width: 300 }}
              aria-label="课题"
            />
            <Button type="primary" icon={<ReadOutlined />} loading={loading} onClick={() => void genQuick()}>
              生成教案
            </Button>
          </div>
          {plan && (
            <div className="space-y-2 rounded-lg border border-border bg-panel p-4">
              <div className="flex items-center gap-2">
                <Button size="small" icon={<CopyOutlined />} onClick={() => copyText(editing)}>
                  复制 Markdown
                </Button>
                <Button size="small" icon={<DownloadOutlined />} onClick={() => downloadText(`教案-${topic.trim()}.md`, editing)}>
                  下载 .md
                </Button>
                <span className="text-xs text-dim">教案可直接编辑，修改后复制/下载</span>
              </div>
              <textarea
                value={editing}
                onChange={(e) => setEditing(e.target.value)}
                rows={10}
                className="w-full rounded-md border border-border bg-panel p-3 font-mono text-xs text-text"
                aria-label="教案编辑"
              />
              <div className="rounded-md border border-border bg-panel p-3">
                <div className="mb-1 text-xs font-bold text-dim">预览（消毒渲染）</div>
                <div className="markdown-body text-sm" dangerouslySetInnerHTML={{ __html: previewHtml }} />
              </div>
            </div>
          )}
        </>
      )}
    </div>
  )
}

/** 考试出卷（v2.26 模板驱动）：上传 docx 模板 + 教学资料 → 按模板结构生成试卷/答案 docx。 */
function ExamCard() {
  const [tpl, setTpl] = useState<{ file_id: string; name: string } | null>(null)
  const [mats, setMats] = useState<Array<{ file_id: string; name: string }>>([])
  const [preview, setPreview] = useState<ExamTemplatePreview | null>(null)
  const [result, setResult] = useState<{ exam_url?: string; answer_url?: string; total_score?: number; sections?: ExamTemplateSection[] } | null>(null)
  const [analyzing, setAnalyzing] = useState(false)
  const [generating, setGenerating] = useState(false)
  const tplRef = useRef<HTMLInputElement>(null)
  const matRef = useRef<HTMLInputElement>(null)

  const TYPE_LABEL: Record<string, string> = {
    choice: '选择题', judge: '判断题', blank: '填空题', essay: '解答题', code: '编程题',
  }

  const pickTpl = async (files: FileList | null) => {
    if (!files || !files.length) return
    const d = await uploadFile(files[0])
    if (d.ok && d.file_id) setTpl({ file_id: d.file_id, name: d.name || files[0].name })
    else message.error(`模板上传失败: ${d.error || '未知错误'}`)
    if (tplRef.current) tplRef.current.value = ''
    setPreview(null)
    setResult(null)
  }

  const pickMats = async (files: FileList | null) => {
    if (!files || !files.length) return
    for (const f of Array.from(files)) {
      const d = await uploadFile(f)
      if (d.ok && d.file_id) {
        const chip = { file_id: d.file_id, name: d.name || f.name }
        setMats((m) => [...m, chip])
      } else message.error(`${f.name} 上传失败: ${d.error || '未知错误'}`)
    }
    if (matRef.current) matRef.current.value = ''
  }

  const analyze = async () => {
    if (!tpl) return
    setAnalyzing(true)
    try {
      const r = await examTemplateAnalyze({ template_file_id: tpl.file_id })
      if (!r.ok || !r.preview) {
        message.error(r.error || '模板解析失败')
        return
      }
      setPreview(r.preview)
      setResult(null)
      message.success('模板结构解析完成')
    } finally {
      setAnalyzing(false)
    }
  }

  const generate = async () => {
    if (!tpl) return
    if (!mats.length) {
      message.warning('请至少上传一个教学资料附件（教程/题库等）')
      return
    }
    setGenerating(true)
    try {
      const r = await examTemplateGenerate({ template_file_id: tpl.file_id, material_file_ids: mats.map((m) => m.file_id) })
      if (!r.ok) {
        message.error(r.error || '出卷失败')
        return
      }
      setResult({ exam_url: r.exam_url, answer_url: r.answer_url, total_score: r.total_score, sections: r.sections })
      message.success('试卷已生成（总分 100）')
    } finally {
      setGenerating(false)
    }
  }

  return (
    <div className="space-y-3">
      {/* 模板 */}
      <div className="rounded-lg border border-border bg-panel p-3">
        <div className="mb-2 text-sm font-medium">① 试卷模板（.docx）</div>
        <div className="flex flex-wrap items-center gap-2">
          <Button icon={<DownloadOutlined />} onClick={() => tplRef.current?.click()}>
            上传模板
          </Button>
          <input ref={tplRef} type="file" accept=".docx" hidden onChange={(e) => void pickTpl(e.target.files)} />
          {tpl && (
            <span className="inline-flex items-center gap-1.5 rounded-md border border-border bg-panel px-2 py-0.5 text-xs">
              📄 {tpl.name}
              <button className="text-dim hover:text-text" onClick={() => { setTpl(null); setPreview(null); setResult(null) }} aria-label="移除模板">×</button>
            </span>
          )}
          <span className="text-xs text-dim">支持「完整样例卷」或「只有题型标题的空模板」（如「一、选择题」）</span>
        </div>
      </div>

      {/* 资料 */}
      <div className="rounded-lg border border-border bg-panel p-3">
        <div className="mb-2 text-sm font-medium">② 教学资料（教程/题库，可多个）</div>
        <div className="flex flex-wrap items-center gap-2">
          <Button icon={<DownloadOutlined />} onClick={() => matRef.current?.click()}>
            上传资料
          </Button>
          <input ref={matRef} type="file" multiple accept=".txt,.md,.pdf,.docx,.json,.yaml,.yml,.csv,.log" hidden onChange={(e) => void pickMats(e.target.files)} />
          {mats.map((m) => (
            <span key={m.file_id} className="inline-flex items-center gap-1 rounded-md border border-border bg-panel px-2 py-0.5 text-xs">
              📎 {m.name}
              <button className="text-dim hover:text-text" onClick={() => setMats(mats.filter((x) => x.file_id !== m.file_id))} aria-label={`移除资料 ${m.name}`}>×</button>
            </span>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button type="primary" icon={<SolutionOutlined />} loading={analyzing} disabled={!tpl} onClick={() => void analyze()}>
          解析模板结构
        </Button>
        <Button type="primary" loading={generating} disabled={!tpl || !mats.length} onClick={() => void generate()}>
          生成试卷（100 分）
        </Button>
        <span className="text-xs text-dim">题目由 AI 依据资料按模板结构生成，题号/分值/版式程序化保证</span>
      </div>

      {/* 结构预览 */}
      {preview && (
        <div className="rounded-lg border border-border bg-panel p-4">
          <div className="mb-2 text-sm font-medium">
            {preview.title}（{preview.mode === 'sample' ? '样例卷' : '空模板'} · 共 {preview.question_count} 道示例题）
          </div>
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b border-border text-left text-dim">
                <th className="py-1">分节</th><th>题型</th><th>示例题数</th><th>分值注</th>
              </tr>
            </thead>
            <tbody>
              {preview.sections.map((s) => (
                <tr key={s.title} className="border-b border-border/50">
                  <td className="py-1">{s.title}</td>
                  <td>{TYPE_LABEL[s.type] || s.type}</td>
                  <td>{s.sample_count ?? 0}</td>
                  <td>
                    {[s.score_per ? `每题 ${s.score_per} 分` : '', s.score_total ? `共 ${s.score_total} 分` : ''].filter(Boolean).join(' / ') || '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* 结果 */}
      {result && result.exam_url && (
        <div className="rounded-lg border border-border bg-panel p-4">
          <div className="mb-2 text-sm font-medium">生成完成（总分 {result.total_score}）</div>
          <div className="flex flex-wrap gap-2">
            <Button type="primary" size="small" icon={<DownloadOutlined />} href={result.exam_url} download>
              下载试卷 .docx
            </Button>
            <Button size="small" icon={<DownloadOutlined />} href={result.answer_url} download>
              下载答案 .docx
            </Button>
          </div>
          {result.sections && (
            <div className="mt-2 text-xs text-dim">
              {result.sections.map((s) => `${s.title} ${s.count} 题 / ${s.score_total} 分`).join(' ｜ ')}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

const ANSWER_EXAMPLE = `# 标准答案（与答题卷同款格式，可选类型标注）
1. A | choice
2. 对 | judge
3. 3.14/π | blank
4. 北京;长城 | blank
5. 光合作用,叶绿体,二氧化碳 | essay | score:2
6. C`

/** 批量批改：班级答题卷文件夹 + 标准答案文件（左栏）→ 批阅结果（右栏）。 */
function GradeCard() {
  const [answerFile, setAnswerFile] = useState<{ file_id: string; name: string } | null>(null)
  const [files, setFiles] = useState<{ file_id: string; name: string }[]>([])
  const [uploading, setUploading] = useState(false)
  const [loading, setLoading] = useState(false)
  const [stats, setStats] = useState<GradeStats | null>(null)
  const [rows, setRows] = useState<GradeRow[]>([])
  const [qmap, setQmap] = useState<Record<string, string>>({})
  const [scoreUrl, setScoreUrl] = useState('')
  const [reportUrl, setReportUrl] = useState('')
  // 已见文件名（useRef 而非 state）：directory 上传对每个文件触发一次 beforeUpload，
  // 并发调用间共享同一集合——否则每次调用都基于旧 state 去重，几十份卷子被重复上传几十遍
  const seenRef = useRef(new Set<string>())

  const onFiles = async (fileList: File[]) => {
    setUploading(true)
    try {
      const pending: File[] = []
      for (const f of fileList) {
        if (seenRef.current.has(f.name)) continue
        seenRef.current.add(f.name) // 先占位：并发调用共享同一 ref，同一文件只会上传一次
        pending.push(f)
      }
      const uploaded: { file_id: string; name: string }[] = []
      const failed: string[] = []
      // 并发上传（每批 5 个）：几十份试卷串行太慢且窗口长
      for (let i = 0; i < pending.length; i += 5) {
        const batch = pending.slice(i, i + 5)
        const results = await Promise.all(batch.map((f) => uploadSheet(f)))
        results.forEach((r, j) => {
          const name = batch[j].name
          if (r.ok && r.file_id) {
            uploaded.push({ file_id: r.file_id, name })
          } else {
            failed.push(`${name}（${r.error || '上传失败'}）`)
            seenRef.current.delete(name) // 失败可重试：释放占位
          }
        })
      }
      if (uploaded.length) {
        // 统一去重后写入（防御并发/历史重复项）
        setFiles((prev) => {
          const byName = new Map<string, { file_id: string; name: string }>()
          for (const f of [...prev, ...uploaded]) byName.set(f.name, f)
          return Array.from(byName.values())
        })
        message.success(`已上传 ${uploaded.length} 份答题卷（重复文件已跳过）`)
      } else if (pending.length) {
        message.error(`上传失败（${failed.length} 份）：${failed.slice(0, 3).join('；')}${failed.length > 3 ? '…' : ''}`)
      }
    } finally {
      setUploading(false)
    }
  }

  const onAnswerFile = async (file: File) => {
    setUploading(true)
    try {
      const r = await uploadSheet(file)
      if (r.ok && r.file_id) {
        setAnswerFile({ file_id: r.file_id, name: file.name })
        message.success(`标准答案已导入：${file.name}`)
      } else {
        message.error(r.error || '上传失败')
      }
    } finally {
      setUploading(false)
    }
  }

  const run = async () => {
    if (!files.length) {
      message.warning('请先上传答题卷文件夹')
      return
    }
    if (!answerFile) {
      message.warning('请先导入标准答案文件')
      return
    }
    setLoading(true)
    try {
      const dedup = Array.from(new Map(files.map((f) => [f.name, f])).values())
      const r = await toolboxGrade({
        answer: '',
        answer_file_id: answerFile.file_id,
        files: dedup,
      })
      if (!r.ok) {
        message.error(r.error || '批改失败')
        return
      }
      setStats(r.stats ?? null)
      setRows(r.rows ?? [])
      setQmap(r.qmap ?? {})
      setScoreUrl(r.score_url ?? '')
      setReportUrl(r.report_url ?? '')
      message.success(`批改完成：${r.stats?.n ?? 0} 人`)
    } finally {
      setLoading(false)
    }
  }

  const qnos = useMemo(() => Object.keys(qmap).map(Number).sort((a, b) => a - b), [qmap])
  const subjective = useMemo(() => new Set(Object.entries(qmap).filter(([, t]) => t === 'essay' || t === 'code').map(([no]) => Number(no))), [qmap])
  const columns = [
    { title: '学生', dataIndex: 'name', key: 'name', fixed: 'left' as const, width: 110 },
    ...qnos.map((no) => ({
      title: subjective.has(no) ? `题${no}*` : `题${no}`,
      key: String(no),
      width: 52,
      render: (_: unknown, r: GradeRow) => {
        const v = r.answers[String(no)]
        if (!v) return '—'
        if (subjective.has(no)) {
          return v.graded ? <span className="font-bold">{v.score}</span> : <span className="text-dim">⏳</span>
        }
        return v.score > 0 ? '✅' : '❌'
      },
    })),
    {
      title: '总分',
      key: 'score',
      width: 60,
      render: (_: unknown, r: GradeRow) => `${r.score}/${r.max}`,
    },
    {
      title: '正确率',
      key: 'rate',
      width: 70,
      render: (_: unknown, r: GradeRow) => (r.max ? `${Math.round((r.score / r.max) * 1000) / 10}%` : '0%'),
    },
  ]

  return (
    <div className="flex items-start gap-3">
      {/* 左栏：上传区 */}
      <div className="sticky top-0 flex w-80 shrink-0 flex-col gap-3 self-start">
        <div className="space-y-2 rounded-lg border border-border bg-panel p-3">
          <div className="text-sm font-bold text-text">班级答题卷文件夹</div>
          <Upload.Dragger
            directory
            multiple
            accept=".md,.txt,.docx"
            disabled={uploading || loading}
            showUploadList={false}
            beforeUpload={(file) => {
              // directory 模式对每个文件触发一次 beforeUpload（fileList 恒为全量）——
              // 只处理当前这一个文件，去重由 onFiles 的共享 ref 兜底
              void onFiles([file as unknown as File])
              return false
            }}
          >
            <p className="text-3xl">📁</p>
            <p className="text-text">选择班级文件夹（.md / .docx 格式）</p>
          </Upload.Dragger>
          {files.length > 0 && (
            <div className="max-h-48 overflow-y-auto rounded-md border border-border bg-panel p-2 text-xs">
              {files.map((f) => (
                <div key={f.file_id} className="text-dim">
                  {f.name}
                </div>
              ))}
              <Button size="small" type="link" className="!p-0" onClick={() => {
                setFiles([])
                seenRef.current.clear()
              }}>
                清空
              </Button>
            </div>
          )}
        </div>
        <div className="space-y-2 rounded-lg border border-border bg-panel p-3">
          <div className="text-sm font-bold text-text">标准答案文件</div>
          <Upload.Dragger
            accept=".md,.txt,.docx"
            maxCount={1}
            disabled={uploading || loading}
            showUploadList={false}
            beforeUpload={(file) => {
              void onAnswerFile(file as unknown as File)
              return false
            }}
          >
            <p className="text-3xl">📄</p>
            <p className="text-text">导入标准答案文件（.md/.txt/.docx）</p>
            <p className="text-xs text-dim">暂不支持图片答案判分，需手动处理。</p>
          </Upload.Dragger>
          {answerFile ? (
            <div className="flex items-center justify-between rounded-md border border-border bg-panel p-2 text-xs">
              <span className="truncate text-accent">✅ {answerFile.name}</span>
              <Button size="small" type="link" className="!p-0" onClick={() => setAnswerFile(null)}>
                移除
              </Button>
            </div>
          ) : (
            <details className="text-xs text-dim">
              <summary>格式示例（未标注类型时自动识别：A-D→选择，对/错→判断，逗号关键词→问答）</summary>
              <pre className="mt-1 overflow-x-auto rounded-md border border-border bg-panel p-2 font-mono text-[10px]">{ANSWER_EXAMPLE}</pre>
            </details>
          )}
        </div>
        <Button type="primary" block icon={<ToolOutlined />} loading={loading || uploading} onClick={() => void run()}>
          开始批改
        </Button>
      </div>
      {/* 右栏：批阅结果 */}
      <div className="min-w-0 flex-1 space-y-3">
        {stats ? (
          <div className="space-y-3 rounded-lg border border-border bg-panel p-4">
            <div className="grid grid-cols-3 gap-3 sm:grid-cols-6">
              <Statistic title="人数" value={stats.n} />
              <Statistic title="平均分" value={stats.avg_score} suffix={`/${stats.max_score}`} />
              <Statistic title="满分" value={stats.full_marks} />
              <Statistic title="及格率" value={stats.pass_rate} suffix="%" />
              <Statistic title="题数" value={Object.keys(qmap).length} />
              {typeof stats.subjective_count === 'number' && stats.subjective_count > 0 && (
                <Statistic
                  title="主观题待人工"
                  value={stats.manual_count ?? 0}
                  suffix={`/${stats.subjective_count}`}
                />
              )}
            </div>
            {(stats.subjective_count ?? 0) > 0 && (
              <Alert
                type="info"
                showIcon
                message="主观题（简答/程序）为 AI 语义判分"
                description="与标准答案对比要点给分，报告附评分理由可人工复核；⏳ 表示截图/空白作答无法判分，待人工。"
              />
            )}
            {rows.length > 0 && (
              <Table<GradeRow>
                size="small"
                rowKey="name"
                columns={columns}
                dataSource={rows}
                pagination={false}
                scroll={{ x: true }}
              />
            )}
            {stats.top_wrong.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message="高频错题（客观题）"
                description={stats.top_wrong.map((t) => `题${t.no}（${t.type}）${t.wrong} 人答错`).join('；')}
              />
            )}
            <div className="flex gap-2">
              {scoreUrl && (
                <Button icon={<DownloadOutlined />} href={scoreUrl} download>
                  下载成绩单.csv
                </Button>
              )}
              {reportUrl && (
                <Button icon={<DownloadOutlined />} href={reportUrl} download>
                  下载批改汇总.md
                </Button>
              )}
            </div>
          </div>
        ) : (
          <div className="flex h-full min-h-[420px] items-center justify-center rounded-lg border border-dashed border-border bg-panel text-sm text-dim">
            上传班级答题卷文件夹与标准答案文件后，点击「开始批改」，批阅结果显示在这里
          </div>
        )}
      </div>
    </div>
  )
}

/** 教学工具箱（v2.18）：学情分析 / 制式教案 / 考试出卷；其余三项规划中。 */
export function ToolboxPage() {
  const navigate = useNavigate()
  const [active, setActive] = useState('grades')
  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-3 border-b border-border bg-panel px-4 py-2.5">
        <h1 className="text-base font-extrabold text-text">教学工具箱</h1>
        <div className="flex-1" />
        <Tooltip title="返回">
          <Button type="text" icon={<CloseOutlined />} aria-label="返回" onClick={() => navigate('/learn')} className="text-dim hover:text-text" />
        </Tooltip>
      </header>
      <main className="flex flex-1 overflow-hidden">
        <nav className="w-44 shrink-0 space-y-1 overflow-y-auto border-r border-border bg-panel p-3">
          {TOOLS.map((t) => (
            <button
              key={t.key}
              disabled={t.soon}
              onClick={() => setActive(t.key)}
              className={`flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm transition-colors ${
                active === t.key ? 'bg-accent/10 font-bold text-accent' : 'text-text hover:bg-panel'
              } ${t.soon ? 'cursor-not-allowed text-dim opacity-60' : ''}`}
            >
              {t.icon}
              <span className="flex-1">{t.label}</span>
              {t.soon && <span className="text-[10px] text-dim">规划中</span>}
            </button>
          ))}
        </nav>
        <div className="flex-1 overflow-y-auto p-5">
          <div className="mx-auto max-w-5xl space-y-4">
            {/* 各功能卡常驻挂载、hidden 切换：结果状态在切换间保留，直到退出工具箱页面 */}
            <div className={active === 'plan' ? '' : 'hidden'}><LessonPlanCard /></div>
            <div className={active === 'exam' ? '' : 'hidden'}><ExamCard /></div>
            <div className={active === 'grade' ? '' : 'hidden'}><GradeCard /></div>
            <div className={active === 'grades' ? '' : 'hidden'}><GradeAnalysisCard /></div>
            {TOOLS.find((t) => t.key === active)?.soon && (
              <Alert type="info" showIcon message="功能规划中" description="该功能将在后续版本提供。" />
            )}
          </div>
        </div>
      </main>
    </div>
  )
}
