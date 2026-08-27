"""统计项目源代码文件数与行数（快速版：仅文本扩展名 + 跳过大文件 + 进度打印）。

一次性测量工具（分层评审行数统计用；开源前体检可复用）。
用法：python scripts/count_lines.py
"""

import os
from collections import Counter

EXCLUDE = {
    '.venv', 'node_modules', 'dist', '.git', '.pytest_cache', '__pycache__',
    'snapshots', 'sessions', 'memory', 'logs', 'data', 'rag_index',
    '.vscode', 'test-results', 'e2e-artifacts', 'luna_agent.egg-info',
    'imported_personas', 'RAG',
    # docs/ 下的调研镜像（第三方源码，非本项目代码）
    'claw-code', 'codex-main', 'crewAI-main', 'deepagents-main',
    'deepseek-harness-master', 'hermes-agent-main', 'langchain-master',
    'opencode-dev', 'openworker', 'K12题库',
}

TEXT_EXTS = {
    '.py', '.md', '.yaml', '.yml', '.json', '.txt', '.ts', '.tsx', '.js',
    '.jsx', '.css', '.html', '.toml', '.cfg', '.ini', '.svg', '.lock',
    '.jsonl', '.csv', '.bat', '.ps1',
}
MAX_SIZE = 1_000_000  # 跳过超过 1MB 的文件（多为构建产物/数据库）

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

files = 0
lines = 0
ext_counter = Counter()
biggest = []

for root, dirs, filenames in os.walk(_ROOT):
    dirs[:] = [d for d in dirs if d not in EXCLUDE]
    for fn in filenames:
        ext = os.path.splitext(fn)[1].lower()
        if ext not in TEXT_EXTS:
            continue
        path = os.path.join(root, fn)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if size > MAX_SIZE:
            continue
        files += 1
        ext_counter[ext] += 1
        try:
            with open(path, 'r', encoding='utf-8', errors='ignore') as f:
                n = sum(1 for _ in f)
        except Exception:
            n = 0
        lines += n
        biggest.append((n, os.path.relpath(path, _ROOT)))

print(f'文件总数: {files}')
print(f'代码行数: {lines}')
print('按扩展名 TOP15:')
for ext, cnt in ext_counter.most_common(15):
    print(f'  {ext or "(无)"}: {cnt}')
print('最大的 5 个文件:')
for n, p in sorted(biggest, reverse=True)[:5]:
    print(f'  {n:>6} 行  {p}')
