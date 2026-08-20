import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Alert, Button, Collapse, Input, InputNumber, Select, Statistic, Table, Tooltip, Upload } from 'antd'
import { BarChartOutlined, CloseOutlined, CopyOutlined, DownloadOutlined, FilePptOutlined, FileTextOutlined, ReadOutlined, SolutionOutlined, ToolOutlined } from '@ant-design/icons'
import { message } from 'antd'
import { analyzeGrades, toolboxExam, toolboxGrade, toolboxLessonPlan, uploadFile, type GradeAnalysisStats, type GradeRow, type GradeStats } from '../api/endpoints'
import { renderMarkdownHtml } from '../lib/markdown'

const TOOLS = [
  { key: 'grades', label: '成绩分析', icon: <BarChartOutlined /> },
  { key: 'plan', label: '教案生成', icon: <ReadOutlined /> },
  { key: 'exam', label: '考试出卷', icon: <SolutionOutlined /> },
  { key: 'grade', label: '试卷批改', icon: <ToolOutlined /> },
  { key: 'ppt', label: '教案 → PPT', icon: <FilePptOutlined />, soon: true },
  { key: 'html', label: '文档 → HTML', icon: <FileTextOutlined />, soon: true },
]

const SUBJECTS = ['数学', '语文', '英语', '编程', '通用']
const STAGES = ['小学', '初中', '高中', '高职']
const EXAM_SUBJECTS = [
  { value: 'math', label: '数学' },
  { value: 'chinese', label: '语文' },
  { value: 'code', label: '编程' },
]
const EXAM_KINDS = [
  { value: 'all', label: '综合' },
  { value: 'linear', label: '解方程（一元一次）' },
  { value: 'quadratic', label: '解方程（一元二次）' },
  { value: 'fraction', label: '化简分数' },
  { value: 'percent', label: '百分数' },
  { value: 'arithmetic', label: '四则运算' },
]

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

/** 制式教案：五段式模板生成，可编辑/复制/下载。 */
function LessonPlanCard() {
  const [subject, setSubject] = useState('数学')
  const [stage, setStage] = useState('初中')
  const [topic, setTopic] = useState('')
  const [plan, setPlan] = useState('')
  const [editing, setEditing] = useState('')
  const [loading, setLoading] = useState(false)

  const gen = async () => {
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

  const previewHtml = useMemo(() => (editing ? renderMarkdownHtml(editing) : ''), [editing])

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select value={subject} onChange={setSubject} style={{ width: 100 }} options={SUBJECTS.map((s) => ({ value: s, label: s }))} />
        <Select value={stage} onChange={setStage} style={{ width: 90 }} options={STAGES.map((s) => ({ value: s, label: s }))} />
        <Input
          placeholder="输入课题，如：一元二次方程 / 阅读理解策略"
          value={topic}
          onChange={(e) => setTopic(e.target.value)}
          onPressEnter={() => void gen()}
          style={{ width: 300 }}
          aria-label="课题"
        />
        <Button type="primary" icon={<ReadOutlined />} loading={loading} onClick={() => void gen()}>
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
    </div>
  )
}

/** 考试出卷：程序化真值组装试卷 + 答案。 */
function ExamCard() {
  const [subject, setSubject] = useState('math')
  const [count, setCount] = useState(5)
  const [kind, setKind] = useState('all')
  const [exam, setExam] = useState('')
  const [answer, setAnswer] = useState('')
  const [loading, setLoading] = useState(false)

  const gen = async () => {
    setLoading(true)
    try {
      const r = await toolboxExam({ subject, count, kind })
      if (!r.ok || !r.exam) {
        message.error(r.error || '出卷失败')
        return
      }
      setExam(r.exam)
      setAnswer(r.answer ?? '')
      message.success('试卷已生成')
    } finally {
      setLoading(false)
    }
  }

  const examHtml = useMemo(() => renderMarkdownHtml(exam), [exam])
  const answerHtml = useMemo(() => renderMarkdownHtml(answer), [answer])

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Select value={subject} onChange={setSubject} style={{ width: 100 }} options={EXAM_SUBJECTS} />
        <InputNumber value={count} onChange={(v) => setCount(v ?? 5)} min={1} max={10} aria-label="题数" />
        <Select value={kind} onChange={setKind} style={{ width: 190 }} options={EXAM_KINDS} />
        <Button type="primary" icon={<SolutionOutlined />} loading={loading} onClick={() => void gen()}>
          生成试卷
        </Button>
        <span className="text-xs text-dim">题目与答案由程序化生成器计算/执行得到，非 AI 编造</span>
      </div>
      {exam && (
        <div className="space-y-2 rounded-lg border border-border bg-panel p-4">
          <div className="flex items-center gap-2">
            <Button size="small" icon={<CopyOutlined />} onClick={() => copyText(exam)}>
              复制试卷
            </Button>
            <Button size="small" icon={<DownloadOutlined />} onClick={() => downloadText('试卷.md', exam)}>
              下载试卷 .md
            </Button>
            <Button size="small" icon={<CopyOutlined />} onClick={() => answer && copyText(answer)}>
              复制答案
            </Button>
          </div>
          <div className="rounded-md border border-border bg-panel p-3">
            <div className="markdown-body text-sm" dangerouslySetInnerHTML={{ __html: examHtml }} />
          </div>
          <Collapse
            ghost
            items={[{ key: 'ans', label: '参考答案与解析', children: <div className="markdown-body text-sm" dangerouslySetInnerHTML={{ __html: answerHtml }} /> }]}
          />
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

/** 批量批改：标准答案文件 + 班级答题卷文件夹（每生一份 md）→ 判定 + 成绩单 csv + 报告。 */
function GradeCard() {
  const [answerText, setAnswerText] = useState('')
  const [answerFile, setAnswerFile] = useState<{ file_id: string; name: string } | null>(null)
  const [files, setFiles] = useState<{ file_id: string; name: string }[]>([])
  const [uploading, setUploading] = useState(false)
  const [loading, setLoading] = useState(false)
  const [stats, setStats] = useState<GradeStats | null>(null)
  const [rows, setRows] = useState<GradeRow[]>([])
  const [qmap, setQmap] = useState<Record<string, string>>({})
  const [scoreUrl, setScoreUrl] = useState('')
  const [reportUrl, setReportUrl] = useState('')

  const onFiles = async (fileList: File[]) => {
    setUploading(true)
    const uploaded: { file_id: string; name: string }[] = []
    for (const f of fileList) {
      const r = await uploadFile(f)
      if (r.ok && r.file_id) uploaded.push({ file_id: r.file_id, name: f.name })
    }
    setFiles((prev) => [...prev, ...uploaded])
    setUploading(false)
    if (uploaded.length) message.success(`已上传 ${uploaded.length} 份答题卷`)
  }

  const onAnswerFile = async (file: File) => {
    setUploading(true)
    try {
      const r = await uploadFile(file)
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
    if (!answerFile && !answerText.trim()) {
      message.warning('请先导入标准答案文件（或粘贴文本）')
      return
    }
    setLoading(true)
    try {
      const r = await toolboxGrade({
        answer: answerText,
        answer_file_id: answerFile?.file_id ?? '',
        files,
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
  const columns = [
    { title: '学生', dataIndex: 'name', key: 'name', fixed: 'left' as const, width: 90 },
    ...qnos.map((no) => ({
      title: `题${no}`,
      key: String(no),
      width: 46,
      render: (_: unknown, r: GradeRow) => (r.answers[String(no)] === true ? '✅' : '❌'),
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
    <div className="space-y-3">
      <div className="grid gap-3 md:grid-cols-2">
        <div className="space-y-2">
          <div className="text-sm font-bold text-text">标准答案文件（与答题卷同款格式）</div>
          <Upload.Dragger
            accept=".md,.txt"
            maxCount={1}
            disabled={uploading || loading}
            showUploadList={false}
            beforeUpload={(file) => {
              void onAnswerFile(file as unknown as File)
              return false
            }}
          >
            <p className="text-3xl">📄</p>
            <p className="text-text">导入标准答案文件（.md/.txt）</p>
            <p className="text-xs text-dim">格式与答题卷相同：1. A；可选项型标注：1. A | choice</p>
          </Upload.Dragger>
          {answerFile ? (
            <div className="flex items-center justify-between rounded-md border border-border bg-panel p-2 text-xs">
              <span className="text-accent">✅ {answerFile.name}</span>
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
          <div className="text-xs text-dim">或直接粘贴标准答案文本（可选，与文件二选一）：</div>
          <textarea
            value={answerText}
            onChange={(e) => setAnswerText(e.target.value)}
            rows={3}
            className="w-full rounded-md border border-border bg-panel p-3 font-mono text-xs text-text"
            placeholder={'1. A | choice\n2. 对 | judge\n3. 3.14/π | blank'}
            aria-label="标准答案文本"
          />
        </div>
        <div className="space-y-2">
          <div className="text-sm font-bold text-text">班级答题卷文件夹</div>
          <Upload.Dragger
            directory
            multiple
            accept=".md,.txt"
            disabled={uploading || loading}
            showUploadList={false}
            beforeUpload={(_file, fileList) => {
              void onFiles(fileList.map((f) => f as unknown as File))
              return false
            }}
          >
            <p className="text-3xl">📁</p>
            <p className="text-text">选择班级文件夹（每生一份 .md 答题卷）</p>
            <p className="text-xs text-dim">文件名=学生名；答题卷格式：1. A / 2. 对 / 3. 3.14 / 4. 问答题答案</p>
          </Upload.Dragger>
          {files.length > 0 && (
            <div className="max-h-40 overflow-y-auto rounded-md border border-border bg-panel p-2 text-xs">
              {files.map((f) => (
                <div key={f.file_id} className="text-dim">
                  {f.name}
                </div>
              ))}
              <Button size="small" type="link" className="!p-0" onClick={() => setFiles([])}>
                清空
              </Button>
            </div>
          )}
        </div>
      </div>
      <Button type="primary" icon={<ToolOutlined />} loading={loading || uploading} onClick={() => void run()}>
        开始批改
      </Button>
      {stats && (
        <div className="space-y-3 rounded-lg border border-border bg-panel p-4">
          <div className="grid grid-cols-3 gap-3 sm:grid-cols-5">
            <Statistic title="人数" value={stats.n} />
            <Statistic title="平均分" value={stats.avg_score} suffix={`/${stats.max_score}`} />
            <Statistic title="满分" value={stats.full_marks} />
            <Statistic title="及格率" value={stats.pass_rate} suffix="%" />
            <Statistic title="题数" value={Object.keys(qmap).length} />
          </div>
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
              message="高频错题"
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
      )}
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
          <div className="mx-auto max-w-3xl space-y-4">
            {active === 'grades' && <GradeAnalysisCard />}
            {active === 'plan' && <LessonPlanCard />}
            {active === 'exam' && <ExamCard />}
            {active === 'grade' && <GradeCard />}
            {TOOLS.find((t) => t.key === active)?.soon && (
              <Alert type="info" showIcon message="功能规划中" description="该功能将在后续版本提供。" />
            )}
          </div>
        </div>
      </main>
    </div>
  )
}
